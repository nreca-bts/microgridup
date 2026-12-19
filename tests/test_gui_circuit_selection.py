"""The circuit selected by the editor must match the one used for a run."""
from io import BytesIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


CIRCUIT = """clear
new circuit.campus bus1=grid basekv=12.47
new line.main bus1=grid bus2=site phases=3
new line.spur bus1=site bus2=west phases=3
new load.Clinic bus1=site phases=3 kv=12.47 kw=100
edit load.Clinic kw=90
new load.spare bus1=site phases=3 kv=12.47 kw=25 enabled=no
new load.closed bus1=west phases=3 kv=12.47 kw=5
open load.closed 1
new load.restored bus1=west phases=3 kv=12.47 kw=50 enabled=no
enable load.restored
new load.retired bus1=west phases=3 kv=12.47 kw=10
edit load.retired enabled=no
makebuslist
setbusxy bus=grid x=-71 y=42
setbusxy bus=site x=-71.01 y=42.01
setbusxy bus=west x=-71.02 y=42.02
"""


def _upload_as_clean_copy(upload_path, clean_path, center, work_dir):
	'''
	Stand in for the import of an upload. OpenDSS's solve of CIRCUIT, whose load "closed" has an opened terminal, gives no solution in some of
	its processes, so the import's verdict on it changes from run to run. These tests check the choice of circuit, so the upload is its own clean
	copy here, with no notes, and the path of the notes is returned as gui._import_upload() returns it. tests/test_circuit_upload.py tests the
	import
	'''
	shutil.copyfile(upload_path, clean_path)
	return Path(clean_path).parent / mgu.IMPORT_WARNING_FILE


class CircuitSelectionTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / 'projects' / 'west'
		self.project.mkdir(parents=True)
		(self.project / 'circuit.dss').write_text(CIRCUIT)
		for change in (patch.object(mgu, 'MGU_DIR', str(self.root)), patch.object(mgu, 'PROJ_DIR', str(self.project.parent)),
		               patch.object(gui, '_import_upload', _upload_as_clean_copy)):
			change.start()
			self.addCleanup(change.stop)
		self.client = gui.app.test_client()

	def upload(self, circuit):
		response = self.client.post('/uploadDss', data=dict(MODEL_DIR='west', onEditFlow='true',
			BASE_DSS_NAME=(BytesIO(circuit.encode()), 'campus.dss')))
		self.assertEqual(response.status_code, 200, response.data)
		return response.get_json()

	def test_edits_are_not_loads_and_saved_critical_names_ignore_case(self):
		uploaded = self.upload(CIRCUIT)
		reopened = self.client.post('/getLoadsFromExistingFile', json={
			'MODEL_DIR': 'west', 'CRITICAL_LOADS': ['CLINIC', 'Restored']}).get_json()
		self.assertEqual(uploaded['loads'], ['clinic', 'restored'])
		self.assertEqual(reopened['loads'], uploaded['loads'])
		self.assertEqual(reopened['critical_loads'], uploaded['loads'])
		self.assertEqual(reopened['circuit_version'], uploaded['circuit_version'])
		self.assertEqual(reopened['services'], uploaded['services'])
		self.assertEqual(uploaded['services']['counts']['clinic'], [0, 1])

	def test_wizard_service_costs_use_saved_counts_instead_of_three_phase_dss_defaults(self):
		objects = [
			dict(type='substation', name='north', basekv=12.47),
			dict(type='feeder', name='main', parent='north'),
			dict(type='load', name='Clinic', parent='main', kw=100, singlePhaseLoadCount=12, threePhaseLoadCount=2)]
		response = self.client.post('/wizard_to_dss', data=dict(MODEL_DIR='west', onEditFlow='true',
			latitude='42', longitude='-71', json=json.dumps(objects)))
		self.assertEqual(response.status_code, 200, response.data)
		services = response.get_json()['services']
		self.assertEqual(services, {'design': 100000, 'controls': 100000, 'switch': 50000, 'counts': {'clinic': [12, 2]}})
		(self.project / 'allInputData.json').write_text(json.dumps({'jsCircuitModel': json.dumps(list(map(json.dumps, objects)))}))
		shutil.copyfile(response.get_json()['filename'], self.project / 'circuit.dss')
		saved = self.client.post('/getLoadsFromExistingFile', json={'MODEL_DIR': 'west'})
		self.assertEqual(saved.get_json()['services'], services)

	def test_no_selectable_load_preserves_previous_upload(self):
		self.upload(CIRCUIT)
		disabled = CIRCUIT + 'disable load.clinic\ndisable load.restored\n'
		response = self.client.post('/uploadDss', data=dict(MODEL_DIR='west', onEditFlow='true',
			BASE_DSS_NAME=(BytesIO(disabled.encode()), 'empty.dss')))
		self.assertEqual(response.status_code, 400, response.data)
		self.assertEqual((self.root / 'uploads/BASE_DSS_west').read_text(), CIRCUIT)

	def test_stale_tab_cannot_launch_a_different_circuit(self):
		original = self.upload(CIRCUIT)
		self.upload(CIRCUIT.replace('kw=90', 'kw=900'))
		preview = self.client.post('/previewPartitions', json=dict(modelDir='west', fileName=original['filename'],
			circuit_version=original['circuit_version'], critLoads=['clinic'], method='branch', mgQuantity=0))
		self.assertEqual(preview.status_code, 409)
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.client.post('/run', data=dict(MODEL_DIR='west', onEditFlow='true',
				DSS_PATH='Direct to uploads folder.', circuit_version=original['circuit_version']))
		self.assertEqual(response.status_code, 409)
		self.assertIn('circuit changed', response.get_json()['message'])
		worker.assert_not_called()

	def test_new_tab_cannot_overwrite_a_project_created_after_upload(self):
		response = self.client.post('/run', data=dict(MODEL_DIR='west', onEditFlow='false'))
		self.assertEqual(response.status_code, 409)
		self.assertIn('already exists', response.get_json()['message'])

	def test_form_metadata_stays_out_of_model_and_line_names_are_trimmed(self):
		original = self.upload(CIRCUIT)
		example = Path(__file__).resolve().parents[1] / 'static' / 'lehigh_3mg_inputs.json'
		reopt = json.loads(example.read_text())['REOPT_INPUTS']
		form = {k: json.dumps(v) if isinstance(v, bool) else str(v) for k, v in reopt.items()}
		group = dict(loads=['clinic'], gen_bus='site', switch='main', gen_obs_existing=[], parameter_overrides={'reopt_inputs': {}})
		form.update(MODEL_DIR='west', DESCRIPTION='', QSTS_STEPS='10', singlePhaseRelayCost='300', threePhaseRelayCost='1000',
			OUTAGES_PATH='', HISTORICAL_OUTAGES=(BytesIO(), ''), DSS_PATH='Direct to uploads folder.',
			FAULTED_LINES='main, spur, ', CRITICAL_LOADS='["clinic"]', MG_DEF_METHOD='', mgQuantity='1',
			PARTITION_PARAMS=json.dumps({'mg0': group}), mgParameterOverrides='{}', onEditFlow='true',
			circuit_version=original['circuit_version'], LOAD_CSV=(BytesIO(
				('clinic,spare,closed,restored,retired\n' + '90,0,0,50,0\n' * 8760).encode()), 'loads.csv'))
		with patch.object(gui.multiprocessing, 'Process') as worker, patch.object(gui.time, 'sleep'):
			response = self.client.post('/run', data=form)
		self.assertEqual(response.status_code, 302, response.data)
		data, = worker.call_args.kwargs['args']
		self.assertEqual(data['FAULTED_LINES'], ['main', 'spur'])
		self.assertNotIn('circuit_version', data)
		self.assertNotIn('onEditFlow', data)

	def test_equipment_names_are_unique_after_wizard_conversion(self):
		objects = [
			dict(type='substation', name='north', basekv=12.47),
			dict(type='feeder', name='main', parent='north'),
			dict(type='load', name='clinic', parent='main', kw=100),
			dict(type='solar', name='SOLAR_Roof_EXISTING', parent='main', kw=10)]
		saved = Path(gui.wizard_to_dss('west', 42, -71, objects, True, 'true'))
		original = saved.read_text()
		self.assertIn('generator.solar_roof_existing ', original.lower())
		for duplicate in (dict(type='solar', name='roof'), dict(type='load', name='CLINIC')):
			with self.subTest(duplicate=duplicate), self.assertRaisesRegex(ValueError, 'duplicate'):
				gui.wizard_to_dss('west', 42, -71, objects + [dict(duplicate, parent='main', kw=25)], True, 'true')
			self.assertEqual(saved.read_text(), original)

	def test_upload_limit_reaches_the_form_as_a_413(self):
		with patch.dict(gui.app.config, MAX_CONTENT_LENGTH=16):
			response = self.client.post('/uploadDss', data=dict(MODEL_DIR='west', onEditFlow='true',
				BASE_DSS_NAME=(BytesIO(CIRCUIT.encode()), 'campus.dss')))
		self.assertEqual(response.status_code, 413)
		self.assertIn('message', response.get_json())
