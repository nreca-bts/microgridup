"""Regression tests for saved inputs displayed and reused from the GUI."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


EXAMPLE = Path(__file__).resolve().parents[1] / 'data' / 'projects' / 'lehigh4mgs'


class ProjectCopyTests(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.projects = Path(temp.name)
		change = patch.object(mgu, 'PROJ_DIR', str(self.projects))
		change.start()
		self.addCleanup(change.stop)
		self.client = gui.app.test_client()
		# The project name is also a technology key, a meter, and an island.
		self.source = self.projects / 'solar'
		self.source.mkdir()
		self.target = self.projects / 'copy'
		self.inputs = json.loads((EXAMPLE / 'allInputData.json').read_text())
		self.inputs.update(MODEL_DIR='solar', DESCRIPTION='solar', CRITICAL_LOADS=['solar'],
			MICROGRIDS={'solar': {'loads': ['solar'], 'parameter_overrides': {'reopt_inputs': {'solar': False}}}})
		(self.source / 'allInputData.json').write_text(json.dumps(self.inputs))
		(self.source / 'output_final.html').write_text(
			'<title>MicrogridUP &raquo; solar</title><a href="/edit/solar">Edit</a>'
			'<ul><li><a href="/rfile/solar/reopt_solar/results.json">Results</a></li></ul>')
		with gui.app.app_context():
			html = gui.render_template('template_new.html', in_data=self.inputs, iframe_mode=True)
		(self.source / 'view_inputs.html').write_text(html)

	def duplicate(self, name='copy'):
		return self.client.post('/duplicate', json={'project': self.source.name, 'new_name': name})

	def assert_target_inputs_and_links(self):
		html = (self.target / 'view_inputs.html').read_text()
		line = next(line for line in html.splitlines() if 'const in_data = ' in line)
		displayed = json.loads(line.split(' = ', 1)[1].rstrip(';'))
		saved = json.loads((self.target / 'allInputData.json').read_text())
		self.assertEqual(displayed['MODEL_DIR'], 'copy')
		for field in ('DESCRIPTION', 'MICROGRIDS', 'CRITICAL_LOADS'):
			self.assertEqual(displayed[field], self.inputs[field])
		self.assertEqual(displayed['REOPT_INPUTS']['solar'], self.inputs['REOPT_INPUTS']['solar'])
		self.assertEqual(displayed['LOAD_CSV'], saved['LOAD_CSV'])
		for field in ('BASE_DSS', 'LOAD_CSV', 'OUTAGE_CSV'):
			self.assertEqual(Path(saved[field]), self.target / Path(self.inputs[field]).name)
		report = (self.target / 'output_final.html').read_text()
		self.assertIn('<title>MicrogridUP &raquo; copy</title>', report)
		self.assertIn('/edit/copy"', report)
		self.assertIn('/rfile/copy/reopt_solar/results.json', report)

	def test_copy_keeps_original_meter_technology_and_override_names(self):
		self.assertEqual(self.duplicate().status_code, 200)
		self.assert_target_inputs_and_links()
		self.assertEqual(json.loads((self.source / 'allInputData.json').read_text()), self.inputs)

	def rename(self, name='copy', **query):
		return self.client.post('/rename', query_string=query, json={'project': 'solar', 'new_name': name})

	def test_rename_moves_report_and_stopped_attempt_without_solving(self):
		result = Path('reopt_solar', 'results.json')
		(self.source / result.parent).mkdir()
		(self.source / result).write_text('{"solar": 123}')
		pending = gui._pending(self.source)
		pending.mkdir(parents=True)
		(pending / '0cancelled.txt').touch()
		(pending / 'allInputData.json').write_text(json.dumps(dict(self.inputs, DESCRIPTION='cancelled solar')))
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.rename(edit=gui._input_revision(self.source))
			self.assertEqual(response.status_code, 200, response.data)
			worker.assert_not_called()
		self.assertFalse(self.source.exists())
		self.assertFalse(pending.exists())
		self.assert_target_inputs_and_links()
		self.assertEqual((self.target / result).read_text(), '{"solar": 123}')
		revision = gui._input_revision(self.target)
		self.assertEqual(response.json['edit_revision'], revision)
		self.assertIn(f'data-edit-revision="{revision}"', self.client.get('/edit/copy').get_data(as_text=True))
		attempt = gui._pending(self.target)
		saved = json.loads((attempt / 'allInputData.json').read_text())
		self.assertEqual(saved['MODEL_DIR'], 'copy')
		self.assertEqual(saved['DESCRIPTION'], 'cancelled solar')
		self.assertEqual(Path(saved['BASE_DSS']), attempt / 'circuit.dss')
		self.assertEqual(self.client.get('/check_status/copy').json['status'], 'cancelled')

	def test_rename_requires_current_inputs_and_an_available_destination(self):
		old = gui._input_revision(self.source)
		(self.source / 'circuit.dss').write_text('clear\n')
		revision = gui._input_revision(self.source)
		self.assertIn(self.rename().status_code, (400, 409))
		self.assertEqual(self.rename(edit=old).status_code, 409)
		self.assertEqual(self.rename('bad_name', edit=revision).status_code, 400)
		self.target.mkdir()
		self.assertEqual(self.rename(edit=revision).status_code, 409)
		self.target.rmdir()
		(self.source / '0running.txt').touch()
		self.assertEqual(self.rename(edit=revision).status_code, 409)
		(self.source / '0running.txt').unlink()
		gui._pending(self.target).mkdir(parents=True)
		self.assertEqual(self.rename(edit=revision).status_code, 409)
		self.assertEqual(gui._input_revision(self.source), revision)
		self.assertFalse(self.target.exists())

	def test_failed_rename_keeps_original_files(self):
		def snapshot():
			return {p.name: p.read_bytes() for p in self.source.iterdir()}
		before = snapshot()
		with patch.object(gui, 'render_template', side_effect=ValueError('failed to render')):
			self.assertEqual(self.rename(edit=gui._input_revision(self.source)).status_code, 400)
		self.assertEqual(snapshot(), before)
		self.assertFalse(self.target.exists())

	def test_rename_rolls_back_publication_if_retiring_old_name_fails(self):
		rename = Path.rename
		def fail_last_move(source, target):
			if source == self.source:
				self.assertTrue(self.target.is_dir())
				raise ValueError('cannot retire old name')
			return rename(source, target)

		revision = gui._input_revision(self.source)
		with patch.object(Path, 'rename', fail_last_move):
			self.assertEqual(self.rename(edit=revision).status_code, 400)
		self.assertEqual(gui._input_revision(self.source), revision)
		self.assertFalse(self.target.exists())
		self.assertEqual(self.rename(edit=revision).status_code, 200)

	def test_running_project_cannot_become_a_permanently_running_copy(self):
		(self.source / '0running.txt').touch()
		self.assertEqual(self.duplicate().status_code, 409)
		self.assertFalse(self.target.exists())

	def test_failed_copy_leaves_no_partial_project(self):
		with patch.object(gui, 'render_template', side_effect=ValueError('failed to render')):
			self.assertEqual(self.duplicate().status_code, 400)
		self.assertEqual(list(self.projects.iterdir()), [self.source])
		self.assertEqual(self.duplicate().status_code, 200)

	def test_invalid_or_taken_name_returns_json_error_without_copying(self):
		for name, status in [('bad name', 400), ('new_copy', 400), ('solar', 409), ('', 400)]:
			with self.subTest(name=name):
				response = self.duplicate(name)
				self.assertEqual(response.status_code, status)
				self.assertIn('message', response.get_json())
		self.assertEqual(list(self.projects.iterdir()), [self.source])

	def test_crashed_project_with_no_results_remains_editable(self):
		(self.source / '0crashed.txt').touch()
		for name in ('output_final.html', 'view_inputs.html'):
			(self.source / name).unlink()
		self.assertEqual(self.duplicate().status_code, 200)
		self.assertEqual(self.client.get('/check_status/copy').get_json()['status'], 'crashed')
		self.assertEqual(self.client.get('/edit/copy').status_code, 200)

	def test_legacy_wizard_site_uses_saved_bus_and_discloses_estimate(self):
		self.inputs['jsCircuitModel'] = json.dumps([json.dumps({'name': 'sub', 'type': 'substation'})])
		(self.source / 'allInputData.json').write_text(json.dumps(self.inputs))
		(self.source / 'circuit.dss').write_text('clear\nsetbusxy bus=sub_bus y=42.3 x=-71.1\n')
		with patch.object(gui, 'render_template', return_value='ok') as render:
			self.assertEqual(self.client.get('/edit/solar').status_code, 200)
			data = render.call_args.kwargs['in_data']
		self.assertEqual(data['WIZARD_LOCATION'], {'latitude': 42.3, 'longitude': -71.1})
		self.assertTrue(data['estimated_wizard_location'])

	def test_wizard_preserves_site_through_form_save_and_edit(self):
		site = {'latitude': '42.312345', 'longitude': '0'}
		reopt = dict(self.inputs['REOPT_INPUTS'], batterySocMinFraction=0.2, urdbResponse='')
		form = {key: json.dumps(value) if isinstance(value, bool) else str(value) for key, value in reopt.items()}
		form.update(site, MODEL_DIR='solar', DESCRIPTION='', QSTS_STEPS='10', solverTolerance='0.15',
			singlePhaseRelayCost='300', threePhaseRelayCost='1000', jsCircuitModel='[]',
			OUTAGES_PATH='outages.csv', DSS_PATH='circuit.dss', FAULTED_LINES='',
			CRITICAL_LOADS='["solar"]', MG_DEF_METHOD='', mgQuantity='1',
			PARTITION_PARAMS=json.dumps(self.inputs['MICROGRIDS']), mgParameterOverrides='{}')
		with patch.object(mgu, 'MGU_DIR', str(self.projects)), \
				patch.object(gui, '_get_microgrids', return_value=self.inputs['MICROGRIDS']), \
				patch.object(gui.microgridup_validation, 'raise_for_invalid_run_inputs'), \
				patch.object(gui.multiprocessing, 'Process') as process, patch.object(gui.time, 'sleep'):
			self.assertEqual(self.client.post('/run', data=form).status_code, 302)
			data, = process.call_args.kwargs['args']
		# Stop at the start of computation, after the real input file has been written.
		self.addCleanup(os.chdir, Path.cwd())
		with patch.object(mgu, 'get_immutable_dict', side_effect=StopIteration), self.assertRaises(StopIteration):
			mgu.main(data)
		with patch.object(gui, 'render_template', wraps=gui.render_template) as render:
			response = self.client.get('/edit/solar')
			self.assertEqual(response.status_code, 200)
			reopened = render.call_args.kwargs['in_data']
		self.assertEqual(reopened['WIZARD_LOCATION'], {'latitude': 42.312345, 'longitude': 0.0})
		self.assertEqual(reopened['REOPT_INPUTS']['solverTolerance'], 0.15)
		self.assertIn('value="0.15" selected', response.get_data(as_text=True))
		self.assertNotIn('estimated_wizard_location', reopened)

	def test_custom_name_cannot_overwrite_default_microgrid(self):
		params = json.loads((Path(__file__).resolve().parent / 'fixtures' / 'test_params.json').read_text())
		options = params['algo_params']
		options['mg_name'] = {'mg0': 'mg1', 'mg1': '', 'mg2': ''}
		with self.assertRaisesRegex(ValueError, 'unique'):
			gui._get_microgrids(params['crit_loads'], 'manual', 3, str(EXAMPLE / 'circuit.dss'), json.dumps(options))
