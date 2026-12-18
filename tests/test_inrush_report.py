"""Critical-meter voltage and motor-current screening in the control report."""
import logging
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

import microgridup_control as control


class InrushReportTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.report = Path(temp.name) / 'report.html'
		self.csv = Path(temp.name) / 'monitors.csv'
		self.critical = {'object': 'load.hospital', 'bus1': 'a.3', 'phases': '1',
			'kw': '400', 'kv': '0.277', 'yearly': 'hospital'}
		self.mg = {'gen_bus': 'a', 'loads': ['hospital', '611_runway', '692_warehouse2']}

	def test_nominal_line_amperes_use_dss_phase_count(self):
		self.assertAlmostEqual(control._nominal_motor_current(self.critical, .5), 200 / .277)
		load = dict(self.critical, phases='3', kv='4.16')
		self.assertAlmostEqual(control._nominal_motor_current(load, .25), 100 / (math.sqrt(3) * 4.16))
		load['phases'] = '2'
		self.assertAlmostEqual(control._nominal_motor_current(load, .25), 100 * math.sqrt(3) / (2 * 4.16))
		self.assertIsNone(control._nominal_motor_current(dict(load, kv='0'), .25))

	def test_residual_uses_bounded_dispatch_with_positive_charging(self):
		result = {
			'outage_start': 1, 'outage_end': 4,
			'all_loads_shapes_kw': np.array([99, 4, 5, 6, 99]),
			'all_rengen_shapes': np.array([0, 1, 8, 2, 0]),
			'new_batt_loadshape_sliced': np.array([-3, 3, -1]),
		}
		self.assertEqual(control._outage_balance_summary(result), (6, 1))

	def test_shed_meters_and_a_renewable_deficit_do_not_create_interruptions(self):
		tree = [
			self.critical, {'object': 'loadshape.hospital', 'mult': '[0,0,5,6,7,0]'},
			{'object': 'loadshape.shared', 'npts': '6', 'mult': '[100,100,100,100,100,100]'},
			{'object': 'load.611_runway', 'yearly': 'shared'},
			{'object': 'load.692_warehouse2', 'yearly': 'shared'},
		]
		control._shed_loads(tree, self.mg['loads'], ['HOSPITAL'], 2, 5)
		result = control.compute_manual_balance(2, 5, self.mg, tree, logging.getLogger(__name__))
		balance = control._outage_balance_summary(result)
		self.assertEqual(balance, (7, 3))
		# Early January follows December warm-up. Ignore zeros before and after the outage.
		pd.DataFrame({'Name': ['monload-Hospital'] * 5, 'hour': range(8762, 8767),
			'V3(PU)': [0, 0.99, 0.96, 1, 0]}).to_csv(self.csv, index=False)
		control.plot_inrush_data(tree, {'mg': self.mg}, ['HOSPITAL'], self.report, 2, 3,
			{'mg': balance}, {'mg': {'leadgen_a': 10}}, self.csv)
		summary, motors = pd.read_html(self.report, encoding='utf-8')
		self.assertEqual(summary.loc[0, 'Critical meters'], 1)
		self.assertEqual(summary.loc[0, 'Renewable + storage shortfall (h)'], 3)
		self.assertEqual(summary.loc[0, 'Zero-voltage episodes'], 0)
		self.assertAlmostEqual(summary.loc[0, 'Minimum phase voltage (pu)'], .96)
		self.assertEqual(motors['Critical meter'].tolist(), ['hospital'])
		self.assertAlmostEqual(motors.loc[0, 'Nominal motor current (A)'], 722.02)
		html = self.report.read_text(encoding='utf-8')
		self.assertNotIn('Super-cap Sizing', html)
		self.assertNotIn('In-rush (kW)', html)
		self.assertIn('locked-rotor', html)

	def test_simultaneous_phase_losses_count_once_and_missing_data_is_unknown(self):
		loads = {'a': self.critical, 'b': dict(self.critical, phases='3', bus1='b.1.2.3')}
		monitors = {
			'monload-a': pd.DataFrame({'V3(PU)': [1, 0, 0, 1, 1]}, index=range(101, 106)),
			'monload-b': pd.DataFrame({'V1(PU)': [1, 1, 0, 1, 0], 'V2(PU)': [1]*5,
				'V3(PU)': [1]*5}, index=range(101, 106)),
		}
		self.assertEqual(control._outage_voltage_summary(loads, monitors, 100, 5), (0, 2))
		monitors['monload-b'] = monitors['monload-b'].drop(103)
		self.assertIsNone(control._outage_voltage_summary(loads, monitors, 100, 5))
		self.assertIsNone(control._outage_voltage_summary(loads, {}, 100, 5))

	def test_energy_only_islands_and_absent_monitors_do_not_claim_service(self):
		for sources, status in (({}, 'Energy balance only'), ({'mg': {'leadgen_a': 10}}, 'Incomplete monitors')):
			with self.subTest(status=status):
				control.plot_inrush_data([self.critical], {'mg': self.mg}, ['hospital'], self.report, 100, 5,
					{'mg': (7, 4)}, sources, self.csv)
				summary = pd.read_html(self.report, encoding='utf-8')[0]
				self.assertEqual(summary.loc[0, 'Island model'], status)
				self.assertEqual(summary.loc[0, 'Zero-voltage episodes'], '—')

	def test_line_to_line_loss_can_occur_with_both_legs_energized(self):
		load = dict(self.critical, bus1='remote.3.1', conn='delta', kv='4.16')
		samples = pd.DataFrame({'Name': 'monload-hospital', 'hour': [25, 26, 27],
			'V1(PU)': [1]*3, 'V3(PU)': [1]*3, 'V1-3(PU)': [0, 0, 1]})
		for missing in (False, True):
			with self.subTest(missing=missing):
				if missing:
					samples.loc[0, 'V1-3(PU)'] = np.nan
				samples.to_csv(self.csv, index=False)
				control.plot_inrush_data([load], {'mg': self.mg}, ['hospital'], self.report, 24, 3,
					{'mg': (7, 2)}, {'mg': {'leadgen_a': 20}}, self.csv)
				summary = pd.read_html(self.report, encoding='utf-8')[0]
				self.assertEqual(summary.loc[0, 'Minimum phase voltage (pu)'], 1)
				self.assertEqual(summary.loc[0, 'Zero-voltage episodes'], 0)
				self.assertEqual(summary.loc[0, 'Minimum line-to-line voltage (pu)'], '—' if missing else 0)
				self.assertEqual(summary.loc[0, 'Zero line-to-line voltage episodes'], '—' if missing else 1)

	def test_signed_peak_and_assignment_order_match_dss_motor_base(self):
		shape = {'object': 'loadshape.hospital', 'useactual': 'yes', 'mult': '[-100,100,40]'}
		for actual, kw_last, expected in [('yes', False, -100), ('yes', True, 400), ('no', False, 400)]:
			with self.subTest(actual=actual, kw_last=kw_last):
				load = self.critical.copy()
				if kw_last:
					load['kw'] = load.pop('kw')
				control.plot_inrush_data([dict(shape, useactual=actual), load], {'mg': self.mg},
					['hospital'], self.report, 24, 1, {'mg': (40, 1)}, {}, self.csv)
				motors = pd.read_html(self.report, encoding='utf-8')[1]
				self.assertEqual(motors.loc[0, 'Base load (kW)'], expected)
				if expected < 0:
					self.assertEqual(motors.loc[0, 'Nominal motor current (A)'], '—')
