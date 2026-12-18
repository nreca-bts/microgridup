"""Keep user-assigned islands aligned with feeder topology and per-island inputs."""
import json
from pathlib import Path
import unittest

import networkx as nx
from omf.solvers.opendss import dssConvert, get_obj_by_name

import microgridup_gen_mgs as partition
from microgridup_gui import _get_microgrids


FIXTURES = Path(__file__).resolve().parent / 'testfiles'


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
		groups = partition.form_mg_groups(self.graph, [], 'loadGrouping', {'pairings': pairings})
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
				partition.form_mg_groups(self.graph, [], 'loadGrouping', {'pairings': {'mg0': loads}})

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
			partition.load_grouping(self.graph, {'mg0': ['hospital']})
		self.graph.add_edge('n1', 'north')
		with self.assertRaises(partition.CycleDetectedError):
			partition.load_grouping(self.graph, {'mg0': ['hospital']})

	def test_missing_id_does_not_shift_overrides(self):
		for method in ('manual', 'loadGrouping'):
			with self.subTest(method=method), self.assertRaisesRegex(ValueError, 'mg0'):
				partition.form_mg_groups(self.graph, [], method,
					{'pairings': {'mg1': ['airport']}, 'gen_obs_existing': {'mg1': ''}})

	def test_duplicate_custom_and_default_name_cannot_overwrite_a_group(self):
		with self.assertRaisesRegex(ValueError, 'mg1'):
			partition.form_microgrids(self.graph, [['airport'], ['hospital']], self.omd,
				mg_name_dict={'mg0': 'mg1', 'mg1': ''})


class TransformerSwitchTests(unittest.TestCase):
	def test_load_only_groups_use_their_feeding_transformer(self):
		for fixture, method, load, bus, transformer in [
			('lehigh_base_phased.dss', 'criticalLoads', '634a_data_center', '634', 'xfm1'),
			('lehigh_base_phased.dss', 'manual', '634a_data_center', '634', 'xfm1'),
			('mackelroy.dss', 'manual', 'load_1006', 't_bus1006_l', 't_1006'),
		]:
			with self.subTest(fixture=fixture, method=method):
				path = str(FIXTURES / fixture)
				params = {'pairings': {'mg0': [load]}, 'gen_obs_existing': {'mg0': ''}}
				island = _get_microgrids([load], method, 1, path, json.dumps(params))['mg0']
				self.assertEqual(island['loads'], [load])
				self.assertEqual(island['gen_bus'], bus)
				# Use the same object resolution as the controller's open/close commands.
				device = get_obj_by_name(island['switch'], dssConvert.dssToTree(path), cmd='new')
				self.assertEqual(device['object'], f'transformer.{transformer}')

	def test_manual_existing_der_whitespace_and_explicit_switch(self):
		params = {'pairings': {'mg0': ['634a_data_center']},
			'gen_obs_existing': {'mg0': 'solar_634_existing, battery_634_existing'},
			'switch': {'mg0': '632633'}}
		island = _get_microgrids(['634a_data_center'], 'manual', 1,
			str(FIXTURES / 'lehigh_base_phased.dss'), json.dumps(params))['mg0']
		self.assertEqual(island['gen_obs_existing'], ['solar_634_existing', 'battery_634_existing'])
		self.assertEqual(island['switch'], '632633')

	def test_transformer_match_uses_whole_secondary_bus_name(self):
		devices = [
			{'object': 'transformer.other', 'buses': '[primary.1,bus10.1]'},
			{'object': 'transformer.correct', 'buses': ['primary.1', 'bus1.1']},
		]
		self.assertEqual(partition.get_edge_name('bus1', 'meter', devices), 'correct')
		with self.assertRaises(partition.SwitchNotFoundError):
			partition.get_edge_name('bus', 'meter', devices)
