import re
import networkx as nx
from pprint import pprint as pp
from collections import defaultdict, deque
from microgridup_control import _parse_bus_field
import microgridup_validation

# Auto gen some microgrid descriptions.
# See experiments with networkx here: https://colab.research.google.com/drive/1RZyD6pRIdRAT-V2sBB0nPKVIvZP_RGHw
# New colab with updated experiments: https://colab.research.google.com/drive/1j_u30UdnhaRovtG6Odhe_ivDKwBlc5qY?usp=sharing

'''
- The partition methods divide the circuit into microgrids. Each method returns groups of graph nodes, and form_microgrids() turns every group
  into a microgrid with its loads, its switch, its generation bus and its existing generation
    - Branch, Bottom-Up and Critical Loads find their microgrids themselves. They walk a tree of the buses of the circuit (_BusTree), which is read
      from the omd in the parameters of the method, and every one of their microgrids is everything behind its switch. They partition the feeder
      of one source
    - Bottom-Up and Critical Loads make exactly the count of microgrids that is asked for. get_count_partitions() gives the microgrids of every
      count that they make on a circuit, and the one answer of Branch in the same form, for the list of counts of the page
    - Load Grouping walks the same tree. It completes each microgrid that the user assigned loads to with everything behind its switch, and
      get_unassigned_load_warnings() in microgridup_validation.py names the loads it added. A microgrid whose loads lie below the loads of another
      one sits inside it
    - Manual takes exactly what the user typed, and the checks of microgridup_validation.py stop it when that can't be an island
    - A switch that Branch, Bottom-Up, Critical Loads or Load Grouping finds is never one of several lines or transformers between the same two
      buses. move_switches_off_sets() moves such a switch to the nearest single line or transformer that leaves the microgrid as it is, and
      get_moved_switch_warnings() in microgridup_validation.py names every move
- The page prepares its own copy of the circuit before a method runs (_prepare_circuit() in microgridup_gui.py). connected_omd(),
  remove_lines_on_one_bus() and orient_lines_from_source() of microgridup_validation.py prepare the omd, partition_omd() gives the buses that share
  a name with a device their aliases, and the graph keeps the parts that a source feeds. The methods take that omd with the aliases and that graph
'''

# Test inputs
# CIRC_FILE = 'lehigh_base_3mg.dss'
# CRITICAL_LOADS = ['645_hangar','684_command_center', '611_runway','675a_hospital','634a_data_center', '634b_radar', '634c_atc_tower']

class SwitchNotFoundError(Exception):
	'''Used by get_edge_name() and passed to GUI to be caught by custom Flask errorhandler.'''
	pass

class CycleDetectedError(Exception):
	'''Used by topological_sort() and load_grouping() and passed to GUI to be caught by custom Flask errorhandler.'''
	pass

class InsufficientBranchPointsError(Exception):
	'''Used by new_nx_group_branch() and passed to GUI to be caught by custom Flask errorhandler.'''

def topological_sort(G):
	'''Standardizes topological sort across networkx versions.'''
	in_degree = {node: 0 for node in G}
	for node in G:
		for child in G[node]:
			in_degree[child] += 1
	queue = deque([node for node in in_degree if in_degree[node] == 0])
	result = []
	while queue:
		node = queue.popleft()
		result.append(node)
		for child in G[node]:
			in_degree[child] -= 1
			if in_degree[child] == 0:
				queue.append(child)
	if len(result) != len(G):
		# Only trace a cycle if sorting actually found one. Both walks are
		# iterative so even a long radial feeder fits on the Python stack.
		cycle_nodes = [edge[0] for edge in nx.find_cycle(G)]
		raise CycleDetectedError(f'Graph contains a cycle: {cycle_nodes}')
	return result

def remove_loops(G):
	'''Helper function to remove cycles and loops from a graph using hacky topological sort because nx_topological_sort breaks on cycles. Used by new_nx_group_branch().'''
	# Delete edges to all parents except the first in topological order.
	H = G.copy()
	order = []
	for k,v in nx.dfs_successors(H).items():
		if k not in order:
			order.append(k)
		for v_ in v:
			if v_ not in order:
				order.append(v_)
	for node in order:
		parents = list(H.predecessors(node))
		if len(parents) > 1:
			ordered_parents = [x for x in order if x in parents]
			for idx in range(1,len(ordered_parents)):
				H.remove_edge(ordered_parents[idx],node)
		# Origin shouldn't have any parents. TO DO: Figure out why this sometimes breaks circuits with cycles to the source.
		# elif node == order[0] and len(parents) == 1:
			# G.remove_edge(parents[0],node)
	return H

def partition_omd(omd):
	"""Separate buses from same-named devices for OMF's bare-name graph only."""
	buses = {ob['name'] for ob in omd.values() if ob.get('object') == 'bus'}
	devices = {ob['name'] for ob in omd.values()
		if 'parent' in ob and ob.get('object') not in ('circuit', 'vsource') and 'name' in ob}
	overlap = buses & devices
	if not overlap:
		return omd
	# Keep device names unchanged for user pairings. Restore real bus names
	# when inferring the generation bus, before electrical validation.
	used = {ob.get('name') for ob in omd.values()}
	aliases = {}
	for name in sorted(overlap):
		alias = '__bus_' + name
		while alias in used:
			alias = '_' + alias
		used.add(alias)
		aliases[name] = alias
	result = {}
	for key, ob in omd.items():
		row = dict(ob)
		if ob.get('object') == 'bus' and ob['name'] in aliases:
			row['!BUS_NAME'] = ob['name']
			row['name'] = aliases[ob['name']]
		for field in ob:
			if field in ('from', 'to', 'parent') or (field.startswith('to') and field[2:].isdigit()):
				row[field] = aliases.get(ob[field], ob[field])
		result[key] = row
	return result


def get_bus_nodes(G, omd):
	'''Get all bus nodes excluding the root node (precautionary, since root node tends to be a substation). Helper to new_nx_group_branch().'''
	tree_root = list(topological_sort(G))[0]
	# DSS names are scoped by class. A line can have its receiving bus's
	# name and can appear before that bus in the converted circuit.
	buses = {ob.get('name') for ob in omd.values() if ob.get('object') == 'bus'}
	return buses.intersection(G) - {tree_root}

def nx_get_branches(G, min_out_degree=2):
	'''All branchy boys. Helper to new_nx_group_branch().'''
	return [n for n in G.nodes() if G.out_degree(n) > min_out_degree]

def branch_recursively(G, branch_points, tree_root, subgraph, grouped_nodes):
	'''Helper to new_nx_group_branch().'''
	if not subgraph:
		return []
	if branch_points:
		furthest_branch_point = branch_points[-1]
		branch_points.pop()
	else:
		return []
	descendants = list(nx.descendants(G, furthest_branch_point))
	current_group = [furthest_branch_point] + [node for node in descendants if node not in grouped_nodes]
	grouped_nodes.update(current_group) # Mark as grouped.
	remaining_nodes = [node for node in subgraph if node not in grouped_nodes]
	return [current_group] + branch_recursively(G, branch_points, tree_root, remaining_nodes, grouped_nodes)

def new_nx_group_branch(G, mg_quantity, omd={}):
	'''Branch recursively starting at lowest branch points on tree as specified by mg_quanity (that are buses) moving upwards.'''
	if not nx.is_tree(G):
		G = remove_loops(G)
	tree_root = list(topological_sort(G))[0]
	edges_in_order = nx.DiGraph(nx.algorithms.traversal.breadth_first_search.bfs_edges(G, tree_root))
	branch_points = nx_get_branches(edges_in_order)
	if tree_root in branch_points:
		branch_points.remove(tree_root)
	if len(branch_points) > mg_quantity:
		branch_points = branch_points[:mg_quantity]
	elif mg_quantity > len(branch_points):
		raise InsufficientBranchPointsError(f'Requested microgrid quantity is greater than number of branch points in circuit ({len(branch_points)} branch points). Please reduce the number of microgrids requested.')
	grouped_nodes = set()
	bus_nodes = get_bus_nodes(G, omd) # Only branch on buses. Doesn't affect outcome unless there is a branch point that isn't a bus (unlikely). Alternative is passing a subgraph of all nodes except root instead of bus_nodes to branch_recursively().
	parts = branch_recursively(G, branch_points, tree_root, bus_nodes, grouped_nodes)
	return parts

##########################################################################################################################################
# - The tree of buses that Branch, Bottom-Up, Critical Loads, Load Grouping and move_switches_off_sets() walk
##########################################################################################################################################

