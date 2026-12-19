"""Failure reporting for the proposed design and existing-system baseline."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import microgridup
import microgridup_design as design


class OutageErrorTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		self.folder = Path('reopt_east')
		self.folder.mkdir()
		self.save('allInputData', dict(outage_start_hour=1, outageDuration=2, dieselMax=7, genExisting=3,
			batteryPowerMax=6, batteryKwExisting=5, batteryCapacityMax=10, batteryKwhExisting=9,
			dieselOnlyRunsDuringOutage=True, fuelAvailable=1.5))
		(self.folder / 'criticalLoadShape.csv').write_text('17\n20\n')

	def save(self, name, data):
		(self.folder / (name + '.json')).write_text(json.dumps(data))

	def failure(self, error):
		self.save('results', {'status': 'error', 'Messages': {'errors': [error]}})
		with self.assertRaises(design.ReoptRunError) as caught:
			design._raise_for_failed_reopt_run(str(self.folder))
		return str(caught.exception)

	def report(self, *islands):
		stream, logger = io.StringIO(), Mock()
		with contextlib.redirect_stdout(stream):
			microgridup.check_each_mg_for_reopt_error(islands, logger)
		return stream.getvalue() + str(logger.warning.call_args_list)

	def test_bounds_error_in_baseline_does_not_print_load_array_or_blame_limits(self):
		message = self.failure(['BoundsError(Real[private_series], (8759:8761,))', ['BAUInputs at bau_inputs.jl:126']])
		for text in (message, self.report('east')):
			self.assertIn('baseline', text)
			self.assertIn('8761', text)
			self.assertNotIn('private_series', text)
			self.assertNotIn('increase dieselMax', text)

	def test_combined_failure_does_not_establish_design_infeasibility(self):
		for start, end, gen, hint in ((13, 13, 0, 'one-hour'), (12, 13, 44, 'part of the outage'), (0, 0, 0, '')):
			with self.subTest(start=start, end=end):
				grid = dict(outage_start_time_step=start, outage_end_time_step=end)
				self.save('REoptInputs', {'s': {'electric_utility': grid, 'generator': {'existing_kw': gen}}})
				message = self.failure(['core_reopt.jl_156', ['REopt scenarios solved either with errors or non-optimal solutions.']])
				self.assertIn('which case failed', message)
				self.assertIn(hint, message)
				if not start:
					self.assertNotIn('outage', message)

	def test_unrelated_failure_does_not_get_baseline_or_timeout_diagnosis(self):
		message = self.failure(['BoundsError(Real[], (8759:8761,))', ['unrelated.jl:101']])
		self.assertIn('results.json', message)
		self.assertNotIn('baseline', message)
		self.assertNotIn('ran out of time', message)

	def test_no_incumbent_names_the_case_and_keeps_the_outage_window(self):
		for case in ('proposed design', 'existing system'):
			message = self.failure(['REoptSolver', [f'REopt reached the time limit without a feasible solution for the {case}.']])
			self.assertIn('without a feasible solution for the ' + case, message)
			self.assertIn('Maximum REopt Run-time', message)
			self.assertEqual(design.solver_issue(message), 'timeout')
			self.assertIsNone(design._accepted_outage_start(str(self.folder)))

	def test_screen_uses_total_storage_limits_and_additive_generation_limits(self):
		screen = microgridup._get_outage_feasibility_diagnostics(str(self.folder))
		self.assertEqual(screen['firm_power_cap_kw'], 16)
		self.assertEqual(screen['remaining_energy_after_battery_kwh'], 27)
		self.assertTrue(screen['power_bound_violated'])
		self.assertTrue(screen['fuel_bound_violated'])

	def test_other_project_failure_does_not_label_timed_out_result_infeasible(self):
		self.save('results', {'status': 'timed-out'})
		(self.folder / 'criticalLoadShape.csv').write_text('25\n20\n')
		with self.assertRaisesRegex(design.ReoptRunError, 'time limit.*allOutputData'):
			design._raise_for_failed_reopt_run(str(self.folder))
		text = self.report('east')
		self.assertNotIn('Power bound exceeded', text)
		self.assertNotIn('increase dieselMax', text)

	def test_incomplete_results_cannot_mask_later_failure(self):
		(self.folder / 'results.json').write_text('{')
		Path('reopt_west').mkdir()
		Path('reopt_west/results.json').write_text('{"status":"error"}')
		self.assertIn('reopt_west', self.report('east', 'west'))

	def test_baseline_diagnostic_preserves_other_errors_warnings_and_estimates(self):
		self.save('results', {'status': 'error', 'Messages': {
			'errors': [['core_reopt.jl_156', ['REopt scenarios solved either with errors or non-optimal solutions.']],
				['extra_error', ['other error']]],
			'warnings': ['other warning']}})
		text = self.report('east')
		for expected in ('which case failed', 'other error', 'other warning', '16.00 kW', '27.00 kWh'):
			self.assertIn(expected, text)

	def test_broken_input_files_do_not_hide_solver_messages(self):
		self.save('results', {'status': 'error', 'Messages': {'errors': ['solver error']}})
		(self.folder / 'criticalLoadShape.csv').write_text('')
		self.assertIn('solver error', self.report('east'))
		(self.folder / 'allInputData.json').write_text('{')
		self.assertIn('solver error', self.report('east'))

	def test_partial_and_nonfinite_windows_are_not_used_for_estimates(self):
		for series in ('17\n', '17\n\n25\n', '17\ninf\n'):
			with self.subTest(series=series):
				(self.folder / 'criticalLoadShape.csv').write_text(series)
				self.assertIsNone(microgridup._get_outage_feasibility_diagnostics(str(self.folder)))
