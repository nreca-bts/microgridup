"""Check that independently sized microgrids are electrically separate."""
import unittest
from pathlib import Path

from omf.solvers.opendss import dssConvert

import microgridup_validation as validation


class IslandBoundaryTests(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		path = Path(__file__).resolve().parent / 'testfiles' / 'lehigh_base_phased.dss'
		cls.omd = dssConvert.dssToOmd(str(path), '', write_out=False)

	def setUp(self):
		self.west = {'gen_bus': '634', 'switch': '632633', 'loads': ['634a_data_center'],
			'gen_obs_existing': ['solar_634_existing', 'battery_634_existing']}
		self.east = {'gen_bus': '675', 'switch': '671692', 'loads': ['675a_hospital'],
			'gen_obs_existing': ['solar_675_existing']}

	def validate(self, **islands):
		validation.raise_for_invalid_microgrids(islands, self.omd)

	def test_remote_assets_can_serve_the_same_island(self):
		self.west['gen_bus'] = '633'
		self.validate(west=self.west, east=self.east)

	def test_existing_generator_cut_off_by_another_switch(self):
		# The outer switch alone includes 675. Opening both puts it in east.
		self.west['switch'] = '650632'
		self.west['gen_obs_existing'].append(self.east['gen_obs_existing'].pop())
		with self.assertRaisesRegex(ValueError, 'solar_675_existing'):
			self.validate(west=self.west, east=self.east)

	def test_storage_on_another_feeder(self):
		self.east['gen_obs_existing'].append('battery_684_existing')
		with self.assertRaisesRegex(ValueError, 'battery_684_existing'):
			self.validate(east=self.east)

	def test_duplicate_capacity_within_one_island(self):
		self.west['gen_obs_existing'].append('solar_634_existing')
		with self.assertRaisesRegex(ValueError, 'solar_634_existing'):
			self.validate(west=self.west)

	def test_missing_or_wrong_equipment(self):
		for item in ('battery_missing', '634a_data_center', '632633'):
			with self.subTest(item=item), self.assertRaisesRegex(ValueError, item):
				self.validate(west=dict(self.west, gen_obs_existing=[item]))

	def test_distinct_load_lists_do_not_make_distinct_islands(self):
		for switch in ('632633', 'xfm1'):
			other = dict(self.west, loads=['634b_radar'], switch=switch, gen_obs_existing=[])
			with self.subTest(switch=switch), self.assertRaisesRegex(ValueError, 'west.*other|other.*west'):
				self.validate(west=self.west, other=other)

	def test_one_regulator_does_not_disconnect_a_three_unit_bank(self):
		# Opening reg1 leaves two paths from bus 650 to rg60, including phase B.
		self.west.update(switch='reg1', loads=['634b_radar'])
		with self.assertRaisesRegex(ValueError, 'reg1'):
			self.validate(west=self.west)

	def test_parallel_feeds_regardless_of_orientation(self):
		for source, target in [('632', '633'), ('633', '632')]:
			omd = dict(self.omd, extra={'object': 'line', 'name': 'parallel', 'from': source, 'to': target})
			with self.subTest(source=source), self.assertRaisesRegex(ValueError, '632633'):
				validation.raise_for_invalid_microgrids({'west': self.west}, omd)

	def test_linecode_overrides_explicit_phase_count(self):
		# Both specify phases=1. Their subsequent line codes set 3 and 1 poles respectively.
		opens = 'open line.632633 1 1\nopen line.684652 1 1'
		commands = dssConvert.evilDssTreeToGldTree(dssConvert.dssToTree(opens, is_path=False))
		omd = dict(self.omd, **{f'cmd{k}': ob for k, ob in commands.items()})
		_, branches = validation._circuit_graph(omd)
		self.assertIn('632633', branches)
		self.assertNotIn('684652', branches)

	def test_reversed_first_branch_does_not_move_the_substation(self):
		omd = {key: dict(ob) for key, ob in self.omd.items()}
		sub = next(ob for ob in omd.values() if ob.get('name') == 'sub' and ob['object'] == 'transformer')
		sub['from'], sub['to'] = sub['to'], sub['from']
		self.west['switch'] = 'sub'
		validation.raise_for_invalid_microgrids({'west': self.west}, omd)

	def test_meter_named_like_an_unrelated_bus_does_not_connect_them(self):
		omd = dict(self.omd, extra={'object': 'load', 'name': '675', 'parent': '634'})
		validation.raise_for_invalid_microgrids({'west': self.west, 'east': self.east}, omd)
		self.assertIn('"675"', ' '.join(validation.get_outside_load_warnings({'west': self.west}, omd)))


class NormallyOpenTieTests(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		path = Path(__file__).resolve().parent / 'testfiles' / 'mackelroy.dss'
		cls.tree = dssConvert.dssToTree(str(path))
		cls.mgs = {'mg2': {'gen_bus': 'bus1001', 'switch': 'cb_101', 'loads': ['load_1003']}}

	def with_spare(self, state, phases=3):
		# The spare has exactly the same endpoints as cb_101.
		suffix = ''.join(f'.{n}' for n in range(1, phases + 1))
		spare = f'new line.spare phases={phases} bus1=bus_fault{suffix} bus2=bus1001{suffix} {state}'
		return dssConvert.evilDssTreeToGldTree(self.tree + dssConvert.dssToTree(spare, is_path=False))

	def test_unrelated_switch_cannot_isolate_an_already_disconnected_meter(self):
		tree = self.tree + dssConvert.dssToTree('disable line.cb_101', is_path=False)
		mg = dict(self.mgs['mg2'], switch='cb_201')
		with self.assertRaisesRegex(ValueError, 'load_1003.*cb_201'):
			validation.raise_for_invalid_microgrids({'mg2': mg}, dssConvert.evilDssTreeToGldTree(tree))

	def test_inactive_tie_does_not_backfeed_an_island(self):
		for state in ('enabled=no', 'enabled=1', '\ndisable line.spare', '\nedit line.spare enabled=false\nedit line.spare r1=0.01',
				'\nopen object=line.spare term=1', '\nopen line.spare 1 1\nopen line.spare 1 2\nopen line.spare 1 3',
				'\nopen line.spare 1\ndisable line.spare\nenable line.spare', '\nopen line.spare 2 0\nclose line.spare 1'):
			with self.subTest(state=state):
				validation.raise_for_invalid_microgrids(self.mgs, self.with_spare(state))

	def test_reconnected_or_partly_open_tie_still_feeds_the_island(self):
		for state in ('enabled=no\nenable line.spare', '\ndisable line.spare\nedit line.spare enabled=yes',
				'\nopen line.spare 2\nclose line.spare', '\nopen line.spare 2\nclose line.spare 2',
				'\nopen object=line.spare term=1 cond=1',
				'\nopen line.spare 1 1\nopen line.spare 1 2', '\nopen line.spare 1\nclose line.spare 1 2'):
			with self.subTest(state=state), self.assertRaisesRegex(ValueError, 'cb_101'):
				validation.raise_for_invalid_microgrids(self.mgs, self.with_spare(state))

	def test_isolation_depends_on_the_number_of_conductors(self):
		validation.raise_for_invalid_microgrids(self.mgs, self.with_spare('\nopen line.spare 1 1', phases=1))
		validation.raise_for_invalid_microgrids(self.mgs, self.with_spare('\nopen line.spare 1 1\nopen line.spare 1 2', phases=2))
		with self.assertRaisesRegex(ValueError, 'cb_101'):
			validation.raise_for_invalid_microgrids(self.mgs, self.with_spare('\nopen line.spare 1 1', phases=2))
