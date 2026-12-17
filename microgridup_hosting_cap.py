import csv, json, os, datetime, logging
from types import MappingProxyType
from os import path
import pandas as pd
import numpy as np
import plotly
import plotly.graph_objects as go
from omf.solvers import opendss
from omf.solvers.opendss import dssConvert
import omf.models
import microgridup
from microgridup_qsts import load_kvar_profile, normalize_monitors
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


def gen_powerflow_results(YEAR, QSTS_STEPS, logger):
	''' Generate full powerflow results on a given circuit. '''
	CIRCUIT_FILE = 'circuit_plus_mgAll.dss'
	print('QSTS with ', CIRCUIT_FILE, 'AND CWD IS ', os.getcwd())
	logger.warning(f'QSTS with {CIRCUIT_FILE} AND CWD IS {os.getcwd()}')
	opendss.newQstsPlot(CIRCUIT_FILE,
		stepSizeInMinutes=60,
		numberOfSteps=QSTS_STEPS,
		keepAllFiles=False,
		actions={},
		filePrefix='timeseries')
	normalize_monitors('timeseries', dssConvert.dssToTree(CIRCUIT_FILE))
	if os.path.exists(f'timeseries_gen.csv'):
		_make_chart('timeseries_gen.csv', CIRCUIT_FILE, 'Name', 'hour', ['P1(kW)','P2(kW)','P3(kW)'], YEAR, QSTS_STEPS, "Generator Output", "Average hourly kW")
	_make_chart('timeseries_load.csv', CIRCUIT_FILE, 'Name', 'hour', ['V1(PU)','V2(PU)','V3(PU)'], YEAR, QSTS_STEPS, "Load Voltage", "PU", ansi_bands = True)
	_make_chart('timeseries_source.csv', CIRCUIT_FILE, 'Name', 'hour', ['P1(kW)','P2(kW)','P3(kW)'], YEAR, QSTS_STEPS, "Voltage Source Output", "Average hourly kW")
	if os.path.exists('timeseries_control.csv'):
		_make_chart('timeseries_control.csv', CIRCUIT_FILE, 'Name', 'hour', ['Tap(pu)'], YEAR, QSTS_STEPS, "Tap Position", "PU")


