"""Check the partition copy of the circuit and the checks that stop a partition, on Lehigh and copies of it."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import networkx as nx
from omf.solvers.opendss import dssConvert

import microgridup_gen_mgs as partition
import microgridup_validation as validation


FIXTURES = Path(__file__).resolve().parent / 'fixtures'
LEHIGH = FIXTURES / 'lehigh_base_phased.dss'
CRITICAL = ['634a_data_center', '634b_radar', '634c_atc_tower', '675a_hospital', '675b_residential1', '675c_residential1', '645_hangar', '646_office']
# - A breaker between two sets of nodes of the bus 650, like cb_102 on bus1010 of the 240-node circuit that ships with omf
BREAKER_ON_ONE_BUS = 'new object=line.cb_650 phases=3 bus1=650.1.2.3 bus2=650.4.5.6 switch=y r1=1e-4 r0=1e-4 x1=0 x0=0 c1=0 c0=0\n'
TIE_646_611 = 'new object=line.tie_646_611 phases=1 bus1=646.2 bus2=611.3 linecode=mtx605 length=300 units=ft\n'


class LehighCopies(unittest.TestCase):
	'''Write copies of Lehigh with changed lines, and read them the way the page does.'''
	def setUp(self):
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(tmp.name)

	def copy(self, replacements=(), extra=''):
		# The added lines go before makebuslist, so that a new bus gets its place in the bus list.
		text = LEHIGH.read_text()
		for old, new in replacements:
			self.assertIn(old, text)
			text = text.replace(old, new)
		text = text.replace('makebuslist', extra + 'makebuslist', 1)
		path = self.tmp / f'copy{len(list(self.tmp.iterdir()))}.dss'
		path.write_text(text)
		return path

	def omd(self, path=LEHIGH):
		return dssConvert.dssToOmd(str(path), '', RADIUS=0.0004, write_out=False)

	def circuit(self, path=LEHIGH):
		return validation.connected_omd(self.omd(path))


class CircuitPreparationTests(LehighCopies):
	def microgrids_of(self, path, method, orient):
		circuit = self.circuit(path)
		if orient:
			circuit = validation.orient_lines_from_source(validation.remove_lines_on_one_bus(circuit))
		omd = partition.partition_omd(circuit)
		G = dssConvert.dss_to_networkx(str(path), omd=omd)
		groups = partition.form_mg_groups(G, CRITICAL, method, {'omd': omd, 'num_mgs': 3})
		microgrids = partition.form_microgrids(G, groups, omd)
		validation.raise_for_invalid_microgrids(microgrids, circuit, method)
		return sorted((mg['switch'], sorted(mg['loads'])) for mg in microgrids.values())

	def test_lines_written_from_the_load_side_give_the_microgrids_of_lehigh(self):
		reversals = {'632670': ('bus1=632.1.2.3 bus2=670.1.2.3', 'bus1=670.1.2.3 bus2=632.1.2.3'),
			'650632': ('bus1=rg60.1.2.3 bus2=632.1.2.3', 'bus1=632.1.2.3 bus2=rg60.1.2.3'),
			'692675': ('bus1=692.1.2.3 bus2=675.1.2.3', 'bus1=675.1.2.3 bus2=692.1.2.3')}
		expected = {method: self.microgrids_of(LEHIGH, method, orient=False) for method in ('branch', 'bottomUp', 'criticalLoads')}
		for line, reversal in reversals.items():
			path = self.copy([reversal])
			oriented = validation.orient_lines_from_source(self.circuit(path))
			row = next(ob for ob in oriented.values() if ob.get('name') == line)
			lehigh_row = next(ob for ob in self.circuit().values() if ob.get('name') == line)
			self.assertEqual((row['from'], row['to'], row['!FROCODE'], row['!TOCODE']),
				(lehigh_row['from'], lehigh_row['to'], lehigh_row['!FROCODE'], lehigh_row['!TOCODE']))
			for method, microgrids in expected.items():
				with self.subTest(line=line, method=method):
					self.assertEqual(self.microgrids_of(path, method, orient=True), microgrids)

	def test_lehigh_as_written_is_not_changed(self):
		circuit = self.circuit()
		self.assertEqual(validation.remove_lines_on_one_bus(circuit), circuit)
		self.assertEqual(validation.orient_lines_from_source(circuit), circuit)

	def test_a_line_turned_by_an_edit_stays_turned_when_checked_again(self):
		# connected_omd() replays the edit onto the line, so the turned line drops its commands.
		path = self.copy(extra='edit object=line.692675 bus1=675.1.2.3 bus2=692.1.2.3\n')
		oriented = validation.orient_lines_from_source(self.circuit(path))
		again = validation.connected_omd(oriented)
		row = next(ob for ob in again.values() if ob.get('name') == '692675')
		self.assertEqual((row['from'], row['to']), ('692', '675'))
		self.assertFalse([ob for ob in oriented.values() if ob.get('!TARGET') == 'line.692675'])
		self.assertTrue([ob for ob in oriented.values() if ob.get('!TARGET') == 'line.671680'])

	def test_the_original_omd_is_not_changed(self):
		path = self.copy([('bus1=632.1.2.3 bus2=670.1.2.3', 'bus1=670.1.2.3 bus2=632.1.2.3')], BREAKER_ON_ONE_BUS)
		circuit = self.circuit(path)
		before = json.dumps(circuit, sort_keys=True)
		validation.orient_lines_from_source(validation.remove_lines_on_one_bus(circuit))
		self.assertEqual(json.dumps(circuit, sort_keys=True), before)

	def test_a_breaker_on_one_bus_is_left_out_and_load_grouping_works(self):
		path = self.copy(extra=BREAKER_ON_ONE_BUS)
		circuit = self.circuit(path)
		prepared = validation.remove_lines_on_one_bus(circuit)
		self.assertEqual({ob.get('name') for ob in circuit.values()} - {ob.get('name') for ob in prepared.values()}, {'cb_650'})
		pairings = {'mg0': ['634a_data_center', '634b_radar', '634c_atc_tower']}
		G = dssConvert.dss_to_networkx(str(path), omd=partition.partition_omd(circuit))
		with self.assertRaises(partition.CycleDetectedError):
			partition.load_grouping(G, pairings, partition.partition_omd(circuit))
		G = dssConvert.dss_to_networkx(str(path), omd=partition.partition_omd(prepared))
		self.assertIn('634a_data_center', partition.load_grouping(G, pairings, partition.partition_omd(prepared))[0])


class SourceTests(LehighCopies):
	def test_a_load_in_a_part_without_a_source_is_an_error(self):
		path = self.copy([('new object=line.684611 ', '! new object=line.684611 ')])
		with self.assertRaises(ValueError) as error:
			validation.raise_for_loads_without_source(self.circuit(path))
		self.assertEqual(str(error.exception), 'The load "611_runway" is in a part of the circuit that no source is connected to. The circuit has a '
			'source at "680", "sourcebus". Connect that part to a source, or remove it from the circuit file.')
		validation.raise_for_loads_without_source(self.circuit())

	def test_a_load_that_the_file_disables_needs_no_source(self):
		path = self.copy([('new object=line.684611 ', '! new object=line.684611 ')], 'disable object=load.611_runway\n')
		validation.raise_for_loads_without_source(self.circuit(path))

	def test_a_second_source_behind_the_open_tie_is_allowed_for_every_method(self):
		for method in ('branch', 'bottomUp', 'criticalLoads', 'loadGrouping', 'manual', ''):
			with self.subTest(method=method):
				validation.raise_for_more_than_one_source_feeding_loads(self.circuit(), method)

	def test_two_sources_that_feed_the_same_loads_stop_every_method(self):
		path = self.copy([('open object=line.671680 term=1', '')])
		for method in ('branch', 'bottomUp', 'criticalLoads', 'loadGrouping', 'manual', ''):
			with self.subTest(method=method), self.assertRaises(ValueError) as error:
				validation.raise_for_more_than_one_source_feeding_loads(self.circuit(path), method)
			self.assertEqual(str(error.exception), 'The circuit has more than one source that feeds loads, on the buses "680" and "sourcebus". Closed '
				'lines or transformers join them, so the same loads are fed by more than one source. Open the tie between their feeders in the circuit '
				'file, or remove the extra sources.')

	def test_sources_that_feed_loads_of_their_own_stop_only_the_one_source_methods(self):
		# The feeder of 645 and 646 hangs off a source of its own.
		path = self.copy([('bus1=632.2 bus2=645.2', 'bus1=src2.2 bus2=645.2')],
			'new object=vsource.src2 basekv=4.16 bus1=src2.1.2.3 pu=1.00 r1=0 x1=0.0001 r0=0 x0=0.0001\n')
		for method in ('loadGrouping', 'manual', ''):
			with self.subTest(method=method):
				validation.raise_for_more_than_one_source_feeding_loads(self.circuit(path), method)
		for method, name in (('branch', 'Branch'), ('bottomUp', 'Bottom-Up'), ('criticalLoads', 'Critical Loads')):
			with self.subTest(method=method), self.assertRaises(ValueError) as error:
				validation.raise_for_more_than_one_source_feeding_loads(self.circuit(path), method)
			self.assertEqual(str(error.exception), 'The circuit has more than one source that feeds loads, on the buses "sourcebus" and "src2". Each of '
				f'them feeds loads of its own, and {name} partitions the feeder of one source. Choose Load Grouping or Manual, which partition the feeders '
				'of several sources, or give the feeder of each source a project of its own.')

	def test_a_run_stops_on_two_sources_that_feed_the_same_loads(self):
		# The microgrid behind 632633 passes the microgrid checks, but the closed tie feeds its loads from 680 too.
		path = self.copy([('open object=line.671680 term=1', '')])
		data = {'CRITICAL_LOADS': ['634a_data_center'], 'BASE_DSS': str(path), 'MICROGRIDS': {'mg0': ManualTests.feeders['mg0']}}
		validation.raise_for_invalid_microgrids(data['MICROGRIDS'], self.omd(path))
		with self.assertRaisesRegex(ValueError, 'more than one source that feeds loads, on the buses "680" and "sourcebus"'):
			validation.raise_for_invalid_inputs(data)

	def test_sources_on_one_bus_count_as_one(self):
		path = self.copy(extra='new object=vsource.backup basekv=115 bus1=sourcebus.1.2.3 pu=1.00 r1=0 x1=0.0001 r0=0 x0=0.0001\n')
		validation.raise_for_more_than_one_source_feeding_loads(self.circuit(path), 'branch')


class LoopTests(LehighCopies):
	def test_a_closed_tie_names_the_bus_where_the_loop_closes(self):
		for tie in (TIE_646_611, TIE_646_611.replace('bus1=646.2 bus2=611.3', 'bus1=611.3 bus2=646.2')):
			with self.subTest(tie=tie), self.assertRaises(ValueError) as error:
				validation.raise_for_circuit_with_loop(self.circuit(self.copy(extra=tie)))
			self.assertEqual(str(error.exception), 'The circuit has a closed loop. The lines "684611", "tie_646_611" both end at the bus "611". Remove '
				'one line of the loop from the circuit file.')

	def test_a_tie_that_the_file_opens_closes_no_loop(self):
		for state in ('open object=line.tie_646_611 term=1\n', 'edit object=line.tie_646_611 enabled=n\n'):
			with self.subTest(state=state):
				validation.raise_for_circuit_with_loop(self.circuit(self.copy(extra=TIE_646_611 + state)))

	def test_parallel_regulators_a_breaker_on_one_bus_and_two_sources_are_no_loop(self):
		circuit = self.circuit()
		regulators = {ob['name'] for ob in circuit.values() if (ob.get('from'), ob.get('to')) == ('650', 'rg60')}
		self.assertEqual(regulators, {'reg1', 'reg2', 'reg3'})
		validation.raise_for_circuit_with_loop(circuit)
		validation.raise_for_circuit_with_loop(self.circuit(self.copy(extra=BREAKER_ON_ONE_BUS)))
		validation.raise_for_circuit_with_loop(self.circuit(self.copy([('open object=line.671680 term=1', '')])))


class CoordinateTests(LehighCopies):
	microgrid = {'switch': '632633', 'gen_bus': '634', 'loads': ['634a_data_center', '634b_radar', '634c_atc_tower'],
		'gen_obs_existing': ['solar_634_existing', 'battery_634_existing']}

	def test_buses_without_coordinates_get_a_warning(self):
		self.assertEqual(validation.get_buses_without_coordinates_warnings(self.omd()), [])
		path = self.copy([('setbusxy bus=671 ', '! setbusxy bus=671 ')])
		self.assertEqual(validation.get_buses_without_coordinates_warnings(self.omd(path)),
			['The bus "671" has no coordinates, so the map draws it at a made-up place.'])
		path = self.copy([('setbusxy bus=671 ', '! setbusxy bus=671 '), ('setbusxy bus=684 ', '! setbusxy bus=684 ')])
		self.assertEqual(validation.get_buses_without_coordinates_warnings(self.omd(path)),
			['The buses "671", "684" have no coordinates, so the map draws them at made-up places.'])

	def test_a_generation_bus_without_coordinates_is_still_a_bus(self):
		path = self.copy([('setbusxy bus=634 ', '! setbusxy bus=634 ')])
		with self.assertRaises(ValueError) as error:
			validation.raise_for_invalid_gen_buses({'mg0': self.microgrid}, self.omd(path))
		self.assertIn('Microgrid "mg0": the generation bus "634" has no coordinates in the circuit file, and REopt needs them for the site location. '
			'Add a setbusxy line for it to the circuit file, with its longitude as x and its latitude as y.', str(error.exception))
		validation.raise_for_invalid_gen_buses({'mg0': self.microgrid}, self.omd())

	def test_a_misspelled_or_out_of_range_generation_bus_keeps_its_message(self):
		with self.assertRaisesRegex(ValueError, '"6344" is not a bus in the circuit'):
			validation.raise_for_invalid_gen_buses({'mg0': dict(self.microgrid, gen_bus='6344')}, self.omd())
		path = self.copy([('setbusxy bus=634 y=30.287013 x=-84.072993', 'setbusxy bus=634 y=300 x=500')])
		with self.assertRaisesRegex(ValueError, '"634" needs valid coordinates for REopt'):
			validation.raise_for_invalid_gen_buses({'mg0': self.microgrid}, self.omd(path))


class PartitionInputTests(unittest.TestCase):
	def test_an_unnamed_microgrid_is_labeled_by_its_id(self):
		names = json.dumps({'mg_name': {'mg0': 'north', 'mg1': '', 'mg2': 'south'}})
		with self.assertRaises(ValueError) as error:
			validation.raise_for_empty_mg_groups([['a'], [], ['b']], names)
		self.assertIn('\n- mg1 is empty.', str(error.exception))
		with self.assertRaisesRegex(ValueError, r'- north \(mg0\) contains unknown nodes'):
			validation.raise_for_mg_group_nodes_not_in_circuit([['x'], ['a']], nx.DiGraph([('a', 'b')]), names)

	def test_an_unknown_partition_method_is_named(self):
		for method in ('branch', 'bottomUp', 'criticalLoads', 'loadGrouping', 'manual'):
			validation.raise_for_unknown_partition_method(method)
		with self.assertRaises(ValueError) as error:
			validation.raise_for_unknown_partition_method('lukes')
		self.assertEqual(str(error.exception), '"lukes" is not a partition method. Choose one of "bottomUp", "branch", "criticalLoads", '
			'"loadGrouping", "manual".')


class ManualTests(LehighCopies):
	feeders = {
		'mg0': {'switch': '632633', 'gen_bus': '634', 'loads': ['634a_data_center', '634b_radar', '634c_atc_tower'],
			'gen_obs_existing': ['solar_634_existing', 'battery_634_existing']},
		'mg1': {'switch': '632645', 'gen_bus': '645', 'loads': ['645_hangar', '646_office'], 'gen_obs_existing': []},
		'mg2': {'switch': '632670', 'gen_bus': '670', 'loads': ['684_command_center', '692_warehouse2', '675a_hospital', '675b_residential1',
			'675c_residential1', '611_runway', '652_residential', '670a_residential2', '670b_residential2', '670c_residential2'],
			'gen_obs_existing': ['solar_675_existing', 'fossil_684_existing', 'battery_684_existing']},
	}

	def test_names_that_are_no_generator_or_battery_are_errors(self):
		params = {'mg_name': {'mg0': 'north', 'mg1': ''}, 'gen_obs_existing': {'mg0': '634, diesel_x', 'mg1': '645_hangar'}}
		with self.assertRaises(ValueError) as error:
			validation.raise_for_invalid_existing_generation(json.dumps(params), self.omd())
		self.assertEqual(str(error.exception), 'The microgrids can\'t be run as defined.\n'
			'- The names "634", "diesel_x" in the Existing Generation input of the microgrid "north (mg0)" are not generators or batteries of the '
			'circuit. Check the spelling, and separate the names with commas.\n'
			'- The name "645_hangar" in the Existing Generation input of the microgrid "mg1" is not a generator or battery of the circuit. Check the '
			'spelling, and separate the names with commas.')

	def test_generators_and_batteries_and_empty_inputs_pass(self):
		params = {'gen_obs_existing': {'mg0': 'solar_634_existing, battery_634_existing', 'mg1': '', 'mg2': ' solar_675_existing '}}
		validation.raise_for_invalid_existing_generation(params, self.omd())
		validation.raise_for_invalid_existing_generation({'pairings': {'mg0': ['645_hangar']}}, self.omd())

	def test_the_three_feeders_with_everything_typed_pass(self):
		validation.raise_for_invalid_microgrids(self.feeders, self.omd())
		validation.raise_for_untyped_loads_and_generators(self.feeders, self.omd())

	def test_a_load_or_generator_behind_the_switch_that_was_not_typed_is_an_error(self):
		feeders = json.loads(json.dumps(self.feeders))
		feeders['mg2']['loads'].remove('692_warehouse2')
		feeders['mg0']['gen_obs_existing'] = []
		with self.assertRaises(ValueError) as error:
			validation.raise_for_untyped_loads_and_generators(feeders, self.omd())
		self.assertEqual(str(error.exception), 'The microgrids can\'t be run as defined.\n'
			'- The generators and batteries "battery_634_existing", "solar_634_existing" are behind the switch "632633" of the microgrid "mg0", but '
			'its Existing Generation input doesn\'t name them. Add them there, or choose a switch that keeps them on the substation side.\n'
			'- The load "692_warehouse2" is behind the switch "632670" of the microgrid "mg2" but in no microgrid. Add it to that microgrid, or '
			'choose a switch that keeps it on the substation side.')

	def test_a_microgrid_inside_another_lists_only_its_own_part(self):
		inner = {'switch': '692675', 'gen_bus': '675', 'loads': ['675a_hospital', '675b_residential1', '675c_residential1'],
			'gen_obs_existing': ['solar_675_existing']}
		outer = {'switch': '632670', 'gen_bus': '670', 'loads': ['684_command_center', '692_warehouse2', '611_runway', '652_residential',
			'670a_residential2', '670b_residential2', '670c_residential2'], 'gen_obs_existing': ['fossil_684_existing', 'battery_684_existing']}
		validation.raise_for_invalid_microgrids({'outer': outer, 'inner': inner}, self.omd())
		validation.raise_for_untyped_loads_and_generators({'outer': outer, 'inner': inner}, self.omd())
		with self.assertRaisesRegex(ValueError, '"675c_residential1" are behind the switch "632670" of the microgrid "outer" but in no microgrid'):
			validation.raise_for_untyped_loads_and_generators({'outer': outer}, self.omd())


class SwitchCheckTests(LehighCopies):
	def test_the_switch_check_copies_no_graph(self):
		copies = []
		original = nx.MultiDiGraph.to_undirected

		def to_undirected(graph, *args, **kwargs):
			copies.append(not kwargs.get('as_view', False))
			return original(graph, *args, **kwargs)

		with patch.object(nx.MultiDiGraph, 'to_undirected', to_undirected):
			validation.raise_for_invalid_switches(ManualTests.feeders, self.omd())
		self.assertTrue(copies)
		self.assertFalse(any(copies))

	def test_the_switch_check_tells_an_island_from_a_cut_off_load_and_a_loop(self):
		mg = {'switch': '632670', 'loads': ['611_runway', '675a_hospital']}
		G, edges_by_name = validation._circuit_graph(self.omd())
		self.assertEqual(validation._switch_problem('mg', mg, G, edges_by_name, validation._substation_buses(self.omd(), G)), '')
		path = self.copy([('new object=line.684611 ', '! new object=line.684611 ')])
		G, edges_by_name = validation._circuit_graph(self.omd(path))
		self.assertIn('"611_runway" must be connected to a substation before opening switch "632670"',
			validation._switch_problem('mg', mg, G, edges_by_name, validation._substation_buses(self.omd(path), G)))
		path = self.copy(extra=TIE_646_611)
		G, edges_by_name = validation._circuit_graph(self.omd(path))
		self.assertIn('opening switch "632670" leaves "611_runway", "675a_hospital" connected to the substation',
			validation._switch_problem('mg', mg, G, edges_by_name, validation._substation_buses(self.omd(path), G)))
