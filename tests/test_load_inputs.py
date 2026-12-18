"""Regression tests for meter selection, load growth and critical coverage."""

import logging
import os
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

import microgridup_design as design
import microgridup_validation as validation


class MeterInputTests(unittest.TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(folder.name)
		self.path = Path('loads.csv')
		self.logger = logging.getLogger(__name__)
		self.islands = {'east': {'loads': ['clinic', '004']}}

	def test_critical_must_be_assigned_once_ignoring_case(self):
		names = ['CLINIC', '004']
		validation.raise_for_unassigned_critical_loads(self.islands, names)
		self.assertEqual(validation.get_no_critical_load_warnings(self.islands, names), [])
		with self.assertRaisesRegex(ValueError, 'runway'):
			validation.raise_for_invalid_run_inputs({'MICROGRIDS': self.islands, 'CRITICAL_LOADS': names + ['runway']})
		self.islands['west'] = {'loads': ['Clinic']}
		with self.assertRaisesRegex(ValueError, 'clinic'):
			validation.raise_for_loads_in_multiple_microgrids(self.islands)

	def test_empty_interconnection_window_rejected_before_optimization(self):
		for steps in ('0', 0, -1, 1.5, True, 'nan', float('inf'), None):
			with self.subTest(steps=steps), self.assertRaisesRegex(ValueError, 'Interconnection'):
				validation.raise_for_invalid_run_inputs({
					'MICROGRIDS': self.islands, 'CRITICAL_LOADS': ['clinic'], 'QSTS_STEPS': steps})

	def test_apply_load_growth(self):
		loads = pd.DataFrame({'timeseries': np.arange(1, 8761), 'meter1': 10, 'meter2': 20, 'meter3': 30})
		Path('additional_loadshape.csv').write_text('1\n' * 8760)
		for options, expected in (
			({'LOAD_GROWTH_PERCENT': 10}, [11, 22, 33]),
			({'LOAD_GROWTH_SPECIFIC': {'meter1': 5, 'meter2': 10}}, [10.5, 22, 30]),
			({'ADDITIONAL_LOADSHAPE_CSV': 'additional_loadshape.csv', 'ADDITIONAL_LOADSHAPE_METER': 'meter1'}, [11, 20, 30]),
			({}, [10, 20, 30]),
		):
			with self.subTest(options=options):
				loads.to_csv(self.path, index=False)
				design.apply_load_growth(options, self.logger)
				actual = pd.read_csv(self.path)
				self.assertEqual(actual.columns.tolist(), ['meter1', 'meter2', 'meter3'])
				np.testing.assert_allclose(actual.to_numpy(), np.tile(expected, (8760, 1)))

	def test_both_hour_indices_removed_before_growth(self):
		Path('additional_loadshape.csv').write_text('3\n' * 8760)
		for offset in [0, 1]:
			with self.subTest(offset=offset):
				pd.DataFrame({'hour': np.arange(8760) + offset, 'Clinic': 101, '004': 15}).to_csv(self.path, index=False)
				validation.raise_for_invalid_loads_csv(self.path, self.islands)
				with self.assertRaisesRegex(ValueError, 'hour'):
					validation.raise_for_invalid_load_growth({'hour': 10}, self.path)
				design.apply_load_growth({
					'LOAD_GROWTH_PERCENT': 10,
					'LOAD_GROWTH_SPECIFIC': {'Clinic': 5},
					'ADDITIONAL_LOADSHAPE_CSV': 'additional_loadshape.csv',
					'ADDITIONAL_LOADSHAPE_METER': '004'
				}, self.logger)
				adjusted = pd.read_csv(self.path)
				self.assertEqual(adjusted.columns.tolist(), ['Clinic', '004'])
				np.testing.assert_allclose(adjusted['Clinic'], 101 * 1.1 * 1.05)
				np.testing.assert_allclose(adjusted['004'], 15 * 1.1 + 3)

	def test_aggregate_kwh_cannot_identify_an_hour_index(self):
		# A flat meter and a decreasing meter share the two sums of valid index sequences.
		readings = pd.DataFrame({'Clinic': 4380.5, '004': np.arange(8760)[::-1]})
		readings.to_csv(self.path, index=False)
		validation.raise_for_invalid_loads_csv(self.path, self.islands)
		design.apply_load_growth({}, self.logger)
		np.testing.assert_allclose(pd.read_csv(self.path), readings)

	def test_nul_cannot_truncate_a_meter_name_or_hourly_reading(self):
		for header, first, line in [('Clinic\x00old,004', '100,2', 1), ('Clinic,004', '1\x0000,2', 2)]:
			with self.subTest(line=line):
				self.path.write_text(f'{header}\n{first}\n' + '10,2\n' * 8759)
				with self.assertRaisesRegex(ValueError, f'NUL.*line {line}'):
					validation.raise_for_invalid_loads_csv(self.path, self.islands)
				with self.assertRaisesRegex(ValueError, 'NUL'):
					design.apply_load_growth({}, self.logger)

	def test_nul_cannot_truncate_an_additional_profile(self):
		self.path.write_text('Clinic,004\n' + '100,2\n' * 8760)
		profile = Path('additional_loadshape.csv')
		profile.write_text('0\n' * 7999 + '"2\x0000"\n' + '0\n' * 760)
		with self.assertRaisesRegex(ValueError, 'NUL.*line 8000'):
			validation.raise_for_invalid_additional_loadshape(profile, 'Clinic', self.path)
		before = self.path.read_bytes()
		with self.assertRaisesRegex(ValueError, 'NUL'):
			design.apply_load_growth({'ADDITIONAL_LOADSHAPE_CSV': str(profile), 'ADDITIONAL_LOADSHAPE_METER': 'Clinic'}, self.logger)
		self.assertEqual(self.path.read_bytes(), before)

	def test_invalid_values_report_meter_and_line(self):
		for value in ['', 'n/a', 'NaN', 'inf', '-Infinity', 'oops']:
			with self.subTest(value=value):
				self.path.write_text('Clinic,004\n1,2\n' + value + ',2\n' + '1,2\n' * 8758)
				with self.assertRaisesRegex(ValueError, 'Clinic.*line 3'):
					validation.raise_for_invalid_loads_csv(self.path, self.islands)

	def test_duplicate_headings_rejected_before_pandas_renames_them(self):
		for name in ['Clinic', 'CLINIC']:
			with self.subTest(name=name):
				self.path.write_text(f'Clinic,{name},004\n' + '1,2,3\n' * 8760)
				with self.assertRaisesRegex(ValueError, 'unique'):
					validation.raise_for_invalid_loads_csv(self.path, self.islands)

	def test_nonfinite_additional_profile_duration_and_growth(self):
		self.path.write_text('Clinic,004\n' + '1,2\n' * 8760)
		Path('additional_loadshape.csv').write_text('inf\n' + '1\n' * 8759)
		with self.assertRaisesRegex(ValueError, 'finite'):
			validation.raise_for_invalid_additional_loadshape('additional_loadshape.csv', 'Clinic', self.path)
		Path('outages.csv').write_text(
			'ComponentAff,Start,Finish,Duration_min,Meters Affected\nline1,2025-01-01,2025-01-02,inf,004\n')
		with self.assertRaisesRegex(ValueError, 'Duration_min'):
			validation.raise_for_invalid_outages_csv('outages.csv')
		for value in [float('inf'), float('nan'), -101]:
			with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Global'):
				validation.raise_for_invalid_load_growth({}, self.path, value)


if __name__ == '__main__':
	unittest.main()
