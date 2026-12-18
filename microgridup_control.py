import os, csv, math, json, logging, re
from html import escape
from pathlib import Path
from types import MappingProxyType
from uuid import uuid4
import pandas as pd
import numpy as np
import networkx as nx
from collections import defaultdict
from plotly import graph_objects, offline, subplots
from scipy.interpolate import RegularGridInterpolator
from omf.solvers.opendss import dssConvert, newQstsPlot
import microgridup
import microgridup_validation
from microgridup_qsts import clear_optional_monitors, device_delta, device_phases, fixed_reactive_load, monitor_convergence, normalize_monitors

# Constants for interpolators.
DIESEL_GENERATOR_SIZES = np.array([20, 30, 40, 60, 75, 100, 125, 135, 150, 175, 200, 230, 250, 300, 350, 400, 500, 600, 750, 1000, 1250, 1500, 1750, 2000, 2250]) # https://www.generatorsource.com/Diesel_Fuel_Consumption.aspx
NATURAL_GAS_GENERATOR_SIZES = np.array([20, 30, 40, 60, 75, 100, 125, 135, 150, 175, 200, 230, 250, 300, 350, 400, 500, 600, 750, 1000]) # https://www.generatorsource.com/Natural_Gas_Fuel_Consumption.aspx
LOAD_LEVELS = np.array([0.25, 0.5, 0.75, 1.0])  # Load as fraction of full load
# Rows correspond to generator sizes, columns correspond to load levels (1/4, 1/2, 3/4, Full Load).
DIESEL_CONSUMPTION_GAL_PER_HOUR = np.array([
    [0.6, 0.9, 1.3, 1.6],
    [1.3, 1.8, 2.4, 2.9],
    [1.6, 2.3, 3.2, 4.0],
    [1.8, 2.9, 3.8, 4.8],
    [2.4, 3.4, 4.6, 6.1],
    [2.6, 4.1, 5.8, 7.4],
    [3.1, 5.0, 7.1, 9.1],
    [3.3, 5.4, 7.6, 9.8],
    [3.6, 5.9, 8.4, 10.9],
    [4.1, 6.8, 9.7, 12.7],
    [4.7, 7.7, 11.0, 14.4],
    [5.3, 8.8, 12.5, 16.6],
    [5.7, 9.5, 13.6, 18.0],
    [6.8, 11.3, 16.1, 21.5],
    [7.9, 13.1, 18.7, 25.1],
    [8.9, 14.9, 21.3, 28.6],
    [11.0, 18.5, 26.4, 35.7],
    [13.2, 22.0, 31.5, 42.8],
    [16.3, 27.4, 39.3, 53.4],
    [21.6, 36.4, 52.1, 71.1],
    [26.9, 45.3, 65.0, 88.8],
    [32.2, 54.3, 77.8, 106.5],
    [37.5, 63.2, 90.7, 124.2],
    [42.8, 72.2, 103.5, 141.9],
    [48.1, 81.1, 116.4, 159.6]
])
CUBIC_FT_TO_MMBTU = 0.001038 # Source: https://www.eia.gov/tools/faqs/faq.php?id=45&t=8
NATURAL_GAS_CONSUMPTION_MMBTU = np.array([
    [157, 188, 247, 289],
    [202, 260, 348, 416],
    [246, 333, 449, 543],
    [334, 479, 652, 798],
    [400, 588, 803, 990],
    [510, 771, 1056, 1308],
    [621, 953, 1308, 1627],
    [665, 1026, 1409, 1754],
    [731, 1135, 1561, 1946],
    [841, 1317, 1813, 2264],
    [952, 1500, 2066, 2583],
    [1084, 1718, 2369, 2965],
    [1172, 1864, 2571, 3220],
    [1393, 2229, 3076, 3857],
    [1614, 2593, 3581, 4495],
    [1834, 2958, 4086, 5132],
    [2276, 3687, 5096, 6407],
    [2717, 4416, 6107, 7681],
    [3379, 5509, 7622, 9593],
    [4482, 7332, 10147, 12780]
]) * CUBIC_FT_TO_MMBTU

def _parse_bus_field(bus_field):
	'''
	Parse a bus-like field which can be:
	  - 'reg0_end.1.2.3'
	  - '[bus1,bus2]'
	  - 'reg0_end'
	  - ['reg0_end.1.2.3'] (list)
	Return a list of bus names (without phase suffixes).
	'''
	if bus_field is None:
		return []
	# If it's a Python list, join into comma string.
	if isinstance(bus_field, (list, tuple)):
		# Take strings in list.
		bus_field = ','.join([str(x) for x in bus_field if x])
	b = str(bus_field).strip()
	# Bracketed list form.
	if b.startswith('[') and b.endswith(']'):
		inner = b[1:-1]
		parts = [p.strip().split('.')[0] for p in inner.split(',') if p.strip()]
		return parts
	# Comma separated.
	if ',' in b:
		parts = [p.strip().split('.')[0] for p in b.split(',') if p.strip()]
		return parts
	# Single entry maybe with phases: split on '.' and return head.
	return [b.split('.')[0]]

def get_first_nodes_of_mgs(dssTree, microgrids, logger=None):
	'''
	Find the "first node" (bus) for each microgrid based on the switch.
	Returns dict mapping microgrid key -> bus name (string).
	'''
	nodes = {}
	for key in microgrids:
		switch = microgrids[key].get('switch')
		# Normalize switch in case it is a list.
		if isinstance(switch, (list, tuple)):
			# Prefer last non-empty, otherwise first.
			switch = next((s for s in reversed(switch) if s), switch[0] if switch else None)
		if switch is None:
			# Fallback to empty string and notify user.
			switch = ''
			if logger:
				logger.warning(f'Error: switch for microgrid {key} could not be found. Fallback to empty string.')
			else:
				print(f'Error: switch for microgrid {key} could not be found. Fallback to empty string.')
		found = None
		# A prefix can be a different feeder (reg1 and reg10). A bus
		# appearing in a transformer's winding list is not a switch ID.
		for obj in dssTree:
			kind, _, name = obj.get('object', '').partition('.')
			if not switch or kind not in ('line', 'transformer') or switch != (name or obj.get('name')):
				continue
			field = obj.get('bus2') or obj.get('buses') or obj.get('bus')
			parts = _parse_bus_field(field)
			if parts:
				found = parts[1] if len(parts) > 1 else parts[0]
				break
		# Fallback: use gen_bus if available (useful for manual mg definitions)
		if found is None:
			found = microgrids[key].get('gen_bus') or ''
			if logger:
				logger.warning(f'Error: no first node found for microgrid {key}. Defaulting to {found}.')
			else:
				print(f'Error: no first node found for microgrid {key}. Defaulting to {found}.')
		nodes[key] = found
	return nodes

def get_all_mg_elements(dssPath, microgrids, omdPath=None, logger=None):
	"""Assign map and monitor elements to the islands with all boundary switches open."""
	dssTree = dssConvert.dssToTree(dssPath) if dssPath else dssConvert.omdToTree(omdPath)
	omd = microgridup_validation.connected_omd(dssConvert.evilDssTreeToGldTree(dssTree))
	graph, edges = microgridup_validation._circuit_graph(omd)
	islands = microgridup_validation._outage_islands(microgrids, graph, edges)
	all_mg_elements = {}
	for key, mg in microgrids.items():
		switch = microgridup_validation._microgrid_switch(mg)
		# The generation bus identifies the island side even for a reversed switch.
		root = mg.get('gen_bus') or edges.get(switch, (None, None))[1]
		if switch not in edges or root not in islands:
			if logger:
				logger.warning(f'Unable to trace microgrid {key}. Defaulting to microgrid definition.')
			elements = set(mg.get('loads') or ()) | set(mg.get('gen_obs_existing') or ())
			if mg.get('gen_bus'):
				elements.add(mg['gen_bus'])
		else:
			component = nx.node_connected_component(islands, root)
			# Validation keeps device names separate from bus names. Only a
			# bus can bring a capacitor or transformer into this island.
			buses = {node for node in component if isinstance(node, str)}
			elements = buses.copy()
			for ob in omd.values():
				if ob.get('object') == 'transformer':
					if ob.get('from') in buses and ob.get('to') in buses:
						elements.add(ob['name'])
				elif ob.get('parent') in buses and ob.get('object') not in ('circuit', 'vsource'):
					elements.add(ob['name'])
		all_mg_elements[key] = elements
	return all_mg_elements

def precompute_mg_element_mapping(dssPath, microgrids, logger):
	'''
	Precomputes a dictionary mapping each element to its microgrid ID.
    '''
	# Get all elements for each microgrid.
	all_mg_elements = get_all_mg_elements(dssPath, microgrids, logger=logger)
	# Create a reverse mapping: element -> microgrid ID.
	element_to_mg = {}
	for mg_id, elements in all_mg_elements.items():
		for element in elements:
			element_to_mg[element] = mg_id
	return element_to_mg

def _get_mg_from_element_name(element_name, element_to_mg):
    '''
    Looks up the microgrid ID for a given element name.
    '''
    return element_to_mg.get(element_name, 'Not_in_MG')

def convert_to_json(all_mg_elements):
	json = {}
	for key in all_mg_elements:
		json[key] = list(all_mg_elements[key])
	return json

def _motor_base_kw(load, shapes):
	"""Resolve the base kW assigned by the generated annual meter profile."""
	name = load.get('yearly')
	shape = shapes.get(name)
	if not shape or not str(shape.get('useactual', 'no')).lower().startswith(('y', 't')):
		return load.get('kw')
	# A later explicit kW assignment overrides the shape's base value.
	if 'kw' in load and list(load).index('kw') > list(load).index('yearly'):
		return load['kw']
	values = _parse_mult_field([shape], name)
	if values is None or not values.size or not np.isfinite(values).all():
		return None
	# DSS retains the sign of the first sample of greatest absolute kW.
	return float(values[np.argmax(np.abs(values))])


def _nominal_motor_current(load, motor_perc):
	"""Nominal line amperes at unity power factor, not locked-rotor current."""
	phases = device_phases(load)
	kw = float(load.get('kw', 'nan')) * motor_perc
	kv = float(load.get('kv', 0))
	if kv <= 0 or kw < 0 or not math.isfinite(kv) or not math.isfinite(kw):
		return None
	if phases == 1:
		return kw / kv
	if phases == 3:
		return kw / (math.sqrt(3) * kv)
	# Two-phase wye loads use the line-to-line kV of the feeder.
	if phases == 2 and not device_delta(load):
		return kw / (2 * kv / math.sqrt(3))
	return None


def _outage_balance_summary(result):
	"""Use the control simulation's already-shed loads and bounded storage dispatch."""
	window = slice(result['outage_start'], result['outage_end'])
	demand = result['all_loads_shapes_kw'][window]
	renewables = result['all_rengen_shapes'][window]
	# The manual balance uses positive charging and negative discharging.
	gap = demand - renewables + result['new_batt_loadshape_sliced']
	return float(np.max(demand)), int(np.count_nonzero(gap > 1e-6))


_LINE_VOLTAGES = ('V1-2(PU)', 'V1-3(PU)', 'V2-3(PU)')


def _outage_monitor_hours(outage_start, outage_length):
	# OpenDSS increments before the first solve and continues past hour 8760
	# when the 24-hour warm-up starts in December for a January outage.
	first = (outage_start - 24) % 8760 + 25
	return range(first, first + outage_length)


def _outage_voltage_samples(loads, monitors, hours, *, line_to_line):
	"""Select only conductors actually connected to each critical meter."""
	readings = {}
	for name, load in loads.items():
		phases = device_phases(load)
		nodes = load.get('bus1', '').split('.')[1:]
		if phases == 1:
			nodes = nodes[:2]
		delta = device_delta(load)
		live_return = phases == 1 and len(nodes) == 2 and '0' not in nodes
		if line_to_line and not (delta or live_return):
			continue
		frame = monitors.get('monload-' + name)
		if frame is None or not frame.index.is_unique:
			readings[name] = None
			continue
		if line_to_line:
			# normalize_monitors calculates the actual branch phasor differences.
			# Other meters in the file can add unrelated, empty pair columns.
			columns = [col for col in _LINE_VOLTAGES if col in frame and frame[col].notna().any()]
			if len(columns) != phases:
				readings[name] = None
				continue
		else:
			# OMF maps conductors to their feeder nodes. A two-phase load
			# on B and C has no V1 data. Exclude a grounded neutral.
			if delta or (phases == 1 and len(nodes) == 2):
				phases = min(3, phases + 1)
			columns = []
			for i in range(phases):
				node = nodes[i] if i < len(nodes) else str(i + 1)
				if node != '0':
					columns.append(f'V{node}(PU)')
		samples = frame.reindex(index=hours, columns=columns)
		readings[name] = samples.apply(pd.to_numeric, errors='coerce') if columns else None
	return readings


def _summarize_voltages(readings):
	"""Do not claim a minimum or interruption count with incomplete readings."""
	if not readings:
		return None
	minimum = None
	for samples in readings.values():
		if samples is None:
			return None
		voltages = samples.to_numpy(dtype=float)
		if not np.isfinite(voltages).all() or np.any(voltages < 0):
			return None
		low = voltages.min(axis=1)
		minimum = low if minimum is None else np.minimum(minimum, low)
	# Count coincident phase and meter losses only once per episode.
	zero = minimum <= 1e-6
	episodes = np.count_nonzero(zero & ~np.r_[False, zero[:-1]])
	return float(minimum.min()), int(episodes)


def _outage_voltage_summary(loads, monitors, outage_start, outage_length, *, line_to_line=False):
	hours = _outage_monitor_hours(outage_start, outage_length)
	return _summarize_voltages(_outage_voltage_samples(loads, monitors, hours, line_to_line=line_to_line))


