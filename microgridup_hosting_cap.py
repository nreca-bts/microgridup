import csv, json, os, datetime, logging, re
from collections import Counter
from decimal import Decimal, InvalidOperation
from html import escape
from types import MappingProxyType
from os import path
import pandas as pd
import numpy as np
import plotly
import plotly.graph_objects as go
from microgridup_plot import style_chart
from microgridup_assets import project_plotlyjs
import opendssdirect as dss
from omf.solvers import opendss
from omf.solvers.opendss import dssConvert
import omf.models
import microgridup
import microgridup_control
from microgridup_qsts import (
	apply_load_edit, clear_optional_monitors, complete_hours, device_phases, fixed_reactive_load,
	load_kvar_profile, monitor_convergence, normalize_monitors, terminal_nodes,
)
import microgridup_validation


def run(data, mg_name, input_dss_filename, output_dss_filename, logger):
	'''
	Use the REopt results and the input DSS file to create new generation objects that follow the REopt recommendations. Combine the input DSS file
	and new generation objects in the output DSS file. Along the way, write a CSV that describes various costs of building the new circuit and ...

	:param data: the data
	:type data: MappingProxyType (an immutable dict)
	:param mg_name: a microgrid name
	:type mg_name: str
	:param input_dss_filename: the name of the DSS file that contains the state of the circuit before new REopt-recommened DSS generation objects have
		been added
	:type input_dss_filename: str
	:param output_dss_filename: the name of the DSS file that contains the state of the circuit after the new REopt-recommended DSS generation objects
	    have been added
	:type output_dss_filename: str
	:param logger: a logger
	:type logger: Logger
	:rtype: None
	'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(mg_name, str)
	assert isinstance(input_dss_filename, str)
	assert isinstance(output_dss_filename, str)
	assert isinstance(logger, logging.Logger)
	microgrid = data['MICROGRIDS'][mg_name]
	gen_obs, retired_batteries = _build_new_gen_ob_and_shape(data, mg_name, input_dss_filename, logger)
	_make_full_dss(microgrid, gen_obs, input_dss_filename, output_dss_filename, retired_batteries)
	# Generate microgrid control hardware costs.
	_mg_add_cost(data, mg_name, input_dss_filename, logger)
	_microgrid_report_csv(data, mg_name, f'ultimate_rep_{output_dss_filename}.csv', logger)


def _profile_stem(name):
	"""Keep generated yearly references a single DSS token even for quoted meter names."""
	return re.sub(r'[\s,]', '_', name.lower())


def _warn_dispatch_tracking(tree, logger, steps=None):
	"""Compare signed AC schedules to the power OpenDSS actually accepted."""
	objects = {row.get('object'): row for row in tree if row.get('!CMD') == 'new'}
	samples = None
	for key, unit in objects.items():
		if not key or not key.startswith(microgridup_validation._DISPATCHED_DER) or unit.get('enabled') == 'no':
			continue
		storage = key.startswith('storage.')
		if storage and (unit.get('dispmode') != 'follow' or unit.get('%idlingkw') != '0' or 'kwrated' not in unit):
			continue
		name = key.partition('.')[2]
		shape = unit.get('yearly')
		profile = objects.get(f'loadshape.{shape}', {})
		# Generated profiles are in kW for generators and per-unit for storage.
		stem = _profile_stem(name)
		if not re.fullmatch(re.escape(stem) + r'(?:_dispatch_\d+)?_shape', shape or ''):
			continue
		# Exclude uploaded shapes in other units or intervals. A missing
		# reference for a generated name must still be reported below.
		if profile and (profile.get('useactual') != ('no' if storage else 'yes') or profile.get('interval') != '1'):
			continue
		schedule = microgridup_control._parse_mult_field([profile], shape)
		# Validate the full generated year even when only a few hours were
		# simulated. NaN errors never exceed the comparison tolerance below.
		if (schedule is None or len(schedule) != 8760 or not np.isfinite(schedule).all()
				or str(profile.get('npts', '8760')) != '8760'):
			microgridup._warn_user(f'Grid-connected dispatch for {name} is unverified. '
				f'Expected 8760 finite hourly values in loadshape.{shape}.', logger)
			continue
		if samples is None:
			samples = {}
			if path.isfile('timeseries_gen.csv'):
				monitors = pd.read_csv('timeseries_gen.csv')
				samples = {monitor: group for monitor, group in monitors.groupby('Name', sort=False)}
		rows = samples.get(f'mongenerator-{key}', samples.get(f'mongenerator-{name}'))
		if rows is None or not complete_hours(rows.hour, steps if steps is not None else len(rows)):
			microgridup._warn_user(f'Grid-connected dispatch for {name} is unverified. '
				'Expected one monitor reading per simulated hour.', logger)
			continue
		# Ignore phases absent from this device, but never compare a partial
		# sum to the full requested power. All-blank live phases also matter.
		power = rows.filter(items=['P1(kW)', 'P2(kW)', 'P3(kW)']).dropna(axis=1, how='all')
		required = {f'P{n}(kW)' for n in terminal_nodes(unit) if n != '0'} if 'bus1' in unit else set()
		if power.empty or not required.issubset(power) or not np.isfinite(power.to_numpy()).all():
			microgridup._warn_user(f'Grid-connected dispatch for {name} is unverified. '
				'The monitor lacks finite power readings on one or more connected phases.', logger)
			continue
		hours = rows.hour.to_numpy(dtype=int)
		request = schedule[(hours - 1) % len(schedule)]
		if storage:
			request *= float(unit['kwrated'])
		# Monitors count power into the device as positive.
		actual = -power.sum(axis=1).to_numpy()
		error = np.abs(actual - request)
		# Allow for solver convergence and rounded OpenDSS exports.
		missed = np.flatnonzero(error > .01 + .001 * np.abs(request))
		if missed.size:
			worst = missed[error[missed].argmax()]
			microgridup._warn_user(
				f'Grid-connected OpenDSS power for {name} differed from its schedule by over 0.01 kW + 0.1% '
				f'in {missed.size} of {len(rows)} hours. Largest difference at hour {hours[worst]} '
				f'was {error[worst]:.2f} kW (scheduled {request[worst]:.2f}, simulated {actual[worst]:.2f}, '
				'positive for output).', logger)


def gen_powerflow_results(YEAR, QSTS_STEPS, logger):
	''' Generate full powerflow results on a given circuit. '''
	CIRCUIT_FILE = 'circuit_plus_mgAll.dss'
	print('QSTS with ', CIRCUIT_FILE, 'AND CWD IS ', os.getcwd())
	logger.warning(f'QSTS with {CIRCUIT_FILE} AND CWD IS {os.getcwd()}')
	clear_optional_monitors('timeseries')
	with monitor_convergence(QSTS_STEPS, 'Grid-connected', logger) as actions:
		opendss.newQstsPlot(CIRCUIT_FILE, stepSizeInMinutes=60, numberOfSteps=QSTS_STEPS,
			keepAllFiles=False, actions=actions, filePrefix='timeseries')
	tree = dssConvert.dssToTree(CIRCUIT_FILE)
	expected_loads = normalize_monitors('timeseries', tree)
	_warn_dispatch_tracking(tree, logger, QSTS_STEPS)
	if os.path.exists(f'timeseries_gen.csv'):
		_make_chart('timeseries_gen.csv', 'Name', 'hour', ['P1(kW)','P2(kW)','P3(kW)'], YEAR, QSTS_STEPS, "Generator Output", "Average hourly kW")
	_make_chart('timeseries_load.csv', 'Name', 'hour', ['V1(PU)','V2(PU)','V3(PU)'], YEAR, QSTS_STEPS,
		"Load Voltage", "PU", ansi_bands=True, expected=expected_loads)
	_make_chart('timeseries_source.csv', 'Name', 'hour', ['P1(kW)','P2(kW)','P3(kW)'], YEAR, QSTS_STEPS, "Voltage Source Output", "Average hourly kW")
	if os.path.exists('timeseries_control.csv'):
		_make_chart('timeseries_control.csv', 'Name', 'hour', ['Tap(pu)'], YEAR, QSTS_STEPS, "Tap Position", "PU")


def get_microgrid_existing_generation_dict(microgrid, *, full_site=False):
	"""Sum existing DER ratings for assigned assets or the full no-outage site.

	The base circuit predates the new designs. Apply subsequent DSS edits to
	each asset before counting it so a control command cannot hide its rating.
	"""
	assert isinstance(microgrid, MappingProxyType)
	_, assets = _dispatch_tree('circuit.dss')
	def rating(value):
		try:
			return Decimal(str(value))
		except InvalidOperation as exc:
			raise ValueError(f'Invalid equipment rating: {value}') from exc

	# Sum the decimal nameplates before converting to solver floats.
	# Even 10.1 + 10.2 < 20.3 in binary can trigger full battery replacement.
	totals = dict.fromkeys(('battery_kw_existing', 'battery_kwh_existing',
		'solar_kw_existing', 'wind_kw_existing', 'fossil_kw_existing'), Decimal(0))
	names = assets if full_site else dict.fromkeys(name.lower() for name in microgrid['gen_obs_existing'])
	for name in names:
		if not name.startswith(('solar_', 'fossil_', 'wind_', 'battery_')):
			continue
		asset = assets[name]
		if asset.get('enabled') == 'no':
			continue
		kind = name.partition('_')[0]
		if kind == 'battery':
			totals['battery_kw_existing'] += rating(asset['kwrated'])
			totals['battery_kwh_existing'] += rating(asset['kwhrated'])
		else:
			totals[f'{kind}_kw_existing'] += rating(asset['kw'])
	return {key: float(value) for key, value in totals.items()}


def get_microgrid_coordinates(microgrid):
	'''
	:param microgrid: a microgrid to get coordinates for
	:type microgrid: MappingProxyType (an immutable dict)
	:return: (lat, lon) floating-point coordinates
	:rtype: tuple
	'''
	assert isinstance(microgrid, MappingProxyType)
	tree = dssConvert.dssToTree('circuit.dss')
	evil_glm = dssConvert.evilDssTreeToGldTree(tree)
	# using evil_glm to get around the fact that buses in openDSS are created in memory and do not exist in the BASE_NAME dss file
	# The final setbusxy for this bus is the one used on the map and
	# checked by input validation. Earlier coordinates can be obsolete.
	for ob in reversed(evil_glm.values()):
		if ob.get('object') == 'bus' and ob['name'] == microgrid['gen_bus']:
			if microgridup_validation._valid_coordinates(ob):
				return float(ob['latitude']), float(ob['longitude'])
			break
	raise ValueError(f"Couldn't determine latitude and longitude for generation bus {microgrid['gen_bus']}.")


def _snapshot(circuit):
	"""Use the same phase voltages and equipment limits in the editor and hosting report."""
	cwd, data_path = os.getcwd(), dss.Basic.DataPath()
	try:
		opendss.runDSS(circuit, strict=True)
		# Match OMF's overload export and extra line check. Transformer
		# terminals cannot be compared against a single winding's amp rating.
		lines = opendss.line_loading_percent()
		overloads = []
		rated = []
		for element, normal, emergency in zip(dss.PDElements.AllNames(),
				dss.PDElements.AllPctNorm(AllNodes=False), dss.PDElements.AllPctEmerg(AllNodes=False)):
			kind, _, name = element.lower().partition('.')
			if kind == 'line':
				normal = lines[name]
			else:
				dss.PDElements.Name(element)
				if dss.PDElements.IsShunt():
					continue
			if not np.isfinite(normal) or not np.isfinite(emergency):
				raise ValueError('OpenDSS returned an invalid equipment loading.')
			rated.append((normal, element))
			if normal > 100:
				overloads.append((normal, element, 'normal'))
			elif emergency > 100:
				overloads.append((emergency, element, 'emergency'))
		voltages = [(pu, node) for phase in (1, 2, 3)
			for node, pu in zip(dss.Circuit.AllNodeNamesByPhase(phase), dss.Circuit.AllNodeVmagPUByPhase(phase))
			if pu != 0]
	finally:
		try:
			dss.Basic.DataPath(data_path)
		finally:
			os.chdir(cwd)
	if not voltages or not all(np.isfinite(pu) for pu, _ in voltages):
		raise ValueError('OpenDSS did not return usable phase voltages.')
	return min(voltages), max(voltages), max(rated, default=None), overloads


def editor_snapshot(circuit):
	"""Screen the submitted ratings. This is not a simulation of the CSV peak hour."""
	(low, low_node), (high, high_node), highest, overloads = _snapshot(circuit)
	parts = [f'OpenDSS snapshot at circuit settings · {low:.3f}–{high:.3f} pu']
	if low < 0.95:
		parts.append(f'low voltage at {low_node}')
	if high > 1.05:
		parts.append(f'high voltage at {high_node}')
	if overloads:
		percent, element, rating = max(overloads)
		parts.append(f'{len(overloads)} overloaded ({element} at {percent:.1f}% of {rating} rating)')
	elif highest:
		percent, element = highest
		parts.append(f'{element} at {percent:.1f}% of normal rating')
	warning = bool(overloads) or low < 0.95 or high > 1.05
	if warning:
		parts.append('Check voltage bases, load ratings and feeder data before running.')
	return dict(text=' · '.join(parts), warning=warning)


def _hosting_baseline_warning(circuit):
	"""Check OMF's converted snapshot before any trial generator is added."""
	(low, low_node), (high, high_node), _, overloads = _snapshot(circuit)
	issues = []
	if overloads:
		percent, element, rating = max(overloads)
		plural = 's' if len(overloads) > 1 else ''
		issues.append(f'{len(overloads)} element{plural} above thermal ratings ({element} at {percent:.1f}% of its {rating} rating)')
	if high > 1.05:
		issues.append(f'maximum voltage {high:.3f} pu at {high_node}')
	if low < 0.95:
		issues.append(f'minimum voltage {low:.3f} pu at {low_node}')
	if not issues:
		return ''
	message = 'Before adding generation, the hosting capacity snapshot already shows ' + ', '.join(issues) + '.'
	if overloads or high > 1.05:
		message += ' Existing overloads or high voltage can limit hosting capacity at other buses.'
	if low < 0.95:
		message += ' Check low voltage against the hourly load voltage plots.'
	return message


def run_hosting_capacity():
	'''
	Run the traditional algorithm in omf.models.hostingCapacity() on the initial dss file

	:rtype: None
	'''
	omf.models.hostingCapacity.new('hosting_capacity')
	with open('hosting_capacity/allInputData.json') as f:
		all_input_data = json.load(f)
	# - Disable AMI algorithm and downline algorithm
	all_input_data['runAmiAlgorithm'] = 'off'
	all_input_data['runDownlineAlgorithm'] = 'off'
	# - Remove omd file that was copied by default into the hosting_capacity/ directory because we replace it with a different omd
	os.remove(f"hosting_capacity/{all_input_data['feederName1']}.omd")
	# - Create and set the new omd file
	dssConvert.dssToOmd('circuit.dss', f'hosting_capacity/circuit.dss.omd')
	all_input_data['feederName1'] = 'circuit.dss'
	load_df = microgridup_validation.read_project_loads()
	# OMF casts the search ceiling to an integer. Keep its default if no
	# meter has positive load, otherwise test four times the sum of meter peaks.
	ceiling = int(np.ceil(4 * load_df.max().clip(lower=0).sum()))
	if ceiling > 0:
		all_input_data['modelBasedHCMaxTestKw'] = ceiling
	with open('hosting_capacity/allInputData.json', 'w') as f:
		json.dump(all_input_data, f, indent=4)
	cwd = os.getcwd()
	try:
		omf.models.__neoMetaModel__.runForeground(f'{cwd}/hosting_capacity')
	finally:
		# OpenDSS can change the process directory even on a failed solve.
		os.chdir(cwd)
	if not path.isfile('hosting_capacity/allOutputData.json'):
		raise ValueError('Hosting capacity produced no results. Check the circuit and OpenDSS '
			'convergence in hosting_capacity/stderr.txt.')
	with open('hosting_capacity/allOutputData.json') as f:
		data = json.load(f)
	# - Organize graph data
	kw_capacity_per_bus = data['modelBasedHCResults']
	logger = logging.getLogger(__name__)
	try:
		baseline = _hosting_baseline_warning('hosting_capacity/circuit.dss')
	except Exception:
		# A failed diagnostic must not discard completed hosting trials.
		logger.debug('Could not evaluate the hosting capacity snapshot', exc_info=True)
		baseline = 'The hosting capacity snapshot could not be verified before adding generation.'
	warnings = [baseline] if baseline else []
	failed = data.get('modelBasedFailedBuses')
	if failed:
		warnings.append('Hosting capacity results are unavailable for ' + ', '.join(failed) + '.')
	for warning in warnings:
		microgridup._warn_user(warning, logger)
	notes = ''.join(f'<p>{escape(warning)}</p>' for warning in warnings)
	tree, _ = _dispatch_tree('circuit.dss')
	kw_load_and_gen_per_bus = {}
	for d in tree:
		if d.get('object', '').startswith('load.') and d.get('!CMD') == 'new' and d.get('enabled') != 'no':
			bus_name = d['bus1'].split('.')[0]
			if kw_load_and_gen_per_bus.get(bus_name) is None:
				kw_load_and_gen_per_bus[bus_name] = {'load': float(d['kw']), 'generation': 0}
			else:
				kw_load_and_gen_per_bus[bus_name]['load'] += float(d['kw'])
		if d.get('object', '').startswith('generator.') and d.get('!CMD') == 'new' and d.get('enabled') != 'no':
			bus_name = d['bus1'].split('.')[0]
			if kw_load_and_gen_per_bus.get(bus_name) is None:
				kw_load_and_gen_per_bus[bus_name] = {'generation': float(d['kw']), 'load': 0}
			else:
				kw_load_and_gen_per_bus[bus_name]['generation'] += float(d['kw'])
	# - Create graph
	df = pd.DataFrame(kw_capacity_per_bus)
	df['load_kw'] = df.apply(lambda row: kw_load_and_gen_per_bus.get(row['bus'], {}).get('load', 0), axis=1)
	df['generation_kw'] = df.apply(lambda row: kw_load_and_gen_per_bus.get(row['bus'], {}).get('generation', 0), axis=1)
	non_violation_rows = df[(df['thermally_limited'] == False) & (df['voltage_limited'] == False)]
	voltage_limited_rows = df[(df['thermally_limited'] == False) & (df['voltage_limited'] == True)]
	thermally_limited_rows = df[(df['thermally_limited'] == True) & (df['voltage_limited'] == False)]
	duel_violation_rows = df[(df['thermally_limited'] == True) & (df['voltage_limited'] == True)]

	def bus_bar(label, rows, key, color, description):
		return go.Bar(name=label, x=rows['bus'], y=rows[key], marker_color=color,
			hovertemplate='Bus %{x}<br>' + description + ' %{y:,.4~f} kW<extra></extra>')

	fig = go.Figure(data=[
		bus_bar('Bus Existing kW Load', df, 'load_kw', 'purple', 'Existing load'),
		bus_bar('Bus Existing kW Generation', df, 'generation_kw', 'blue', 'Existing generation'),
		bus_bar('No violation at tested limit (kW)', non_violation_rows, 'max_kw', 'green', 'No violation through'),
		bus_bar('Voltage-limited capacity (kW)', voltage_limited_rows, 'max_kw', 'yellow', 'Voltage-limited capacity'),
		bus_bar('Thermally limited capacity (kW)', thermally_limited_rows, 'max_kw', 'orange', 'Thermally limited capacity'),
		bus_bar('Capacity limited by voltage and thermal ratings (kW)', duel_violation_rows, 'max_kw', 'red',
			'Voltage- and thermally limited capacity')])
	fig.update_layout(
		title='Traditional Hosting Capacity By Bus',
		font=dict(family="sans-serif",
		color="black"),
		xaxis_title='Bus Name', xaxis_type='category',
		yaxis_title='kW',
		legend=dict(orientation='h'))
	style_chart(fig)
	out_name = 'hosting_capacity/traditionalGraphData.html'
	fig.write_html(out_name, include_plotlyjs=project_plotlyjs(out_name))
	# - Create table
	html = (
        '<html>'
            '<head>'
                '<link rel="stylesheet" href="/static/microgridup.css">'
            '</head>'
            '<body>'
                f'{notes}'
                '<div class="tableDiv">'
                f'{df.to_html(index=False, border=0)}'
                '</div>'
    )
	with open('hosting_capacity/traditionalGraphTable.html', 'w') as f:
		f.write(html)


def _dispatch_series(output, key, optional=False):
	"""Read a complete hourly REopt series without silently padding missing data with NaNs."""
	if optional and key not in output:
		return np.zeros(8760)
	try:
		values = np.array(output.get(key), dtype=float)
	except (TypeError, ValueError) as exc:
		raise ValueError(f'Invalid hourly values in REopt output {key}.') from exc
	if values.shape != (8760,) or not np.isfinite(values).all():
		raise ValueError(f'Expected 8760 finite hourly values in REopt output {key}.')
	return values


def _storage_multiplier(dispatch, rated_kw, mg_name, logger):
	"""Convert signed AC power into OpenDSS FOLLOW fractions."""
	if not np.isfinite(rated_kw) or rated_kw <= 0:
		if np.any(dispatch):
			raise ValueError(f'Cannot dispatch storage without a positive kW rating in microgrid {mg_name}.')
		return np.zeros_like(dispatch)
	# REopt rounds sizes and hourly dispatch to different precisions. Never
	# command more than rated power, and make any resulting discrepancy visible.
	peak_kw = np.abs(dispatch).max()
	if peak_kw > rated_kw:
		logger.warning(f'Limiting peak storage dispatch in {mg_name} from {peak_kw:.4f} kW to {rated_kw:.4f} kW.')
	return np.clip(dispatch / rated_kw, -1, 1)


def _rating_context():
	"""Resolve numeric device settings without changing the active OpenDSS circuit."""
	# Creating a context can itself reset the working directory.
	cwd = os.getcwd()
	try:
		ratings = dss.NewContext()
		ratings.Basic.AllowChangeDir(False)
	finally:
		os.chdir(cwd)
	ratings.Text.Command('new circuit.ratings')
	return ratings


# OpenDSS accepts property prefixes. kWh itself is a separate property
# from kWhDays, and the shorter kW must remain an explicit power rating.
_LOAD_ALLOCATION_FIELDS = {
	name[:length]
	for name, shortest in (('xfkva', 'xf'), ('allocationfactor', 'a'), ('kwhdays', 'kwh'), ('cfactor', 'cf'))
	for length in range(len(shortest), len(name) + 1)
}
_LOAD_POWER_FIELDS = {'kw', 'kva', 'kvar', 'pf'} | _LOAD_ALLOCATION_FIELDS


def _dispatch_tree(filename):
	"""Apply static device edits before building the feeder and its profiles."""
	tree = []
	assets = {}
	loads = {}
	load_power = {}
	ratings = None
	rows = dssConvert.dssToTree(filename)
	disconnected, _, obsolete = microgridup_validation.der_connections(rows)
	for index, row in enumerate(rows):
		if index in obsolete:
			continue
		obj = row.get('object', '')
		cmd = row.get('!CMD', 'new')
		kind = obj.partition('.')[0]
		if kind in ('load', 'generator', 'storage') and cmd in ('new', 'edit'):
			# Fold abbreviations before merging commands. Otherwise a stale
			# en=no can override a later ENABLE or be missed on restoration.
			row = {('enabled' if microgridup_validation.is_enabled_property(kind, key) else key): value
				for key, value in row.items()}
			if 'enabled' in row:
				# DSS tests the first letter for Y or T. Even enabled=1 is off.
				row['enabled'] = 'yes' if row['enabled'].strip("'\"").lower().startswith(('y', 't')) else 'no'
		if kind == 'load' and cmd in ('new', 'edit'):
			load_power.setdefault(obj, []).append({k: v for k, v in row.items() if k in _LOAD_POWER_FIELDS})
		early_kvar = 'kvar' in row and 'kw' in row and list(row).index('kvar') < list(row).index('kw')
		if early_kvar and cmd == 'new' and obj.startswith(('load.', 'generator.solar_', 'generator.wind_', 'generator.fossil_')):
			# With kvar before kW, DSS uses the load's prior PF or the
			# generator's prior kW. Resolve only these numeric fields in a
			# private context so we need no hard-coded engine defaults.
			if ratings is None:
				ratings = _rating_context()
			kind = obj.partition('.')[0]
			power = ' '.join(f'{k}={float(v)}' for k, v in row.items() if k in ('kw', 'kvar', 'pf'))
			ratings.Text.Command(f'new {kind}.unit{len(tree)} bus1=sourcebus {power}')
			del row['kvar']
			row['pf'] = str(ratings.Loads.PF() if kind == 'load' else ratings.Generators.PF())
		if obj.startswith('load.'):
			if cmd == 'new':
				loads[obj] = row
			elif obj in loads and cmd in ('enable', 'disable'):
				loads[obj]['enabled'] = 'yes' if cmd == 'enable' else 'no'
				continue
			elif cmd == 'edit' and obj in loads:
				load = loads[obj]
				# In a load edit, setting kW after kvar reselects the prior
				# power factor. Only a subsequent kvar selects the kW/kvar pair.
				if early_kvar:
					del row['kvar']
				# Editing kW alone in DSS preserves the current power factor.
				if 'kw' in row and 'kvar' not in row and 'kvar' in load:
					if 'pf' in row:
						del load['kvar']
					elif float(load.get('kw', 0)):
						load['kvar'] = str(float(load['kvar']) * float(row['kw']) / float(load['kw']))
				apply_load_edit(load, row)
				continue
		if obj.startswith(('generator.solar_', 'generator.fossil_', 'generator.wind_', 'storage.battery_')):
			name = obj.partition('.')[2]
			if cmd == 'new':
				assets[name] = row
			elif name in assets and cmd == 'edit':
				# DSS processes properties in order, e.g. PF after kvar.
				asset = assets[name]
				terminal = {'!CMD': 'edit', 'object': obj}
				for key, value in row.items():
					if key in ('!CMD', 'object'):
						continue
					# A change in terminal size can reset prior OPEN commands.
					# Keep the electrical settings at the point DSS applied them.
					if obj.startswith('storage.') and (key == 'kv' or 'phases'.startswith(key) or 'conn'.startswith(key)):
						terminal[key] = value
						continue
					if (key == 'kw' and obj.startswith('generator.') and 'kvar' in asset
							and float(asset.get('kw', 0))):
						# A generator kW edit preserves the current power factor.
						asset['kvar'] = str(float(asset['kvar']) * float(value) / float(asset['kw']))
					else:
						asset.pop(key, None)
					asset[key] = value
				if len(terminal) > 2:
					tree.append(terminal)
				continue
			elif name in assets and cmd in ('enable', 'disable'):
				assets[name]['enabled'] = 'yes' if cmd == 'enable' else 'no'
				continue
		tree.append(row)
	# UseActual meter profiles suppress the default reactive demand. Let
	# DSS resolve its own power factor, allocation and energy-based ratings, including
	# edits that depend on the previous command's effective kW and kvar.
	for i, (obj, load) in enumerate(loads.items()):
		implicit = 'pf' not in load and 'kvar' not in load
		# A kW edit reselects the previous PF even through zero demand.
		# A later PF can then override the original kvar, including its sign.
		# Preserve command boundaries when resolving mixed or edited ratings.
		power_rows = load_power[obj]
		replay = ('kva' in load or not _LOAD_ALLOCATION_FIELDS.isdisjoint(load) or any(power_rows[1:])
			or ('kvar' in load and ('kw' not in power_rows[0] or 'pf' in load)))
		if 'kw' in load and not replay and not implicit:
			continue
		if 'like' in load:
			continue
		if ratings is None:
			ratings = _rating_context()
		if not replay:
			ratings.Text.Command(f'new load.meter{i} bus1=sourcebus')
			if 'kw' not in load:
				load['kw'] = str(ratings.Loads.kW())
			if implicit:
				load['pf'] = str(ratings.Loads.PF())
			continue
		# Replay only numeric settings, never user-supplied DSS expressions.
		quotes = "'\""
		try:
			settings = [' '.join(f'{k}={float(v.strip(quotes))}' for k, v in fields.items())
				for fields in power_rows]
		except ValueError:
			continue
		for j, power in enumerate(settings):
			command = f'edit load.meter{i}' if j else f'new load.meter{i} bus1=sourcebus'
			if power or not j:
				ratings.Text.Command(f'{command} {power}')
		if not np.isfinite([ratings.Loads.kW(), ratings.Loads.kvar()]).all():
			raise ValueError(f'Invalid power factor or load rating for {obj}.')
		for field in _LOAD_POWER_FIELDS:
			load.pop(field, None)
		load['kw'] = str(ratings.Loads.kW())
		if ratings.Loads.kW() or ratings.Loads.kvar():
			load['kvar'] = str(ratings.Loads.kvar())
		else:
			load['pf'] = str(ratings.Loads.PF())
	for name, row in assets.items():
		# OpenDSS interprets only values beginning with Y or T as true.
		if name in disconnected or not str(row.get('enabled', 'yes')).strip("'\"").lower().startswith(('y', 't')):
			row['enabled'] = 'no'
	return tree, assets


def _new_storage_settings(mg_name, kwh, grid_charging, local_charging, logger):
	"""Initialize only the new bank using the AC-side REopt storage parameters."""
	filename = f'reopt_{mg_name}/REoptInputs.json'
	if not path.isfile(filename):
		# Older projects may have only the OMF output. Keep legacy defaults.
		microgridup._warn_user(
			f'{mg_name} has no REoptInputs.json. OpenDSS starts new storage full with its default '
			'reserve and 96% charge and discharge efficiency.', logger)
		return {'kwhstored': str(kwh), '%effcharge': '96', '%effdischarge': '96'}
	with open(filename) as file:
		attr = json.load(file)['s']['storage']['attr']['ElectricStorage']
	reserve = float(attr['soc_min_fraction'])
	if attr.get('optimize_soc_init_fraction'):
		# REopt makes optimized initial energy equal to the last hour's energy.
		with open(f'reopt_{mg_name}/results.json') as file:
			battery = json.load(file)['ElectricStorage']
		initial = _dispatch_series(battery, 'soc_series_fraction')[-1]
		# REopt reports kWh to .01 and SOC to .001. A full bank can round
		# slightly above unity even after the solution passed validation.
		if 1 < initial <= 1 + .0005 + .005 / battery['size_kwh']:
			initial = 1
	else:
		initial = float(attr['soc_init_fraction'])
	if not (0 <= initial <= 1 and 0 <= reserve <= 1):
		raise ValueError(f'Invalid REopt storage state of charge or reserve for {mg_name}.')
	charge = float(attr['charge_efficiency'])
	grid_charge = float(attr['grid_charge_efficiency'])
	discharge = float(attr['discharge_efficiency'])
	if not all(0 < efficiency <= 1 for efficiency in (charge, grid_charge, discharge)):
		raise ValueError(f'Invalid REopt storage efficiency for {mg_name}.')
	if grid_charging and grid_charge != charge:
		if local_charging:
			microgridup._warn_user(
				f'{mg_name} charges from both grid and local generation. OpenDSS uses one charging '
				f'efficiency ({charge:.2%}) and cannot apply the separate grid efficiency ({grid_charge:.2%}).', logger)
		else:
			charge = grid_charge
	return {
		'kwhstored': str(kwh * initial), '%reserve': str(100 * reserve),
		'%effcharge': str(100 * charge), '%effdischarge': str(100 * discharge),
	}


def _build_new_gen_ob_and_shape(data, mg_name, dss_filename, logger):
	"""Write generation.csv and return the new OpenDSS objects and retired battery names.

	Generator loadshapes use actual kW. Storage FOLLOW multipliers are signed
	fractions of the inverter nameplates, positive on discharge.
	"""
	assert isinstance(data, MappingProxyType)
	assert isinstance(mg_name, str)
	assert isinstance(dss_filename, str)
	assert isinstance(logger, logging.Logger)
	reopt_dirname = f'reopt_{mg_name}'
	with open(reopt_dirname + '/allOutputData.json') as file:
		output = json.load(file)
	sizes = _get_gen_ob_from_reopt(reopt_dirname, output)
	microgrid = data['MICROGRIDS'][mg_name]
	gen_bus = microgrid["gen_bus"]
	_, assets = _dispatch_tree(dss_filename)
	existing = [name.lower() for name in microgrid['gen_obs_existing']
		if assets.get(name.lower(), {}).get('enabled') != 'no']
	new_objects = []
	shapes = {}
	if any(sizes[key] > 0 for key in ('solar_size_new', 'fossil_size_new', 'wind_size_new', 'battery_pow_new', 'battery_cap_new')):
		rating = _mg_phase_and_kv(data, mg_name, dss_filename, logger)
		connection = {
			'bus1': f'{gen_bus}.{".".join(rating["phases"])}',
			'phases': len(rating['phases']), 'kv': rating['kv'],
		}

	def new_device_name(kind):
		# Uploaded units need not end in "_existing". A replacement must
		# not share its generation.csv column with the device being retired.
		base = f'{kind}_{gen_bus}'
		name = base
		suffix = 0
		while name.lower() in assets:
			suffix += 1
			name = f'{base}_new_{suffix}'
		return name

	# Split each fuel's aggregate dispatch once, by installed nameplate kW.
	# REopt may select less than the installed capacity (in particular, wind).
	for kind, tech, properties in (
		('solar', 'PV', {'pf': '1'}),
		('fossil', 'Diesel', {'xdp': '0.27', 'xdpp': '0.2', 'h': '2'}),
		('wind', 'Wind', {'pf': '1'}),
	):
		ratings = {name: float(assets[name]['kw'])
			for name in existing if name.startswith(kind + '_')}
		added_kw = sizes[f'{kind}_size_new']
		if added_kw > 0:
			name = new_device_name(kind)
			new_objects.append({'!CMD': 'new', 'object': f'generator.{name}', **connection, 'kw': str(added_kw), **properties})
			ratings[name] = added_kw
		if not ratings:
			continue
		installed_kw = sum(ratings.values())
		if sizes[f'{kind}_size_total'] > 0:
			kw = _dispatch_series(output, f'power{tech}1')
			if tech in ('PV', 'Wind'):
				# OMF includes curtailed energy in gross production. Only power
				# sent to load, storage and the grid reaches the feeder.
				kw -= _dispatch_series(output, f'power{tech}Curtailed1', optional=True)
		else:
			kw = np.zeros(8760)
		for name, rating_kw in ratings.items():
			shapes[name] = kw * (rating_kw / installed_kw) if installed_kw > 0 else np.zeros(8760)

	# REopt reports a single AC-side kW schedule for all storage in this MG.
	power_kw = sizes['battery_pow_total']
	energy_kwh = sizes['battery_cap_total']
	new_kw, new_kwh, installed_kw, installed_kwh = _battery_installation(
		power_kw, energy_kwh, sizes['battery_pow_existing'], sizes['battery_cap_existing'])
	batteries = {name: float(assets[name]['kwrated'])
		for name in existing if name.startswith('battery_')}
	dispatch = np.zeros(8760)
	grid_charging = local_charging = False
	if power_kw > 0:
		discharge = _dispatch_series(output, 'powerBatteryToLoad1')
		grid = _dispatch_series(output, 'powerGridToBattery1', optional=True)
		local = sum(_dispatch_series(output, f'power{source}ToBattery1', optional=True)
			for source in ('PV', 'Diesel', 'Wind'))
		dispatch = discharge - grid - local
		grid_charging, local_charging = grid.any(), local.any()
		overlap = np.flatnonzero((discharge > 0) & (grid + local > 0))
		if overlap.size:
			microgridup._warn_user(
				f'{mg_name} has simultaneous REopt battery charging and discharging in {overlap.size} '
				f'hours, starting at hour {overlap[0] + 1}. OpenDSS follows net power only. Conversion '
				'losses, stored energy and delivered power can differ from REopt.', logger)

	replacement = sizes['battery_pow_new'] > 0
	# A zero grid-connected schedule can mean standby service. Retire existing
	# batteries only when the design replaces them or selects no storage.
	retired_batteries = set(batteries) if replacement or (installed_kw == 0 and installed_kwh == 0) else set()
	if new_kw > 0:
		name = new_device_name('battery')
		new_objects.append({
			'!CMD': 'new', 'object': f'storage.{name}', **connection, 'kwrated': str(new_kw),
			# OpenDSS resets stored energy when setting the nameplate kWh.
			'dispmode': 'follow', 'kwhrated': str(new_kwh),
			**_new_storage_settings(mg_name, new_kwh, grid_charging, local_charging, logger),
			'%charge': '100', '%discharge': '100', '%idlingkw': '0',
		})
		# A power upgrade retires the old units. An energy-only expansion
		# shares the schedule in proportion to the two fleets' rated kWh.
		new_dispatch = dispatch if replacement else dispatch * (new_kwh / energy_kwh)
		shapes[name] = _storage_multiplier(new_dispatch, new_kw, mg_name, logger)
		dispatch = dispatch - new_dispatch

	# Apply a common multiplier to the existing inverters. Their total nameplate
	# can be far larger than REopt's economic size (e.g. 20 kW vs 0.38 kW).
	existing_shape = _storage_multiplier(dispatch, sum(batteries.values()), mg_name, logger)
	for name in batteries:
		shapes[name] = existing_shape
		if replacement:
			warning = f'Pre-existing battery {name} will not be utilized to support loads in microgrid {mg_name}.\n'
			logger.warning(warning)
			with open("user_warnings.txt", "a") as file:
				file.write(warning)
	pd.DataFrame(shapes).to_csv('generation.csv', index=False)
	return new_objects, retired_batteries


def _mg_phase_and_kv(data, mg_name, dss_filename, logger):
	'''
	TODO: If needing to set connection type explicitly, could use this function to check that all "conn=" are the same (wye or empty for default, or
	delta)

	:param data: the data
	:type data: MappingProxyType (an immutable dict)
	:param mg_name: the name of a microgrid
	:type mg_name: str
	:param dss_filename: the name of the DSS file that contains the state of the circuit before new REopt-recommened DSS generation objects have been
		added
	:type dss_filename: str
	:param logger: a logger
	:type logger: Logger
	:return: bus, phase nodes and nominal OpenDSS kV rating for new wye generators and storage.
	:rtype: dict
	'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(mg_name, str)
	assert isinstance(dss_filename, str)
	assert isinstance(logger, logging.Logger)
	microgrid = data['MICROGRIDS'][mg_name]
	mg_loads = microgrid['loads']
	gen_bus = microgrid['gen_bus']
	load_phase_list = set()
	gen_bus_kv_list = set()
	# Use the solved circuit for both kV and terminal nodes. OpenDSS fills
	# partial terminal lists and applies edits, LIKE and property abbreviations.
	cwd, data_path = os.getcwd(), dss.Basic.DataPath()
	try:
		opendss.runDSS(dss_filename, strict=True)
		kv_ln = dss.Bus.kVBase() if dss.Circuit.SetActiveBus(gen_bus) >= 0 else None
		available = {str(n) for n, pu in zip(dss.Bus.Nodes(), dss.Bus.puVmagAngle()[::2])
			if n in (1, 2, 3) and pu > 0} if kv_ln else set()
		for name in mg_loads:
			dss.Loads.Name(name)
			if not dss.CktElement.Enabled():
				continue
			# A single-phase load can have two live conductors even with
			# the default wye setting. Do not drop its second phase or
			# add a dedicated neutral (e.g. node 4) as a generator leg.
			phases = dss.CktElement.NumPhases()
			nodes = dss.CktElement.NodeOrder()
			count = dss.CktElement.NumConductors() if dss.Loads.IsDelta() else phases
			if phases == 1 and len(nodes) > 1 and nodes[1] in (1, 2, 3):
				count = 2
			load_phase_list.update(str(n) for n in nodes[:count] if n != 0)
			gen_bus_kv_list.add(dss.Loads.kV())
	finally:
		try:
			dss.Basic.DataPath(data_path)
		finally:
			os.chdir(cwd)
	if len(gen_bus_kv_list) > 1:
		gen_bus_kv_message = f'More than one load voltage is specified on microgrid {mg_name}. Check Oneline diagram to verify that phases and voltages of {mg_loads} are correctly supported by gen_bus {microgrid["gen_bus"]}.\n'
		print(gen_bus_kv_message)
		logger.warning(gen_bus_kv_message)
		if path.exists("user_warnings.txt"):
			with open("user_warnings.txt", "r+") as myfile:
				if gen_bus_kv_message not in myfile.read():
					myfile.write(gen_bus_kv_message)
		else:
			with open("user_warnings.txt", "a") as myfile:
				myfile.write(gen_bus_kv_message)
	if not 1 <= len(load_phase_list) <= 3:
		raise ValueError(f'Cannot determine one to three phases for microgrid {mg_name} at bus {gen_bus}.')
	# Bus.kVBase reports line-to-neutral kV. Generator and Storage require
	# line-to-line kV for two or three phases, even with a wye connection.
	if kv_ln is None or not np.isfinite(kv_ln) or kv_ln <= 0:
		raise ValueError(f'No valid base voltage for microgrid {mg_name} at bus {gen_bus}. Check the circuit voltage bases.')
	# A transformer or line can relabel a phase between the chosen bus
	# and a downstream meter. An absent phase silently creates an isolated
	# node in OpenDSS, which can converge with zero generator output.
	if available and not load_phase_list.issubset(available):
		microgridup._warn_user(f'Microgrid {mg_name} loads use phases {sorted(load_phase_list)}. '
			f'Using energized phases {sorted(available)} at generation bus {gen_bus}. '
			'Check the connection across lines and transformers.', logger)
		load_phase_list = available
	kv = kv_ln if len(load_phase_list) == 1 else kv_ln * np.sqrt(3)
	return {'gen_bus': gen_bus, 'phases': sorted(load_phase_list), 'kv': kv}


