import csv, json, math, shlex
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
        - A warning is given if a partition method makes a different number of microgrids than the minimum the user asked for. Only Preview shows it
        - A warning is given if the outages CSV has names that aren't in the circuit, or durations that don't match their start and finish times
        - A warning is given if a custom URDB rate has negative rates, or energy tier limits that REopt simplifies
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


def _mg_group_labels(mg_groups, partition_params_json):
	'''
	:param mg_groups: the names of the nodes in each microgrid, as made by form_mg_groups(). The first group is "mg0", the second "mg1", and so on
	:type mg_groups: list
	:param partition_params_json: the PARTITION_PARAMS posted by the front end. Only its optional "mg_name" dict is read
	:type partition_params_json: str, dict or None
	:return: a label for each group to use in messages, like "north (mg1)"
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
	labels = []
	for idx in range(len(mg_groups)):
		mg_id = f'mg{idx}'
		labels.append(f'{mg_name_map.get(mg_id, mg_id)} ({mg_id})')
	return labels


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
		msg += ' Load Grouping adds every load downstream of the bus where a microgrid\'s loads meet, so microgrids whose loads meet at the same bus overlap. Use Manual partitioning to keep exactly the loads you chose.'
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
			problems.append(_switch_problem(mg_name, mg, G, edges_by_name, substations))
	_raise_problems('The microgrids can\'t be run as defined:', [problem for problem in problems if problem])


def _valid_coordinates(bus):
	"""Only geographic coordinates can be sent to the REopt weather service."""
	return (-90 <= _input_number(bus.get('latitude')) <= 90
		and -180 <= _input_number(bus.get('longitude')) <= 180)


def raise_for_invalid_gen_buses(MICROGRIDS, omd):
	'''
	Raise a ValueError if a microgrid's generation bus isn't a bus, has no coordinates (REopt needs the site location), or can't reach the
	microgrid's loads when every microgrid's switch is open. The last check skips a microgrid whose switch can't island it, which
	raise_for_invalid_switches() reports

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param omd: the circuit, as made by dssConvert.dssToOmd()
	:type omd: dict
	:rtype: None
	'''
	buses = {ob['name']: ob for ob in omd.values() if ob.get('object') == 'bus'}
	load_parents = {ob['name']: str(ob['parent']).split('.')[0] for ob in omd.values()
		if ob.get('object') == 'load' and ob.get('parent')}
	G, edges_by_name = _circuit_graph(omd)
	substations = _substation_buses(omd, G)
	islands = _outage_islands(MICROGRIDS, G, edges_by_name)
	owners = {}
	assets = {}
	problems = []
	for mg_name, mg in MICROGRIDS.items():
		loads = set(mg.get('loads', []))
		gen_bus = mg.get('gen_bus')
		if gen_bus not in buses:
			msg = f'Microgrid "{mg_name}": the generation bus "{gen_bus}" is not a bus in the circuit.'
			load_buses = {load_parents[load] for load in loads if load in load_parents}
			# - form_microgrids() falls back to the microgrid's first load or generator when its loads are on more than one bus
			if (gen_bus in loads or gen_bus in mg.get('gen_obs_existing', [])) and len(load_buses) > 1:
				msg += f' Its loads are on more than one bus ({_name_list(load_buses)}), so a generation bus can\'t be chosen automatically. Enter one in the microgrid\'s Gen Bus input.'
			else:
				msg += ' Check the name in the microgrid\'s Gen Bus input.'
			problems.append(msg)
		elif not _valid_coordinates(buses[gen_bus]):
			problems.append(f'Microgrid "{mg_name}": the generation bus "{gen_bus}" needs valid coordinates for REopt. '
				'Use latitude from -90 to 90 and longitude from -180 to 180 in degrees.')
		elif not _switch_problem(mg_name, mg, G, edges_by_name, substations):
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
	islands = _outage_islands(MICROGRIDS, G, edges_by_name)
	all_loads = {ob['name'] for ob in omd.values() if ob.get('object') == 'load'}
	loads_in_microgrids = set(_microgrids_by_load(MICROGRIDS))
	warnings = []
	for mg_name, mg in MICROGRIDS.items():
		gen_bus = mg.get('gen_bus')
		if gen_bus not in buses or _switch_problem(mg_name, mg, G, edges_by_name, substations):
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


def get_microgrid_count_warnings(MICROGRIDS, partition_method, requested_quantity):
	'''
	Warn when the partition method made a different number of microgrids than the minimum the user asked for

	:param MICROGRIDS: the microgrid definitions keyed by microgrid name, as made by form_microgrids()
	:type MICROGRIDS: dict or MappingProxyType
	:param partition_method: the partition method that made the microgrids, or '' if unknown. Only used to word the message
	:type partition_method: str
	:param requested_quantity: the minimum number of microgrids the user asked for, or 0 if the partition method doesn't take one
	:type requested_quantity: int
	:return: warning messages for the user
	:rtype: list
	'''
	if not requested_quantity or len(MICROGRIDS) == requested_quantity:
		return []
	method_names = {'branch': 'Branch', 'bottomUp': 'Bottom-Up', 'criticalLoads': 'Critical Loads', 'loadGrouping': 'Load Grouping', 'manual': 'Manual', 'lukes': 'Lukes'}
	method_name = method_names.get(partition_method, 'the partition method')
	if len(MICROGRIDS) > requested_quantity:
		return [f'You asked for at least {requested_quantity} microgrids, and {method_name} made {len(MICROGRIDS)}.']
	return [f'You asked for at least {requested_quantity} microgrids, but {method_name} could only make {len(MICROGRIDS)}.']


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


def _switch_problem(mg_name, mg, G, edges_by_name, substations):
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
	:return: why the microgrid's switch can't island it, or '' if it can
	:rtype: str
	'''
	switch = _microgrid_switch(mg)
	if switch not in edges_by_name:
		return f'Microgrid "{mg_name}": the switch "{switch}" is not a closed, enabled line or transformer in the circuit.'
	# - Open only this microgrid's switch and see which of its loads can still reach a substation
	opened = G.to_undirected()
	# An unrelated switch must not get credit for a meter already cut off by an open branch.
	before = set().union(*(nx.node_connected_component(opened, s) for s in substations))
	offline = {load for load in mg.get('loads', []) if ('load', load) not in before}
	if offline:
		return (f'Microgrid "{mg_name}": {_name_list(offline)} must be connected to a substation before opening '
			f'switch "{switch}". Check for missing loads, disabled equipment or open terminals.')
	opened.remove_edge(*edges_by_name[switch], key=switch)
	connected = set()
	for substation in substations:
		connected |= nx.node_connected_component(opened, substation)
	still_connected = {load for load in mg.get('loads', []) if ('load', load) in connected}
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