def _service_voltage_warning(mg, readings, year, start, duration):
	"""Count one violation per island-hour and identify the worst measured excursions."""
	outside = np.zeros(duration, dtype=bool)
	incomplete = []
	low = high = None
	for name, samples in readings.items():
		if samples is None:
			incomplete.append(name)
			continue
		values = samples.to_numpy(dtype=float)
		valid = np.isfinite(values) & (values >= 0)
		if not valid.all():
			incomplete.append(name)
		outside |= (valid & ((values < .95) | (values > 1.05))).any(axis=1)
		if valid.any():
			measured = np.where(valid, values, np.nan)
			for pick in (np.nanargmin, np.nanargmax):
				row, col = np.unravel_index(pick(measured), values.shape)
				point = (values[row, col], name, samples.columns[col].split('(')[0], row)
				low = min(low, point) if low else point
				high = max(high, point) if high else point
	if not incomplete and not outside.any():
		return None

	def describe(point):
		value, name, terminal, offset = point
		hour = start + int(offset)
		when = (pd.Timestamp(int(year), 1, 1) + pd.Timedelta(hours=hour)).strftime('%Y-%m-%d %H:%M') if year else f'hour {hour + 1}'
		return f'{value:.4f} pu at {name} ({terminal}) on {when}.'

	message = f'{mg} critical service voltage'
	if outside.any():
		minimum_count = 'at least ' if incomplete else ''
		message += f' was outside 0.95–1.05 pu in {minimum_count}{outside.sum()} of {duration} outage hours.'
		if low[0] < .95:
			message += ' Minimum measured ' + describe(low)
		if high[0] > 1.05:
			message += ' Maximum measured ' + describe(high)
		message += ' Check service connections, voltage regulation and feeder drop.'
	if incomplete:
		message += (' Readings' if outside.any() else ' readings') + ' were incomplete for ' + ', '.join(incomplete[:3])
		if len(incomplete) > 3:
			message += f' and {len(incomplete) - 3} other meters'
		message += '. Check the load monitors.'
	return message


def plot_inrush_data(tree, microgrids, critical_loads, out_html, outage_start, outage_length,
		balances, vsource_kw_ratings, load_csv, motor_perc=0.5, *, year=None, logger=None):
	"""Report hourly island voltage and nominal motor current from the control case."""
	if not 0 <= motor_perc <= 1:
		raise ValueError('Motor fraction must be between zero and one.')
	monitors = {}
	if os.path.isfile(load_csv):
		try:
			frame = pd.read_csv(load_csv)
		except (pd.errors.EmptyDataError, pd.errors.ParserError):
			frame = pd.DataFrame()
		if {'hour', 'Name'}.issubset(frame.columns):
			monitors = {name: group.set_index('hour')
				for name, group in frame.groupby(frame['Name'].str.casefold())}
	by_name = {ob['object'][5:].casefold(): ob for ob in tree
		if ob.get('!CMD', 'new') == 'new' and ob.get('object', '').startswith('load.')}
	shapes = {ob['object'][10:]: ob for ob in tree if ob.get('object', '').startswith('loadshape.')}
	critical = {name.casefold() for name in critical_loads}
	outage_rows = []
	motor_rows = []
	voltage_warnings = []
	hours = _outage_monitor_hours(outage_start, outage_length)
	for mg, values in microgrids.items():
		names = {name.casefold() for name in values['loads']} & critical
		loads = {name: by_name[name] for name in sorted(names) if name in by_name}
		peak_kw, gap_hours = balances[mg]
		voltage = line_voltage = None
		if not names:
			status = 'No critical meters'
		elif len(loads) != len(names):
			status = 'Missing critical meter'
		elif not vsource_kw_ratings.get(mg):
			status = 'Energy balance only'
		else:
			phase = _outage_voltage_samples(loads, monitors, hours, line_to_line=False)
			line = _outage_voltage_samples(loads, monitors, hours, line_to_line=True)
			voltage = _summarize_voltages(phase)
			line_voltage = _summarize_voltages(line)
			status = 'Voltage source' if voltage and (not line or line_voltage) else 'Incomplete monitors'
			# A floating line-to-line meter can have normal service while
			# both legs read low to ground. Check the voltage across its load.
			warning = _service_voltage_warning(mg, {**phase, **line}, year, outage_start, outage_length)
			if warning:
				voltage_warnings.append(warning)
				if logger:
					_warn_once(warning, logger)
		outage_rows.append({
			'Microgrid': mg, 'Critical meters': len(names), 'Island model': status,
			'Peak demand (kW)': f'{peak_kw:.2f}' if names and len(loads) == len(names) else '—',
			'Renewable + storage shortfall (h)': gap_hours if names and len(loads) == len(names) else '—',
			'Minimum phase voltage (pu)': f'{voltage[0]:.3f}' if voltage else '—',
			'Zero-voltage episodes': voltage[1] if voltage else '—',
			'Minimum line-to-line voltage (pu)': f'{line_voltage[0]:.3f}' if line_voltage else '—',
			'Zero line-to-line voltage episodes': line_voltage[1] if line_voltage else '—',
		})
		for name, load in loads.items():
			base_kw = _motor_base_kw(load, shapes)
			current = _nominal_motor_current(dict(load, kw=base_kw), motor_perc) if base_kw is not None else None
			motor_rows.append({
				'Microgrid': mg, 'Critical meter': name, 'Phases': device_phases(load),
				'Nominal kV': load.get('kv', '—'), 'Input load (kW)': load.get('kw', '—'),
				'Base load (kW)': base_kw if base_kw is not None else '—',
				'Nominal motor current (A)': f'{current:.2f}' if current is not None else '—',
			})

	with open(out_html, 'w', encoding='utf-8') as report:
		report.write('<meta charset="utf-8"><style>body{font:14px Arial,sans-serif}table{border-collapse:collapse}'
			'th,td{padding:4px 10px;text-align:left;border-bottom:1px solid #ddd}</style>')
		report.write(f'<h2>Critical loads during the {outage_length}-hour outage</h2>')
		for warning in voltage_warnings:
			report.write(f'<p>{escape(warning)}</p>')
		report.write(pd.DataFrame(outage_rows).to_html(index=False, border=0))
		report.write('<p>Shortfall hours count critical demand above renewable output plus net battery discharge '
			'before fossil generation. A generator can supply that difference. Each zero-voltage episode is a run '
			'of hourly samples with at least one critical phase at or below 0.000001 pu. For meters connected '
			'across two live conductors, the last two columns apply the same screen to the voltage between them. '
			'The counts can overlap. A dash means unavailable or inapplicable.</p>'
			'<p>Hourly voltage samples cannot establish uninterrupted service. The island voltage source can exceed '
			'the generator rating. Check the generator loading and voltage plots. Energy-only models do not resolve voltage.</p>')
		report.write('<h2>Motor current and black-start limits</h2>')
		if motor_rows:
			report.write(f'<p>Assume {motor_perc:.0%} of each critical meter’s DSS base kW is motor load at unity power factor. '
				'The annual UseActual profile sets the base to its largest absolute kW sample, keeping its sign, '
				'unless kW is assigned afterward. Negative bases have no motor estimate. '
				'Currents are per line at nominal voltage with balanced loading.</p>')
			report.write(pd.DataFrame(motor_rows).to_html(index=False, border=0))
		report.write('<p>Starting current and supercapacitor cost are unavailable. Black-start analysis needs '
			'motor locked-rotor currents, transformer magnetization data, startup timing and a transient voltage study. '
			'Storage sizing also needs the duration of the power deficit and the allowable voltage drop.</p>')


def _parse_mult_field(dss_tree, mult_name):
    '''
    Return a numpy 1-D float array parsed from an entry in dss_tree whose object contains mult_name.
    Returns None if not found or parse fails.
    '''
    for ob in dss_tree:
        if ob.get('object') == f'loadshape.{mult_name}':
            mult = ob.get('mult')
            if mult is None:
                return None
            # If it's already a list or array
            if isinstance(mult, (list, tuple)):
                try:
                    return np.array([float(x) for x in mult], dtype=float)
                except Exception:
                    return None
            # Otherwise expect a string like '[1,2,3]' or '1,2,3'
            s = str(mult).strip()
            if s.startswith('[') and s.endswith(']'):
                s = s[1:-1]
            if s == '':
                return np.array([], dtype=float)
            try:
                return np.array([float(x) for x in s.split(',')], dtype=float)
            except Exception:
                return None
    return None

def _enabled_devices(tree):
    """The sizing tables and the outage dispatch must use the same equipment."""
    for ob in tree:
        if ob.get('!CMD', 'new') != 'new' or not ob.get('object', '').startswith(('generator.', 'storage.')):
            continue
        # OpenDSS tests the first character for Yes or True. Even "1" is disabled.
        if str(ob.get('enabled', 'yes')).strip().casefold().startswith(('y', 't')):
            yield ob


def _island_devices(mg, tree):
    """Include existing units anywhere in the island and new units at the DER bus."""
    bus = mg['gen_bus'].casefold()
    existing = {name.casefold() for name in mg.get('gen_obs_existing', ())}
    for ob in _enabled_devices(tree):
        name = ob['object'].partition('.')[2]
        if name.casefold() in existing or ob.get('bus1', '').partition('.')[0].casefold() == bus:
            yield ob


def compute_manual_balance(outage_start, outage_end, mg_values, dssTree, logger):
    '''
    Given a dssTree (read-only), compute:
	- per-hour net load (load - rengen)
	- sliced outage battery loadshape (hours outage_start:outage_end)
	- cumulative existing battery shapes (full-year)
	- all_rengen_shapes (full-year)
	- total_surplus list (per outage hour)
	- all_loads_shapes_kw (full-year)
	- batt_obj (list of battery objects found)
	- batt_kwh, batt_kw (scalars)
	- batt_obj_loadshape_names (list) to know which mult objects to replace later
    No mutating dssTree
    Returns a dict (compute_result)
    '''
    # Validate inputs
    gen_bus = mg_values.get('gen_bus')
    if not gen_bus:
        msg = f'Manual balance: missing gen_bus in microgrid values: {mg_values}'
        logger.warning(msg)
        raise ValueError(msg)
    # Collect loads and their yearly shapes
    meter_names = {n.casefold() for n in mg_values.get('loads', ())}
    # OPEN and CLOSE reference the same object but do not define another load.
    all_mg_loads = [
        ob for ob in dssTree
        if ob.get('!CMD', 'new') == 'new' and ob.get('object', '').startswith('load.')
        and ob['object'].split('.', 1)[1].casefold() in meter_names
    ]
    if len(all_mg_loads) == 0:
        msg = f'No loads found for microgrid with gen_bus "{gen_bus}". Manual balance cannot proceed.'
        logger.warning(msg)
        raise ValueError(msg)
    load_shapes = []
    for load_ob in all_mg_loads:
        load_shape_name = load_ob.get('yearly')
        arr = _parse_mult_field(dssTree, load_shape_name) if load_shape_name else None
        if arr is None:
            msg = f"Could not parse load yearly shape for load {load_ob.get('object')}"
            logger.warning(msg)
            raise ValueError(msg)
        load_shapes.append(arr)
	# Ensure consistent length
    lengths = {len(a) for a in load_shapes}
    if len(lengths) != 1:
        msg = f'Inconsistent loadshape lengths for microgrid {gen_bus}: lengths {lengths}'
        logger.warning(msg)
        raise ValueError(msg)
    all_loads_shapes_kw = np.sum(np.vstack(load_shapes), axis=0)
    devices = list(_island_devices(mg_values, dssTree))
    rengen_list = [ob for ob in devices if ob['object'].startswith(('generator.solar', 'generator.wind'))]
    rengen_shapes = []
    if rengen_list:
        for g in rengen_list:
            name = g.get('yearly')
            arr = _parse_mult_field(dssTree, name) if name else None
            if arr is None:
                logger.warning(f"Missing/invalid yearly shape for rengen {g.get('object')} at {gen_bus}; treating as zeros.")
                arr = np.zeros_like(all_loads_shapes_kw)
            rengen_shapes.append(arr)
        all_rengen_shapes = np.sum(np.vstack(rengen_shapes), axis=0)
    else:
        all_rengen_shapes = np.zeros_like(all_loads_shapes_kw)
    batt_obj = [ob for ob in devices if ob['object'].startswith('storage.')]
    # Deterministic ordering (small to large)
    batt_obj.sort(key=lambda x: float(x.get('kwhrated', 0.0)))
    batt_kws = [float(ob.get('kwrated', 0.0)) for ob in batt_obj]
    batt_kwhs = [float(ob.get('kwhrated', 0.0)) for ob in batt_obj]
    batt_kw = sum(batt_kws)
    batt_kwh = sum(batt_kwhs)
    # Net (load - rengen) (full-year)
    new_batt_loadshape = all_loads_shapes_kw - all_rengen_shapes
    # Validate outage window
    if outage_start < 0 or outage_end > len(new_batt_loadshape) or outage_end <= outage_start:
        msg = f'Invalid outage window [{outage_start},{outage_end}) for loadshape length {len(new_batt_loadshape)}'
        logger.warning(msg)
        raise ValueError(msg)
    new_batt_loadshape_sliced = new_batt_loadshape[outage_start:outage_end].astype(float)
    # Each storage FOLLOW profile is a fraction of its own kW rating.
    # Replay hourly schedules to obtain bounded pre-outage stored energy,
    # then meet the net load with the units actually available that hour.
    cumulative_existing_batt_shapes = np.zeros_like(new_batt_loadshape)
    batt_obj_loadshape_names = []
    dispatch = {}
    storage_kw = {}
    initial_energy = {}
    residual = new_batt_loadshape_sliced.copy()
    for ob, power, capacity in zip(batt_obj, batt_kws, batt_kwhs):
        name = ob.get('yearly')
        schedule = _parse_mult_field(dssTree, name) if name else None
        if schedule is None or len(schedule) != len(new_batt_loadshape):
            raise ValueError(f"Missing or invalid storage profile for {ob['object']}.")
        batt_obj_loadshape_names.append(name)
        cumulative_existing_batt_shapes += schedule * power
        # DSS applies properties in order. Setting kWhRated refills the
        # bank, even when an EDIT assigns the same capacity again.
        energy = capacity
        for key, value in ob.items():
            if key == 'kwhrated':
                energy = capacity
            elif key == 'kwhstored':
                energy = float(value)
            elif key == '%stored':
                energy = capacity * float(value) / 100
        reserve = capacity * float(ob.get('%reserve', 20)) / 100
        charge_eff = float(ob.get('%effcharge', 90)) / 100
        discharge_eff = float(ob.get('%effdischarge', 90)) / 100
        if not (0 < charge_eff <= 1 and 0 < discharge_eff <= 1):
            raise ValueError(f"Invalid storage efficiency for {ob['object']}.")
        energy = min(capacity, max(0.0, energy))
        dispatch[name] = np.zeros(len(residual))
        for t in range(outage_end):
            if t == max(0, outage_start - 24):
                initial_energy[ob['object']] = energy
            request = schedule[t] * power if t < outage_start else residual[t - outage_start]
            if request >= 0:
                actual = min(request, power, max(0, energy - reserve) * discharge_eff)
                energy -= actual / discharge_eff
            else:
                actual = -min(-request, power, (capacity - energy) / charge_eff)
                energy -= actual * charge_eff
            if t >= outage_start and power > 0:
                dispatch[name][t - outage_start] = actual / power
                residual[t - outage_start] -= actual
        storage_kw[ob['object'].partition('.')[2]] = (dispatch[name] * power).tolist()
    # Existing manual-balance plots use positive charging, opposite DSS.
    total_surplus = np.maximum(-residual, 0).tolist()
    new_batt_loadshape_sliced = residual - new_batt_loadshape_sliced
    # Allocate residual curtailment in proportion to each unit's available
    # output in that hour. A dark PV array cannot take a share of wind power.
    available = all_rengen_shapes[outage_start:outage_end]
    used_fraction = np.divide(available - total_surplus, available,
                              out=np.zeros_like(available), where=available > 0)
    renewable_kw = {ob['object'].partition('.')[2]: (profile[outage_start:outage_end] * used_fraction).tolist()
                    for ob, profile in zip(rengen_list, rengen_shapes)}
    # Build and return compute_result dict
    compute_result = {
        'gen_bus': gen_bus,
        'dispatch': dispatch,
        'storage_kw': storage_kw,
        'renewable_kw': renewable_kw,
        'initial_energy': initial_energy,
        'outage_start': int(outage_start),
        'outage_end': int(outage_end),
        'new_batt_loadshape_sliced': new_batt_loadshape_sliced,     # numpy array
        'cumulative_existing_batt_shapes': cumulative_existing_batt_shapes,  # numpy array
        'all_rengen_shapes': all_rengen_shapes,                     # numpy array
        'total_surplus': total_surplus,                             # list
        'all_loads_shapes_kw': all_loads_shapes_kw,                 # numpy array
        'batt_obj': batt_obj,                                       # list of battery objects (dicts)
        'batt_obj_loadshape_names': batt_obj_loadshape_names,       # list of string names
        'batt_kwh': batt_kwh,
        'batt_kw': batt_kw
    }
    return compute_result

