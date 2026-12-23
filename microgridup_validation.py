import csv, json, math, re, shlex
from pathlib import Path
from types import MappingProxyType
import networkx as nx
import numpy as np
import pandas as pd
from omf.solvers.opendss import dssConvert


'''
- Validation logic:
    - Unrecoverable errors
        - A ValueError is raised if the whole circuit has no loads. The GUI checks this when the user uploads a circuit file or submits a circuit
          built on the page
        - A ValueError is raised if an uploaded circuit breaks a convention of CIRCUIT_CONVENTIONS that no change of the file can meet. That is a
          generator whose name doesn't say its kind, a storage without kWrated or kWhrated, an induction machine, a fault that is on in every power
          flow, and a PVSystem, storage or generator that can't get the name MicrogridUP needs
        - A ValueError is raised if a load is in a part of the circuit that no source is connected to
        - A ValueError is raised if two sources feed the same loads through closed lines or transformers, for every partition method, and if more
          than one source feeds loads of its own, for Branch, Bottom-Up and Critical Loads
        - A ValueError is raised if the circuit has a closed loop, so that a bus is fed from two sides
        - A ValueError is raised if the partition method is not one that MicrogridUP has
        - A ValueError is raised if a project name that a request of the GUI gives is not lowercase letters, digits and hyphens
        - A ValueError is raised if a run that the GUI posts has interconnection time steps or a REopt time limit that the page refuses
        - A ValueError is raised if a name in the Existing Generation input of a Manual microgrid is not a generator or battery of the circuit
        - A ValueError is raised if a load, generator or battery is in the island of a Manual microgrid during an outage but not in its lists
        - A ValueError is raised if one microgrid of a partition has no loads, although the circuit has loads. If form_microgrids() also finds no
          switch for it (e.g. a microgrid that starts at the substation's source bus), it raises a SwitchNotFoundError instead, because it checks
          the switch first
        - A ValueError is raised if no critical load is selected, when a partition is previewed and when microgridup.main() starts a run. The GUI's
          Run rejects the same case itself (run() in microgridup_gui.py returns a 400 response instead of raising)
        - A ValueError is raised if a Manual or Load Grouping group is empty, has a node that isn't in the circuit, or spans more than one
          substation's tree (or, for a wizard circuit, more than one feeder bus or none)
        - A ValueError is raised if a partition method makes no microgrids
        - A ValueError is raised if a load is in more than one microgrid or any selected critical load is unassigned
        - A ValueError is raised if a microgrid's switch isn't a line or transformer, or opening it leaves some of the microgrid's loads connected to
          the substation
        - A ValueError is raised if a microgrid's generation bus isn't a bus, has no coordinates, or can't reach the microgrid's loads when every
          microgrid's switch is open
        - A ValueError is raised if a microgrid has no "parameter_overrides" key. In the GUI that means Run was pressed without a partition preview
        - A ValueError is raised if an Outage Location isn't a line in the circuit
        - A ValueError is raised if the load CSV can't be read, doesn't have exactly 8760 rows, or lacks a column for a circuit load
        - A ValueError is raised if the specific load growth isn't a JSON object of load CSV columns and numeric percentages of at least -100
        - A ValueError is raised if the additional load shape's meter isn't a load CSV column, or the file isn't one column of numbers with one row
          per load CSV row
        - A ValueError is raised if the outages CSV can't be read, lacks a column, has no outages, or has an outage with an unreadable date, a
          missing or negative duration, or a finish before its start
        - A ValueError is raised if a REopt run's custom URDB rate would crash REopt, have part of it ignored, or charge nothing, or if its energy
          and demand costs are both 0
    - Warnings
        - A warning is given if a microgrid has no critical loads. Preview shows it under the map, and microgridup.main() prints it and writes it to
          logs.log and user_warnings.txt
        - A warning is given if loads that are in no microgrid would be in a microgrid's island during an outage
        - A warning is given if a bus that a line or transformer ends at has no coordinates in the circuit file, because the map draws it at a
          made-up place
        - A warning is given if Load Grouping makes a load a member of a microgrid that the user didn't assign it to, because the load is behind
          the switch of that microgrid. Only Preview shows it
        - A warning is given if a partition method's switch was moved off several lines or transformers between the same two buses. Only Preview
          shows it
        - A warning is given if the outages CSV has names that aren't in the circuit, or durations that don't match their start and finish times
        - A warning is given if a custom URDB rate has negative rates, or energy tier limits that REopt simplifies
    - The uploaded circuit. The upload route of the GUI runs omf's import, which writes a clean copy of the upload and importWarning.txt beside it.
      apply_circuit_conventions() then changes the clean copy where a change of CIRCUIT_CONVENTIONS has one right result, and adds one sentence
      for each change to importWarning.txt
        - A PVSystem becomes a generator named solar_<name>_existing, with its Pmpp as kW
        - A storage whose name doesn't start with battery_ is renamed battery_<name>_existing
        - A generator named solar_, wind_ or fossil_ and a storage named battery_ get the ending _existing when they lack it
        - Loads with load shapes of their own get a sentence, since MicrogridUP takes their hourly kW from the load CSV
    - The partition copy of the circuit. Two functions prepare a copy of the omd that connected_omd() returns for the partition methods, and
      neither changes the file
        - remove_lines_on_one_bus() leaves out every line and transformer whose ends are all on one bus, because it joins no two buses
        - orient_lines_from_source() turns every line and transformer that is written toward the source, so that the graph points away from it
        - remove_nodes_without_source() keeps only the parts of the partition graph that hold a source bus, so that a meter, a control object or a
          part of the circuit that no source feeds is never partitioned
        - get_source_buses() gives the buses of the enabled sources, from which the partition methods of microgridup_gen_mgs.py grow their tree of
          buses
'''

################################################################################################################
# - The circuit. The GUI checks it when the user uploads a circuit file or submits a circuit built on the page
################################################################################################################

def raise_for_circuit_without_loads(load_names):
	'''
	Raise a ValueError if the circuit has no loads. Every microgrid needs at least one load, so a project can't be run on a circuit without them

	:param load_names: the names of the loads in the circuit
	:type load_names: list
	:rtype: None
	'''
	if len(load_names) == 0:
		raise ValueError('The circuit has no loads. Add at least one load, then submit or upload the circuit again.')

#########################################################################################################################################################
# - MicrogridUP's conventions for an uploaded circuit. The GUI's upload runs omf's import first, which writes a clean copy of the upload in omf's
#   strict form and importWarning.txt beside it. apply_circuit_conventions() then changes the clean copy where a change has one right result, adds
#   one sentence for each change to importWarning.txt, and raises one ValueError for everything that no change can meet
#########################################################################################################################################################

# - The kinds of issue of omf's import that refuse an upload, as dssConvert.import_circuit() takes them in its strict argument. A file outside the
#   upload or a program that the upload names, where any word of the upload that is an absolute path or has a ".." segment counts, and a text of
#   OpenDSS that names a file outside the upload, a warning of OpenDSS, a clean copy that solves differently from the upload, a circuit that gives
#   no solution even with higher iteration limits, and a circuit without a real place when the form gives no latitude and longitude. The other
#   three kinds are sentences in importWarning.txt only. They are a study of the file's own, which the clean copy leaves out, the buses that the
#   import placed, and a load with an opened terminal, whose power flow OpenDSS solves to another result, or fails, from one run to the next.
#   When such a circuit is refused for convergence or difference, the import ends its error with that sentence
IMPORT_STRICT_KINDS = ('reference', 'warning', 'difference', 'convergence', 'location')

# - What a PVSystem keeps when it becomes a generator, in the order the generator writes it after its kW. Every other property is dropped, and
#   importWarning.txt names each one with its value
PVSYSTEM_KEPT = ('bus1', 'phases', 'kv', 'conn', 'pf', 'enabled')

# - OpenDSS's own values of the PVSystem properties that decide its output in a power flow, used for a property that the file leaves out. They
#   are what OpenDSS (DSS C-API 0.14.5) reads back from a PVSystem that sets only its bus, phases and kV. kvarmax and kvarmaxabs are the kVA
PVSYSTEM_DEFAULTS = {'kva': 500.0, 'irradiance': 1.0, '%pmpp': 100.0, 'pf': 1.0, '%cutout': 20.0, 'temperature': 25.0, 'model': 1.0}

# - OpenDSS's power factor of a generator that gives none, as DSS C-API 0.14.5 reads it back
GENERATOR_DEFAULT_PF = 0.88

# - The load shapes of an element. MicrogridUP takes a load's hourly kW from the load CSV and an existing unit's production from REopt, so it uses
#   none of them
LOAD_SHAPE_PROPERTIES = ('yearly', 'daily', 'duty')

# - The prefixes that say the kind of an existing generator or storage. MicrogridUP counts an existing unit only under one of them, and only with
#   the ending EXISTING_ENDING (microgridup_hosting_cap.py)
GENERATOR_PREFIXES = ('solar_', 'wind_', 'fossil_')
STORAGE_PREFIX = 'battery_'
EXISTING_ENDING = '_existing'

# - The characters that end a name inside an OpenDSS value, such as the space and the comma between the names of a list, its brackets and an
#   equals sign
_NAME_EDGE = r'\s,=\[\]\(\)\{\}"\'|'

# - Properties that list elements by their bare names, without their class, as (class of the row, property). They are found by the class of the
#   elements they list. OpenDSS's documentation of each control names them
_BARE_NAME_LISTS = {
	'pvsystem': {('invcontrol', 'pvsystemlist'), ('expcontrol', 'pvsystemlist'), ('espvlcontrol', 'pvsystemlist')},
	'storage': {('storagecontroller', 'elementlist'), ('espvlcontrol', 'storagelist')},
	'generator': {('gendispatcher', 'genlist')}}

# - Controls that act on every PVSystem of the circuit when they list none, each with the properties that would list them
_CONTROLS_OF_EVERY_PVSYSTEM = {'invcontrol': ('derlist', 'pvsystemlist'), 'expcontrol': ('pvsystemlist',)}


def _kind(row):
	'''
	:param row: a row of a circuit file, as dssConvert.dssToTree() reads it
	:type row: dict
	:return: the class of the element that the row names, in lower case, like "pvsystem", or '' for a row that names no element
	:rtype: str
	'''
	return row.get('object', '').partition('.')[0].lower()


def _name_pattern(name):
	'''
	:param name: an element as a file names it, like "storage.bess1", or a bare name of a list, like "bess1"
	:type name: str
	:return: a pattern that finds the name as a whole word inside a value, in any letter case
	:rtype: re.Pattern
	'''
	return re.compile(rf'(?<![^{_NAME_EDGE}]){re.escape(name)}(?![^{_NAME_EDGE}])', re.IGNORECASE)


def _element_rows(rows, element):
	'''
	:param rows: the rows of a circuit file, as dssConvert.dssToTree() reads them
	:type rows: list
	:param element: the element, like "pvsystem.pv1"
	:type element: str
	:return: the "new" row of the element and its "edit" rows, in file order. A clean copy of omf's import writes a disabled element as a "new" row
		and an "edit" row with enabled=no
	:rtype: list
	'''
	return [row for row in rows if row.get('!CMD') in ('new', 'edit') and row.get('object', '').lower() == element.lower()]


def _element_properties(rows, element):
	'''
	:param rows: the rows of a circuit file, as dssConvert.dssToTree() reads them
	:type rows: list
	:param element: the element, like "fault.f1"
	:type element: str
	:return: the properties of the element over its "new" and "edit" rows, where a later value replaces an earlier one, as in OpenDSS
	:rtype: dict
	'''
	properties = {}
	for row in _element_rows(rows, element):
		properties.update({key: value for key, value in row.items() if key not in ('!CMD', 'object')})
	return properties


def _is_enabled(rows, element):
	'''
	:param rows: the rows of a circuit file, as dssConvert.dssToTree() reads them
	:type rows: list
	:param element: the element, like "fault.f1"
	:type element: str
	:return: whether the element is enabled after every row of the file. OpenDSS reads only a value that starts with y or t as true
	:rtype: bool
	'''
	enabled = True
	for row in rows:
		if row.get('object', '').lower() != element.lower():
			continue
		if row.get('!CMD') in ('enable', 'disable'):
			enabled = row['!CMD'] == 'enable'
		elif row.get('!CMD') in ('new', 'edit') and 'enabled' in row:
			enabled = str(row['enabled']).strip('\'"').lower().startswith(('y', 't'))
	return enabled


def _number(value):
	'''
	:param value: a value of a circuit file
	:type value: str
	:return: the value as a number, or NaN when it is no number, such as an array
	:rtype: float
	'''
	try:
		return float(value)
	except (TypeError, ValueError):
		return math.nan


def _var_factor(pf):
	'''
	:param pf: a power factor, negative for a unit that takes reactive power, as OpenDSS reads it
	:type pf: float
	:return: the kvar for each kW at that power factor, with the sign of the power factor
	:rtype: float
	'''
	if pf == 0:
		return math.copysign(math.inf, pf)
	return math.copysign(math.sqrt(max(1 / pf ** 2 - 1, 0.0)), pf)


def _curve_value(rows, name, x):
	'''
	Read an XYCurve of a circuit file at x, as OpenDSS reads one. Between two points the value is on the straight line between them, and outside
	the points it is on the line of the first two or the last two

	:param rows: the rows of a circuit file, as dssConvert.dssToTree() reads them
	:type rows: list
	:param name: the curve's name, like "pt"
	:type name: str
	:param x: where to read the curve
	:type x: float
	:return: the curve's value at x, or None when the file gives no curve of that name by xarray and yarray
	:rtype: float or None
	'''
	properties = _element_properties(rows, f'xycurve.{name}')
	try:
		xs, ys = ([float(value) for value in re.split(r'[\s,]+', properties[key].strip('[]()"\' ')) if value] for key in ('xarray', 'yarray'))
	except (KeyError, ValueError):
		return None
	if not xs or len(xs) != len(ys):
		return None
	if len(xs) == 1:
		return ys[0]
	for i in range(1, len(xs)):
		if x <= xs[i] or i == len(xs) - 1:
			if xs[i] == xs[i - 1]:
				return None
			return ys[i - 1] + (x - xs[i - 1]) / (xs[i] - xs[i - 1]) * (ys[i] - ys[i - 1])


def _pvsystem_output_names(rows, properties):
	'''
	Find what makes a PVSystem's output in a power flow differ from that of the generator that replaces it. The generator gives the PVSystem's
	Pmpp in kW at the PVSystem's pf, or at GENERATOR_DEFAULT_PF when the PVSystem gives no pf. The PVSystem's output is worked out as OpenDSS works
	it out in a snapshot, with PVSYSTEM_DEFAULTS for a property that the file leaves out. The rules were measured on DSS C-API 0.14.5 by solving a
	PVSystem and the generator that replaces it
	- The panel gives Pmpp times the irradiance and the factor of the P-T curve at the temperature. When the panel gives less than %cutout of the
	  kVA, the inverter is off and gives nothing. Between %cutin and %cutout OpenDSS turns the inverter on and off at each iteration, which counts
	  as off here
	- The active power is the panel's times the factor of the efficiency curve at the panel's share of the kVA, and at most %Pmpp of Pmpp. The
	  reactive power is the kvar, or follows from the active power and the pf. kvarmax and kvarmaxabs below it change it
	- The kVA caps both. OpenDSS keeps the reactive power by default and cuts the active power to fit

	:param rows: the rows of the clean file, as dssConvert.dssToTree() reads them, with the PVSystem's curves
	:type rows: list
	:param properties: the PVSystem's properties over its "new" and "edit" rows, with its Pmpp
	:type properties: dict
	:return: each property that makes the outputs differ, as key=value, with "(OpenDSS's default)" after a value that the file leaves out, in the
		order kva, %cutout, irradiance, %pmpp, the curves, model, kvar, pf, kvarmax and kvarmaxabs. Empty when the PVSystem gives the generator's
		output
	:rtype: list
	'''
	def value(key):
		return _number(properties[key]) if key in properties else PVSYSTEM_DEFAULTS[key]

	def named(key):
		return f'{key}={properties[key]}' if key in properties else f'{key}={PVSYSTEM_DEFAULTS[key]:g} (OpenDSS\'s default)'

	pmpp, kva, irradiance, pct = _number(properties['pmpp']), value('kva'), value('irradiance'), value('%pmpp') / 100
	# - The generator that replaces the PVSystem
	generator = (pmpp, pmpp * _var_factor(_number(properties['pf']) if 'pf' in properties else GENERATOR_DEFAULT_PF))
	# - The curves at the operating point. A curve that the file doesn't give by its points has no known factor, so it counts as one that changes
	#   the output
	curves = {}
	panel = pmpp * irradiance
	for key, x in (('p-tcurve', lambda: value('temperature')), ('effcurve', lambda: panel / kva)):
		if key in properties:
			factor = _curve_value(rows, properties[key], x())
			curves[key] = factor
			if key == 'p-tcurve' and factor is not None:
				panel = panel * factor
	unknown = [key for key, factor in curves.items() if factor is None]
	efficiency = curves['effcurve'] if curves.get('effcurve') is not None else 1.0
	temperature_factor = curves['p-tcurve'] if curves.get('p-tcurve') is not None else 1.0
	# - The PVSystem's output, off below %cutout of the kVA, else the active power capped by %Pmpp, the reactive power from the kvar or the pf, and
	#   both capped by the kVA
	off = panel < value('%cutout') / 100 * kva
	target = min(panel * efficiency, pct * pmpp)
	kvar = _number(properties['kvar']) if 'kvar' in properties else target * _var_factor(value('pf'))
	if off:
		output = (0.0, 0.0)
	elif target ** 2 + kvar ** 2 > kva ** 2:
		kept = math.copysign(min(abs(kvar), kva), kvar)
		output = (math.sqrt(kva ** 2 - kept ** 2), kept)
	else:
		output = (target, kvar)
	# - kvarmax and kvarmaxabs below the reactive power change it, in a way the rules above leave out
	limits = [key for key in ('kvarmax', 'kvarmaxabs') if key in properties and _number(properties[key]) < abs(kvar)]
	differs = value('model') != 1 or unknown or limits or any(not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9) for a, b in zip(output, generator))
	if not differs:
		return []
	# - What the output depended on. The kVA when it caps Pmpp at the pf or turns the inverter off, %cutout when the inverter is off, the
	#   irradiance and %Pmpp where they move the active power off Pmpp, a curve whose factor isn't 1, a model other than constant power, the kvar,
	#   and the pf of a PVSystem that gives neither, where the generator's pf would be GENERATOR_DEFAULT_PF
	names = []
	if off or pmpp > kva * abs(value('pf')):
		names.append(named('kva'))
	if off:
		names.append(named('%cutout'))
	dc = irradiance * temperature_factor * efficiency
	if irradiance != 1 and dc <= pct and not math.isclose(target, pmpp, rel_tol=1e-9):
		names.append(named('irradiance'))
	if pct != 1 and (pct < dc or dc > 1):
		names.append(named('%pmpp'))
	names += [named(key) for key, factor in curves.items() if factor is None or factor != 1]
	if value('model') != 1:
		names.append(named('model'))
	if 'kvar' in properties:
		names.append(named('kvar'))
	elif 'pf' not in properties:
		names.append(named('pf'))
	return names + [named(key) for key in limits]


def _words(names, limit=3):
	'''
	:param names: the names for a sentence of importWarning.txt, at least one
	:type names: list
	:param limit: how many names to show before counting the rest
	:type limit: int
	:return: the names in their order without quotes, like "a, b and c", or "a, b, c and 4 more" past the limit
	:rtype: str
	'''
	if len(names) > limit:
		return ', '.join(names[:limit]) + f' and {len(names) - limit} more'
	return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]


def _mentions(rows, element, own_rows):
	'''
	Find the rows of other elements that name an element. A row names it with its class and name in any value (element=pvsystem.pv1,
	derlist=[pvsystem.pv1]), or with its bare name in a list of _BARE_NAME_LISTS. A command on the element other than its own rows, like "open
	object=pvsystem.pv1", names it too

	:param rows: the rows of a circuit file, as dssConvert.dssToTree() reads them
	:type rows: list
	:param element: the element, like "pvsystem.pv1"
	:type element: str
	:param own_rows: the element's own rows, which are left out
	:type own_rows: list
	:return: what names the element, as the element of each row like "invcontrol.ic", or the command and its element for a command on it
	:rtype: list
	'''
	kind, _, name = element.lower().partition('.')
	whole, bare = _name_pattern(element), _name_pattern(name)
	lists = _BARE_NAME_LISTS.get(kind, set())
	found = []
	for row in rows:
		if any(row is own for own in own_rows):
			continue
		if row.get('object', '').lower() == element.lower():
			found.append(f'{row["!CMD"]} {element}')
			continue
		values = [(key, str(value)) for key, value in row.items() if key not in ('!CMD', 'object')]
		if any(whole.search(value) or ((_kind(row), key) in lists and bare.search(value)) for key, value in values):
			found.append(row.get('object') or row['!CMD'])
	return found


