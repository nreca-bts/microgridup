"""Keep user-assigned islands aligned with feeder topology and per-island inputs."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import networkx as nx
from omf.solvers.opendss import dssConvert, get_obj_by_name

import microgridup_gen_mgs as partition
import microgridup_validation as validation
from microgridup_gui import _get_microgrids


FIXTURES = Path(__file__).resolve().parent / 'fixtures'


class LoadGroupingTests(unittest.TestCase):
	def setUp(self):
		# The airport is listed on the second substation but is the user's first island.
		self.graph = nx.DiGraph([
			('north', 'n1'), ('n1', 'hospital'), ('n1', 'clinic'),
			('south', 's1'), ('s1', 'airport'), ('s1', 'pv'),
		])
		self.omd = {
			1: {'object': 'line', 'name': 'n_feeder', 'from': 'north', 'to': 'n1'},
			2: {'object': 'line', 'name': 's_feeder', 'from': 'south', 'to': 's1'},
			3: {'object': 'load', 'name': 'airport', 'parent': 's1'},
			4: {'object': 'load', 'name': 'hospital', 'parent': 'n1'},
			5: {'object': 'load', 'name': 'clinic', 'parent': 'n1'},
			6: {'object': 'generator', 'name': 'pv', 'parent': 's1'},
		}

	def test_group_ids_follow_user_order_across_substations(self):
		pairings = {'mg1': ['clinic', 'hospital'], 'mg0': ['airport'], 'None': []}
		groups = partition.form_mg_groups(self.graph, [], 'loadGrouping', {'pairings': pairings, 'omd': self.omd})
		islands = partition.form_microgrids(self.graph, groups, self.omd,
			mg_name_dict={'mg0': 'aviation', 'mg1': 'medical'})
		self.assertEqual(islands['aviation'], {'loads': ['airport'], 'switch': 's_feeder',
			'gen_bus': 's1', 'gen_obs_existing': ['pv']})
		self.assertEqual(islands['medical']['loads'], ['hospital', 'clinic'])
		self.assertEqual(islands['medical']['switch'], 'n_feeder')
		self.assertIn('None', pairings)

	def test_reject_assignments_before_expanding_the_subtree(self):
		for loads, problem in [(['airport', 'hospital'], 'substations'), (['airport', 'missing'], 'missing'),
		                       (['missing'], 'missing'), ([], 'no loads')]:
			with self.subTest(loads=loads), self.assertRaisesRegex(ValueError, problem):
				partition.form_mg_groups(self.graph, [], 'loadGrouping', {'pairings': {'mg0': loads}, 'omd': self.omd})

	def test_mackelroy_groups_expand_only_below_the_nearest_shared_bus(self):
		params = {'pairings': {'mg0': ['load_1006', 'load_1007'], 'mg1': ['load_2008', 'load_2009']}}
		islands = _get_microgrids(['load_1006', 'load_2008'], 'loadGrouping', 2,
			str(FIXTURES / 'mackelroy.dss'), json.dumps(params))
		self.assertEqual(islands['mg0']['switch'], 'l_1005_1006')
		self.assertEqual(set(islands['mg0']['loads']), {f'load_{i}' for i in range(1006, 1018)})
		self.assertEqual(islands['mg1']['switch'], 'l_2006_2007')
		self.assertEqual(set(islands['mg1']['loads']), {'load_2008', 'load_2009'})

	def test_load_grouping_rejects_non_radial_feeders(self):
		self.graph.add_edge('south', 'n1')
		with self.assertRaisesRegex(ValueError, 'radial'):
			partition.load_grouping(self.graph, {'mg0': ['hospital']}, self.omd)
		self.graph.add_edge('n1', 'north')
		with self.assertRaises(partition.CycleDetectedError):
			partition.load_grouping(self.graph, {'mg0': ['hospital']}, self.omd)

	def test_missing_id_does_not_shift_overrides(self):
		for method in ('manual', 'loadGrouping'):
			with self.subTest(method=method), self.assertRaisesRegex(ValueError, 'mg0'):
				partition.form_mg_groups(self.graph, [], method,
					{'pairings': {'mg1': ['airport']}, 'gen_obs_existing': {'mg1': ''}, 'omd': self.omd})

	def test_duplicate_custom_and_default_name_cannot_overwrite_a_group(self):
		with self.assertRaisesRegex(ValueError, 'mg1'):
			partition.form_microgrids(self.graph, [['airport'], ['hospital']], self.omd,
				mg_name_dict={'mg0': 'mg1', 'mg1': ''})


class TransformerSwitchTests(unittest.TestCase):
	def test_load_only_groups_use_their_feeding_transformer(self):
		# - Manual is exactly what the user typed, so every load, generator and battery behind the transformer is typed. Critical Loads makes
		#   everything behind its switch a member, and its switch moves up from the transformer through the bus 633, which has nothing else on it
		for fixture, method, loads, generators, bus, switch in [
			('lehigh_base_phased.dss', 'criticalLoads', ['634a_data_center', '634b_radar', '634c_atc_tower'], 'solar_634_existing,battery_634_existing', '634', 'line.632633'),
			('lehigh_base_phased.dss', 'manual', ['634a_data_center', '634b_radar', '634c_atc_tower'], 'solar_634_existing,battery_634_existing', '634', 'transformer.xfm1'),
			('mackelroy.dss', 'manual', ['load_1006'], '', 't_bus1006_l', 'transformer.t_1006'),
		]:
			with self.subTest(fixture=fixture, method=method):
				path = str(FIXTURES / fixture)
				params = {'pairings': {'mg0': loads}, 'gen_obs_existing': {'mg0': generators}}
				island = _get_microgrids(loads[:1], method, 1, path, json.dumps(params))['mg0']
				self.assertEqual(island['loads'], loads)
				self.assertEqual(island['gen_obs_existing'], [name for name in generators.split(',') if name])
				self.assertEqual(island['gen_bus'], bus)
				# Use the same object resolution as the controller's open/close commands.
				device = get_obj_by_name(island['switch'], dssConvert.dssToTree(path), cmd='new')
				self.assertEqual(device['object'], switch)

	def test_manual_existing_der_whitespace_and_explicit_switch(self):
		params = {'pairings': {'mg0': ['634a_data_center', '634b_radar', '634c_atc_tower']},
			'gen_obs_existing': {'mg0': 'solar_634_existing, battery_634_existing'},
			'switch': {'mg0': '632633'}}
		island = _get_microgrids(['634a_data_center'], 'manual', 1,
			str(FIXTURES / 'lehigh_base_phased.dss'), json.dumps(params))['mg0']
		self.assertEqual(island['gen_obs_existing'], ['solar_634_existing', 'battery_634_existing'])
		self.assertEqual(island['switch'], '632633')
		# - Manual stops a load behind the switch that the user didn't type
		params['pairings']['mg0'] = ['634a_data_center']
		with self.assertRaisesRegex(ValueError, 'The loads "634b_radar", "634c_atc_tower" are behind the switch "632633"'):
			_get_microgrids(['634a_data_center'], 'manual', 1, str(FIXTURES / 'lehigh_base_phased.dss'), json.dumps(params))

	def test_transformer_match_uses_whole_secondary_bus_name(self):
		devices = [
			{'object': 'transformer.other', 'buses': '[primary.1,bus10.1]'},
			{'object': 'transformer.correct', 'buses': ['primary.1', 'bus1.1']},
		]
		self.assertEqual(partition.get_edge_name('bus1', 'meter', devices), 'correct')
		with self.assertRaises(partition.SwitchNotFoundError):
			partition.get_edge_name('bus', 'meter', devices)


class AutomaticBoundaryTests(unittest.TestCase):
	def test_long_radial_feeder_and_a_cycle_near_its_end(self):
		graph = nx.path_graph(2400, create_using=nx.DiGraph)
		self.assertEqual(partition.topological_sort(graph), list(range(2400)))
		graph.add_edge(2399, 2397)
		with self.assertRaisesRegex(partition.CycleDetectedError, '2397, 2398, 2399'):
			partition.topological_sort(graph)

	def test_mackelroy_with_every_meter_critical_keeps_the_same_boundaries(self):
		# - The microgrids sit side by side, one behind each feeder breaker, and each holds every load behind its switch
		path = str(FIXTURES / 'mackelroy.dss')
		critical = [row['object'].split('.', 1)[1] for row in dssConvert.dssToTree(path)
			if row.get('!CMD') == 'new' and row.get('object', '').startswith('load.')]
		groups = _get_microgrids(critical, 'criticalLoads', 3, path, '{}')
		self.assertEqual({mg['switch'] for mg in groups.values()}, {'cb_101', 'cb_201', 'cb_301'})
		self.assertCountEqual([name for mg in groups.values() for name in mg['loads']], critical)
		self.assertEqual(sorted(len(mg['loads']) for mg in groups.values()), [15, 44, 135])

	def test_critical_meters_on_one_bus_cannot_be_separate_islands(self):
		from microgridup_gui import get_partition_counts

		path = str(FIXTURES / 'lehigh_base_phased.dss')
		omd = dssConvert.dssToOmd(path, '', write_out=False)
		same_bus = ['634a_data_center', '634b_radar', '634c_atc_tower']
		for other, counts in (([], [1]), (['611_runway'], [1, 2])):
			with self.subTest(other=other):
				critical = same_bus + other
				# - The count of one microgrid for each critical meter is not offered, and asking for it is refused
				self.assertEqual(get_partition_counts(path, 'criticalLoads', critical)['counts'], counts)
				with self.assertRaisesRegex(ValueError, f"Critical Loads can't make {len(critical)} microgrids on this circuit"):
					_get_microgrids(critical, 'criticalLoads', len(critical), path, '{}')
				groups = _get_microgrids(critical, 'criticalLoads', 1 + len(other), path, '{}')
				validation.raise_for_invalid_microgrids(groups, omd)
				self.assertEqual(len(groups), 1 + len(other))
				island = next(mg for mg in groups.values() if mg['gen_bus'] == '634')
				self.assertEqual(island['switch'], '632633')
				self.assertCountEqual(island['loads'], same_bus)
				self.assertCountEqual([load for mg in groups.values() for load in mg['loads']], critical)

	def test_load_and_bus_names_are_distinct_even_on_different_feeders(self):
		with TemporaryDirectory() as tmp:
			path = Path(tmp, 'overlap.dss')
			for left, right in (('east', 'west'), ('west', 'east')):
				path.write_text(f'''clear
new circuit.example bus1=src basekv=12.47
new line.trunk bus1=src bus2=main
new line.a bus1=main bus2=east
new line.b bus1=main bus2=west
new load.{left} bus1=east phases=3 kv=12.47 kw=90 pf=1
new load.{right} bus1=west phases=3 kv=12.47 kw=60 pf=1
makebuslist
setbusxy bus=src x=-71 y=42
setbusxy bus=main x=-71.001 y=42.001
setbusxy bus=east x=-71.002 y=42.002
setbusxy bus=west x=-71.003 y=42.003
''')
				for method in ('bottomUp', 'criticalLoads', 'loadGrouping'):
					with self.subTest(method=method, left=left):
						params = {'pairings': {'mg0': [left], 'mg1': [right]}} if method == 'loadGrouping' else {}
						groups = _get_microgrids([left, right], method, 2, str(path), json.dumps(params))
						self.assertCountEqual([(mg['switch'], mg['gen_bus'], mg['loads']) for mg in groups.values()],
							[('a', 'east', [left]), ('b', 'west', [right])])

	def test_critical_method_recognizes_case_variants_of_dss_names(self):
		path = str(FIXTURES / 'lehigh_base_phased.dss')
		loads = ['634a_data_center', '611_runway']
		groups = _get_microgrids([name.upper() for name in loads], 'criticalLoads', 2, path, '{}')
		self.assertEqual({load for mg in groups.values() for load in mg['loads']}, set(loads) | {'634b_radar', '634c_atc_tower'})

	def test_non_electrical_nodes_do_not_reorder_island_ids_between_preview_and_run(self):
		# The preview drops unconnected non-electrical objects. Submitting
		# the same feeder still has to assign the same overrides by mg id.
		graph = nx.DiGraph([('9', '3'), ('9', '4'), ('3', '2'), ('4', '1')])
		omd = {1: {'object': 'line', 'name': 'l3', 'from': '9', 'to': '3'}, 2: {'object': 'line', 'name': 'l4', 'from': '9', 'to': '4'},
			3: {'object': 'load', 'name': '2', 'parent': '3'}, 4: {'object': 'load', 'name': '1', 'parent': '4'}}
		def critical_groups():
			return partition.form_mg_groups(graph, ['2', '1'], 'criticalLoads', {'num_mgs': 2, 'omd': omd})
		preview = critical_groups()
		self.assertEqual(preview, [['3', '2'], ['4', '1']])
		graph.add_nodes_from(str(node) for node in range(10, 23))
		omd.update({node: {'object': 'linecode', 'name': str(node)} for node in range(10, 23)})
		self.assertEqual(critical_groups(), preview)

	def test_minimum_of_one_does_not_merge_wizard_feeders_through_the_source(self):
		path = str(FIXTURES / 'wizard_base_3mg.dss')
		tree = dssConvert.dssToTree(path)
		critical = [row['object'].split('.', 1)[1] for row in tree
			if row.get('!CMD') == 'new' and row.get('object', '').startswith('load.')]
		feeders = {row['object'].split('.', 1)[1] for row in tree
			if row.get('object', '').startswith('line.') and row['bus1'].split('.')[0] == 'sub_bus'}
		self.assertGreater(len(feeders), 1)
		for method in ('bottomUp', 'criticalLoads'):
			with self.subTest(method=method):
				name = {'bottomUp': 'Bottom-Up', 'criticalLoads': 'Critical Loads'}[method]
				with self.assertRaisesRegex(ValueError, f"{name} can't make 1 microgrid on this circuit. The only count it offers is {len(feeders)}."):
					_get_microgrids(critical, method, 1, path, '{}', is_wizard_circuit=True)
				groups = _get_microgrids(critical, method, len(feeders), path, '{}', is_wizard_circuit=True)
				self.assertEqual({mg['switch'] for mg in groups.values()}, feeders)
				self.assertCountEqual([load for mg in groups.values() for load in mg['loads']], critical)

	def test_bare_spur_cannot_create_an_empty_island_or_hide_a_valid_trunk(self):
		with TemporaryDirectory() as tmp:
			path = Path(tmp, 'spare.dss')
			path.write_text("""clear