def raise_for_invalid_loads_csv(load_csv_path, MICROGRIDS, circuit_loads=()):
	'''
	Check the hourly table against both the selected microgrids and the full circuit.

	:param circuit_loads: names of all the loads that need a profile in OpenDSS
	:param load_csv_path: the path to the load CSV
	:type load_csv_path: str
	:param MICROGRIDS: the microgrid definitions keyed by microgrid name
	:type MICROGRIDS: dict or MappingProxyType
	:rtype: None
	'''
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


def raise_for_invalid_load_growth(load_growth_specific, load_csv_path, global_percent=0):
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
	load_columns = read_meter_loads(load_csv_path).columns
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


def raise_for_invalid_additional_loadshape(loadshape_csv_path, meter, load_csv_path):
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
		warnings.append(f'Outages CSV: the "Meters Affected" column names {_name_list(unknown_meters)}, which aren\'t loads in the circuit, so the '
			'resilience results count them as noncritical loads outside every microgrid. Meter names must match the circuit\'s load names and be '
			'separated by spaces.')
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
			'circuit, so the resilience results treat those outages as outside every microgrid and shorten or remove them for critical microgrid loads.')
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
	except (OSError, csv.Error, UnicodeError) as e:
		raise ValueError(f'The outages CSV can\'t be read as a CSV file: {e}') from e
	if not records:
		raise ValueError('The outages CSV has a header but no outages.')
	outages = pd.DataFrame(records, columns=required)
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


def relay_cost(value, key):
	cost = _input_number(value)
	if not 0 <= cost < math.inf:
		raise ValueError(f'{key} must be a finite nonnegative cost.')
	return cost