def _rename(rows, old, new):
	'''
	Rename an element in every row of a circuit file. Its own rows get the new name, and so does every mention of it in another row, with its class
	and name in any value or with its bare name in a list of _BARE_NAME_LISTS

	:param rows: the rows of a circuit file, as dssConvert.dssToTree() reads them. They are changed in place
	:type rows: list
	:param old: the element's name, like "storage.bess1"
	:type old: str
	:param new: the new name, like "storage.battery_bess1_existing"
	:type new: str
	:return: the other elements whose rows mentioned it, like "monitor.bm"
	:rtype: list
	'''
	kind, _, old_name = old.lower().partition('.')
	new_name = new.partition('.')[2]
	whole, bare = _name_pattern(old), _name_pattern(old_name)
	lists = _BARE_NAME_LISTS.get(kind, set())
	mentions = []
	for row in rows:
		changed = False
		for key, value in list(row.items()):
			if key == '!CMD' or not isinstance(value, str):
				continue
			text = whole.sub(lambda match: new, value)
			if (_kind(row), key) in lists:
				text = bare.sub(lambda match: new_name, text)
			if text != value:
				row[key] = text
				changed = True
		if changed and row.get('object', '').lower() != new.lower():
			mentions.append(row.get('object') or row['!CMD'])
	return mentions


def _name_is_taken(rows, element):
	'''
	:param rows: the rows of a circuit file, as dssConvert.dssToTree() reads them
	:type rows: list
	:param element: an element's name, like "generator.solar_pv1_existing"
	:type element: str
	:return: whether the file already defines an element of that class and name. OpenDSS ignores letter case
	:rtype: bool
	'''
	return any(row.get('!CMD') == 'new' and row.get('object', '').lower() == element.lower() for row in rows)


def _mentions_sentence(mentions):
	'''
	:param mentions: the other elements whose rows mentioned a renamed element
	:type mentions: list
	:return: the sentence of importWarning.txt that names them, or '' when there are none
	:rtype: str
	'''
	return f' Its mentions in {_words(sorted(set(mentions)), 8)} were renamed with it.' if mentions else ''


def _pvsystems_to_generators(rows, renamed):
	'''
	Replace each PVSystem with a generator named solar_<name>_existing, whose kW is the PVSystem's Pmpp. MicrogridUP counts existing solar only as
	such a generator. The generator keeps PVSYSTEM_KEPT of the PVSystem and its "edit" rows are merged into it. Every other property is dropped and
	named in the sentence, which also says when the power flow changes. A PVSystem that another element names, whose new name is taken, or that
	gives no Pmpp stays as it is and is a problem, since no change of it has one right result

	:param rows: the rows of the clean file, as dssConvert.dssToTree() reads them. They are changed in place
	:type rows: list
	:param renamed: each new element name to the name in the upload. It gets the new generators
	:type renamed: dict
	:return: the sentences for importWarning.txt and the problems for the error
	:rtype: tuple
	'''
	sentences, problems = [], []
	for row in [row for row in rows if row.get('!CMD') == 'new' and _kind(row) == 'pvsystem']:
		old = row['object']
		name = old.partition('.')[2]
		new = f'generator.solar_{name}{EXISTING_ENDING}'
		own = _element_rows(rows, old)
		properties = _element_properties(rows, old)
		enabled = _is_enabled(rows, old)
		mentions = _mentions(rows, old, own)
		# - An InvControl or an ExpControl that lists no element acts on every PVSystem
		for control in rows:
			if control.get('!CMD') == 'new' and _kind(control) in _CONTROLS_OF_EVERY_PVSYSTEM and not any(key in control for key in _CONTROLS_OF_EVERY_PVSYSTEM[_kind(control)]):
				mentions.append(f'{control["object"]} (which acts on every PVSystem)')
		if mentions:
			problems.append(f'The PVSystem "{name}" can\'t become the generator "{new.partition(".")[2]}", because {_words(mentions, 8)} '
				f'{"names" if len(mentions) == 1 else "name"} it. MicrogridUP counts existing solar only as a generator named solar_..._existing. Replace '
				'the PVSystem with such a generator and change what names it, then upload the circuit again.')
			continue
		if _name_is_taken(rows, new):
			problems.append(f'The PVSystem "{name}" can\'t become the generator "{new.partition(".")[2]}", because the circuit has a generator of that '
				'name. Rename one of them and upload the circuit again.')
			continue
		if 'pmpp' not in properties:
			problems.append(f'The PVSystem "{name}" gives no Pmpp, which MicrogridUP needs as the kW of the generator that replaces it. Add Pmpp to the '
				'PVSystem and upload the circuit again.')
			continue
		# - The generator, in the order bus1, phases, kv, kw, conn, pf, enabled, where the PVSystem gives them
		generator = {'!CMD': 'new', 'object': new}
		for key in PVSYSTEM_KEPT[:3]:
			if key in properties:
				generator[key] = properties[key]
		generator['kw'] = properties['pmpp']
		for key in PVSYSTEM_KEPT[3:]:
			if key in properties:
				generator[key] = properties[key]
		# - The generator takes the place of the PVSystem's "new" row, and its "edit" rows go. Rows are found by identity, since two rows can be equal
		rows[:] = [generator if each is row else each for each in rows if not any(each is edit for edit in own[1:])]
		renamed[new] = old
		# - The sentence names every dropped property with its value. The power flow changes where the generator's output differs from the
		#   PVSystem's (_pvsystem_output_names()). A disabled PVSystem becomes a disabled generator, and neither gives anything
		dropped = [f'{key}={value}' for key, value in properties.items() if key not in PVSYSTEM_KEPT and key != 'pmpp']
		depends = _pvsystem_output_names(rows, properties) if enabled else []
		sentence = (f'{old} was replaced by {new} with kw={properties["pmpp"]} from its Pmpp, because MicrogridUP counts existing solar only as a '
			'generator named solar_..._existing.')
		if dropped:
			sentence += f' Its {_words(dropped, len(dropped))} {"was" if len(dropped) == 1 else "were"} dropped'
			if any(key in properties for key in LOAD_SHAPE_PROPERTIES):
				sentence += ', and MicrogridUP uses REopt\'s solar production for the site in place of its load shape'
			sentence += '.'
		if depends:
			sentence += f' The power flow changes, since the PVSystem\'s output also depended on {_words(depends, len(depends))}.'
		sentences.append(sentence)
	return sentences, problems


def _storage_to_battery_names(rows, renamed):
	'''
	Rename each storage whose name doesn't start with battery_ to battery_<name>_existing, in its own rows and in every mention of it. MicrogridUP
	has one kind of storage, the battery, and counts an existing one only under that name. A storage whose new name is taken stays as it is and is
	a problem

	:param rows: the rows of the clean file, as dssConvert.dssToTree() reads them. They are changed in place
	:type rows: list
	:param renamed: each new element name to the name in the upload. It gets the renamed storage elements
	:type renamed: dict
	:return: the sentences for importWarning.txt and the problems for the error
	:rtype: tuple
	'''
	sentences, problems = [], []
	for row in [row for row in rows if row.get('!CMD') == 'new' and _kind(row) == 'storage']:
		old = row['object']
		name = old.partition('.')[2]
		if name.lower().startswith(STORAGE_PREFIX):
			continue
		new = f'storage.{STORAGE_PREFIX}{name}{EXISTING_ENDING}'
		if _name_is_taken(rows, new):
			problems.append(f'The storage "{name}" can\'t be renamed "{new.partition(".")[2]}", because the circuit has a storage of that name. Rename one '
				'of them and upload the circuit again.')
			continue
		mentions = _rename(rows, old, new)
		renamed[new] = renamed.pop(old, old)
		sentences.append(f'{old} was renamed {new}, because MicrogridUP counts existing storage only under a name that starts with battery_ and ends '
			f'with _existing.{_mentions_sentence(mentions)}')
	return sentences, problems


def _add_existing_endings(rows, renamed):
	'''
	Add the ending _existing to each generator named solar_, wind_ or fossil_ and each storage named battery_ that lacks it, in its own rows and in
	every mention of it. Outside the microgrids, MicrogridUP runs an existing unit on its reference profile only under such a name. A unit whose
	new name is taken stays as it is and is a problem

	:param rows: the rows of the clean file, as dssConvert.dssToTree() reads them. They are changed in place
	:type rows: list
	:param renamed: each new element name to the name in the upload. It gets the renamed units
	:type renamed: dict
	:return: the sentences for importWarning.txt and the problems for the error
	:rtype: tuple
	'''
	sentences, problems = [], []
	for row in [row for row in rows if row.get('!CMD') == 'new' and _kind(row) in ('generator', 'storage')]:
		old = row['object']
		name = old.partition('.')[2]
		prefixes = GENERATOR_PREFIXES if _kind(row) == 'generator' else (STORAGE_PREFIX,)
		if not name.lower().startswith(prefixes) or name.lower().endswith(EXISTING_ENDING):
			continue
		new = f'{old}{EXISTING_ENDING}'
		if _name_is_taken(rows, new):
			problems.append(f'The {_kind(row)} "{name}" can\'t be renamed "{name}{EXISTING_ENDING}", because the circuit has a {_kind(row)} of that name. '
				'Rename one of them and upload the circuit again.')
			continue
		mentions = _rename(rows, old, new)
		renamed[new] = renamed.pop(old, old)
		sentences.append(f'{old} was renamed {new}, because MicrogridUP runs an existing unit outside the microgrids on its reference profile only '
			f'when the name ends with _existing.{_mentions_sentence(mentions)}')
	return sentences, problems


def _load_shapes_note(rows, renamed):
	'''
	Say which loads carry load shapes of their own. They stay in the file, and MicrogridUP takes every load's hourly kW from the load CSV

	:param rows: the rows of the clean file, as dssConvert.dssToTree() reads them
	:type rows: list
	:param renamed: each new element name to the name in the upload. Not used
	:type renamed: dict
	:return: the sentence for importWarning.txt, if any loads carry shapes, and no problems
	:rtype: tuple
	'''
	loads = []
	for row in rows:
		name = row.get('object', '').partition('.')[2]
		if _kind(row) == 'load' and any(key in row for key in LOAD_SHAPE_PROPERTIES) and name not in loads:
			loads.append(name)
	if not loads:
		return [], []
	if len(loads) == 1:
		return [f'The load {loads[0]} carries its own load shape, which MicrogridUP does not use. It takes every load\'s hourly kW from the Load CSV.'], []
	return [f'The loads {_words(loads)} carry their own load shapes, which MicrogridUP does not use. It takes every load\'s hourly kW from the Load '
		'CSV.'], []


def _generator_kind_problems(rows, renamed):
	'''
	Find the generators whose names don't start with solar_, wind_ or fossil_. OpenDSS's generator has no fuel or resource, so a new name would be a
	guess. This also covers a generator that shares its name with a load, which MicrogridUP can't tell apart

	:param rows: the rows of the clean file after the changes, as dssConvert.dssToTree() reads them
	:type rows: list
	:param renamed: each new element name to the name in the upload. Not used, since no change renames a generator of unknown kind
	:type renamed: dict
	:return: no sentences, and the problem for the error, if any
	:rtype: tuple
	'''
	names = [row['object'].partition('.')[2] for row in rows if row.get('!CMD') == 'new' and _kind(row) == 'generator'
		and not row['object'].partition('.')[2].lower().startswith(GENERATOR_PREFIXES)]
	if not names:
		return [], []
	example = f'"fossil_{sorted(names)[0]}{EXISTING_ENDING}"'
	if len(names) == 1:
		subject = f'The generator {_name_list(names)} doesn\'t say what kind of generator it is'
	else:
		subject = f'The generators {_name_list(names)} don\'t say what kind of generator they are'
	return [], [f'{subject}. MicrogridUP counts an existing generator only when its name starts with solar_, wind_ or fossil_ and ends with '
		f'_existing, such as {example}. Rename {"it" if len(names) == 1 else "them"} in the circuit file and upload it again.']


def _storage_rating_problems(rows, renamed):
	'''
	Find the storage elements without kWrated or without kWhrated. MicrogridUP counts an existing battery by both, and the user gives the ratings

	:param rows: the rows of the clean file after the changes, as dssConvert.dssToTree() reads them
	:type rows: list
	:param renamed: each new element name to the name in the upload, so that a problem names a renamed storage as the upload does
	:type renamed: dict
	:return: no sentences, and one problem for each set of missing ratings
	:rtype: tuple
	'''
	missing = {}
	for row in rows:
		if row.get('!CMD') == 'new' and _kind(row) == 'storage':
			properties = _element_properties(rows, row['object'])
			lacks = tuple(label for key, label in (('kwrated', 'kWrated'), ('kwhrated', 'kWhrated')) if key not in properties)
			if lacks:
				upload_name = renamed.get(row['object'], row['object']).partition('.')[2]
				missing.setdefault(lacks, []).append(upload_name)
	problems = []
	for lacks, names in missing.items():
		subject = f'The storage {_name_list(names)} gives' if len(names) == 1 else f'The storage elements {_name_list(names)} give'
		problems.append(f'{subject} no {" and no ".join(lacks)}. MicrogridUP needs kWrated and kWhrated to count an existing battery. Add the missing '
			f'{"rating" if len(lacks) == 1 else "ratings"} to {"the storage" if len(names) == 1 else "each storage"} in the circuit file and upload it '
			'again.')
	return [], problems


def _induction_machine_problems(rows, renamed):
	'''
	Find the induction machines (IndMach012). One can be a motor or a generator, and MicrogridUP counts neither, so the user models it as a load

	:param rows: the rows of the clean file after the changes, as dssConvert.dssToTree() reads them
	:type rows: list
	:param renamed: each new element name to the name in the upload. Not used
	:type renamed: dict
	:return: no sentences, and the problem for the error, if any
	:rtype: tuple
	'''
	names = [row['object'].partition('.')[2] for row in rows if row.get('!CMD') == 'new' and _kind(row) == 'indmach012']
	if not names:
		return [], []
	if len(names) == 1:
		return [], [f'The induction machine {_name_list(names)} (IndMach012) can\'t be counted by MicrogridUP, as a load or as a generator. Model it as a '
			'load in the circuit file and upload it again.']
	return [], [f'The induction machines {_name_list(names)} (IndMach012) can\'t be counted by MicrogridUP, as loads or as generators. Model them as '
		'loads in the circuit file and upload it again.']


def _fault_problems(rows, renamed):
	'''
	Find the enabled faults without an ontime, or with an ontime of 0, which is OpenDSS's default. Such a fault shorts its bus in every power flow
	that MicrogridUP runs. A fault with a later ontime belongs to a study of the file's own and changes no power flow

	:param rows: the rows of the clean file after the changes, as dssConvert.dssToTree() reads them
	:type rows: list
	:param renamed: each new element name to the name in the upload. Not used
	:type renamed: dict
	:return: no sentences, and one problem for each such fault
	:rtype: tuple
	'''
	problems = []
	for row in rows:
		if row.get('!CMD') == 'new' and _kind(row) == 'fault' and _is_enabled(rows, row['object']):
			properties = _element_properties(rows, row['object'])
			if _number(properties.get('ontime', 0)) == 0:
				bus = properties.get('bus1', '').partition('.')[0]
				problems.append(f'The fault "{row["object"].partition(".")[2]}" shorts the bus "{bus}" in every power flow that MicrogridUP runs. Remove it '
					'from the circuit file and upload it again.')
	return [], problems


# - MicrogridUP's conventions for an uploaded circuit, one row for each, as (kind, what MicrogridUP needs, function). A "change" changes the clean
#   file where the change has one right result, a "note" only adds a sentence, and an "error" names what the user has to change.
#   apply_circuit_conventions() runs every change first, then every note, then every error. Each function takes the rows of the file and the
#   names that the changes gave, and returns its sentences for importWarning.txt and its problems for the error. Add a row when MicrogridUP
#   gains a convention, and remove its row when the convention goes
CIRCUIT_CONVENTIONS = (
	('change', 'Existing solar is a generator named solar_..._existing, not a PVSystem', _pvsystems_to_generators),
	('change', 'An existing storage is named battery_..._existing', _storage_to_battery_names),
	('change', 'An existing generator or storage of a known kind ends with _existing', _add_existing_endings),
	('note', 'Every load\'s hourly kW comes from the load CSV, not from its own load shapes', _load_shapes_note),
	('error', 'An existing generator\'s name starts with solar_, wind_ or fossil_', _generator_kind_problems),
	('error', 'An existing storage gives kWrated and kWhrated', _storage_rating_problems),
	('error', 'The circuit has no induction machine', _induction_machine_problems),
	('error', 'The circuit has no fault that is on in every power flow', _fault_problems))


def apply_circuit_conventions(clean_path, log_path):
	'''
	Apply CIRCUIT_CONVENTIONS to the clean file that omf's import wrote for an upload. The changes run first, then the notes, then the errors. All
	problems of the upload raise one ValueError together, and then neither file is changed. Otherwise the clean file is written again when a change
	was made, and each sentence goes on a line of its own at the end of importWarning.txt, after the import's sentences

	:param clean_path: the clean file of dssConvert.import_circuit(). It is changed in place
	:type clean_path: str
	:param log_path: importWarning.txt beside the clean file. It is made when the import wrote none and there is a sentence
	:type log_path: str
	:return: the sentences that were added to importWarning.txt
	:rtype: list
	'''
	rows = dssConvert.dssToTree(str(clean_path))
	# - Each change records the new name of every element it renames or replaces, so that a later error names the element as the upload does
	renamed = {}
	sentences, problems = [], []
	for kind in ('change', 'note', 'error'):
		for convention_kind, _, function in CIRCUIT_CONVENTIONS:
			if convention_kind == kind:
				convention_sentences, convention_problems = function(rows, renamed)
				sentences += convention_sentences
				problems += convention_problems
	_raise_problems('MicrogridUP can\'t use the uploaded circuit as it is.', problems)
	# - Every change renames or replaces an element, so the file changed exactly when an element has a new name
	if renamed:
		dssConvert.treeToDss(rows, str(clean_path))
	if sentences:
		with open(log_path, 'a') as log:
			log.write(''.join(sentence + '\n' for sentence in sentences))
	return sentences

#########################################################################################################################################################
# - The partition copy of the circuit. These functions prepare a copy of the omd that connected_omd() returns for the partition methods, and check its
#   sources, its loads and its loops. The circuit file is never changed
#########################################################################################################################################################

def remove_lines_on_one_bus(omd):
	'''
	Return the omd without the lines and transformers whose ends are all on one bus, e.g. a breaker between the nodes 1.2.3 and 4.5.6 of one bus. Such a
	branch joins no two buses, and in the graph that dssConvert.dss_to_networkx() builds it is an edge from a bus to itself, which the partition
	methods read as a cycle. A transformer whose windings reach a second bus joins two buses and stays

	:param omd: the circuit, as connected_omd() returns it. It is not changed
	:type omd: dict
	:return: a new omd without those lines and transformers
	:rtype: dict
	'''
	return {row: ob for row, ob in omd.items() if len(_branch_buses_of(ob)) != 1}


def orient_lines_from_source(omd):
	'''
	Return the omd with every line and transformer turned away from the source, so that each edge of the graph that dssConvert.dss_to_networkx()
	builds from it points away from the source. OpenDSS reads a line the same in both directions, but the partition methods walk the graph along its
	edges, and form_microgrids() names as the switch of a microgrid the branch on the edge that comes into it.

	A branch is turned when one of its other ends is fewer steps from a source than its first end. Its first end then swaps places with that end,
	with the phase codes of both. A branch between two buses that are the same number of steps from a source closes a loop and stays as written, and
	so does a branch in a part of the circuit without a source. Only the bus ends move, so the omd that this returns is for the graph and must not be
	written back to a DSS file, where the windings' other properties (kvs, conns) would no longer match their buses.

	connected_omd() replays the "edit" and "open" commands of a branch onto its ends, which would undo the turn when the omd is checked again. So the
	commands of every turned branch are left out, as connected_omd() leaves out the commands of the transformers that it rewires. connected_omd() has
	already applied them, and a branch that they leave closed is all that remains

	:param omd: the circuit, as connected_omd() returns it. It is not changed
	:type omd: dict
	:return: a new omd with the branches turned
	:rtype: dict
	'''
	steps = _steps_from_sources(omd)
	oriented = {}
	turned = set()
	for row, ob in omd.items():
		ends = _branch_ends(ob)
		buses = [_bus_name(ob[end]) for end, _ in ends]
		# - Only a branch with every end in a part of the circuit that a source feeds can be turned
		if len(ends) < 2 or any(bus not in steps for bus in buses):
			oriented[row] = ob
			continue
		# - The end nearest to the source becomes the first end. min() keeps the first end when another end is just as near
		nearest = min(range(len(ends)), key=lambda i: steps[buses[i]])
		if steps[buses[nearest]] >= steps[buses[0]]:
			oriented[row] = ob
			continue
		(first, first_code), (other, other_code) = ends[0], ends[nearest]
		branch = {**ob, first: ob[other], other: ob[first]}
		if first_code in ob or other_code in ob:
			branch[first_code], branch[other_code] = ob.get(other_code, ''), ob.get(first_code, '')
		oriented[row] = branch
		turned.add(f'{ob.get("object")}.{ob.get("name")}')
	return {row: ob for row, ob in oriented.items() if ob.get('!TARGET') not in turned}