def apply_manual_balance_to_tree(compute_result, dssTree, logger):
    '''
    Take the compute_result (from compute_manual_balance) and return a new_dss_tree where battery 'mult' entries for batt_obj_loadshape_names have been patched to include the outage slice values computed in compute_manual_balance().
    Does not modify the input dssTree in place — returns a shallow copy with the modified entries.
    '''
    outage_start = compute_result['outage_start']
    outage_end = compute_result['outage_end']
    new_dss_tree = [dict(ob) for ob in dssTree]
    for ob in new_dss_tree:
        key = ob.get('object', '')
        if ob.get('!CMD', 'new') == 'new' and key in compute_result['initial_energy']:
            # Assign the replay energy last, after the rating. OPEN, CLOSE
            # and terminal EDIT rows must keep their original arguments.
            ob.pop('%stored', None)
            ob.pop('kwhstored', None)
            ob['kwhstored'] = str(compute_result['initial_energy'][key])
        if not key.startswith('loadshape.'):
            continue
        name = key.partition('.')[2]
        if name in compute_result['dispatch']:
            profile = _parse_mult_field(dssTree, name)
            profile[outage_start:outage_end] = compute_result['dispatch'][name]
            ob['mult'] = str(profile.tolist()).replace(' ', '')
    return new_dss_tree

def do_manual_balance_approach(outage_start, outage_end, mg_values, dssTree, logger):
    '''
    Backwards-compatible wrapper: compute -> apply -> return tuple
    Keeps callers unaffected while separating implementation
    '''
    compute_result = compute_manual_balance(outage_start, outage_end, mg_values, dssTree, logger)
    new_dss_tree = apply_manual_balance_to_tree(compute_result, dssTree, logger)
    return (
        new_dss_tree,
        compute_result['new_batt_loadshape_sliced'],
        compute_result['cumulative_existing_batt_shapes'],
        compute_result['all_rengen_shapes'],
        compute_result['total_surplus'],
        compute_result['all_loads_shapes_kw']
    )

def plot_manual_balance_approach(mg_key, year, outage_start, outage_end, outage_length, new_batt_loadshape, cumulative_existing_batt_shapes, all_rengen_shapes, total_surplus, all_loads_shapes_kw):
	# Creates plot of manually constructed battery activity, load, and renewable generation (all cumulative).
	traces = []
	new_batt_loadshape = list(new_batt_loadshape)
	cumulative_existing_batt_shapes = list(cumulative_existing_batt_shapes)
	# Both gen and storage shapes after running battery algorithm.
	rengen_during_outage_post_curtailment = [x-y for x,y in zip(all_rengen_shapes[outage_start:outage_end],total_surplus)]
	gen_and_storage_shape = [x-y for x,y in zip(rengen_during_outage_post_curtailment,new_batt_loadshape)]
	# According to David – storage should be flipped. Discharging is positive. Charging is negative. 
	storage_shapes_for_plot = [-1 * x for x in new_batt_loadshape]

	y_axis_names = ["All loads loadshapes (kW)","All renewable generators loadshapes (kW)","All storage shapes (kW)","Generation and storage (added together)"]
	plotting_variables = [all_loads_shapes_kw[outage_start:outage_end], rengen_during_outage_post_curtailment, storage_shapes_for_plot, gen_and_storage_shape]

	start_time = pd.Timestamp(f"{year}-01-01") + pd.Timedelta(hours=outage_start)
	for idx in range(len(plotting_variables)):
		# Traces for gen, load, storage.
		trace = graph_objects.Scatter(
			x = pd.to_datetime(range(outage_length), unit = 'h', origin = start_time),
			y = plotting_variables[idx],
			showlegend = True,
			name = y_axis_names[idx],
			hoverlabel = dict(namelength = -1)
		)
		traces.append(trace)

	# Plots load traces, gen traces, storage traces.
	layout = graph_objects.Layout(
		title = f'{mg_key} Generation, Load, and Storage in Fully Renewable Microgrid During Outage',
		xaxis = dict(title = 'Date'),
		yaxis = dict(title = "kW"),
		font = dict(
			family="sans-serif",
			color="black"
		)
	)
	fig = graph_objects.Figure(traces, layout)
	out_name = f'{mg_key}_gen_load_storage.plot.html'
	offline.plot(fig, filename=out_name, auto_open=False)
	return out_name

def make_chart_from_csv(csvName, y_list, year, microgrids, chart_name, y_axis_name, outage_start, outage_length, batt_kwh_ratings, fossil_kw_ratings, logger, vsource_kw_ratings={}, rengen_kw_ratings={}, rengen_mgs={}):
	'''
	Plot the contents of a csv generated by newQstsPlot().

	:param csvName: CSV name generated by newQstsPlot(). Prefix is timezcontrol.
	:type csvName: str
	:param y_list: columns in the CSV generated by newQstsPlot() that are to be used as Y-axes
	:type y_list: list
	:param year: year of analysis
	:type year: int
	:param microgrids: all of the microgrid definitions (as defined by microgrid_gen_mgs.py) for the given circuit
	:type microgrids: dict
	:param chart_name: denotes whether plot is for gen, load, or control. Becomes chart title.
	:type chart_name: str
	:param y_axis_name: key for y axis. Different for each of gen/load/control.
	:type y_axis_name: str
	:type outage_start: int
	:param outage_end: hour marking end of outage
	:type outage_end: int
	:param outage_length: length of outage in hours
	:type outage_length: int
	:param batt_kwh_ratings: kwh ratings for each battery in circuit, keyed by microgrid name
	:type batt_kwh_ratings: dict
	:param fossil_kw_ratings: kw ratings for every fossil generator in circuit, keyed by microgrid name
	:type fossil_kw_ratings: dict
	:param vsource_kw_ratings: kw ratings for each microgrid-forming vsource in circuit (aka largest fossil generator in microgrids that were replaced with a vsource of identical size), keyed by microgrid name
	:type vsource_kw_ratings: dict
	:param rengen_kw_ratings: kw ratings for each rengen object in circuit, keyed by microgrid name
	:type rengen_kw_ratings: dict
	:param rengen_mgs: load, rengen, cumulative battery, surplus rengen, and generic loadshapes during outage of microgrid with no fossil generators
	:type rengen_mgs: dict
	:return: no return value
	:rtype: None
	'''
	rengen_proportional_loadshapes = form_rengen_proportional_loadshapes(rengen_mgs, rengen_kw_ratings, microgrids)
	storage_proportional_loadshapes = form_storage_proportional_loadshapes(rengen_mgs, batt_kwh_ratings, microgrids) # Divide batteries into microgrids, find mg total kwh capacities for storage, and form element specific loadshapes.
	if chart_name == 'Load Voltage':
		y_list = [*y_list, *_LINE_VOLTAGES]
	fossil_outage_kwh, diesel_dict, natural_gas_dict, fossil_traces, batt_cycles, glc_traces = extract_charting_data(csvName, microgrids, y_list, outage_start, outage_length, fossil_kw_ratings, vsource_kw_ratings, year, rengen_mgs, storage_proportional_loadshapes, batt_kwh_ratings, rengen_proportional_loadshapes, logger,
		require_all_generators=chart_name == 'Generator Output')
	if chart_name == 'Generator Output':
		make_fossil_loading_chart(csvName, fossil_traces, fossil_outage_kwh, diesel_dict, natural_gas_dict)
		make_batt_cycle_chart(csvName, batt_cycles)
	ansi_bands = True if chart_name == 'Load Voltage' else False
	make_glc_plots(csvName, chart_name, y_axis_name, glc_traces, outage_start, outage_length, year, ansi_bands)
	return diesel_dict, natural_gas_dict

def form_rengen_proportional_loadshapes(rengen_mgs, rengen_kw_ratings, microgrids):
	'''
	:param rengen_mgs: load, rengen, cumulative battery, surplus rengen, and generic loadshapes during outage of microgrid with no fossil generators
	:type rengen_mgs: dict
	:param rengen_kw_ratings: kw ratings for each rengen object in circuit, keyed by microgrid
	:type rengen_kw_ratings: dict
	:param microgrids: all of the microgrid definitions (as defined by microgrid_gen_mgs.py) for the given circuit
	:type microgrids: dict
	:return: loadshapes for each rengen object organized by microgrid
	:rtype: dict
	'''
	# Define variable to house all rengen element-specific loadshapes organized by microgrid. 
	rengen_proportional_loadshapes = {}
	# Make load loadshape outage patch. Subtract surplus from rengen, add rengen and storage, and compare to load loadshapes. Inequalities = 0, equalities = 1.  
	for mg_key in rengen_mgs:
		# Both gen and storage shapes after running battery algorithm.
		rengen_during_outage_post_curtailment = [x-y for x,y in zip(rengen_mgs[mg_key]["All rengen loadshapes during outage (kw)"],rengen_mgs[mg_key]["Surplus rengen"])]
		# play() stores battery discharge as positive kW and charging as negative.
		gen_and_storage_shape = [round(x+y, 8) for x,y in zip(rengen_during_outage_post_curtailment,rengen_mgs[mg_key]["Cumulative battery loadshape during outage (kw)"])]
		loadshapes_rounded = [round(num, 8) for num in rengen_mgs[mg_key]["All loads loadshapes during outage (kw)"]]
		generic_mg_loadshape = [1 if x==y else 0 for x,y in zip(gen_and_storage_shape,loadshapes_rounded)] # Bool indicator if generator and storage can support load for each hour during outage.
		rengen_mgs[mg_key]["Generic loadshape (kw)"] = generic_mg_loadshape

		if 'renewable_kw' in rengen_mgs[mg_key]:
			rengen_proportional_loadshapes[mg_key] = rengen_mgs[mg_key]['renewable_kw']
			continue
		# Legacy aggregate-only balances have no per-device schedules.
		mg_specific_rengen = {} # Define temporary variable to grab the kw ratings of rengen elements specific to current microgrid. 
		mg_proportional_rengen_shapes = {} # Define sub dictionary to be added to collection of all dictionaries.
		for item in rengen_kw_ratings.get(mg_key, {}):
			if microgrids[mg_key]['gen_bus'] in item or item in microgrids[mg_key]['gen_obs_existing']:
				mg_specific_rengen[item] = float(rengen_kw_ratings.get(mg_key).get(item))
		total_mg_rengen_capacity_kw = sum(mg_specific_rengen.values())
		for element in mg_specific_rengen:
			factor = mg_specific_rengen[element] / total_mg_rengen_capacity_kw
			# Add each element's loadshapes to mg specific dictionary. 
			mg_proportional_rengen_shapes[element] = [x*factor for x in rengen_during_outage_post_curtailment]
		# Finally, add all mg specific loadshapes to all mgs dictionary variable.
		rengen_proportional_loadshapes[mg_key] = mg_proportional_rengen_shapes
	return rengen_proportional_loadshapes

def form_storage_proportional_loadshapes(rengen_mgs, batt_kwh_ratings, microgrids):
	'''
	:param rengen_mgs: load, rengen, cumulative battery, surplus rengen, and generic loadshapes during outage of microgrid with no fossil generators
	:type rengen_mgs: dict
	:param batt_kwh_ratings: kwh ratings for each battery in circuit, keyed by microgrid
	:type batt_kwh_ratings: dict
	:param microgrids: all of the microgrid definitions (as defined by microgrid_gen_mgs.py) for the given circuit
	:type microgrids: dict
	:return: loadshapes for each battery organized by microgrid
	:rtype: dict
	'''
	storage_proportional_loadshapes = {} # Define variable to house all storage element-specific loadshapes organized by microgrid.
	for mg_key in rengen_mgs:
		if 'storage_kw' in rengen_mgs[mg_key]:
			storage_proportional_loadshapes[mg_key] = rengen_mgs[mg_key]['storage_kw']
			continue
		# Legacy aggregate-only balances have no per-device schedules.
		mg_specific_storage = {} # Define temporary variable to grab the kwh ratings of storage elements specific to current microgrid.
		mg_proportional_storage_shapes = {} # Define sub dictionary to be added to collection of all dictionaries.
		for item in batt_kwh_ratings.get(mg_key, {}):
			if microgrids[mg_key]["gen_bus"] in item or item in microgrids[mg_key]['gen_obs_existing']:
				mg_specific_storage[item] = float(batt_kwh_ratings.get(mg_key).get(item))
		total_mg_storage_capacity_kwh = sum(mg_specific_storage.values())
		for element in mg_specific_storage:
			factor = mg_specific_storage[element] / total_mg_storage_capacity_kwh
			# Add each element's loadshapes to mg specific dictionary. 
			mg_proportional_storage_shapes[element] = [x*factor for x in rengen_mgs[mg_key]["Cumulative battery loadshape during outage (kw)"]]
		# Finally, add all mg specific loadshapes to all mgs dictionary variable.
		storage_proportional_loadshapes[mg_key] = mg_proportional_storage_shapes
	return storage_proportional_loadshapes

