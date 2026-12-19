"""A generator or battery that the circuit file disables is no equipment behind a switch, for Manual's check and for the methods' lists."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from omf.solvers.opendss import dssConvert

import microgridup_gui as gui
import microgridup_validation as validation


FIXTURES = Path(__file__).resolve().parent / 'fixtures'
LEHIGH = FIXTURES / 'lehigh_base_phased.dss'
CRITICAL = json.loads((FIXTURES / 'test_params.json').read_text())['crit_loads']
SOLAR = 'new object=generator.solar_634_existing bus1=634.1 phases=1 kv=0.277 kw=440 pf=1'
BATTERY = 'new object=storage.battery_634_existing bus1=634.1 '
# - The ways that a circuit file disables solar_634_existing, which sits behind the switch 632633 of the 634 feeder
SOLAR_DISABLED = {
	'enabled=no': [(SOLAR, SOLAR + ' enabled=no')],
	'abbreviated': [(SOLAR, SOLAR + ' e=no')],
	'edit row': [('makebuslist', 'edit generator.solar_634_existing enabled=no\nmakebuslist')],
	'disable command': [('makebuslist', 'disable generator.solar_634_existing\nmakebuslist')],
	'open terminal': [('makebuslist', 'open generator.solar_634_existing 1\nmakebuslist')],
}


def manual_params(mg0_generation):
	'''The Manual input of Lehigh's three feeders, with the existing generation of the 634 feeder given'''
	return json.dumps({
		'pairings': {'None': ['684_command_center', '692_warehouse2', '611_runway', '652_residential', '670a_residential2', '670b_residential2',
			'670c_residential2'], 'mg0': ['634a_data_center', '634b_radar', '634c_atc_tower'],
			'mg1': ['675a_hospital', '675b_residential1', '675c_residential1'], 'mg2': ['645_hangar', '646_office']},
		'gen_obs_existing': {'mg0': mg0_generation, 'mg1': 'solar_675_existing', 'mg2': ''},
		'gen_bus': {'mg0': '634', 'mg1': '675', 'mg2': '646'},
		'switch': {'mg0': ['632633'], 'mg1': ['692675'], 'mg2': ['632645']},
	})


class DisabledEquipmentTests(unittest.TestCase):
	def setUp(self):
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(tmp.name)

	def copy(self, replacements):
		'''Write a copy of Lehigh with lines replaced and return its path'''
		text = LEHIGH.read_text()
		for old, new in replacements:
			self.assertIn(old, text)
			text = text.replace(old, new, 1)
		path = self.tmp / f'copy{len(list(self.tmp.iterdir()))}.dss'
		path.write_text(text)
		return str(path)

	def generation_of_634(self, path, method, count=0, params='{}'):
		'''Return the existing generation of the microgrid that holds the 634 loads'''
		microgrids = gui._make_microgrids(path, method, CRITICAL, count, params)[0]
		[mg] = [mg for mg in microgrids.values() if '634a_data_center' in mg['loads']]
		return list(mg['gen_obs_existing'])

	def test_the_disabled_units_of_each_way_of_disabling(self):
		circuit = validation.connected_omd(dssConvert.dssToOmd(str(LEHIGH), '', RADIUS=0.0004, write_out=False))
		self.assertEqual(validation.disabled_generators_and_batteries(circuit), set())
		for way, replacements in SOLAR_DISABLED.items():
			with self.subTest(way=way):
				circuit = validation.connected_omd(dssConvert.dssToOmd(self.copy(replacements), '', RADIUS=0.0004, write_out=False))
				self.assertEqual(validation.disabled_generators_and_batteries(circuit), {('generator', 'solar_634_existing')})
		# - A unit that the file enables again makes power
		path = self.copy([(SOLAR, SOLAR + ' enabled=no'), ('makebuslist', 'enable generator.solar_634_existing\nmakebuslist')])
		self.assertEqual(validation.disabled_generators_and_batteries(dssConvert.dssToOmd(path, '', RADIUS=0.0004, write_out=False)), set())
		path = self.copy([(BATTERY, BATTERY + 'enabled=no ')])
		self.assertEqual(validation.disabled_generators_and_batteries(dssConvert.dssToOmd(path, '', RADIUS=0.0004, write_out=False)),
			{('storage', 'battery_634_existing')})

	def test_manual_does_not_ask_for_a_disabled_unit(self):
		for way, replacements in SOLAR_DISABLED.items():
			with self.subTest(way=way):
				self.assertEqual(self.generation_of_634(self.copy(replacements), 'manual', params=manual_params('battery_634_existing')),
					['battery_634_existing'])
		path = self.copy([(BATTERY, BATTERY + 'enabled=no ')])
		self.assertEqual(self.generation_of_634(path, 'manual', params=manual_params('solar_634_existing')), ['solar_634_existing'])
		# - An enabled unit left out is still an error
		with self.assertRaisesRegex(ValueError, 'The generator or battery "solar_634_existing" is behind the switch "632633" of the microgrid "mg0"'):
			self.generation_of_634(str(LEHIGH), 'manual', params=manual_params('battery_634_existing'))

	def test_manual_keeps_a_disabled_unit_that_the_user_types(self):
		# - The later steps of a run skip a disabled unit that a microgrid lists, so the input stays as typed
		path = self.copy(SOLAR_DISABLED['enabled=no'])
		self.assertEqual(self.generation_of_634(path, 'manual', params=manual_params('solar_634_existing,battery_634_existing')),
			['solar_634_existing', 'battery_634_existing'])

	def test_the_methods_list_no_disabled_unit(self):
		cases = (('branch', 0, '{}'), ('bottomUp', 3, '{}'), ('criticalLoads', 3, '{}'),
			('loadGrouping', 0, json.dumps({'pairings': json.loads(manual_params(''))['pairings']})))
		disabled = self.copy(SOLAR_DISABLED['enabled=no'])
		for method, count, params in cases:
			with self.subTest(method=method):
				self.assertEqual(self.generation_of_634(str(LEHIGH), method, count, params), ['solar_634_existing', 'battery_634_existing'])
				self.assertEqual(self.generation_of_634(disabled, method, count, params), ['battery_634_existing'])


if __name__ == '__main__':
	unittest.main()