def remove_nodes_without_source(G, omd):
	'''
	Return a copy of the partition graph with only the parts that hold a source bus. The graph that dssConvert.dss_to_networkx() builds has a node for
	every object of the circuit file, so it also has parts that are not the network. A meter, a monitor or a control object forms a part with the line
	or transformer it sits on, a command or a line code is a node without edges, and a part of the circuit that no source is connected to has no source
	bus either. The partition methods would partition each of them as a circuit of its own. A node needs no coordinates to stay.

	The nodes are removed from a copy of G, and no view of G is returned, so the nodes that stay keep the order of the circuit file in every run of
	Python

	:param G: the partition graph, as dssConvert.dss_to_networkx() builds it from the omd. It is not changed
	:type G: networkx.DiGraph
	:param omd: the omd that G is built from, as partition_omd() of microgridup_gen_mgs.py returns it, so that the source buses carry the same bus
		aliases as the nodes of G
	:type omd: dict
	:return: a new graph without the parts that hold no source bus
	:rtype: networkx.DiGraph
	'''
	substations = get_source_buses(omd)
	fed = G.copy()
	for part in nx.weakly_connected_components(G):
		if substations.isdisjoint(part):
			fed.remove_nodes_from(part)
	return fed


def get_source_buses(omd):
	'''
	Return the buses of the enabled sources of the circuit, the bus of the circuit object included, as _substation_buses() finds them on the graph
	of _circuit_graph(). A circuit without any source object gets the buses that lines leave and no line enters. The partition methods of
	microgridup_gen_mgs.py grow their tree of buses from these buses

	:param omd: the circuit, as connected_omd() returns it, or with the bus aliases of partition_omd() of microgridup_gen_mgs.py
	:type omd: dict
	:return: the source buses
	:rtype: set
	'''
	return _substation_buses(omd, _circuit_graph(omd)[0])


def raise_for_loads_without_source(omd):
	'''
	Raise a ValueError if a load is in a part of the circuit that no source is connected to. Such a load could be in no microgrid, because a
	microgrid is cut off from a source by its switch. A load that the file disables or opens is not part of the circuit and is left alone

	:param omd: the circuit, as made by dssConvert.dssToOmd() or as connected_omd() returns it
	:type omd: dict
	:rtype: None
	'''
	G = _circuit_graph(omd)[0]
	substations = _substation_buses(omd, G)
	loads_without_source = [load for sources, loads in _circuit_parts(G, substations) if not sources for load in loads]
	if loads_without_source:
		subject, verb = ('The load', 'is') if len(loads_without_source) == 1 else ('The loads', 'are')
		sources = f'a source at {_name_list(substations)}' if substations else 'no source that is enabled'
		raise ValueError(f'{subject} {_name_list(loads_without_source)} {verb} in a part of the circuit that no source is connected to. The circuit has '
			f'{sources}. Connect that part to a source, or remove it from the circuit file.')


# - The partition methods that walk the circuit from one source. Load Grouping and Manual partition the parts of several sources
ONE_SOURCE_METHODS = ('branch', 'bottomUp', 'criticalLoads')


def raise_for_more_than_one_source_feeding_loads(omd, partition_method):
	'''
	Raise a ValueError if more than one source feeds loads in a way that the partition method can't handle. Sources on one bus count as one, and a
	source in a part of the circuit without loads (such as a second source behind a tie line that the file opens) is left alone.

	Two sources in one part of the circuit that has loads are an error for every method. They feed the same loads through closed lines or
	transformers, so no switch can cut a microgrid off from both. The user opens the tie between their feeders in the file.

	Two sources that each feed a part of the circuit of its own are an error for Branch, Bottom-Up and Critical Loads, which walk the feeder of one
	source. Load Grouping and Manual partition each part, and so does the run of saved microgrids, which no method makes

	:param omd: the circuit, as made by dssConvert.dssToOmd() or as connected_omd() returns it
	:type omd: dict
	:param partition_method: the key of the partition method, like "bottomUp", or '' for the saved microgrids of a run
	:type partition_method: str
	:rtype: None
	'''
	G = _circuit_graph(omd)[0]
	parts_with_loads = [sorted(sources) for sources, loads in _circuit_parts(G, _substation_buses(omd, G)) if sources and loads]
	shared = [sources for sources in parts_with_loads if len(sources) > 1]
	if shared:
		messages = [f'The circuit has more than one source that feeds loads, on the buses {_and_list(sources)}. Closed lines or transformers join them, so '
			'the same loads are fed by more than one source. Open the tie between their feeders in the circuit file, or remove the extra sources.'
			for sources in shared]
		raise ValueError('\n'.join(messages))
	if partition_method in ONE_SOURCE_METHODS and len(parts_with_loads) > 1:
		method_name = PARTITION_METHOD_NAMES[partition_method]
		raise ValueError(f'The circuit has more than one source that feeds loads, on the buses {_and_list(s for sources in parts_with_loads for s in sources)}. '
			f'Each of them feeds loads of its own, and {method_name} partitions the feeder of one source. Choose Load Grouping or Manual, which partition '
			'the feeders of several sources, or give the feeder of each source a project of its own.')


def raise_for_circuit_with_loop(omd):
	'''
	Raise a ValueError if the circuit has a closed loop, e.g. a tie line between two feeders that the file doesn't open, so that a bus is fed from
	two sides. Branch, Bottom-Up, Critical Loads and Load Grouping need a circuit without loops. Several lines or transformers between the same two
	buses (e.g. the regulators of three phases) are not a loop, and neither is a branch with its ends on one bus or a path between two sources, which
	raise_for_more_than_one_source_feeding_loads() reports.

	Each part of the circuit that has a source is walked from one source, its first by name. A bus closes a loop when two buses nearer to that source
	feed it, or when a bus just as near is joined to it. The error names the loop bus nearest to a source, and the branches that come into it

	:param omd: the circuit, as made by dssConvert.dssToOmd() or as connected_omd() returns it
	:type omd: dict
	:rtype: None
	'''
	circuit = connected_omd(omd)
	G = _circuit_graph(circuit)[0]
	substations = _substation_buses(circuit, G)
	# - The buses and the branches between each pair of them. A transformer joins its first winding's bus to the bus of each other winding, as in
	#   the graph of dssConvert.dss_to_networkx()
	branches_between = {}
	for ob in circuit.values():
		buses = [_bus_name(ob[end]) for end, _ in _branch_ends(ob)]
		for other in buses[1:]:
			if other != buses[0]:
				branches_between.setdefault(frozenset((buses[0], other)), []).append(ob)
	network = nx.Graph(tuple(pair) for pair in branches_between)
	network.add_nodes_from(substations)
	# - A breadth-first walk from one source of each part. nx.single_source_shortest_path_length() gives the steps of every bus of that part
	loop_buses = []
	steps = {}
	for part in nx.connected_components(network):
		sources = sorted(substations & part)
		if not sources:
			continue
		steps.update(nx.single_source_shortest_path_length(network, sources[0]))
		for bus in part:
			upper = [n for n in network[bus] if steps[n] < steps[bus]]
			level = [n for n in network[bus] if steps[n] == steps[bus]]
			if len(upper) > 1 or level:
				loop_buses.append(bus)
	if loop_buses:
		bus = min(loop_buses, key=lambda b: (steps[b], b))
		lines = [ob for n in network[bus] if steps[n] <= steps[bus] for ob in branches_between[frozenset((n, bus))]]
		kind = 'lines' if all(ob.get('object') == 'line' for ob in lines) else 'lines and transformers'
		names = [ob.get('name') for ob in lines]
		raise ValueError(f'The circuit has a closed loop. The {kind} {_name_list(names)} {"both" if len(names) == 2 else "all"} end at the bus "{bus}". '
			'Remove one line of the loop from the circuit file.')


def get_buses_without_coordinates_warnings(omd):
	'''
	Warn about the buses that have no coordinates in the circuit file. The map draws such a bus at a made-up place, and every line to it across the
	map. The microgrids themselves are not affected. omf makes a bus object only from a setbusxy line, so a bus without coordinates is found as an
	end of a line or transformer that has no bus object with a latitude and a longitude

	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:return: warning messages for the user
	:rtype: list
	'''
	bus_objects = {ob['name']: ob for ob in omd.values() if ob.get('object') == 'bus'}
	buses = {bus for ob in omd.values() for bus in _branch_buses_of(ob) if not _has_coordinates(bus_objects.get(bus, {}))}
	if not buses:
		return []
	if len(buses) == 1:
		return [f'The bus {_name_list(buses)} has no coordinates, so the map draws it at a made-up place.']
	return [f'The buses {_name_list(buses)} have no coordinates, so the map draws them at made-up places.']


def _steps_from_sources(omd):
	'''
	:param omd: the circuit, as connected_omd() returns it
	:type omd: dict
	:return: the number of branches between each node of the circuit graph and its nearest source, keyed by node, in either direction of the
		branches. nx.multi_source_dijkstra_path_length() with every edge weighing 1 is a breadth-first walk from all sources at once. The nodes of
		parts without a source are left out
	:rtype: dict
	'''
	G = _circuit_graph(omd)[0]
	substations = _substation_buses(omd, G)
	if not substations:
		return {}
	return nx.multi_source_dijkstra_path_length(G.to_undirected(as_view=True), substations)


def _circuit_parts(G, substations):
	'''
	:param G: the circuit graph, as made by _circuit_graph()
	:type G: networkx.MultiDiGraph
	:param substations: the source buses, as found by _substation_buses()
	:type substations: set
	:return: each part of the circuit that its branches join, ignoring their direction, as its source buses and the names of its loads, in the
		order of nx.connected_components()
	:rtype: list
	'''
	parts = []
	for part in nx.connected_components(G.to_undirected(as_view=True)):
		loads = [node[1] for node in part if isinstance(node, tuple) and node[0] == 'load']
		parts.append((substations & part, loads))
	return parts


def _branch_ends(ob):
	'''
	:param ob: one object of the omd
	:type ob: dict
	:return: the end field and the phase code field of each winding of a line or transformer, like [('from', '!FROCODE'), ('to', '!TOCODE')], or []
		for any other object
	:rtype: list
	'''
	if 'from' not in ob or 'to' not in ob:
		return []
	ends = []
	number = 1
	while _winding_fields(number)[0] in ob:
		ends.append(_winding_fields(number))
		number += 1
	return ends


def _branch_buses_of(ob):
	'''
	:param ob: one object of the omd
	:type ob: dict
	:return: the buses that the ends of a line or transformer are on, without phase codes, or an empty set for any other object
	:rtype: set
	'''
	return {_bus_name(ob[end]) for end, _ in _branch_ends(ob)}


def _bus_name(end):
	'''
	:param end: one end of a branch or the parent of an object, like "675.1.2.3"
	:type end: str
	:return: the bus name without its phase codes, like "675"
	:rtype: str
	'''
	return str(end).split('.')[0]


def _has_coordinates(bus):
	'''
	:param bus: a bus object of the omd, or an empty dict for a bus without one
	:type bus: dict
	:return: whether the bus has a latitude and a longitude. _valid_coordinates() checks their range
	:rtype: bool
	'''
	return all(str(bus.get(key, '')).strip() for key in ('latitude', 'longitude'))

##################################################################################################################
# - The project name. The GUI checks the project name of a request before it builds a path from it
##################################################################################################################

def raise_for_invalid_project_name(name):
	'''
	Raise a ValueError if a project name that a request gives is not lowercase letters, digits and hyphens, the names that microgridup.main()
	accepts for MODEL_DIR. A project's files are in the folder of its name below the projects folder, and the preview maps of a project in the
	folder of its name below static/preview_partition_maps, so a name like ".." or "../x" would name a folder outside them

	:param name: the project name from the request, like "lehigh1mg"
	:type name: any
	:rtype: None
	'''
	if not isinstance(name, str) or not re.fullmatch('[a-z0-9-]+', name):
		raise ValueError(f'Invalid project name "{name}". A project name has only lowercase letters, digits and hyphens.')

##################################################################################################################
# - The critical loads. The GUI checks them when it previews a partition, and microgridup.main() when a run starts
##################################################################################################################

def raise_for_no_critical_loads(critical_loads):
	'''
	Raise a ValueError if no critical load is selected. A microgrid exists to keep critical loads powered during an outage, so a partition can't be
	previewed and a run can't start without one. The GUI's Run rejects the same case itself, in run() in microgridup_gui.py

	:param critical_loads: the names of the critical loads that the user selected
	:type critical_loads: list or tuple
	:rtype: None
	'''
	if len(critical_loads) == 0:
		raise ValueError('No critical loads are selected. Select at least one critical load and try again.')


def raise_for_unassigned_critical_loads(MICROGRIDS, critical_loads):
	'''Reject a partition that would silently leave selected critical loads without backup.'''
	assigned = _microgrids_by_load(MICROGRIDS)
	unassigned = {name for name in critical_loads if name.casefold() not in assigned}
	if unassigned:
		raise ValueError(f'Critical loads without a microgrid: {_name_list(unassigned)}. '
			'Assign them to a microgrid, change the partition, or deselect them as critical loads.')

#############################################################################################
# - The partition method. The GUI checks it before a method partitions the circuit
#############################################################################################

# - The partition methods that MicrogridUP has, keyed as the page posts them, with their names as the page shows them, for messages
PARTITION_METHOD_NAMES = {'branch': 'Branch', 'bottomUp': 'Bottom-Up', 'criticalLoads': 'Critical Loads', 'loadGrouping': 'Load Grouping', 'manual': 'Manual'}


def raise_for_unknown_partition_method(partition_method):
	'''
	Raise a ValueError if the partition method is not one that MicrogridUP has, e.g. a method that a posted request or a run started from Python
	names. The page offers only the methods of PARTITION_METHOD_NAMES

	:param partition_method: the key of the partition method, like "bottomUp"
	:type partition_method: str
	:rtype: None
	'''
	if partition_method not in PARTITION_METHOD_NAMES:
		raise ValueError(f'"{partition_method}" is not a partition method. Choose one of {_name_list(PARTITION_METHOD_NAMES)}.')


####################################################################################################################
# - Partition groups: Manual and Load Grouping check these before form_microgrids() turns the groups into microgrids
####################################################################################################################

def raise_for_empty_mg_groups(mg_groups, partition_params_json=None):
	'''
	Raise a ValueError if a microgrid group has no nodes

	:param mg_groups: the names of the nodes in each microgrid, as made by form_mg_groups(). The first group is "mg0", the second "mg1", and so on
	:type mg_groups: list
	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Only its optional "mg_name" dict is read, to name the microgrids in
		the error message
	:type partition_params_json: str, dict or None
	:rtype: None
	'''
	labels = _mg_group_labels(mg_groups, partition_params_json)
	_raise_problems('The microgrids can\'t be run as defined:', [f'{labels[idx]} is empty.' for idx, group in enumerate(mg_groups) if not _group_nodes(group)])


def raise_for_mg_group_nodes_not_in_circuit(mg_groups, G, partition_params_json=None):
	'''
	Raise a ValueError if a microgrid group has a node that isn't in the circuit graph

	:param mg_groups: the names of the nodes in each microgrid, as made by form_mg_groups(). The first group is "mg0", the second "mg1", and so on
	:type mg_groups: list
	:param G: the circuit graph, as made by dssConvert.dss_to_networkx()
	:type G: networkx.DiGraph
	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Only its optional "mg_name" dict is read, to name the microgrids in
		the error message
	:type partition_params_json: str, dict or None
	:rtype: None
	'''
	labels = _mg_group_labels(mg_groups, partition_params_json)
	problems = []
	for idx, group in enumerate(mg_groups):
		# - Do all nodes exist in the graph?
		missing = [n for n in _group_nodes(group) if n not in G.nodes()]
		if missing:
			problems.append(f'{labels[idx]} contains unknown nodes: {missing}')
	_raise_problems('The microgrids can\'t be run as defined:', problems)


def raise_for_mg_groups_not_in_one_tree(mg_groups, G, partition_params_json=None):
	'''
	Raise a ValueError if a microgrid group spans more than one weakly connected component of the circuit graph (its nodes aren't all reachable from
	each other even when edge directions are ignored), which means more than one substation's tree

	:param mg_groups: the names of the nodes in each microgrid, as made by form_mg_groups(). The first group is "mg0", the second "mg1", and so on
	:type mg_groups: list
	:param G: the circuit graph, as made by dssConvert.dss_to_networkx()
	:type G: networkx.DiGraph
	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Only its optional "mg_name" dict is read, to name the microgrids in
		the error message
	:type partition_params_json: str, dict or None
	:rtype: None
	'''
	# Map node -> component id
	node_to_comp = {}
	for comp_id, comp_nodes in enumerate(nx.weakly_connected_components(G)):
		for n in comp_nodes:
			node_to_comp[n] = comp_id
	labels = _mg_group_labels(mg_groups, partition_params_json)
	problems = []
	for idx, group in enumerate(mg_groups):
		nodes = _group_nodes(group)
		# - Are they all in the same weakly connected component? Nodes that aren't in the graph have their own check
		comp_ids = {node_to_comp[n] for n in nodes if n in node_to_comp}
		if len(comp_ids) > 1:
			problems.append(f'{labels[idx]} spans multiple substations/trees; nodes: {nodes}')
	_raise_problems('The microgrids can\'t be run as defined:', problems)


def raise_for_mg_groups_not_on_one_feeder(mg_groups, omd, partition_params_json=None):
	'''
	Raise a ValueError if a microgrid group's objects hang off more than one parent bus (feeder), or if the group has no parent bus and no bus. The
	GUI checks this only for circuits made with the wizard

	:param mg_groups: the names of the nodes in each microgrid, as made by form_mg_groups(). The first group is "mg0", the second "mg1", and so on
	:type mg_groups: list
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Only its optional "mg_name" dict is read, to name the microgrids in
		the error message
	:type partition_params_json: str, dict or None
	:rtype: None
	'''
	# Map omd names to objects for fast lookup
	omd_by_name = {ob.get('name'): ob for ob in omd.values()}
	labels = _mg_group_labels(mg_groups, partition_params_json)
	problems = []
	for idx, group in enumerate(mg_groups):
		nodes = _group_nodes(group)
		# - Empty groups have their own check
		if not nodes:
			continue
		# - Collect parent buses for all nodes that have them
		parent_buses = set()
		for n in nodes:
			ob = omd_by_name.get(n)
			if not ob:
				continue
			parent = ob.get('parent') or ob.get('bus') or ob.get('bus1') or ob.get('parent_bus')
			if parent:
				parent_buses.add(str(parent).split('.')[0])
		# If we found multiple distinct parent buses, group spans feeders -> problem
		if len(parent_buses) > 1:
			problems.append(f'{labels[idx]} spans multiple feeder buses: {sorted(parent_buses)}; nodes: {nodes}')
			continue
		# If we found no parent buses, ensure at least one member of the group is a bus-type object in omd
		if len(parent_buses) == 0:
			found_bus_obj = False
			for n in nodes:
				ob = omd_by_name.get(n)
				if ob and ob.get('object') and ob.get('object').lower() == 'bus':
					found_bus_obj = True
					break
			if not found_bus_obj:
				problems.append(f'{labels[idx]} has no identifiable parent bus and contains no bus object; nodes: {nodes}')
	_raise_problems('The microgrids can\'t be run as defined:', problems)


def raise_for_invalid_existing_generation(partition_params_json, omd):
	'''
	Raise a ValueError if a name in the Existing Generation input of a Manual microgrid is not a generator or battery of the circuit. manual() in
	microgridup_gen_mgs.py splits the input at the commas and drops the spaces around each name, and so does this check. Without it a bus name
	typed there is dropped without a message and a load name becomes a load of the microgrid. A generator or battery typed for two microgrids is
	stopped by raise_for_invalid_gen_buses()

	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Its "gen_obs_existing" dict of typed texts and its optional "mg_name"
		dict are read
	:type partition_params_json: str or dict
	:param omd: the circuit, as made by dssConvert.dssToOmd() or as connected_omd() returns it
	:type omd: dict
	:rtype: None
	'''
	params = _partition_params(partition_params_json)
	mg_name_map = params.get('mg_name') or {}
	generators = {ob.get('name') for ob in omd.values() if ob.get('object') in ('generator', 'storage')}
	problems = []
	for mg_id, typed in (params.get('gen_obs_existing') or {}).items():
		names = [name.strip() for name in typed.split(',') if name.strip()]
		unknown = [name for name in names if name not in generators]
		if unknown:
			subject, verb = ('The name', 'is not a generator or battery') if len(unknown) == 1 else ('The names', 'are not generators or batteries')
			problems.append(f'{subject} {_name_list(unknown)} in the Existing Generation input of the microgrid "{_mg_label(mg_id, mg_name_map)}" {verb} '
				'of the circuit. Check the spelling, and separate the names with commas.')
	_raise_problems('The microgrids can\'t be run as defined.', problems)