# - The kinds of objects that control or measure another element and carry no power. A switch can move past a bus that holds only such objects
_CONTROL_AND_MONITORING_KINDS = ('capcontrol', 'regcontrol', 'swtcontrol', 'fuse', 'recloser', 'relay', 'invcontrol', 'expcontrol', 'gendispatcher',
	'storagecontroller', 'upfccontrol', 'espvlcontrol', 'energymeter', 'monitor', 'sensor', 'fmonitor')

class _BusTree:
	'''
	The buses of the circuit as a tree that grows out from each source bus that feeds loads. Branch, Bottom-Up, Critical Loads, Load Grouping and
	move_switches_off_sets() walk it

	- The tree reads the circuit as connected_omd() of microgridup_validation.py returns it, so a line or transformer that the file disables or opens
	  joins nothing. A generator or battery that the file disables, as disabled_generators_and_batteries() finds it, sits on no bus
	- A bus is what a line or a transformer ends at, whatever else in the circuit has the same name and whether or not it has coordinates. A load, a
	  generator or another object sits on the bus that the omd names as its parent. The omd carries the bus aliases of partition_omd(), so a load and
	  a bus of the same name stay two things here, as they are two nodes of the partition graph
	- The tree grows breadth-first from every source bus whose part of the circuit holds a load, over the lines and transformers, whichever of their
	  buses is written first. A transformer joins its first winding's bus to the bus of each other winding, as in dssConvert.dss_to_networkx().
	  Lines and transformers that run side by side between the same two buses are one connection, and a line with both ends on one bus joins nothing
	- A closed loop, two sources that feed the same loads and a load that no source reaches are errors, with the messages of the checks in
	  microgridup_validation.py. The page runs those checks before any method, so the tree meets them only in a call from Python
	- Critical loads are found without regard to case, as OpenDSS reads names. A critical load that is no load of the circuit is left out here,
	  and raise_for_unassigned_critical_loads() in microgridup_validation.py names it after the method

	:ivar omd: the circuit that the tree is read from
	:ivar sources: the source buses that feed loads, in the order of their names. Each is the root of one part of the tree
	:ivar order: every bus in breadth-first order, the buses of each source after that source
	:ivar parent: the bus above each bus, keyed by bus. A source bus has none
	:ivar children: the buses right below each bus, keyed by bus, in the order in which the search reached them
	:ivar connections: the lines and transformers between each bus and the bus above it, as omd objects, keyed by the lower bus
	:ivar entered_by: the bus that each line or transformer enters, keyed by its name
	:ivar objects_on: the names of the loads, generators and other objects on each bus, keyed by bus
	:ivar power_objects_on: the names of the objects on each bus that are not control or monitoring objects, such as loads, generators, batteries and
		capacitors, keyed by bus
	:ivar loads_on: the names of the loads on each bus, keyed by bus
	:ivar load_bus: the bus of each load, keyed by load name
	:ivar load_count: the number of loads at and below each bus, keyed by bus
	:ivar critical_buses: the critical loads on each bus that has one, keyed by bus, in the order of the tree
	'''

	def __init__(self, omd, critical_loads):
		'''
		:param omd: the circuit, as the page prepares it (see the docstring of this module)
		:type omd: dict
		:param critical_loads: the names of the critical loads
		:type critical_loads: list or tuple
		'''
		self.omd = omd
		# - The circuit as connected_omd() returns it, without what the file disables or opens. The page passes an omd that has been through it
		#   already, and a call from Python can pass the omd of dssConvert.dssToOmd() as it is
		circuit = microgridup_validation.connected_omd(omd)
		# - A generator or battery that the file disables makes no power, so it sits on no bus of the tree and is in no group
		disabled_units = microgridup_validation.disabled_generators_and_batteries(circuit)
		circuit = {row: ob for row, ob in circuit.items() if (ob.get('object'), ob.get('name')) not in disabled_units}
		# - The buses and the lines and transformers between them, read from the omd and not from the graph. nx.Graph() keeps one edge for lines
		#   that run side by side, and "between" keeps every one of them
		network = nx.Graph()
		between = defaultdict(list)
		for ob in circuit.values():
			buses = _branch_buses(ob)
			# - A transformer whose secondary windings end on one bus (e.g. a split-phase service transformer) is one connection to that bus
			for other in dict.fromkeys(buses[1:]):
				if other != buses[0]:
					network.add_edge(buses[0], other)
					between[frozenset((buses[0], other))].append(ob)
		# - The loads and the buses they sit on. A control object names an element and not a bus as its parent (e.g. "transformer.reg1"), so it is
		#   on no bus. The circuit and vsource objects are the sources and sit on no bus either, as in the graph
		self.load_bus = {ob['name']: _bus_name(ob['parent']) for ob in circuit.values() if ob.get('object') == 'load' and 'parent' in ob and 'name' in ob}
		load_buses = set(self.load_bus.values())
		# - The source buses that feed loads. nx.node_connected_component() gives the part of the network of each source bus
		parts = {}
		for bus in sorted(microgridup_validation.get_source_buses(omd)):
			if bus in network:
				part = frozenset(nx.node_connected_component(network, bus))
				if not load_buses.isdisjoint(part):
					parts.setdefault(part, []).append(bus)
		self.sources = sorted(sources[0] for sources in parts.values())
		if not self.sources:
			raise ValueError('No source of the circuit feeds a load, so the circuit has nothing to partition. Check the bus of the circuit and of the vsource '
				'objects in the circuit file.')
		# - Two sources in one part feed the same loads, and a part with more connections than a tree has closes a loop. The checks of the page word
		#   both, and the plain error after them is a guard for a case that they would word differently
		for part, sources in parts.items():
			if len(sources) > 1:
				microgridup_validation.raise_for_more_than_one_source_feeding_loads(omd, '')
				raise ValueError(f'The sources on the buses {_name_list(sources)} feed the same loads. Open the tie between their feeders in the circuit file.')
			if network.subgraph(part).number_of_edges() != len(part) - 1:
				microgridup_validation.raise_for_circuit_with_loop(omd)
				raise ValueError(f'The part of the circuit fed by the source bus "{sources[0]}" has a closed loop. Remove one line of the loop from the circuit file.')
		# - Grow the tree breadth-first from each source bus. nx.bfs_tree() adds the buses in the order of the search, and update() keeps that order
		self._tree = nx.DiGraph()
		for source in self.sources:
			self._tree.update(nx.bfs_tree(network, source))
		self._roots = set(self.sources)
		self.order = list(self._tree.nodes())
		self.children = {bus: list(self._tree.successors(bus)) for bus in self.order}
		self.parent = {child: bus for bus in self.order for child in self.children[bus]}
		self.connections = {bus: between[frozenset((self.parent[bus], bus))] for bus in self.parent}
		# - The bus that each line or transformer enters, keyed by its name, for a switch that the user types
		self.entered_by = {ob.get('name'): bus for bus, obs in self.connections.items() for ob in obs}
		# - What sits on each bus
		self.objects_on = {bus: [] for bus in self.order}
		self.power_objects_on = {bus: [] for bus in self.order}
		self.loads_on = {bus: [] for bus in self.order}
		for ob in circuit.values():
			if 'parent' in ob and 'name' in ob and ob.get('object') not in ('circuit', 'vsource'):
				bus = _bus_name(ob['parent'])
				if bus in self.objects_on:
					self.objects_on[bus].append(ob['name'])
					if ob.get('object') not in _CONTROL_AND_MONITORING_KINDS:
						self.power_objects_on[bus].append(ob['name'])
					if ob.get('object') == 'load':
						self.loads_on[bus].append(ob['name'])
		# - The methods partition only the parts that a source feeds, so a load outside them would be in no microgrid
		outside = [load for load, bus in self.load_bus.items() if bus not in self.loads_on]
		if outside:
			microgridup_validation.raise_for_loads_without_source(omd)
			subject, verb = ('The load', 'is') if len(outside) == 1 else ('The loads', 'are')
			raise ValueError(f'{subject} {_name_list(outside)} {verb} in a part of the circuit that no source feeds. Connect that part to a source, or remove '
				'it from the circuit file.')
		# - Count the loads at and below each bus, from the ends of the tree up
		self.load_count = {}
		for bus in reversed(self.order):
			self.load_count[bus] = len(self.loads_on[bus]) + sum(self.load_count[child] for child in self.children[bus])
		# - Give each bus its place in a depth-first walk and the number of buses at and below it. The buses below a bus then have the places right
		#   after it, so "is one bus below another" is one comparison. The closest DS function is nx.descendants(), which is not used because it walks
		#   everything below the bus on every call
		self._place = {}
		for source in self.sources:
			for bus in nx.dfs_preorder_nodes(self._tree, source):
				self._place[bus] = len(self._place)
		self._size = {}
		for bus in reversed(self.order):
			self._size[bus] = 1 + sum(self._size[child] for child in self.children[bus])
		# - The critical loads by bus, in the order of the tree. A critical load is found by its name without regard to case
		load_by_key = {load.casefold(): load for load in self.load_bus}
		critical_by_bus = defaultdict(list)
		for name in dict.fromkeys(str(name).casefold() for name in critical_loads):
			if name in load_by_key:
				critical_by_bus[self.load_bus[load_by_key[name]]].append(load_by_key[name])
		self.critical_buses = {bus: critical_by_bus[bus] for bus in self.order if bus in critical_by_bus}

	def one_source(self, partition_method):
		'''
		Return the one source bus that feeds loads, for a method that partitions the feeder of one source. Through the page the check of the
		sources runs before the method, so more than one source meets the same error here only in a call from Python

		:param partition_method: the key of the partition method, like "bottomUp"
		:type partition_method: str
		:return: the source bus
		:rtype: str
		'''
		if len(self.sources) > 1:
			microgridup_validation.raise_for_more_than_one_source_feeding_loads(self.omd, partition_method)
			raise ValueError(f'The circuit has more than one source that feeds loads, on the buses {_name_list(self.sources)}. Choose Load Grouping or '
				'Manual, which partition the feeders of several sources.')
		return self.sources[0]

	def is_below(self, bus, other):
		'''
		:param bus: a bus of the tree
		:type bus: str
		:param other: another bus of the tree
		:type other: str
		:return: whether the bus is behind the other bus, seen from the source. A bus is not below itself
		:rtype: bool
		'''
		return self._place[other] < self._place[bus] < self._place[other] + self._size[other]

	def is_at_or_below(self, bus, other):
		'''
		:param bus: a bus of the tree
		:type bus: str
		:param other: another bus of the tree, or the same bus
		:type other: str
		:return: whether the bus is the other bus or behind it
		:rtype: bool
		'''
		return bus == other or self.is_below(bus, other)

	def members(self, top, cut=()):
		'''
		Return everything behind a switch that enters the top bus, which is the group of graph nodes that form_microgrids() turns into a microgrid

		:param top: the bus that the switch of the microgrid enters
		:type top: str
		:param cut: buses below the top bus whose part of the circuit belongs to other microgrids, which sit inside this one
		:type cut: list
		:return: the top bus first, then every bus behind it in the order of a depth-first walk, each followed by the objects on it
		:rtype: list
		'''
		names = []
		for bus in nx.dfs_preorder_nodes(self._tree, top):
			if not any(self.is_at_or_below(bus, cut_bus) for cut_bus in cut):
				names.append(bus)
				names.extend(self.objects_on[bus])
		return list(dict.fromkeys(names))

	def slide(self, bus):
		'''
		Move a top bus up through every bus that has nothing else on it, which changes nothing behind the switch. The switch then sits as high as it
		can without adding a load, a generator or a branch. It never moves onto a source bus, which no line or transformer enters

		:param bus: a bus of the tree
		:type bus: str
		:return: the highest bus that the move reaches
		:rtype: str
		'''
		upper = self.parent.get(bus)
		while upper is not None and upper not in self._roots and self.children[upper] == [bus] and not self.objects_on[upper]:
			bus, upper = upper, self.parent.get(upper)
		return bus

	def lowest_common(self, buses):
		'''
		Find the lowest bus with all given buses at or below it. The closest DS function is nx.lowest_common_ancestor(), which is not used because it
		checks the whole graph for cycles on every call, and Critical Loads asks for many groups

		:param buses: buses of the tree
		:type buses: iterable
		:return: the lowest bus that has every given bus at or below it, or None when the buses are in the parts of different sources
		:rtype: str or None
		'''
		buses = list(buses)
		common = buses[0]
		for bus in buses[1:]:
			while common is not None and not self.is_at_or_below(bus, common):
				common = self.parent.get(common)
		return common

	def in_tree_order(self, buses):
		'''
		:param buses: buses of the tree
		:type buses: iterable
		:return: the buses from the source outward, in the order of the breadth-first search
		:rtype: list
		'''
		buses = set(buses)
		return [bus for bus in self.order if bus in buses]


