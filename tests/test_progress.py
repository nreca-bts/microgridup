"""Exercise GUI lifecycle, including real process cancellation, without a solver."""
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import microgridup_progress as progress


def _finish(directory):
	(directory / 'output_final.html').touch()


def _fail(directory):
	(directory / '0crashed.txt').touch()


def _interrupt(directory):
	(directory / '0running.txt').touch()
	os._exit(1)


def _simulate_solver(directory):
	# A separate process stands in for the executable started by REopt.
	script = '''
import signal
import sys
from pathlib import Path
import time
def stop(*args):
    Path('stopped').touch()
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
Path('ready').touch()
time.sleep(20)
'''
	subprocess.run([sys.executable, '-c', script], cwd=directory, check=True)


class ProgressTests(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.folder = Path(temp.name)

	def test_cancel_children_only_for_the_current_attempt(self):
		worker = multiprocessing.Process(target=progress.supervise,
			args=(self.folder, _simulate_solver, self.folder))
		worker.start()
		try:
			deadline = time.monotonic() + 10
			while not (self.folder / 'ready').exists() and time.monotonic() < deadline:
				time.sleep(.05)
			self.assertTrue((self.folder / 'ready').exists())
			token = progress.run_id(self.folder)
			self.assertIsNotNone(token)
			self.assertEqual(progress.cancel(self.folder, 'stale-token')[1], 409)
			self.assertEqual(progress.status(self.folder), 'in_progress')
			self.assertEqual(progress.cancel(self.folder, token)[1], 202)
			self.assertEqual(progress.status(self.folder), 'cancelling')
			worker.join(10)
			self.assertEqual(worker.exitcode, 0)
			self.assertTrue((self.folder / 'stopped').exists())
			self.assertEqual(progress.status(self.folder), 'cancelled')
			self.assertEqual(progress.cancel(self.folder, token)[1], 409)
			self.assertIsNone(progress.run_id(self.folder))
		finally:
			if worker.is_alive():
				progress.cancel(self.folder, progress.run_id(self.folder))
				worker.join(10)

	def test_failed_interrupted_and_successful_solver_exits(self):
		for target, outcome in ((_fail, 'crashed'), (_interrupt, 'interrupted'), (_finish, 'complete')):
			with self.subTest(outcome):
				progress.clear_markers(self.folder)
				self.assertEqual(progress.supervise(self.folder, target, self.folder), outcome)
				self.assertEqual(progress.status(self.folder), outcome if outcome != 'complete' else None)
				self.assertFalse((self.folder / '0running.txt').exists())
				self.assertIsNone(progress.run_id(self.folder))

	def test_stale_supervisor_lock_and_cli_marker(self):
		(self.folder / '0running.txt').touch()
		self.assertIsNone(progress.status(self.folder))
		(self.folder / '.mgu-run').write_text('f' * 32)
		self.assertEqual(progress.status(self.folder), 'interrupted')
		self.assertEqual(progress.cancel(self.folder, 'f' * 32)[1], 409)
		progress.clear_markers(self.folder)
		self.assertIsNone(progress.status(self.folder))

	def test_report_does_not_link_temporary_run_markers(self):
		import microgridup as mgu
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(self.folder)
		for name in ('.mgu-run', '.cancel-' + 'a' * 32, '0running.txt', 'logs.log'):
			Path(name).touch()
		data = dict(MICROGRIDS={}, OUTAGE_CSV=None, ADDITIONAL_LOADSHAPE_CSV=None)
		self.assertEqual(mgu._report_files(data, {}, False), ['logs.log'])

	def test_log_cursor_tracks_bytes_and_not_characters(self):
		path = self.folder / 'logs.log'
		self.assertEqual(progress.log_page(self.folder, {})['logs'], [])
		path.write_text('First Δ\n')
		first = progress.log_page(self.folder, {'offset': 'invalid'})
		self.assertEqual(first['logs'], ['First Δ\n'])
		self.assertEqual(first['offset'], len('First Δ\n'.encode()))
		with path.open('a') as log:
			log.write('Second\n')
		second = progress.log_page(self.folder, first)
		self.assertFalse(second['reset'])
		self.assertEqual(second['logs'], ['Second\n'])
		self.assertEqual(progress.log_page(self.folder, second)['logs'], [])
		path.write_text('Short\n')
		self.assertTrue(progress.log_page(self.folder, second)['reset'])
		path.rename(self.folder / 'previous.log')
		path.write_text('Replacement with more bytes\n')
		self.assertEqual(progress.log_page(self.folder, second)['logs'], ['Replacement with more bytes\n'])

	def test_progress_routes_target_attempt_and_keep_successful_report_accessible(self):
		import fcntl
		from unittest.mock import patch
		import microgridup as mgu
		import microgridup_gui as gui
		live = self.folder / 'west'
		live.mkdir()
		(live / 'output_final.html').write_text('last good report')
		(live / 'logs.log').write_text('old')
		attempt = gui._pending(live)
		attempt.mkdir(parents=True)
		(attempt / 'allInputData.json').write_text('{"MODEL_DIR":"west"}')
		(attempt / 'logs.log').write_text('working')
		client = gui.app.test_client()
		with patch.object(mgu, 'PROJ_DIR', str(self.folder)), patch.object(mgu, 'MGU_DIR', str(self.folder)):
			token = 'a' * 32
			with (attempt / '.mgu-run').open('w') as lock:
				fcntl.flock(lock, fcntl.LOCK_EX)
				lock.write(token)
				lock.flush()
				payload = client.get('/check_status/west').get_json()
				self.assertEqual(payload['status'], 'in_progress')
				self.assertTrue(payload['inputs_ready'])
				self.assertEqual(payload['run_id'], token)
				page = client.get('/load/west')
				self.assertEqual(page.status_code, 200)
				self.assertIn(b'id="cancel-run"', page.data)
				self.assertIn(b'/data/projects/west/output_final.html', page.data)
				response = client.get('/get_logs/west?offset=0').get_json()
				self.assertEqual(response['logs'], ['working'])
				self.assertEqual(response['offset'], 7)
				self.assertEqual(client.post('/cancel/west', json={}).status_code, 409)
				self.assertEqual(client.post('/cancel/west', json={'run_id':token}).status_code, 202)
				self.assertEqual(client.get('/check_status/west').get_json()['status'], 'cancelling')
			self.assertEqual(client.get('/check_status/west').get_json()['status'], 'interrupted')
			self.assertEqual((live / 'output_final.html').read_text(), 'last good report')
