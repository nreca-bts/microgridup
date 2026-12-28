"""Exercise island backup limits in the historical replay, from CSV to results."""
from pathlib import Path
import unittest

from tests import test_outage_replay
from tests.test_outage_replay import TAKEOVER


class IslandReplayTests(unittest.TestCase):
	# Reuse the three-load circuit and results reader without inheriting the other test cases.
	setUp = test_outage_replay.OutageReplayTest.setUp
	replay = test_outage_replay.OutageReplayTest.replay
	read_run = test_outage_replay.OutageReplayTest.read_run
	set_hours = test_outage_replay.OutageReplayTest.set_hours
	assertMinutes = test_outage_replay.OutageReplayTest.assertMinutes

	def test_overlapping_faults_share_one_island_window(self):
		# Three overlapping external faults share the hour of the first. Only the fourth, after a gap, gets a new window. The model credits the
		# interruption of both critical loads to the first fault. The load outside is out for the 61 and 75 minutes of the faults of line 01.
		self.data['CRITICAL_LOADS'].append('004')
		hours = [9] * 8760
		hours[1] = 1
		self.set_hours(hours)
		faults = [
			'01,2020-01-01 01:00,2020-01-01 02:01,61',
			'1,2020-01-01 01:59,2020-01-01 02:30,31',
			'01,2020-01-01 02:15,2020-01-01 03:30,75',
			'1,2020-01-01 03:31,2020-01-01 04:31,60']
		before = [2 * 150 + 61, 0, 75, 120]
		after = [2 * (90 + TAKEOVER) + 61, 0, 75, 2 * TAKEOVER]
		for order in (1, -1):
			table = self.replay(*faults[::order])
			self.assertMinutes(table, before[::order], after[::order])
			# The month leaves the four takeovers out, which are momentary.
			self.assertEqual(self.months['upgraded'], {'2020-01': round(sum(after) - 4 * TAKEOVER, 2)})
			self.assertEqual(self.caidi['critical_in_island'], 90)

	def test_touching_faults_share_backup_but_remain_distinct_customer_events(self):
		# One hour of backup. The second fault starts as soon as the first clears.
		table = self.replay('01,2020-01-01 01:00,2020-01-01 02:00,60', '1,2020-01-01 02:00,2020-01-01 03:00,60')
		self.assertMinutes(table, [180, 120], [120 + TAKEOVER, 120])
		self.assertEqual(self.years['existing'][2020]['SAIFI'], round(5 / 3, 3))
		self.assertEqual(self.years['upgraded'][2020]['SAIFI'], round(4 / 3, 3))

	def test_adjacent_faults_can_use_only_the_remaining_backup(self):
		table = self.replay('1,2020-01-01 01:45,2020-01-01 02:30,45', '01,2020-01-01 01:00,2020-01-01 01:45,45')
		self.assertMinutes(table, [90, 135], [45 + 30 + TAKEOVER, 90 + TAKEOVER])

	def test_internal_faults_do_not_consume_the_window(self):
		# The fault inside the microgrid comes first and touches the external one, which still has its whole hour.
		table = self.replay('001,2020-01-01 01:00,2020-01-01 01:30,30', '01,2020-01-01 01:30,2020-01-01 02:30,60')
		self.assertMinutes(table, [60, 180], [60, 120 + TAKEOVER])

	def test_internal_interruption_remains_even_while_backed_up(self):
		# The clinic is carried for 45 minutes, loses its supply inside the microgrid for 30, and by then the hour is over.
		self.replay('01,2020-01-01 01:00,2020-01-01 02:30,90', '001,2020-01-01 01:45,2020-01-01 02:15,30')
		self.assertEqual(self.caidi['critical_in_island'], 45)
		# The takeover is momentary, so the month leaves it out.
		self.assertEqual(self.months['upgraded'], {'2020-01': 180 + 45})

	def test_internal_fault_that_clears_as_the_backup_ends_does_not_restore_service(self):
		# The hour ends at 02:00, when the internal fault clears and the external one still lasts for two minutes.
		self.replay('01,2020-01-01 01:00,2020-01-01 02:02,62', '001,2020-01-01 01:58,2020-01-01 02:00,2')
		self.assertEqual(self.caidi['critical_in_island'], 4)
		self.assertEqual(self.years['upgraded'][2020]['MAIFI'], .333)

	def test_backup_lasting_exactly_as_long_as_the_outage(self):
		table = self.replay('01,2020-01-01 01:00,2020-01-01 02:00,60', '01,2020-01-02 01:00:00,2020-01-02 02:00:01,60.0166')
		self.assertMinutes(table, [180, 180.05], [120 + TAKEOVER, 120 + 2 / 60 + TAKEOVER + 1 / 60])

	def test_missing_survival_exports_name_the_island(self):
		Path('reopt_mg/allOutputData.json').unlink()
		self.assertMinutes(self.replay('01,2020-01-01 01:00,2020-01-01 01:30,30'), [90], [90])
		self.assertIn('No REopt survival hours were found for mg', self.log['warning'][0])

	def test_survival_cannot_exceed_simulation_horizon(self):
		event = '01,2020-01-01 01:00,2020-01-01 01:30,30'
		Path('reopt_mg/allOutputData.json').write_text('{"avgOutage1": 8761}')
		with self.assertRaisesRegex(ValueError, 'avgOutage1'):
			self.replay(event)
		hours = [8760] * 8760
		hours[1] = 8761
		self.set_hours(hours)
		with self.assertRaisesRegex(ValueError, 'resilience_by_time_step'):
			self.replay(event)


if __name__ == '__main__':
	unittest.main()