def _bus_name(name):
	'''
	:param name: a bus as the omd writes it, possibly with phase codes (e.g. "675.1.2")
	:type name: str
	:return: the bus without phase codes
	:rtype: str
	'''
	return str(name).split('.')[0]


def _branch_buses(ob):
	'''
	:param ob: one object of the omd
	:type ob: dict
	:return: the buses of the windings of a line or transformer, the first winding first, as dssConvert.dss_to_networkx() reads them, or [] for any
		other object
	:rtype: list
	'''
	if 'from' not in ob or 'to' not in ob:
		return []
	buses = [_bus_name(ob['from']), _bus_name(ob['to'])]
	while f'to{len(buses)}' in ob:
		buses.append(_bus_name(ob[f'to{len(buses)}']))
	return buses


def _name_list(names, limit=8):
	'''
	The same as _name_list() in microgridup_validation.py, for the messages of this module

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

##########################################################################################################################################
# - Branch. Split the circuit at the first bus from which there are multiple feeders
##########################################################################################################################################

def nx_group_branch(G, critical_loads, omd):
	'''
	Split the circuit at the first bus from which there are multiple feeders, and make every feeder a microgrid. A critical load above that bus gets a
	microgrid too, and so do the loads on that bus

	- A branch is a line that leaves a bus and has at least one load behind it. A transformer, a capacitor, a regulator control or a load on the bus
	  itself is never a branch. The phases of a branch are the phases its lines connect to at the bus
	- The split bus is found by four rules in order, and each rule is tried over the whole circuit before the next. Rule 1 takes a bus with two or
	  more three-phase branches, rule 2 one with two or more branches of two or more phases, and rule 3 one with two or more branches. Among the
	  buses of a rule the search takes the one that is the fewest buses away from the source. The search doesn't pass a transformer that changes the
	  voltage, unless every load of the circuit is behind it, which makes it the substation transformer
	- Every branch at the split bus is a microgrid, with its switch on the line that enters it. Rule 4 applies when no bus qualifies, and then every
	  line or transformer that leaves the source bus with loads behind it is a microgrid, which on most circuits makes the whole circuit one
	- A critical load on a side branch that leaves the backbone between the source and the split bus gets a microgrid of that side branch, with its
	  switch on the line or transformer at the head of the side branch. The backbone is the path from the source to the split bus
	- A critical load on the backbone itself has no side branch, and every load and generator on the split bus is in the same place. They get one
	  microgrid in front of the feeders, with its switch on the nearest line above the highest of their buses, and the feeders are microgrids
	  inside it. When no line lies between that bus and the source, the switch is the element that enters that bus, which is then a transformer. A
	  load in front that sits on the source bus itself is an error, because nothing enters the source bus. A side branch below the front switch is
	  part of the front microgrid
	- Every microgrid is everything behind its switch, apart from the microgrids inside it. A load above the split bus that is on no such side branch
	  and behind no front switch is in no microgrid. No rule reads existing switches or the size of a branch

	:param G: the partition graph, as _prepare_circuit() of microgridup_gui.py makes it. Branch walks the tree of the omd, whose groups are nodes of G
	:type G: networkx.DiGraph
	:param critical_loads: the names of the critical loads
	:type critical_loads: list or tuple
	:param omd: the circuit with the bus aliases of partition_omd(), as the page prepares it (see the docstring of this module)
	:type omd: dict
	:return: the graph nodes of each microgrid, the top bus first, in the order of the tree from the source outward
	:rtype: list
	'''
	tree = _BusTree(omd, critical_loads)
	source = tree.one_source('branch')
	split_bus = _branch_split_bus(tree, source)
	if split_bus is None:
		# - Rule 4. The elements that leave the source bus with loads behind them are the microgrids, and the source bus is the whole backbone
		feeder_tops = [bus for bus in tree.children[source] if tree.load_count[bus] > 0]
		backbone = [source]
	else:
		feeder_tops = _branch_heads(tree, split_bus)
		backbone = [split_bus]
		while backbone[-1] != source:
			backbone.append(tree.parent[backbone[-1]])
	front_top, side_tops = _branch_front_and_side_tops(tree, source, split_bus, feeder_tops, set(backbone))
	# - A side branch below the switch of the front microgrid is part of the front microgrid, so that no microgrid sits inside another that the
	#   topology doesn't require
	if front_top is not None:
		side_tops = [top for top in side_tops if not tree.is_below(top, front_top)]
	groups = []
	for top in tree.in_tree_order(feeder_tops + side_tops + ([front_top] if front_top is not None else [])):
		groups.append(tree.members(top, cut=feeder_tops if top == front_top else ()))
	return groups


def _branch_split_bus(tree, source):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param source: the source bus of the feeder that Branch partitions
	:type source: str
	:return: the split bus of rules 1 to 3, or None when no bus qualifies (rule 4)
	:rtype: str or None
	'''
	# - The search stops at a transformer that changes the voltage, so the service lines of a service transformer are never taken for feeders. The
	#   transformer that every load of the circuit is behind is the substation transformer, and the search passes it
	total_loads = tree.load_count[source]
	searched = {source: True}
	for bus in tree.order:
		if bus != source:
			stops_here = _changes_voltage(tree.connections[bus]) and tree.load_count[bus] < total_loads
			searched[bus] = searched[tree.parent[bus]] and not stops_here
	# - Rules 1, 2 and 3 ask for two or more branches of at least 3, 2 and 1 phases. The buses are tried from the source outward
	for min_phases in (3, 2, 1):
		for bus in tree.order:
			if searched[bus] and sum(1 for head in _branch_heads(tree, bus) if _phase_count(tree, bus, head) >= min_phases) >= 2:
				return bus
	return None