def get_microgrid_existing_generation_dict(microgrid):
	'''
	:param microgrid: a micrgorid
	:type microgrid: MappingProxyType (an immutable dict)
	:return: a dict of floats which describe amounts of existing generation by category
	:rtype: dict
	'''
	assert isinstance(microgrid, MappingProxyType)
	tree = dssConvert.dssToTree('circuit.dss')
	load_map = {x.get('object',''):i for i, x in enumerate(tree)}
	solar_kw_existing = []
	fossil_kw_existing = []
	battery_kw_existing = []
	battery_kwh_existing = []
	wind_kw_existing = []
	for gen_ob in microgrid['gen_obs_existing']:
		if gen_ob.startswith('solar_'):
			solar_kw_existing.append(float(tree[load_map[f'generator.{gen_ob}']].get('kw')))
		elif gen_ob.startswith('fossil_'):
			fossil_kw_existing.append(float(tree[load_map[f'generator.{gen_ob}']].get('kw')))
		elif gen_ob.startswith('wind_'):
			wind_kw_existing.append(float(tree[load_map[f'generator.{gen_ob}']].get('kw')))
		elif gen_ob.startswith('battery_'):
			battery_kw_existing.append(float(tree[load_map[f'storage.{gen_ob}']].get('kwrated')))
			battery_kwh_existing.append(float(tree[load_map[f'storage.{gen_ob}']].get('kwhrated')))
	return {
		'battery_kw_existing': 0.0 if len(battery_kw_existing) == 0 else sum(battery_kw_existing),
		'battery_kwh_existing': 0.0 if len(battery_kwh_existing) == 0 else sum(battery_kwh_existing),
		'solar_kw_existing': 0.0 if len(solar_kw_existing) == 0 else sum(solar_kw_existing),
		'wind_kw_existing': 0.0 if len(wind_kw_existing) == 0 else sum(wind_kw_existing),
		'fossil_kw_existing': 0.0 if len(fossil_kw_existing) == 0 else sum(fossil_kw_existing)}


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
	for ob in evil_glm.values():
		ob_name = ob.get('name','')
		ob_type = ob.get('object','')
		# pull out long and lat of the gen_bus
		if ob_type == "bus" and ob_name == microgrid['gen_bus']:
			try:
				ob_lat = float(ob['latitude'])
				ob_long = float(ob['longitude'])
				return (ob_lat, ob_long)
			except:
				raise Exception("Couldn't determine microgrid latitude and longitude.")
	raise Exception("Couldn't determine microgrid latitude and longitude.")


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
	load_df = microgridup_validation.read_meter_loads('loads.csv')
	# - Instead of testing each bus up to 50000 kW, just test up to 4x the peak load across all meters to speed up the calculation
	all_input_data['traditionalHCMaxTestkw'] = load_df.apply(np.max).sum() * 4
	with open('hosting_capacity/allInputData.json', 'w') as f:
		json.dump(all_input_data, f, indent=4)
	cwd = os.getcwd()
	omf.models.__neoMetaModel__.runForeground(f'{os.getcwd()}/hosting_capacity')
	# - IDK why running hostingCapacity.py changes working directories, but change it back
	os.chdir(cwd)
	with open('hosting_capacity/allOutputData.json') as f:
		data = json.load(f)
	# - Organize graph data
	kw_capacity_per_bus = data['modelBasedHCResults']
	tree = dssConvert.dssToTree('circuit.dss')
	kw_load_and_gen_per_bus = {}
	for d in tree:
		if d.get('object', '').startswith('load.'):
			bus_name = d['bus1'].split('.')[0]
			if kw_load_and_gen_per_bus.get(bus_name) is None:
				kw_load_and_gen_per_bus[bus_name] = {'load': float(d['kw']), 'generation': 0}
			else:
				kw_load_and_gen_per_bus[bus_name]['load'] += float(d['kw'])
		if d.get('object', '').startswith('generator'):
			bus_name = d['bus1'].split('.')[0]
			if kw_load_and_gen_per_bus.get(bus_name) is None:
				kw_load_and_gen_per_bus[bus_name] = {'generation': float(d['kw']), 'load': 0}
			else:
				kw_load_and_gen_per_bus[bus_name]['generation'] += float(d['kw'])
	# - Create graph
	df = pd.DataFrame(kw_capacity_per_bus)
	df['load_kw'] = df.apply(lambda row: kw_load_and_gen_per_bus[row['bus']].get('load', 0), axis=1)
	df['generation_kw'] = df.apply(lambda row: kw_load_and_gen_per_bus[row['bus']].get('generation', 0), axis=1)
	non_violation_rows = df[(df['thermally_limited'] == False) & (df['voltage_limited'] == False)]
	voltage_limited_rows = df[(df['thermally_limited'] == False) & (df['voltage_limited'] == True)]
	thermally_limited_rows = df[(df['thermally_limited'] == True) & (df['voltage_limited'] == False)]
	duel_violation_rows = df[(df['thermally_limited'] == True) & (df['voltage_limited'] == True)]
	fig = go.Figure(data=[
		go.Bar(name='Bus Existing kW Load', x=df['bus'], y=df['load_kw'], marker_color='purple', hovertemplate='<br>'.join(['bus: %{x}', 'Bus Existing kW Load: %{y}'])),
		go.Bar(name='Bus Existing kW Generation', x=df['bus'], y=df['generation_kw'], marker_color='blue', hovertemplate='<br>'.join(['bus: %{x}', 'Bus Existing kW Generation: %{y}'])),
		go.Bar(name='Bus Max kW Capacity', x=non_violation_rows['bus'], y=non_violation_rows['max_kw'], marker_color='green', hovertemplate='<br>'.join(['bus: %{x}', 'Bus Max kW Capacity: %{y}'])),
		go.Bar(name='Bus Voltage Violation kW', x=voltage_limited_rows['bus'], y=voltage_limited_rows['max_kw'], marker_color='yellow', hovertemplate='<br>'.join(['bus: %{x}', 'Bus Voltage Violation kW: %{y}'])),
		go.Bar(name='Bus Thermal Violation kW', x=thermally_limited_rows['bus'], y=thermally_limited_rows['max_kw'], marker_color='orange', hovertemplate='<br>'.join(['bus: %{x}', 'Bus Thermal Violation kW: %{y}'])),
		go.Bar(name='Bus Voltage and Thermal Violation kW', x=duel_violation_rows['bus'], y=duel_violation_rows['max_kw'], marker_color='red', hovertemplate='<br>'.join(['bus: %{x}', 'Bus Voltage and Thermal Violation kW: %{y}']))])
	fig.update_layout(
		title='Traditional Hosting Capacity By Bus',
		font=dict(family="sans-serif",
		color="black"),
		xaxis_title='Bus Name',
		yaxis_title='kW',
		legend=dict(orientation='h'))
	fig.write_html('hosting_capacity/traditionalGraphData.html')
	# - Create table
	html = (
        '<html>'
            '<head>'
                '<link rel="stylesheet" href="/static/microgridup.css">'
            '</head>'
            '<body>'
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
	existing = microgrid['gen_obs_existing']
	tree = {ob.get('object'): ob for ob in dssConvert.dssToTree(dss_filename)}
	new_objects = []
	shapes = {}
	if any(sizes[key] > 0 for key in ('solar_size_new', 'fossil_size_new', 'wind_size_new', 'battery_pow_new', 'battery_cap_new')):
		rating = _mg_phase_and_kv(data, mg_name, dss_filename, logger)
		connection = {
			'bus1': f'{gen_bus}.{".".join(rating["phases"])}',
			'phases': len(rating['phases']), 'kv': rating['kv'],
		}

	# Split each fuel's aggregate dispatch once, by installed nameplate kW.
	# REopt may select less than the installed capacity (in particular, wind).
	for kind, tech, properties in (
		('solar', 'PV', {'pf': '1'}),
		('fossil', 'Diesel', {'xdp': '0.27', 'xdpp': '0.2', 'h': '2'}),
		('wind', 'Wind', {'pf': '1'}),
	):
		ratings = {name: float(tree[f'generator.{name}']['kw'])
			for name in existing if name.startswith(kind + '_')}
		added_kw = sizes[f'{kind}_size_new']
		if added_kw > 0:
			name = f'{kind}_{gen_bus}'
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
	batteries = {name: float(tree[f'storage.{name}']['kwrated'])
		for name in existing if name.startswith('battery_')}
	dispatch = np.zeros(8760)
	if power_kw > 0:
		dispatch = _dispatch_series(output, 'powerBatteryToLoad1')
		for source in ('Grid', 'PV', 'Diesel', 'Wind'):
			dispatch -= _dispatch_series(output, f'power{source}ToBattery1', optional=True)

	replacement = sizes['battery_pow_new'] > 0
	# A zero grid-connected schedule can mean standby service. Retire existing
	# batteries only when the design replaces them or selects no storage.
	retired_batteries = set(batteries) if replacement or (installed_kw == 0 and installed_kwh == 0) else set()
	if new_kw > 0:
		name = f'battery_{gen_bus}'
		new_objects.append({
			'!CMD': 'new', 'object': f'storage.{name}', **connection, 'kwrated': str(new_kw),
			'dispmode': 'follow', 'kwhstored': str(new_kwh), 'kwhrated': str(new_kwh),
			'%charge': '100', '%discharge': '100', '%effcharge': '96',
			'%effdischarge': '96', '%idlingkw': '0',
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
	tree = dssConvert.dssToTree(dss_filename)
	microgrid = data['MICROGRIDS'][mg_name]
	mg_loads = microgrid['loads']
	load_phase_list = []
	gen_bus_kv_list = []
	load_map = {x.get('object',''):i for i, x in enumerate(tree)}
	for load_name in mg_loads:
		ob = tree[load_map[f'load.{load_name}']]
		# print("mg_phase_and_kv ob:", ob)
		bus_name = ob.get('bus1','')
		# OpenDSS numbers implicit bus nodes from 1. Exclude the wye neutral.
		phase_count = int(ob.get('phases', 3))
		terminals = phase_count + int(phase_count < 3 and ob.get('conn', '').startswith('d'))
		load_phases = bus_name.split('.')[1:1 + terminals] or [str(i + 1) for i in range(phase_count)]
		for phase in load_phases:
			if phase != '0' and phase not in load_phase_list:
				load_phase_list.append(phase)
		# set the voltage for the gen_bus and check that all loads match in voltage
		load_kv = ob.get('kv','')
		# append all new load_kv's to the list
		if load_kv not in gen_bus_kv_list:
			gen_bus_kv_list.append(load_kv)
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
	gen_bus = microgrid['gen_bus']
	if not 1 <= len(load_phase_list) <= 3:
		raise ValueError(f'Cannot determine one to three phases for microgrid {mg_name} at bus {gen_bus}.')
	# OMF reports line-to-neutral kV. OpenDSS Generator and Storage require
	# line-to-line kV for two or three phases, even with a wye connection.
	kv_ln = opendss.get_bus_kv_mappings(dss_filename).get(gen_bus.lower())
	if kv_ln is None or not np.isfinite(kv_ln) or kv_ln <= 0:
		raise ValueError(f'No valid base voltage for microgrid {mg_name} at bus {gen_bus}. Check the circuit voltage bases.')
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
	tree = dssConvert.dssToTree(input_dss_filename)
	# make a list of names all existing loadshape objects
	load_map = {x.get('object',''):i for i, x in enumerate(tree)}
	bus_list_pos = -1
	for i, ob in enumerate(tree):
		if ob.get('!CMD','') == 'makebuslist':
			bus_list_pos = i
	for ob in gen_obs:
		tree.insert(bus_list_pos, ob)
	load_map = {x.get('object',''):i for i, x in enumerate(tree)}
	# Gather loadshapes and generator duties.
	try:
		gen_df = pd.read_csv('generation.csv')
	except Exception:
		# - This microgrid has no new or existing generation objects (probably because there were no critical loads in the microgrid), so
		#   "generation.csv" is empty
		gen_df = pd.DataFrame()
	load_df = pd.read_csv('loads.csv')
	load_df.columns = [str(x).lower() for x in load_df.columns]
	# get 1kw reference loadshapes for solar and wind existing gens that are outside of 'microgrid'
	ref_df = pd.read_csv('production_factor_series.csv')
	shape_insert_list = {}
	ob_deletion_list = []
	for i, ob in enumerate(tree):
		ob_string = ob.get('object','')
		# reset shape_data to be blank before every run of the loop
		shape_data = None
		# insert loadshapes for load objects
		if ob_string.startswith('load.'):
			ob_name = ob_string[5:]
			shape_data = load_df[ob_name]
			shape_name = ob_name + '_shape'
			ob['yearly'] = shape_name
			# check to make sure no duplication of loadshapes in DSS file
			if f'loadshape.{shape_name}' not in load_map:
				shape_insert_list[i] = {
					'!CMD': 'new',
					'object': f'loadshape.{shape_name}',
					'npts': f'{len(shape_data)}',
					'interval': '1',
					'useactual': 'yes',
					'mult': f'{list(shape_data)}'.replace(' ','')
				}
				qmult = load_kvar_profile(ob, shape_data)
				if qmult is not None:
					shape_insert_list[i]['qmult'] = qmult
		# insert loadshapes for generator objects
		elif ob_string.startswith('generator.'):
			# print("1_gen:", ob)
			ob_name = ob_string[10:]
			# print('ob_name:', ob_name)
			shape_name = ob_name + '_shape'
			# insert loadshape for existing generators
			if ob_name.endswith('_existing'):
				# TODO: if actual production loadshape is available for a given object, insert it, else use synthetic loadshapes as defined here
				# if object is outside of microgrid and without a loadshape, give it a valid production loadshape for solar and wind or a loadshape of zeros for fossil
				if ob_name not in microgrid['gen_obs_existing'] and f'loadshape.{shape_name}' not in load_map:
					if ob_name.startswith('fossil_'):
						ob['yearly'] = shape_name
						shape_insert_list[i] = {
							'!CMD': 'new',
							'object': f'loadshape.{shape_name}',
							'npts': '8760',
							'interval': '1',
							'useactual': 'yes',
							'mult': f'{[0.0] * 8760}'.replace(' ','')
						}
					elif ob_name.startswith('solar_'):
						ob['yearly'] = shape_name
						shape_data = ref_df['pv_production_factor_series'] * float(ob['kw'])  # enable when using gen_existing_ref_shapes()
						shape_insert_list[i] = {
							'!CMD': 'new',
							'object': f'loadshape.{shape_name}',
							'npts': '8760',
							'interval': '1',
							'useactual': 'yes',
							'mult': f'{list(shape_data)}'.replace(' ','')
						}
					elif ob_name.startswith('wind_'):
						ob['yearly'] = shape_name
						shape_data = ref_df['wind_production_factor_series'] * float(ob['kw']) # enable when using gen_existing_ref_shapes()
						shape_insert_list[i] = {
							'!CMD': 'new',
							'object': f'loadshape.{shape_name}',
							'npts': '8760',
							'interval': '1',
							'useactual': 'yes',
							'mult': f'{list(shape_data)}'.replace(' ','')
						}
					#TODO: build in support for all other generator types (CHP)
				# if generator object is located in the microgrid, insert new loadshape object
				elif ob_name in microgrid['gen_obs_existing']:
					# print("4_gen:", ob)
					# if loadshape object already exists, overwrite the 8760 hour data in ['mult']
					# ASSUMPTION: Existing generators will be reconfigured to be controlled by new microgrid
					if f'loadshape.{shape_name}' in load_map:
						j = load_map.get(f'loadshape.{shape_name}') # indexes of load_map and tree match
						shape_data = gen_df[ob_name]
						tree[j]['mult'] = f'{list(shape_data)}'.replace(' ','')
					else:
						ob['yearly'] = shape_name
						shape_data = gen_df[ob_name]
						shape_insert_list[i] = {
							'!CMD': 'new',
							'object': f'loadshape.{shape_name}',
							'npts': f'{len(shape_data)}',
							'interval': '1',
							'useactual': 'yes',
							'mult': f'{list(shape_data)}'.replace(' ','')
						}
			# insert loadshape for new generators with shape_data in generation.csv
			elif f'loadshape.{shape_name}' not in load_map:
				ob['yearly'] = shape_name
				shape_data = gen_df[ob_name]
				shape_insert_list[i] = {
					'!CMD': 'new',
					'object': f'loadshape.{shape_name}',
					'npts': f'{len(shape_data)}',
					'interval': '1',
					'useactual': 'yes',
					'mult': f'{list(shape_data)}'.replace(' ','')
				}
		# insert loadshapes for storage objects
		elif ob_string.startswith('storage.'):
			ob_name = ob_string[8:]
			shape_name = ob_name + '_shape'
			# TODO: if actual power production loadshape is available for a given storage object, insert it, else use synthetic loadshapes as defined here
			if ob_name.endswith('_existing'):
				# if object is outside of microgrid and without a loadshape, give it a loadshape of zeros
				if ob_name not in microgrid['gen_obs_existing'] and f'loadshape.{shape_name}' not in load_map:
					ob['yearly'] = shape_name
					shape_insert_list[i] = {
						'!CMD': 'new',
						'object': f'loadshape.{shape_name}',
						'npts': '8760',
						'interval': '1',
						'useactual': 'no',
						'mult': f'{list([0.0] * 8760)}'.replace(' ','')
					}
				elif ob_name in microgrid['gen_obs_existing']:
					# Storage FOLLOW uses signed fractions of kWrated, not actual kW.
					ob.update({'dispmode': 'follow', 'yearly': shape_name, '%idlingkw': '0'})
					if ob_name in retired_batteries:
						ob_deletion_list.append(ob_string)
					# Overwrite any placeholder profile added while processing earlier microgrids.
					# ASSUMPTION: Existing generators in gen_obs_existing will be reconfigured to be controlled by new microgrid
					elif f'loadshape.{shape_name}' in load_map:
						# print("4b_storage:", ob_name)
						j = load_map.get(f'loadshape.{shape_name}') # indexes of load_map and tree match
						shape_data = gen_df[ob_name]
						# print(shape_name, 'shape_data:', shape_data.head(20))
						tree[j]['useactual'] = 'no'
						tree[j]['mult'] = f'{list(shape_data)}'.replace(' ','')
						# print(shape_name, "tree[j]['mult']:", tree[j]['mult'][:20])
						# print("4a_storage achieved insert")
					else:
						# print("4c_storage:", ob_name)
						ob['yearly'] = shape_name
						shape_data = gen_df[ob_name]
						shape_insert_list[i] = {
							'!CMD': 'new',
							'object': f'loadshape.{shape_name}',
							'npts': f'{len(shape_data)}',
							'interval': '1',
							'useactual': 'no',
							'mult': f'{list(shape_data)}'.replace(' ','')
						}
			# insert loadshapes for new storage objects with shape_data in generation.csv
			elif f'loadshape.{shape_name}' not in load_map:
				# print("5_storage", ob_name)
				shape_data = gen_df[ob_name]
				ob['yearly'] = shape_name
				shape_insert_list[i] = {
					'!CMD': 'new',
					'object': f'loadshape.{shape_name}',
					'npts': f'{len(shape_data)}',
					'interval': '1',
					'useactual': 'no',
					'mult': f'{list(shape_data)}'.replace(' ','')
				}
	# Do shape insertions at proper places
	for key in shape_insert_list:
		min_pos = min(shape_insert_list.keys())
		tree.insert(min_pos, shape_insert_list[key])
	# Delete unused existing battery objects and their loadshapes from the tree
	load_map = {x.get('object',''):i for i, x in enumerate(tree)}
	for ob_string in ob_deletion_list:
		i = load_map.get(ob_string)
		del tree[i]
		load_map = {x.get('object',''):i for i, x in enumerate(tree)}
		ob_name = ob_string[8:]
		shape_name = ob_name + '_shape'
		if f'loadshape.{shape_name}' in load_map:
			j = load_map.get(f'loadshape.{shape_name}')
			del tree[j]
			load_map = {x.get('object',''):i for i, x in enumerate(tree)}	
	# Write new DSS file.
	dssConvert.treeToDss(tree, output_dss_filename)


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
	SCADA_COST = 50000
	MG_CONTROL_COST = 100000
	MG_DESIGN_COST = 100000
	mg_loads = data['MICROGRIDS'][mg_name]['loads']
	switch_name = data['MICROGRIDS'][mg_name]['switch']
	overrides = data['MICROGRIDS'][mg_name]['parameter_overrides']
	single_cost = float(overrides.get('singlePhaseRelayCost', data['singlePhaseRelayCost']))
	three_cost = float(overrides.get('threePhaseRelayCost', data['threePhaseRelayCost']))
	tree = dssConvert.dssToTree(dss_filename)
	load_map = {ob.get('object', '').lower(): ob for ob in tree}
	composites = {}
	if 'jsCircuitModel' in data:
		for encoded in json.loads(data['jsCircuitModel']):
			element = json.loads(encoded)
			if 'singlePhaseLoadCount' in element or 'threePhaseLoadCount' in element:
				composites[element['name'].lower()] = element
	messages = set()
	mg_cost_csv_filename = f'mg_add_cost_{mg_name}.csv'
	with open(mg_cost_csv_filename, 'w', newline='') as outcsv:
		writer = csv.writer(outcsv)
		writer.writerow(['Microgrid','Location', 'Recommended Upgrade', 'Component Count', 'Cost Estimate ($)'])
		writer.writerow([mg_name, mg_name, 'Microgrid Design', '1', MG_DESIGN_COST])
		writer.writerow([mg_name, mg_name, 'Microgrid Controls', '1', MG_CONTROL_COST])
		# for switch in switch_name: # TO DO: iterate through all disconnect points for the mg by going through the DSS file
		writer.writerow([mg_name, switch_name, 'SCADA disconnect switch', '1', SCADA_COST])
		for load in mg_loads:
			composite = composites.get(load.lower())
			if composite is not None:
				# The wizard may combine both service types into a single DSS load.
				singles = int(composite.get('singlePhaseLoadCount', 0))
				threes = int(composite.get('threePhaseLoadCount', 0))
			else:
				ob = load_map[f'load.{load.lower()}']
				# DSS defaults to three phases. An explicit phase count also
				# distinguishes single-phase delta and line-neutral connections.
				nodes = [node for node in ob.get('bus1', '').split('.')[1:] if node != '0']
				phases = int(ob.get('phases', len(nodes) or 3))
				singles, threes = (1, 0) if phases == 1 else (0, 1)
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
		load_df.columns = [str(col).lower() for col in load_df.columns]
		mg_loads = [str(load_name).lower() for load_name in data['MICROGRIDS'][mg_name].get('loads', []) if load_name]
		resolved_loads = [load_name for load_name in mg_loads if load_name in load_df.columns]
		if resolved_loads:
			load_series = load_df[resolved_loads].apply(sum, axis=1).clip(lower=0)
			return load_series.astype(np.float64)
		missing = [load_name for load_name in mg_loads if load_name not in load_df.columns]
		if missing:
			msg = f'Could not find these microgrid load columns in loads.csv for {mg_name}: {missing}. Falling back to loadShape.csv.'
			print(msg)
			logger.warning(msg)
	except Exception as e:
		msg = f'Failed to calculate microgrid-specific load series for {mg_name}: {e}. Falling back to loadShape.csv.'
		print(msg)
		logger.warning(msg)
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
	kw_rate = output.get('batteryPowerCost1', 0)
	kwh_rate = output.get('batteryCapacityCost1', 0)
	wind_rate = output.get('windCost1', 0)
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
	battery_factor = 1 - output.get('batteryItcFraction1', 0)
	net_kw = _storage_upfront_rate(storage, financial, 'kw', 'inverter_replacement_year', kw_rate * battery_factor)
	net_kwh = _storage_upfront_rate(storage, financial, 'kwh', 'battery_replacement_year', kwh_rate * battery_factor)
	net_wind = inputs.get('cap_cost_slope', {}).get('Wind')
	if wind_kw and not isinstance(net_wind, (int, float)):
		wind_itc = 0
		if path.isfile(f'{reopt_dirname}/allInputData.json'):
			with open(f'{reopt_dirname}/allInputData.json') as file:
				wind_itc = float(json.load(file).get('windItcPercent', 0))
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
	# REopt omits the percentage when business-as-usual emissions are zero.
	year_one_emissions_reduced = output_data.get('yearOneEmissionsReducedPercent1')
	load_series = _get_microgrid_load_series(data, mg_name, reopt_dirname, logger)
	critical_load_series = pd.read_csv(reopt_dirname + '/criticalLoadShape.csv', header=None, dtype=np.float64)[0]
	csv_data = (
		('Microgrid Name', mg_name),
		('Generation Bus', microgrid["gen_bus"]),
		('Minimum 1 hr Load (kW)', round(load_series.min())),
		('Average 1 hr Load (kW)', round(load_series.mean())),
		('Average Daytime 1 hr Load (kW)', round(np.average(np.average(np.array(np.split(load_series.to_numpy(), 365))[:, 9:17], axis=1)))),
		('Maximum 1 hr Load (kW)', round(load_series.max())),
		('Minimum 1 hr Critical Load (kW)', round(critical_load_series.min())),
		('Average 1 hr Critical Load (kW)', round(critical_load_series.mean())),
		('Average Daytime 1 hr Critical Load (kW)', round(np.average(np.average(np.array(np.split(critical_load_series.to_numpy(), 365))[:, 9:17], axis=1)))),
		('Maximum 1 hr Critical Load (kW)', round(critical_load_series.max())),
		('Existing Fossil Generation (kW)', round(fossil_size_existing)),
		('New Fossil Generation (kW)', round(fossil_size_new)),
		# "Diesel Fuel Used During Outage (gal)",
		('Existing Solar (kW)', round(solar_size_existing)),
		('New Solar (kW)', round(solar_size_new)),
		('Existing Battery Power (kW)', round(battery_pow_existing)),
		('Existing Battery Energy Storage (kWh)', round(battery_cap_existing)),
		('New Battery Power (kW)', round(battery_pow_new)),
		('New Battery Energy Storage (kWh)', round(battery_cap_new)),
		('Existing Wind (kW)', round(wind_size_existing)),
		('New Wind (kW)', round(wind_size_new)),
		('Total Generation on Microgrid (kW)', round(total_gen)),
		('Renewable Generation (% of Annual kWh)', round(output_data.get(f'yearOnePercentRenewable1', 0))),
		('Emissions (Yr 1 Tons CO2)', round(output_data.get(f'yearOneEmissionsTons1', 0))),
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


def _make_chart(csvName, circuitFilePath, category_name, x, y_list, year, qsts_steps, chart_name, y_axis_name, ansi_bands=False):
	''' Charting outputs.
	y_list is a list of column headers from csvName including all possible phases
	category_name is the column header for the names of the monitoring object in csvName
	x is the column header of the timestep in csvName
	chart_name is the name of the chart to be displayed'''
	gen_data = pd.read_csv(csvName)
	tree = dssConvert.dssToTree(circuitFilePath)
	data = []
	for ob_name in set(gen_data[category_name]):
		# csv_column_headers = y_list
		# search the tree of the updated circuit to find the phases associate with ob_name
		dss_ob_name = ob_name.split('-', 1)[1]
		the_object = _getByName(tree, dss_ob_name)
		# create phase list, removing neutral phases
		phase_ids = the_object.get('bus1','').replace('.0','').split('.')[1:]
		# when charting objects with the potential for multiple phases, if object is single phase, index out the correct column heading to match the phase
		if len(y_list) == 3 and len(phase_ids) == 1:
			csv_column_headers = []
			csv_column_headers.append(y_list[int(phase_ids[0])-1])
		else:
			csv_column_headers = y_list

		for y_name in csv_column_headers:
			this_series = gen_data[gen_data[category_name] == ob_name]
			trace = go.Scatter(
				x = pd.to_datetime(this_series[x] - 1, unit = 'h', origin = pd.Timestamp(f'{year}-01-01')), #TODO: make this datetime convert arrays other than hourly or with a different startdate than Jan 1 if needed
				y = -this_series[y_name] if ob_name.startswith('mongenerator-') else this_series[y_name], # ToDo: rounding to 3 decimals here would be ideal, but doing so does not accept Inf values
				name = ob_name + '_' + y_name,
				hoverlabel = dict(namelength = -1)
			)
			data.append(trace)
	layout = go.Layout(
		#title = f'{csvName} Output',
		title = chart_name,
		xaxis = dict(title="Date"),
		yaxis = dict(title=y_axis_name),
		#yaxis = dict(title = str(y_list))
		font = dict(family="sans-serif", color="black"),
		legend = dict(orientation='h'))
	fig = go.Figure(data, layout)

	if ansi_bands == True:
		date = pd.Timestamp(f'{year}-01-01')
		fig.add_shape(type="line",
 			x0=date, y0=.95, x1=date+datetime.timedelta(hours=qsts_steps), y1=.95,
 			line=dict(color="Red", width=3, dash="dashdot")
		)
		fig.add_shape(type="line",
 			x0=date, y0=1.05, x1=date+datetime.timedelta(hours=qsts_steps), y1=1.05,
 			line=dict(color="Red", width=3, dash="dashdot")
		)
	plotly.offline.plot(fig, filename=f'{csvName}.plot.html', auto_open=False)


def _getByName(tree, name):
	''' Return first object with name in tree as an OrderedDict. '''
	matches =[]
	for x in tree:
		if x.get('object',''):
			if x.get('object','').split('.')[1] == name:
				matches.append(x)
	return matches[0]


def _tests():
	# Load lehigh4mg to use as test input
	test_model = 'lehigh4mgs'
	absolute_model_directory = f'{microgridup.PROJ_DIR}/{test_model}'
	# HACK: work in directory because we're very picky about the current dir.
	curr_dir = os.getcwd()
	if curr_dir != absolute_model_directory:
		os.chdir(absolute_model_directory)
	with open('allInputData.json') as file:
		immutable_data = microgridup.get_immutable_dict(json.load(file))
	print(f'----------microgridup_hosting_cap.py testing {test_model}----------')
	mg_names_sorted = sorted(immutable_data['MICROGRIDS'].keys())
	for i in range(0, len(mg_names_sorted)):
		mg_name = mg_names_sorted[i]
		logger = microgridup.setup_logging('logs.log', mg_name)
		if i == 0:
			input_dss_filename = 'circuit.dss'
		else:
			input_dss_filename = f'circuit_plus_{mg_names_sorted[i-1]}.dss'
		if i == len(mg_names_sorted) - 1:
			output_dss_filename = 'circuit_plus_mgAll.dss'
		else:
			output_dss_filename = f'circuit_plus_{mg_name}.dss'
		run(immutable_data, mg_name, input_dss_filename, output_dss_filename, logger)
	run_hosting_capacity()
	os.chdir(curr_dir)
	print('Ran all tests for microgridup_hosting_cap.py.')


if __name__ == '__main__':
	_tests()