def _make_full_dss(microgrid, gen_obs, input_dss_filename, output_dss_filename, retired_batteries=()):
	'''
	insert generation objects into dss.
	ASSUMPTIONS: 
	SIDE EFFECTS: writes FULL_NAME dss

	:param microgrid: a microgrid
	:type microgrid: MappingProxyType (an immutable dict)
	:param gen_obs: the REopt-recommended generation objects that we created in DSS format
	:type gen_obs: list
	:param input_dss_filename: the name of the DSS file that contains the state of the circuit before new REopt-recommened DSS generation objects have
		been added
	:type input_dss_filename: str
	:param output_dss_filename: the name of the DSS file that contains the state of the circuit after the new REopt-recommended DSS generation objects
		have been added
	:param retired_batteries: existing batteries excluded by the storage installation decision
	:rtype: None
	'''
	assert isinstance(microgrid, MappingProxyType)
	assert isinstance(gen_obs, list)
	assert isinstance(input_dss_filename, str)
	assert isinstance(output_dss_filename, str)
	tree, assets = _dispatch_tree(input_dss_filename)
	existing = {name.lower() for name in microgrid['gen_obs_existing']}
	dispatch = {ob['object'] for ob in gen_obs}
	dispatch.update(assets[name]['object'] for name in existing if name in assets)
	bus_list_pos = -1
	for i, ob in enumerate(tree):
		if ob.get('!CMD','') == 'makebuslist':
			bus_list_pos = i
	for ob in gen_obs:
		tree.insert(bus_list_pos, ob)
	try:
		gen_df = pd.read_csv('generation.csv')
	except (FileNotFoundError, pd.errors.EmptyDataError):
		# A microgrid without generation writes an empty CSV.
		gen_df = pd.DataFrame()
	gen_df.columns = [str(x).lower() for x in gen_df.columns]
	load_df = pd.read_csv('loads.csv')
	load_df.columns = load_df.columns.str.casefold()
	ref_df = pd.read_csv('production_factor_series.csv')

	# All devices share one OpenDSS LoadShape namespace. Reserve uploaded names
	# and each new profile immediately, even when two classes share a leaf name.
	profiles = {ob['object']: ob for ob in tree if ob.get('object', '').startswith('loadshape.')}
	references = Counter(ob[field].strip("'\"") for ob in tree
		for field in ('yearly', 'daily', 'duty') if field in ob)
	result = []

	def attach(ob, values):
		kind, _, name = ob['object'].partition('.')
		shape = {
			'!CMD': 'new', 'object': '', 'npts': str(len(values)), 'interval': '1',
			'useactual': 'no' if kind == 'storage' else 'yes', 'mult': str(values.tolist()).replace(' ', ''),
		}
		qmult = None
		if kind == 'load':
			# Fixed ignores even a UseActual profile and draws its peak at
			# every step. Exempt follows the supplied meter kW while keeping
			# the load independent of system-wide scaling.
			status = next((k for k in reversed(ob) if k and 'status'.startswith(k)), None)
			if status and ob[status].strip("'\"").lower().startswith('f'):
				ob[status] = 'exempt'
			qmult = load_kvar_profile(ob, values)
		elif kind == 'generator':
			# A fixed generator runs at its peak every hour. Price and
			# load-level triggers can also suppress the REopt dispatch.
			# Override them only on units receiving a generated profile,
			# after any abbreviated properties in the original definition.
			for key, value in (('status', 'variable'), ('dispmode', 'default')):
				ob.pop(key, None)
				ob[key] = value
		if kind == 'generator' and ob.get('model', '1') == '1':
			# UseActual without Qmult would erase an explicit generator PF or
			# kvar setting. Unlike loads, generators honor the last of the two.
			field = next((key for key in reversed(ob) if key in ('pf', 'kvar')), None)
			if field:
				rating = {'object': ob['object'], 'kw': ob.get('kw', 0), field: ob[field]}
				qmult = load_kvar_profile(rating, values)
		if qmult is not None:
			shape['qmult'] = qmult
		stem = _profile_stem(name)
		role = 'meter' if kind == 'load' else 'dispatch'
		candidate = stem + '_shape'
		suffix = 0
		while True:
			key = 'loadshape.' + candidate
			shape['object'] = key
			if key not in profiles:
				result.append(shape)
				profiles[key] = shape
				break
			# Reuse the same private profile on a subsequent island pass.
			# A shared battery profile could otherwise be changed by outage control.
			if ob.get('yearly') == candidate and references[candidate] == 1 and profiles[key] == shape:
				break
			suffix += 1
			candidate = f'{stem}_{role}_{suffix}_shape'
		ob.pop('yearly', None)
		ob['yearly'] = candidate
		if kind == 'load' and fixed_reactive_load(ob):
			# A UseActual assignment replaces kW and kvar with the values at
			# peak kW. Restore explicit ratings after yearly so the fixed kvar
			# is independent of both the meter peak and the outage window.
			for field in [k for k in ob if k in ('kw', 'kva', 'kvar', 'pf')]:
				ob[field] = ob.pop(field)

	for ob in tree:
		key = ob.get('object', '')
		kind, _, name = key.partition('.')
		name = name.lower()
		if ob.get('!CMD') != 'new':
			# A retired unit no longer exists when DSS replays its commands.
			if kind == 'storage' and name in retired_batteries:
				continue
			result.append(ob)
			continue
		if kind == 'load':
			attach(ob, load_df[name.casefold()])
		elif kind in ('generator', 'storage') and ob.get('enabled') != 'no':
			if key in dispatch:
				if kind == 'storage':
					if name in retired_batteries:
						# Retire the device, never a profile used by another device.
						continue
					ob.update({'dispmode': 'follow', '%idlingkw': '0'})
				attach(ob, gen_df[name])
			elif name.endswith('_existing') and not ob.get('yearly'):
				# Preserve explicit schedules and islands already dispatched.
				# Only units without a profile need the reference production.
				if kind == 'storage' or name.startswith('fossil_'):
					attach(ob, np.zeros(8760))
				elif name.startswith(('solar_', 'wind_')):
					source = 'pv' if name.startswith('solar_') else 'wind'
					attach(ob, ref_df[f'{source}_production_factor_series'] * float(ob['kw']))
		result.append(ob)
	dssConvert.treeToDss(result, output_dss_filename)