def _branch_heads(tree, bus):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param bus: a bus of the tree
	:type bus: str
	:return: the first bus of every branch that leaves the bus, which is every bus below it that a line reaches and that has loads behind it
	:rtype: list
	'''
	return [child for child in tree.children[bus] if tree.load_count[child] > 0 and any(ob.get('object') == 'line' for ob in tree.connections[child])]


def _phase_count(tree, bus, head):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param bus: a bus of the tree
	:type bus: str
	:param head: the first bus of a branch that leaves the bus
	:type head: str
	:return: the number of phases that the lines of the branch connect to at the bus, all side-by-side lines together. Most lines of IEEE 8500
		have no "phases" setting, so the phases are read from the node codes of the line at the bus (e.g. ".1.2.3"). Node 0 is the ground and
		nodes 4 and up are neutrals, so only the nodes 1, 2 and 3 count. A line written without node codes connects the nodes 1 up to its "phases"
		setting, which is 3 when the file gives none, as OpenDSS reads it
	:rtype: int
	'''
	phases = set()
	for ob in tree.connections[head]:
		if ob.get('object') == 'line':
			code = ob.get('!FROCODE') if _bus_name(ob['from']) == bus else ob.get('!TOCODE')
			if code:
				phases |= set(str(code).split('.')) & {'1', '2', '3'}
			else:
				phases |= {'1', '2', '3'} & {str(node) for node in range(1, int(ob.get('phases', 3)) + 1)}
	return len(phases)


def _changes_voltage(connections):
	'''
	:param connections: the lines and transformers between two buses, as omd objects
	:type connections: list
	:return: whether a transformer among them has windings of different voltages. Voltages within 5% of each other count as the same, so a
		regulator, whose windings have one voltage, never changes it. OpenDSS separates the voltages of the "kvs" array with commas or spaces
		(e.g. "[115,4.16]" or "[13.8 13.2]"), and both are read
	:rtype: bool
	'''
	for ob in connections:
		if ob.get('object') == 'transformer':
			try:
				voltages = [float(kv) for kv in re.split(r'[\s,]+', str(ob['kvs']).strip('[]() '))]
			except (KeyError, ValueError):
				raise ValueError(f'Branch can\'t read the voltages of the transformer "{ob.get("name")}". Give it a "kvs" setting with the voltage of every '
					'winding in the circuit file.')
			if max(voltages) > 1.05 * min(voltages):
				return True
	return False


def _branch_front_and_side_tops(tree, source, split_bus, feeder_tops, backbone):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param source: the source bus of the feeder that Branch partitions
	:type source: str
	:param split_bus: the split bus, or None for rule 4
	:type split_bus: str or None
	:param feeder_tops: the top buses of the feeder microgrids
	:type feeder_tops: list
	:param backbone: the buses from the source to the split bus
	:type backbone: set
	:return: the top bus of the microgrid in front of the feeders, or None when no critical load sits on the backbone and no load on the split bus,
		and the top buses of the side branches with a critical load, in the order of the tree
	:rtype: tuple
	'''
	critical_in_front = {}
	side_tops = set()
	for bus, loads in tree.critical_buses.items():
		if any(tree.is_at_or_below(bus, top) for top in feeder_tops):
			continue
		# - Walk up from the critical load to the backbone. The last bus before it is the head of the side branch
		head = None
		while bus not in backbone:
			head = bus
			bus = tree.parent[bus]
		if head is None:
			critical_in_front.update({load: bus for load in loads})
		else:
			side_tops.add(head)
	# - Every load on the split bus is in front of the feeders too, critical or not, together with the generators on that bus
	split_loads = {load: split_bus for load in tree.loads_on[split_bus]} if split_bus is not None else {}
	if not critical_in_front and not split_loads:
		return None, tree.in_tree_order(side_tops)
	# - No line or transformer enters the source bus, so a load in front that sits on it has nothing above it that could be its switch
	for front_loads, remedy in ((critical_in_front, 'or untick {pronoun} as critical.'), (split_loads, 'where Branch splits the circuit.')):
		on_source = sorted(load for load, bus in front_loads.items() if bus == source)
		if on_source:
			one = len(on_source) == 1
			subject = ('The critical load' if one else 'The critical loads') if front_loads is critical_in_front else ('The load' if one else 'The loads')
			pronoun = 'it' if one else 'them'
			check = (f'Check how {pronoun} {"is" if one else "are"} connected, ' + remedy.format(pronoun=pronoun) if front_loads is critical_in_front else
				f'Check how {pronoun} {"is" if one else "are"} connected to the bus "{split_bus}", {remedy}')
			raise ValueError(f'{subject} {_name_list(on_source)} {"is" if one else "are"} on the source bus "{source}", so Branch can\'t place a switch in '
				f'front of {pronoun}. This is probably a modeling error in the circuit file. {check}')
	# - The front switch is the nearest line above the highest bus in front. When no line lies between that bus and the source, the switch is the
	#   element that enters that bus, which is then a transformer
	front_top = tree.in_tree_order(list(critical_in_front.values()) + list(split_loads.values()))[0]
	if _has_line_above(tree, source, front_top):
		while not any(ob.get('object') == 'line' for ob in tree.connections[front_top]):
			front_top = tree.parent[front_top]
	return front_top, tree.in_tree_order(side_tops)


def _has_line_above(tree, source, bus):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param source: the source bus of the feeder
	:type source: str
	:param bus: a bus of the tree
	:type bus: str
	:return: whether a line lies between the bus and the source bus
	:rtype: bool
	'''
	while bus != source:
		if any(ob.get('object') == 'line' for ob in tree.connections[bus]):
			return True
		bus = tree.parent[bus]
	return False

##########################################################################################################################################
# - Bottom-Up. Start a microgrid at every end of the circuit and merge upward
##########################################################################################################################################

def nx_bottom_up_branch(G, critical_loads, num_mgs, omd):
	'''
	Start a microgrid at every end of the circuit and merge the microgrids upward, round by round, and return the microgrids of the round that has
	the asked count

	- An end is a bus with no bus below it. Every end starts one microgrid, whether or not it has loads, and a microgrid moves up through every bus
	  that has only it below it
	- A fork merges the microgrids below it into one when every bus right below it is the top of a microgrid. All such forks merge in one round
	- Nothing merges at the source bus, because no line or transformer enters it. The rounds end when one microgrid is left or when a round
	  changes nothing
	- A microgrid is everything behind its top bus, and a microgrid without loads is never counted and never returned. A count that several rounds
	  give returns the last of them
	- The count must be one of the rounds that keeps every critical load in a microgrid, which get_count_partitions() lists

	:param G: the partition graph, as _prepare_circuit() of microgridup_gui.py makes it. Bottom-Up walks the tree of the omd, whose groups are nodes
		of G
	:type G: networkx.DiGraph
	:param critical_loads: the names of the critical loads
	:type critical_loads: list or tuple
	:param num_mgs: the count of microgrids
	:type num_mgs: int
	:param omd: the circuit with the bus aliases of partition_omd(), as the page prepares it (see the docstring of this module)
	:type omd: dict
	:return: the graph nodes of each microgrid, the top bus first, in the order of the names of the top buses
	:rtype: list
	'''
	tree = _BusTree(omd, critical_loads)
	counts = _bottom_up_counts(tree, tree.one_source('bottomUp'))
	left_out = {count: _critical_loads_left_out(tree, tops) for count, tops in counts.items()}
	offered = [count for count in counts if not left_out[count]]
	_raise_for_count_not_offered('Bottom-Up', num_mgs, offered, {count: loads for count, loads in left_out.items() if loads})
	return [tree.members(top) for top in counts[num_mgs]]