def get_diesel_interpolator():
	'''Get interpolator once using lazy-initialized singleton pattern.'''
	if not hasattr(get_diesel_interpolator, '_interpolator'):
		get_diesel_interpolator._interpolator = RegularGridInterpolator((DIESEL_GENERATOR_SIZES, LOAD_LEVELS), DIESEL_CONSUMPTION_GAL_PER_HOUR)
	return get_diesel_interpolator._interpolator

def _fuel_rate(interpolator, generator_size, load_fraction):
	"""Clamp only active loading to the table endpoints. Return None for unsupported ratings."""
	if not math.isfinite(load_fraction):
		return None
	if load_fraction <= 0:
		return 0.0
	sizes, levels = interpolator.grid
	if not sizes[0] <= generator_size <= sizes[-1]:
		return None
	fraction = min(max(load_fraction, levels[0]), levels[-1])
	return float(interpolator((generator_size, fraction)))

def estimate_diesel_consumption(generator_size, load_fraction):
	"""Return gallons/hour, or None if the generator's kW rating is unsupported."""
	return _fuel_rate(get_diesel_interpolator(), generator_size, load_fraction)

def get_natural_gas_interpolator():
	'''Get interpolator once using lazy-initialized singleton pattern.'''
	if not hasattr(get_natural_gas_interpolator, '_interpolator'):
		get_natural_gas_interpolator._interpolator = RegularGridInterpolator((NATURAL_GAS_GENERATOR_SIZES, LOAD_LEVELS), NATURAL_GAS_CONSUMPTION_MMBTU)
	return get_natural_gas_interpolator._interpolator

def estimate_natural_gas_consumption(generator_size, load_fraction):
	"""Return MMBtu/hour, or None if the generator's kW rating is unsupported."""
	return _fuel_rate(get_natural_gas_interpolator(), generator_size, load_fraction)

def _sum_if_known(values):
	"""A missing fuel or storage estimate makes the dependent total unavailable."""
	# A few ulps of accumulated error can require a second tank when
	# hourly consumption adds up to exactly one tank.
	values = list(values)
	return None if None in values else math.fsum(values)

def remove_trailing_numbers(s):
	'''
	Regex to match a period followed by one or more numbers and optional repetitions of ".<number>". Separates phases at end of string and returns both string sections.
	'''
	match = re.search(r'(\.\d+)+$', s)
	if match:
		phases = match.group(0)  # Extract the matched trailing part
		cleaned_string = s[:match.start()]  # Everything before the match
	else:
		phases = ''  # Nothing to remove
		cleaned_string = s  # Original string remains unchanged
	return cleaned_string, phases

def get_generator_type(monitor, name):
	'''
	Returns prefix to dss object if prefix is solar, wind, fossil, or battery. Otherwise, returns None.
	'''
	parts = name.split('_', 1)
	generator_type = None
	if monitor == 'mongenerator' and parts[0] in {'solar', 'wind', 'fossil', 'battery'}:
		generator_type = parts[0]
	elif monitor == 'monvsource' and parts[0] == 'leadgen':
		generator_type = parts[0]
	return generator_type

def sanitize_series(values, label, logger=None, axis_hint=None, max_ratio_threshold=1e6, hard_clip_abs=None, expected_len=None):
    '''
    Coerce values to numeric list, remove infinities, detect & optionally clip outliers.
    Returns (clean_list, diagnostics_dict).
    - values: sequence-like (pandas Series, list, numpy array)
    - label: string for logging
    - axis_hint and max_ratio_threshold are accepted for compatibility
    - expected_len: if provided, result will be padded/truncated to this length
    '''
    diagnostics = {'clipped': False, 'nan_count': 0, 'max': None, 'median': None}
    s = pd.Series(values)
    s = pd.to_numeric(s, errors='coerce')
    s = s.replace([np.inf, -np.inf], np.nan)
    diagnostics['nan_count'] = int(s.isna().sum())
    if s.count() == 0:
        if logger:
            logger.warning(f'[sanitize_series] all values non-numeric for {label}; returning zeros.')
        out = [0.0] * (expected_len if expected_len is not None else len(s))
        return out, diagnostics
    med = float(s.median())
    mx = float(s.max())
    diagnostics['max'] = mx
    diagnostics['median'] = med
    # A long idle period can make the median arbitrarily small. Preserve
    # measured overloads and reverse flows unless a caller requests clipping.
    if hard_clip_abs is not None:
        bound = abs(hard_clip_abs)
        diagnostics['clipped'] = bool((s.abs() > bound).any())
        s = s.clip(lower=-bound, upper=bound)
    s_clean = s.fillna(0.0).astype(float)
    out = s_clean.tolist()
    # Pad/truncate if expected_len provided
    if expected_len is not None:
        if len(out) < expected_len:
            pad_val = out[-1] if len(out) > 0 else 0.0
            out = out + [pad_val] * (expected_len - len(out))
        elif len(out) > expected_len:
            out = out[:expected_len]
    return out, diagnostics

def _warn_generator_limits(mg, name, duty, rating, logger):
	"""Report infeasible net kW once per machine, without changing its dispatch."""
	# Ignore solver and monitor noise up to 0.01% of nameplate, at least 1 W.
	tolerance = max(1e-3, rating * 1e-4)
	over = duty[duty > rating + tolerance]
	reverse = -duty[duty < -tolerance]
	issues = []
	if over.size:
		issues.append(f'Output exceeded the {rating} kW rating in {over.size} outage {"hour" if over.size == 1 else "hours"}. '
			f'Peak output was {round(float(over.max()), 5)} kW, an excess of {round(float(over.max() - rating), 5)} kW. '
			'Check dispatch or add capacity.')
	if reverse.size:
		issues.append(f'The simulation required reverse power in {reverse.size} outage {"hour" if reverse.size == 1 else "hours"}. '
			f'Peak absorption was {round(float(reverse.max()), 5)} kW. Check curtailment, storage or generator dispatch.')
	if issues and logger:
		message = f'{mg} generator {name} cannot follow the simulated outage dispatch. ' + ' '.join(issues)
		_warn_once(message, logger)


def _warn_once(message, logger):
	if os.path.exists('user_warnings.txt'):
		with open('user_warnings.txt') as warnings:
			if any(line.rstrip() == message for line in warnings):
				return
	microgridup._warn_user(message, logger)


