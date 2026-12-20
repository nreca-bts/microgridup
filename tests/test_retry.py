"""Editing or retrying a project uses a single version of its saved inputs."""
import fcntl
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui
import microgridup_resume as resume


class RetryTests(unittest.TestCase):
	def setUp(self):
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		self.root = Path(tmp.name)
		self.live = self.root / 'projects' / 'west'
		self.failed = gui._pending(self.live)
		for key, path in [('MGU_DIR', self.root), ('PROJ_DIR', self.live.parent)]:
			change = patch.object(mgu, key, str(path))
			change.start()
			self.addCleanup(change.stop)
		defaults = Path(__file__).resolve().parents[1] / 'static' / 'lehigh_3mg_inputs.json'
		self.settings = json.loads(defaults.read_text())['REOPT_INPUTS']
		self.group = dict(loads=['school'], gen_bus='site', switch='main', gen_obs_existing=[],
			parameter_overrides={'reopt_inputs': {'solarCost': 1250}})
		for path, meter in [(self.live, 'clinic'), (self.failed, 'school')]:
			path.mkdir(parents=True)
			(path / 'circuit.dss').write_text('clear\nnew object=circuit.campus bus1=source basekv=12.47\n'
				'new object=line.main bus1=source bus2=site phases=3\n'
				f'new object=load.{meter} bus1=site phases=3 kv=12.47 kw=100\nmakebuslist\n'
				'setbusxy bus=source x=-71 y=42\nsetbusxy bus=site x=-71.01 y=42.01\n')
			(path / 'loads_original.csv').write_text(meter + '\n' + '80\n' * 8760)
			(path / 'loads.csv').write_text(meter + '\n' + '90\n' * 8760)
			(path / 'outages.csv').write_text('ComponentAff,Start,Finish,Duration_min,Meters Affected\n'
				f'main,2020-02-02 01:00,2020-02-02 02:00,60,{meter}\n')
			(path / 'additional_loadshape.csv').write_text('1\n' * 8760)
			(path / 'circuit_original.zip').write_text(meter)
			(path / 'importWarning.txt').write_text(meter + ' import')
			inputs = dict(MODEL_DIR='west', BASE_DSS=str(path / 'circuit.dss'), LOAD_CSV=str(path / 'loads_original.csv'),
				OUTAGE_CSV=str(path / 'outages.csv'), ADDITIONAL_LOADSHAPE_CSV=str(path / 'additional_loadshape.csv'),
				ADDITIONAL_LOADSHAPE_METER=meter, UPLOAD_LOCATION={'latitude': 42, 'longitude': -71},
				MICROGRIDS={'mg0': dict(self.group, loads=[meter])}, CRITICAL_LOADS=[meter], FAULTED_LINES=[],
				QSTS_STEPS=10, LOAD_GROWTH_PERCENT=0, LOAD_GROWTH_SPECIFIC={}, singlePhaseRelayCost=300, threePhaseRelayCost=1000,
				CREATION_DATE='2026-01-01 00:00:00', DESCRIPTION=meter + ' design', REOPT_INPUTS=self.settings)
			(path / 'allInputData.json').write_text(json.dumps(inputs))
		(self.live / 'output_final.html').write_text('good report')
		(self.failed / '0cancelled.txt').touch()
		self.client = gui.app.test_client()
		self.published = self.contents()

	def contents(self):
		return {f.name: f.read_bytes() for f in self.live.iterdir()}

	def retry_query(self):
		page = self.client.get('/retry/west')
		self.assertEqual(page.status_code, 200, page.data[:200])
		match = re.search(r'id="retry-note" data-revision="([a-f0-9]+)"', page.text)
		self.assertIsNotNone(match)
		return '?retry=' + match[1]

	def edit_query(self):
		page = self.client.get('/edit/west')
		self.assertEqual(page.status_code, 200, page.data[:200])
		match = re.search(r'data-edit-revision="([a-f0-9]+)"', page.text)
		self.assertIsNotNone(match)
		return '?edit=' + match[1]

	def test_edit_selects_original_meters_even_if_saved_path_is_bare_or_stale(self):
		saved = self.live / 'allInputData.json'
		for stored, actual in [('loads_original.csv', 'loads_original.csv'), ('loads.csv', 'loads_original.csv'),
				('loads_original.csv', 'loads.csv')]:
			with self.subTest(stored=stored, actual=actual):
				if actual == 'loads.csv':
					(self.live / 'loads_original.csv').unlink()
				saved.write_text(json.dumps(dict(json.loads(saved.read_text()), LOAD_CSV=stored)))
				page = self.client.get('/edit/west')
				self.assertIn(f'name="LOAD_CSV_NAME" value="{actual}"', page.text)
				with self.client.get(f'/rfile/west/{actual}' + self.edit_query()) as meters:
					self.assertEqual(meters.text.splitlines()[:2], ['clinic', '90' if actual == 'loads.csv' else '80'])

	def test_stale_edit_cannot_mix_new_inputs_with_the_old_form_or_stage_uploads(self):
		form = dict(MODEL_DIR='west', onEditFlow='true', DSS_PATH='circuit.dss',
			circuit_version=gui._circuit_version(self.live / 'circuit.dss'))
		for name in ('loads_original.csv', 'additional_loadshape.csv', 'outages.csv', 'allInputData.json', 'loads.csv'):
			with self.subTest(name=name), patch.object(gui.multiprocessing, 'Process') as worker:
				if name == 'loads.csv':
					(self.live / 'loads_original.csv').unlink()
				query = self.edit_query()
				path = self.live / name
				path.write_bytes(path.read_bytes() + b'\n')
				self.assertNotEqual(query, self.edit_query())
				self.assertEqual(self.client.get(f'/rfile/west/{name}' + query).status_code, 409)
				response = self.client.post('/run' + query, data=dict(form, LOAD_CSV=(BytesIO(b'new'), 'new.csv')))
				self.assertEqual(response.status_code, 409)
				self.assertIn('Saved inputs changed', response.json['message'])
				worker.assert_not_called()
				self.assertFalse((self.root / 'uploads' / 'LOAD_CSV_west').exists())

	def test_reopened_editor_reads_only_the_selected_version(self):
		progress = self.client.get('/load/west').text
		self.assertIn('href="/retry/west">Retry latest attempt', progress)
		self.assertIn('href="/edit/west">Edit last successful study', progress)
		self.assertIn('clinic design', self.client.get('/edit/west').text)
		query = self.retry_query()
		# Reopen from disk with a new client and no previous browser state.
		self.client = gui.app.test_client()
		self.assertEqual(self.retry_query(), query)
		page = self.client.get('/retry/west').text
		self.assertIn('school design', page)
		self.assertIn('school import', page)
		self.assertNotIn('clinic design', page)
		for suffix, meter in [('', 'clinic'), (query, 'school')]:
			with self.client.get('/rfile/west/loads_original.csv' + suffix) as profile:
				self.assertEqual(profile.text.splitlines()[:2], [meter, '80'])
			loads = self.client.post('/getLoadsFromExistingFile' + suffix, json=dict(MODEL_DIR='west', CRITICAL_LOADS=[meter]))
			self.assertEqual(loads.json['critical_loads'], [meter])
		post = dict(modelDir='west', fileName='circuit.dss', critLoads=['school'], method='branch',
			circuit_version=gui._circuit_version(self.failed / 'circuit.dss'))
		with patch.object(gui, 'get_partition_counts', return_value={}) as counts:
			self.assertEqual(self.client.post('/getPartitionCounts' + query, json=post).status_code, 200)
			self.assertEqual(counts.call_args.args[0], str(self.failed / 'circuit.dss'))
			self.assertEqual(self.client.post('/getPartitionCounts', json=post).status_code, 409)
		os.chdir(self.root)
		with patch.object(gui.geo, 'map_omd'):
			old = self.client.post('/previewOldPartitions' + query, json=dict(MODEL_DIR='west',
				MICROGRIDS={'mg0': self.group}, CRITICAL_LOADS=['school']))
			self.assertEqual(old.status_code, 200, old.data)
			self.assertIn('/west/retry/', old.json['map_url'])
		self.assertEqual(self.contents(), self.published)

	def retry_form(self):
		form = {k: json.dumps(v) if isinstance(v, bool) else str(v) for k, v in self.settings.items()}
		form.update(MODEL_DIR='west', DESCRIPTION='new description', QSTS_STEPS='20', singlePhaseRelayCost='300',
			threePhaseRelayCost='1000', OUTAGES_PATH='outages.csv', HISTORICAL_OUTAGES='outages.csv',
			DSS_PATH='circuit.dss', FAULTED_LINES='', CRITICAL_LOADS='["school"]', MG_DEF_METHOD='', mgQuantity='1',
			PARTITION_PARAMS=json.dumps({'mg0': self.group}), mgParameterOverrides='{}', onEditFlow='true',
			circuit_version=gui._circuit_version(self.failed / 'circuit.dss'), LOAD_CSV_NAME='loads_original.csv',
			ADDITIONAL_LOADSHAPE_NAME='additional_loadshape.csv', ADDITIONAL_LOADSHAPE_METER='school')
		return form

	def test_extra_time_is_scoped_to_the_failed_attempt_and_computed_on_the_server(self):
		form = dict(self.retry_form(), retryLonger='999999')
		self.assertEqual(self.client.post('/run' + self.retry_query(), data=form).status_code, 409)
		(self.failed / '0cancelled.txt').rename(self.failed / '0crashed.txt')
		(self.failed / '.mgu-stage').write_text(json.dumps(dict(stage='sizing', issues={'mg0': 'timeout'},
			islands={'mg0': dict(status='failed', seconds=242, limit=240)})))
		self.assertIn('mg0 up to 360 s', self.client.get('/retry/west').text)
		self.assertEqual(self.client.get('/check_status/west').json['islands'],
			[dict(name='mg0', status='failed', seconds=242)])
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.client.post('/run' + self.retry_query(), data=form)
			self.assertEqual(response.status_code, 302, response.data)
			data, source, limits = worker.call_args.kwargs['args']
		self.assertEqual(source, self.failed)
		self.assertEqual(limits, {'mg0': {'seconds': 360, 'loads': ['school']}})
		self.assertNotIn('retryLonger', data)
		self.assertEqual(self.contents(), self.published)

	def test_changed_settings_and_files_survive_another_failure_and_publish_together(self):
		query = self.retry_query()
		form = self.retry_form()
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.client.post('/run' + query, data=form)
			self.assertEqual(response.status_code, 302, response.data)
			data, source = worker.call_args.kwargs['args']
		self.assertEqual(source, self.failed)
		for key in ('LOAD_CSV', 'BASE_DSS', 'OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV'):
			self.assertEqual(Path(data[key]).parent, self.failed)
		self.assertEqual(data['UPLOAD_LOCATION'], {'latitude': 42, 'longitude': -71})

		def fail(directory, target, inputs):
			# Exercise the actual input saver and stop before any solver starts.
			with patch.object(mgu, 'PROJ_DIR', mgu.PROJ_DIR), \
					patch.object(mgu.microgridup_hosting_cap, 'run_hosting_capacity', side_effect=RuntimeError('stop')) as solve:
				target(inputs)
				solve.assert_called_once()
			self.assertTrue((directory / '0crashed.txt').exists())
			return 'crashed'

		with patch.object(gui.progress, 'supervise', fail), patch.object(resume, 'stage', wraps=resume.stage) as stage:
			gui._run_project(data, source)
			stage.assert_called_once_with(self.failed, None)
		self.assertFalse((self.failed / mgu.INPUTS_PENDING).exists())
		self.assertEqual(self.contents(), self.published)
		self.assertIn('new description', self.client.get('/retry/west').text)
		self.assertNotEqual(query, self.retry_query())
		self.assertEqual(self.client.post('/run' + query, data=form).status_code, 409)
		form['LOAD_CSV'] = (BytesIO(('school\n' + '130\n' * 8760).encode()), 'new.csv')
		form.pop('LOAD_CSV_NAME')
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.client.post('/run' + self.retry_query(), data=form)
			self.assertEqual(response.status_code, 302, response.data)
			data, source = worker.call_args.kwargs['args']

		def finish(directory, target, inputs):
			self.assertEqual(self.contents(), self.published)
			shutil.copyfile(inputs['LOAD_CSV'], directory / 'loads_original.csv')
			(directory / 'output_final.html').write_text('updated report')
			return 'complete'

		with patch.object(gui.progress, 'supervise', finish), patch.object(mgu, '_render_input_report', return_value='inputs'):
			gui._run_project(data, source)
		self.assertEqual((self.live / 'output_final.html').read_text(), 'updated report')
		self.assertEqual((self.live / 'circuit_original.zip').read_text(), 'school')
		self.assertEqual((self.live / 'loads_original.csv').read_text().splitlines()[1], '130')
		self.assertEqual(self.client.get('/retry/west').status_code, 409)

	def test_interrupted_input_copy_does_not_offer_old_meters_with_new_settings(self):
		query = self.retry_query()
		data = json.loads((self.failed / 'allInputData.json').read_text())
		data.pop('CREATION_DATE')
		replacement = self.root / 'new.csv'
		replacement.write_text('school\n' + '130\n' * 8760)
		data.update(LOAD_CSV=str(replacement), QSTS_STEPS=20, DESCRIPTION='changed settings',
			singlePhaseRelayCost=300, threePhaseRelayCost=1000, LOAD_GROWTH_PERCENT=0, LOAD_GROWTH_SPECIFIC={})
		with patch.object(mgu, 'PROJ_DIR', mgu.PROJ_DIR), \
				patch.object(mgu, '_prepare_load_files', side_effect=OSError('copy failed')):
			gui._run_in_staging(data, project=self.live, directory=self.failed, retry_source=self.failed)
		self.assertIn('changed settings', (self.failed / 'allInputData.json').read_text())
		self.assertEqual((self.failed / 'loads_original.csv').read_text().splitlines()[1], '80')
		with patch.object(gui.progress, 'run_id', return_value='a' * 32):
			self.assertFalse(self.client.get('/check_status/west').json['inputs_ready'])
		self.assertEqual(self.client.get('/retry/west').status_code, 409)
		self.assertEqual(self.client.get('/rfile/west/loads_original.csv' + query).status_code, 409)
		self.assertNotIn('Retry latest attempt', self.client.get('/load/west').text)
		self.assertEqual(self.contents(), self.published)

	def test_stale_tab_and_locked_attempt_cannot_stage_another_circuit(self):
		query = self.retry_query()
		wizard = dict(MODEL_DIR='west', onEditFlow='true', latitude='42', longitude='-71', json=json.dumps([
			dict(type='substation', name='north', basekv=12.47), dict(type='feeder', name='main', parent='north'),
			dict(type='load', name='school', parent='main', kw=100)]))
		uploads = self.root / 'uploads'
		uploads.mkdir()
		with (uploads / '.project-west').open('ab') as lock:
			fcntl.flock(lock, fcntl.LOCK_EX)
			self.assertEqual(self.client.post('/wizard_to_dss' + query, data=wizard).status_code, 409)
		response = self.client.post('/wizard_to_dss' + query, data=wizard)
		self.assertEqual(response.status_code, 200, response.data)
		staged = uploads / 'BASE_DSS_west'
		staged.write_text('a later upload')
		stale = self.client.post('/run' + query, data=dict(MODEL_DIR='west', DSS_PATH='Direct to uploads folder.',
			circuit_version=response.json['circuit_version']))
		self.assertEqual(stale.status_code, 409)
		self.assertIn('circuit changed', stale.json['message'])
		self.assertEqual(self.client.post('/run' + query, data=dict(MODEL_DIR='west', DSS_PATH='circuit.dss')).status_code, 409)
		(self.failed / 'loads_original.csv').unlink()
		self.assertEqual(self.client.post('/wizard_to_dss' + query, data=wizard).status_code, 409)
		self.assertEqual(staged.read_text(), 'a later upload')
		self.assertNotIn('Retry latest attempt', self.client.get('/load/west').text)
		self.assertEqual(self.client.get('/retry/west').status_code, 409)
		self.assertEqual(self.contents(), self.published)

	def rename_to_east(self):
		response = self.client.post('/rename' + self.edit_query(), json={'project': 'west', 'new_name': 'east'})
		self.assertEqual(response.status_code, 200, response.data)
		self.assertFalse(self.failed.exists())
		return self.live.with_name('east')

	def test_rename_keeps_an_attempt_that_stopped_before_saving_its_inputs(self):
		# The rerun saved allInputData.json, then stopped while copying its files, so main never removed the marker.
		(self.failed / '0cancelled.txt').rename(self.failed / '0crashed.txt')
		(self.failed / mgu.INPUTS_PENDING).touch()
		(self.failed / 'logs.log').write_text('copy failed\n')
		self.assertEqual(self.client.get('/check_status/west').json['status'], 'crashed')
		self.assertEqual(self.client.get('/retry/west').status_code, 409)
		east = self.rename_to_east()
		self.assertEqual(self.client.get('/check_status/east').json['status'], 'crashed')
		page = self.client.get('/load/east').text
		self.assertIn('Edit last successful study', page)
		self.assertNotIn('Retry latest attempt', page)
		self.assertEqual(self.client.get('/get_logs/east').json['logs'], ['copy failed\n'])
		self.assertIn('clinic design', self.client.get('/edit/east').text)
		self.assertEqual(json.loads((east / 'allInputData.json').read_text())['MODEL_DIR'], 'east')
		self.assertEqual(self.client.get('/retry/east').status_code, 409)

	def test_rename_after_a_killed_attempt_keeps_its_retry(self):
		# A killed server leaves .mgu-run, with no lock held, and 0running.txt.
		(self.failed / '0cancelled.txt').unlink()
		(self.failed / '.mgu-run').write_text('a' * 32)
		(self.failed / '0running.txt').touch()
		self.assertEqual(self.client.get('/check_status/west').json['status'], 'interrupted')
		self.assertIn('school design', self.client.get('/retry/west').text)
		form = dict(self.retry_form(), MODEL_DIR='east')
		east = self.rename_to_east()
		attempt = gui._pending(east)
		self.assertEqual(self.client.get('/check_status/east').json['status'], 'interrupted')
		page = self.client.get('/load/east').text
		self.assertIn('href="/retry/east">Retry latest attempt', page)
		self.assertIn('href="/edit/east">Edit last successful study', page)
		self.assertIn('clinic design', self.client.get('/edit/east').text)
		page = self.client.get('/retry/east').text
		self.assertIn('school design', page)
		revision = re.search(r'id="retry-note" data-revision="([a-f0-9]+)"', page)[1]
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.client.post('/run?retry=' + revision, data=form)
			self.assertEqual(response.status_code, 302, response.data)
			data, source = worker.call_args.kwargs['args']
		self.assertEqual(source, attempt)
		self.assertEqual(data['MODEL_DIR'], 'east')
		for key in ('LOAD_CSV', 'BASE_DSS', 'OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV'):
			self.assertEqual(Path(data[key]).parent, attempt)

	def test_interrupted_first_run_can_retry_without_a_previous_report(self):
		shutil.rmtree(self.live)
		self.failed.rename(self.live)
		(self.live / '0cancelled.txt').unlink()
		(self.live / '.mgu-run').write_text('a' * 32)
		page = self.client.get('/load/west').text
		self.assertIn('Retry latest attempt', page)
		self.assertNotIn('Edit last successful study', page)
		self.retry_query()