def get_bottom_up_missing_counts(G, critical_loads, omd):
	'''
	Return the counts that the rounds of Bottom-Up give on the circuit and that are not offered, because a critical load would be in no microgrid

	:param G: the partition graph, as _prepare_circuit() of microgridup_gui.py makes it
	:type G: networkx.DiGraph
	:param critical_loads: the names of the critical loads
	:type critical_loads: list or tuple
	:param omd: the circuit with the bus aliases of partition_omd(), as the page prepares it
	:type omd: dict
	:return: the critical loads that each such count leaves out of every microgrid, keyed by count from the most microgrids to the fewest
	:rtype: dict
	'''
	tree = _BusTree(omd, critical_loads)
	missing = {}
	for count, tops in _bottom_up_counts(tree, tree.one_source('bottomUp')).items():
		left_out = _critical_loads_left_out(tree, tops)
		if left_out:
			missing[count] = left_out
	return missing


def _bottom_up_rounds(tree, source):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param source: the source bus of the feeder that Bottom-Up partitions
	:type source: str
	:return: the top buses of the microgrids at the start and after every round, each as a set
	:rtype: list
	'''
	def climb(bus):
		# - Move up through every bus that has only this bus below it, but never onto the source bus. Loads on such a bus join the microgrid
		while tree.parent.get(bus) not in (None, source) and len(tree.children[tree.parent[bus]]) == 1:
			bus = tree.parent[bus]
		return bus

	tops = {climb(bus) for bus in tree.order if bus != source and not tree.children[bus]}
	rounds = [tops]
	while len(tops) > 1:
		# - A fork is ready when every bus right below it is the top of a microgrid
		forks = {tree.parent[top] for top in tops} - {source}
		ready = [fork for fork in forks if all(child in tops for child in tree.children[fork])]
		if not ready:
			break
		merged = set(tops)
		for fork in ready:
			merged -= set(tree.children[fork])
			merged.add(fork)
		tops = {climb(top) for top in merged}
		rounds.append(tops)
	return rounds


def _bottom_up_counts(tree, source):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param source: the source bus of the feeder that Bottom-Up partitions
	:type source: str
	:return: the top buses of the microgrids with loads for every count that the rounds give, in the order of their names, keyed by count from the
		most microgrids to the fewest. A count that several rounds give takes the last of them, where the microgrids have climbed the furthest
	:rtype: dict
	'''
	counts = {}
	for tops in _bottom_up_rounds(tree, source):
		tops_with_loads = sorted(top for top in tops if tree.load_count[top] > 0)
		if tops_with_loads:
			counts[len(tops_with_loads)] = tops_with_loads
	return counts


def _critical_loads_left_out(tree, tops):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param tops: the top buses of the microgrids
	:type tops: list
	:return: the critical loads that are behind none of the top buses, in the order of the tree
	:rtype: list
	'''
	return [load for bus, loads in tree.critical_buses.items() if not any(tree.is_at_or_below(bus, top) for top in tops) for load in loads]


def _raise_for_count_not_offered(method_name, count, offered, left_out):
	'''
	Raise a ValueError if the method doesn't offer the count, e.g. a count from a saved project or from a run started from Python

	:param method_name: the name of the method as the page shows it
	:type method_name: str
	:param count: the asked count of microgrids
	:type count: int
	:param offered: the counts that the method offers on the circuit, from the most microgrids to the fewest
	:type offered: list
	:param left_out: the critical loads that each count which the rounds give but which is not offered leaves out of every microgrid, keyed by count
	:type left_out: dict
	:rtype: None
	'''
	if count in offered:
		return
	if len(offered) == 1:
		choice = f'The only count it offers is {offered[0]}.'
	elif offered:
		choice = f'Choose one of the counts it offers, which are {", ".join(str(n) for n in offered[:-1])} or {offered[-1]}.'
	else:
		choice = 'It offers no count that keeps every critical load in a microgrid.'
	microgrids = 'microgrid' if count == 1 else 'microgrids'
	if count in left_out:
		subject = 'the critical load' if len(left_out[count]) == 1 else 'the critical loads'
		raise ValueError(f'{method_name} makes {count} {microgrids} on this circuit only with {subject} {_name_list(left_out[count])} in no microgrid, so it '
			f'doesn\'t offer {count}. {choice}')
	raise ValueError(f'{method_name} can\'t make {count} {microgrids} on this circuit. {choice}')

##########################################################################################################################################
# - Critical Loads. Start a microgrid at the bus of every critical load and merge upward
##########################################################################################################################################

def nx_critical_load_branch(G, criticalLoads, num_mgs, omd):
	'''
	Start a microgrid at the bus of every critical load and merge the microgrids upward, round by round, and return the microgrids of the round that
	has the asked count

	- A microgrid starts at the bus of each critical load, so the critical loads on one bus are one microgrid. A critical bus below another critical
	  bus is in that one's microgrid from the start. A load is found through its bus, also when it is named like a bus
	- In every round a microgrid moves up one bus when no other microgrid is below that bus. The microgrids below a fork merge there only when each
	  of them has reached it, so the microgrids stay side by side and none sits inside another
	- Nothing merges at the source bus, because no line or transformer enters it. The rounds end when one microgrid is left or when a round
	  changes nothing
	- The switch of a microgrid enters the lowest bus with all its critical loads behind it, moved up through buses that have nothing else on them.
	  So the switch is as close to the critical loads as it can be, and the count doesn't move it while the critical loads of the microgrid stay
	- A microgrid is everything behind its switch, every load and every existing generator and battery
	- The count must be one of the rounds, which get_count_partitions() lists

	:param G: the partition graph, as _prepare_circuit() of microgridup_gui.py makes it. Critical Loads walks the tree of the omd, whose groups are
		nodes of G
	:type G: networkx.DiGraph
	:param criticalLoads: the names of the critical loads, found without regard to case
	:type criticalLoads: list or tuple
	:param num_mgs: the count of microgrids
	:type num_mgs: int
	:param omd: the circuit with the bus aliases of partition_omd(), as the page prepares it (see the docstring of this module)
	:type omd: dict
	:return: the graph nodes of each microgrid, the top bus first, in the order of the names of the top buses
	:rtype: list
	'''
	tree = _BusTree(omd, criticalLoads)
	counts = _critical_loads_counts(tree, tree.one_source('criticalLoads'), criticalLoads)
	_raise_for_count_not_offered('Critical Loads', num_mgs, list(counts), {})
	return [tree.members(top) for top in counts[num_mgs]]


def _critical_loads_start(tree, source, critical_loads):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param source: the source bus of the feeder that Critical Loads partitions
	:type source: str
	:param critical_loads: the names of the critical loads, for the message when none of them is a load of the circuit
	:type critical_loads: list or tuple
	:return: the critical loads of every starting microgrid as a frozenset, keyed by its top bus
	:rtype: dict
	'''
	# - A microgrid starts only at a critical load of the circuit
	if not tree.critical_buses:
		raise ValueError(f'None of the critical loads {_name_list(critical_loads)} is a load of the circuit, so Critical Loads has no microgrid to start. '
			'Check the names of the critical loads.')
	# - No line or transformer enters the source bus, so no switch can be placed above a load on it
	if source in tree.critical_buses:
		loads = tree.critical_buses[source]
		one = len(loads) == 1
		pronoun = 'it' if one else 'them'
		raise ValueError(
			f'{"The critical load" if one else "The critical loads"} {_name_list(loads)} {"is" if one else "are"} on the source bus "{source}", which no line '
			f'or transformer enters, so Critical Loads can\'t place a switch above {pronoun}. This is probably a modeling error in the circuit file. Check '
			f'how {pronoun} {"is" if one else "are"} connected, or untick {pronoun} as critical.'
		)
	# - One microgrid starts at every critical bus that has no critical bus above it, and it holds the critical loads of the critical buses below
	starts = {}
	for bus in tree.critical_buses:
		if not any(tree.is_below(bus, other) for other in tree.critical_buses):
			loads = [load for other, other_loads in tree.critical_buses.items() if tree.is_at_or_below(other, bus) for load in other_loads]
			starts[tree.slide(bus)] = frozenset(loads)
	return starts