def extract_charting_data(csvName, microgrids, y_list, outage_start, outage_length, fossil_kw_ratings, vsource_kw_ratings, year, rengen_mgs, storage_proportional_loadshapes, batt_kwh_ratings, rengen_proportional_loadshapes, logger, *, require_all_generators=False):
	'''
	:param csvName: CSV name generated by newQstsPlot. Prefix is timezcontrol.
	:type csvName: str
	:param microgrids: all of the microgrid definitions (as defined by microgrid_gen_mgs.py) for the given circuit
	:type microgrids: dict
	:param y_list: columns in the CSV generated by newQstsPlot that are to be used as Y-axes
	:type y_list: list
	:param outage_start: hour marking start of outage
	:type outage_start: int
	:param outage_length: length of outage in hours
	:type outage_length: int
	:param fossil_kw_ratings: kw ratings for every fossil generator in circuit, keyed by microgrid
	:type fossil_kw_ratings: dict
	:param vsource_kw_ratings: kw ratings for each microgrid-forming vsource in circuit (aka largest fossil generator in microgrids that were replaced with a vsource of identical size), keyed by microgrid
	:type vsource_kw_ratings: dict
	:param year: year of analysis
	:type year: int
	:param rengen_mgs: load, rengen, cumulative battery, surplus rengen, and generic loadshapes during outage of microgrid with no fossil generators
	:type rengen_mgs: dict
	:param storage_proportional_loadshapes: loadshapes for each battery organized by microgrid
	:type storage_proportional_loadshapes: dict
	:param batt_kwh_ratings: kwh ratings for each battery in circuit, keyed by microgrid
	:type batt_kwh_ratings: dict
	:param rengen_proportional_loadshapes: loadshapes for each rengen object organized by microgrid
	:type rengen_proportional_loadshapes: dict
	:return: total fossil output in kWh (None if unmeasured), diesel consumption in gallons during the outage (keyed by legend group), natural gas consumption in mmbtu during the outage (keyed by legend group), plotly Scatter objects representing fossil loading percent, number of battery cycles each battery experiences (keyed by battery name and phase), list of 3 traces (plotly Scatter objects) for gen/load/control
	:rtype: int, dict, dict, list, dict, list
	'''
	diesel_dict, natural_gas_dict, fossil_traces = {}, {}, []
	batt_cycles, unreasonable_voltages, glc_traces = {}, {}, []
	fossil_outage_kwh = 0.0
	csv_outage_start, csv_outage_end = 24, 24 + outage_length # newQstsPlot runs from 24h before to 24h after outage
	expected_len = outage_length + 48
	# A complete generator report needs every enabled fossil unit. An
	# entirely absent monitor must not lower the island's fuel estimate.
	expected = {}
	if require_all_generators:
		for kind, fleet in (('monvsource', vsource_kw_ratings), ('mongenerator', fossil_kw_ratings)):
			for mg, devices in fleet.items():
				for name in devices:
					expected[kind, name.casefold()] = mg
	try:
		gen_data = pd.read_csv(csvName)
		if 'Name' not in gen_data:
			raise ValueError('missing Name column')
	except (OSError, ValueError) as error:
		if logger:
			logger.warning(f'Failed to read CSV {csvName}: {error}')
		gen_data = pd.DataFrame(columns=['Name'])
	# Resolve exact equipment names. A bus such as 1 is not the owner of
	# leadgen_10, and an existing generator can form an island at another bus.
	owners = {}
	for mg, spec in microgrids.items():
		for meter in spec.get('loads', ()):
			owners['monload', meter.casefold()] = mg
		for device in spec.get('gen_obs_existing', ()):
			owners['mongenerator', device.casefold()] = mg
		for kind in ('battery', 'wind', 'solar', 'fossil'):
			owners['mongenerator', f"{kind}_{spec['gen_bus']}".casefold()] = mg
		# Devices connected at the DER bus may use custom names absent from
		# gen_obs_existing. Match the exact devices used by the balance.
		for by_island in (rengen_proportional_loadshapes, storage_proportional_loadshapes, batt_kwh_ratings, fossil_kw_ratings):
			for device in by_island.get(mg, {}):
				owners['mongenerator', device.casefold()] = mg
		for source in vsource_kw_ratings.get(mg, {}):
			owners['monvsource', source.casefold()] = mg
			owners['unknown', 'line.line_for_' + source.casefold()] = mg
		switch = microgridup_validation._microgrid_switch(spec)
		if switch:
			for kind in ('line', 'transformer'):
				owners['unknown', f'{kind}.{switch}'.casefold()] = mg
	# Loop through objects in circuit by monitor
	for monitor_name_phases in gen_data['Name'].dropna().unique():
		# Switch rows use raw DSS names, including any hyphens in the ID.
		if monitor_name_phases.startswith(('line.', 'transformer.')) or '-' not in monitor_name_phases:
			monitor, name_phases = 'unknown', monitor_name_phases
		else:
			monitor, name_phases = monitor_name_phases.split('-', 1)
		# Separate phases.
		name = name_phases
		if (monitor, name.casefold()) not in owners:
			name, _ = remove_trailing_numbers(name_phases)
		# If object is a generator, name will start with 'solar_', 'wind_', or 'fossil_'. If object is a vsource, name may start with 'leadgen_', or it may not in which case it is merely a vsource.
		generator_type = get_generator_type(monitor, name) # E.g. leadgen, 634_air_control. Returns None if object is not a generator. 

		legend_group = owners.get((monitor, name.casefold()), 'Not_in_MG')
		expected.pop((monitor, name.casefold()), None)
		frame = gen_data[gen_data['Name'] == monitor_name_phases]
		is_switch = 'Type' in frame and frame['Type'].eq('Switch').all()
		if is_switch:
			# OMF records switch actions at one-based simulation steps. Grid
			# switches start closed. Lead generators open at the first step.
			events = frame.drop_duplicates('hour', keep='last').set_index('hour')['Tap(pu)']
			frame = events.reindex(range(1, expected_len + 1)).ffill().fillna(1).to_frame()
		manual = not is_switch and bool(rengen_mgs) and legend_group in rengen_mgs
		channels = y_list
		if generator_type in {'fossil', 'leadgen', 'battery'}:
			# Fuel and battery throughput are whole-machine quantities. Where
			# OMF cannot map every conductor, use the terminal monitor instead.
			if generator_type == 'fossil' and 'Terminal(kW)' in frame and frame['Terminal(kW)'].notna().any():
				channels = ['Terminal(kW)']
			power = frame.reindex(columns=channels).apply(pd.to_numeric, errors='coerce').dropna(axis=1, how='all')
			required = 0 if generator_type == 'battery' else max(1, power.shape[1])
			output = power.sum(axis=1, min_count=required).to_numpy(dtype=float)
			if monitor == 'mongenerator':
				output = -output
			if generator_type != 'battery':
				duty = output[csv_outage_start:csv_outage_end]
				wrong_hours = 'hour' in frame and not np.array_equal(
					frame['hour'].iloc[csv_outage_start:csv_outage_end], _outage_monitor_hours(outage_start, outage_length))
				if wrong_hours or len(duty) != outage_length or not np.isfinite(duty).all():
					fossil_outage_kwh = None
					diesel_dict[legend_group] = natural_gas_dict[legend_group] = None
					if logger:
						_warn_once(f'{legend_group} generator {name} is missing outage power readings. '
							'Output, fuel and fuel storage totals are unavailable.', logger)
					continue
			output = np.pad(output[:expected_len], (0, max(0, expected_len - len(output))))
		if generator_type == 'battery':
			rating = float(batt_kwh_ratings.get(legend_group, {}).get(name_phases) or 0)
			if rating > 0:
				if manual:
					output[csv_outage_start:csv_outage_end] = storage_proportional_loadshapes[legend_group].get(name_phases, 0)
				batt_cycles[monitor_name_phases] = float(np.abs(output).sum()) / (2.0 * rating)
			elif logger:
				logger.warning(f'Missing or zero kWh rating for {name}. Skipping cycle count.')
		if generator_type in {'fossil', 'leadgen'}:
			# A voltage source can absorb surplus. Count only generated energy.
			generated = duty[duty > 1e-6]
			if fossil_outage_kwh is not None:
				fossil_outage_kwh += float(generated.sum())
			ratings = fossil_kw_ratings if generator_type == 'fossil' else vsource_kw_ratings
			rating = float(ratings.get(legend_group, {}).get(name) or 0)
			if math.isfinite(rating) and rating > 0:
				_warn_generator_limits(legend_group, name, duty, rating, logger)
				# Only fuel rates use the table's 25–100% loading limits.
				fractions = generated / rating
				diesel = _sum_if_known(estimate_diesel_consumption(rating, f) for f in fractions)
				gas = _sum_if_known(estimate_natural_gas_consumption(rating, f) for f in fractions)
				if logger and (diesel is None or gas is None):
					missing = []
					if diesel is None:
						missing.append(f'diesel ({DIESEL_GENERATOR_SIZES[0]}–{DIESEL_GENERATOR_SIZES[-1]} kW)')
					if gas is None:
						missing.append(f'natural gas ({NATURAL_GAS_GENERATOR_SIZES[0]}–{NATURAL_GAS_GENERATOR_SIZES[-1]} kW)')
					microgridup._warn_user(f'{legend_group} generator {name} ({rating:g} kW) is outside the fuel tables for '
						+ ' and '.join(missing) + '. Affected fuel and storage estimates are unavailable.', logger)
				graph_start_time = pd.Timestamp(f'{year}-01-01') + pd.Timedelta(hours=outage_start-24)
				fossil_traces.append(graph_objects.Scatter(
					x=pd.to_datetime(range(expected_len), unit='h', origin=graph_start_time),
					y=output * 100 / rating, legendgroup=legend_group,
					mode='lines+markers' if 'Terminal(kW)' in channels else None,
					legendgrouptitle_text=legend_group, name=monitor_name_phases,
					hoverlabel=dict(namelength=-1)))
			else:
				diesel = gas = None if generated.size else 0.0
				if logger:
					microgridup._warn_user(f'{legend_group} generator {name} has no valid kW rating. '
						'Loading and any fuel and storage estimates for this generator are unavailable.', logger)
			diesel_dict[legend_group] = _sum_if_known((diesel_dict.get(legend_group, 0), diesel))
			natural_gas_dict[legend_group] = _sum_if_known((natural_gas_dict.get(legend_group, 0), gas))

		# Manual dispatch is per device. Split it across the monitored phases.
		phase_count = sum(col in frame and frame[col].notna().any() for col in channels)
		for y_name in channels:

			# Defensive numeric conversion -> numpy array of expected_len
			raw_series = frame[y_name] if y_name in frame.columns else pd.Series(dtype='float64')
			numeric = pd.to_numeric(raw_series, errors='coerce').replace([np.inf, -np.inf], np.nan) # Replace +/-infinity with NaN
			if numeric.count() == 0:
				continue  # The meter has no such phase.
			if logger:
				logger.debug(f'[extract_charting_data] {csvName}:{monitor_name_phases}:{y_name} coercion -> count={int(numeric.count())} nan={int(numeric.isna().sum())}')
			# Fill NaN with 0 for plotting, then make numpy array
			numeric_filled = numeric.fillna(0.0).astype(float)
			vals = numeric_filled.to_numpy(dtype=float)
			# Ensure length matches expected_len (pad/truncate)
			if len(vals) != expected_len:
				msg = f'[extract_charting_data] Series {csvName}:{monitor_name_phases}:{y_name} length {len(vals)} != expected {expected_len}. Padding/truncating.'
				print(msg)
				if logger:
					logger.warning(msg)
				if len(vals) < expected_len:
					pad_val = vals[-1] if len(vals) > 0 else 0.0
					vals = np.concatenate([vals, np.full(expected_len - len(vals), pad_val)])
				else:
					vals = vals[:expected_len]

			# Traces for gen, load, control. 
			if 'mongenerator' in monitor_name_phases:
				y_axis_arr = (-1.0) * vals  # Original code inverted generation
			else:
				y_axis_arr = vals
			# Splice over the outage portions if manual balance approach was used (rengen only circuit).
			if manual:
				pre = list(y_axis_arr[:csv_outage_start])
				post = list(y_axis_arr[csv_outage_end:])
				splice = []
				if (monitor == 'mongenerator' and generator_type in ('wind','solar')):
					splice = rengen_proportional_loadshapes.get(legend_group, {}).get(name_phases, [])
				elif monitor == 'mongenerator' and generator_type == 'battery':
					splice = storage_proportional_loadshapes.get(legend_group, {}).get(name_phases, [])
				elif monitor == 'monload':
					splice = rengen_mgs.get(legend_group, {}).get('Generic loadshape (kw)', [])
				# Normalize splice length to outage_length
				if len(splice) != outage_length:
					msg = f'[extract_charting_data] splice length for {monitor_name_phases} is {len(splice)} (expected {outage_length}). Adjusting.'
					print(msg)
					if logger:
						logger.warning(msg)
					if len(splice) < outage_length:
						pad_val = splice[-1] if len(splice) > 0 else 0.0
						splice = splice + [pad_val] * (outage_length - len(splice))
					else:
						splice = splice[:outage_length]
				if monitor == 'mongenerator':
					splice = [kw / phase_count for kw in splice]
				y_axis = pre + splice + post
			else:
				y_axis = list(y_axis_arr)

			# The manual outage indicator has no solved voltage to check.
			if '_load' in csvName:
				svals = np.r_[vals[:csv_outage_start], vals[csv_outage_end:]] if manual else vals
				if (svals > 1.05).any() or (svals < 0.95).any():
					unreasonable_voltages[f'{monitor_name_phases}_{y_name}'] = monitor_name_phases

			# Final sanitization for plotting
			axis_hint = 'kW' if ('kW' in y_name or 'Gen' in y_name) else ('PU' if ('PU' in y_name or 'V' in y_name) else None)
			y_axis_sanitized, diag = sanitize_series(y_axis, label=f'{csvName}:{monitor_name_phases}:{y_name}', logger=logger, axis_hint=axis_hint, expected_len=expected_len)
			if y_name == 'Terminal(kW)':
				# The supplemental monitor is exported just before restoration.
				y_axis_sanitized = [-v if pd.notna(v) else None for v in numeric]
			# Prepare legend group label for manual-balance
			plot_legend_group = legend_group
			if manual:
				label = 'Outage load balance (1 = met, 0 = shortfall), voltage unavailable' if monitor == 'monload' else 'Manual outage dispatch'
				if monitor == 'monload' and name.casefold() in rengen_mgs[legend_group].get('shed_loads', ()):
					# A feasible critical-load balance says nothing about voltage
					# or service at meters intentionally disconnected.
					y_axis_sanitized[csv_outage_start:csv_outage_end] = [None] * outage_length
					label = 'Noncritical load shed during outage'
				plot_legend_group = f'{legend_group} – {label}'
			trace_name = monitor_name_phases + '_' + y_name
			if is_switch:
				trace_name = monitor_name_phases + ' (1 = closed)'
			elif trace_name in unreasonable_voltages:
				trace_name += '_[voltage_violation]'
			# Final trace - only add if we have finite numeric data
			try:
				graph_start_time = pd.Timestamp(f'{year}-01-01') + pd.Timedelta(hours=outage_start-24)
				trace = graph_objects.Scatter(
					x = pd.to_datetime(range(expected_len), unit='h', origin=graph_start_time),
					y = y_axis_sanitized,
					mode = 'lines+markers' if y_name == 'Terminal(kW)' else None,
					line_shape = 'hv' if is_switch else 'linear',
					legendgroup = plot_legend_group,
					legendgrouptitle_text = plot_legend_group,
					showlegend = True,
					name = trace_name,
					hoverlabel = dict(namelength = -1)
				)
				glc_traces.append(trace)
			except Exception as e:
				msg = f'[extract_charting_data] failed to create trace for {monitor_name_phases}:{y_name}: {e}'
				print(msg)
				if logger:
					logger.warning(msg)
	for (_, name), mg in expected.items():
		fossil_outage_kwh = None
		diesel_dict[mg] = natural_gas_dict[mg] = None
		if logger:
			_warn_once(f'{mg} generator {name} is missing its power monitor. '
				'Output, fuel and fuel storage totals are unavailable.', logger)
	return fossil_outage_kwh, diesel_dict, natural_gas_dict, fossil_traces, batt_cycles, glc_traces

def make_fossil_loading_chart(csvName, fossil_traces, fossil_outage_kwh, diesel_dict, natural_gas_dict):
	'''
	:param csvName: CSV name generated by newQstsPlot. Prefix is timezcontrol.
	:type csvName: str
	:param fossil_traces: ploty Scatter objects representing fossil loading percent
	:type fossil_traces: list
	:param diesel_dict: stores diesel consumption in gallons during the outage, keyed by legend group
	:type diesel_dict: dict
	:param natural_gas_dict: stores natural gas consumption in mmbtu during the outage, keyed by legend group
	:type natural_gas_dict: dict
	:return: don't return anything. Instead, plot figure to file.
	:rtype: None 
	'''
	# Make fossil genset loading plot. 
	new_layout = graph_objects.Layout(
		title = f"Fossil Genset Loading Percentage ({csvName})",
		xaxis = dict(title = 'Date'),
		yaxis = dict(title = 'Fossil Percent Loading'),
		font = dict(family="sans-serif", color="black"))
	fossil_fig = graph_objects.Figure(fossil_traces, new_layout)
	offline.plot(fossil_fig, filename=f'{csvName}_fossil_loading.plot.html', auto_open=False)
	# Calculate total fossil genset consumption and make fossil fuel consumption chart. 
	fossil_outage_kwh = 'Unavailable' if fossil_outage_kwh is None else f'{fossil_outage_kwh:e}'
	def fuel_total(amounts):
		total = _sum_if_known(amounts.values())
		return 'Unavailable' if total is None else f'{total:e}'
	total_gal_diesel = fuel_total(diesel_dict)
	total_mmbtu_gas = fuel_total(natural_gas_dict)
	# Make fossil fuel consumption chart. 
	diesel_dict = dict(sorted(diesel_dict.items()))
	natural_gas_dict = dict(sorted(natural_gas_dict.items()))
	# Distinct offset groups keep the secondary-axis bars from hiding the diesel bars.
	fig = subplots.make_subplots(shared_xaxes=True, specs=[[{"secondary_y": True}]])
	fig.add_trace(graph_objects.Bar(x=list(diesel_dict), y=list(diesel_dict.values()),
		name="Diesel", offsetgroup='diesel'), secondary_y=False)
	fig.add_trace(graph_objects.Bar(x=list(natural_gas_dict), y=list(natural_gas_dict.values()),
		name="Gas", offsetgroup='gas'), secondary_y=True)
	# A missing bar must be distinguishable from zero consumption.
	labels = []
	for mg, gallons in diesel_dict.items():
		missing = []
		if gallons is None:
			missing.append('diesel')
		if natural_gas_dict.get(mg) is None:
			missing.append('gas')
		labels.append(f'{mg}<br>{" and ".join(missing)} unavailable' if missing else mg)
	fig.update_xaxes(type='category', tickvals=list(diesel_dict), ticktext=labels)
	fig.update_yaxes(rangemode='nonnegative')
	fig.update_layout(
		barmode='group',
		title_text = f"Diesel and Natural Gas Equivalent Consumption During Outage By Microgrid<br><sup>Total Consumption in Gallons of Diesel = {total_gal_diesel} || Total Consumption in MMBTU Natural Gas = {total_mmbtu_gas} || Total Output in kWh = {fossil_outage_kwh}</sup>",
		font = dict(family="sans-serif", color="black"),
		legend=dict(orientation='h'))
	fig.update_xaxes(title_text="Microgrid")
	fig.update_yaxes(title_text="Gallons of Diesel Equivalent Consumed During Outage", secondary_y=False)
	fig.update_yaxes(title_text="MMBTU of Natural Gas Equivalent Consumed During Outage", secondary_y=True)
	offline.plot(fig, filename=f'{csvName}_fuel_consumption.plot.html', auto_open=False)

def make_batt_cycle_chart(csvName, batt_cycles):
	'''
	:param csvName: CSV name generated by newQstsPlot. Prefix is timezcontrol.
	:type csvName: str
	:param batt_cycles: stores number of battery cycles each battery experiences, keyed by battery monitor
	:type batt_cycles: dict
	:return: don't return anything. Instead, plot figure to file.
	:rtype: None 
	'''
	# Make battery cycles bar chart.
	batt_cycles = dict(sorted(batt_cycles.items()))
	new_trace = graph_objects.Bar(
		x = list(batt_cycles.keys()), 
		y = list(batt_cycles.values()))
	new_layout = graph_objects.Layout(
		title = "Battery Cycles During Analysis Period",
		xaxis = dict(title = 'Battery'),
		yaxis = dict(title = 'Cycles'),
		font = dict(family="sans-serif", color="black"))
	new_fig = graph_objects.Figure(new_trace, new_layout)
	offline.plot(new_fig, filename=f'{csvName}_battery_cycles.plot.html', auto_open=False)

def make_glc_plots(csvName, chart_name, y_axis_name, glc_traces, outage_start, outage_length, year, ansi_bands):
	'''
	:param csvName: CSV name generated by newQstsPlot. Prefix is timezcontrol.
	:type csvName: str
	:param chart_name: denotes whether plot is for gen, load, or control. Becomes chart title.
	:type chart_name: str
	:param y_axis_name: key for y axis. Different for each of gen/load/control.
	:type y_axis_name: str
	:param glc_traces: list of 3 traces (plotly Scatter objects) for gen/load/control
	:type glc_traces: list
	:param outage_start: hour marking start of outage
	:type outage_start: int
	:param outage_length: length of outage in hours
	:type outage_length: int
	:param year: year of analysis
	:type year: int
	:param ansi_bands: in load plot, red dotted lines denoting 0.9 - 1.1 of load voltage
	:type ansi_bands: bool
	:return: don't return anything. Instead, plot figure to file.
	:rtype: None
	'''
	# Plots for gen, load, control.
	layout = graph_objects.Layout(
		title = f'{chart_name} <br><sup>Dotted black lines indicate outage start and end times</sup>',
		xaxis = dict(title = 'Date'),
		yaxis = dict(title = y_axis_name),
		font = dict(family="sans-serif", color="black"))
	fig = graph_objects.Figure(glc_traces, layout)
	if ansi_bands == True:
		line_style = {'color':'Red', 'width':3, 'dash':'dashdot'}
		fig.add_hline(y=0.95, line=line_style)
		fig.add_hline(y=1.05, line=line_style)
	# Add outage start and end markers.
	outage_line_style = {'color':'Black', 'width':1, 'dash':'dot'}
	start_time = pd.Timestamp(f"{year}-01-01") + pd.Timedelta(hours=outage_start)
	end_time = pd.Timestamp(f"{year}-01-01") + pd.Timedelta(hours=outage_start) + pd.Timedelta(hours=outage_length)
	fig.add_vline(x=start_time, line=outage_line_style)
	fig.add_vline(x=end_time, line=outage_line_style)
	offline.plot(fig, filename=f'{csvName}.plot.html', auto_open=False)