new circuit.example bus1=src basekv=12.47
new line.trunk bus1=src bus2=main
new line.a bus1=main bus2=east
new line.b bus1=main bus2=west
new line.c bus1=main bus2=spare
new load.school bus1=east phases=3 kv=12.47 kw=90 pf=1
new load.clinic bus1=west phases=3 kv=12.47 kw=60 pf=1
makebuslist
setbusxy bus=src x=-71 y=42
setbusxy bus=main x=-71.001 y=42.001
setbusxy bus=east x=-71.002 y=42.002
setbusxy bus=west x=-71.003 y=42.003
setbusxy bus=spare x=-71.004 y=42.004
""")
			for count, expected in [(1, {'trunk'}), (2, {'a', 'b'})]:
				with self.subTest(count=count):
					groups = _get_microgrids(['clinic', 'school'], 'bottomUp', count, str(path), '{}')
					self.assertEqual({mg['switch'] for mg in groups.values()}, expected)
					self.assertCountEqual([load for mg in groups.values() for load in mg['loads']], ['clinic', 'school'])

	def test_line_names_do_not_hide_buses_or_create_islands_on_unused_spurs(self):
		with TemporaryDirectory() as tmp:
			path = Path(tmp, 'same-names.dss')
			path.write_text('''clear
new circuit.example bus1=source basekv=12.47
new line.east bus1=source bus2=east
new line.west bus1=source bus2=west
new line.spare bus1=source bus2=spare
new line.stub bus1=spare bus2=stub
new load.school bus1=east phases=3 kv=12.47 kw=90 pf=1
new load.clinic bus1=west phases=3 kv=12.47 kw=60 pf=1
makebuslist
setbusxy bus=source x=-71 y=42
setbusxy bus=east x=-71.002 y=42.002
setbusxy bus=west x=-71.003 y=42.003
setbusxy bus=spare x=-71.004 y=42.004
setbusxy bus=stub x=-71.005 y=42.005
''')
			for method in ('branch', 'bottomUp'):
				with self.subTest(method=method):
					groups = _get_microgrids(['clinic', 'school'], method, 2, str(path), '{}')
					self.assertCountEqual([(mg['switch'], mg['gen_bus'], mg['loads']) for mg in groups.values()],
						[('east', 'east', ['school']), ('west', 'west', ['clinic'])])


class InactiveBranchTests(unittest.TestCase):
	def test_partition_and_outage_suggestions_use_the_energized_feeder(self):
		from microgridup_validation import get_suggested_outage_locations

		source = FIXTURES / 'wizard_base_3mg.dss'
		# A disabled parallel line precedes reg0. The open cross-tie to reg1
		# would give reg0_end a second parent if counted as a closed branch.
		spares = ('new line.spare bus1=sub_bus bus2=reg0_end enabled=no\n'
			'new line.tie bus1=reg1_end bus2=reg0_end\nopen line.tie 1\n')
		with TemporaryDirectory() as tmp:
			path = Path(tmp) / 'ties.dss'
			text = source.read_text()
			start = text.index('new object=line.reg0 ')
			path.write_text(text[:start] + spares + text[start:])
			critical = ['634a_data_center']
			params = json.dumps({'pairings': {'mg0': ['634a_data_center', '634b_radar', '634c_atc_tower']},
				'gen_obs_existing': {'mg0': 'solar_634_existing,battery_634_existing'}})
			for method in ('manual', 'loadGrouping'):
				with self.subTest(method=method):
					mg = _get_microgrids(critical, method, 1, str(path), params)['mg0']
					self.assertEqual(mg['switch'], 'reg0')
			self.assertEqual(get_suggested_outage_locations(str(path)), get_suggested_outage_locations(str(source)))

	def test_controller_does_not_assign_meters_across_an_open_tie(self):
		from microgridup_control import get_all_mg_elements

		source = FIXTURES / 'wizard_base_3mg.dss'
		tie = '\nnew line.tie bus1=reg1_end bus2=reg0_end\nopen line.tie 1\n'
		hospital = {'switch': 'reg1', 'gen_bus': 'reg1_end', 'loads': ['675a_hospital']}
		with TemporaryDirectory() as tmp:
			path = Path(tmp) / 'tie.dss'
			path.write_text(source.read_text() + tie)
			elements = get_all_mg_elements(str(path), {'hospital': hospital})['hospital']
			self.assertIn('675a_hospital', elements)
			self.assertNotIn('634a_data_center', elements)


class ControllerIslandTests(unittest.TestCase):
	def test_nested_switches_keep_map_and_monitor_owners_separate(self):
		from microgridup_control import get_all_mg_elements, precompute_mg_element_mapping

		path = str(FIXTURES / 'lehigh_base_phased.dss')
		mgs = {
			'east': {'switch': '671692', 'gen_bus': '675', 'loads': ['675a_hospital']},
			'west': {'switch': '650632', 'gen_bus': '634', 'loads': ['634a_data_center']},
		}
		elements = get_all_mg_elements(path, mgs)
		self.assertTrue({'675', '675a_hospital', 'cap1', 'solar_675_existing'} <= elements['east'])
		self.assertTrue({'634', '634a_data_center', 'xfm1', 'battery_634_existing'} <= elements['west'])
		self.assertEqual(elements['west'] & elements['east'], set())
		self.assertEqual(precompute_mg_element_mapping(path, mgs, None)['675a_hospital'], 'east')

	def test_reversed_switch_keeps_the_same_island(self):
		from microgridup_control import get_all_mg_elements

		source = FIXTURES / 'lehigh_base_phased.dss'
		mgs = {'west': {'switch': '632633', 'gen_bus': '634', 'loads': ['634a_data_center']}}
		with TemporaryDirectory() as tmp:
			path = Path(tmp) / 'reversed.dss'
			path.write_text(source.read_text().replace('bus1=632.1 bus2=633.1', 'bus1=633.1 bus2=632.1'))
			expected = get_all_mg_elements(str(source), mgs)
			self.assertEqual(get_all_mg_elements(str(path), mgs), expected)

	def test_switch_lookup_does_not_match_a_prefix_or_empty_name(self):
		from microgridup_control import get_first_nodes_of_mgs

		tree = [{'object': 'line.reg10', 'bus2': 'other.1'},
			{'object': 'transformer.reg1', 'buses': '[source.1,clinic.1]'}]
		mgs = {'medical': {'switch': ['reg1', '']}, 'manual': {'switch': '', 'gen_bus': 'backup'}}
		self.assertEqual(get_first_nodes_of_mgs(tree, mgs), {'medical': 'clinic', 'manual': 'backup'})

	def test_missing_bus_falls_back_to_immutable_manual_assignments(self):
		from microgridup_control import get_all_mg_elements

		path = str(FIXTURES / 'lehigh_base_phased.dss')
		mgs = {'west': {'switch': 'missing', 'gen_bus': 'backup', 'loads': ('clinic',),
			'gen_obs_existing': ('battery',)}}
		self.assertEqual(get_all_mg_elements(path, mgs)['west'], {'backup', 'clinic', 'battery'})