def _load_phase_counts(dss_filename):
	"""Resolve phase settings in source order, including edits and LIKE copies."""
	counts = {}
	for row in dssConvert.dssToTree(dss_filename):
		cmd = row.get('!CMD', 'new')
		name = row.get('object', '').lower()
		if not name.startswith('load.') or cmd not in ('new', 'edit'):
			continue
		# A terminal suffix alone does not override the three-phase default.
		if cmd == 'new':
			counts[name] = 3
		for key, value in row.items():
			if key and 'phases'.startswith(key):
				# OpenDSS accepts abbreviated Phases properties, including p=1.
				counts[name] = device_phases({key: value})
			elif key == 'like':
				# Copy the referenced load's setting at this command, before
				# any later edits. Keep the terminal estimate for external definitions.
				source = 'load.' + value.lower().strip("'\"")
				nodes = row.get('bus1', '').split('.')[1:]
				counts[name] = counts.get(source, sum(n != '0' for n in nodes) or 3)
	return counts


def service_requirements(dss_filename, elements=()):
	"""Share fixed island costs and per-load (AMI disconnects, relays) between preview and report."""
	counts = {name.removeprefix('load.'): (1, 0) if phases == 1 else (0, 1)
	          for name, phases in _load_phase_counts(dss_filename).items()}
	# A wizard load may represent several services. Saved projects encode each
	# element as JSON, while the wizard submits the objects directly.
	if isinstance(elements, str):
		elements = (json.loads(item) for item in json.loads(elements))
	for element in elements:
		if 'singlePhaseLoadCount' in element or 'threePhaseLoadCount' in element:
			counts[element['name'].lower()] = (int(element.get('singlePhaseLoadCount', 0)), int(element.get('threePhaseLoadCount', 0)))
	return {'design': 100000, 'controls': 100000, 'switch': 50000, 'counts': counts}