def calculate_land_for_diesel_storage(diesel_gal):
	'''
	Calculate the land area needed to store a volume of diesel. 
	See https://docs.google.com/document/d/1uQEOsu7S90QVoh5zDcpvNW6v4vnIDuTj6mxBBgpHQVs/edit?usp=sharing for research and assumptions.

	:param diesel_gal: volume of diesel in gallons
	:type: float
	:return: area in square feet of footprint of tanks necessary to store specified volume of diesel (does not include buffer zone)
	:rtype: float
	'''
	diesel_gal_per_tank = 18175 
	area_square_feet_per_tank = 320
	area_square_feet = math.ceil(diesel_gal / diesel_gal_per_tank) * area_square_feet_per_tank
	return area_square_feet

def dp(volume, tank_volumes, tank_areas, memo=None):
	"""Minimum storage area allowing a partially filled final tank."""
	if volume <= 0:
		return 0
	if memo is None:
		memo = {}
	# Recurse once per tank type. Recursing once per tank exhausts
	# Python's call stack for long outages and large generator fleets.
	tanks = tuple(sorted(zip(tank_volumes, tank_areas), key=lambda tank: tank[1] / tank[0]))

	def minimum(remaining, index):
		key = (tanks[index:], remaining)
		if key in memo:
			return memo[key]
		size, area = tanks[index]
		count = math.ceil(remaining / size)
		best = count * area
		if index + 1 < len(tanks):
			next_size, next_area = tanks[index + 1]
			for n in range(count - 1, -1, -1):
				rest = remaining - n * size
				# Even a fractional next tank cannot improve this solution.
				# Its area per gallon is the lowest among the remaining types.
				if n * area + rest * next_area / next_size >= best:
					break
				best = min(best, n * area + minimum(rest, index + 1))
		memo[key] = best
		return best

	return minimum(volume, 0)

def calculate_land_for_diesel_storage_optimized(diesel_gal):
	'''
	Calculate the land area needed to store a volume of diesel. 
	See https://docs.google.com/document/d/1uQEOsu7S90QVoh5zDcpvNW6v4vnIDuTj6mxBBgpHQVs/edit?usp=sharing for research and assumptions. Tank sizes taken from: https://western-global.com/us/products/transtank-pro/. 

	:param diesel_gal: volume of diesel in gallons
	:type: float
	'''
	tank_volumes = [3223, 8189, 18175]
	tank_areas = [118 * 96 / 144, 239 * 96 / 144, 480 * 96 / 144] # [78.66666667, 159.33333333, 320]
	area_square_feet = dp(diesel_gal, tank_volumes, tank_areas)
	return area_square_feet

def calculate_land_for_natural_gas_storage(natural_gas_cubic_feet, cng_or_lng='cng'):
	'''
	Calculate the land area needed to store a volume of natural gas. 
	See https://docs.google.com/document/d/1uQEOsu7S90QVoh5zDcpvNW6v4vnIDuTj6mxBBgpHQVs/edit?usp=sharing for research and assumptions.

	:param natural_gas_cubic_feet: volume of natural gas in cubic feet 
	:type: float
	:param cng_or_lng: compressed natural gas (CNG) or liquefied natural gas (LNG). Can be 'cng' or 'lng'
	:type: str
	:return: area in square feet of footprint of tanks necessary to store specified volume of natural gas of specified type (does not include buffer zone)
	:rtype: float
	'''
	if cng_or_lng == 'cng':
		natural_gas_cubic_feet_per_tank = 33840
		area_square_feet_per_tank = 84
		area_square_feet = math.ceil(natural_gas_cubic_feet / natural_gas_cubic_feet_per_tank) * area_square_feet_per_tank
	elif cng_or_lng == 'lng':
		natural_gas_cubic_feet_per_tank = 1245000
		area_square_feet_per_tank = 467.5
		area_square_feet = math.ceil(natural_gas_cubic_feet / natural_gas_cubic_feet_per_tank) * area_square_feet_per_tank
	return area_square_feet

def estimate_fuel_land_use(diesel_dict, natural_gas_dict):
	"""Convert tank footprints in square feet to the acreage used in the report."""
	sqft_per_acre = 43560
	diesel_totals = {}
	for mg, gallons in diesel_dict.items():
		diesel_totals[mg] = None if gallons is None else calculate_land_for_diesel_storage_optimized(gallons) / sqft_per_acre
	natural_gas_totals = {}
	for mg, mmbtu in natural_gas_dict.items():
		natural_gas_totals[mg] = None if mmbtu is None else calculate_land_for_natural_gas_storage(mmbtu / CUBIC_FT_TO_MMBTU) / sqft_per_acre
	return {
		'diesel_storage': diesel_totals,
		'natural_gas_storage': natural_gas_totals
	}

def estimate_fossil_generation_land_use(capacity_mw, diesel_or_natural_gas='diesel'):
	land_acres = None
	if diesel_or_natural_gas == 'diesel':
		land_acres = capacity_mw * 0.08710855
	elif diesel_or_natural_gas == 'natural_gas':
		land_acres = capacity_mw * 0.1164
	return land_acres

def estimate_rengen_land_use(capacity_mw, solar_or_wind='solar'):
	land_acres = None
	if solar_or_wind == 'solar':
		land_acres = capacity_mw * 8.1
	elif solar_or_wind == 'wind':
		land_acres = capacity_mw * 60
	return land_acres

def estimate_battery_land_use(capacity_mwh):
	return capacity_mwh * 0.3

def estimate_generation_land_use(fossil_kw_ratings, vsource_kw_ratings, rengen_kw_ratings, battery_kwh_ratings):
	'''
	Estimate total land used by all generation objects in circuit.

	:param fossil_kw_ratings: kw ratings for every fossil generator in circuit, keyed by microgrid
	:type fossil_kw_ratings: dict
	:param rengen_kw_ratings: kw ratings for each rengen object in circuit, keyed by microgrid
	:type rengen_kw_ratings: dict
	:param battery_kwh_ratings: kwh ratings for each battery in circuit, keyed by microgrid
	:type battery_kwh_ratings: dict
	:return: acres needed to store all generation objects in circuit
	:rtype: float
	'''
	diesel_totals, natural_gas_totals = {}, {}
	for mg in fossil_kw_ratings:
		diesel_mg = 0
		natural_gas_mg = 0
		for gen in fossil_kw_ratings[mg]:
			kw_rating = float(fossil_kw_ratings[mg][gen])
			diesel_mg += estimate_fossil_generation_land_use(kw_rating / 1000, diesel_or_natural_gas='diesel')
			natural_gas_mg += estimate_fossil_generation_land_use(kw_rating / 1000, diesel_or_natural_gas='natural_gas')
		diesel_totals[mg] = diesel_mg
		natural_gas_totals[mg] = natural_gas_mg
	for mg in vsource_kw_ratings:
		diesel_mg = 0
		natural_gas_mg = 0
		for vsource in vsource_kw_ratings[mg]:
			kw_rating = float(vsource_kw_ratings[mg][vsource])
			diesel_mg += estimate_fossil_generation_land_use(kw_rating / 1000, diesel_or_natural_gas='diesel')
			natural_gas_mg += estimate_fossil_generation_land_use(kw_rating / 1000, diesel_or_natural_gas='natural_gas')
		diesel_totals[mg] = diesel_totals.get(mg, 0) + diesel_mg
		natural_gas_totals[mg] = natural_gas_totals.get(mg, 0) + natural_gas_mg
	
	solar_totals, wind_totals = {}, {}
	for mg in rengen_kw_ratings:
		solar_mg = 0
		wind_mg = 0
		for gen in rengen_kw_ratings[mg]:
			kw_rating = float(rengen_kw_ratings[mg][gen])
			gen_type, name = gen.split('_', 1)
			if gen_type == 'solar':
				solar_mg += estimate_rengen_land_use(kw_rating / 1000, gen_type)
			elif gen_type == 'wind':
				solar_mg += estimate_rengen_land_use(kw_rating / 1000, gen_type)
			else:
				raise ValueError(f'Unrecognized generation type: {gen_type}')
		solar_totals[mg] = solar_mg
		wind_totals[mg] = wind_mg
		
	battery_totals = {}
	for mg in battery_kwh_ratings:
		battery_mg = 0
		for battery in battery_kwh_ratings[mg]:
			kwh_rating = float(battery_kwh_ratings[mg][battery])
			battery_mg += estimate_battery_land_use(kwh_rating / 1000)
		battery_totals[mg] = battery_mg

	return {
		'diesel_generation': diesel_totals,
		'natural_gas_generation': natural_gas_totals,
		'solar': solar_totals,
		'wind': wind_totals,
		'battery': battery_totals
	}

def make_sizing_chart(microgrids, out_html, fossil_kw_ratings, vsource_kw_ratings, rengen_kw_ratings, batt_kwh_ratings, diesel_dict, natural_gas_dict):
	'''
	Chart format: 
	Microgrid ID					 mg0 mg1 mg2 mg3 total
	Fossil generation size (kW)
	Diesel fuel (gallons)
	Natural gas fuel (mmbtu)
	Solar generation size (kW)
	Wind generation size (kW)
	Battery storage size (kWh)
	'''
	# Get rengen totals by mg and type.
	rengen_totals = defaultdict(lambda: {'solar': 0, 'wind': 0})
	for mg, generators in rengen_kw_ratings.items():
		for generator, kw_rating in generators.items():
			gen_type = generator.split('_')[0]
			if gen_type == 'solar':
				rengen_totals[mg]['solar'] += float(kw_rating)
			elif gen_type == 'wind':
				rengen_totals[mg]['wind'] += float(kw_rating)
	# Get fossil totals by mg.
	fossil_totals = {mg: sum(float(kw) for kw in generators.values()) 
				  for mg, generators in fossil_kw_ratings.items()}
	for mg, vsources in vsource_kw_ratings.items():
		fossil_totals[mg] = fossil_totals.get(mg, 0) + sum(float(kw) for kw in vsources.values()) # I don't think there can be multiple vsources but this is just in case there are.
	# Get battery totals by mg.
	battery_totals = {mg: sum(float(kwh) for kwh in batteries.values()) 
				   for mg, batteries in batt_kwh_ratings.items()}
	rows = [
		'Fossil generation size (kW)',
		'Diesel fuel (gallons)',
		'Natural gas fuel (mmbtu)',
		'Solar generation size (kW)',
		'Wind generation size (kW)',
		'Battery storage size (kWh)'
	]
	df = pd.DataFrame(index=rows)
	for mg in microgrids:
		df[mg] = [
			fossil_totals.get(mg, 0),
			diesel_dict.get(mg, 0),
			natural_gas_dict.get(mg, 0),
			rengen_totals.get(mg, {}).get('solar', 0),
			rengen_totals.get(mg, {}).get('wind', 0),
			battery_totals.get(mg, 0)
		]
	# Add totals to final column
	df['Total'] = df.sum(axis=1, skipna=False)
	df = df.round(2)
	df = df.rename_axis('Microgrid ID').reset_index()
	table_html = '<h1>Generation Sizes and Fuel Amounts</h1>' + df.to_html(justify='left', na_rep='Unavailable').replace('border="1"','border="0"')
	with open(out_html,'w') as outFile:
		outFile.write('<style>* {font-family:sans-serif}</style>' + '\n' + table_html)

def make_land_use_chart(microgrids, out_html, fossil_kw_ratings, vsource_kw_ratings, rengen_kw_ratings, batt_kwh_ratings, diesel_dict, natural_gas_dict):
	'''
	Chart format: 

	Microgrid ID                  			 mg0 mg1 mg2 mg3 total
	Diesel generation land use (acres)
	Diesel fuel storage land use (acres)
	Natural gas generation land use (acres)
	Natural gas fuel storage land use (acres)
	Solar generation land use (acres)
	Wind generation land use (acres)
	Battery storage land use (acres)
	Total (acres)
	'''
	# Estimate land use by fuel storage.
	fuel_land_use_acres = estimate_fuel_land_use(diesel_dict, natural_gas_dict)
	# Estimate land use by generation and storage.
	generation_land_use_acres = estimate_generation_land_use(fossil_kw_ratings, vsource_kw_ratings, rengen_kw_ratings, batt_kwh_ratings)
	rows = [
		'Diesel generation land use (acres)',
		'Diesel fuel storage land use (acres)',
		'Natural gas generation land use (acres)',
		'Natural gas fuel storage land use (acres)',
		'Solar generation land use (acres)',
		'Wind generation land use (acres)',
		'Battery storage land use (acres)',
		'Total with diesel (acres)',
		'Total with natural gas (acres)'
	]
	df = pd.DataFrame(index=rows)
	for mg in microgrids:
		diesel_gen_land_use = generation_land_use_acres.get('diesel_generation', {}).get(mg, 0)
		diesel_storage_land_use = fuel_land_use_acres.get('diesel_storage', {}).get(mg, 0)
		natural_gas_gen_land_use = generation_land_use_acres.get('natural_gas_generation', {}).get(mg, 0)
		natural_gas_storage_land_use = fuel_land_use_acres.get('natural_gas_storage', {}).get(mg, 0)
		solar_land_use = generation_land_use_acres.get('solar', {}).get(mg, 0)
		wind_land_use = generation_land_use_acres.get('wind', {}).get(mg, 0)
		battery_land_use = generation_land_use_acres.get('battery', {}).get(mg, 0)
		# Total land use for diesel
		total_with_diesel = _sum_if_known([
			diesel_gen_land_use,
			diesel_storage_land_use,
			solar_land_use,
			wind_land_use,
			battery_land_use
		])
		# Total land use for natural gas
		total_with_natural_gas = _sum_if_known([
			natural_gas_gen_land_use,
			natural_gas_storage_land_use,
			solar_land_use,
			wind_land_use,
			battery_land_use
		])
		df[mg] = [
			diesel_gen_land_use,
			diesel_storage_land_use,
			natural_gas_gen_land_use,
			natural_gas_storage_land_use,
			solar_land_use,
			wind_land_use,
			battery_land_use,
			total_with_diesel,
			total_with_natural_gas
		]
	# Add totals to final column
	df['Total'] = df.sum(axis=1, skipna=False)
	df = df.rename_axis('Microgrid ID').reset_index()
	# A single diesel or CNG tank occupies less than 0.005 acres.
	table_html = '<h1>Land Use for Generation and Storage</h1>' + df.to_html(
		justify='left', na_rep='Unavailable', border=0, float_format='{:.6g}'.format)
	with open(out_html,'w') as outFile:
		outFile.write('<style>* {font-family:sans-serif}</style>' + '\n' + table_html)

