"""A submitted GUI run owns its project until the worker exits."""
from io import BytesIO
import json
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


def _pause_run(target, ready, resume):
	# Pause after receiving the worker target, before it copies staged files.
	# Do not start any solver or call the target in this test.
	ready.set()
	resume.wait(30)


class ProjectWriteTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / 'projects' / 'west'
		self.project.mkdir(parents=True)
		self.saved = self.project / 'allInputData.json'
		sample = Path(__file__).resolve().parents[1] / 'data' / 'projects' / 'lehigh4mgs' / 'allInputData.json'
		self.inputs = dict(json.loads(sample.read_text()), MODEL_DIR='west', CRITICAL_LOADS=['school'],
			MICROGRIDS={'mg': dict(loads=['school'], gen_bus='site', switch='main', gen_obs_existing=[],
			                       parameter_overrides={'reopt_inputs': {}})})
		self.saved.write_text(json.dumps(self.inputs))
		(self.project / 'output_final.html').touch()
		(self.project / 'circuit.dss').write_text('clear\nnew object=circuit.campus bus1=source basekv=12.47\n'
			'new object=line.main bus1=source bus2=site phases=3\n'
			'new object=load.school bus1=site phases=3 kv=12.47 kw=100\n'
			'makebuslist\nsetbusxy bus=source x=-71 y=42\nsetbusxy bus=site x=-71.01 y=42.01\n')
		for change in (patch.object(mgu, 'MGU_DIR', str(self.root)),
		               patch.object(mgu, 'PROJ_DIR', str(self.project.parent)), patch.object(gui.time, 'sleep')):
			change.start()
			self.addCleanup(change.stop)
		self.client = gui.app.test_client()

	def submit(self, kw, **overrides):
		reopt = dict(self.inputs['REOPT_INPUTS'], batterySocMinFraction=0.2, urdbResponse='')
		form = {k: json.dumps(v) if isinstance(v, bool) else str(v) for k, v in reopt.items()}
		form.update(MODEL_DIR='west', DESCRIPTION='', QSTS_STEPS='10', singlePhaseRelayCost='300',
			threePhaseRelayCost='1000', OUTAGES_PATH='', HISTORICAL_OUTAGES=(BytesIO(), ''),
			DSS_PATH='circuit.dss', FAULTED_LINES='', CRITICAL_LOADS='["school"]',
			MG_DEF_METHOD='', mgQuantity='1', PARTITION_PARAMS=json.dumps(self.inputs['MICROGRIDS']),
			mgParameterOverrides='{}', LOAD_CSV=(BytesIO(('school\n' + f'{kw}\n' * 8760).encode()), 'loads.csv'))
		form.update(overrides)
		return self.client.post('/run', data=form)

	def upload(self, name):
		circuit = (self.project / 'circuit.dss').read_bytes()
		return self.client.post('/uploadDss', data=dict(MODEL_DIR=name, onEditFlow='true',
			BASE_DSS_NAME=(BytesIO(circuit), 'circuit.dss')))

	def pause_worker(self):
		ready, resume = multiprocessing.Event(), multiprocessing.Event()
		process = multiprocessing.Process

		def pause(target, args):
			self.worker = process(target=_pause_run, args=(target, ready, resume))
			return self.worker

		with patch.object(gui.multiprocessing, 'Process', pause):
			response = self.submit(100)
		self.assertEqual(response.status_code, 302, response.data)
		self.addCleanup(self.worker.join, 10)
		self.addCleanup(resume.set)
		self.assertTrue(ready.wait(15))
		return response, resume

	def test_run_owns_staged_inputs_and_project_until_worker_finishes(self):
		_, resume = self.pause_worker()
		with patch.object(gui.multiprocessing, 'Process') as other:
			self.assertEqual(self.submit(999).status_code, 409)
			other.assert_not_called()
		load = self.root / 'uploads' / 'LOAD_CSV_west'
		self.assertEqual(load.read_text().splitlines()[1], '100')

		self.assertEqual(self.upload('west').status_code, 409)
		self.assertEqual(self.upload('east').status_code, 200)
		wizard = dict(MODEL_DIR='west', onEditFlow='true', latitude='42', longitude='-71', json=json.dumps([
			dict(type='substation', name='north', basekv=12.47),
			dict(type='feeder', name='main', parent='north'),
			dict(type='load', name='school', parent='main', kw=100)]))
		self.assertEqual(self.client.post('/wizard_to_dss', data=wizard).status_code, 409)
		self.assertFalse((self.root / 'uploads' / 'BASE_DSS_west').exists())
		self.assertEqual(self.client.post('/delete/west', headers={'Origin': 'http://localhost'}).status_code, 409)
		self.assertEqual(self.client.post('/duplicate', json={'project': 'west', 'new_name': 'copy'}).status_code, 409)
		self.assertEqual(self.client.get('/edit/west').status_code, 200)
		self.assertTrue(self.saved.exists())
		resume.set()
		self.worker.join(10)
		self.assertEqual(self.worker.exitcode, 0)
		self.assertEqual(self.client.post('/wizard_to_dss', data=wizard).status_code, 200)
		self.assertEqual(self.client.post('/duplicate', json={'project': 'west', 'new_name': 'copy'}).status_code, 200)

	def test_estimator_settings_reach_worker_with_csv(self):
		building = dict(name='school', kind='PrimarySchool', unit='peak', size=100)
		settings = dict(city='Chicago', year=2017, buildings=[building])
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.submit(100, BUILDING_ESTIMATES=json.dumps(settings))
		self.assertEqual(response.status_code, 302, response.data)
		self.assertEqual(worker.call_args.kwargs['args'][0]['BUILDING_ESTIMATES'], settings)

	def test_invalid_building_details_stop_before_start(self):
		building = dict(name='school', kind='PrimarySchool', unit='peak', size=100)
		for bad in (dict(name='another'), dict(kind='other'), dict(unit='kw'), dict(size=float('inf')),
				dict(size=-2), dict(size=True), dict(size=0), dict(typo=1)):
			with self.subTest(bad=bad), patch.object(gui.multiprocessing, 'Process') as worker:
				settings = dict(city='Chicago', year=2017, buildings=[dict(building, **bad)])
				response = self.submit(100, BUILDING_ESTIMATES=json.dumps(settings))
				self.assertEqual(response.status_code, 400, response.data)
				self.assertIn('building estimates', response.json['message'])
				worker.assert_not_called()

	def test_fetch_submission_gets_the_progress_url_without_waiting_or_redirecting(self):
		self.client.environ_base['HTTP_ACCEPT'] = 'application/json'
		with patch.object(gui.multiprocessing, 'Process') as process, patch.object(gui.time, 'sleep') as wait:
			response = self.submit(100)
			process.return_value.start.assert_called_once()
			wait.assert_not_called()
		self.assertEqual(response.status_code, 202)
		self.assertEqual(response.get_json(), {'url': '/load/west'})

	def test_starting_worker_hides_the_previous_result_until_the_run_starts(self):
		(self.project / 'logs.log').write_text('old run')
		response, resume = self.pause_worker()
		# The worker still owns the project, but hasn't opened the run marker yet.
		self.assertEqual(self.client.get('/get_logs/west').get_json(), {'logs': []})
		with self.subTest(previous='complete'):
			self.assertEqual(self.client.get('/check_status/west').get_json(), {'status': 'in_progress'})
			self.assertEqual(self.client.get(response.location).status_code, 200)
		(self.project / '0crashed.txt').touch()
		with self.subTest(previous='crashed'):
			self.assertEqual(self.client.get('/check_status/west').get_json(), {'status': 'in_progress'})
		(self.project / '0crashed.txt').unlink()
		(self.project / '.mgu-run').write_text('a' * 32)
		(self.project / '0running.txt').touch()
		with self.subTest(previous='interrupted'):
			self.assertEqual(self.client.get('/check_status/west').get_json(), {'status': 'in_progress'})
			self.assertEqual(self.client.get('/get_logs/west').get_json(), {'logs': []})
		self.project.rename(self.root / 'saved')
		with self.subTest(previous='new'):
			self.assertEqual(self.client.get('/check_status/west').get_json(), {'status': 'in_progress'})
			self.assertEqual(self.client.get(response.location).status_code, 200)
		resume.set()
		self.worker.join(10)
		self.assertEqual(self.worker.exitcode, 0)
		self.assertEqual(self.client.get('/check_status/west').status_code, 404)

	def test_copy_reserves_its_destination_before_publishing_it(self):
		copytree = gui.shutil.copytree
		during_copy = []

		def copy(source, target):
			with gui.app.app_context():
				self.assertEqual(self.client.get('/check_status/west').get_json()['status'], 'complete')
				during_copy.append(self.upload('copy').status_code)
			return copytree(source, target)

		with patch.object(gui.shutil, 'copytree', copy):
			response = self.client.post('/duplicate', json={'project': 'west', 'new_name': 'copy'})
		self.assertEqual(response.status_code, 200)
		self.assertEqual(during_copy, [409])
		self.assertEqual(self.upload('copy').status_code, 200)

	def test_retry_after_launch_failure_and_orphaned_marker(self):
		(self.project / '0running.txt').touch()
		with patch.object(gui.multiprocessing, 'Process') as process:
			process.return_value.start.side_effect = ValueError('worker unavailable')
			self.assertEqual(self.submit(100).status_code, 400)
			process.return_value.start.side_effect = None
			self.assertEqual(self.submit(200).status_code, 302)
			self.assertEqual(process.return_value.start.call_count, 2)

	def test_launch_failure_does_not_publish_new_upload_or_reserve_name(self):
		self.assertEqual(self.upload('west').status_code, 200)
		(self.project / 'circuit_original.dss').write_text('last successful upload')
		staged = self.root / 'uploads' / 'BASE_DSS_west'
		fields = dict(DSS_PATH='Direct to uploads folder.', circuit_version=gui._circuit_version(str(staged)))
		with patch.object(gui.multiprocessing, 'Process') as worker:
			worker.return_value.start.side_effect = ValueError('unavailable')
			self.assertEqual(self.submit(100, onEditFlow='true', **fields).status_code, 400)
			self.assertEqual((self.project / 'circuit_original.dss').read_text(), 'last successful upload')
			self.project.rename(self.root / 'previous')
			self.assertEqual(self.submit(100, onEditFlow='false', **fields).status_code, 400)
			self.assertFalse(self.project.exists())
			worker.return_value.start.side_effect = None
			self.assertEqual(self.submit(100, onEditFlow='false', **fields).status_code, 302)