def _critical_loads_round(tree, source, groups):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param source: the source bus of the feeder that Critical Loads partitions
	:type source: str
	:param groups: the critical loads of every microgrid as a frozenset, keyed by its top bus
	:type groups: dict
	:return: the microgrids after one more round, in the same form
	:rtype: dict
	'''
	# - A microgrid moves up to the bus above it when every other microgrid below that bus is right below it too. The microgrids that arrive at one
	#   bus together merge there. A microgrid right below the source bus stays where it is
	arrivals = defaultdict(list)
	for top in groups:
		above = tree.parent.get(top)
		if above in (None, source):
			continue
		others = [other for other in groups if other != top and tree.is_below(other, above)]
		if all(tree.parent[other] == above for other in others):
			arrivals[above].append(top)
	moved = dict(groups)
	for above, tops in arrivals.items():
		for top in tops:
			del moved[top]
		moved[tree.slide(above)] = frozenset().union(*(groups[top] for top in tops))
	return moved


def _critical_loads_counts(tree, source, critical_loads):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param source: the source bus of the feeder that Critical Loads partitions
	:type source: str
	:param critical_loads: the names of the critical loads, for the messages
	:type critical_loads: list or tuple
	:return: the top buses of the microgrids, in the order of their names, for every count that the rounds give, keyed by count from the most
		microgrids to the fewest. The top bus of a microgrid is the lowest bus with all its critical loads behind it, moved up through buses that have
		nothing else on them, so every round with the same count gives the same top buses
	:rtype: dict
	'''
	groups = _critical_loads_start(tree, source, critical_loads)
	rounds = [groups]
	while len(groups) > 1:
		moved = _critical_loads_round(tree, source, groups)
		if moved == groups:
			break
		groups = moved
		rounds.append(groups)
	counts = {}
	for groups in rounds:
		if len(groups) not in counts:
			counts[len(groups)] = sorted(tree.slide(tree.lowest_common(tree.load_bus[load] for load in loads)) for loads in groups.values())
	return counts

##########################################################################################################################################
# - Load Grouping and Manual. The user chooses the loads of every microgrid
##########################################################################################################################################

def _ordered_pairings(pairings):
	"""Groups are positional downstream. A gap would shift names, switches and overrides."""
	mg_ids = set(pairings) - {'None'}
	for i in range(len(mg_ids)):
		mg_id = f'mg{i}'
		loads = pairings.get(mg_id)
		if not loads:
			raise ValueError(f'Microgrid "{mg_id}" has no loads assigned. Assign loads to every microgrid.')
		yield mg_id, loads


def load_grouping(G, pairings, omd, switches=None):
	'''
	Make a microgrid of the loads that the user assigned to it, completed by everything behind its switch

	- The graph must have no cycle and no node with two edges coming in. The prepared circuit of the page has neither, because the page stops a loop
	  before Load Grouping runs
	- The switch is the one that the user typed, or else the line or transformer that enters the bus where the assigned loads meet, which is the
	  lowest bus with all of them behind it. That switch is not moved up through a bus that has nothing else on it. A load is found through its bus
	- Every load, generator and battery behind the switch is a member, also a load that the user didn't assign. get_unassigned_load_warnings() in
	  microgridup_validation.py names such loads
	- When the switch of one microgrid lies behind the switch of another one, the lower microgrid sits inside the upper one, and the upper one holds
	  what is behind its switch and not behind the lower switch. A load assigned to the upper microgrid that lies behind the lower switch is an
	  error. Two microgrids whose switches enter the same bus overlap, and raise_for_loads_in_multiple_microgrids() in microgridup_validation.py
	  stops them. Neither can be made as assigned, because a load can be in one island only and one line or transformer enters a bus

	:param G: the partition graph, as _prepare_circuit() of microgridup_gui.py makes it
	:type G: networkx.DiGraph
	:param pairings: the loads that the user assigned to each microgrid, keyed by id ("mg0", "mg1", ...). The key "None" holds the loads in no
		microgrid
	:type pairings: dict
	:param omd: the circuit with the bus aliases of partition_omd(), as the page prepares it (see the docstring of this module)
	:type omd: dict
	:param switches: the switch that the user typed for each microgrid, keyed by id, as a name or as a list whose last name counts. A missing or an
		empty switch means that Load Grouping finds it
	:type switches: dict or None
	:return: the graph nodes of each microgrid, the top bus first, in the order of the ids
	:rtype: list
	'''
	# - The graph must be radial. nx.topological_sort() raises NetworkXUnfeasible on a cycle when its generator is read to the end
	try:
		list(nx.topological_sort(G))
	except nx.NetworkXUnfeasible as exc:
		raise CycleDetectedError('Load Grouping requires a circuit without cycles.') from exc
	if any(degree > 1 for _, degree in G.in_degree()):
		raise ValueError('Load Grouping requires a radial circuit. Use Manual for a circuit with multiple paths.')
	switches = switches or {}
	tree = _BusTree(omd, [])
	ordered = list(_ordered_pairings(pairings))
	# - The top bus of every microgrid, which its switch enters
	tops, switch_names = {}, {}
	for mg_id, loads in ordered:
		missing = [load for load in loads if load not in tree.load_bus]
		if missing:
			raise ValueError(f'Microgrid "{mg_id}" contains unknown loads: {missing}.')
		typed = _typed_switch(switches.get(mg_id))
		if typed:
			# - A typed switch takes the place of the bus where the loads meet, and every assigned load must be behind it
			if typed not in tree.entered_by:
				raise ValueError(f'The switch "{typed}" of the microgrid "{mg_id}" is not a line or transformer of the circuit. Check the name in its Switch '
					'input, or leave the input empty so that Load Grouping finds the switch.')
			tops[mg_id], switch_names[mg_id] = tree.entered_by[typed], typed
			outside = [load for load in loads if not tree.is_at_or_below(tree.load_bus[load], tops[mg_id])]
			if outside:
				subject = f'the load {_name_list(outside)}, which is' if len(outside) == 1 else f'the loads {_name_list(outside)}, which are'
				raise ValueError(f'The microgrid "{mg_id}" has {subject} not behind its switch "{typed}". Choose a switch upstream of all of its loads, or '
					'leave the Switch input empty so that Load Grouping finds the switch.')
		else:
			# - In a tree each load has one path up, so the lowest common bus is where the loads meet, also for a single load
			top = tree.lowest_common(tree.load_bus[load] for load in loads)
			if top is None:
				raise ValueError(f'Microgrid "{mg_id}" has no common upstream bus. Check for loads on different substations.')
			tops[mg_id] = top
			switch_names[mg_id] = tree.connections[top][0].get('name') if top in tree.connections else ''
	# - A load assigned to a microgrid that lies behind the switch of a microgrid inside it would be in the island of the inner microgrid
	for outer, outer_loads in ordered:
		for inner, _ in ordered:
			if tree.is_below(tops[inner], tops[outer]):
				behind = [load for load in outer_loads if tree.is_at_or_below(tree.load_bus[load], tops[inner])]
				if behind:
					one = len(behind) == 1
					loads, verb, pronoun = (f'the load {_name_list(behind)}', 'is', 'it') if one else (f'the loads {_name_list(behind)}', 'are', 'they')
					raise ValueError(
						f'The microgrid "{inner}" sits inside the microgrid "{outer}", and {loads} that you assigned to "{outer}" {verb} behind the switch '
						f'"{switch_names[inner]}" of "{inner}". In an outage {pronoun} {verb} in the island of "{inner}", so {pronoun} can\'t belong to '
						f'"{outer}". Assign {"it" if one else "them"} to "{inner}", or assign loads to the two microgrids that don\'t lie one behind the '
						'switch of the other.'
					)
	# - Every microgrid is everything behind its switch, apart from the microgrids inside it
	return [tree.members(tops[mg_id], cut=[tops[inner] for inner, _ in ordered if tree.is_below(tops[inner], tops[mg_id])]) for mg_id, _ in ordered]


def _typed_switch(switch):
	'''
	:param switch: the switch that the user typed for a microgrid, as a name, as a list whose last name counts, or None
	:type switch: str, list or None
	:return: the name of the switch, or '' when none is typed. A list gives its last name that isn't empty, as form_microgrids() reads it
	:rtype: str
	'''
	if isinstance(switch, (list, tuple)):
		switch = next((name for name in reversed(switch) if name), '')
	return switch or ''


def manual(pairings, gen_obs_existing):
	"""Use the specified loads and existing DERs without adding other objects on the same feeder."""
	parts = []
	for mg_id, loads in _ordered_pairings(pairings):
		devices = gen_obs_existing.get(mg_id, '').split(',')
		parts.append(list(loads) + [name.strip() for name in devices if name.strip()])
	return parts

##########################################################################################################################################
# - The switch that a method finds is one line or transformer, never one of several between the same two buses
##########################################################################################################################################