def _mg_add_cost(data, mg_name, dss_filename, logger):
	'''
	Write a costed csv of all switches and other upgrades needed to allow the microgrid to operate in islanded mode to support critical loads
	TO DO: When critical load list references actual load buses instead of kw ratings, use the DSS tree structure to find the location of the load
	buses and the SCADA disconnect switches

	:param data: the data
	:type data: MappingProxyType (an immutable dict)
	:param mg_name: the name of a microgrid
	:type mg_name: str
	:param outputCsvName: the name of the output CSV that will contain costs for adding microgrid controls
	:type outputCsvName: str
	:param dss_filename: the name of the DSS file that contains the state of the circuit before new REopt-recommened DSS generation objects have been
		added
	:type dss_filename: str
	:param logger: a logger
	:type logger: Logger
	:rtype: None
	'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(mg_name, str)
	assert isinstance(dss_filename, str)
	assert isinstance(logger, logging.Logger)
	services = service_requirements(dss_filename, data.get('jsCircuitModel', ()))
	mg_loads = data['MICROGRIDS'][mg_name]['loads']
	switch_name = microgridup_validation._microgrid_switch(data['MICROGRIDS'][mg_name])
	overrides = data['MICROGRIDS'][mg_name]['parameter_overrides']
	single_cost = float(overrides.get('singlePhaseRelayCost', data['singlePhaseRelayCost']))
	three_cost = float(overrides.get('threePhaseRelayCost', data['threePhaseRelayCost']))
	messages = set()
	mg_cost_csv_filename = f'mg_add_cost_{mg_name}.csv'
	with open(mg_cost_csv_filename, 'w', newline='') as outcsv:
		writer = csv.writer(outcsv)
		writer.writerow(['Microgrid','Location', 'Recommended Upgrade', 'Component Count', 'Cost Estimate ($)'])
		writer.writerow([mg_name, mg_name, 'Microgrid Design', '1', services['design']])
		writer.writerow([mg_name, mg_name, 'Microgrid Controls', '1', services['controls']])
		writer.writerow([mg_name, switch_name, 'SCADA disconnect switch', '1', services['switch']])
		for load in mg_loads:
			singles, threes = services['counts'][load.lower()]
			if min(singles, threes) < 0:
				raise ValueError(f'Negative load count for {load}.')
			if threes:
				writer.writerow([mg_name, load, '3-phase relay(s)', threes, round(three_cost * threes, 2)])
				messages.add('Supporting critical loads across microgrids assumes the ability to remotely disconnect 3-phase loads.')
			if singles:
				writer.writerow([mg_name, load, 'AMI disconnect meter(s)', singles, round(single_cost * singles, 2)])
				messages.add('Supporting critical loads across microgrids assumes an AMI metering system. If not currently installed, add budget for the creation of an AMI system.')
	prior = ''
	if path.exists('user_warnings.txt'):
		with open('user_warnings.txt') as file:
			prior = file.read()
	for message in sorted(messages):
		if message not in prior:
			microgridup._warn_user(message, logger)


def _get_microgrid_load_series(data, mg_name, reopt_dirname, logger):
	'''
	Return the full load series for the loads assigned to a specific microgrid.
	Falls back to the legacy REopt load shape file if the microgrid loads cannot be resolved.
	'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(mg_name, str)
	assert isinstance(reopt_dirname, str)
	assert isinstance(logger, logging.Logger)
	try:
		load_df = pd.read_csv('loads.csv')
		# Selecting the assigned meter names excludes any hour index.
		load_df.columns = load_df.columns.str.casefold()
		mg_loads = list(dict.fromkeys(str(name).casefold() for name in data['MICROGRIDS'][mg_name].get('loads', []) if name))
		missing = [name for name in mg_loads if name not in load_df.columns]
		if missing:
			raise ValueError(f'Missing load columns in loads.csv: {missing}')
		if mg_loads:
			load_series = load_df[mg_loads].astype(np.float64).sum(axis=1, skipna=False)
			if not np.isfinite(load_series).all():
				raise ValueError('Missing or nonfinite load readings in loads.csv')
			return load_series.clip(lower=0)
	except (OSError, KeyError, ValueError, TypeError) as e:
		microgridup._warn_user(f'Failed to calculate microgrid-specific load series for {mg_name}: {e}. Falling back to loadShape.csv.', logger)
	return pd.read_csv(reopt_dirname + '/loadShape.csv', header=None, dtype=np.float64)[0]


