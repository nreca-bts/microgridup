"""Customer-minute and annual availability accounting in the historical replay."""
from pathlib import Path
import unittest

from tests import test_outage_replay


class ReplayTimeTest(unittest.TestCase):
	setUp = test_outage_replay.OutageReplayTest.setUp
	replay = test_outage_replay.OutageReplayTest.replay

	def test_iso_history_allows_different_precision_without_guessing_dates(self):
		rows = ('001,2020-02-29,2020-02-29 00:30,30,clinic',
			'001,2020-02-29 01:00,2020-02-29T01:12:30,12.5,004',
			'001,2020-02-29T02:00:00.500,2020-02-29 02:12:30.500,12.5,outside')
		for events in (rows, rows[::-1]):
			table = self.replay(*events)
			self.assertEqual(self.warnings, [])
			self.assertEqual(table['Customer Outage Minutes'].sum(), 55)
			self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-02': 55})

	def test_historical_times_cannot_default_to_the_day_of_the_run(self):
		for start, end in [('01:00', '01:30'), ('00:15:00-05:00', '00:45:00-05:00'),
				('1:00 PM', '1:30 PM'), ('now', 'now'), ('today', 'today')]:
			with self.subTest(start=start), self.assertRaisesRegex(ValueError, 'calendar date'):
				self.replay(f'001,{start},{end},30,clinic')

	def test_mixed_precision_preserves_time_zones_and_date_validation(self):
		self.replay('001,2020-12-31T23:30:00-05:00,2021-01-01 00:15-05:00,45,clinic',
			'001,2021-01-01 01:00-05:00,2021-01-01T01:30:00-05:00,30,outside')
		self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-12': 45, '2021-01': 30})
		for start in ('2020-02-30 03:00', '2020-02-01T01:00:00Z'):
			with self.subTest(start=start), self.assertRaises(ValueError):
				self.replay('001,2020-01-01,2020-01-02,1440,clinic', f'001,{start},2020-03-02,10,clinic')

	def test_partial_coverage_can_improve_availability_in_both_years(self):
		self.replay('01,2020-12-31 23:30,2021-01-01 01:00,90,clinic')
		before = self.charts['Without Microgrid (2020)']
		after = self.charts['Microgrid (2021)']
		# Keep the existing start-year convention for interruption counts and durations.
		self.assertEqual(before['CAIDI'], 90)
		self.assertEqual(before['SAIDI'], 30)
		self.assertEqual(after['CAIDI'], 30)
		self.assertEqual(after['SAIDI'], 10)
		self.assertAlmostEqual(before['ASAI'], 1 - 30 / (3 * 366 * 1440), places=8)
		self.assertEqual(self.charts['Microgrid (2020)']['ASAI'], 1)
		self.assertAlmostEqual(self.charts['Without Microgrid (2021)']['ASAI'], 1 - 60 / (3 * 365 * 1440), places=8)
		self.assertAlmostEqual(after['ASAI'], 1 - 30 / (3 * 365 * 1440), places=8)

	def test_continuous_interruption_covers_leap_year_without_new_starts(self):
		self.replay('001,2019-12-31,2021-01-01,528480,clinic outside 004')
		for scenario in ('Without Microgrid', 'Microgrid'):
			self.assertAlmostEqual(self.charts[f'{scenario} (2019)']['ASAI'], 1 - 1 / 365, places=8)
			self.assertEqual(self.charts[f'{scenario} (2020)'], dict(SAIDI=0, SAIFI=0, CAIDI=0, ASAI=0, MAIFI=0))
			self.assertNotIn(f'{scenario} (2021)', self.charts)

	def test_sustained_threshold_precedes_year_split_in_start_time_zone(self):
		# Elapsed times are 240 and 200 seconds respectively. Each crosses midnight
		# in the start clock. The third event ends before that midnight.
		self.replay(
			'001,2020-12-31 23:58:00-05:00,2021-01-01 01:02:00-04:00,4,clinic',
			'001,2020-12-31 23:58:00-05:00,2021-01-01 01:01:20-04:00,3.3333,004',
			'001,2020-12-31 23:40:00-05:00,2021-01-01 00:50:00-04:00,10,outside')
		for scenario in ('Without Microgrid', 'Microgrid'):
			self.assertAlmostEqual(self.charts[f'{scenario} (2020)']['ASAI'], 1 - 12 / (3 * 366 * 1440), places=8)
			self.assertAlmostEqual(self.charts[f'{scenario} (2021)']['ASAI'], 1 - 2 / (3 * 365 * 1440), places=8)
			self.assertEqual(self.charts[f'{scenario} (2020)']['MAIFI'], 0.333)

	def test_mackelroy_internal_transformer_overlaps_protected_feeder(self):
		fixtures = Path(test_outage_replay.__file__).resolve().parent / 'fixtures'
		Path('circuit.dss').write_bytes((fixtures / 'mackelroy.dss').read_bytes())
		self.data = {'MICROGRIDS': {'mg': {'switch': 'l_3003_3002', 'gen_bus': 'bus3002', 'loads': ['load_3002']}},
			'CRITICAL_LOADS': ['load_3002']}
		self.replay(
			'CB_301,2020-12-31 23:30,2021-01-01 01:40,130,load_3002 load_1006',
			'Line.l_3003_3002,2021-01-01 00:30,2021-01-01 02:00,90,load_3002',
			'Transformer.t_3002,2021-01-01 00:15,2021-01-01 00:45,30,load_3002')
		self.assertEqual(self.warnings, [])
		self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-12': 280, '2021-01': 0})
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-12': 130, '2021-01': 105})
		for scenario, december, january in [('Without Microgrid', 60, 220), ('Microgrid', 30, 205)]:
			self.assertAlmostEqual(self.charts[f'{scenario} (2020)']['ASAI'], 1 - december / (194 * 366 * 1440), places=8)
			self.assertAlmostEqual(self.charts[f'{scenario} (2021)']['ASAI'], 1 - january / (194 * 365 * 1440), places=8)

	def test_partial_backup_keeps_fractional_minutes_from_bundled_history(self):
		fixtures = Path(test_outage_replay.__file__).resolve().parent / 'fixtures'
		Path('circuit.dss').write_bytes((fixtures / 'lehigh_base_phased.dss').read_bytes())
		loads = ['645_hangar', '646_office']
		self.data = {'MICROGRIDS': {'mg': {'switch': '632645', 'gen_bus': '645', 'loads': loads}}, 'CRITICAL_LOADS': loads}
		rows = (fixtures / 'lehigh_random_outages.csv').read_text().splitlines()
		fault = next(row for row in rows if row.startswith('632645,2017-10-7 '))
		table = self.replay(fault)
		# Two critical customers with one hour of backup each. The CSV generator
		# stores exact minutes but truncates the displayed finish to whole seconds.
		self.assertEqual(table['Customer Outage Minutes'][0], 322.55)
		self.assertEqual(table['Microgrid Customer Outage Minutes'][0], 202.55)
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes']['2017-10'], 202.55)

	def test_overlap_keeps_precision_of_the_latest_restoration(self):
		first = '001,2020-06-01 01:00,2020-06-01 01:30,30.01,clinic'
		last = '001,2020-06-01 01:15,2020-06-01 02:00,45.012,clinic'
		for rows in [(first, last), (last, first)]:
			self.replay(*rows)
			self.assertEqual(self.charts['Customer Outage Minutes']['2020-06'], 60.01)
			self.assertEqual(self.charts['Microgrid Customer Outage Minutes']['2020-06'], 60.01)
			self.assertEqual(self.charts['Microgrid (2020)']['CAIDI'], 60)