def _mg_group_labels(mg_groups, partition_params_json):
	'''
	:param mg_groups: the names of the nodes in each microgrid, as made by form_mg_groups(). The first group is "mg0", the second "mg1", and so on
	:type mg_groups: list
	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Only its optional "mg_name" dict is read
	:type partition_params_json: str, dict or None
	:return: a label for each group to use in messages, like "north (mg1)", or the id alone for a microgrid without a name
	:rtype: list
	'''
	# Optional mg names (user-supplied via partition params)
	mg_name_map = {}
	if partition_params_json:
		try:
			params = json.loads(partition_params_json) if isinstance(partition_params_json, str) else partition_params_json
			mg_name_map = params.get('mg_name', {}) or {}
		except Exception:
			mg_name_map = {}
	return [_mg_label(f'mg{idx}', mg_name_map) for idx in range(len(mg_groups))]


def _mg_label(mg_id, mg_name_map):
	'''
	:param mg_id: the id of a microgrid, like "mg1"
	:type mg_id: str
	:param mg_name_map: the names that the user gave the microgrids, keyed by id. The page sends an empty name for a microgrid without one
	:type mg_name_map: dict
	:return: the label of the microgrid for messages, like "north (mg1)", or the id alone for a microgrid without a name
	:rtype: str
	'''
	name = mg_name_map.get(mg_id)
	return f'{name} ({mg_id})' if name else mg_id


def _partition_params(partition_params_json):
	'''
	:param partition_params_json: the PARTITION_PARAMS posted by the front end
	:type partition_params_json: str, dict or None
	:return: the PARTITION_PARAMS as a dict, which is empty for None or an empty text
	:rtype: dict
	'''
	if not partition_params_json:
		return {}
	return json.loads(partition_params_json) if isinstance(partition_params_json, str) else partition_params_json


def _group_nodes(group):
	'''
	:param group: the names of the nodes in one microgrid group
	:type group: list
	:return: the names without None or empty strings
	:rtype: list
	'''
	return [n for n in group if n is not None and n != '']  # Guard against empty strings

##########################################################################################################################################
# - Finished microgrids. The checks model an outage the way microgridup_control.py does: every microgrid opens its switch at the same time
##########################################################################################################################################

def raise_for_microgrids_without_loads(data):
	'''
	Raise a ValueError if a microgrid has no loads. Every microgrid must have at least one

	:param data: the run's inputs, with the microgrid definitions under "MICROGRIDS"
	:type data: dict or MappingProxyType
	:rtype: None
	'''
	missing = [mg_name for mg_name, mg in data['MICROGRIDS'].items() if not mg.get('loads')]
	if missing:
		raise ValueError(f'The following microgrids have no loads assigned: {missing}. At least one load must be placed in each microgrid.')


def raise_for_missing_intended_microgrids(MICROGRIDS, partition_params_json):
	'''
	Raise a ValueError if a microgrid that the user named in the partitioner (PARTITION_PARAMS.mg_name) is missing from MICROGRIDS, which happens when
	no loads were assigned to it

	:param MICROGRIDS: the microgrids made from the partition parameters. form_microgrids() keys each by the user's name, or by its id ("mg0", "mg1",
		...) when it has no name
	:type MICROGRIDS: dict
	:param partition_params_json: the PARTITION_PARAMS str posted by the front end
	:type partition_params_json: str
	:rtype: None
	'''
	try:
		mg_name_map = json.loads(partition_params_json).get('mg_name', {})  # Map ids -> names: {'mg0': 'name0', 'mg1': 'name1'}
	except Exception:
		mg_name_map = {}
	# - Only run the check when the front end supplied microgrid names. A re-run from the edit page without choosing a partition method sends the
	#   saved MICROGRIDS dict as PARTITION_PARAMS, which has no "mg_name" key
	if not mg_name_map:
		return
	actual_mg_ids = {mg_id for mg_id, name in mg_name_map.items() if mg_id in MICROGRIDS or (name and name in MICROGRIDS)}
	missing_names = [mg_name_map[mg_id] or mg_id for mg_id in sorted(set(mg_name_map) - actual_mg_ids)]
	if missing_names:
		raise ValueError(f'The following microgrids were defined but no loads were assigned: {missing_names}. Either assign at least one load to each '
			'microgrid or remove them from the partitioner and try again.')


def raise_for_microgrids_without_parameter_overrides(MICROGRIDS):
	'''
	Raise a ValueError if a microgrid has no "parameter_overrides" entry at all. Every microgrid has the entry, and it is simply empty when the
	user overrides nothing, so this check never asks the user to enter overrides. The design step reads the entry of every microgrid, so a
	microgrid without one would crash the run after it has started. The GUI's page sends an entry only for the microgrids that it knows, and it
	learns them when the user previews the partitions, so a missing entry means that the run's partitions were never previewed

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, after the GUI's Run has attached the overrides that the page sent
	:type MICROGRIDS: dict or MappingProxyType
	:rtype: None
	'''
	missing = [name for name, mg in MICROGRIDS.items()
		if not isinstance(mg.get('parameter_overrides'), (dict, MappingProxyType))
		or not isinstance(mg['parameter_overrides'].get('reopt_inputs'), (dict, MappingProxyType))]
	if missing:
		raise ValueError(f'Please preview your microgrid partitions, then run the project again. The run has no parameter overrides for {_name_list(missing)}, '
			'which the page only sends for microgrids that were previewed. A run that is started from Python needs a "parameter_overrides" dict that holds '
			'a "reopt_inputs" dict in every microgrid.')


def raise_for_invalid_microgrids(MICROGRIDS, omd, partition_method=''):
	'''
	Run every check that stops the microgrids from being run, in order: no microgrids at all, a load in more than one microgrid, a switch that doesn't
	island its microgrid, a generation bus that isn't a bus the microgrid's loads can reach. The GUI calls it at Preview and Run, and microgridup.main()
	when a run starts

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:param partition_method: the partition method that made the microgrids, or '' if unknown. Only used to word the messages
	:type partition_method: str
	:rtype: None
	'''
	raise_for_no_microgrids(MICROGRIDS)
	raise_for_loads_in_multiple_microgrids(MICROGRIDS, partition_method)
	raise_for_invalid_switches(MICROGRIDS, omd)
	raise_for_invalid_gen_buses(MICROGRIDS, omd)


def raise_for_no_microgrids(MICROGRIDS):
	'''
	Raise a ValueError if there are no microgrids. A project needs at least one microgrid to design, and a partition method can come back with none

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:rtype: None
	'''
	if len(MICROGRIDS) == 0:
		raise ValueError('No microgrids were made. Please choose a different partitioning method or change the other partitioning parameters.')


def raise_for_loads_in_multiple_microgrids(MICROGRIDS, partition_method=''):
	'''
	Raise a ValueError if a load is in more than one microgrid

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param partition_method: the partition method that made the microgrids, or '' if unknown. Only used to word the message
	:type partition_method: str
	:rtype: None
	'''
	microgrids_by_load = _microgrids_by_load(MICROGRIDS)
	shared_loads = sorted(load for load, mg_names in microgrids_by_load.items() if len(mg_names) > 1)
	if not shared_loads:
		return
	msg = 'Each load can belong to only one microgrid, but ' + '; '.join(f'"{load}" is in {_name_list(microgrids_by_load[load])}' for load in shared_loads[:8])
	if len(shared_loads) > 8:
		msg += f'; and {len(shared_loads) - 8} more loads are shared'
	msg += '.'
	if partition_method == 'loadGrouping':
		msg += (' Load Grouping adds every load downstream of the bus where a microgrid\'s loads meet, so microgrids whose loads meet at the same bus overlap. '
			'One line or transformer comes into a bus, so two microgrids whose loads meet at the same bus can\'t each have a switch of their own. Put '
			'those loads in one microgrid.')
	_raise_problems('The microgrids can\'t be run as defined:', [msg])


def raise_for_invalid_switches(MICROGRIDS, omd):
	'''
	Raise a ValueError if a microgrid's switch isn't a line or transformer, or if opening it leaves some of the microgrid's loads connected to the
	substation, so the microgrid can't island

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:rtype: None
	'''
	G, edges_by_name = _circuit_graph(omd)
	substations = _substation_buses(omd, G)
	fed_nodes = _nodes_fed_by_substations(G, substations)
	# The controller receives a bare name and cannot disambiguate a line
	# and transformer sharing it, even if one branch is normally open.
	from collections import Counter
	branches = Counter(ob.get('name') for ob in omd.values() if 'from' in ob and 'to' in ob)
	problems = []
	for mg_name, mg in MICROGRIDS.items():
		switch = _microgrid_switch(mg)
		if branches[switch] > 1:
			problems.append(f'Microgrid "{mg_name}": multiple branches share the switch name "{switch}". '
				'Give the switch a unique name in the circuit.')
		else:
			problems.append(_switch_problem(mg_name, mg, G, edges_by_name, substations, fed_nodes))
	_raise_problems('The microgrids can\'t be run as defined:', [problem for problem in problems if problem])


def _valid_coordinates(bus):
	"""Only geographic coordinates can be sent to the REopt weather service."""
	return (-90 <= _input_number(bus.get('latitude')) <= 90
		and -180 <= _input_number(bus.get('longitude')) <= 180)


def raise_for_invalid_gen_buses(MICROGRIDS, omd):
	'''
	Raise a ValueError if a microgrid's generation bus isn't a bus, has no coordinates or coordinates outside the range of latitude and longitude
	(REopt needs the site location), or can't reach the microgrid's loads when every microgrid's switch is open. A bus that a line or transformer ends
	at is a bus without a bus object too, and then it has no coordinates. The last check skips a microgrid whose switch can't island it, which
	raise_for_invalid_switches() reports

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:rtype: None
	'''
	buses = {ob['name']: ob for ob in omd.values() if ob.get('object') == 'bus'}
	# - omf makes a bus object only from a setbusxy line, so a bus without coordinates has no bus object. It is still a bus of the circuit when a line
	#   or a transformer ends at it
	branch_buses = {bus for ob in omd.values() for bus in _branch_buses_of(ob)}
	load_parents = {ob['name']: str(ob['parent']).split('.')[0] for ob in omd.values()
		if ob.get('object') == 'load' and ob.get('parent')}
	G, edges_by_name = _circuit_graph(omd)
	substations = _substation_buses(omd, G)
	fed_nodes = _nodes_fed_by_substations(G, substations)
	islands = _outage_islands(MICROGRIDS, G, edges_by_name)
	owners = {}
	assets = {}
	problems = []
	for mg_name, mg in MICROGRIDS.items():
		loads = set(mg.get('loads', []))
		gen_bus = mg.get('gen_bus')
		if gen_bus not in buses and gen_bus not in branch_buses:
			msg = f'Microgrid "{mg_name}": the generation bus "{gen_bus}" is not a bus in the circuit.'
			load_buses = {load_parents[load] for load in loads if load in load_parents}
			# - form_microgrids() falls back to the microgrid's first load or generator when its loads are on more than one bus
			if (gen_bus in loads or gen_bus in mg.get('gen_obs_existing', [])) and len(load_buses) > 1:
				msg += f' Its loads are on more than one bus ({_name_list(load_buses)}), so a generation bus can\'t be chosen automatically. Enter one in the microgrid\'s Gen Bus input.'
			else:
				msg += ' Check the name in the microgrid\'s Gen Bus input.'
			problems.append(msg)
		elif not _has_coordinates(buses.get(gen_bus, {})):
			problems.append(f'Microgrid "{mg_name}": the generation bus "{gen_bus}" has no coordinates in the circuit file, and REopt needs them for the '
				'site location. Add a setbusxy line for it to the circuit file, with its longitude as x and its latitude as y.')
		elif not _valid_coordinates(buses[gen_bus]):
			problems.append(f'Microgrid "{mg_name}": the generation bus "{gen_bus}" needs valid coordinates for REopt. '
				'Use latitude from -90 to 90 and longitude from -180 to 180 in degrees.')
		elif not _switch_problem(mg_name, mg, G, edges_by_name, substations, fed_nodes):
			island = nx.node_connected_component(islands, gen_bus) if gen_bus in islands else {gen_bus}
			unreachable = {load for load in loads if ('load', load) not in island}
			if unreachable:
				problems.append(
					f'Microgrid "{mg_name}": when the microgrids\' switches open, {_name_list(unreachable)} can\'t be reached from the generation bus '
					f'"{gen_bus}". Choose a generation bus on the microgrid\'s side of its switch "{_microgrid_switch(mg)}" that no other microgrid\'s switch '
					'cuts off.'
				)
			# Independent REopt designs must describe separate electrical islands,
			# even when the load lists or the names of the switches differ.
			owner = owners.setdefault(frozenset(island), mg_name)
			if owner != mg_name:
				problems.append(f'Microgrids "{owner}" and "{mg_name}" remain on the same island with all switches open. '
					'Combine them or choose switches that separate them.')
			for asset in mg.get('gen_obs_existing', []):
				key = asset.casefold()
				if key in assets:
					problems.append(f'Existing equipment "{asset}" was assigned twice (in "{assets[key]}" and "{mg_name}"). '
						'Assign it only once.')
				elif not any((kind, asset) in island for kind in ('generator', 'storage')):
					problems.append(f'Microgrid "{mg_name}": "{asset}" must be an existing generator or battery '
						f'that is connected to bus "{gen_bus}" after all microgrid switches open.')
				assets[key] = mg_name
	_raise_problems('The microgrids can\'t be run as defined:', problems)


def raise_for_untyped_loads_and_generators(MICROGRIDS, omd):
	'''
	Raise a ValueError if a load or an existing generator or battery is in the island of a Manual microgrid during an outage but not in the lists of
	that microgrid. Manual is exactly what the user typed, so the lists of a microgrid have to hold everything behind its switch. The island is the
	one that raise_for_invalid_gen_buses() uses, with the switch of every microgrid open, so a microgrid inside another one cuts its part out of the
	island of the outer one. A microgrid whose switch can't island it is skipped, because raise_for_invalid_switches() reports it. Names are compared
	without regard to case, as the other checks of the microgrids compare them. A generator or battery that the circuit file disables is not asked
	for, as disabled_generators_and_batteries() says

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param omd: the circuit, as made by dssConvert.dssToOmd() or as connected_omd() returns it
	:type omd: dict
	:rtype: None
	'''
	G, edges_by_name = _circuit_graph(omd)
	substations = _substation_buses(omd, G)
	fed_nodes = _nodes_fed_by_substations(G, substations)
	islands = _outage_islands(MICROGRIDS, G, edges_by_name)
	microgrids_by_load = _microgrids_by_load(MICROGRIDS)
	# - A generator or battery that the file disables is no equipment behind a switch, so the user needn't type it
	disabled_units = disabled_generators_and_batteries(omd)
	problems = []
	for mg_name, mg in MICROGRIDS.items():
		if _switch_problem(mg_name, mg, G, edges_by_name, substations, fed_nodes):
			continue
		gen_bus = mg.get('gen_bus')
		island = nx.node_connected_component(islands, gen_bus) if gen_bus in islands else {gen_bus}
		switch = _microgrid_switch(mg)
		# - The loads, generators and batteries of the island are its nodes ('load', name), ('generator', name) and ('storage', name)
		listed_loads = {name.casefold() for name in mg.get('loads', [])}
		listed_generators = {name.casefold() for name in mg.get('gen_obs_existing', [])}
		unlisted_loads = sorted(node[1] for node in island if isinstance(node, tuple) and node[0] == 'load' and node[1].casefold() not in listed_loads)
		in_no_microgrid = [load for load in unlisted_loads if load.casefold() not in microgrids_by_load]
		elsewhere = [load for load in unlisted_loads if load.casefold() in microgrids_by_load]
		unlisted_generators = sorted(node[1] for node in island
			if isinstance(node, tuple) and node[0] in ('generator', 'storage') and node[1].casefold() not in listed_generators and node not in disabled_units)
		if in_no_microgrid:
			subject, verb, pronoun = ('The load', 'is', 'it') if len(in_no_microgrid) == 1 else ('The loads', 'are', 'them')
			problems.append(f'{subject} {_name_list(in_no_microgrid)} {verb} behind the switch "{switch}" of the microgrid "{mg_name}" but in no '
				f'microgrid. Add {pronoun} to that microgrid, or choose a switch that keeps {pronoun} on the substation side.')
		for load in elsewhere:
			problems.append(f'The load "{load}" is behind the switch "{switch}" of the microgrid "{mg_name}", but you put it in the microgrid '
				f'{_name_list(microgrids_by_load[load.casefold()])}. Put it in "{mg_name}", or choose switches that keep it out of the island of "{mg_name}".')
		if unlisted_generators:
			subject, verb, pronoun = ('The generator or battery', 'is', 'it') if len(unlisted_generators) == 1 else ('The generators and batteries', 'are', 'them')
			problems.append(f'{subject} {_name_list(unlisted_generators)} {verb} behind the switch "{switch}" of the microgrid "{mg_name}", but its '
				f'Existing Generation input doesn\'t name {pronoun}. Add {pronoun} there, or choose a switch that keeps {pronoun} on the substation side.')
	_raise_problems('The microgrids can\'t be run as defined.', problems)


def get_outside_load_warnings(MICROGRIDS, omd):
	'''
	Warn about loads that are in no microgrid but would be in a microgrid's island during an outage. The microgrid's design doesn't plan power for
	them. Microgrids whose switch or generation bus has a problem are skipped, because raise_for_invalid_switches() and raise_for_invalid_gen_buses() report them

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:return: warning messages for the user
	:rtype: list
	'''
	buses = {ob['name'] for ob in omd.values() if ob.get('object') == 'bus'}
	G, edges_by_name = _circuit_graph(omd)
	substations = _substation_buses(omd, G)
	fed_nodes = _nodes_fed_by_substations(G, substations)
	islands = _outage_islands(MICROGRIDS, G, edges_by_name)
	all_loads = {ob['name'] for ob in omd.values() if ob.get('object') == 'load'}
	loads_in_microgrids = set(_microgrids_by_load(MICROGRIDS))
	warnings = []
	for mg_name, mg in MICROGRIDS.items():
		gen_bus = mg.get('gen_bus')
		if gen_bus not in buses or _switch_problem(mg_name, mg, G, edges_by_name, substations, fed_nodes):
			continue
		island = nx.node_connected_component(islands, gen_bus) if gen_bus in islands else {gen_bus}
		outside_loads = {load for load in all_loads if ('load', load) in island and load.casefold() not in loads_in_microgrids}
		if outside_loads:
			warnings.append(
				f'Microgrid "{mg_name}": loads that are in no microgrid ({_name_list(outside_loads)}) would be in this microgrid\'s island during an '
				'outage, and its design doesn\'t plan power for them. Add them to the microgrid or choose a switch that keeps them on the substation side.'
			)
	return warnings


def get_no_critical_load_warnings(MICROGRIDS, critical_loads):
	'''
	Warn about microgrids with no critical loads, since there is nothing for them to keep powered during an outage

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param critical_loads: the names of the critical loads
	:type critical_loads: list or tuple
	:return: warning messages for the user
	:rtype: list
	'''
	critical = {name.casefold() for name in critical_loads}
	return [f'Microgrid "{mg_name}" has no critical loads, so there is nothing for it to keep powered during an outage.'
		for mg_name, mg in MICROGRIDS.items() if not any(name.casefold() in critical for name in mg.get('loads', []))]


def get_unassigned_load_warnings(MICROGRIDS, partition_params_json):
	'''
	Warn about the loads that Load Grouping added to a microgrid although the user didn't assign them to it. Load Grouping makes every load behind
	the switch of a microgrid a member, so a microgrid can hold more loads than the user chose. Names are compared without regard to case

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Its "pairings" dict and its optional "mg_name" dict are read
	:type partition_params_json: str or dict
	:return: warning messages for the user
	:rtype: list
	'''
	params = _partition_params(partition_params_json)
	mg_name_map = params.get('mg_name') or {}
	pairings = params.get('pairings') or {}
	warnings = []
	# - form_microgrids() keys a microgrid by the name that the user gave it, or else by its id
	for idx in range(len(set(pairings) - {'None'})):
		mg_id = f'mg{idx}'
		mg_name = mg_name_map.get(mg_id) or mg_id
		assigned = {load.casefold() for load in pairings.get(mg_id, [])}
		mg = MICROGRIDS[mg_name]
		added = [load for load in mg['loads'] if load.casefold() not in assigned]
		if added:
			subject, pronoun, verb = ('the load', 'It', 'is') if len(added) == 1 else ('the loads', 'They', 'are')
			warnings.append(f'Microgrid "{mg_name}" holds {subject} {_name_list(added)} as well, which you didn\'t assign to it. {pronoun} {verb} behind '
				f'its switch "{_microgrid_switch(mg)}", and Load Grouping makes every load behind the switch of a microgrid a member.')
	return warnings


