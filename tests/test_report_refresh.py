"""Rebuild report pages without touching the original model or simulation evidence."""
import fcntl
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


class RefreshTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		root = Path(temp.name)
		app = Path(__file__).resolve().parents[1]
		(root / 'templates').symlink_to(app / 'templates', target_is_directory=True)
		project = self.project = root / 'projects' / 'campus'
		project.mkdir(parents=True)
		for key, path in [('MGU_DIR', root), ('PROJ_DIR', project.parent)]:
			change = patch.object(mgu, key, str(path))
			change.start()
			self.addCleanup(change.stop)
		self.client = gui.app.test_client()
		self.url = '/refresh_report/campus'
		(project / 'output_final.html').write_text('last good report')
		(project / 'overview.html').write_text('previous overview')
		(project / 'output_control.html').write_text('original controls')
		(project / 'user_warnings.txt').write_text('saved warning\n')
		(project / 'reopt_old').mkdir()
		(project / 'reopt_old/cleanMicrogridDesign.html').write_text('old island')
		self.example = app / 'data/projects/lehigh1mg'

	def load_sample(self):
		for pattern in ('allInputData.json', 'ultimate_rep_*.csv', 'mg_add_cost_*.csv', 'reopt_mg0/*.json',
				'reopt_mg0/*.csv', 'loads.csv', 'loads_original.csv', 'circuit.dss'):
			for source in self.example.glob(pattern):
				target = self.project / source.relative_to(self.example)
				target.parent.mkdir(exist_ok=True)
				shutil.copyfile(source, target)

	def test_refresh_renders_design_and_keeps_inputs_results_and_simulation_pages(self):
		self.load_sample()
		unchanged = ['allInputData.json', 'reopt_mg0/results.json', 'output_control.html',
			'user_warnings.txt', 'reopt_old/cleanMicrogridDesign.html']
		saved = {name: (self.project / name).read_bytes() for name in unchanged}
		with patch.object(mgu, 'main', side_effect=AssertionError('unexpected simulation')), \
				patch.object(mgu, '_comparison_folders', side_effect=AssertionError('unexpected solve')):
			response = self.client.post(self.url)
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(response.json['url'], '/load/campus')
		for name, content in saved.items():
			self.assertTrue((self.project / name).read_bytes() == content, name)
		overview = (self.project / 'overview.html').read_text()
		self.assertIn('Report refreshed from saved results', overview)
		self.assertIn('saved warning', overview)
		self.assertIn('Plotly.newPlot', (self.project / 'reopt_mg0/cleanMicrogridDesign.html').read_text())
		self.assertIn('campus', (self.project / 'view_inputs.html').read_text())
		navigation = (self.project / 'output_final.html').read_text()
		self.assertIn('reopt_mg0/cleanMicrogridDesign.html', navigation)
		self.assertNotIn('reopt_old', navigation)

	def test_missing_result_cannot_replace_any_page(self):
		self.load_sample()
		(self.project / 'reopt_mg0/results.json').unlink()
		response = self.client.post(self.url)
		self.assertEqual(response.status_code, 400)
		self.assertIn('results.json', response.json['message'])
		self.assertEqual((self.project / 'overview.html').read_text(), 'previous overview')
		self.assertEqual((self.project / 'output_final.html').read_text(), 'last good report')
		self.assertFalse(list(self.project.parent.glob('.refresh-*')))

	def test_unrelated_cost_file_blocks_refresh(self):
		self.load_sample()
		(self.project / 'mg_add_cost_mg0.csv').write_text('Microgrid,Location\nother,building\n')
		response = self.client.post(self.url)
		self.assertEqual(response.status_code, 400)
		self.assertIn('do not match mg0', response.json['message'])
		self.assertEqual((self.project / 'output_final.html').read_text(), 'last good report')

	def test_later_attempt_that_failed_or_runs_leaves_the_report_in_place(self):
		self.load_sample()
		attempt = gui._pending(self.project)
		attempt.mkdir(parents=True)
		(attempt / '0crashed.txt').touch()
		response = self.client.post(self.url)
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertIn('Report refreshed from saved results', (self.project / 'overview.html').read_text())
		self.assertEqual([path.name for path in attempt.iterdir()], ['0crashed.txt'])
		# A running attempt holds the project lock until it has published its report
		uploads = Path(mgu.MGU_DIR) / 'uploads'
		uploads.mkdir(exist_ok=True)
		with (uploads / '.project-campus').open('ab') as lock:
			fcntl.flock(lock, fcntl.LOCK_EX)
			response = self.client.post(self.url)
		self.assertEqual(response.status_code, 409)
		self.assertIn('is busy', response.json['message'])

	def test_incomplete_and_busy_projects_are_unchanged(self):
		(self.project / '0running.txt').touch()
		self.assertEqual(self.client.post(self.url).status_code, 409)
		(self.project / '0running.txt').unlink()
		(self.project / 'output_final.html').unlink()
		self.assertEqual(self.client.post(self.url).status_code, 409)
		self.assertEqual((self.project / 'overview.html').read_text(), 'previous overview')
