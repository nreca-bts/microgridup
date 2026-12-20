"""Check the partition methods on Lehigh and the circuit built on the page, through the page's own path, and the rules of each method."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup_gen_mgs as partition
import microgridup_gui as gui
import microgridup_validation as validation


FIXTURES = Path(__file__).resolve().parent / 'fixtures'
LEHIGH = FIXTURES / 'lehigh_base_phased.dss'
WIZARD = FIXTURES / 'wizard_base_3mg.dss'
CRITICAL = json.loads((FIXTURES / 'test_params.json').read_text())['crit_loads']
CASES = json.loads((FIXTURES / 'partition_cases.json').read_text())['cases']
# - The end of a count list whose counts were all checked in time
CHECKED = {'checked': True, 'checkLimitSeconds': gui.PARTITION_COUNT_TIME_LIMIT_S}


def summary(microgrids):
	'''
	:param microgrids: the microgrids keyed by name, as form_microgrids() makes them
	:type microgrids: dict
	:return: the switch and the sorted loads of every microgrid, sorted by switch
	:rtype: list
	'''
	return sorted((mg['switch'], sorted(mg['loads'])) for mg in microgrids.values())


class FixtureCaseTests(unittest.TestCase):
	'''The cases of tests/fixtures/partition_cases.json, with the critical loads of tests/fixtures/test_params.json'''

	def test_every_case_gives_its_counts_microgrids_and_warnings(self):
		for case in CASES:
			path = str({'lehigh': LEHIGH, 'wizard': WIZARD}[case['circuit']])
			is_wizard_circuit = case['circuit'] == 'wizard'
			method = case['method']
			with self.subTest(circuit=case['circuit'], method=method, params=case.get('params')):
				if method in ('branch', 'bottomUp', 'criticalLoads'):
					# - The counts that the dropdown offers, and the smallest count that it doesn't offer is refused
					counts = gui.get_partition_counts(path, method, CRITICAL)['counts']
					self.assertEqual(counts, sorted(case['counts']))
					if method != 'branch':
						missing = min(set(range(1, max(counts) + 2)) - set(counts))
						with self.assertRaisesRegex(ValueError, f'can\'t make {missing} microgrid'):
							gui._make_microgrids(path, method, CRITICAL, missing, '{}', is_wizard_circuit)
					microgrids, circuit, warnings = gui._make_microgrids(path, method, CRITICAL, case.get('num_mgs') or 0, '{}', is_wizard_circuit)
					self.assertEqual(warnings, [])
				else:
					params = json.dumps(case['params'])
					microgrids, circuit, warnings = gui._make_microgrids(path, method, CRITICAL, 0, params, is_wizard_circuit)
					warnings += (validation.get_outside_load_warnings(microgrids, circuit) + validation.get_no_critical_load_warnings(microgrids, CRITICAL)
						+ validation.get_buses_without_coordinates_warnings(circuit))
					self.assertEqual(warnings, case['warnings'])
				self.assertEqual(microgrids, case['MICROGRIDS'])


class BranchTests(unittest.TestCase):
	def setUp(self):
		self.circuit, self.omd, self.G = gui._prepare_circuit(str(LEHIGH))

	def groups(self, omd, critical):
		return partition.form_microgrids(self.G, partition.form_mg_groups(self.G, critical, 'branch', {'omd': omd}), omd)

	def test_a_critical_load_on_a_side_branch_above_the_split_bus_gets_a_microgrid_of_that_branch(self):
		omd = dict(self.omd)
		# - A service transformer is never a branch, so the split bus stays 632, and the critical load behind it gets a microgrid of its own
		omd['side'] = {'object': 'transformer', 'name': 'side', 'from': 'rg60', 'to': 'side_bus', 'kvs': '[4.16,0.48]'}
		omd['side_load'] = {'object': 'load', 'name': 'side_load', 'parent': 'side_bus'}
		self.G.add_edges_from([('rg60', 'side_bus'), ('side_bus', 'side_load')])
		microgrids = self.groups(omd, CRITICAL + ['side_load'])
		self.assertEqual([mg['switch'] for mg in microgrids.values()], ['side', '632633', '632645', '632670'])
		self.assertEqual(microgrids['mg0']['loads'], ['side_load'])

	def test_a_critical_load_with_no_line_above_it_gets_the_transformer_that_enters_its_bus(self):
		# - Only the substation transformer "sub" lies between the bus 650 and the source, so it is the switch of the front microgrid
		omd = dict(self.omd)
		omd['load_650'] = {'object': 'load', 'name': 'load_650', 'parent': '650'}
		self.G.add_edge('650', 'load_650')
		microgrids = self.groups(omd, CRITICAL + ['load_650'])
		self.assertEqual([mg['switch'] for mg in microgrids.values()], ['sub', '632633', '632645', '632670'])
		self.assertEqual(microgrids['mg0']['loads'], ['load_650'])

	def test_a_critical_load_on_the_source_bus_is_an_error(self):
		omd = dict(self.omd)
		omd['load_src'] = {'object': 'load', 'name': 'load_src', 'parent': 'sourcebus'}
		self.G.add_edge('sourcebus', 'load_src')
		with self.assertRaises(ValueError) as error:
			partition.form_mg_groups(self.G, CRITICAL + ['load_src'], 'branch', {'omd': omd})
		self.assertEqual(str(error.exception), 'The critical load "load_src" is on the source bus "sourcebus", so Branch can\'t place a switch in front of '
			'it. This is probably a modeling error in the circuit file. Check how it is connected, or untick it as critical.')

	def test_a_transformer_without_voltages_is_an_error(self):
		omd = {key: (dict(ob, kvs='') if ob.get('name') == 'xfm1' else ob) for key, ob in self.omd.items()}
		with self.assertRaisesRegex(ValueError, 'Branch can\'t read the voltages of the transformer "xfm1".'):
			partition.form_mg_groups(self.G, CRITICAL, 'branch', {'omd': omd})


class CountTests(unittest.TestCase):
	def test_lehigh_offers_its_counts_and_refuses_the_others_by_name(self):
		self.assertEqual(gui.get_partition_counts(str(LEHIGH), 'bottomUp', CRITICAL), {'counts': [1, 3, 4, 5], 'missing': [], 'dropped': [], **CHECKED})
		self.assertEqual(gui.get_partition_counts(str(LEHIGH), 'criticalLoads', CRITICAL), {'counts': [1, 3], 'missing': [], 'dropped': [], **CHECKED})
		self.assertEqual(gui.get_partition_counts(str(LEHIGH), 'branch', CRITICAL), {'counts': [3], 'missing': [], 'dropped': [], **CHECKED})
		with self.assertRaises(ValueError) as error:
			gui._get_microgrids(CRITICAL, 'bottomUp', 2, str(LEHIGH), '{}')
		self.assertEqual(str(error.exception), 'Bottom-Up can\'t make 2 microgrids on this circuit. Choose one of the counts it offers, which are 5, 4, '
			'3 or 1.')
		with self.assertRaisesRegex(ValueError, 'Load Grouping offers no counts of microgrids'):
			gui.get_partition_counts(str(LEHIGH), 'loadGrouping', CRITICAL)

	def test_a_count_that_leaves_a_critical_load_out_is_not_offered(self):
		critical = CRITICAL + ['670a_residential2']
		counts = gui.get_partition_counts(str(LEHIGH), 'bottomUp', critical)
		self.assertEqual(counts, {'counts': [1, 3], 'missing': [{'count': 4, 'criticalLoads': ['670a_residential2']},
			{'count': 5, 'criticalLoads': ['670a_residential2']}], 'dropped': [], **CHECKED})
		with self.assertRaises(ValueError) as error:
			gui._get_microgrids(critical, 'bottomUp', 4, str(LEHIGH), '{}')
		self.assertEqual(str(error.exception), 'Bottom-Up makes 4 microgrids on this circuit only with the critical load "670a_residential2" in no '
			'microgrid, so it doesn\'t offer 4. Choose one of the counts it offers, which are 3 or 1.')

	def test_critical_loads_keeps_its_microgrids_side_by_side_with_everything_behind_their_switches(self):
		one = gui._get_microgrids(CRITICAL, 'criticalLoads', 1, str(LEHIGH), '{}')['mg0']
		self.assertEqual((one['switch'], len(one['loads']), len(one['gen_obs_existing'])), ('sub', 15, 5))
		self.assertEqual(summary(gui._get_microgrids(CRITICAL, 'criticalLoads', 3, str(LEHIGH), '{}')), [
			('632633', ['634a_data_center', '634b_radar', '634c_atc_tower']), ('632645', ['645_hangar', '646_office']),
			('692675', ['675a_hospital', '675b_residential1', '675c_residential1'])])


class LoadGroupingTests(unittest.TestCase):
	def run_lg(self, pairings, switches=None):
		params = {'pairings': pairings, 'mg_name': {mg_id: '' for mg_id in pairings}, 'switch': switches or {}}
		microgrids, circuit, warnings = gui._make_microgrids(str(LEHIGH), 'loadGrouping', CRITICAL, 0, json.dumps(params))
		return microgrids, warnings

	def test_a_microgrid_can_sit_inside_another_and_the_added_loads_are_named(self):
		microgrids, warnings = self.run_lg({'mg0': ['670a_residential2', '670b_residential2', '670c_residential2'],
			'mg1': ['675a_hospital', '675b_residential1', '675c_residential1']})
		self.assertEqual(summary(microgrids), [('632670', ['611_runway', '652_residential', '670a_residential2', '670b_residential2',
			'670c_residential2', '684_command_center', '692_warehouse2']), ('692675', ['675a_hospital', '675b_residential1', '675c_residential1'])])
		self.assertEqual(warnings, ['Microgrid "mg0" holds the loads "611_runway", "652_residential", "684_command_center", "692_warehouse2" as well, '
			'which you didn\'t assign to it. They are behind its switch "632670", and Load Grouping makes every load behind the switch of a microgrid a '
			'member.'])

	def test_a_load_assigned_behind_the_switch_of_an_inner_microgrid_is_an_error(self):
		with self.assertRaises(ValueError) as error:
			self.run_lg({'mg0': ['670a_residential2', '611_runway'], 'mg1': ['675a_hospital', '652_residential']})
		self.assertEqual(str(error.exception), 'The microgrid "mg1" sits inside the microgrid "mg0", and the load "611_runway" that you assigned to "mg0" '
			'is behind the switch "670671" of "mg1". In an outage it is in the island of "mg1", so it can\'t belong to "mg0". Assign it to "mg1", or '
			'assign loads to the two microgrids that don\'t lie one behind the switch of the other.')

	def test_two_microgrids_whose_loads_meet_at_one_bus_are_an_error_that_says_why(self):
		with self.assertRaisesRegex(ValueError, 'One line or transformer comes into a bus, so two microgrids whose loads meet at the same bus can\'t each '
				'have a switch of their own. Put those loads in one microgrid.'):
			self.run_lg({'mg0': ['634a_data_center'], 'mg1': ['634b_radar', '634c_atc_tower']})

	def test_a_typed_switch_takes_the_place_of_the_bus_where_the_loads_meet(self):
		microgrids, warnings = self.run_lg({'mg0': ['675a_hospital', '675b_residential1', '675c_residential1']}, {'mg0': '671692'})
		self.assertEqual(summary(microgrids), [('671692', ['675a_hospital', '675b_residential1', '675c_residential1', '692_warehouse2'])])
		with self.assertRaisesRegex(ValueError, 'The microgrid "mg0" has the load "692_warehouse2", which is not behind its switch "692675".'):
			self.run_lg({'mg0': ['675a_hospital', '692_warehouse2']}, {'mg0': '692675'})


class SwitchMoveTests(unittest.TestCase):
	'''The regulators "reg1", "reg2" and "reg3" of Lehigh join the buses "650" and "rg60"'''

	def setUp(self):
		self.circuit, self.omd, self.G = gui._prepare_circuit(str(LEHIGH))
		self.group = partition._BusTree(self.omd, []).members('rg60')

	def test_a_switch_moves_up_off_the_regulators_with_a_warning(self):
		moved, moves = partition.move_switches_off_sets(self.omd, [self.group], 'bottomUp')
		self.assertEqual(moved, [['650'] + self.group])
		self.assertEqual(moves, [{'mg_id': 'mg0', 'objects': ['reg1', 'reg2', 'reg3'], 'buses': ['650', 'rg60'], 'switch': 'sub'}])
		self.assertEqual(validation.get_moved_switch_warnings(moves), ['Microgrid "mg0" has the switch "sub" and not one of the lines or transformers '
			'"reg1", "reg2", "reg3", which all join the buses "650" and "rg60". Opening one of them would leave the microgrid connected to the substation '
			'through the others, so its switch is the nearest single line or transformer, which keeps the loads and the generation of the microgrid as '
			'they are.'])

	def test_a_typed_switch_is_not_moved(self):
		self.assertEqual(partition.move_switches_off_sets(self.omd, [self.group], 'loadGrouping', {'mg0': 'reg2'}), ([self.group], []))

	def test_a_load_above_moves_the_switch_down_and_a_load_on_both_sides_is_an_error(self):
		omd = dict(self.omd)
		omd['load_650'] = {'object': 'load', 'name': 'load_650', 'parent': '650'}
		groups, moves = partition.move_switches_off_sets(omd, partition.form_mg_groups(self.G, CRITICAL, 'criticalLoads', {'omd': omd, 'num_mgs': 1}),
			'criticalLoads')
		microgrids = partition.form_microgrids(self.G, groups, omd)
		self.assertEqual([(mg['switch'], len(mg['loads'])) for mg in microgrids.values()], [('650632', 15)])
		self.assertEqual(moves, [{'mg_id': 'mg0', 'objects': ['reg1', 'reg2', 'reg3'], 'buses': ['650', 'rg60'], 'switch': '650632'}])
		omd['load_rg60'] = {'object': 'load', 'name': 'load_rg60', 'parent': 'rg60'}
		with self.assertRaisesRegex(ValueError, 'The switch of the microgrid "mg0" would be one of the lines or transformers "reg1", "reg2", "reg3", which '
				'all join the buses "650" and "rg60".'):
			partition.move_switches_off_sets(omd, [partition._BusTree(omd, []).members('rg60')], 'criticalLoads')


	def test_a_count_whose_switch_can_move_neither_way_is_not_offered(self):
		# - The bus "bus1" forks to "bus_a" and, through the single-phase lines "s_a" and "s_b", to "bus2", which holds "load_2" and leads on to "bus3"
		with TemporaryDirectory() as tmp:
			path = Path(tmp) / 'sets.dss'
			path.write_text('clear\nnew circuit.sets bus1=sourcebus basekv=12.47\nnew line.l0 bus1=sourcebus bus2=bus1\n'
				'new line.la bus1=bus1 bus2=bus_a\nnew load.load_1 bus1=bus_a kv=12.47 kw=10\n'
				'new line.s_a bus1=bus1.1 bus2=bus2.1 phases=1\nnew line.s_b bus1=bus1.2 bus2=bus2.2 phases=1\n'
				'new load.load_2 bus1=bus2 kv=12.47 kw=10\nnew line.l3 bus1=bus2 bus2=bus3\nnew load.load_3 bus1=bus3 kv=12.47 kw=10\nmakebuslist\n'
				+ ''.join(f'setbusxy bus={bus} x=-71.{i} y=42.{i}\n' for i, bus in enumerate(['sourcebus', 'bus1', 'bus_a', 'bus2', 'bus3'])))
			self.assertEqual(gui.get_partition_counts(str(path), 'bottomUp', ['load_2'])['counts'], [1])
			self.assertEqual(gui.get_partition_counts(str(path), 'criticalLoads', ['load_2'])['counts'], [])
			self.assertEqual(gui.get_partition_counts(str(path), 'branch', ['load_2'])['counts'], [])
			with self.assertRaisesRegex(ValueError, 'The switch of the microgrid "mg0" would be one of the lines or transformers "s_a", "s_b", which both '
					'join the buses "bus1" and "bus2".') as raised:
				gui._get_microgrids(['load_2'], 'bottomUp', 2, str(path), '{}')
			# - The list names the dropped count with the error of its preview
			self.assertEqual(gui.get_partition_counts(str(path), 'bottomUp', ['load_2'])['dropped'], [{'count': 2, 'error': str(raised.exception)}])

	def copy_without_650_coordinates(self, folder):
		'''
		:param folder: the folder of the copy
		:type folder: str
		:return: the path of a copy of Lehigh with the 650 generator, without the setbusxy line of the bus "650"
		:rtype: pathlib.Path
		'''
		fossil = FIXTURES / 'lehigh_base_fossil.dss'
		path = Path(folder) / 'no_xy_650.dss'
		lines = fossil.read_text().splitlines()
		kept = [line for line in lines if not line.lower().startswith('setbusxy bus=650 ')]
		self.assertEqual(len(lines) - len(kept), 1)
		path.write_text('\n'.join(kept) + '\n')
		return path

	def test_a_count_whose_generation_bus_has_no_coordinates_is_not_offered(self):
		# - On Lehigh with the 650 generator, Bottom-Up makes one microgrid with the generation bus "650" and three more counts without it
		fossil = FIXTURES / 'lehigh_base_fossil.dss'
		self.assertEqual(gui.get_partition_counts(str(fossil), 'bottomUp', CRITICAL), {'counts': [1, 3, 4, 5], 'missing': [], 'dropped': [], **CHECKED})
		with TemporaryDirectory() as tmp:
			path = self.copy_without_650_coordinates(tmp)
			# - Without the coordinates of "650", the count 1 is dropped with the error that its preview shows, and the other counts still preview
			answer = gui.get_partition_counts(str(path), 'bottomUp', CRITICAL)
			self.assertEqual((answer['counts'], [entry['count'] for entry in answer['dropped']]), ([3, 4, 5], [1]))
			with self.assertRaises(ValueError) as raised:
				gui._make_microgrids(str(path), 'bottomUp', CRITICAL, 1, '{}')
			self.assertEqual(answer['dropped'][0]['error'], str(raised.exception))
			self.assertIn('the generation bus "650" has no coordinates in the circuit file', str(raised.exception))
			for count in answer['counts']:
				with self.subTest(count=count):
					self.assertEqual(len(gui._make_microgrids(str(path), 'bottomUp', CRITICAL, count, '{}')[0]), count)

	def test_past_the_time_limit_the_counts_are_offered_unchecked(self):
		with TemporaryDirectory() as tmp:
			path = self.copy_without_650_coordinates(tmp)
			# - The route reads the copy as the staged upload of the project "west" in a temporary MGU_DIR, as the page names an uploaded circuit
			staged = Path(tmp, 'uploads', 'BASE_DSS_west')
			staged.parent.mkdir()
			path.replace(staged)
			# - With no time to check, the list offers every count whose switches can move, the count 1 among them, unchecked and with the flag
			with patch.object(gui, 'PARTITION_COUNT_TIME_LIMIT_S', 0), patch.object(gui.microgridup, 'MGU_DIR', tmp):
				self.assertEqual(gui.get_partition_counts(str(staged), 'bottomUp', CRITICAL), {'counts': [1, 3, 4, 5], 'missing': [], 'dropped': [],
					'checked': False, 'checkLimitSeconds': 0})
				response = gui.app.test_client().post('/getPartitionCounts', json={'modelDir': 'west', 'fileName': str(staged), 'critLoads': CRITICAL,
					'method': 'criticalLoads'})
				self.assertEqual(response.get_json(), {'counts': [1, 3], 'missing': [], 'dropped': [], 'checked': False, 'checkLimitSeconds': 0})


class TreeTests(unittest.TestCase):
	def test_the_tree_starts_at_the_source_that_feeds_loads(self):
		omd = gui._prepare_circuit(str(WIZARD))[1]
		self.assertEqual(partition._BusTree(omd, []).sources, ['sub_bus'])

	def test_an_unknown_method_is_an_error(self):
		with self.assertRaisesRegex(ValueError, '"lukes" is not a partition method.'):
			partition.form_mg_groups(None, CRITICAL, 'lukes', {})


if __name__ == '__main__':
	unittest.main()