def get_moved_switch_warnings(switch_moves, partition_params_json=None):
	'''
	Warn about every switch that move_switches_off_sets() in microgridup_gen_mgs.py moved off several lines or transformers between the same two
	buses. The control step opens only the one line or transformer that a microgrid names, so the method's switch would have left the microgrid
	connected through the others. The warning names those objects and the line or transformer that is the switch instead

	:param switch_moves: the moves, as move_switches_off_sets() returns them
	:type switch_moves: list
	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Only its optional "mg_name" dict is read, to name each microgrid as
		form_microgrids() keys it
	:type partition_params_json: str, dict or None
	:return: warning messages for the user
	:rtype: list
	'''
	mg_name_map = _partition_params(partition_params_json).get('mg_name') or {}
	warnings = []
	for move in switch_moves:
		mg_name = mg_name_map.get(move['mg_id']) or move['mg_id']
		upper, lower = move['buses']
		warnings.append(f'Microgrid "{mg_name}" has the switch "{move["switch"]}" and not one of the lines or transformers {_name_list(move["objects"])}, '
			f'which {"both" if len(move["objects"]) == 2 else "all"} join the buses "{upper}" and "{lower}". Opening one of them would leave the '
			'microgrid connected to the substation through the others, so its switch is the nearest single line or transformer, which keeps the loads '
			'and the generation of the microgrid as they are.')
	return warnings


def _microgrids_by_load(MICROGRIDS):
	'''
	:param MICROGRIDS: the microgrid definitions keyed by microgrid name
	:type MICROGRIDS: dict or MappingProxyType
	:return: the names of the microgrids that each load is in, keyed by load name
	:rtype: dict
	'''
	microgrids_by_load = {}
	for mg_name, mg in MICROGRIDS.items():
		for load in mg.get('loads', []):
			microgrids_by_load.setdefault(load.casefold(), []).append(mg_name)
	return microgrids_by_load


def _dss_position(value):
	"""OpenDSS treats quoted and zero-padded terminal and conductor numbers as integers."""
	return str(value).strip("'\"").lstrip('0') or '0'


def _phase_poles(ob, linecodes, previous):
	"""A later LineCode overrides Phases, including on Lehigh's line 632633."""
	poles = previous or {'1', '2', '3'}
	for key, value in ob.items():
		if key in ('phases', 'linecode'):
			phases = _dss_position(value) if key == 'phases' else linecodes.get(str(value).strip("'\""))
			poles = set('1234'[:int(phases)]) if phases in ('1', '2', '3', '4') else {'0'}
		elif key in ('geometry', 'spacing'):
			poles = {'0'}  # Unknown conductor count. Require a whole-terminal open.
	return poles


def _winding_fields(number):
	"""OMD stores the primary in from, then the remaining windings in to, to2, ..."""
	if number == 1:
		return 'from', '!FROCODE'
	end = 'to' if number == 2 else f'to{number - 1}'
	return end, f'!{end.upper()}CODE'


def _transformer_connections(device, edit, selected):
	"""Apply individual and array winding edits with the same active winding as OpenDSS."""
	target = edit['!TARGET']
	count = int(device.get('windings', 2))
	winding = selected.get(target, count)
	updates = {}
	for prop, value in edit.items():
		if prop == 'wdg':
			winding = int(value)
		elif prop == 'bus':
			updates[winding] = value
		elif prop in ('buses', 'conns', 'kvs', 'kvas', 'taps', '%rs'):
			# A winding array leaves the last winding selected for later Bus edits.
			winding = count
			if prop == 'buses':
				buses = shlex.shlex(value.strip('[]() '), posix=True)
				buses.whitespace += ','
				buses.whitespace_split = True
				buses.commenters = ''
				updates.update(enumerate(buses, 1))
	selected[target] = winding
	for number, connection in updates.items():
		end, code = _winding_fields(number)
		bus, dot, nodes = connection.partition('.')
		device = {**device, end: bus, code: dot + nodes}
	return device


def _effective_connections(omd):
	"""Apply terminal and winding edits in source order without mutating the authored circuit."""
	result = dict(omd)
	devices = {}
	selected = {}
	for row, ob in omd.items():
		if ob.get('object') != '!CMD':
			if 'parent' in ob or ('from' in ob and 'to' in ob):
				devices[f"{ob.get('object')}.{ob.get('name')}"] = row
		elif ob.get('name') == 'edit' and ob.get('!TARGET') in devices:
			target = devices[ob['!TARGET']]
			device = result[target]
			if device.get('object') == 'transformer':
				result[target] = _transformer_connections(device, ob, selected)
				continue
			for field, endpoint, code in (('bus1', 'from', '!FROCODE'), ('bus2', 'to', '!TOCODE'),
					('bus1', 'parent', '!CONNCODE')):
				if endpoint in device and ob.get(field):
					bus, dot, nodes = ob[field].partition('.')
					device = {**device, endpoint: bus, code: dot + nodes}
					result[target] = device
	return result


def is_enabled_property(kind, key):
	"""DSS prefix matching depends on the device's property order."""
	if kind in ('load', 'generator', 'vsource'):
		return bool(key) and 'enabled'.startswith(key)
	if kind in ('line', 'transformer', 'storage'):
		# E alone selects another property, such as EffCurve on storage.
		return len(key) >= 2 and 'enabled'.startswith(key)
	return key == 'enabled'


def _switch_states(omd, terminal_kind='load'):
	"""Return disconnected rows, first-terminal poles to restore and isolated windings.

	OMF keeps edits and switching commands as separate rows in source order.
	Track enabled state separately from terminal opens, so enabling a device
	doesn't close it and closing one end doesn't reconnect an open opposite end.
	"""
	branches = {}
	disabled = set()
	phase_poles = {}
	linecodes = {}
	opened = {}
	active_terminal = {}
	for row, ob in omd.items():
		if ob.get('object') == 'linecode':
			linecodes[ob['name']] = _dss_position(ob.get('nphases', 3))
			continue
		if ob.get('name') == 'edit' and ob.get('!TARGET', '').startswith('linecode.') and 'nphases' in ob:
			linecodes[ob['!TARGET'].partition('.')[2]] = _dss_position(ob['nphases'])
			continue
		if ('from' in ob and 'to' in ob) or ob.get('object') == terminal_kind:
			branches[f"{ob.get('object')}.{ob.get('name')}"] = row
			cmd = 'new'
		elif ob.get('object') == '!CMD' and ob.get('!TARGET') in branches:
			row = branches[ob['!TARGET']]
			cmd = ob['name']
		else:
			continue
		branch = omd[row]
		if cmd in ('new', 'edit'):
			if branch.get('object') in ('line', 'transformer', terminal_kind):
				poles = _phase_poles(ob, linecodes, phase_poles.get(row))
				if poles != phase_poles.get(row):
					phase_poles[row] = poles
					opened.pop((row, '1'), None)
					opened.pop((row, '2'), None)
			enabled = next((k for k in reversed(ob) if is_enabled_property(branch.get('object'), k)), None)
			if enabled:
				# DSS interprets only Y(es) and T(rue) as true, even for enabled=1.
				cmd = 'enable' if str(ob[enabled]).strip("'\"").lower().startswith(('y', 't')) else 'disable'
		if cmd == 'disable':
			disabled.add(row)
		elif cmd == 'enable':
			disabled.discard(row)
		elif cmd in ('open', 'close'):
			# OpenDSS consumes terminal and conductor positionally, even with labels.
			args = [_dss_position(v) for k, v in ob.items() if k not in ('object', 'name', '!TARGET')]
			# An omitted terminal reuses this branch's most recently selected one.
			term = args[0] if args else active_terminal.get(row, '1')
			active_terminal[row] = term
			cond = args[1] if len(args) > 1 else '0'
			if term not in ('1', '2') and not (term.isdigit() and f'to{int(term) - 1}' in branch):
				continue
			open_poles = opened.setdefault((row, term), set())
			# Conductor numbers are positions, independent of bus node labels.
			poles = phase_poles.get(row, {'0'})
			if cmd == 'open':
				open_poles.update(poles if cond == '0' else {cond})
			elif cond == '0' or '0' in poles:
				open_poles.clear()
			else:
				open_poles.discard(cond)
	restore = {}
	isolated = {}
	for (row, term), open_poles in opened.items():
		poles = phase_poles.get(row, {'0'})
		branch = omd[row]
		closed = poles - open_poles
		if term == '1' and closed != poles and closed:
			restore[f"{branch['object']}.{branch['name']}"] = sorted(closed)
		# A line or source conductor must be closed at both ends. Transformer
		# windings need not have the same phase mapping, so check each alone.
		if branch.get('object') in ('line', 'vsource'):
			closed -= opened.get((row, '2' if term == '1' else '1'), set())
		if not closed:
			if 'to2' in branch:
				isolated.setdefault(row, set()).add(int(term))
			else:
				disabled.add(row)
	return disabled, restore, isolated


_DISPATCHED_DER = ('storage.battery_', 'generator.solar_', 'generator.wind_', 'generator.fossil_')


def der_connections(rows):
	"""Track DER switches in file order before dispatch collapses the EDIT rows.

	Return unavailable names, partly open names and obsolete switch rows.
	Include the return conductor when checking for a path through the unit.
	"""
	histories = {}
	for index, row in enumerate(rows):
		target = row.get('object', '')
		if target.startswith(_DISPATCHED_DER):
			histories.setdefault(target.partition('.')[2], []).append(index)
	offline, partial, obsolete = set(), set(), set()
	for name, commands in histories.items():
		if not any(rows[i]['!CMD'] == 'open' for i in commands):
			continue
		kind = rows[commands[0]]['object'].partition('.')[0]
		phases, delta, enabled = 3, False, True
		conductors = 4
		opened, switches = set(), []
		for index in commands:
			row = rows[index]
			cmd = row['!CMD']
			if cmd in ('enable', 'disable'):
				enabled = cmd == 'enable'
			elif cmd in ('new', 'edit'):
				for key, value in row.items():
					if is_enabled_property(kind, key):
						enabled = str(value).strip("'\"").lower().startswith(('y', 't'))
					elif key and 'phases'.startswith(key):
						phases = int(_dss_position(value))
					elif key and 'conn'.startswith(key):
						delta = str(value).strip("'\"").lower().startswith(('d', 'll'))
					else:
						continue
					# OpenDSS rebuilds the terminal when the conductor count
					# changes, including an intermediate change in one EDIT.
					count = phases if delta and phases == 3 else phases + 1
					if conductors != count:
						conductors = count
						# Replaying an old OPEN can leave a reconnected
						# unit at full kW despite the new FOLLOW schedule.
						obsolete.update(switches)
						switches.clear()
						opened.clear()
			elif cmd in ('open', 'close'):
				args = [_dss_position(v) for k, v in row.items() if k not in ('!CMD', 'object')]
				if args and args[0] != '1':
					continue
				pole = int(args[1]) if len(args) > 1 else 0
				poles = set(range(1, phases + 1)) if pole == 0 else {pole}
				if cmd == 'open':
					opened.update(poles)
				else:
					opened.difference_update(poles)
				switches.append(index)
				# A fully restored generator needs no switching commands.
				# Replaying OPEN then CLOSE in a yearly solve can freeze
				# generation at the peak instead of following the profile.
				if kind == 'generator' and not opened:
					obsolete.update(switches)
					switches.clear()
		if not enabled or not opened:
			continue
		# A partial CLOSE can restore DSS injection even when individual
		# poles still read open. Warn and keep the exact switching sequence.
		if conductors - len(opened) < 2 and rows[switches[-1]]['!CMD'] == 'open':
			offline.add(name)
		else:
			partial.add(name)
	return offline, partial, obsolete


def disabled_generators_and_batteries(omd):
	'''
	Return the generators and batteries that make no power, because the circuit file disables them or opens their terminal, by enabled=no on their
	line, an edit row, or a disable or open command. Such a unit is no equipment behind a switch, so the bus tree of microgridup_gen_mgs.py puts it
	in no microgrid and raise_for_untyped_loads_and_generators() doesn't ask for it. The later steps of a run skip a disabled unit that a microgrid
	lists, so a unit that the user types for Manual is kept as typed

	- _switch_states() reads the rows of each kind as it reads those of the loads for connected_omd(), with the same rules for abbreviated
	  properties, for enable and disable and for terminals that open and close

	:param omd: the circuit, as made by dssConvert.dssToOmd() or as connected_omd() returns it
	:type omd: dict
	:return: the kind and the name of each such unit, as ("generator", name) or ("storage", name), the form of its node in _circuit_graph()
	:rtype: set
	'''
	units = set()
	for kind in ('generator', 'storage'):
		disabled, _, _ = _switch_states(omd, terminal_kind=kind)
		units |= {(kind, omd[row]['name']) for row in disabled if omd[row].get('object') == kind}
	return units


def connected_omd(omd):
	"""Exclude disabled and fully open branches and loads from the static feeder topology."""
	omd = _effective_connections(omd)
	disabled, _, isolated = _switch_states(omd)
	rewired = set()
	for row, terminals in isolated.items():
		# A tertiary stays connected to the primary when the secondary
		# opens. Likewise, opening the primary still couples the other coils.
		branch = dict(omd[row])
		active = []
		number = 1
		while _winding_fields(number)[0] in branch:
			end, code = _winding_fields(number)
			winding = (branch.pop(end), branch.pop(code, ''))
			if number not in terminals:
				active.append(winding)
			number += 1
		if len(active) < 2:
			disabled.add(row)
			continue
		for number, winding in enumerate(active, 1):
			end, code = _winding_fields(number)
			branch[end], branch[code] = winding
		if 1 in terminals:
			branch['!PRIMARY_OPEN'] = True
		omd[row] = branch
		rewired.add(f"{branch['object']}.{branch['name']}")
	# Do not replay commands referring to the original winding numbers
	# if this static graph is passed through validation again.
	return {row: ob for row, ob in omd.items() if row not in disabled and ob.get('!TARGET') not in rewired}


def _circuit_graph(omd):
	'''
	Keep each parallel branch as a separate edge. Only buses use bare names.
	A load called "675" must not electrically connect its parent to bus 675.

	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:return: the graph, and the edge of each line and transformer keyed by its name
	:rtype: tuple
	'''
	G = nx.MultiDiGraph()
	edges_by_name = {}
	for ob in connected_omd(omd).values():
		# Keep the physical source even when every outgoing line is open.
		# A downstream graph root is not a substitute for that source.
		if ob.get('object') == 'circuit' or (ob.get('object') == 'vsource' and ob.get('parent')):
			G.add_node(str(ob.get('parent') or 'sourcebus').split('.')[0])
		if 'from' in ob and 'to' in ob:
			edge = (str(ob['from']).split('.')[0], str(ob['to']).split('.')[0])
			G.add_edge(*edge, key=ob.get('name'))
			if not ob.get('!PRIMARY_OPEN'):
				edges_by_name.setdefault(ob.get('name'), edge)
			# Controller actions open terminal 1. The other windings remain
			# connected, so their links must survive removal of the primary.
			i = 2
			while f'to{i}' in ob:
				G.add_edge(edge[1], str(ob[f'to{i}']).split('.')[0], key=(ob['name'], i))
				i += 1
		if 'name' in ob and 'parent' in ob and ob.get('object') in ('load', 'generator', 'storage'):
			G.add_edge(str(ob['parent']).split('.')[0], (ob['object'], ob['name']))
	return G, edges_by_name


def _substation_buses(omd, G):
	'''
	Every active grid source supplies its bus regardless of feeder direction.
	Only infer roots for diagrams without a source definition.

	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:param G: the circuit graph, as made by _circuit_graph()
	:type G: networkx.DiGraph
	:return: the substation buses
	:rtype: set
	'''
	# DSS creates Vsource.Source implicitly. OMF represents an edit that
	# moves a source as another vsource row, not a separate command.
	records = {}
	sources = {}
	for row, ob in omd.items():
		if ob.get('object') == 'circuit':
			ob = dict(ob, object='vsource', name='source', parent=ob.get('parent') or 'sourcebus')
		if ob.get('object') == 'vsource' and ob.get('parent'):
			name = ob['name']
			bus = str(ob['parent']).split('.')[0]
			if name in sources:
				original, _ = sources[name]
				sources[name] = (original, bus)
				records[row] = {**ob, 'object': '!CMD', 'name': 'edit', '!TARGET': f'vsource.{name}'}
			else:
				sources[name] = (row, bus)
				records[row] = ob
		elif ob.get('!TARGET', '').startswith('vsource.'):
			records[row] = ob
	if not sources:
		return {n for n in G.nodes() if G.in_degree(n) == 0 and G.out_degree(n) > 0}
	disabled, _, _ = _switch_states(records, terminal_kind='vsource')
	return {bus for row, bus in sources.values() if row not in disabled and bus in G}


def _nodes_fed_by_substations(G, substations):
	'''
	Return the nodes of the circuit graph that a path joins to a substation, with every switch closed. _switch_problem() looks a node up here in
	place of a search of the circuit for every microgrid, so a check of many microgrids walks the circuit once

	:param G: the circuit graph, as made by _circuit_graph()
	:type G: networkx.DiGraph
	:param substations: the substation buses, as found by _substation_buses()
	:type substations: set
	:return: the nodes in the parts of the circuit that hold a substation
	:rtype: set
	'''
	circuit = G.to_undirected(as_view=True)
	fed_nodes = set()
	for substation in substations:
		if substation not in fed_nodes:
			fed_nodes |= nx.node_connected_component(circuit, substation)
	return fed_nodes


def _switch_problem(mg_name, mg, G, edges_by_name, substations, fed_nodes=None):
	'''
	:param mg_name: the name of the microgrid
	:type mg_name: str
	:param mg: the microgrid definition
	:type mg: dict or MappingProxyType
	:param G: the circuit graph, as made by _circuit_graph()
	:type G: networkx.DiGraph
	:param edges_by_name: the edge of each line and transformer keyed by its name, as made by _circuit_graph()
	:type edges_by_name: dict
	:param substations: the substation buses, as found by _substation_buses()
	:type substations: set
	:param fed_nodes: the nodes that _nodes_fed_by_substations() returns for G and the substations, which a check of several microgrids finds once
		and passes to each call. None finds them in this call
	:type fed_nodes: set or None
	:return: why the microgrid's switch can't island it, or '' if it can
	:rtype: str
	'''
	switch = _microgrid_switch(mg)
	if switch not in edges_by_name:
		return f'Microgrid "{mg_name}": the switch "{switch}" is not a closed, enabled line or transformer in the circuit.'
	# - Open only this microgrid's switch and see which of its loads can still reach a substation. The circuit and the circuit with the switch open
	#   are views of G, with nx.restricted_view() hiding the switch, so nothing is copied for a microgrid. The walk starts at the loads, so it covers
	#   only their part of the circuit, which is the island of the microgrid when the switch islands it
	circuit = G.to_undirected(as_view=True)
	end_a, end_b = edges_by_name[switch]
	opened = nx.restricted_view(circuit, [], [(end_a, end_b, switch)])
	parts = {}
	offline = set()
	still_connected = set()
	for load in mg.get('loads', []):
		node = ('load', load)
		if node not in circuit:
			offline.add(load)
			continue
		# - The part of each load with the switch open, found once for all the loads in it
		if node not in parts:
			part = nx.node_connected_component(opened, node)
			parts.update(dict.fromkeys(part, part))
		part = parts[node]
		if not substations.isdisjoint(part):
			still_connected.add(load)
			continue
		# An unrelated switch must not get credit for a meter already cut off by an open branch.
		# - A part without a substation was fed before the switch opened only when it holds one end of the switch and the other end still reaches a
		#   substation. With one end in the part, the switch is the only connection between the part and the rest of the circuit, and the part holds
		#   no substation. So the other end reaches a substation with the switch open exactly when it does with every switch closed, which fed_nodes
		#   holds
		if (end_a in part) == (end_b in part):
			offline.add(load)
			continue
		other_end = end_b if end_a in part else end_a
		if fed_nodes is None:
			fed_nodes = _nodes_fed_by_substations(G, substations)
		if other_end not in fed_nodes:
			offline.add(load)
	if offline:
		return (f'Microgrid "{mg_name}": {_name_list(offline)} must be connected to a substation before opening '
			f'switch "{switch}". Check for missing loads, disabled equipment or open terminals.')
	if still_connected:
		return (f'Microgrid "{mg_name}": opening switch "{switch}" leaves {_name_list(still_connected)} connected to the substation, so the microgrid '
			'can\'t island. Choose a switch upstream of all of its loads (loads on different branches need a switch above the bus where the branches '
			'meet), or put those loads in a different microgrid.')
	return ''