def _leadgen_objects(generator):
	"""Replace a fossil generator with a switch and an island voltage source."""
	bus, *nodes = generator['bus1'].split('.')
	phases = device_phases(generator)
	# Single-phase devices have two conductors, regardless of any
	# surplus nodes listed in bus1. The return may be live or grounded.
	if phases == 1:
		nodes = nodes[:2]
	# Mirror OpenDSS's default Generator rating when kv is omitted.
	kv = float(generator.get('kv', 12.47))
	if not math.isfinite(kv) or kv <= 0:
		raise ValueError(f'Invalid voltage rating for {generator["object"]} at bus {bus}.')
	# Generator kV is already line-to-line for multiphase units. A two-phase
	# Vsource would impose 180 degrees, so tap two legs of a three-phase source
	# to retain the feeder's 120-degree displacement and phase-to-neutral kV.
	# A single-phase wye generator uses its phase-to-neutral rating directly.
	# Existing delta generators can have an extra explicit line terminal.
	delta = device_delta(generator)
	terminals = min(3, phases + int(delta or (phases == 1 and len(nodes) == 2)))
	# OpenDSS fills omitted phase nodes by position. For example a
	# three-phase generator connected to bus.1 still has legs 2 and 3.
	if nodes:
		nodes.extend(str(i + 1) for i in range(len(nodes), min(phases, 3)))
	nodes = [n for n in nodes[:terminals] if n != '0'] or [str(i + 1) for i in range(terminals)]
	source_bus = f'bus_for_leadgen_{bus}'
	source = {
		'!CMD': 'new', 'object': f'vsource.leadgen_{bus}', 'basekv': str(kv),
		'bus1': source_bus + ('.1' if phases == 1 else '.1.2.3'),
		'phases': '1' if phases == 1 else '3',
	}
	if phases == 1 and len(nodes) == 2:
		source['bus2'] = source_bus + '.2'
	# Node labels are local to the original bus. The replacement source
	# has only nodes 1–3. When the labels don't fit, wire by position
	# instead of connecting a conductor to a nonexistent source node.
	source_nodes = nodes
	if phases == 1 or any(n not in ('1', '2', '3') for n in nodes):
		source_nodes = ['1', '2', '3'][:len(nodes)]
	switch = {
		'!CMD': 'new', 'object': f'line.line_for_leadgen_{bus}', 'switch': 'yes',
		'phases': str(len(nodes)), 'bus1': bus + '.' + '.'.join(nodes),
		'bus2': source_bus + '.' + '.'.join(source_nodes),
	}
	return switch, source


def _read_terminal_monitor(name, monitor, rows, hours, outage_length):
	# OpenDSS prefixes exports with the circuit name. A unique monitor
	# name prevents a rerun from reusing an earlier terminal measurement.
	files = list(Path.cwd().glob(f'*{monitor}*.csv'))
	if len(files) != 1:
		raise ValueError(f'Missing or ambiguous terminal monitor for {name}.')
	frame = pd.read_csv(files[0]).iloc[24:24 + outage_length]
	files[0].unlink()
	if len(rows) != outage_length or not np.array_equal(hours.loc[rows], frame['hour']):
		raise ValueError(f'Incomplete terminal monitor for {name}.')
	return frame


def _complete_fossil_monitors(prefix, monitors, outage_length):
	"""Recover total kW for generators on conductors omitted from OMF's phase columns."""
	if not monitors:
		return
	path = Path(f'{prefix}_gen.csv')
	generators = pd.read_csv(path)
	for name, monitor in monitors.items():
		rows = generators.index[generators['Name'] == 'mongenerator-' + name][24:24 + outage_length]
		frame = _read_terminal_monitor(name, monitor, rows, generators['hour'], outage_length)
		power = frame.filter(regex=r'^P[0-9]+ \(kW\)$')
		if power.empty or not np.isfinite(power).all().all():
			raise ValueError(f'Invalid terminal kW readings for {name}.')
		generators.loc[rows, 'Terminal(kW)'] = power.sum(axis=1).to_numpy()
	generators.to_csv(path, index=False)


def _complete_source_monitors(prefix, return_monitors, kva_ratings, outage_length, logger):
	"""Include both live terminals in the lead generator's signed power."""
	if not return_monitors and not kva_ratings:
		return
	path = Path(f'{prefix}_source.csv')
	sources = pd.read_csv(path)
	for n in (1, 2, 3):
		# The current reference direction is into the source, as for real power.
		angle = np.deg2rad(sources[f'VAngle{n}'] - sources[f'IAngle{n}'])
		sources[f'Q{n}(kvar)'] = -sources[f'V{n}'] * sources[f'I{n}'] * np.sin(angle) / 1000
	outage = slice(24, 24 + outage_length)
	for name, monitor in return_monitors.items():
		rows = sources.index[sources['Name'] == 'monvsource-' + name][outage]
		second = _read_terminal_monitor(name, monitor, rows, sources['hour'], outage_length)
		# The lead switch is open outside the outage. Its return leg is node 2.
		sources.loc[rows, 'P2(kW)'] = -second['P1 (kW)'].to_numpy()
		sources.loc[rows, 'Q2(kvar)'] = -second['Q1 (kvar)'].to_numpy()
	sources.to_csv(path, index=False)
	# A voltage source has no alternator limit. Check only explicit ratings,
	# without assuming a power factor or altering the simulated dispatch.
	for name, (mg, rating) in kva_ratings.items():
		frame = sources[sources['Name'] == 'monvsource-' + name].iloc[outage]
		kw = frame[['P1(kW)', 'P2(kW)', 'P3(kW)']].sum(axis=1)
		kvar = frame[['Q1(kvar)', 'Q2(kvar)', 'Q3(kvar)']].sum(axis=1)
		kva = np.hypot(kw, kvar)
		over = kva[kva > rating + max(1e-3, rating * 1e-4)]
		if len(over):
			_warn_once(f'{mg} generator {name} exceeded the {rating:g} kVA rating in {len(over)} outage '
				f'{"hour" if len(over) == 1 else "hours"}. Peak apparent power was {over.max():.2f} kVA. '
				'Check reactive demand and generator capability.', logger)


def _shed_loads(tree, names, critical, start, end):
	"""Override shed meters privately and return fixed-Q loads to disconnect."""
	names = {n.casefold() for n in names} - {n.casefold() for n in critical}
	shapes = {ob.get('object'): ob for ob in tree if ob.get('object', '').startswith('loadshape.')}
	overrides = []
	disconnect = []
	for ob in tree:
		if (ob.get('!CMD', 'new') != 'new' or not ob.get('object', '').startswith('load.')
				or ob['object'][5:].casefold() not in names):
			continue
		original = shapes.get('loadshape.' + ob.get('yearly', ''))
		if not original:
			raise ValueError(f"No hourly loadshape for {ob['object']}. Cannot shed this meter.")
		override = dict(original)
		# The generated profiles use actual kW. Changing the base kW alone
		# leaves their demand (and separately scheduled kvar) energized.
		for key in ('mult', 'qmult'):
			if key in override:
				values = np.fromstring(override[key].strip('[]()'), sep=',')
				if len(values) != int(original['npts']) or end > len(values):
					raise ValueError(f"Invalid {key} profile for {ob['object']}.")
				values[start:end] = 0
				override[key] = '[' + ','.join(map(str, values.tolist())) + ']'
		# The generated profile is a safe DSS token even for quoted meter
		# names. Never replace another meter's profile, including critical loads.
		base = 'shed_' + ob['yearly']
		candidate = base
		suffix = 0
		while 'loadshape.' + candidate in shapes:
			suffix += 1
			candidate = f'{base}_{suffix}'
		ob['yearly'] = candidate
		override['object'] = 'loadshape.' + candidate
		shapes[override['object']] = override
		overrides.append(override)
		# Models 6 and 7 still draw reactive power with a zero Qmult.
		# Only restore meters that were enabled in the generated circuit.
		if fixed_reactive_load(ob) and str(ob.get('enabled', 'yes')).strip("'\"").lower().startswith(('y', 't')):
			disconnect.append(ob['object'])
	if overrides:
		first_load = next(i for i, ob in enumerate(tree) if ob.get('object', '').startswith('load.'))
		tree[first_load:first_load] = overrides
	return disconnect


def _restore_january_storage(actions, result):
	"""Start January with the same stored energy as the annual simulation."""
	# The 24 pre-outage hours wrap into December only on January 1.
	# December dispatch must not change the specified opening state of charge.
	start = result['outage_start']
	if start < 24 and result['initial_energy']:
		step = 25 - start
		reset = ''.join(f'edit {device} kwhstored={energy}\n'
			for device, energy in result['initial_energy'].items())
		actions[step] = reset + actions.get(step, '')


def _switch_actions(tree, faulted_lines, microgrids):
	"""Isolate each fault and island once, then restore its original conducting poles."""
	omd = dssConvert.evilDssTreeToGldTree(tree)
	_, restore, _ = microgridup_validation._switch_states(omd)
	# A meter and a switch can share a name in different DSS classes.
	branches = defaultdict(list)
	for ob in omd.values():
		if 'from' in ob and 'to' in ob:
			branches[ob['name']].append(f"{ob['object']}.{ob['name']}")
	targets = [f'line.{name}'.casefold() for name in faulted_lines]
	for mg in microgrids.values():
		switch = microgridup_validation._microgrid_switch(mg)
		if len(branches[switch]) != 1:
			raise ValueError(f'Expected one branch named "{switch}" in the control circuit.')
		targets.append(branches[switch][0])
	opening, closing = [], []
	for target in dict.fromkeys(targets):
		opening.append({'!CMD': 'open', 'object': target, 'term': '1'})
		# A whole-terminal close would also connect normally open phases.
		for pole in restore.get(target, ('0',)):
			closing.append({'!CMD': 'close', 'object': target, 'term': '1', 'cond': pole})
	return ''.join(dssConvert.dssLines(opening)), ''.join(dssConvert.dssLines(closing))


def _control_outage_report(microgrids, year, start, duration, logger):
	"""Identify the single event applied to the feeder and any different sizing events."""
	def timestamp(calendar, hour):
		return (pd.Timestamp(int(calendar), 1, 1) + pd.Timedelta(hours=hour)).strftime('%Y-%m-%d %H:%M')

	actual = timestamp(year, start)
	unit = 'hour' if duration == 1 else 'hours'
	report = f'<p>The control simulation starts the outage at {actual} for {duration} {unit} across all islands.</p>'
	differences = []
	for name in sorted(microgrids):
		path = Path(f'reopt_{name}', 'allInputData.json')
		if not path.is_file():
			continue  # Standalone control simulation
		inputs = json.loads(path.read_text())
		if not {'outage_start_hour', 'outageDuration', 'year'} <= inputs.keys():
			continue
		design_start = timestamp(inputs['year'], int(inputs['outage_start_hour']) - 1)
		design_duration = int(inputs['outageDuration'])
		if (design_start, design_duration) != (actual, duration):
			differences.append({'Island': name, 'REopt sizing outage start': design_start, 'Duration (h)': design_duration})
	if differences:
		message = (f'Control simulates one {duration}-hour outage beginning {actual}. '
			'Some islands were sized for a different outage. See the Control tab for their sizing intervals.')
		microgridup._warn_user(message, logger)
		report += '<p>The following REopt sizing intervals differ from this simulation.</p>'
		report += pd.DataFrame(differences).to_html(index=False, border=0)
	return report


