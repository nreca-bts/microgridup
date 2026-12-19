"""A project made from an uploaded circuit keeps the notes of its upload and the latitude and longitude of the upload form for its Edit page.

Every test here posts to /uploadDss, which calls dssConvert.import_circuit(), so this module needs the omf that has the import.
"""
from io import BytesIO
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


# - A small circuit as tests/test_circuit_upload.py writes it. Without coordinates and with a PVSystem its upload has two notes, the PVSystem's
#   import's sentence on the buses it placed and the PVSystem's sentence, in that order. With coordinates and without the PVSystem it has none
CIRCUIT = ('clear\nnew object=circuit.campus bus1=source basekv=12.47\n'
	'new object=line.main bus1=source bus2=site phases=3\n'
	'new object=load.school bus1=site phases=3 kv=12.47 kw=100\n'
	'{extra}makebuslist\n{coordinates}')
PV = 'new object=pvsystem.roof bus1=site phases=3 kv=12.47 pmpp=40 kva=40 pf=1\n'
COORDINATES = 'setbusxy bus=source x=-71 y=42\nsetbusxy bus=site x=-71.01 y=42.01\n'
WITH_NOTES = CIRCUIT.format(extra=PV, coordinates='')
WITHOUT_NOTES = CIRCUIT.format(extra='', coordinates=COORDINATES)
LOCATION = {'latitude': 39.78, 'longitude': -89.65}
EXAMPLE = Path(__file__).resolve().parents[1] / 'data' / 'projects' / 'lehigh4mgs'


class SavedUploadTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / 'projects' / 'west'
		self.project.parent.mkdir(parents=True)
		for change in (patch.object(mgu, 'MGU_DIR', str(self.root)), patch.object(mgu, 'PROJ_DIR', str(self.project.parent)), patch.object(gui.time, 'sleep')):
			change.start()
			self.addCleanup(change.stop)
		# - microgridup.main() changes the working folder only after the step where these tests stop it, but the folder is put back in any case
		self.addCleanup(os.chdir, Path.cwd())
		self.client = gui.app.test_client()

	def upload(self, circuit, latitude='', longitude='', on_edit_flow='false'):
		response = self.client.post('/uploadDss', data=dict(MODEL_DIR='west', onEditFlow=on_edit_flow, uploadLatitude=latitude,
			uploadLongitude=longitude, BASE_DSS_NAME=(BytesIO(circuit.encode()), 'campus.dss')))
		self.assertEqual(response.status_code, 200, response.data)
		return response.get_json()

	def run_and_save(self, version, dss_path='Direct to uploads folder.', on_edit_flow='false'):
		'''Run the project with the circuit, and let microgridup.main() save the inputs and stop right after, before anything is computed'''
		example = Path(__file__).resolve().parents[1] / 'static' / 'lehigh_3mg_inputs.json'
		reopt = json.loads(example.read_text())['REOPT_INPUTS']
		form = {k: json.dumps(v) if isinstance(v, bool) else str(v) for k, v in reopt.items()}
		group = dict(loads=['school'], gen_bus='site', switch='main', gen_obs_existing=[], parameter_overrides={'reopt_inputs': {}})
		form.update(MODEL_DIR='west', DESCRIPTION='', QSTS_STEPS='10', singlePhaseRelayCost='300', threePhaseRelayCost='1000', OUTAGES_PATH='',
			HISTORICAL_OUTAGES=(BytesIO(), ''), DSS_PATH=dss_path, FAULTED_LINES='', CRITICAL_LOADS='["school"]', MG_DEF_METHOD='', mgQuantity='1',
			PARTITION_PARAMS=json.dumps({'mg0': group}), mgParameterOverrides='{}', onEditFlow=on_edit_flow, circuit_version=version,
			LOAD_CSV=(BytesIO(('school\n' + '90\n' * 8760).encode()), 'loads.csv'))
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.client.post('/run', data=form)
		self.assertEqual(response.status_code, 302, response.data)
		data, = worker.call_args.kwargs['args']
		gui._prepare_original(self.project, self.project, data)
		with patch.object(mgu, 'get_immutable_dict', side_effect=StopIteration), self.assertRaises(StopIteration):
			mgu.main(data)
		return data

	def edit_data(self):
		'''The inputs that the Edit page renders'''
		with patch.object(gui, 'render_template', return_value='ok') as render:
			self.assertEqual(self.client.get('/edit/west').status_code, 200)
		return render.call_args.kwargs['in_data']

	def saved_project_with_notes(self):
		'''Upload the circuit with notes and the latitude and longitude, and run it, as a user does on the New page'''
		upload = self.upload(WITH_NOTES, '39.78', '-89.65')
		self.assertEqual([note['estimate'] for note in upload['import_notes']], [True, False])
		data = self.run_and_save(upload['circuit_version'])
		self.assertEqual(data['UPLOAD_LOCATION'], LOCATION)
		return upload

	def test_the_edit_page_shows_the_notes_and_the_location_of_the_upload(self):
		upload = self.saved_project_with_notes()
		saved = json.loads((self.project / 'allInputData.json').read_text())
		self.assertEqual(saved['UPLOAD_LOCATION'], LOCATION)
		self.assertNotIn('import_notes', saved)
		self.assertTrue((self.project / 'circuit_original.dss').is_file())
		data = self.edit_data()
		self.assertEqual(data['UPLOAD_LOCATION'], LOCATION)
		self.assertEqual(data['import_notes'], upload['import_notes'])
		# - The Edit page and the read-only page fill the two inputs and hand the notes to the page's script. The read-only page's template is read
		#   from the repository's own folder
		with patch.object(mgu, 'MGU_DIR', str(Path(__file__).resolve().parents[1])):
			read_only = mgu._render_input_report(saved, self.project)
		pages = {'edit': self.client.get('/edit/west').get_data(as_text=True), 'read-only': read_only}
		for name, html in pages.items():
			with self.subTest(page=name):
				self.assertIn('id="uploadLatitude" name="uploadLatitude" type="text" class="uploadLocation" placeholder="Optional" value="39.78"', html)
				self.assertIn('id="uploadLongitude" name="uploadLongitude" type="text" class="uploadLocation" placeholder="Optional" value="-89.65"', html)
				self.assertIn(json.dumps(upload['import_notes'][0]['text']), html)

	def test_a_project_without_notes_or_location_shows_neither(self):
		upload = self.upload(WITHOUT_NOTES)
		self.assertEqual(upload['import_notes'], [])
		data = self.run_and_save(upload['circuit_version'])
		self.assertNotIn('UPLOAD_LOCATION', data)
		self.assertFalse((self.project / 'importWarning.txt').exists())
		data = self.edit_data()
		self.assertNotIn('UPLOAD_LOCATION', data)
		self.assertEqual(data['import_notes'], [])
		html = self.client.get('/edit/west').get_data(as_text=True)
		self.assertIn('placeholder="Optional" value=""', html)
		# - A saved example project made before the notes and the location were kept has neither
		example = mgu._form_inputs(json.loads((EXAMPLE / 'allInputData.json').read_text()), EXAMPLE)
		self.assertNotIn('UPLOAD_LOCATION', example)
		self.assertEqual(example['import_notes'], [])

	def test_an_upload_again_on_the_edit_page_uses_the_saved_values(self):
		self.saved_project_with_notes()
		html = self.client.get('/edit/west').get_data(as_text=True)
		latitude, longitude = (re.search(rf'name="upload{key}"[^>]* value="([^"]*)"', html).group(1) for key in ('Latitude', 'Longitude'))
		self.assertEqual((latitude, longitude), ('39.78', '-89.65'))
		# - The page posts the two inputs as they are filled in
		again = self.upload(WITH_NOTES, latitude, longitude, on_edit_flow='true')
		self.assertIn('around latitude 39.78 and longitude -89.65', again['import_notes'][0]['text'])
		self.assertEqual(self.run_and_save(again['circuit_version'], on_edit_flow='true')['UPLOAD_LOCATION'], LOCATION)
		# - A run that reuses the project's circuit keeps the saved values
		staged = self.root / 'uploads' / 'BASE_DSS_west'
		(self.project / 'circuit.dss').write_bytes(staged.read_bytes())
		data = self.run_and_save(gui._circuit_version(str(self.project / 'circuit.dss')), dss_path='circuit.dss', on_edit_flow='true')
		self.assertEqual(data['UPLOAD_LOCATION'], LOCATION)
		self.assertEqual(json.loads((self.project / 'allInputData.json').read_text())['UPLOAD_LOCATION'], LOCATION)

	def test_a_copy_of_the_project_keeps_its_notes_original_and_location(self):
		upload = self.saved_project_with_notes()
		(self.project / 'output_final.html').write_text('<title>MicrogridUP &raquo; west</title>')
		response = self.client.post('/duplicate', json={'project': 'west', 'new_name': 'east'})
		self.assertEqual(response.status_code, 200, response.data)
		copy = self.project.parent / 'east'
		self.assertEqual((copy / 'importWarning.txt').read_text(), (self.project / 'importWarning.txt').read_text())
		self.assertEqual((copy / 'circuit_original.dss').read_text(), WITH_NOTES)
		self.assertEqual(json.loads((copy / 'allInputData.json').read_text())['UPLOAD_LOCATION'], LOCATION)
		view = (copy / 'view_inputs.html').read_text()
		self.assertIn('value="39.78"', view)
		self.assertIn(json.dumps(upload['import_notes'][1]['text']), view)


if __name__ == '__main__':
	unittest.main()