def _microgrid_switch(mg):
	'''
	Normalize a microgrid's switch the way microgridup_control.get_first_nodes_of_mgs() does: a list of switches becomes its last non-empty switch

	:param mg: one microgrid definition
	:type mg: dict or MappingProxyType
	:return: the name of the microgrid's switch
	:rtype: str
	'''
	switch = mg.get('switch')
	if isinstance(switch, (list, tuple)):
		switch = next((s for s in reversed(switch) if s), '')
	return switch


def _outage_islands(MICROGRIDS, G, edges_by_name):
	'''
	:param MICROGRIDS: the microgrid definitions keyed by microgrid name
	:type MICROGRIDS: dict or MappingProxyType
	:param G: the circuit graph, as made by _circuit_graph()
	:type G: networkx.DiGraph
	:param edges_by_name: the edge of each line and transformer keyed by its name, as made by _circuit_graph()
	:type edges_by_name: dict
	:return: the islands during an outage: the circuit, ignoring edge directions, with every microgrid's switch open
	:rtype: networkx.Graph
	'''
	islands = G.to_undirected()
	switches = {_microgrid_switch(mg) for mg in MICROGRIDS.values()}
	islands.remove_edges_from((*edges_by_name[s], s) for s in switches if s in edges_by_name)
	return islands

####################
# - Outage locations
####################

def raise_for_invalid_outage_locations(faulted_lines, omd):
	'''
	Require enabled lines that conduct before the outage. The controller closes
	each faulted line at restoration, which would energize a normally open tie.

	:param faulted_lines: the names in the user's Outage Location(s) input
	:type faulted_lines: list or tuple
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:rtype: None
	'''
	not_lines = _outage_locations_that_are_not_lines(faulted_lines, omd)
	if not_lines:
		raise ValueError(f'Outage location(s) {_name_list(not_lines)} are missing, disabled or open. '
			'Enter active line names separated by commas.')


def faulted_lines_in_graph(path_to_dss, faulted_lines):
	'''
	Return whether every faulted line is active in the DSS file. OpenDSS names aren't case-sensitive, so neither is the match

	:param path_to_dss: the path to circuit_plus_mgAll.dss, the circuit with all of the REopt-recommended generation objects added, in which the
		control simulation opens the outage locations
	:type path_to_dss: str
	:param faulted_lines: the names of the lines that the control simulation opens to start the outage (the user's Outage Location input)
	:type faulted_lines: tuple
	:return: True if every name in faulted_lines is the name of an active line in the circuit, else False
	:rtype: bool
	'''
	assert isinstance(path_to_dss, str)
	assert isinstance(faulted_lines, tuple)
	omd = dssConvert.dssToOmd(path_to_dss, '', write_out=False)
	return not _outage_locations_that_are_not_lines(faulted_lines, omd)


def get_suggested_outage_locations(path_to_dss):
	'''
	Return the lines that the GUI lists in its Outage Location(s) dropdown, which are the first line on each path out of the substation. An outage on
	one of them cuts everything behind it off from the grid, which is the outage that the microgrids are sized for. The search starts at the
	substation, passes through transformers and regulators, and stops at the first line on each path, so no line behind another line is returned

	:param path_to_dss: the path to the circuit file
	:type path_to_dss: str
	:return: the names of the suggested lines, sorted
	:rtype: list
	'''
	omd = dssConvert.dssToOmd(path_to_dss, '', write_out=False)
	omd = connected_omd(omd)
	G = _circuit_graph(omd)[0]
	# - Find the lines between each pair of buses, excluding transformers.
	lines_by_bus_pair = {}
	for ob in omd.values():
		if ob.get('object') == 'line' and 'from' in ob and 'to' in ob:
			bus_pair = frozenset((str(ob['from']).split('.')[0], str(ob['to']).split('.')[0]))
			lines_by_bus_pair.setdefault(bus_pair, []).append(ob.get('name'))
	# - Walk outward from the substation, ignoring edge directions because a line can be written from either end. A line is suggested and not
	#   crossed. Anything else (a transformer, a regulator, a load on its bus) is crossed
	connections = G.to_undirected()
	suggested_lines = set()
	visited = set(_substation_buses(omd, G))
	to_visit = list(visited)
	while to_visit:
		node = to_visit.pop()
		for neighbor in connections.neighbors(node):
			lines = lines_by_bus_pair.get(frozenset((node, neighbor)))
			if lines:
				suggested_lines.update(lines)
			elif neighbor not in visited:
				visited.add(neighbor)
				to_visit.append(neighbor)
	return sorted(suggested_lines)


def _outage_locations_that_are_not_lines(faulted_lines, omd):
	'''
	:param faulted_lines: the names in the user's Outage Location(s) input
	:type faulted_lines: list or tuple
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:return: the names that aren't active lines in the circuit. OpenDSS names aren't case-sensitive, so neither is the match
	:rtype: list
	'''
	line_names = {str(ob.get('name')).lower() for ob in connected_omd(omd).values() if ob.get('object') == 'line'}
	return [name for name in faulted_lines if str(name).lower() not in line_names]

######################################################################################################
# - The load CSV and the inputs that change it: the specific load growth and the additional load shape
######################################################################################################

def raise_for_invalid_loads_csv(load_csv_path, MICROGRIDS, circuit_loads=(), *, load_df=None):
	'''
	Check the hourly table against both the selected microgrids and the full circuit.

	:param circuit_loads: names of all the loads that need a profile in OpenDSS
	:param load_csv_path: the path to the load CSV
	:type load_csv_path: str
	:param MICROGRIDS: the microgrid definitions keyed by microgrid name
	:type MICROGRIDS: dict or MappingProxyType
	:rtype: None
	'''
	if load_df is None:
		load_df = read_meter_loads(load_csv_path)
	problems = []
	# - One year of hourly data: omf's microgridDesign model stops with "Loadshape CSV file is incorrect format" for any other number of rows, so
	#   every REopt run would fail
	if len(load_df) != 8760:
		problems.append(f'It must have exactly 8760 rows of hourly data after its heading row, but it has {len(load_df)}.')
	# pandas skips blank lines and renames empty and duplicate headings. Inspect
	# the same header before accepting those generated names as extra meters.
	with open(load_csv_path, encoding='utf-8-sig', newline='') as f:
		header = next(csv.reader(line for line in f if line.strip()), [])
	headings = [name.strip().casefold() for name in header]
	if len(set(headings)) != len(headings):
		problems.append('The load CSV headings must be unique, ignoring case.')
	# read_meter_loads removes the optional leading index only for a complete
	# 0- or 1-based sequence. A malformed one would otherwise add ~38 GWh.
	assigned = {str(name).casefold() for mg in MICROGRIDS.values() for name in mg.get('loads', [])}
	# DSS can keep two different loads that case-fold to the same meter
	# name. One CSV column cannot supply both independently.
	circuit_names = {}
	for name in circuit_loads:
		key = str(name).casefold()
		previous = circuit_names.setdefault(key, str(name))
		if previous.lower() != str(name).lower():
			problems.append(f'The meter names "{previous}" and "{name}" are ambiguous. Use distinct names in the circuit and CSV.')
	circuit = set(circuit_names)
	meters = headings[-len(load_df.columns):]
	if '' in meters:
		problems.append('Every meter needs a heading. Only a valid leading hour index may have an empty heading.')
	if (set(meters) & {'hour', 'timeseries'}) - circuit - assigned:
		problems.append('The hour index must be the first column and run from 0 to 8759 or 1 to 8760 in order, without gaps or duplicates.')
	for name, values in load_df.items():
		invalid = _invalid_measurements(values)
		if invalid.any():
			lines = _line_list(i + 2 for i in values.index[invalid])
			problems.append(f'Column "{name}" needs finite numeric values on {lines}.')
	# OpenDSS attaches profiles to loads outside the selected islands too.
	load_columns_lower = {str(c).casefold() for c in load_df.columns}
	missing_outside = sorted(circuit - assigned - load_columns_lower)
	if missing_outside:
		problems.append(f'Missing profiles for circuit loads outside the microgrids: {_name_list(missing_outside)}.')
	for mg_name, mg in MICROGRIDS.items():
		# Validate that the loads required by this microgrid exist in the CSV.
		missing = [load for load in mg.get('loads', []) if load and str(load).casefold() not in load_columns_lower]
		if missing:
			problems.append(f'Loads CSV is missing required columns for microgrid "{mg_name}". Missing load columns: {list(missing)}. '
				'The loads.csv header must contain load names that match the circuit (case-insensitive). '
				'Please upload a loads.csv that corresponds to the selected circuit.')
	_raise_problems('The load CSV can\'t be used:', problems)


def check_building_estimates(settings, meters):
	"""Only save editable assumptions for estimated meters. The CSV remains the solver input."""
	message = 'Check the saved building estimates. Reapply the estimates or choose a new load file.'
	if not isinstance(settings, (dict, MappingProxyType)) or set(settings) != {'year', 'city', 'buildings'}:
		raise ValueError(message)
	catalog = json.loads((Path(__file__).resolve().parent / 'static/load-profiles/catalog.json').read_text())
	if (type(settings['year']) is not int or not 1900 <= settings['year'] <= 2100
			or not isinstance(settings['city'], str) or settings['city'] not in catalog['cities']
			or not isinstance(settings['buildings'], (list, tuple)) or not settings['buildings']):
		raise ValueError(message)
	available = {name.casefold() for name in meters}
	types = {building['id'] for building in catalog['types']}
	for row in settings['buildings']:
		if (not isinstance(row, (dict, MappingProxyType)) or set(row) != {'name', 'kind', 'unit', 'size'}
				or not isinstance(row['name'], str) or row['name'].casefold() not in available
				or not isinstance(row['kind'], str) or row['kind'] not in types
				or row['unit'] not in ('area', 'peak', 'energy')
				or type(row['size']) not in (float, int) or not 0 < row['size'] < math.inf):
			raise ValueError(message)
		available.remove(row['name'].casefold())


def raise_for_invalid_load_growth(load_growth_specific, load_csv_path, global_percent=0, *, load_df=None):
	'''
	Require finite global and meter growth rates, and check that each named meter has a profile.

	:param load_growth_specific: the user's specific load growth, which maps meter names (columns of the load CSV) to percentages
	:type load_growth_specific: dict or MappingProxyType
	:param load_csv_path: the path to the load CSV
	:type load_csv_path: str
	:rtype: None
	'''
	if not _is_number(global_percent) or global_percent < -100:
		raise ValueError('Global Load Growth must be a finite percentage of at least -100.')
	if not isinstance(load_growth_specific, (dict, MappingProxyType)):
		raise ValueError('The "Specific Load Growth (JSON format)" must be a JSON object that maps meter names to percentages, like {"meter1": 10}.')
	load_columns = (read_meter_loads(load_csv_path) if load_df is None else load_df).columns
	problems = []
	unknown_meters = [meter for meter in load_growth_specific if meter not in load_columns]
	if len(unknown_meters) == 1:
		problems.append(f'The meter {_name_list(unknown_meters)} isn\'t a column of the load CSV. Meter names must match its heading row exactly.')
	elif unknown_meters:
		problems.append(f'The meters {_name_list(unknown_meters)} aren\'t columns of the load CSV. Meter names must match its heading row exactly.')
	not_numbers = [meter for meter, percent in load_growth_specific.items() if not _is_number(percent)]
	if len(not_numbers) == 1:
		problems.append(f'The percentage for {_name_list(not_numbers)} isn\'t a number.')
	elif not_numbers:
		problems.append(f'The percentages for {_name_list(not_numbers)} aren\'t numbers.')
	# - Growth of -100% makes a load 0, and anything lower makes it negative
	too_low = [meter for meter, percent in load_growth_specific.items() if meter not in not_numbers and percent < -100]
	if len(too_low) == 1:
		problems.append(f'The percentage for {_name_list(too_low)} is below -100, which would make its load negative.')
	elif too_low:
		problems.append(f'The percentages for {_name_list(too_low)} are below -100, which would make their loads negative.')
	_raise_problems('The "Specific Load Growth (JSON format)" can\'t be used:', problems)


def raise_for_invalid_additional_loadshape(loadshape_csv_path, meter, load_csv_path, *, load_df=None):
	'''
	Check that the additional profile has one finite value per hour and names an existing meter.

	:param loadshape_csv_path: the path to the additional load shape CSV
	:type loadshape_csv_path: str
	:param meter: the column of the load CSV that the load shape is added to
	:type meter: str
	:param load_csv_path: the path to the load CSV
	:type load_csv_path: str
	:rtype: None
	'''
	if load_df is None:
		load_df = read_meter_loads(load_csv_path)
	problems = []
	if not meter:
		problems.append('No meter was chosen for it in "Meter for Additional Loadshape".')
	elif meter not in load_df.columns:
		problems.append(f'Its meter "{meter}" isn\'t a column of the load CSV.')
	try:
		loadshape_df = read_load_csv(loadshape_csv_path, header=None)
	except Exception as e:
		problems.append(f'It can\'t be read as a CSV file ({e}).')
	else:
		if len(loadshape_df.columns) != 1:
			problems.append(f'It must have exactly one column, but it has {len(loadshape_df.columns)}.')
		if len(loadshape_df) != len(load_df):
			problems.append(f'It must have {len(load_df)} rows, one for each row of the load CSV, but it has {len(loadshape_df)}.')
		# - The file has no heading row, so its first row is line 1
		not_numbers = _invalid_measurements(loadshape_df.iloc[:, 0])
		if not_numbers.any():
			lines = _line_list(i + 1 for i in loadshape_df.index[not_numbers])
			verb = 'needs a finite number' if not_numbers.sum() == 1 else 'need finite numbers'
			heading_hint = ' It must not have a heading row.' if not_numbers.iloc[0] else ''
			problems.append(f'{lines[0].upper()}{lines[1:]} of its first column {verb}.{heading_hint}')
	_raise_problems('The "Additional Loadshape (.csv)" can\'t be used:', problems)


def _invalid_measurements(values):
	'''Report missing, nonnumeric and infinite readings, including a column of Boolean values.'''
	if pd.api.types.is_bool_dtype(values):
		return pd.Series(True, index=values.index)
	return ~np.isfinite(pd.to_numeric(values, errors='coerce'))


def _active_meters(omd):
	"""Include loads outside all islands, but respect the final state of each load terminal."""
	return {ob['name'].casefold() for ob in connected_omd(omd).values() if ob.get('object') == 'load'}


def read_project_loads():
	"""Use the modeled loads for the hosting search and the full-site electricity bill."""
	# New runs keep the original separately. apply_load_growth has already
	# removed its optional index, even if a real meter now looks like one.
	loads = pd.read_csv('loads.csv') if Path('loads_original.csv').is_file() else read_meter_loads('loads.csv')
	if Path('circuit.dss').is_file():
		# A wizard project can use only a subset of the uploaded columns.
		# Keep the originals intact so the user can add other loads later.
		omd = dssConvert.dssToOmd('circuit.dss', '', RADIUS=0, write_out=False)
		active = _active_meters(omd)
		loads = loads.loc[:, loads.columns.str.casefold().isin(active)]
	return loads


def read_load_csv(path, header='infer'):
	"""Reject binary corruption and blank readings that pandas would silently skip."""
	with open(path, 'rb') as stream:
		seen_header = header is None
		blank = None
		for number, line in enumerate(stream, start=1):
			if b'\x00' in line:
				raise ValueError(f'Unexpected NUL byte on line {number}. Export the readings as a UTF-8 CSV.')
			if not line.removeprefix(b'\xef\xbb\xbf').strip():
				if seen_header and blank is None:
					blank = number
			elif blank is not None:
				raise ValueError(f'Blank reading on line {blank}. Each hour needs a value.')
			else:
				seen_header = True
		stream.seek(0)
		return pd.read_csv(stream, header=header)


def read_meter_loads(load_csv_path):
	'''Return kW columns only. A leading hour index must match the entire sequence, not just its sum.'''
	try:
		load_df = read_load_csv(load_csv_path)
	except Exception as e:
		raise ValueError(f"The load CSV can't be read as a CSV file: {e}") from e
	if not isinstance(load_df.index, pd.RangeIndex):
		raise ValueError('The load CSV has more fields than headings. Check the heading row.')
	if len(load_df) > 1 and len(load_df.columns) > 1:
		first = load_df.iloc[:, 0].to_numpy()
		if first[0] in (0, 1) and np.array_equal(first, np.arange(len(first)) + first[0]):
			return load_df.iloc[:, 1:]
	return load_df


#####################################################################################
# - The historical outages CSV, which the resilience step reads at the end of the run
#####################################################################################

def _outage_times(values):
	"""Parse a historical column without substituting today's date for an event."""
	clock = r'\d{1,2}:\d{1,2}(?::\d{1,2}(?:\.\d+)?)?\s*(?:am|pm)?\s*(?:[a-z]+|[+-]\d{2}(?::?\d{2})?)?'
	unanchored = values.str.fullmatch(f'now|today|{clock}', case=False)
	if unanchored.any():
		raise ValueError(f'Include a calendar date on {_outage_line_list(values, unanchored)}')
	# Pandas can drop zone abbreviations or interpret them in the server's
	# own time zone. This silently changes elapsed minutes across DST.
	zones = values.str.extract(r'\d:\d{1,2}(?:\.\d+)?\s*([A-Za-z]{2,})$', expand=False).str.upper()
	ambiguous = zones.notna() & ~zones.isin(['AM', 'PM', 'UTC', 'GMT'])
	if ambiguous.any():
		raise ValueError(f'Use UTC or a numeric time zone offset on {_outage_line_list(values, ambiguous)}.')
	values = values.str.replace(r'(?i)\s*GMT$', ' UTC', regex=True)
	try:
		return pd.to_datetime(values)
	except ValueError:
		# Pandas can infer a single precision from the first row and reject
		# a later ISO timestamp with seconds. Keep other date conventions strict.
		if not values.str.fullmatch(r'\d{4}(?:-\d{1,2}-\d{1,2}|\d{4})(?:[Tt ].*)?').all():
			raise
		return pd.to_datetime(values, format='ISO8601')


def raise_for_invalid_outages_csv(outages_csv_path):
	'''
	Raise a ValueError if the outages CSV would crash the resilience step or make its statistics meaningless: a date that pandas can't read or a
	duration that isn't a number crashes it, and a missing, negative or backwards outage makes its statistics meaningless

	:param outages_csv_path: the path to the outages CSV
	:type outages_csv_path: str
	:rtype: None
	'''
	outages = _read_outages_csv(outages_csv_path)
	problems = []
	times = {}
	for column in ('Start', 'Finish'):
		try:
			times[column] = _outage_times(outages[column])
		except (ValueError, TypeError) as e:
			problems.append(f'The "{column}" column has a value that isn\'t a date and time ({e}).')
			continue
		if not pd.api.types.is_datetime64_any_dtype(times[column]):
			problems.append(f'The "{column}" column mixes time zones. Use a consistent time zone or convert to UTC.')
			del times[column]
			continue
		if times[column].isna().any():
			problems.append(f'The "{column}" column is empty on {_outage_line_list(outages, times[column].isna())}.')
	duration = outages['Duration_min']
	invalid = ~duration.map(math.isfinite)
	if invalid.any():
		problems.append(f'The "Duration_min" column is empty or not a finite number on {_outage_line_list(outages, invalid)}.')
	if (duration < 0).any():
		problems.append(f'The "Duration_min" column is negative on {_outage_line_list(outages, duration < 0)}.')
	if len(times) == 2:
		if (times['Start'].dt.tz is None) != (times['Finish'].dt.tz is None):
			problems.append('Use time zones for both "Start" and "Finish" or neither.')
		elif (times['Finish'] < times['Start']).any():
			problems.append(f'The outage finishes before it starts on {_outage_line_list(outages, times["Finish"] < times["Start"])}.')
	_raise_problems('The outages CSV can\'t be used:', problems)


def _outage_branches(omd):
	"""Keep each branch's class and endpoints, including any remaining transformer path."""
	branches = _effective_connections(omd)
	branches.update(connected_omd(omd))
	return {(ob['object'], str(ob['name']).strip().casefold()): (str(ob['from']).split('.')[0], str(ob['to']).split('.')[0])
		for ob in branches.values() if 'from' in ob and 'to' in ob and 'object' in ob and 'name' in ob}