def _battery_installation(power_kw, energy_kwh, existing_kw, existing_kwh):
	'''Return new and in-service kW and kWh, matching _build_new_gen_ob_and_shape.'''
	if power_kw <= 0 and energy_kwh <= 0:
		# The design selects no storage.
		return 0, 0, 0, 0
	if power_kw > existing_kw:
		# A higher-power system replaces the old battery, which is taken out of service.
		return power_kw, energy_kwh, power_kw, energy_kwh
	if energy_kwh > existing_kwh:
		# Energy-only expansions have a second inverter rated like the existing one.
		return existing_kw, energy_kwh - existing_kwh, 2 * existing_kw, energy_kwh
	return 0, 0, existing_kw, existing_kwh


def _storage_upfront_rate(storage, financial, unit, year_field, fallback):
	"""Recover REopt's after-incentive purchase cost per kW or kWh."""
	rate = storage.get(f'net_present_cost_per_{unit}')
	if rate is None:
		return fallback
	# REopt's net present unit costs include future replacements. Existing
	# equipment avoids today's purchase but still requires those replacements.
	year = storage[year_field]
	if year < financial['analysis_years']:
		rate -= (storage[f'replace_cost_per_{unit}'] * (1 - financial['owner_tax_rate_fraction'])
			/ (1 + financial['owner_discount_rate_fraction']) ** year)
	return max(0, rate)


