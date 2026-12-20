"""Count OMF solves on an explicit retry of the four-island example, without Julia."""
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import microgridup
import microgridup_design as design
import microgridup_resume as resume
from tests.test_reopt_cache import write_solved_profiles


class ResumeTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		self.source = Path(tmp.name, '.runs', 'failed')
		example = Path(microgridup.PROJ_DIR, 'lehigh4mgs')
		self.data = json.loads((example / 'allInputData.json').read_text())
		self.source.mkdir(parents=True)
		os.chdir(self.source)
		for filename in ('circuit.dss', 'loads.csv'):
			shutil.copyfile(example / filename, filename)
		self.logger = logging.getLogger(__name__)
		self.solves = []
		self.profiles = []
		self.factor = .3
		self.rendered = []
		self.failed = 'reopt_mg3'
		# One in-process worker keeps call counts observable and logging local.
		for obj, name, value in (
			(design.concurrent.futures, 'ProcessPoolExecutor', ThreadPoolExecutor),
			(design, '_get_max_reopt_workers', lambda *args: 1),
			(microgridup, 'setup_logging', lambda *args: self.logger),
			(design.__neoMetaModel__, 'runForeground', self.solve),
			(design, '_microgrid_design_output', self.render),
		):
			change = patch.object(obj, name, value)
			change.start()
			self.addCleanup(change.stop)

	def solve(self, directory):
		if Path(directory).name == 'profiles':
			self.profiles.append(directory)
			Path(directory, 'results.json').write_text(json.dumps({'PV': {'production_factor_series': [self.factor] * 8760}}))
			return
		self.solves.append(directory)
		if directory == self.failed:
			raise design.ReoptRunError('solver stopped')
		write_solved_profiles(directory)

	def render(self, directory, logger):
		self.rendered.append(directory)
		Path(directory, 'cleanMicrogridDesign.html').write_text(f'Updated {directory}')

	def stop_after_three(self):
		with self.assertRaisesRegex(Exception, 'mg3.*solver stopped'):
			design.run_reopt(self.data, self.logger, True)
		self.assertEqual(self.solves, ['reopt_mg0', 'reopt_mg1', 'reopt_mg2', 'reopt_mg3'])
		self.assertEqual(len(self.rendered), 3)
		self.failed = None
		self.solves.clear()
		self.rendered.clear()

	def retry(self):
		with resume.stage(Path.cwd()):
			design.run_reopt(self.data, self.logger, True)
		self.assertFalse(resume.retrying())
		self.assertEqual(len(self.rendered), 4)
		for directory in self.rendered:
			self.assertEqual(Path(directory, 'cleanMicrogridDesign.html').read_text(), f'Updated {directory}')

	def test_replacement_retries_only_the_missing_island_and_refreshes_reports(self):
		self.stop_after_three()
		Path('reopt_mg0', 'cleanMicrogridDesign.html').write_text('old report')
		self.retry()
		self.assertEqual(self.solves, ['reopt_mg3'])
		self.assertEqual(len(self.profiles), 1)
		# A normal launch remains fresh even if the old attempt is still on disk.
		self.solves.clear()
		design.run_reopt(self.data, self.logger, True)
		self.assertEqual(len(self.solves), 4)

	def test_retry_increases_only_timed_out_island_and_preserves_verified_results(self):
		Path('.mgu-run').touch()
		self.stop_after_three()
		previous = json.loads(Path('.mgu-stage').read_text())
		self.assertEqual(previous['islands']['mg3']['status'], 'failed')
		with resume.stage(Path.cwd(), self.allowance('mg3', 360)):
			design.run_reopt(self.data, self.logger, True)
		self.assertEqual(self.solves, ['reopt_mg3'])
		self.assertEqual(self.data['REOPT_INPUTS']['maxRuntimeSeconds'], 240)
		jobs = json.loads(Path('.mgu-stage').read_text())['islands']
		for name, job in jobs.items():
			self.assertEqual(job['status'], 'complete' if name == 'mg3' else 'reused')
			self.assertGreaterEqual(job['seconds'], 0)
			inputs = json.loads(Path(f'reopt_{name}/allInputData.json').read_text())
			self.assertEqual(int(inputs['maxRuntimeSeconds']), 360 if name == 'mg3' else 240)
		# Changing only the budget should not rerun an already verified solve.
		self.data['REOPT_INPUTS']['maxRuntimeSeconds'] = 480
		self.solves.clear()
		self.rendered.clear()
		self.retry()
		self.assertEqual(self.solves, [])
		self.assertEqual(len(self.profiles), 1)

	def allowance(self, name, seconds):
		"""The extra time as the /run route passes it, for the island of the failed attempt with this name."""
		return {name: dict(seconds=seconds, loads=list(self.data['MICROGRIDS'][name]['loads']))}

	def test_extra_time_follows_the_loads_of_the_island_that_timed_out(self):
		self.stop_after_three()
		limits = self.allowance('mg3', 360)
		islands = self.data['MICROGRIDS']
		# The retry numbers the islands the other way round, so the old mg3 is now mg0.
		self.data['MICROGRIDS'] = {'mg0': islands['mg3'], 'mg1': islands['mg1'], 'mg2': islands['mg2'], 'mg3': islands['mg0']}
		with resume.stage(Path.cwd(), limits):
			design.run_reopt(self.data, self.logger, True)
		for name in self.data['MICROGRIDS']:
			inputs = json.loads(Path(f'reopt_{name}/allInputData.json').read_text())
			self.assertEqual(int(inputs['maxRuntimeSeconds']), 360 if name == 'mg0' else 240, name)
		warnings = Path('user_warnings.txt')
		self.assertNotIn('timed out in the failed attempt', warnings.read_text() if warnings.exists() else '')
		# The retry leaves the loads of the old mg3 out of every island.
		self.data['MICROGRIDS'] = {'mg0': islands['mg0'], 'mg1': islands['mg1'], 'mg2': islands['mg2']}
		with resume.stage(Path.cwd(), limits):
			design.run_reopt(self.data, self.logger, True)
		for name in self.data['MICROGRIDS']:
			inputs = json.loads(Path(f'reopt_{name}/allInputData.json').read_text())
			self.assertEqual(int(inputs['maxRuntimeSeconds']), 240, name)
		self.assertIn('mg3 timed out in the failed attempt, but no microgrid of this run has the same loads.',
			Path('user_warnings.txt').read_text())

	def test_changed_tariff_on_retry_of_first_run_solves_two_islands(self):
		os.chdir(self.source.parent.parent)
		self.source.rename('first-run')
		os.chdir('first-run')
		self.stop_after_three()
		self.data['MICROGRIDS']['mg1']['parameter_overrides']['reopt_inputs']['energyCost'] = .31
		self.retry()
		self.assertEqual(self.solves, ['reopt_mg1', 'reopt_mg3'])
		self.assertEqual(len(self.profiles), 1)

	def test_unstamped_and_changed_files_trigger_new_solves(self):
		self.stop_after_three()
		Path('.reopt_mg0.sha256').unlink()
		# A valid-looking edit outside the dispatch checks still changes the fingerprint.
		path = Path('reopt_mg2/results.json')
		path.write_text(json.dumps(dict(json.loads(path.read_text()), extra_result=123)))
		self.retry()
		self.assertEqual(self.solves, ['reopt_mg0', 'reopt_mg2', 'reopt_mg3'])

	def test_solver_upgrade_refreshes_reference_and_islands(self):
		self.stop_after_three()
		with patch.object(resume, 'solver_version', return_value='updated solver'):
			self.retry()
		self.assertEqual(len(self.profiles), 2)
		self.assertEqual(len(self.solves), 4)

	def test_corrupt_reference_is_rebuilt_and_a_changed_resource_invalidates_solves(self):
		self.stop_after_three()
		Path('production_factor_series.csv').write_text('truncated')
		self.factor = .6
		self.retry()
		self.assertEqual(len(self.profiles), 2)
		self.assertEqual(len(self.solves), 4)

	def test_retry_scope_does_not_outlive_a_preparation_error(self):
		with self.assertRaises(ValueError), resume.stage(self.source):
			self.assertTrue(resume.retrying())
			os.chdir(self.source.parent)
			self.assertFalse(resume.retrying())
			os.chdir(self.source)
			raise ValueError('invalid inputs')
		self.assertFalse(resume.retrying())

	def test_partial_wind_is_never_resumed(self):
		def partial(directory, *args):
			if directory == 'reopt_mg1':
				path = Path(directory, 'allInputData.json')
				path.write_text(json.dumps(dict(json.loads(path.read_text()), windFallbackCalendarVersion=0)))

		with patch.object(design, '_maybe_inject_wind_speed_fallback', partial):
			self.stop_after_three()
		self.retry()
		self.assertEqual(self.solves, ['reopt_mg1', 'reopt_mg3'])


if __name__ == '__main__':
	unittest.main()