def _check_design_settings(data):
	"""Catch infeasible limits and invalid costs before the independent solves start."""
	problems = []
	relay_keys = ('singlePhaseRelayCost', 'threePhaseRelayCost')
	project = data['REOPT_INPUTS']
	runs = [('Project', project, data)]
	for name, island in data['MICROGRIDS'].items():
		overrides = island['parameter_overrides']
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


def raise_for_invalid_run_inputs(data):
	'''
	Run every check on the rest of the inputs, in order: the microgrids' parameter overrides, the Outage Location(s), the load CSV, the specific load
	growth, the additional load shape, the historical outages CSV and each REopt run's electricity rate. The GUI's Run calls it after the microgrids
	are made and their parameter overrides are attached, and microgridup.main() calls it through raise_for_invalid_inputs()

	:param data: the run's inputs: QSTS_STEPS, BASE_DSS, FAULTED_LINES, LOAD_CSV, LOAD_GROWTH_SPECIFIC, ADDITIONAL_LOADSHAPE_CSV, ADDITIONAL_LOADSHAPE_METER,
		OUTAGE_CSV, REOPT_INPUTS and MICROGRIDS with their parameter overrides attached
	:type data: dict or MappingProxyType
	:rtype: None
	'''
	raise_for_unassigned_critical_loads(data['MICROGRIDS'], data['CRITICAL_LOADS'])
	interconnection_steps(data['QSTS_STEPS'])
	raise_for_microgrids_without_parameter_overrides(data['MICROGRIDS'])
	_check_design_settings(data)
	omd = dssConvert.dssToOmd(data['BASE_DSS'], '', RADIUS=0.0004, write_out=False)
	raise_for_invalid_outage_locations(data['FAULTED_LINES'], omd)
	circuit_loads = [ob['name'] for ob in omd.values() if ob.get('object') == 'load']
	raise_for_invalid_loads_csv(data['LOAD_CSV'], data['MICROGRIDS'], circuit_loads)
	raise_for_invalid_load_growth(data['LOAD_GROWTH_SPECIFIC'], data['LOAD_CSV'], data.get('LOAD_GROWTH_PERCENT', 0))
	if data['ADDITIONAL_LOADSHAPE_CSV']:
		raise_for_invalid_additional_loadshape(data['ADDITIONAL_LOADSHAPE_CSV'], data['ADDITIONAL_LOADSHAPE_METER'], data['LOAD_CSV'])
	if data['OUTAGE_CSV']:
		raise_for_invalid_outages_csv(data['OUTAGE_CSV'])
	raise_for_invalid_rates(data['REOPT_INPUTS'], data['MICROGRIDS'])


def raise_for_invalid_inputs(data):
	'''
	Run every check that stops a run, in order: no critical load, a microgrid with no loads, the microgrid checks and the checks on the rest of the
	inputs. microgridup.main() calls it when a run starts, for callers that don't go through the GUI, which has already made the same checks

	:param data: the run's inputs as microgridup.main() receives them, with the circuit at BASE_DSS
	:type data: dict or MappingProxyType
	:rtype: None
	'''
	raise_for_no_critical_loads(data['CRITICAL_LOADS'])
	raise_for_microgrids_without_loads(data)
	omd = dssConvert.dssToOmd(data['BASE_DSS'], '', RADIUS=0.0004, write_out=False)
	raise_for_invalid_microgrids(data['MICROGRIDS'], omd)
	raise_for_invalid_run_inputs(data)


def get_input_warnings(data):
	'''
	Return every warning about a run's inputs, in order: loads in no microgrid that would be in a microgrid's island, microgrids with no critical
	loads, the historical outages CSV and each REopt run's electricity rate. microgridup.main() prints them and writes them to logs.log and
	user_warnings.txt when a run starts

	:param data: the run's inputs as microgridup.main() receives them, with the circuit at BASE_DSS
	:type data: dict or MappingProxyType
	:return: warning messages for the user
	:rtype: list
	'''
	omd = dssConvert.dssToOmd(data['BASE_DSS'], '', RADIUS=0.0004, write_out=False)
	warnings = get_outside_load_warnings(data['MICROGRIDS'], omd) + get_no_critical_load_warnings(data['MICROGRIDS'], data['CRITICAL_LOADS'])
	if data.get('LOAD_CSV'):
		active = _active_meters(omd)
		unused = [name for name in read_meter_loads(data['LOAD_CSV']).columns if name.casefold() not in active]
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