def _existing_generation_credits(reopt_dirname, output, battery_kw, battery_kwh, wind_kw):
	"""Gross and after-incentive credits for variable costs REopt charged for reused equipment."""
	if not (battery_kw or battery_kwh or wind_kw):
		return 0, 0
	# Match the capital breakdown when OMF omits a unit price. Use the
	# configured rate only for a missing field, preserving explicit zeros.
	configured = {}
	if path.isfile(f'{reopt_dirname}/allInputData.json'):
		with open(f'{reopt_dirname}/allInputData.json') as file:
			configured = json.load(file)

	def rate(key):
		return float(output.get(f'{key}1', configured.get(key, 0)))

	kw_rate = rate('batteryPowerCost')
	kwh_rate = rate('batteryCapacityCost')
	wind_rate = rate('windCost')
	gross = battery_kw * kw_rate + battery_kwh * kwh_rate + wind_kw * wind_rate
	# Prefer the optimizer's actual tax and incentive treatment. Older saved
	# projects may only have the configured investment tax credits available.
	inputs = {}
	if path.isfile(f'{reopt_dirname}/REoptInputs.json'):
		with open(f'{reopt_dirname}/REoptInputs.json') as file:
			inputs = json.load(file)
	scenario = inputs.get('s', {})
	storage = scenario.get('storage', {}).get('attr', {}).get('ElectricStorage', {})
	financial = scenario.get('financial', {})
	battery_factor = 1 - float(output.get('batteryItcFraction1', configured.get('batteryItcPercent', 0)))
	net_kw = _storage_upfront_rate(storage, financial, 'kw', 'inverter_replacement_year', kw_rate * battery_factor)
	net_kwh = _storage_upfront_rate(storage, financial, 'kwh', 'battery_replacement_year', kwh_rate * battery_factor)
	net_wind = inputs.get('cap_cost_slope', {}).get('Wind')
	if wind_kw and not isinstance(net_wind, (int, float)):
		wind_itc = float(configured.get('windItcPercent', 0))
		net_wind = wind_rate * (1 - wind_itc)
	net = battery_kw * net_kw + battery_kwh * net_kwh + (wind_kw * net_wind if wind_kw else 0)
	# Rounding and older outputs must never wipe out unrelated microgrid hardware costs.
	return (min(gross, max(0, output.get('initial_capital_costs1', 0))),
		min(net, max(0, output.get('initial_capital_costs_after_incentives1', 0))))


