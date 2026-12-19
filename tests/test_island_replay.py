"""Exercise island backup limits in the historical replay, from CSV to charts."""
import json
from pathlib import Path
import unittest

from tests import test_outage_replay


class IslandReplayTests(unittest.TestCase):
	setUp = test_outage_replay.OutageReplayTest.setUp
	replay = test_outage_replay.OutageReplayTest.replay

	def test_overlapping_faults_share_one_island_window_across_meters(self):
		# Two different critical meters bridge three external faults. Only
		# the fourth fault, after a gap in service interruptions, gets a new window.
		self.data['CRITICAL_LOADS'].append('004')
		hours = [9] * 8760
		hours[1] = 1
		Path('reopt_mg/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': hours}))
		faults = [
			'01,2020-01-01 01:00,2020-01-01 02:01,61,clinic',
			'1,2020-01-01 01:59,2020-01-01 02:30,31,004',
			'01,2020-01-01 02:15,2020-01-01 03:30,75,clinic',
			'1,2020-01-01 03:31,2020-01-01 04:31,60,004']
		for order in (1, -1):
			table = self.replay(*faults[::order])
			self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [1, 30, 75, 0][::order])
			self.assertEqual(self.charts['Microgrid Customer Outage Minutes']['2020-01'], 106)
			self.assertEqual(self.charts['Microgrid (2020)']['CAIDI'], 52.5)

	def test_touching_faults_share_backup_but_remain_distinct_customer_events(self):
		# One hour of backup. The second fault starts as soon as the first clears.
		table = self.replay(
			'01,2020-01-01 01:00,2020-01-01 02:00,60,clinic',
			'1,2020-01-01 02:00,2020-01-01 03:00,60,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [0, 60])
		self.assertEqual(self.charts['Without Microgrid (2020)']['SAIFI'], 0.667)
		self.assertEqual(self.charts['Microgrid (2020)']['SAIFI'], 0.333)

	def test_adjacent_island_faults_can_use_only_the_remaining_backup(self):
		self.data['CRITICAL_LOADS'].append('004')
		table = self.replay(
			'1,2020-01-01 01:45,2020-01-01 02:30,45,004',
			'01,2020-01-01 01:00,2020-01-01 01:45,45,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [30, 0])

	def test_internal_faults_and_other_islands_do_not_consume_the_window(self):
		path = Path('circuit.dss')
		path.write_text(path.read_text().replace('load.004 bus1=end.1', 'load.004 bus1=branch.1'))
		self.data['CRITICAL_LOADS'].append('004')
		self.data['MICROGRIDS'] = {
			'mg': {'gen_bus': 'island', 'switch': '1', 'loads': ['004']},
			'inner': {'gen_bus': 'secondary', 'switch': 'txa', 'loads': ['clinic']}}
		Path('reopt_inner').mkdir()
		Path('reopt_inner/allOutputData.json').write_text('{"avgOutage1": 1}')
		table = self.replay(
			'1,2020-01-01 01:00,2020-01-01 02:00,60,004',
			'na,2020-01-01 01:15,2020-01-01 01:45,30,clinic',
			'01,2020-01-01 01:30,2020-01-01 02:30,60,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [0, 30, 0])

	def test_customer_minutes_retain_precision_at_exact_backup_cutoff(self):
		table = self.replay(
			'01,2020-01-01 01:00,2020-01-01 02:00,60.014,clinic',
			'1,2020-01-02 01:00,2020-01-02 02:00,60,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [0.01, 0])
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes']['2020-01'], 0.01)

	def test_zero_elapsed_and_zero_reported_time_is_not_an_interruption(self):
		table = self.replay('01,2020-01-01 01:00,2020-01-01 01:00,0,clinic outside')
		self.assertEqual(len(table), 1)
		for scenario in ('Without Microgrid', 'Microgrid'):
			self.assertEqual(self.charts[f'{scenario} (2020)']['MAIFI'], 0)

	def test_unknown_fault_location_never_assumes_backup(self):
		# No known external faults. No survival profile is needed.
		Path('reopt_mg/allOutputData.json').unlink()
		table = self.replay(
			'missing,2020-01-01 01:00,2020-01-01 01:30,30,clinic',
			',2020-01-02 01:00,2020-01-02 01:30,30,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [30, 30])
		self.assertIn('no backup credit', self.warnings[0])
		self.assertIn('unknown or blank', Path('report.html').read_text())
		self.assertIn('no backup credit', Path('report.html').read_text())

	def test_missing_survival_exports_identify_the_affected_island(self):
		Path('reopt_mg/allOutputData.json').unlink()
		with self.assertRaisesRegex(ValueError, 'Microgrid mg.*hourly survival'):
			self.replay('01,2020-01-01 01:00,2020-01-01 01:30,30,clinic')

	def test_survival_cannot_exceed_simulation_horizon(self):
		event = '01,2020-01-01 01:00,2020-01-01 01:30,30,clinic'
		report = Path('reopt_mg/allOutputData.json')
		report.write_text('{"avgOutage1": 8761}')
		with self.assertRaisesRegex(ValueError, 'avgOutage1'):
			self.replay(event)
		hours = [8760] * 8760
		hours[1] = 8761
		Path('reopt_mg/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': hours}))
		with self.assertRaisesRegex(ValueError, 'resilience_by_time_step'):
			self.replay(event)