def move_switches_off_sets(omd, mg_groups, partition_method, switches=None, tree=None):
	'''
	Move every switch that a method found off a set of lines or transformers between the same two buses, to the nearest single line or transformer
	that leaves the microgrid as it is, and return the groups with their new top buses and the moves. The control step opens only the one line or
	transformer that a microgrid names as its switch, so the other objects of a set would keep the microgrid connected to the substation

	- A set is two or more lines or transformers that join the same two buses, e.g. the single-phase stubs through which the controls of a
	  capacitor bank measure the flow, or the regulators of three phases. The switch of a group is on a set when a set enters its top bus
	- The switch first moves up, to the line or transformer that enters the upper bus of the set. That bus holds nothing but control and
	  monitoring objects, the set is all that leaves it, and it is not a source bus, which no line or transformer enters
	- Otherwise it moves down, to the line or transformer that leaves the lower bus of the set. That bus holds nothing but control and monitoring
	  objects, and exactly one bus is below it
	- When the next connection is a set again, the switch goes on in the same direction under the same conditions. A switch that can move neither
	  up nor down is a ValueError that names the objects of the set
	- A move passes only buses without loads, generators, batteries, capacitors or branches, so the microgrid keeps its loads, its generation and
	  its capacitors, and the count of microgrids stays. Only the passed buses and the objects of the set change sides
	- A switch that the user typed in Load Grouping is not moved. raise_for_invalid_switches() in microgridup_validation.py stops a typed switch
	  that is one of a set, also in Manual and in the microgrids of a saved project

	:param omd: the circuit with the bus aliases of partition_omd(), as the page prepares it (see the docstring of this module)
	:type omd: dict
	:param mg_groups: the graph nodes of each microgrid, the top bus first, as Branch, Bottom-Up, Critical Loads and Load Grouping return them
	:type mg_groups: list
	:param partition_method: 'branch', 'bottomUp', 'criticalLoads' or 'loadGrouping', which words what the user can do when a switch can't move
	:type partition_method: str
	:param switches: the switch that the user typed for each microgrid of Load Grouping, keyed by id, in the form that load_grouping() takes. A
		group with a typed switch is not moved
	:type switches: dict or None
	:param tree: the bus tree of the same omd, when the caller has built it already, or None to build it here. get_count_partitions() moves the
		switches of every count with one tree, and the critical loads that its tree was built with play no part in a move
	:type tree: _BusTree or None
	:return: the groups, in which every moved group has its new top bus first, and a dict for every move with the id of the microgrid ("mg_id"), the
		objects of the set ("objects"), the upper and the lower bus of the set ("buses") and the new switch ("switch")
	:rtype: tuple
	'''
	switches = switches or {}
	if tree is None:
		tree = _BusTree(omd, [])
	moved_groups, moves = [], []
	for idx, group in enumerate(mg_groups):
		mg_id = f'mg{idx}'
		# - A group whose top bus a single line or transformer enters keeps its switch, and so does a group with a typed switch
		if _typed_switch(switches.get(mg_id)) or len(tree.connections.get(group[0], [])) < 2:
			moved_groups.append(group)
			continue
		top = group[0]
		set_names = [ob.get('name') for ob in tree.connections[top]]
		passed = _buses_passed_up(tree, top)
		if passed is not None:
			# - The passed buses join the group above its old top bus, each one followed by the control and monitoring objects on it, as members()
			#   lists them
			new_top = passed[-1]
			group = list(dict.fromkeys([name for bus in reversed(passed) for name in [bus] + tree.objects_on[bus]] + group))
		else:
			passed = _buses_passed_down(tree, top)
			if passed is None:
				remedy = {
					'branch': 'Choose another partition method.',
					'bottomUp': 'Choose another count of microgrids or another partition method.',
					'criticalLoads': 'Choose another count of microgrids, other critical loads or another partition method.',
					'loadGrouping': 'Assign other loads to the microgrid, or type a switch in its Switch input that is the only line or transformer between '
						'its two buses.',
				}[partition_method]
				raise ValueError(
					f'The switch of the microgrid "{mg_id}" would be one of the lines or transformers {_name_list(set_names)}, which '
					f'{"both" if len(set_names) == 2 else "all"} join the buses "{tree.parent[top]}" and "{top}". Opening one of them leaves the microgrid '
					'connected to the substation through the others, and no single line or transformer next to them can be its switch without changing the '
					f'microgrid. {remedy}'
				)
			# - The passed buses and the objects on them lead the group, because each passed bus has only the next one below it
			new_top = tree.children[passed[-1]][0]
			group = group[group.index(new_top):]
		moved_groups.append(group)
		moves.append({'mg_id': mg_id, 'objects': set_names, 'buses': [tree.parent[top], top], 'switch': tree.connections[new_top][0].get('name')})
	return moved_groups, moves


def get_count_partitions(G, critical_loads, partition_method, omd):
	'''
	Return the groups of every count of microgrids that Branch, Bottom-Up or Critical Loads makes on the circuit, with their switches moved as a
	preview moves them, for the list of counts of the page. microgridup_gui.py then forms and checks the microgrids of each count as a preview
	does, and offers the counts that pass

	- The groups of a count are those that the method returns for that count. Branch makes one count, its one answer. Bottom-Up leaves out the
	  counts of its rounds that would leave a critical load in no microgrid, which it refuses and get_bottom_up_missing_counts() names. Critical
	  Loads makes every count of its rounds
	- The switches of every count move with move_switches_off_sets(), with one tree for all counts, because a tree of IEEE 8500 takes about 0.2 s
	  to build. A count whose switch can't move gets the ValueError of that function in place of its groups

	:param G: the partition graph, as _prepare_circuit() of microgridup_gui.py makes it
	:type G: networkx.DiGraph
	:param critical_loads: the names of the critical loads
	:type critical_loads: list or tuple
	:param partition_method: "branch", "bottomUp" or "criticalLoads"
	:type partition_method: str
	:param omd: the circuit with the bus aliases of partition_omd(), as the page prepares it (see the docstring of this module)
	:type omd: dict
	:return: for every count, keyed by count from the most microgrids to the fewest, a tuple of the groups and the moves that
		move_switches_off_sets() returns, or the ValueError that it raised
	:rtype: dict
	'''
	tree = _BusTree(omd, critical_loads)
	source = tree.one_source(partition_method)
	# - The groups that the method returns for each count, as nx_group_branch(), nx_bottom_up_branch() and nx_critical_load_branch() return them
	if partition_method == 'branch':
		groups = nx_group_branch(G, critical_loads, omd)
		candidates = {len(groups): groups}
	elif partition_method == 'bottomUp':
		candidates = {count: [tree.members(top) for top in tops] for count, tops in _bottom_up_counts(tree, source).items()
			if not _critical_loads_left_out(tree, tops)}
	elif partition_method == 'criticalLoads':
		candidates = {count: [tree.members(top) for top in tops] for count, tops in _critical_loads_counts(tree, source, critical_loads).items()}
	else:
		microgridup_validation.raise_for_unknown_partition_method(partition_method)
		raise ValueError(f'{microgridup_validation.PARTITION_METHOD_NAMES[partition_method]} offers no counts of microgrids. Choose Branch, Bottom-Up or '
			'Critical Loads.')
	# - The switches of each count move as a preview moves them, and a switch that can't move gives its count the error of the preview
	partitions = {}
	for count, groups in candidates.items():
		try:
			partitions[count] = move_switches_off_sets(omd, groups, partition_method, tree=tree)
		except ValueError as error:
			partitions[count] = error
	return partitions


