"""Fuel curves and dependent control report totals."""
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

import microgridup_control as control


class FuelEstimateTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(temp.name)
		self.mgs = {'small': {'gen_bus': '1', 'loads': []}}
		self.sources = {'small': {'leadgen_1': 5}}

	def extract(self, monitors, fossil=None):
		frames = [pd.DataFrame({'Name': name, 'P1(kW)': [0]*24 + duty + [0]*24})
			for name, duty in monitors.items()]
		pd.concat(frames).to_csv('gen.csv', index=False)
		return control.extract_charting_data('gen.csv', self.mgs, ['P1(kW)'], 24, len(frames[0])-48,
			fossil or {}, self.sources, 2017, {}, {}, {}, {}, logging.getLogger(__name__))[:4]

	def tables(self, diesel, gas):
		args = ({}, self.sources, {}, {}, diesel, gas)
		control.make_sizing_chart(self.mgs, 'sizing.html', *args)
		control.make_land_use_chart(self.mgs, 'land.html', *args)
		return [pd.read_html(file, index_col=1)[0] for file in ('sizing.html', 'land.html')]

	def test_fuel_curves_respect_rating_ranges(self):
		diesel, gas = control.estimate_diesel_consumption, control.estimate_natural_gas_consumption
		for rating in (5, 10, 19.99, 2250.01):
			for level in (.25, .5, .75, 1):
				self.assertIsNone(diesel(rating, level))
				self.assertIsNone(gas(rating, level))
		self.assertAlmostEqual(diesel(20, .25), .6)
		self.assertAlmostEqual(diesel(25, 1), 2.25)
		self.assertAlmostEqual(diesel(2250, 1), 159.6)
		self.assertAlmostEqual(gas(20, .25), 157 * .001038)
		self.assertAlmostEqual(gas(1000, 1), 12780 * .001038)
		self.assertIsNone(gas(1000.01, .5))

	def test_only_fuel_estimates_use_loading_endpoints(self):
		self.sources['small']['leadgen_1'] = 100
		kwh, diesel, gas, traces = self.extract({'monvsource-leadgen_1': [0, -20, 10, 110]})
		self.assertEqual(kwh, 120)
		self.assertAlmostEqual(diesel['small'], 2.6 + 7.4)
		self.assertAlmostEqual(gas['small'], (510 + 1308) * .001038)
		self.assertEqual(list(traces[0].y[24:28]), [0, -20, 10, 110])

	def test_small_genset_preserves_output_without_negative_or_partial_totals(self):
		self.mgs['other'] = {'gen_bus': '2', 'loads': []}
		self.sources['other'] = {'leadgen_2': 100}
		kwh, diesel, gas, traces = self.extract({'monvsource-leadgen_1': [1, 2, 3], 'monvsource-leadgen_2': [50, 0, 0]})
		self.assertEqual(kwh, 56)
		self.assertEqual(list(traces[0].y[24:27]), [20, 40, 60])
		self.assertEqual(diesel, {'small': None, 'other': 4.1})
		self.assertIsNone(gas['small'])
		self.assertAlmostEqual(gas['other'], 771 * .001038)
		warnings = Path('user_warnings.txt').read_text()
		for text in ('small generator leadgen_1', '5 kW', 'diesel', 'natural gas', 'unavailable'):
			self.assertIn(text, warnings)
		with patch.object(control.offline, 'plot') as plot:
			control.make_fossil_loading_chart('gen.csv', traces, kwh, diesel, gas)
		chart = plot.call_args.args[0]
		self.assertEqual(chart.data[0].y, (4.1, None))
		self.assertNotEqual(chart.data[0].offsetgroup, chart.data[1].offsetgroup)
		self.assertEqual(chart.layout.xaxis.ticktext, ('other', 'small<br>diesel and gas unavailable'))
		self.assertEqual(chart.layout.title.text.count('Unavailable'), 2)
		self.assertIn('5.600000e+01', chart.layout.title.text)
		sizing, land = self.tables(diesel, gas)
		self.assertEqual(float(sizing.loc['Fossil generation size (kW)', 'Total']), 105)
		self.assertEqual(sizing.loc['Diesel fuel (gallons)', 'other'], 4.1)
		for col in ('small', 'Total'):
			for row in ('Diesel fuel (gallons)', 'Natural gas fuel (mmbtu)'):
				self.assertEqual(sizing.loc[row, col], 'Unavailable')
			for fuel in ('diesel', 'natural gas'):
				self.assertEqual(land.loc[f'{fuel.capitalize()} fuel storage land use (acres)', col], 'Unavailable')
				self.assertEqual(land.loc[f'Total with {fuel} (acres)', col], 'Unavailable')

	def test_large_machine_keeps_supported_diesel_estimate(self):
		self.sources['small']['leadgen_1'] = 1500
		_, diesel, gas, _ = self.extract({'monvsource-leadgen_1': [750]})
		self.assertEqual(diesel['small'], 54.3)
		self.assertIsNone(gas['small'])
		sizing, land = self.tables(diesel, gas)
		self.assertEqual(float(sizing.loc['Diesel fuel (gallons)', 'Total']), 54.3)
		self.assertEqual(sizing.loc['Natural gas fuel (mmbtu)', 'Total'], 'Unavailable')
		self.assertGreater(float(land.loc['Total with diesel (acres)', 'Total']), 0)
		self.assertEqual(land.loc['Total with natural gas (acres)', 'Total'], 'Unavailable')

	def test_mixed_machines_only_require_fuel_for_active_units(self):
		self.mgs['small']['gen_obs_existing'] = ['fossil_1_existing']
		fossil = {'small': {'fossil_1_existing': 100}}
		monitors = {'monvsource-leadgen_1': [0], 'mongenerator-fossil_1_existing': [-50]}
		kwh, diesel, gas, _ = self.extract(monitors, fossil)
		self.assertEqual(kwh, 50)
		self.assertEqual(diesel['small'], 4.1)
		self.assertAlmostEqual(gas['small'], 771 * .001038)
		self.assertFalse(Path('user_warnings.txt').exists())
		monitors['monvsource-leadgen_1'] = [1]
		for order in (monitors, dict(reversed(monitors.items()))):
			kwh, diesel, gas, _ = self.extract(order, fossil)
			self.assertEqual(kwh, 51)
			self.assertIsNone(diesel['small'])
			self.assertIsNone(gas['small'])

	def test_missing_rating_does_not_report_zero_fuel_for_positive_output(self):
		self.sources['small']['leadgen_1'] = 0
		kwh, diesel, gas, traces = self.extract({'monvsource-leadgen_1': [2]})
		self.assertEqual(kwh, 2)
		self.assertIsNone(diesel['small'])
		self.assertIsNone(gas['small'])
		self.assertFalse(traces)
		self.assertIn('no valid kW rating', Path('user_warnings.txt').read_text())

	def test_hourly_rates_do_not_round_up_an_exact_tank_to_two(self):
		# A 1,500 kW unit at 100% for 12 hours and 75% for 25 burns
		# 12 * 106.5 + 25 * 77.8 = 3,223 gallons, one small tank.
		self.sources['small']['leadgen_1'] = 1500
		_, diesel, _, _ = self.extract({'monvsource-leadgen_1': [1500]*12 + [1125]*25})
		report = control.estimate_fuel_land_use(diesel, {})
		self.assertAlmostEqual(report['diesel_storage']['small'] * 43560, 118 * 96 / 144)
		# Similarly, 21 * 510 + 30 * 771 = 33,840 cubic feet, one CNG tank.
		self.sources['small']['leadgen_1'] = 100
		_, _, gas, _ = self.extract({'monvsource-leadgen_1': [25]*21 + [50]*30})
		report = control.estimate_fuel_land_use({}, gas)
		self.assertAlmostEqual(report['natural_gas_storage']['small'] * 43560, 84)
		# Actual excess demand still requires another tank.
		self.assertAlmostEqual(control.calculate_land_for_diesel_storage_optimized(3223.001), 2 * 118 * 96 / 144)
		self.assertEqual(control.calculate_land_for_natural_gas_storage(33840.001), 168)

	def test_full_year_diesel_storage_respects_the_same_tank_options(self):
		# 1,398,096 gal. Fewer than 77 large tanks would leave at least
		# 16,796 gal, more than even two medium tanks can cover.
		gallons = 8760 * control.estimate_diesel_consumption(2250, 1)
		self.assertAlmostEqual(control.calculate_land_for_diesel_storage_optimized(gallons), 77 * 320)
		# A partially filled medium tank suffices for the last 7,000 gallons.
		self.assertAlmostEqual(control.calculate_land_for_diesel_storage_optimized(76 * 18175 + 7000),
			76 * 320 + 239 * 96 / 144)

	def test_report_preserves_sub_hundredth_acre_tank_footprints(self):
		self.sources['small']['leadgen_1'] = 100
		_, diesel, gas, _ = self.extract({'monvsource-leadgen_1': [50]})
		_, land = self.tables(diesel, gas)
		for col in ('small', 'Total'):
			self.assertAlmostEqual(land.loc['Diesel fuel storage land use (acres)', col] * 43560, 118 * 96 / 144, places=3)
			self.assertAlmostEqual(land.loc['Natural gas fuel storage land use (acres)', col] * 43560, 84, places=3)

	def test_incomplete_fossil_monitors_do_not_count_as_idle(self):
		self.sources['small']['leadgen_1'] = 100
		self.mgs['other'] = {'gen_bus': '2', 'loads': []}
		self.sources['other'] = {'leadgen_2': 100}
		for duty in ([None, None], [50, None]):
			with self.subTest(duty=duty):
				kwh, diesel, gas, traces = self.extract({'monvsource-leadgen_1': duty, 'monvsource-leadgen_2': [50, 0]})
				self.assertIsNone(kwh)
				self.assertEqual(diesel, {'small': None, 'other': 4.1})
				self.assertIsNone(gas['small'])
				self.assertEqual([trace.legendgroup for trace in traces], ['other'])
				with patch.object(control.offline, 'plot') as plot:
					control.make_fossil_loading_chart('gen.csv', traces, kwh, diesel, gas)
				self.assertIn('Total Output in kWh = Unavailable', plot.call_args.args[0].layout.title.text)
				self.assertIn('leadgen_1', Path('user_warnings.txt').read_text())

	def test_january_fuel_requires_the_reading_after_midnight(self):
		self.sources['small']['leadgen_1'] = 100
		frame = pd.DataFrame({'Name': 'monvsource-leadgen_1', 'hour': range(8737, 8786),
			'P1(kW)': [0]*24 + [50] + [0]*24})
		for hour, expected in [(8761, 4.1), (8762, None)]:
			with self.subTest(hour=hour):
				frame.loc[24, 'hour'] = hour
				frame.to_csv('gen.csv', index=False)
				_, diesel, *_ = control.extract_charting_data('gen.csv', self.mgs, ['P1(kW)'], 0, 1,
					{}, self.sources, 2017, {}, {}, {}, {}, logging.getLogger(__name__))
				self.assertEqual(diesel['small'], expected)