def play(data, outage_start, outage_length, logger):
	'''
	Run a control simulation on circuit_plug_mgAll.dss
	'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(outage_start, int)
	assert isinstance(outage_length, int)
	assert isinstance(logger, logging.Logger)
	# Resolve both validation and simulation paths in the requested project.
	# A failed standalone run must not change the caller's project directory.
	curr_dir = Path.cwd()
	try:
		os.chdir(Path(microgridup.PROJ_DIR) / data['MODEL_DIR'])
		_run_control(data, outage_start, outage_length, logger)
	finally:
		os.chdir(curr_dir)


def _run_control(data, outage_start, outage_length, logger):
	path_to_dss = 'circuit_plus_mgAll.dss'
	faulted_lines = data['FAULTED_LINES']
	if not microgridup_validation.faulted_lines_in_graph(path_to_dss, faulted_lines):
		raise ValueError(f'One or more of the provided outage location(s) named "{faulted_lines}" are missing, disabled or open in the provided circuit. Control simulation skipped.')
	microgrids = data['MICROGRIDS']
	print('CONTROLLING ON', microgrids)
	logger.warning(f'CONTROLLING ON {microgrids}')
	# Read in inputs.
	outage_end = outage_start + outage_length
	# Read in the circuit information.
	dssTree = dssConvert.dssToTree(path_to_dss)
	# - It seems like the only way to send fewer steps to newQstsPlot (outage_length + 48 steps) is to revise the timestamps fed to actions. Rather
	#   than giving actions the hours of year that represent outage start and outage end, feed actions 25 for the outage start and 25 + outage_length
	#   for the outage end.
	actions_outage_start = 25
	actions_outage_end = actions_outage_start + outage_length
	actions = {}
	actions[actions_outage_start], actions[actions_outage_end] = _switch_actions(dssTree, faulted_lines, microgrids)
	# Yearly DSS advances one hour before the first solve. Wrap the
	# 24-hour warm-up into December when the outage starts in January.
	actions[1] = f'set hour={(outage_start - 24) % 8760}\n'
	year = int(data['REOPT_INPUTS']['year'])
	# Initialize dict of vsource ratings 
	vsource_kw_ratings = defaultdict(dict)
	return_monitors = {}
	kva_ratings = {}
	# Initialize dict of rengen mg labels and data.
	rengen_mgs = {}
	# Keep track of any renewable-only microgrids.
	rengen_fnames = []
	meters = {name for mg in microgrids.values() for name in mg['loads']}
	critical = {name.casefold() for name in data['CRITICAL_LOADS']}
	disconnect = _shed_loads(dssTree, meters, data['CRITICAL_LOADS'], outage_start, outage_end)
	for step, command in ((actions_outage_start, 'disable'), (actions_outage_end, 'enable')):
		actions[step] += ''.join(dssConvert.dssLines([{'!CMD': command, 'object': name} for name in disconnect]))
	outage_balances = {}
	# Add per-microgrid objects, edits and actions.
	for mg_name, mg in microgrids.items():
		# Get all microgrid fossil units, sorted by size
		all_mg_fossil = [ob for ob in _island_devices(mg, dssTree)
			if ob['object'].startswith('generator.fossil') and float(ob.get('kw', 0)) > 0]
		all_mg_fossil.sort(key=lambda x:float(x.get('kw')))
		# Insert a vsource for the largest fossil unit in each microgrid.
		if len(all_mg_fossil) > 0: # i.e. if we have a fossil generator
			manual_balance_approach = False
			# vsource variables.
			big_gen_ob = all_mg_fossil[-1]
			big_gen_index = dssTree.index(big_gen_ob)
			switch, source = _leadgen_objects(big_gen_ob)
			line_name = switch['object']
			name = source['object'].split('.', 1)[1]
			vsource_kw_ratings[mg_name][name] = big_gen_ob.get("kw")
			# OpenDSS accepts either unit. The last explicit assignment wins.
			for key, value in big_gen_ob.items():
				if key in ('kva', 'mva'):
					kva_ratings[name] = (mg_name, float(value) * (1000 if key == 'mva' else 1))
			if 'bus2' in source:
				# OMF monitors terminal 1. A single-phase line-to-line source
				# has a live return, so measure terminal 2 before reclosing.
				monitor = 'mgu_return_' + uuid4().hex
				return_monitors[name] = monitor
				actions[1] += f"new object=monitor.{monitor} element={source['object']} terminal=2 mode=1 ppolar=no\n"
				actions[actions_outage_end] = f'export monitors {monitor}\n' + actions[actions_outage_end]
			dssTree[big_gen_index:big_gen_index + 1] = [switch, source]
			# Disable the new lead gen by default.
			actions[1] += f'''
				open {line_name}
				calcv
			'''
			#Enable/disable the diesel vsources during the outage via actions.
			actions[actions_outage_start] += f'''
				close {line_name}
				calcv
			'''
			actions[actions_outage_end] += f'''
				open {line_name}
				calcv
			'''
		else:
			manual_balance_approach = True
		# Retain the dispatch of earlier islands when adding the next one.
		compute_result = compute_manual_balance(outage_start, outage_end, mg, dssTree, logger)
		_restore_january_storage(actions, compute_result)
		outage_balances[mg_name] = _outage_balance_summary(compute_result)
		dssTree = apply_manual_balance_to_tree(compute_result, dssTree, logger)
		new_batt_loadshape = compute_result['new_batt_loadshape_sliced']
		cumulative_existing_batt_shapes = compute_result['cumulative_existing_batt_shapes']
		all_rengen_shapes = compute_result['all_rengen_shapes']
		total_surplus = compute_result['total_surplus']
		all_loads_shapes_kw = compute_result['all_loads_shapes_kw']
		# Manual Balance Approach plotting call.
		if manual_balance_approach == True:
			fname = plot_manual_balance_approach(mg_name, year, outage_start, outage_end, outage_length, new_batt_loadshape, cumulative_existing_batt_shapes, all_rengen_shapes, total_surplus, all_loads_shapes_kw)
			rengen_fnames.append(fname)
			rengen_mgs[mg_name] = {"All loads loadshapes during outage (kw)":list(all_loads_shapes_kw[outage_start:outage_end]),
			"All rengen loadshapes during outage (kw)":list(all_rengen_shapes[outage_start:outage_end]),
			"Cumulative battery loadshape during outage (kw)":list(-new_batt_loadshape),
			"Surplus rengen":total_surplus,
			"shed_loads": {name.casefold() for name in mg['loads']} - critical,
			"storage_kw":compute_result['storage_kw'],
			"renewable_kw":compute_result['renewable_kw']}
	# print("vsource_kw_ratings",vsource_kw_ratings)
	# print("rengen_mgs",rengen_mgs)
	# Additional calcv to make sure the simulation runs.
	actions[actions_outage_start] += f'calcv\n'
	actions[actions_outage_end] += f'calcv\n'
	# Write the adjusted opendss file with new kw, generators.
	new_dss_tree = dssTree
	dssConvert.treeToDss(new_dss_tree, 'circuit_control.dss')
	# Precompute element to mg mapping to be used for speedy lookup later.
	element_to_mg = precompute_mg_element_mapping('circuit_control.dss', microgrids, logger)
	# Explicit generation assignments take precedence over graph traversal,
	# which can include equipment below another island's open switch.
	for mg_name, mg in microgrids.items():
		for device in _island_devices(mg, new_dss_tree):
			element_to_mg[device['object'].partition('.')[2]] = mg_name
	# OMF maps power to nodes 1–3. For other terminal nodes, capture
	# the native DSS readings before their conductor channels are lost.
	fossil_monitors = {}
	for device in _enabled_devices(new_dss_tree):
		if not device['object'].startswith('generator.fossil_'):
			continue
		if any(n not in ('0', '1', '2', '3') for n in device.get('bus1', '').split('.')[1:]):
			monitor = 'mgu_fossil_' + uuid4().hex
			fossil_monitors[device['object'].partition('.')[2]] = monitor
			actions[1] += ''.join(dssConvert.dssLines([{'!CMD': 'new', 'object': 'monitor.' + monitor,
				'element': device['object'], 'terminal': '1', 'mode': '1', 'ppolar': 'no'}]))
			actions[actions_outage_end] = f'export monitors {monitor}\n' + actions[actions_outage_end]
	# Run the simulation.  can hang, so wait at most 4 minutes for it to complete
	FPREFIX = 'timezcontrol'
	clear_optional_monitors(FPREFIX)
	with monitor_convergence(outage_length + 48, 'Outage control', logger, actions) as schedule:
		newQstsPlot('circuit_control.dss', stepSizeInMinutes=60, numberOfSteps=outage_length + 48,
			keepAllFiles=False, actions=schedule, filePrefix=FPREFIX)
	normalize_monitors(FPREFIX, new_dss_tree)
	_complete_source_monitors(FPREFIX, return_monitors, kva_ratings, outage_length, logger)
	_complete_fossil_monitors(FPREFIX, fossil_monitors, outage_length)
	if os.path.exists(f'{FPREFIX}_gen.csv') or os.path.exists(f'{FPREFIX}_source.csv'):
		# Merge gen and source csvs for plotting fossil loading percentages
		inputs = [name for name in (f'{FPREFIX}_gen.csv', f'{FPREFIX}_source.csv') if os.path.exists(name)]
		# First determine the field names from the top line of each input file
		fieldnames = []
		for filename in inputs:
			with open(filename, "r", newline="") as f_in:
				reader = csv.reader(f_in)
				headers = next(reader)
				for h in headers:
					if h not in fieldnames:
						fieldnames.append(h)
		# Then copy the data
		with open(f"{FPREFIX}_source_and_gen.csv", "w", newline="") as f_out:
			writer = csv.DictWriter(f_out, fieldnames=fieldnames)
			writer.writeheader()
			for filename in inputs:
				with open(filename, "r", newline="") as f_in:
					reader = csv.DictReader(f_in)  # Uses the field names in this file
					for line in reader:
						writer.writerow(line)
	# Collect fossil_kw_ratings, batt_kwh_ratings, and rengen_kw_ratings.
	batt_kwh_ratings, fossil_kw_ratings, rengen_kw_ratings = defaultdict(dict), defaultdict(dict), defaultdict(dict)
	# Info we need from tree: every battery by name with corresponding kwhrated, every fossil gen by name with corresponding kw, every rengen by name with corresponding kw rated.
	for item in _enabled_devices(new_dss_tree):
		obj = item['object']
		name = obj.partition('.')[2]
		mg = _get_mg_from_element_name(name, element_to_mg)
		if obj.startswith('generator.fossil'):
			fossil_kw_ratings[mg][name] = item.get('kw')
		elif obj.startswith('storage.battery'):
			batt_kwh_ratings[mg][name] = item.get('kwhrated')
		elif obj.startswith(('generator.solar', 'generator.wind')):
			rengen_kw_ratings[mg][name] = item.get('kw')
	# Generate the output charts.
	diesel_dict, natural_gas_dict = {}, {}
	if os.path.exists(f'{FPREFIX}_source_and_gen.csv') or vsource_kw_ratings or fossil_kw_ratings:
		diesel_dict, natural_gas_dict = make_chart_from_csv(f'{FPREFIX}_source_and_gen.csv', ['P1(kW)','P2(kW)','P3(kW)'], year, microgrids, "Generator Output", "Average Hourly kW", outage_start, outage_length, batt_kwh_ratings, fossil_kw_ratings, logger, vsource_kw_ratings=vsource_kw_ratings, rengen_kw_ratings=rengen_kw_ratings, rengen_mgs=rengen_mgs)
	if os.path.exists(f'{FPREFIX}_load.csv'):
		make_chart_from_csv(f'{FPREFIX}_load.csv', ['V1(PU)','V2(PU)','V3(PU)'], year, microgrids, "Load Voltage", "PU", outage_start, outage_length, batt_kwh_ratings, fossil_kw_ratings, logger, rengen_kw_ratings=rengen_kw_ratings, rengen_mgs=rengen_mgs)
	if os.path.exists(f'{FPREFIX}_control.csv'):
		make_chart_from_csv(f'{FPREFIX}_control.csv', ['Tap(pu)'], year, microgrids, "Tap Position and Switching", "Tap (pu) or switch state", outage_start, outage_length, batt_kwh_ratings, fossil_kw_ratings, logger, vsource_kw_ratings=vsource_kw_ratings)
	plot_inrush_data(new_dss_tree, microgrids, data['CRITICAL_LOADS'], f'{FPREFIX}_inrush_plot.html',
		outage_start, outage_length, outage_balances, vsource_kw_ratings, f'{FPREFIX}_load.csv', year=year, logger=logger)
	# Make land use chart.
	make_land_use_chart(microgrids, f'{FPREFIX}_land_use_chart.html', fossil_kw_ratings, vsource_kw_ratings, rengen_kw_ratings, 
	batt_kwh_ratings, diesel_dict, natural_gas_dict)
	# Make sizing chart to accompany land use chart.
	make_sizing_chart(microgrids, f'{FPREFIX}_sizing_chart.html', fossil_kw_ratings, vsource_kw_ratings, rengen_kw_ratings, batt_kwh_ratings, diesel_dict, natural_gas_dict)
	# Write final output file.
	output_slug = '''	
		<head>
			<style type="text/css">
				* {font-family:sans-serif}
				iframe {width:100%; height:600px; border:0;}
			</style>
		</head>
		<body style="margin:0px">'''
	output_slug += _control_outage_report(microgrids, year, outage_start, outage_length, logger)
	if os.path.isfile(f'{FPREFIX}_source_and_gen.csv.plot.html'):
		output_slug += f'''
			<iframe src="{FPREFIX}_source_and_gen.csv.plot.html"></iframe>'''
	if os.path.isfile(f'{FPREFIX}_load.csv.plot.html'):
		output_slug += f'''
			<iframe src="{FPREFIX}_load.csv.plot.html"></iframe>'''
	if os.path.isfile(f'{FPREFIX}_control.csv.plot.html'):
		output_slug += f'''
			<iframe src="{FPREFIX}_control.csv.plot.html"></iframe>'''
	if os.path.isfile(f'{FPREFIX}_source_and_gen.csv_battery_cycles.plot.html'):
		output_slug += f'''
			<iframe src="{FPREFIX}_source_and_gen.csv_battery_cycles.plot.html"></iframe>'''
	print(f'Control microgrids count {len(microgrids)} and renewable count {len(rengen_fnames)}')
	logger.warning(f'Control microgrids count {len(microgrids)} and renewable count {len(rengen_fnames)}')
	if len(microgrids) != len(rengen_fnames):
		if os.path.isfile(f'{FPREFIX}_source_and_gen.csv_fossil_loading.plot.html'):
			output_slug += f'''
			<iframe src="{FPREFIX}_source_and_gen.csv_fossil_loading.plot.html"></iframe>'''
		if os.path.isfile(f'{FPREFIX}_source_and_gen.csv_fuel_consumption.plot.html'):
			output_slug += f'''
			<iframe src="{FPREFIX}_source_and_gen.csv_fuel_consumption.plot.html"></iframe>'''
	for rengen_name in rengen_fnames:
		# insert renewable manual balance plots.
		output_slug += f'<iframe src="{rengen_name}"></iframe>'
	output_slug += f'<iframe src="{FPREFIX}_inrush_plot.html" style="height: 700px"></iframe>'
	output_slug += f'<iframe src="{FPREFIX}_land_use_chart.html" style="height: 300px"></iframe>'
	output_slug += f'<iframe src="{FPREFIX}_sizing_chart.html" style="height: 300px"></iframe>'
	with open('output_control.html','w') as outFile:
		outFile.write(output_slug + '</body>')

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
	mg_name = list(immutable_data['MICROGRIDS'].keys())[0]
	with open(f'reopt_{mg_name}/allInputData.json') as file:
		allInputData = json.load(file)
	outage_start = int(allInputData['outage_start_hour']) - 1  # REopt hours start at one
	outage_length = int(allInputData['outageDuration'])
	logger = microgridup.setup_logging('logs.log')
	print(f'----------microgridup_control.py testing {test_model}----------')
	logger.warning(f'----------microgridup_control.py testing {test_model}----------')
	play(immutable_data, outage_start, outage_length, logger)
	os.chdir(curr_dir)
	return print('Ran all tests for microgridup_control.py.')

if __name__ == '__main__':
	_tests()