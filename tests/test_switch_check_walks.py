"""The checks of the microgrids walk the circuit once to find what a substation feeds, not once for every microgrid, and keep their results."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import networkx as nx
from omf.solvers.opendss import dssConvert

import microgridup_validation as validation


LEHIGH = Path(__file__).resolve().parent / 'fixtures' / 'lehigh_base_phased.dss'
# - Lehigh's three feeders, each with everything behind its switch typed
FEEDERS = {
	'mg0': {'switch': '632633', 'gen_bus': '634', 'loads': ['634a_data_center', '634b_radar', '634c_atc_tower'],
		'gen_obs_existing': ['solar_634_existing', 'battery_634_existing']},
	'mg1': {'switch': '632645', 'gen_bus': '645', 'loads': ['645_hangar', '646_office'], 'gen_obs_existing': []},
	'mg2': {'switch': '632670', 'gen_bus': '670', 'loads': ['684_command_center', '692_warehouse2', '675a_hospital', '675b_residential1',
		'675c_residential1', '611_runway', '652_residential', '670a_residential2', '670b_residential2', '670c_residential2'],
		'gen_obs_existing': ['solar_675_existing', 'fossil_684_existing', 'battery_684_existing']},
}


class SwitchCheckWalkTests(unittest.TestCase):
	def setUp(self):
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(tmp.name)

	def omd(self, replacements=()):
		'''Read Lehigh, or a copy of it with lines replaced, the way the checks of a run read it'''
		text = LEHIGH.read_text()
		for old, new in replacements:
			self.assertIn(old, text)
			text = text.replace(old, new)
		path = self.tmp / f'copy{len(list(self.tmp.iterdir()))}.dss'
		path.write_text(text)
		return validation.connected_omd(dssConvert.dssToOmd(str(path), '', RADIUS=0.0004, write_out=False))

	def test_each_check_of_several_microgrids_finds_the_fed_nodes_once_and_searches_no_path(self):
		omd = self.omd()
		checks = (validation.raise_for_invalid_switches, validation.raise_for_invalid_gen_buses, validation.raise_for_untyped_loads_and_generators,
			validation.get_outside_load_warnings)
		for check in checks:
			with self.subTest(check=check.__name__), \
					patch.object(validation, '_nodes_fed_by_substations', wraps=validation._nodes_fed_by_substations) as fed, \
					patch.object(validation.nx, 'has_path', side_effect=AssertionError('a path was searched')):
				check(FEEDERS, omd)
				fed.assert_called_once()

	def test_the_fed_nodes_are_the_parts_with_a_substation(self):
		# - With the line 650632 opened in the file, nothing behind it is fed, and the source bus and the regulators before it still are
		omd = self.omd([('new object=line.650632 ', 'new object=line.650632 enabled=no ')])
		G, _ = validation._circuit_graph(omd)
		fed_nodes = validation._nodes_fed_by_substations(G, validation._substation_buses(omd, G))
		self.assertIn('650', fed_nodes)
		self.assertNotIn('632', fed_nodes)
		self.assertNotIn(('load', '675a_hospital'), fed_nodes)

	def test_a_microgrid_cut_off_above_its_switch_gets_the_text_of_a_load_without_a_substation(self):
		# - The loads behind 632670 are in a part without a substation when its switch opens, and the other end 632 is cut off too, so the
		#   loads were not fed before the switch opened
		omd = self.omd([('new object=line.650632 ', 'new object=line.650632 enabled=no ')])
		with self.assertRaisesRegex(ValueError, r'Microgrid "mg2": .*"675a_hospital".* must be connected to a substation before opening switch "632670"'):
			validation.raise_for_invalid_switches({'mg2': FEEDERS['mg2']}, omd)
		# - As written, the same microgrid islands
		validation.raise_for_invalid_switches({'mg2': FEEDERS['mg2']}, self.omd())

	def test_the_fed_nodes_passed_in_give_the_text_of_the_fed_nodes_found_in_the_call(self):
		# - Every line and transformer of Lehigh and of the opened copy as the switch of the loads behind it, with and without a load outside
		for omd in (self.omd(), self.omd([('new object=line.650632 ', 'new object=line.650632 enabled=no ')])):
			G, edges_by_name = validation._circuit_graph(omd)
			substations = validation._substation_buses(omd, G)
			fed_nodes = validation._nodes_fed_by_substations(G, substations)
			DG = nx.DiGraph((a, b) for a, b in G.edges())
			for switch, (a, b) in edges_by_name.items():
				behind = sorted(n[1] for n in nx.descendants(DG, b) if isinstance(n, tuple) and n[0] == 'load')
				for loads in (behind, behind + ['652_residential']):
					mg = {'switch': switch, 'loads': loads}
					with self.subTest(switch=switch, loads=len(loads)):
						self.assertEqual(validation._switch_problem('mg', mg, G, edges_by_name, substations, fed_nodes),
							validation._switch_problem('mg', mg, G, edges_by_name, substations))


if __name__ == '__main__':
	unittest.main()