def _generation_financials(reopt_dirname, output, sizes, project_cost=0):
	"""Use the same equipment adjustments in the sizing tabs and project report."""
	new_kw, new_kwh, _, _ = _battery_installation(
		sizes['battery_pow_total'], sizes['battery_cap_total'],
		sizes['battery_pow_existing'], sizes['battery_cap_existing'])
	# REopt models all storage and wind as new. Credit only modeled
	# equipment that the project won't buy. An energy-only expansion may
	# require a larger inverter than modeled, making the kW adjustment negative.
	# REopt already handles existing PV and diesel.
	gross_credit, net_credit = _existing_generation_credits(
		reopt_dirname, output, sizes['battery_pow_total'] - new_kw,
		sizes['battery_cap_total'] - new_kwh, sizes['wind_size_total'] - sizes['wind_size_new'])
	return {
		'CapEx ($)': output['initial_capital_costs1'] + project_cost - gross_credit,
		'CapEx after Tax Incentives ($)': output['initial_capital_costs_after_incentives1'] + project_cost - net_credit,
		'Net Present Value ($)': output['savings1'] - project_cost + net_credit,
	}


def _microgrid_report_csv(data, mg_name, outputCsvName, logger):
	'''
	Generate a report on each microgrid

	:param data: the data
	:type data: MappingProxyType (an immutable dict)
	:param mg_name: the name of a microgrid
	:type mg_name: str
	:param outputCsvName: the name of the CSV that will contain all of the financial and energy data on a microgrid
	:type outputCsvName: str
	:param logger: a logger
	:type logger: Logger
	:rtype: None
	'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(mg_name, str)
	assert isinstance(outputCsvName, str)
	assert isinstance(logger, logging.Logger)
	microgrid = data['MICROGRIDS'][mg_name]
	reopt_dirname = f'reopt_{mg_name}'
	with open(f'{reopt_dirname}/allOutputData.json') as file:
		output_data = json.load(file)
	gen_sizes = _get_gen_ob_from_reopt(reopt_dirname, output_data)
	logger.warning('Generation sizes for %s: %s', mg_name, gen_sizes)
	solar_size_new = gen_sizes.get('solar_size_new')
	solar_size_existing = gen_sizes.get('solar_size_existing')
	fossil_size_new = gen_sizes.get('fossil_size_new')
	fossil_size_existing = gen_sizes.get('fossil_size_existing')
	wind_size_new = gen_sizes.get('wind_size_new')
	wind_size_existing = gen_sizes.get('wind_size_existing')
	battery_cap_total = gen_sizes.get('battery_cap_total')
	battery_cap_existing = gen_sizes.get('battery_cap_existing')
	battery_pow_total = gen_sizes.get('battery_pow_total')
	battery_pow_existing = gen_sizes.get('battery_pow_existing')
	battery_pow_new, battery_cap_new, installed_kw, _ = _battery_installation(
		battery_pow_total, battery_cap_total, battery_pow_existing, battery_cap_existing)
	total_gen = (fossil_size_existing + fossil_size_new + solar_size_existing + solar_size_new
		+ installed_kw + wind_size_existing + wind_size_new)
	mg_add_cost = pd.read_csv(f'mg_add_cost_{mg_name}.csv')['Cost Estimate ($)'].sum()
	financials = _generation_financials(reopt_dirname, output_data, gen_sizes, mg_add_cost)
	year_one_OM = output_data.get('yearOneOMCostsBeforeTax1', 0)
	# Match the portfolio totals to REopt's Site results even if the cached
	# OMF summary omits these fields. Missing metrics are distinct from zero.
	site, _ = microgridup._annual_results(mg_name)
	emissions = site.get('annual_emissions_tonnes_CO2', output_data.get('yearOneEmissionsTons1'))
	baseline = site.get('annual_emissions_tonnes_CO2_bau', output_data.get('yearOneEmissionsTonsBAU1'))
	year_one_emissions_reduced = output_data.get('yearOneEmissionsReducedPercent1')
	if baseline is not None:
		year_one_emissions_reduced = 100 * (baseline - emissions) / baseline if baseline and emissions is not None else None
	fraction = site.get('onsite_and_grid_renewable_energy_fraction_of_total_load')
	renewable = 100 * fraction if fraction is not None else output_data.get('yearOnePercentRenewable1')
	load_series = _get_microgrid_load_series(data, mg_name, reopt_dirname, logger)
	critical_load_series = pd.read_csv(reopt_dirname + '/criticalLoadShape.csv', header=None, dtype=np.float64)[0]
	csv_data = (
		('Microgrid Name', mg_name),
		('Generation Bus', microgrid["gen_bus"]),
		('Minimum 1 hr Load (kW)', microgridup._report_power(load_series.min())),
		('Average 1 hr Load (kW)', microgridup._report_power(load_series.mean())),
		('Average Daytime 1 hr Load (kW)', microgridup._report_power(np.average(np.average(np.array(np.split(load_series.to_numpy(), 365))[:, 9:17], axis=1)))),
		('Maximum 1 hr Load (kW)', microgridup._report_power(load_series.max())),
		('Minimum 1 hr Critical Load (kW)', microgridup._report_power(critical_load_series.min())),
		('Average 1 hr Critical Load (kW)', microgridup._report_power(critical_load_series.mean())),
		('Average Daytime 1 hr Critical Load (kW)', microgridup._report_power(np.average(np.average(np.array(np.split(critical_load_series.to_numpy(), 365))[:, 9:17], axis=1)))),
		('Maximum 1 hr Critical Load (kW)', microgridup._report_power(critical_load_series.max())),
		('Existing Fossil Generation (kW)', microgridup._report_power(fossil_size_existing)),
		('New Fossil Generation (kW)', microgridup._report_power(fossil_size_new)),
		# "Diesel Fuel Used During Outage (gal)",
		('Existing Solar (kW)', microgridup._report_power(solar_size_existing)),
		('New Solar (kW)', microgridup._report_power(solar_size_new)),
		('Existing Battery Power (kW)', microgridup._report_power(battery_pow_existing)),
		('Existing Battery Energy Storage (kWh)', microgridup._report_power(battery_cap_existing)),
		('New Battery Power (kW)', microgridup._report_power(battery_pow_new)),
		('New Battery Energy Storage (kWh)', microgridup._report_power(battery_cap_new)),
		('Existing Wind (kW)', microgridup._report_power(wind_size_existing)),
		('New Wind (kW)', microgridup._report_power(wind_size_new)),
		('Total Generation on Microgrid (kW)', microgridup._report_power(total_gen)),
		('Renewable Generation (% of Annual kWh)', round(renewable) if renewable is not None else None),
		('Emissions (Yr 1 Tons CO2)', round(emissions) if emissions is not None else None),
		('Emissions Reduction (Yr 1 % CO2)', round(year_one_emissions_reduced) if year_one_emissions_reduced is not None else None),
		('Average Outage Survived (h)', round(output_data.get(f'avgOutage1')) if output_data.get(f'avgOutage1') is not None else None),
		('O+M Costs (Yr 1 $ before tax)', round(year_one_OM)),
		*((label, round(value)) for label, value in financials.items()))
	with open(outputCsvName, 'w', newline='') as outcsv:
		writer = csv.writer(outcsv)
		writer.writerows(zip(*csv_data))


def _get_gen_ob_from_reopt(reopt_dirname, reopt_out=None):
	'''
	Get generator objects from REopt. Calculate new gen sizes. Returns all gens in a dictionary.
	TODO: To implement multiple same-type existing generators within a single microgrid, will need to implement searching the tree of FULL_NAME to
	find kw ratings of existing gens

	:param reopt_dirname: the name of the REopt directory
	:type reopt_dirname: str
	:return: a dict of the amounts of all new and existing generation types
	:rtype: dict
	'''
	assert isinstance(reopt_dirname, str)
	if reopt_out is None:
		with open(reopt_dirname + '/allOutputData.json') as file:
			reopt_out = json.load(file)
	mg_num = 1
	gen_sizes = {}
	'''	Notes: Existing solar and diesel are supported natively in REopt.
		SIDE EFFECTS: If additional kwh but not additional kw above existing battery kw is recommended by REopt,
		 gen_sizes will show new batteries with kwh>0 but kw = 0. Is this side effect handled?'''
	solar_size_total = reopt_out.get(f'sizePV{mg_num}', 0.0)
	solar_size_existing = reopt_out.get(f'sizePVExisting{mg_num}', 0.0)
	solar_size_new = max(0.0, solar_size_total - solar_size_existing)
	wind_size_total = reopt_out.get(f'sizeWind{mg_num}', 0.0)
	wind_size_existing = reopt_out.get(f'windExisting{mg_num}', 0.0)
	if wind_size_total - wind_size_existing > 0:
		wind_size_new = wind_size_total - wind_size_existing
	else:
		wind_size_new = 0.0
	# calculate additional diesel to be added to existing diesel gen (if any) to adjust kW based on diesel_sizing()
	fossil_size_total = reopt_out.get(f'sizeDiesel{mg_num}', 0.0)
	fossil_size_existing = reopt_out.get(f'sizeDieselExisting{mg_num}', 0.0)
	if fossil_size_total - fossil_size_existing > 0:
		fossil_size_new = fossil_size_total - fossil_size_existing
	else:
		fossil_size_new = 0.0
	# print('get_gen_ob_from_reopt() fossil_size_new:', fossil_size_new)
	# battery capacity refers to the amount of energy that can be stored (kwh)
	battery_cap_total = reopt_out.get(f'capacityBattery{mg_num}', 0.0)
	battery_cap_existing = reopt_out.get(f'batteryKwhExisting{mg_num}', 0.0)
	if battery_cap_total - battery_cap_existing > 0:
		battery_cap_new = battery_cap_total - battery_cap_existing
	else:
		battery_cap_new = 0.0 #TO DO: update logic here to make run more robust to oversized existing battery generation
	# battery power refers to the power rating of the battery's inverter (kw)
	battery_pow_total = reopt_out.get(f'powerBattery{mg_num}', 0.0)
	battery_pow_existing = reopt_out.get(f'batteryKwExisting{mg_num}', 0.0)
	if battery_pow_total - battery_pow_existing > 0:
		battery_pow_new = battery_pow_total - battery_pow_existing
	else:
		battery_pow_new = 0.0 #TO DO: Fix logic so that new batteries cannot add kwh without adding kw
	gen_sizes.update({'solar_size_total':solar_size_total,'solar_size_existing':solar_size_existing, 'solar_size_new':solar_size_new, \
		'wind_size_total':wind_size_total, 'wind_size_existing':wind_size_existing, 'wind_size_new':wind_size_new, \
		'fossil_size_total':fossil_size_total, 'fossil_size_existing':fossil_size_existing, 'fossil_size_new':fossil_size_new, \
		'battery_cap_total':battery_cap_total, 'battery_cap_existing':battery_cap_existing, 'battery_cap_new':battery_cap_new, \
		'battery_pow_total':battery_pow_total, 'battery_pow_existing':battery_pow_existing, 'battery_pow_new':battery_pow_new})
	return gen_sizes


def _warn_voltage_excursions(samples, channels, low, high):
	"""Summarize the post-design hourly run separately from the hosting snapshot."""
	values = samples.filter(items=channels)
	outside = ((values < low) | (values > high)).any(axis=1)
	if not outside.any():
		return
	problems = samples.loc[outside]
	details = []
	for label, series, limit, direction in (('minimum', values.min(axis=1), low, -1),
			('maximum', values.max(axis=1), high, 1)):
		row = (direction * series).idxmax()
		if direction * (series[row] - limit) > 0:
			channel = (direction * values.loc[row]).idxmax()
			name = samples.at[row, 'Name'].removeprefix('monload-')
			details.append(f"{label} {series[row]:.4f} pu at {name} {channel}, hour {samples.at[row, 'hour']}")
	microgridup._warn_user(
		f"Grid-connected load voltage outside {low}–{high} pu in {problems.hour.nunique()} "
		f"of {samples.hour.nunique()} simulated hours ({', '.join(details)}).", logging.getLogger(__name__))


def _make_chart(csvName, category_name, x, y_list, year, qsts_steps, chart_name, y_axis_name, ansi_bands=False, expected=None):
	''' Charting outputs.
	y_list is a list of column headers from csvName including all possible phases
	category_name is the column header for the names of the monitoring object in csvName
	x is the column header of the timestep in csvName
	chart_name is the name of the chart to be displayed'''
	gen_data = pd.read_csv(csvName)
	start = pd.Timestamp(f'{year}-01-01')
	low, high = .95, 1.05
	if ansi_bands:
		y_list = [*y_list, 'V1-2(PU)', 'V1-3(PU)', 'V2-3(PU)']
		_warn_voltage_excursions(gen_data, y_list, low, high)
	capacitors = 'Type' in gen_data and gen_data['Type'].eq('Capacitor').any()
	taps = 'Type' in gen_data and gen_data['Type'].eq('Transformer').any()
	# Use the channels OpenDSS actually measured. The implicit circuit
	# source need not appear in the input tree, and missing phases are NaN.
	data = []
	expected = expected or {}
	unavailable = sorted(expected.keys() - set(gen_data[category_name]))
	for ob_name, this_series in gen_data.groupby(category_name, sort=False):
		times = pd.to_datetime(this_series[x] - 1, unit='h', origin=start)
		is_cap = capacitors and this_series['Type'].iloc[0] == 'Capacitor'
		channels = y_list
		if is_cap:
			# OMF stores the first capacitor step in the tap column.
			this_series = this_series.rename(columns={'Tap(pu)': 'Step_1'})
			channels = [col for col in this_series if col.startswith('Step_')]
		channels = [col for col in channels if col in this_series and this_series[col].notna().any()]
		# OMF intentionally leaves other phases empty. A gap within a
		# measured channel, a lost live phase, or a repeated hour is different.
		if (not channels or not complete_hours(this_series[x], qsts_steps)
				or not expected.get(ob_name, set()).issubset(channels)
				or not np.isfinite(this_series[channels].to_numpy()).all()):
			unavailable.append(ob_name)
		for y_name in channels:
			values = this_series[y_name]
			value = '%{y}'  # Preserve the axis labels for capacitor step states.
			if '(pu)' in y_name.lower():
				value = '%{y:.4f} pu'
			elif '(kw)' in y_name.lower():
				value = '%{y:,.4~f} kW'
			name = ob_name + '_' + y_name
			if ansi_bands and ((values < low) | (values > high)).any():
				name += f' [outside {low}–{high} pu]'
			data.append(go.Scatter(
				x=times, y=-values if ob_name.startswith('mongenerator-') else values,
				name=name, yaxis='y2' if is_cap and taps else 'y',
				hovertemplate='%{x}<br>%{fullData.name} · ' + value + '<extra></extra>',
				line_shape='hv' if is_cap or taps else 'linear',
				hoverlabel=dict(namelength=-1)
			))
	layout = go.Layout(title=chart_name, xaxis=dict(title="Date", hoverformat='%b %d, %Y · %H:%M'),
		yaxis=dict(title=y_axis_name),
		font=dict(family="sans-serif", color="black"), legend=dict(orientation='h'))
	if capacitors:
		state = dict(title='Step state', tickvals=[0, 1], ticktext=['Off', 'On'], range=[-.1, 1.1])
		if taps:
			# Keep binary states off the per-unit tap axis, sharing only time.
			layout.update(title='Regulator taps and capacitor steps', xaxis=dict(anchor='y2'),
				yaxis=dict(title='Tap (pu)', domain=[.45, 1]), yaxis2=dict(**state, domain=[0, .32]))
		else:
			layout.update(title='Capacitor steps', yaxis=state)
	if unavailable:
		microgridup._warn_user(f'{chart_name} readings are incomplete or unavailable for ' + ', '.join(unavailable) + '.',
			logging.getLogger(__name__))
		count = len(unavailable)
		note = f"{count} monitor{'s' if count > 1 else ''} incomplete or unavailable. See Overview for details."
		layout.update(title=f'{layout.title.text}<br><sup>{note}</sup>')
	fig = go.Figure(data, layout)

	if ansi_bands and data:
		for limit in (low, high):
			fig.add_shape(type='line', x0=start, x1=start + datetime.timedelta(hours=qsts_steps),
				y0=limit, y1=limit, line=dict(color='Red', width=3, dash='dashdot'))
	style_chart(fig)
	out_name = f'{csvName}.plot.html'
	plotly.offline.plot(fig, filename=out_name, include_plotlyjs=project_plotlyjs(out_name), auto_open=False)


def _tests():
	from tests.smoke_projects import check_hosting_cap
	return check_hosting_cap()


if __name__ == '__main__':
	_tests()
