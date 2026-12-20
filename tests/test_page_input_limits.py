"""The server refuses the run inputs and the circuit builder numbers that the page refuses, with the page's own limits."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup_gui as gui
import microgridup_validation as validation


class RunInputLimitTests(unittest.TestCase):
	def setUp(self):
		project = Path(__file__).resolve().parents[1] / 'data' / 'projects' / 'lehigh4mgs'
		self.data = json.loads((project / 'allInputData.json').read_text())
		self.reopt = self.data['REOPT_INPUTS']

	def problems(self):
		with self.assertRaises(ValueError) as raised:
			validation.raise_for_inputs_outside_page_limits(self.data)
		return str(raised.exception)

	def test_interconnection_steps_are_whole_hours_from_1_to_480(self):
		for steps in ('1', 480, '480'):
			with self.subTest(steps=steps):
				self.data['QSTS_STEPS'] = steps
				validation.raise_for_inputs_outside_page_limits(self.data)
		for steps in (0, '481', 100000, 2.5):
			with self.subTest(steps=steps):
				self.data['QSTS_STEPS'] = steps
				self.assertEqual(self.problems(), 'Check these project settings:\n- Interconnection analysis needs a whole number of hourly time steps '
					f'from 1 to 480, not "{steps}".')

	def test_the_solver_time_limit_is_whole_seconds_from_30_to_86400(self):
		# - 86,400 seconds is also the most that a retry with more time sets
		for seconds in (30, 240, 86400):
			with self.subTest(seconds=seconds):
				self.reopt['maxRuntimeSeconds'] = seconds
				validation.raise_for_inputs_outside_page_limits(self.data)
		for seconds in (1, 29, 86401, 240.5):
			with self.subTest(seconds=seconds):
				self.reopt['maxRuntimeSeconds'] = seconds
				self.assertEqual(self.problems(), 'Check these project settings:\n- Project: maxRuntimeSeconds must be a whole number of seconds from 30 '
					f'to 86,400, not "{seconds}".')
		self.reopt['maxRuntimeSeconds'] = 240
		island = next(iter(self.data['MICROGRIDS']))
		self.data['MICROGRIDS'][island]['parameter_overrides']['reopt_inputs']['maxRuntimeSeconds'] = 10
		self.assertIn(f'Microgrid "{island}": maxRuntimeSeconds must be a whole number of seconds from 30 to 86,400, not "10".', self.problems())

	def test_a_run_from_python_keeps_the_wider_limits(self):
		# - The page's limits bind the GUI's Run. microgridup.main() takes any positive whole number of steps and of seconds
		self.assertEqual(validation.interconnection_steps(8760), 8760)
		self.reopt['maxRuntimeSeconds'] = 5
		validation._check_design_settings(self.data)


class LoadGrowthTests(unittest.TestCase):
	def growth(self, value, saved=None):
		inputs = {} if saved is None else {'LOAD_GROWTH_PERCENT': saved}
		with patch.object(gui, '_saved_inputs', return_value=inputs):
			return gui._posted_load_growth(value, '/projects/east')

	def test_a_posted_growth_is_from_0_to_500_or_the_saved_rate(self):
		for value, growth in ((None, 0), ('0', 0), ('12.5', 12.5), ('500', 500)):
			with self.subTest(value=value):
				self.assertEqual(self.growth(value), growth)
		# - A project that a Python run saved with another rate keeps it
		self.assertEqual(self.growth('900.0', saved=900), 900)
		self.assertEqual(self.growth('-50', saved=-50.0), -50)
		for value, saved in (('900', None), ('500.1', None), ('-1', None), ('nan', None), ('900', 20)):
			with self.subTest(value=value, saved=saved), self.assertRaises(ValueError) as raised:
				self.growth(value, saved)
			self.assertEqual(str(raised.exception), f'Global Load Growth must be from 0 to 500 %, or the rate that the project has saved, not "{value}".')


class WizardNumberTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(temp.name)
		root = patch.object(gui.microgridup, 'MGU_DIR', temp.name)
		root.start()
		self.addCleanup(root.stop)
		self.elements = [{'type': 'substation', 'name': 'north', 'basekv': 12.47}, {'type': 'feeder', 'name': 'main', 'parent': 'north'},
			{'type': 'load', 'name': 'school', 'parent': 'main', 'kw': 100}]

	def build(self, *elements):
		return Path(gui.wizard_to_dss('example', 42, -71, self.elements + list(elements), True, 'true')).read_text()

	def test_a_rating_is_zero_or_a_positive_number(self):
		for element, message in (
				({'type': 'solar', 'name': 'roof', 'parent': 'main', 'kw': -50}, 'The solar "roof" needs zero or a positive number for kw, not "-50".'),
				({'type': 'wind', 'name': 'w1', 'parent': 'main', 'kw': 'nan'}, 'The wind "w1" needs zero or a positive number for kw, not "nan".'),
				({'type': 'battery', 'name': 'b1', 'parent': 'main', 'kw': 50, 'kwh': 'abc'},
					'The battery "b1" needs zero or a positive number for kwh, not "abc".'),
				({'type': 'battery', 'name': 'b1', 'parent': 'main', 'kw': -5, 'kwh': 20},
					'The battery "b1" needs zero or a positive number for kw, not "-5".'),
				({'type': 'fossil', 'name': 'g1', 'parent': 'main', 'kw': ''}, 'The fossil "g1" needs zero or a positive number for kw, not "".')):
			with self.subTest(element=element), self.assertRaises(ValueError) as raised:
				self.build(element)
			self.assertEqual(str(raised.exception), message)
		# - Zero and positive ratings are written as numbers
		text = self.build({'type': 'solar', 'name': 'roof', 'parent': 'main', 'kw': '0'}, {'type': 'battery', 'name': 'b1', 'parent': 'main', 'kw': 5,
			'kwh': '20.5'}, {'type': 'fossil', 'name': 'g1', 'parent': 'main', 'kw': '265'})
		self.assertIn('new object=generator.solar_roof_existing bus1=main_end.1.2.3 phases=3 kv=12.47 kw=0 pf=1 \n', text)
		self.assertIn('kwrated=5 kwhstored=20.5 kwhrated=20.5 ', text)
		self.assertIn('new object=generator.fossil_g1_existing bus1=main_end.1.2.3 phases=3 kw=265 pf=1 ', text)


if __name__ == '__main__':
	unittest.main()