def _outage_load_aliases(omd):
	"""Resolve bare and qualified load names, keeping literal circuit names first."""
	names = {str(ob['name']).strip().casefold() for ob in omd.values() if ob.get('object') == 'load'}
	aliases = {f'load.{name}': name for name in names}
	aliases.update({name: name for name in names})
	return aliases


def _outage_component_aliases(branches):
	"""A line and transformer may have the same name on opposite sides of a switch."""
	aliases = {f'{kind}.{name}': (kind, name) for kind, name in branches}
	aliases.update({name: name for _, name in branches})
	return aliases


def _unique_outage_meters(names, aliases):
	"""Count a meter once per event, preserving its first spelling."""
	meters = {}
	for name in names.split():
		key = name.casefold()
		meters.setdefault(aliases.get(key, key), name)
	return ' '.join(meters.values())


def _replay_minutes(outages):
	"""Use elapsed minutes, preserving the CSV generator's subsecond precision on matching rows."""
	seconds = (outages['Finish'] - outages['Start']).dt.total_seconds()
	# _random_outage truncates timestamps to seconds and writes fractional minutes.
	return (seconds / 60).where((seconds - outages['Duration_min'] * 60).abs() >= 1, outages['Duration_min'])


def get_outages_csv_warnings(outages_csv_path, omd):
	'''
	Warn about parts of the outages CSV that don't crash the resilience step but skew its results: durations that don't match their start and
	finish times, and names that aren't in the circuit. Call raise_for_invalid_outages_csv() first

	:param outages_csv_path: the path to the outages CSV
	:type outages_csv_path: str
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:return: warning messages for the user
	:rtype: list
	'''
	outages = _read_outages_csv(outages_csv_path)
	warnings = []
	load_names = _outage_load_aliases(omd)
	duplicates = outages['Meters Affected'].map(lambda names: len(names.split()) != len(_unique_outage_meters(names, load_names).split()))
	if duplicates.any():
		warnings.append(f'Outages CSV: repeated meter names on {_outage_line_list(outages, duplicates)} count once per outage.')
	for column in ('Start', 'Finish'):
		outages[column] = _outage_times(outages[column])
	mismatched = _replay_minutes(outages) != outages['Duration_min']
	if mismatched.any():
		warnings.append(f'Outages CSV: "Duration_min" differs from "Start" to "Finish" by at least one second on '
			f'{_outage_line_list(outages, mismatched)}. Both scenarios use elapsed time on those rows. '
			'The history shows the supplied and replay durations side by side.')
	# - Names that aren't in the circuit
	unknown_meters = {meter for meters in outages['Meters Affected'] for meter in meters.split() if meter.casefold() not in load_names}
	if unknown_meters:
		warnings.append(f'Outages CSV: the "Meters Affected" column names {_name_list(unknown_meters)}, which are missing from the circuit. '
			'The history lists these meters but both scenarios exclude them from counts, outage minutes and reliability indices. '
			'Match circuit load names and separate them with spaces.')
	branches = _outage_branches(omd)
	component_names = _outage_component_aliases(branches)
	from collections import Counter
	counts = Counter(name for _, name in branches)
	ambiguous = {name for name in outages['ComponentAff'] if counts[name.casefold()] > 1}
	if ambiguous:
		warnings.append(f'Outages CSV: multiple branches share these names in "ComponentAff": {_name_list(ambiguous)}. '
			'Specify the class, e.g. Line.001 or Transformer.001. A bare name is treated as internal if any match is internal.')
	unknown_components = {name or '(blank)' for name in outages['ComponentAff'] if name.casefold() not in component_names}
	if unknown_components:
		warnings.append(f'Outages CSV: the "ComponentAff" column names {_name_list(unknown_components)}, which aren\'t branches in the '
			'circuit. These outages receive no backup credit. Check the component names.')
	return warnings


def _read_outages_csv(outages_csv_path):
	"""Read required columns by name without silently changing meter IDs or event counts."""
	required = ['ComponentAff', 'Start', 'Finish', 'Duration_min', 'Meters Affected']
	# Pandas renames duplicate headings and pads short rows. Inspect raw records
	# so an omitted field cannot become an explicit outage with zero meters.
	# Python 3.10's csv reader rejects NULs before returning a record.
	# Inspect physical lines first so every runtime identifies the bad line.
	def checked_lines(stream):
		for number, line in enumerate(stream, start=1):
			if '\x00' in line:
				raise ValueError(f'The outages CSV has a null byte on line {number}.')
			yield line

	records = []
	lines = []
	try:
		with open(outages_csv_path, encoding='utf-8-sig', newline='') as stream:
			reader = csv.reader(checked_lines(stream), strict=True)
			rows = (row for row in reader if len(row) > 1 or (row and row[0].strip()))
			header = [name.strip() for name in next(rows, [])]
			missing = [name for name in required if name not in header]
			if missing:
				noun = 'column' if len(missing) == 1 else 'columns'
				raise ValueError(f'The outages CSV lacks the {noun} {_name_list(missing)}. Its header must be: {",".join(required)}')
			duplicates = [name for name in required if header.count(name) > 1]
			if duplicates:
				raise ValueError(f'The outages CSV has duplicate headings for {_name_list(duplicates)}.')
			positions = [header.index(name) for name in required]
			for row in rows:
				if len(row) > len(header):
					raise ValueError(f'The outages CSV has more fields than its header on line {reader.line_num}. Separate meter names with spaces.')
				if len(row) <= max(positions):
					absent = [name for name in required if name not in header[:len(row)]]
					raise ValueError(f'The outages CSV is incomplete on line {reader.line_num}. Missing {_name_list(absent)}.')
				# Keep numeric IDs, literal "NA" and compact dates as text.
				records.append([row[i].strip() for i in positions])
				lines.append(reader.line_num)
	except (OSError, csv.Error, UnicodeError) as e:
		raise ValueError(f'The outages CSV can\'t be read as a CSV file: {e}') from e
	if not records:
		raise ValueError('The outages CSV has a header but no outages.')
	# Blank lines are skipped, so index each row by its line. _outage_line_list() counts the header as line 1.
	outages = pd.DataFrame(records, columns=required, index=[line - 2 for line in lines])
	outages['Duration_min'] = pd.to_numeric(outages['Duration_min'], errors='coerce')
	return outages


def _outage_line_list(outages, mask):
	'''
	:param outages: the outages, as read by _read_outages_csv()
	:type outages: DataFrame
	:param mask: which rows to name
	:type mask: Series
	:return: the rows as lines of the file, like "lines 2, 3". The header is line 1, so the first outage is line 2
	:rtype: str
	'''
	return _line_list(i + 2 for i in outages.index[mask])

######################################################################################
# - Electricity rates. A custom URDB rate is checked the way urdb.jl in REopt reads it
######################################################################################

def raise_for_invalid_urdb_response(urdb_response_text):
	'''
	Raise a ValueError if the user's pasted custom URDB rate is not a rate that REopt can use: not a JSON object, missing a key that REopt requires,
	or a structure that crashes REopt, makes it ignore part of the rate, or bills nothing. The ValueError handler at the top of microgridup_gui.py
	turns it into the JSON 400 response that the submit alert shows

	:param urdb_response_text: the user's pasted JSON, or blank text for no custom rate
	:type urdb_response_text: str
	:rtype: None
	'''
	# - An empty textarea means "no custom rate". It is the default (the blended energy and demand rates are used), so it must not be parsed as JSON
	if urdb_response_text.strip() == '':
		return
	try:
		urdb_response = json.loads(urdb_response_text)
	except json.JSONDecodeError as e:
		raise ValueError(f'The "Custom URDB Rate (JSON format)" is not valid JSON: {e}')
	# - Only a JSON object can be a rate. Without this check, a pasted list or number would crash the key check below
	if not isinstance(urdb_response, dict):
		raise ValueError('The "Custom URDB Rate (JSON format)" must be a JSON object (the rate itself, not a list)')
	# urdb.jl in REopt requires these three keys
	required_keys = ('energyratestructure', 'energyweekdayschedule', 'energyweekendschedule')
	missing_keys = ', '.join([k for k in required_keys if k not in urdb_response])
	if missing_keys != '':
		raise ValueError(f'The "Custom URDB Rate (JSON format)" lacks required key(s): {missing_keys}')
	# - Check the rest of the rate the way urdb.jl reads it
	errors, _ = _check_urdb_rate(urdb_response)
	_raise_problems('The "Custom URDB Rate (JSON format)" can\'t be used:', errors)


def raise_for_invalid_rates(REOPT_INPUTS, MICROGRIDS):
	'''
	Raise a ValueError if the electricity rate of a REopt run can't be used. A custom URDB rate gets the checks in raise_for_invalid_urdb_response(). Energy
	and demand costs that are both 0 make the bill without a microgrid $0, and omf's microgridDesign model divides by that bill. Each microgrid that
	overrides the project's rate is checked too

	:param REOPT_INPUTS: the project's REopt inputs
	:type REOPT_INPUTS: dict or MappingProxyType
	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, with each microgrid's REopt overrides under
		["parameter_overrides"]["reopt_inputs"]
	:type MICROGRIDS: dict or MappingProxyType
	:rtype: None
	'''
	problems = []
	for label, inputs in _rate_inputs_by_run(REOPT_INPUTS, MICROGRIDS):
		if not math.isfinite(_input_number(inputs.get('wholesaleCost', 0))):
			problems.append(f'{label}: the Exported Power Cost ($/kWh) must be a finite number.')
		rate_text = _custom_rate_text(inputs)
		# - A custom rate replaces the energy and demand costs
		if rate_text.strip() != '':
			try:
				raise_for_invalid_urdb_response(rate_text)
			except ValueError as e:
				problems.append(f'{label}: {e}')
			continue
		energy_cost = _input_number(inputs.get('energyCost'))
		demand_cost = _input_number(inputs.get('demandCost'))
		if not (math.isfinite(energy_cost) and math.isfinite(demand_cost)):
			problems.append(f'{label}: the Energy Cost ($/kWh) and Demand Cost ($/kW) must be finite numbers.')
			continue
		if energy_cost == 0 and demand_cost == 0:
			problems.append(f'{label}: the Energy Cost ($/kWh) and Demand Cost ($/kW) are both 0, so the bill without a microgrid is $0, and omf\'s '
				'microgridDesign model divides by that bill. Enter a cost, or a custom URDB rate.')
	if problems:
		msg = '\n'.join(problems)
		print(msg)
		raise ValueError(msg)


def get_rate_warnings(REOPT_INPUTS, MICROGRIDS):
	'''
	Warn about parts of each custom URDB rate that REopt simplifies or that are probably mistakes. Call raise_for_invalid_rates() first

	:param REOPT_INPUTS: the project's REopt inputs
	:type REOPT_INPUTS: dict or MappingProxyType
	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, with each microgrid's REopt overrides under
		["parameter_overrides"]["reopt_inputs"]
	:type MICROGRIDS: dict or MappingProxyType
	:return: warning messages for the user
	:rtype: list
	'''
	warnings = []
	for label, inputs in _rate_inputs_by_run(REOPT_INPUTS, MICROGRIDS):
		rate_text = _custom_rate_text(inputs)
		if rate_text.strip() != '':
			warnings.extend(f'{label}: {warning}' for warning in _check_urdb_rate(json.loads(rate_text))[1])
	return warnings


def _check_urdb_rate(urdb_response):
	'''
	Check a custom URDB rate the way urdb.jl in REopt reads it

	:param urdb_response: the parsed rate, which already has the three keys that REopt requires
	:type urdb_response: dict
	:return: the errors (what would crash REopt, make it ignore part of the rate, or make the bill $0) and the warnings (what REopt simplifies or
		what is probably a mistake)
	:rtype: tuple
	'''
	energy_errors, (energy, energy_weekday, energy_weekend) = _energy_rate_errors(urdb_response)
	tou_errors, tou_demand = _tou_demand_rate_errors(urdb_response)
	flat_errors, flat_demand = _flat_demand_rate_errors(urdb_response)
	charge_errors, fixed_charge, min_charge = _fixed_charge_errors(urdb_response)
	errors = energy_errors + tou_errors + flat_errors + charge_errors + _lookback_errors(urdb_response)
	# REopt prices the peak in kW even when the URDB record says kVA.
	for structure, unit in [('flatdemandstructure', 'flatdemandunit'), ('demandratestructure', 'demandrateunit')]:
		if structure in urdb_response and urdb_response.get(unit, 'kW') != 'kW':
			errors.append(f'"{unit}" must be "kW". REopt cannot price demand in {json.dumps(urdb_response[unit])}.')
	if errors:
		return errors, []
	# - The rest needs a rate that REopt can read: what it bills for every tier of the periods that the schedules use
	billed = _billed_rates('energyratestructure', energy, {period for month in energy_weekday + energy_weekend for period in month})
	if tou_demand:
		structure, weekday, weekend = tou_demand
		billed += _billed_rates('demandratestructure', structure, {period for month in weekday + weekend for period in month})
	if flat_demand:
		structure, months = flat_demand
		billed += _billed_rates('flatdemandstructure', structure, set(months))
	# - A rate that charges nothing makes the bill without a microgrid $0, and omf's microgridDesign model divides by that bill
	if not any(rate > 0 for _, rate in billed) and fixed_charge <= 0 and min_charge <= 0:
		return ['The rate charges nothing (every rate and fixed charge is 0), so the bill without a microgrid is $0, and omf\'s microgridDesign '
			'model divides by that bill.'], []
	warnings = []
	negative = [where for where, rate in billed if rate < 0]
	if negative:
		warnings.append(f'Some rates are below 0 ({", ".join(negative[:4])}{" and more" if len(negative) > 4 else ""}), so REopt is paid to buy that '
			'energy or demand.')
	return [], warnings + _tier_limit_warnings(energy, energy_weekday, energy_weekend)


def _energy_rate_errors(urdb_response):
	'''
	Check the energy charges, which every rate has: the structure, the unit of each tier, and the weekday and weekend schedules

	:param urdb_response: the parsed rate
	:type urdb_response: dict
	:return: the errors, and the structure and the weekday and weekend schedules (each None if it has errors)
	:rtype: tuple
	'''
	errors, structure = _rate_structure_errors(urdb_response, 'energyratestructure')
	for p, period in enumerate(structure or []):
		for t, tier in enumerate(period):
			if 'unit' in tier and str(tier['unit']) != 'kWh':
				errors.append(f'"energyratestructure" period {p} tier {t + 1}: "unit" is {json.dumps(tier["unit"])}, but REopt only reads energy rates in '
					'"kWh".')
	n_periods = len(structure) if structure else None
	weekday_errors, weekday = _rate_schedule_errors(urdb_response, 'energyweekdayschedule', n_periods)
	weekend_errors, weekend = _rate_schedule_errors(urdb_response, 'energyweekendschedule', n_periods)
	return errors + weekday_errors + weekend_errors, (structure, weekday, weekend)


def _tou_demand_rate_errors(urdb_response):
	'''
	Check the time-of-use demand charges, which are optional. Their structure needs its own weekday and weekend schedules

	:param urdb_response: the parsed rate
	:type urdb_response: dict
	:return: the errors, and the structure and the weekday and weekend schedules (each None if it has errors), or None if the rate has no
		time-of-use demand charges
	:rtype: tuple
	'''
	if 'demandratestructure' not in urdb_response:
		return [], None
	errors, structure = _rate_structure_errors(urdb_response, 'demandratestructure')
	n_periods = len(structure) if structure else None
	weekday_errors, weekday = _rate_schedule_errors(urdb_response, 'demandweekdayschedule', n_periods)
	weekend_errors, weekend = _rate_schedule_errors(urdb_response, 'demandweekendschedule', n_periods)
	return errors + weekday_errors + weekend_errors, (structure, weekday, weekend)


def _flat_demand_rate_errors(urdb_response):
	'''
	Check the flat (monthly) demand charges, which are optional. Their structure needs "flatdemandmonths", the structure's period for each month

	:param urdb_response: the parsed rate
	:type urdb_response: dict
	:return: the errors, and the structure and the period of each month (each None if it has errors), or None if the rate has no flat demand
		charges
	:rtype: tuple
	'''
	if 'flatdemandstructure' not in urdb_response:
		return [], None
	errors, structure = _rate_structure_errors(urdb_response, 'flatdemandstructure')
	months = urdb_response.get('flatdemandmonths')
	if not (isinstance(months, list) and len(months) == 12):
		return errors + ['"flatdemandmonths" must list the "flatdemandstructure" period of each of the 12 months.'], (structure, None)
	if not structure:
		return errors, (structure, None)
	if any(not (_is_number(value) and float(value).is_integer() and 0 <= value < len(structure)) for value in months):
		return errors + [f'"flatdemandmonths" must hold period numbers from 0 to {len(structure) - 1}.'], (structure, None)
	return errors, (structure, [int(value) for value in months])


def _rate_structure_errors(urdb_response, key):
	'''
	Check a rate structure: a list of periods, where each period is a list of tiers and each tier is an object like {"rate": 0.1, "max": 500}. REopt
	bills "rate" plus "adj", and a tier without "max" has no limit

	:param urdb_response: the parsed rate
	:type urdb_response: dict
	:param key: the structure's key, e.g. "energyratestructure"
	:type key: str
	:return: the errors, and the structure if it has none (else None)
	:rtype: tuple
	'''
	structure = urdb_response[key]
	if not (isinstance(structure, list) and len(structure) > 0
		and all(isinstance(period, list) and len(period) > 0 and all(isinstance(tier, dict) for tier in period) for period in structure)):
		return [f'"{key}" must be a list of periods, where each period is a list of one or more tiers like {{"rate": 0.1}}.'], None
	errors = []
	for p, period in enumerate(structure):
		for t, tier in enumerate(period):
			where = f'"{key}" period {p} tier {t + 1}'
			for field in ('rate', 'adj', 'max', 'sell'):
				if field in tier and not _is_number(tier[field]):
					errors.append(f'{where}: "{field}" must be a number, not {json.dumps(tier[field])}.')
			# - The El Paso rate had {"rate": 0.15066, "max": 0} then {"rate": 0}, so REopt billed all of it at $0
			if _is_number(tier.get('max')) and tier['max'] <= 0:
				errors.append(f'{where}: "max" is {tier["max"]}, so nothing can be billed in this tier. A tier\'s "max" must be above 0, and a '
					'period\'s last tier doesn\'t need one.')
	return errors, (None if errors else structure)


def _rate_schedule_errors(urdb_response, key, n_periods):
	'''
	Check a schedule: 12 months of 24 hours, where each hour holds the number of a period in its structure, counting from 0

	:param urdb_response: the parsed rate
	:type urdb_response: dict
	:param key: the schedule's key, e.g. "energyweekdayschedule"
	:type key: str
	:param n_periods: the number of periods in the schedule's structure, or None if the structure has errors (then only the shape is checked)
	:type n_periods: int or None
	:return: the errors, and the schedule as whole numbers if it has none and n_periods is known (else None)
	:rtype: tuple
	'''
	if key not in urdb_response:
		return [f'"{key}" is missing. It must have 12 months of 24 hours each.'], None
	schedule = urdb_response[key]
	if not (isinstance(schedule, list) and len(schedule) == 12 and all(isinstance(month, list) and len(month) == 24 for month in schedule)):
		return [f'"{key}" must have 12 months of 24 hours each.'], None
	if n_periods is None:
		return [], None
	bad_values = sorted({json.dumps(value) for month in schedule for value in month
		if not (_is_number(value) and float(value).is_integer() and 0 <= value < n_periods)})
	if bad_values:
		return [f'"{key}" uses the period(s) {", ".join(bad_values[:8])}, but its periods are numbered 0 to {n_periods - 1}.'], None
	return [], [[int(value) for value in month] for month in schedule]


def _fixed_charge_errors(urdb_response):
	'''
	Check the fixed and minimum charges. REopt ignores "fixedchargefirstmeter" and "mincharge" without one of their units

	:param urdb_response: the parsed rate
	:type urdb_response: dict
	:return: the errors, the fixed charge, and the minimum charge
	:rtype: tuple
	'''
	errors = []
	for key in ('fixedmonthlycharge', 'fixedchargefirstmeter', 'mincharge'):
		if key in urdb_response and not _is_number(urdb_response[key]):
			errors.append(f'"{key}" must be a number, not {json.dumps(urdb_response[key])}.')
	units = ('$/month', '$/day', '$/year')
	fixed_charge = urdb_response.get('fixedmonthlycharge', 0)
	if fixed_charge == 0 and _is_number(urdb_response.get('fixedchargefirstmeter')) and urdb_response['fixedchargefirstmeter'] != 0:
		if urdb_response.get('fixedchargeunits') in units:
			fixed_charge = urdb_response['fixedchargefirstmeter']
		else:
			errors.append('"fixedchargeunits" must be "$/month", "$/day" or "$/year", or REopt ignores "fixedchargefirstmeter".')
	min_charge = 0
	if _is_number(urdb_response.get('mincharge')) and urdb_response['mincharge'] != 0:
		if urdb_response.get('minchargeunits') in units:
			min_charge = urdb_response['mincharge']
		else:
			errors.append('"minchargeunits" must be "$/month", "$/day" or "$/year", or REopt ignores "mincharge".')
	return errors, fixed_charge, min_charge