def _buses_passed_up(tree, top):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param top: the top bus of a group, which a set of lines or transformers enters
	:type top: str
	:return: the buses that the switch passes on its way up to the nearest single line or transformer, the highest last, which is the new top bus.
		None when the switch can't move up, because a bus above holds a load, a generator, a battery, a capacitor or a branch, or is a source bus
	:rtype: list or None
	'''
	passed = []
	bus = top
	while len(tree.connections[bus]) > 1:
		upper = tree.parent[bus]
		if upper in tree.sources or tree.children[upper] != [bus] or tree.power_objects_on[upper]:
			return None
		passed.append(upper)
		bus = upper
	return passed


def _buses_passed_down(tree, top):
	'''
	:param tree: the buses of the circuit
	:type tree: _BusTree
	:param top: the top bus of a group, which a set of lines or transformers enters
	:type top: str
	:return: the buses that the switch passes on its way down to the nearest single line or transformer, the top bus first. The one bus below the
		last of them is the new top bus. None when the switch can't move down, because a bus on the way holds a load, a generator, a battery or a
		capacitor, or has no bus or more than one bus below it
	:rtype: list or None
	'''
	passed = []
	bus = top
	while True:
		if len(tree.children[bus]) != 1 or tree.power_objects_on[bus]:
			return None
		passed.append(bus)
		bus = tree.children[bus][0]
		if len(tree.connections[bus]) == 1:
			return passed

##########################################################################################################################################
# - The groups of every method, and the microgrids made from them
##########################################################################################################################################

def form_mg_groups(G, CRITICAL_LOADS, algo, algo_params={}):
	'''
	Generate the groups of mgs of a partition method. algo must be one of ["branch", "bottomUp", "criticalLoads", "loadGrouping", "manual"], and any
	other name is a ValueError that names it

	- Branch, Bottom-Up and Critical Loads take the param "omd", the circuit with the bus aliases of partition_omd() as the page prepares it, and
	  walk the feeder of its one source that feeds loads. Bottom-Up and Critical Loads also take the param "num_mgs", the count of microgrids, which
	  must be one of the counts that get_count_partitions() lists for the method
	- Load Grouping takes the params "omd" and "pairings", the loads that the user assigned to every microgrid, and the optional param "switch", the
	  switches that the user typed
	- Manual takes the params "pairings" and "gen_obs_existing", the loads and the existing generation that the user typed for every microgrid
	'''
	microgridup_validation.raise_for_unknown_partition_method(algo)
	if algo == 'manual': # Manual partitioning bypasses networkx completely.
		return manual(algo_params['pairings'], algo_params['gen_obs_existing'])
	if algo == 'loadGrouping':
		return load_grouping(G, algo_params['pairings'], algo_params['omd'], algo_params.get('switch'))
	if algo == 'branch':
		return nx_group_branch(G, CRITICAL_LOADS, algo_params['omd'])
	if algo == 'bottomUp':
		return nx_bottom_up_branch(G, CRITICAL_LOADS, algo_params['num_mgs'], algo_params['omd'])
	return nx_critical_load_branch(G, CRITICAL_LOADS, algo_params['num_mgs'], algo_params['omd'])

def nx_out_edges(G, sub_nodes):
	'''Find edges connect sub_nodes to rest of graph. Helper to form_microgrids().'''
	mg1 = G.subgraph(sub_nodes)
	out_edges = []
	for n in mg1.nodes():
		out_preds = [(x,n) for x in G.predecessors(n) if x not in mg1]
		# out_succ = [(n,x) for x in G.successors(n) if x not in mg1] # Thomas 8/9/24: our current partitioning algos operate on the assumption that a single point of connection to the rest of the circuit exists 'before' the mg when sorted topologically. Out edges may exist 'after' the mg, but should only be considered in the control module.
		# out_edges.extend(out_succ)
		out_edges.extend(out_preds)
	out_edges.sort()
	return out_edges

def _receiving_buses(ob):
	"""All buses behind terminal 1, including additional transformer windings."""
	if ob.get('!PRIMARY_OPEN'):
		return []
	if 'to' in ob:
		buses = [ob['to']]
		while f'to{len(buses) + 1}' in ob:
			buses.append(ob[f'to{len(buses) + 1}'])
		return buses
	buses = _parse_bus_field(ob.get('bus2') or ob.get('buses') or ob.get('bus'))
	return buses[1:] if len(buses) > 1 else buses


def get_edge_name(fr, to, omd_list):
	'''Get an edge name using (fr,to) in the omd_list. Helper to form_microgrids().'''
	edges = [ob.get('name') for ob in omd_list if ob.get('from') == fr and to in _receiving_buses(ob)]
	if len(edges) > 0:
		return edges[0]
	# When the group starts with a load or DER, the graph edge to the
	# object is not a device. Find the line or transformer feeding its bus.
	for ob in omd_list:
		kind, _, name = ob.get('object', '').partition('.')
		if kind not in ('line', 'transformer'):
			continue
		if fr in _receiving_buses(ob):
			return ob.get('name') or name
	# If still not found, raise error.
	raise SwitchNotFoundError(f'Selected partitioning method produced invalid results. No valid switch found between {fr} and {to}. Please change partitioning parameter(s).')

def form_microgrids(G, MG_GROUPS, omd, switch_dict=None, gen_bus_dict=None, mg_name_dict=None):
	'''
	Generate microgrid data structure from a networkx graph, group of mgs, and omd.
	Optional parameters switch and gen_bus may be supplied when loadGrouping or manual partitioning is used.
	'''
	omd_list = list(omd.values())
	bus_names = {ob['name']: ob['!BUS_NAME'] for ob in omd_list if '!BUS_NAME' in ob}
	# - The first load, generator or battery of each name. The generation bus of a group is read from it, so the omd isn't searched once for every
	#   node of every group
	first_device_by_name = {}
	for ob in omd_list:
		if ob.get('object') in ('load', 'generator', 'storage'):
			first_device_by_name.setdefault(ob.get('name'), ob)
	all_mgs = [
		(M_ID, MG_GROUP, MG_GROUP[0], nx_out_edges(G, MG_GROUP))
		for (M_ID, MG_GROUP) in enumerate([list(x) for x in MG_GROUPS])
	]
	MICROGRIDS = {}
	for idx in range(len(all_mgs)):
		M_ID, MG_GROUP, TREE_ROOT, BORDERS = all_mgs[idx]
		mg_name = (mg_name_dict or {}).get(f'mg{M_ID}') or f'mg{M_ID}'
		if mg_name in MICROGRIDS:
			raise ValueError(f'Duplicate microgrid name "{mg_name}". Choose unique names, including default names.')
		# Determine the switch(s) for borders, but be tolerant if get_edge_name raises
		if switch_dict and switch_dict.get(f'mg{M_ID}') not in (None, [''], ''):
			this_switch = switch_dict[f'mg{M_ID}']
		else:
			this_switch = []
			for swedge in BORDERS:
				try:
					this_switch.append(get_edge_name(swedge[0], swedge[1], omd_list))
				except SwitchNotFoundError as e:
					print(f'Error: {e}')
		# Normalize switch if it's a list.
		if this_switch and isinstance(this_switch, list):
			this_switch = this_switch[-1] if this_switch[-1] else this_switch[0]
		# Determine gen_bus: allow explicit gen_bus_dict override first
		if gen_bus_dict and gen_bus_dict.get(f'mg{M_ID}') not in (None, ''):
			this_gen_bus = gen_bus_dict[f'mg{M_ID}']
		else:
			# Infer gen bus for all objects in MG_GROUP by looking at their 'parent' fields in omd_list. Gen bus = parent of first object in MG_GROUP to have a parent. Note that buses do not have parents.
			parent_buses = set()
			for name in MG_GROUP:
				# Find matching object in omd_list.
				ob = first_device_by_name.get(name)
				if ob is not None:
					# loads/generators/storage often have 'parent' or 'bus1'
					parent = ob.get('parent') or ob.get('bus') or ob.get('bus1') or ob.get('parent_bus')
					if parent:
						# Strip phase suffix if present (e.g., 'reg0_end.1' -> 'reg0_end')
						parent_buses.add(str(parent).split('.')[0])
			# If exactly one parent bus and it's not empty, prefer that as gen_bus.
			if len(parent_buses) == 1:
				this_gen_bus = list(parent_buses)[0]
			else:
				# Fallback to TREE_ROOT (sometimes problematic).
				this_gen_bus = TREE_ROOT
			this_gen_bus = bus_names.get(this_gen_bus, this_gen_bus)
		# - The members of the group as a set, because a test against the list would read the whole list for every object of the omd
		members = set(MG_GROUP)
		# MICROGRIDS[f'mg{M_ID}'] = {
		MICROGRIDS[mg_name] = {
			'loads': [ob.get('name') for ob in omd_list if ob.get('name') in members and ob.get('object') == 'load'],
			'switch': this_switch,
			'gen_bus': this_gen_bus,
			'gen_obs_existing': [ob.get('name') for ob in omd_list if ob.get('name') in members and ob.get('object') in ('generator','storage')]
		}
	# Validation checks.
	for mg_name, mg in MICROGRIDS.items():
		if not mg.get('switch'):
			msg = f'Partitioning method produced microgrid "{mg_name}" with no switch. Please choose a different partitioning method or change other partitioning parameters.'
			print(msg)
			raise SwitchNotFoundError(msg)
		if not mg.get('loads'):
			msg = f'Partitioning method produced microgrid "{mg_name}" with no loads. Please choose a different partitioning method or ensure each microgrid has at least one load.'
			print(msg)
			raise ValueError(msg)
	return MICROGRIDS


def _tests():
	from tests.smoke_gen_mgs import check_gen_mgs
	return check_gen_mgs()


if __name__ == '__main__':
	_tests()
