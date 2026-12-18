"""Exercise the historical replay from CSV through the HTML table and Plotly traces."""
from pathlib import Path
import json
import unittest

import test_outage_replay


class ReliabilityEventsTest(unittest.TestCase):
	# Reuse the three-meter circuit and report reader without inheriting the other test cases.
	setUp = test_outage_replay.OutageReplayTest.setUp
	replay = test_outage_replay.OutageReplayTest.replay

	def test_bundled_nested_lehigh_fault(self):
		# The 684652 fault lies entirely inside the reg3 outage at 652_residential on May 20, 2015.
		fixtures = Path(test_outage_replay.__file__).resolve().parent / 'testfiles'
		Path('circuit.dss').write_bytes((fixtures / 'lehigh_base_phased.dss').read_bytes())
		self.data = {'MICROGRIDS': {}, 'CRITICAL_LOADS': []}
		rows = (fixtures / 'lehigh_random_outages.csv').read_text().splitlines()[1:]
		faults = [row for row in rows if '2015-5-20 ' in row]
		table = self.replay(*faults)
		self.assertEqual(len(table), 2)
		self.assertEqual(self.warnings, [])
		self.assertAlmostEqual(table['Customer Outage Minutes'].min(), 167.61)
		self.assertEqual(self.charts['Customer Outage Minutes']['2015-05'], table['Customer Outage Minutes'].max())

	def test_overlap_with_different_start_and_finish_offsets(self):
		self.replay(
			'01,2020-03-08 01:00-05:00,2020-03-08 04:00-04:00,120,clinic',
			'001,2020-03-08 01:45-05:00,2020-03-08 04:30-04:00,105,clinic')
		self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-03': 150})
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-03': 105})

	def test_repeated_fault_does_not_duplicate_interruption_or_credit(self):
		table = self.replay(
			'01,2020-01-01 01:00,2020-01-01 03:00,120,clinic outside',
			'01,2020-01-01 01:00,2020-01-01 03:00,120,CLINIC OUTSIDE')
		self.assertEqual(len(table), 2)  # Keep both records for inspection.
		self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-01': 240})
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-01': 180})
		for name, saidi in [('Without Microgrid (2020)', 80), ('Microgrid (2020)', 60)]:
			self.assertEqual(self.charts[name]['SAIDI'], saidi)
			self.assertEqual(self.charts[name]['SAIFI'], 0.667)

	def test_overlapping_external_faults_share_one_survival_window(self):
		# Unsorted, with a short nested fault and a second fault extending into the next year.
		hours = [9] * 8760
		hours[-1] = 1
		Path('reopt_mg/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': hours}))
		table = self.replay(
			'01,2021-01-01 00:00,2021-01-01 00:45,45,CLINIC outside',
			'1,2020-12-31 23:30,2021-01-01 00:15,45,clinic outside',
			'1,2020-12-31 23:35,2020-12-31 23:40,5,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [60, 45, 0])
		self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-12': 150, '2021-01': 0})
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-12': 75, '2021-01': 15})
		self.assertEqual(self.charts['Critical Inside Microgrid']['CAIDI'], 15)
		self.assertEqual(self.charts['Noncritical Outside Microgrid']['CAIDI'], 75)

	def test_internal_interruption_remains_even_while_backed_up(self):
		# The second fault bridges the end of backup. Count the overlap only once.
		table = self.replay(
			'01,2020-01-01 01:00,2020-01-01 02:30,90,clinic',
			'001,2020-01-01 01:45,2020-01-01 02:15,30,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [30, 30])
		self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-01': 90})
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-01': 45})
		self.assertEqual(self.charts['Critical Inside Microgrid']['CAIDI'], 45)

	def test_sustained_threshold_applies_to_union_but_not_adjacent_events(self):
		self.replay(
			'001,2020-01-01 01:00:00,2020-01-01 01:02:00,2,clinic',
			'001,2020-01-01 01:01:30,2020-01-01 01:03:30,2,clinic',
			'001,2020-01-01 01:03:30,2020-01-01 01:04:30,1,clinic')
		for name in ['Without Microgrid (2020)', 'Microgrid (2020)']:
			self.assertEqual(self.charts[name]['SAIFI'], 0.333)
			self.assertEqual(self.charts[name]['MAIFI'], 0.333)
			self.assertEqual(self.charts[name]['CAIDI'], 3.5)

	def test_conflicting_duration_cannot_make_protection_look_worse(self):
		table = self.replay('01,2020-01-01 01:00,2020-01-01 03:00,12,clinic outside')
		self.assertIn('line 2', self.warnings[0])
		self.assertEqual(table['Duration_min'][0], 12)  # Supplied value is still visible.
		self.assertEqual(table['Replay Duration_min'][0], 120)
		self.assertEqual(table['Customer Outage Minutes'][0], 240)
		self.assertEqual(table['Microgrid Customer Outage Minutes'][0], 180)
		self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-01': 240})
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-01': 180})

	def test_qualified_opendss_names_match_their_bare_names(self):
		table = self.replay(
			'LINE.001,2020-01-01 01:00,2020-01-01 01:15,15,clinic',
			'Transformer.TXA,2020-01-01 02:00,2020-01-01 02:30,30,CLINIC',
			'Line.01,2020-01-01 03:00,2020-01-01 03:30,30,Load.Clinic clinic')
		self.assertEqual(len(self.warnings), 1)
		self.assertIn('repeated meter names', self.warnings[0])
		self.assertEqual(table['Meter Count'].tolist(), [1, 1, 1])
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [15, 30, 0])


if __name__ == '__main__':
	unittest.main()