def _lookback_errors(urdb_response):
	'''
	Check the demand lookback. REopt stops on a rate with both kinds of lookback

	:param urdb_response: the parsed rate
	:type urdb_response: dict
	:return: the errors
	:rtype: list
	'''
	errors = []
	for key in ('lookbackpercent', 'lookbackrange'):
		if key in urdb_response and not _is_number(urdb_response[key]):
			errors.append(f'"{key}" must be a number, not {json.dumps(urdb_response[key])}.')
	percent = urdb_response.get('lookbackpercent', 0)
	if _is_number(percent) and not 0 <= percent <= 1:
		errors.append('"lookbackpercent" must be a fraction from 0 to 1, e.g. 0.75 for 75%.')
	months = urdb_response.get('lookbackmonths', [])
	if not isinstance(months, list) or len(months) not in (0, 12) or any(m not in (0, 1) for m in months):
		errors.append('"lookbackmonths" must be empty or contain 12 binary flags, one per month.')
	lookback_range = urdb_response.get('lookbackrange', 0)
	if _is_number(lookback_range) and (lookback_range < 0 or not float(lookback_range).is_integer()):
		errors.append('"lookbackrange" must be a nonnegative whole number of months.')
	elif _is_number(lookback_range) and lookback_range != 0 and isinstance(months, list) and len(months) == 12:
		errors.append('The rate has both "lookbackrange" and 12 "lookbackmonths", which stops REopt. Use only one of them.')
	return errors


def _billed_rates(key, structure, periods):
	'''
	:param key: the structure's key, e.g. "energyratestructure"
	:type key: str
	:param structure: the rate structure, as checked by _rate_structure_errors()
	:type structure: list
	:param periods: the numbers of the periods that a schedule uses
	:type periods: set
	:return: where each tier of those periods is, like '"energyratestructure" period 1 tier 2', and what REopt bills for it: "rate" plus "adj"
	:rtype: list
	'''
	return [(f'"{key}" period {p} tier {t + 1}', tier.get('rate', 0) + tier.get('adj', 0)) for p in sorted(periods) for t, tier in enumerate(structure[p])]


def _tier_limit_warnings(energy, energy_weekday, energy_weekend):
	'''
	Warn when a month's periods have different energy tier limits. REopt takes each month's tier limits from the period of its first weekday hour and
	uses them for the whole month, and it gives a period with fewer tiers copies of its last tier

	:param energy: the energy rate structure, as checked by _rate_structure_errors()
	:type energy: list
	:param energy_weekday: the energy weekday schedule, as checked by _rate_schedule_errors()
	:type energy_weekday: list
	:param energy_weekend: the energy weekend schedule, as checked by _rate_schedule_errors()
	:type energy_weekend: list
	:return: warning messages for the user
	:rtype: list
	'''
	n_tiers = max(len(period) for period in energy)
	if n_tiers == 1:
		return []
	tier_limits = [[tier.get('max') for tier in period + [period[-1]] * (n_tiers - len(period))] for period in energy]
	month_names = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
	months = [month_names[m] for m in range(12)
		if any(tier_limits[p] != tier_limits[energy_weekday[m][0]] for p in set(energy_weekday[m]) | set(energy_weekend[m]))]
	if not months:
		return []
	return [f'REopt uses the energy tier limits ("max") of each month\'s first weekday hour for the whole month, so the different limits of other '
		f'periods in {", ".join(months)} are ignored.']


def _rate_inputs_by_run(REOPT_INPUTS, MICROGRIDS):
	'''
	:param REOPT_INPUTS: the project's REopt inputs
	:type REOPT_INPUTS: dict or MappingProxyType
	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, with each microgrid's REopt overrides under
		["parameter_overrides"]["reopt_inputs"]
	:type MICROGRIDS: dict or MappingProxyType
	:return: a label and the REopt inputs for the project's rate, which the whole-circuit run and every microgrid without its own rate use, and for
		each microgrid that overrides the rate
	:rtype: list
	'''
	rate_keys = ('urdbResponse', 'energyCost', 'demandCost', 'wholesaleCost')
	runs = [('The project\'s rate', dict(REOPT_INPUTS))]
	for mg_name, mg in MICROGRIDS.items():
		overrides = mg.get('parameter_overrides', {}).get('reopt_inputs', {})
		if any(key in overrides for key in rate_keys):
			runs.append((f'Microgrid "{mg_name}"\'s rate', {**REOPT_INPUTS, **overrides}))
	return runs


def _custom_rate_text(inputs):
	'''
	:param inputs: the REopt inputs of one run
	:type inputs: dict
	:return: the run's custom URDB rate as JSON text, or '' if it has none
	:rtype: str
	'''
	rate = inputs.get('urdbResponse')
	if rate is None:
		return ''
	# Python callers may pass a parsed rate. After get_immutable_dict its
	# nested tier objects are mapping proxies, not JSON-serializable dicts.
	return rate if isinstance(rate, str) else json.dumps(rate, default=dict)


#########################################################################################################################################################
# - Whole-run checks: what the GUI's Run checks before it starts microgridup.main(), and what main() checks and warns about for callers that skip the GUI
#########################################################################################################################################################

def interconnection_steps(value):
	"""Preserve whole hours when converting project or form values."""
	steps = _input_number(value)
	if not steps.is_integer() or steps < 1:
		raise ValueError('Interconnection analysis needs a positive whole number of hourly time steps.')
	return int(steps)


def raise_for_inputs_outside_page_limits(data):
	'''
	Raise a ValueError if a run that the GUI posts has a number that the page of the GUI refuses, so that a hand-made request cannot start a run
	that the page would not. The page takes 1 to 480 hourly time steps for the interconnection analysis, and 30 to 86,400 seconds for the REopt time
	limit of the project and of each microgrid (projectInputs.js). A run of microgridup.main() from Python is not bound by the page and gets only
	the checks of raise_for_invalid_run_inputs()

	:param data: the run's inputs, with QSTS_STEPS, REOPT_INPUTS and MICROGRIDS with their parameter overrides attached
	:type data: dict or MappingProxyType
	:rtype: None
	'''
	problems = []
	steps = _input_number(data['QSTS_STEPS'])
	if not steps.is_integer() or not 1 <= steps <= 480:
		problems.append(f'Interconnection analysis needs a whole number of hourly time steps from 1 to 480, not "{data["QSTS_STEPS"]}".')
	# - The time limit of the project, and the one of each microgrid that overrides it
	runs = [('Project', data['REOPT_INPUTS'])]
	runs += [(f'Microgrid "{name}"', island['parameter_overrides']['reopt_inputs']) for name, island in data['MICROGRIDS'].items()]
	for label, settings in runs:
		if 'maxRuntimeSeconds' in settings:
			seconds = _input_number(settings['maxRuntimeSeconds'])
			if not seconds.is_integer() or not 30 <= seconds <= 86400:
				problems.append(f'{label}: maxRuntimeSeconds must be a whole number of seconds from 30 to 86,400, not "{settings["maxRuntimeSeconds"]}".')
	_raise_problems('Check these project settings:', problems)


def relay_cost(value, key):
	cost = _input_number(value)
	if not 0 <= cost < math.inf:
		raise ValueError(f'{key} must be a finite nonnegative cost.')
	return cost


def site_fuel_share(data):
	"""Reserve explicit tank limits first. Split the rest between the other islands."""
	budget = _input_number(data['SITE_FUEL_GAL'])
	if not 0 <= budget < math.inf:
		raise ValueError('Enter a finite, nonnegative site fuel limit in gallons.')
	limits = []
	for name, island in data['MICROGRIDS'].items():
		settings = island.get('parameter_overrides', {}).get('reopt_inputs', {})
		if 'fuelAvailable' in settings:
			gallons = _input_number(settings['fuelAvailable'])
			if not 0 <= gallons < math.inf:
				raise ValueError(f'Enter a finite, nonnegative fuel limit for {name}.')
			limits.append(gallons)
	assigned = sum(limits)
	if assigned > budget and not math.isclose(assigned, budget, rel_tol=1e-12):
		raise ValueError(f'Microgrid fuel limits total {assigned:g} gal, above the site limit of {budget:g} gal.')
	count = len(data['MICROGRIDS']) - len(limits)
	return max(0, budget - assigned) / count if count else 0


def _check_design_settings(data):
	"""Catch infeasible limits and invalid costs before the independent solves start."""
	problems = []
	relay_keys = ('singlePhaseRelayCost', 'threePhaseRelayCost')
	project = data['REOPT_INPUTS']
	if project.get('solverTolerance', 0.05) not in (0.05, 0.15):
		problems.append('REopt solverTolerance must be 0.05 (Standard) or 0.15 (Quick solve).')
	runs = [('Project', project, data)]
	for name, island in data['MICROGRIDS'].items():
		overrides = island['parameter_overrides']
		if 'solverTolerance' in overrides['reopt_inputs']:
			problems.append(f'Microgrid "{name}": choose one REopt solve mode for the whole project.')
		if any(key in overrides for key in relay_keys) or overrides['reopt_inputs']:
			runs.append((f'Microgrid "{name}"', {**project, **overrides['reopt_inputs']}, overrides))
	for label, settings, costs in runs:
		def number(key, default=0):
			return _input_number(settings.get(key, default))

		for key in relay_keys:
			try:
				relay_cost(costs.get(key, 0), key)
			except ValueError as exc:
				problems.append(f'{label}: {exc}')
		for key in ('fossil', 'solar', 'wind', 'battery', 'solarCanCurtail', 'solarCanExport', 'dieselOnlyRunsDuringOutage'):
			if key in settings and not isinstance(settings[key], bool):
				problems.append(f'{label}: {key} must be a Boolean (true or false).')
		for key in ('minGenLoading', 'batterySocMinFraction', 'solarItcPercent', 'windItcPercent', 'batteryItcPercent'):
			if not 0 <= number(key) <= 1:
				problems.append(f'{label}: {key} must be a fraction from 0 to 1.')
		for key in ('fuelAvailable', 'dieselGenCost', 'dieselFuelCostGal', 'dieselCO2Factor', 'dieselOMCostKw', 'dieselOMCostKwh',
				'solarCost', 'windCost', 'batteryPowerCost', 'batteryCapacityCost', 'batteryPowerCostReplace',
				'batteryCapacityCostReplace', 'value_of_lost_load'):
			if not 0 <= number(key) < math.inf:
				problems.append(f'{label}: {key} must be finite and nonnegative.')
		for key in ('discountRate', 'omCostEscalator'):
			if not -1 < number(key) < math.inf:
				problems.append(f'{label}: {key} must be finite and above -1.')
		# REopt's cost curve and pro forma only implement five- and seven-year
		# schedules. Other values can silently lose the depreciation benefit.
		for key in ('solarMacrsOptionYears', 'windMacrsOptionYears', 'batteryMacrsOptionYears', 'dieselMacrsOptionYears'):
			if number(key) not in (0, 5, 7):
				problems.append(f'{label}: REopt supports {key} of 0 (off), 5 or 7 years.')
		for flag, key in [('solar', 'solar'), ('wind', 'wind'), ('fossil', 'diesel'),
				('battery', 'batteryPower'), ('battery', 'batteryCapacity')]:
			if not settings.get(flag, True):
				continue
			low = number(key + 'Min')
			high = number(key + 'Max', low)
			if not 0 <= low <= high < math.inf:
				problems.append(f'{label}: check {key}Min and {key}Max. Limits must be finite, nonnegative and in order.')
		if settings.get('battery', True):
			for required, other in [('batteryPowerMin', 'batteryCapacityMax'), ('batteryCapacityMin', 'batteryPowerMax')]:
				if number(required) > 0 and other in settings and number(other) == 0:
					problems.append(f'{label}: a positive {required} requires a positive {other}.')
		for key in ('analysisYears', 'maxRuntimeSeconds'):
			if key in settings and (not number(key).is_integer() or number(key) < 1):
				problems.append(f'{label}: {key} must be a positive integer.')
		if 'outageDuration' in settings and (type(settings['outageDuration']) is not int or not 1 <= settings['outageDuration'] <= 8760):
			problems.append(f'{label}: outageDuration must be an integer from 1 to 8760 hours.')
	_raise_problems('Check these project settings:', problems)


def raise_for_invalid_run_inputs(data, *, omd=None):
	'''
	Run every check on the rest of the inputs, in order: the microgrids' parameter overrides, the Outage Location(s), the load CSV, the specific load
	growth, the additional load shape, the historical outages CSV and each REopt run's electricity rate. The GUI's Run calls it after the microgrids
	are made and their parameter overrides are attached, and microgridup.main() calls it through raise_for_invalid_inputs()

	:param data: the run's inputs: QSTS_STEPS, BASE_DSS, FAULTED_LINES, LOAD_CSV, LOAD_GROWTH_SPECIFIC, ADDITIONAL_LOADSHAPE_CSV, ADDITIONAL_LOADSHAPE_METER,
		OUTAGE_CSV, REOPT_INPUTS and MICROGRIDS with their parameter overrides attached
	:type data: dict or MappingProxyType
	:param omd: optional unmodified circuit conversion from the same validation pass
	:return: meter columns for the optional project warnings
	'''
	raise_for_unassigned_critical_loads(data['MICROGRIDS'], data['CRITICAL_LOADS'])
	interconnection_steps(data['QSTS_STEPS'])
	raise_for_microgrids_without_parameter_overrides(data['MICROGRIDS'])
	_check_design_settings(data)
	if omd is None:
		omd = dssConvert.dssToOmd(data['BASE_DSS'], '', RADIUS=0.0004, write_out=False)
	raise_for_invalid_outage_locations(data['FAULTED_LINES'], omd)
	circuit_loads = [ob['name'] for ob in omd.values() if ob.get('object') == 'load']
	# Parse the full year once per validation pass. Never reuse a previous request's uploads.
	loads = read_meter_loads(data['LOAD_CSV'])
	raise_for_invalid_loads_csv(data['LOAD_CSV'], data['MICROGRIDS'], circuit_loads, load_df=loads)
	if 'BUILDING_ESTIMATES' in data:
		check_building_estimates(data['BUILDING_ESTIMATES'], loads.columns)
	raise_for_invalid_load_growth(data['LOAD_GROWTH_SPECIFIC'], data['LOAD_CSV'], data.get('LOAD_GROWTH_PERCENT', 0), load_df=loads)
	if data['ADDITIONAL_LOADSHAPE_CSV']:
		raise_for_invalid_additional_loadshape(data['ADDITIONAL_LOADSHAPE_CSV'], data['ADDITIONAL_LOADSHAPE_METER'], data['LOAD_CSV'], load_df=loads)
	if data['OUTAGE_CSV']:
		raise_for_invalid_outages_csv(data['OUTAGE_CSV'])
	raise_for_invalid_rates(data['REOPT_INPUTS'], data['MICROGRIDS'])
	return loads.columns


def raise_for_invalid_inputs(data, *, include_warnings=False):
	'''
	Run every check that stops a run, in order: no critical load, a microgrid with no loads, two sources that feed the same loads, the microgrid
	checks and the checks on the rest of the inputs. microgridup.main() calls it when a run starts, for callers that don't go through the GUI, which
	has already made the same checks

	:param data: the run's inputs as microgridup.main() receives them, with the circuit at BASE_DSS
	:type data: dict or MappingProxyType
	:param include_warnings: return input warnings using the same circuit and meter names
	:rtype: list or None
	'''
	raise_for_no_critical_loads(data['CRITICAL_LOADS'])
	raise_for_microgrids_without_loads(data)
	omd = dssConvert.dssToOmd(data['BASE_DSS'], '', RADIUS=0.0004, write_out=False)
	# - A run has its microgrids already, so no partition method is named. Sources that each feed loads of their own are left to the partition step
	raise_for_more_than_one_source_feeding_loads(omd, '')
	raise_for_invalid_microgrids(data['MICROGRIDS'], omd)
	columns = raise_for_invalid_run_inputs(data, omd=omd)
	if include_warnings:
		return get_input_warnings(data, omd=omd, load_columns=columns)


def get_input_warnings(data, *, omd=None, load_columns=None):
	'''
	Return every warning about a run's inputs, in order: loads in no microgrid that would be in a microgrid's island, microgrids with no critical
	loads, the historical outages CSV and each REopt run's electricity rate. microgridup.main() prints them and writes them to logs.log and
	user_warnings.txt when a run starts

	:param data: the run's inputs as microgridup.main() receives them, with the circuit at BASE_DSS
	:type data: dict or MappingProxyType
	:return: warning messages for the user
	:rtype: list
	'''
	if omd is None:
		omd = dssConvert.dssToOmd(data['BASE_DSS'], '', RADIUS=0.0004, write_out=False)
	warnings = get_outside_load_warnings(data['MICROGRIDS'], omd) + get_no_critical_load_warnings(data['MICROGRIDS'], data['CRITICAL_LOADS'])
	if data.get('LOAD_CSV'):
		active = _active_meters(omd)
		if load_columns is None:
			load_columns = read_meter_loads(data['LOAD_CSV']).columns
		unused = [name for name in load_columns if name.casefold() not in active]
		if unused:
			warnings.append(f'Load CSV columns {_name_list(unused)} have no active load in the circuit. '
				'The hosting capacity search and full-site economic comparison exclude them.')
	if any(ob.get('name') == 'open' and ob.get('!TARGET', '').startswith(_DISPATCHED_DER) for ob in omd.values()):
		offline, partial, _ = der_connections(dssConvert.dssToTree(data['BASE_DSS']))
		if partial:
			warnings.append(f'DER terminals are partly open on {_name_list(partial)}. '
				'REopt uses the full nameplate rating. Check the open phases before relying on this dispatch.')
		generators = {name for name in offline if not name.startswith('battery_')}
		if generators:
			warnings.append(f'Open generator terminals on {_name_list(generators)}. These units are excluded '
				'from sizing and dispatch. Verify the original circuit used for hosting capacity.')
	if data['OUTAGE_CSV']:
		warnings += get_outages_csv_warnings(data['OUTAGE_CSV'], omd)
	return warnings + get_rate_warnings(data['REOPT_INPUTS'], data['MICROGRIDS'])


######################################
# - Helpers shared by the checks above
######################################

def _raise_problems(heading, problems):
	'''
	Raise one ValueError that lists the problems under the heading. Do nothing if there are no problems

	:param heading: what the problems are about, e.g. "The load CSV can't be used:"
	:type heading: str
	:param problems: the problems, as messages for the user
	:type problems: list
	:rtype: None
	'''
	if problems:
		msg = heading + '\n' + '\n'.join(f'- {problem}' for problem in problems)
		print(msg)
		raise ValueError(msg)


def _name_list(names, limit=8):
	'''
	:param names: names to show in a message
	:type names: iterable
	:param limit: how many names to show before summarizing the rest
	:type limit: int
	:return: the sorted names in quotes, separated by commas, ending in "and N more" past the limit
	:rtype: str
	'''
	names = sorted(names)
	shown = ', '.join(f'"{name}"' for name in names[:limit])
	if len(names) > limit:
		shown += f' and {len(names) - limit} more'
	return shown


def _and_list(names):
	'''
	:param names: names to show in a message, at least one
	:type names: iterable
	:return: the sorted names in quotes, separated by commas, with "and" before the last, like "680" and "sourcebus"
	:rtype: str
	'''
	names = [f'"{name}"' for name in sorted(names)]
	return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]


def _line_list(line_numbers, limit=8):
	'''
	:param line_numbers: line numbers of a file to show in a message
	:type line_numbers: iterable
	:param limit: how many line numbers to show before summarizing the rest
	:type limit: int
	:return: "line" or "lines" and then the line numbers separated by commas, ending in "and N more" past the limit
	:rtype: str
	'''
	numbers = [str(number) for number in line_numbers]
	shown = ('line ' if len(numbers) == 1 else 'lines ') + ', '.join(numbers[:limit])
	if len(numbers) > limit:
		shown += f' and {len(numbers) - limit} more'
	return shown


def _input_number(value):
	"""Accept numeric form fields but never convert a Boolean to an equipment cost or rating."""
	try:
		return float(value) if not isinstance(value, bool) else math.nan
	except (TypeError, ValueError, OverflowError):
		return math.nan


def _is_number(value):
	'''
	:param value: a value from parsed JSON
	:type value: any
	:return: whether the value is a finite number. JSON's true and false don't count, though Python treats bools as ints
	:rtype: bool
	'''
	return isinstance(value, (int, float)) and math.isfinite(_input_number(value))
