"""Exercise GUI lifecycle, including real process cancellation, without a solver."""
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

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
	def test_compact_microgrid_inputs(self):
		from flask import render_template
		from microgridup_gui import app
		inputs = dict(MICROGRIDS={
			'mg0': dict(gen_bus='634', switch='632633', loads=['clinic', 'office'],
				gen_obs_existing=['solar_634'], parameter_overrides=dict(reopt_inputs={})),
			'mg1': dict(gen_bus='675', switch='692675', loads=['<lab>'],
				gen_obs_existing=[], parameter_overrides=dict(reopt_inputs={'fuelAvailable': 0}))})
		with app.test_request_context():
			page = render_template('template_in_progress.html', model_name='campus',
				in_data=inputs, status='in_progress')
		boxes = page.split('class="chunk microgrid">')[1:]
		self.assertEqual(len(boxes), 2)
		a, b = [' '.join(box.split('</div>')[0].split()) for box in boxes]
		self.assertEqual(a, '<em>mg0</em> · Bus 634 · Switch 632633 · Equipment solar_634 · Loads clinic, office')
		self.assertEqual(b, '<em>mg1</em> · Bus 675 · Switch 692675 · Loads &lt;lab&gt; · fuelAvailable 0')

	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.folder = Path(temp.name)

	def test_retry_budget_tracks_only_failed_timeouts_in_this_project(self):
		state = dict(stage='sizing', issues={'mg0': 'timeout', 'mg1': 'timeout', 'mg2': 'fuel', 'other': 'timeout'},
			islands={'mg0': dict(status='failed', limit=360), 'mg1': dict(status='failed')})
		inputs = dict(REOPT_INPUTS={'maxRuntimeSeconds': 240}, MICROGRIDS={'mg0': {}, 'mg1': {}, 'mg2': {}})
		snapshot = self.folder / '.mgu-stage'
		snapshot.write_text(json.dumps(state))
		self.assertEqual(progress.retry_limits(self.folder, inputs), {'mg0': 540, 'mg1': 360})
		inputs['MICROGRIDS']['mg1'] = dict(parameter_overrides=dict(reopt_inputs={'maxRuntimeSeconds': 80000}))
		state['islands']['mg0']['limit'] = 86400
		snapshot.write_text(json.dumps(state))
		self.assertEqual(progress.retry_limits(self.folder, inputs), {'mg1': 86400})
		snapshot.write_text('{')
		self.assertEqual(progress.retry_limits(self.folder, inputs), {})

	def test_island_progress_hides_worker_details_and_excludes_wait_time(self):
		state = dict(stage='sizing', islands={'mg0': dict(status='queued'),
			'mg1': dict(status='running', started=40.75), 'mg2': dict(status='failed', seconds=7, error='private'),
			'mg3': dict(status='reused', seconds=0), 'invalid': dict(status='unknown')})
		(self.folder / '.mgu-stage').write_text(json.dumps(state))
		rows = progress.island_activity(state, 60)
		self.assertEqual(rows, [dict(name='mg0', status='queued'), dict(name='mg1', status='running', seconds=19),
			dict(name='mg2', status='failed', seconds=7), dict(name='mg3', status='reused', seconds=0)])
		self.assertEqual(progress.stopped_islands(self.folder), rows[2:])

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

	def test_run_stage_uses_server_time_and_ignores_stale_or_damaged_files(self):
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(self.folder)
		progress.record_stage('hosting')
		self.assertFalse(Path('.mgu-stage').exists())  # No changes to CLI runs.
		Path('.mgu-run').touch()
		os.utime('.mgu-run', (100, 100))
		Path('logs.log').write_text('from previous attempt')
		os.utime('logs.log', (90, 90))
		with patch.object(progress.time, 'time', return_value=200):
			for value in ('{', '[]', '{"stage": null}', '{"stage": "do not display"}'):
				Path('.mgu-stage').write_text(value)
				self.assertEqual(progress.activity(self.folder), dict(stage='Starting analysis', elapsed_seconds=100))
			progress.record_stage('sizing', finished=1, total=4)
			os.utime('logs.log', (150, 150))
			self.assertEqual(progress.activity(self.folder), dict(stage='Sizing microgrids with REopt · 1 of 4 jobs finished',
				elapsed_seconds=100, log_age_seconds=50))
			with patch.object(Path, 'replace', side_effect=OSError('disk full')):
				progress.record_stage('report')
			self.assertIn('Sizing', progress.activity(self.folder)['stage'])
			progress.record_stage('sizing', finished=1, total=1, islands={'mg0': dict(status='complete', seconds=45)})
			progress.record_stage('circuit')
			progress.record_stage('report')
			self.assertEqual(progress.activity(self.folder)['islands'], [dict(name='mg0', status='complete', seconds=45)])
			progress.clear_markers(self.folder)
			self.assertFalse(Path('.mgu-stage').exists())
			self.assertFalse(Path('.mgu-stage.tmp').exists())
			self.assertEqual(progress.activity(self.folder), {})

	def test_island_failures_only_show_fixed_hints_for_this_attempt(self):
		from concurrent.futures import ThreadPoolExecutor
		import logging
		import microgridup as mgu
		import microgridup_design as design
		import microgridup_gui as gui
		self.addCleanup(os.chdir, Path.cwd())
		project = self.folder / 'study'
		project.mkdir()
		os.chdir(project)
		Path('.mgu-run').touch()
		data = dict(REOPT_INPUTS={}, MICROGRIDS={'east': {}, 'west': {}, 'south': {}})
		Path('allInputData.json').write_text(json.dumps(data))
		def worker(_data, name, *_):
			if name == 'east':
				raise design.ReoptRunError("PVWatts timed out https://example.org?api_key=PRIVATE")
			if name == 'west':
				raise design.ReoptRunError('REopt could not compare the existing-system baseline.')
		with patch.object(design.concurrent.futures, 'ProcessPoolExecutor', ThreadPoolExecutor), \
				patch.object(design, '_multiprocessing_run', side_effect=worker), \
				patch.object(design, '_create_production_factor_series_csv', return_value=None), \
				patch.object(design.resume, 'solver_version', return_value=None), self.assertRaisesRegex(Exception, 'east'):
			design.run_reopt(data, logging.getLogger(__name__), True)
		self.assertNotIn('PRIVATE', Path('.mgu-stage').read_text())
		self.assertEqual(dict(progress.failure_hints(project, data)),
			dict(east=progress.HINTS['resources'], west=progress.HINTS['baseline']))
		Path('.mgu-run').unlink()
		Path('0crashed.txt').touch()
		Path('logs.log').write_text('https://example.org?api_key=PRIVATE&lat=42')
		with patch.object(mgu, 'PROJ_DIR', str(self.folder)), patch.object(mgu, 'MGU_DIR', str(self.folder)):
			client = gui.app.test_client()
			page = client.get('/load/study')
			self.assertIn('<strong>east</strong>', page.text)
			self.assertIn(progress.HINTS['resources'], page.text)
			self.assertIn(progress.HINTS['baseline'], page.text)
			self.assertNotIn('PRIVATE', page.text)
			for suffix in ('', '?offset=0'):
				log = client.get('/get_logs/study' + suffix).json
				self.assertEqual(log['logs'], ['https://example.org?api_key=[redacted]&lat=42'])
			self.assertEqual(log['offset'], Path('logs.log').stat().st_size)
		progress.clear_markers(project)
		self.assertFalse(progress.failure_hints(project, data))

	def test_failure_categories_distinguish_weather_and_time_limits(self):
		for message, code in [
			('Time limit reached', 'timeout'),
			('PVWatts timed out while fetching resource data', 'resources'),
			('Not enough memory', 'memory'),
			('Unusable REopt result in reopt_mg0: Generator fuel use exceeds the available fuel.', 'fuel'),
			('Battery minimum state of charge must be between 0 and 1.', 'battery'),
			('Unusable REopt result in reopt_mg0: inconsistent dispatch', 'result'),
			('REopt failed (reopt_mg0/results.json).', 'design'),
		]:
			self.assertEqual(progress.solver_issue(Exception(message)), code)

	def test_progress_routes_target_attempt_and_keep_successful_report_accessible(self):
		import fcntl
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
				(attempt / '.mgu-stage').write_text('{"stage":"powerflow"}')
				payload = client.get('/check_status/west').get_json()
				self.assertEqual(payload['stage'], 'Simulating grid-connected power flow')
				self.assertGreaterEqual(payload['elapsed_seconds'], 0)
				self.assertEqual(payload['status'], 'in_progress')
				self.assertTrue(payload['inputs_ready'])
				self.assertEqual(payload['run_id'], token)
				page = client.get('/load/west')
				self.assertEqual(page.status_code, 200)
				self.assertIn(b'id="cancel-run"', page.data)
				before_hidden = page.text.split('id="run-actions"')[0]
				self.assertIn('/data/projects/west/output_final.html', before_hidden)
				self.assertIn('target="_blank" rel="noopener">Last successful report', before_hidden)
				self.assertNotIn('/edit/', before_hidden)
				response = client.get('/get_logs/west?offset=0').get_json()
				self.assertEqual(response['logs'], ['working'])
				self.assertEqual(response['offset'], 7)
				self.assertEqual(client.post('/cancel/west', json={}).status_code, 409)
				self.assertEqual(client.post('/cancel/west', json={'run_id':token}).status_code, 202)
				self.assertEqual(client.get('/check_status/west').get_json()['status'], 'cancelling')
			self.assertEqual(client.get('/check_status/west').get_json()['status'], 'interrupted')
			self.assertEqual((live / 'output_final.html').read_text(), 'last good report')
