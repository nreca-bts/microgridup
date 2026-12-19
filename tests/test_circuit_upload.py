"""The upload of a circuit. omf's import makes a clean copy, MicrogridUP applies its conventions, and the run keeps the original beside circuit.dss.

Every test here posts to /uploadDss, which calls dssConvert.import_circuit(), so this module needs the omf that has the import.
"""
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

import microgridup as mgu
import microgridup_gui as gui


LEHIGH = Path(__file__).resolve().parent / 'fixtures' / 'lehigh_base_phased.dss'
# - A PVSystem on Lehigh whose yearly shape reads a CSV file, and a load that gets a daily shape of its own
PV_LINES = ('new object=loadshape.pv_gen npts=24 interval=1 mult=(file=pv_gen.csv)\n'
	'new object=pvsystem.pvsite phases=1 bus1=634.1 kv=0.277 kva=50 pmpp=50 irradiance=1 pf=1 yearly=pv_gen\n'
	'edit object=load.634b_radar daily=pv_gen\n')
PV_CSV = '\n'.join(str(round(0.5 + 0.4 * (hour % 12) / 11, 3)) for hour in range(24)) + '\n'
PV_SENTENCE = ('pvsystem.pvsite was replaced by generator.solar_pvsite_existing with kw=50 from its Pmpp, because MicrogridUP counts existing solar '
	'only as a generator named solar_..._existing. Its kva=50, irradiance=1 and yearly=pv_gen were dropped, and MicrogridUP uses REopt\'s solar '
	'production for the site in place of its load shape.')
SHAPES_SENTENCE = ('The load 634b_radar carries its own load shape, which MicrogridUP does not use. It takes every load\'s hourly kW from the Load '
	'CSV.')
# - A small circuit for the runs, as tests/test_project_writes.py writes it, with a PVSystem that the upload changes
SCHOOL = ('clear\nnew object=circuit.campus bus1=source basekv=12.47\n'
	'new object=line.main bus1=source bus2=site phases=3\n'
	'new object=load.school bus1=site phases=3 kv=12.47 kw=100\n'
	'new object=pvsystem.roof bus1=site phases=3 kv=12.47 pmpp=40 kva=40 pf=1\n'
	'makebuslist\nsetbusxy bus=source x=-71 y=42\nsetbusxy bus=site x=-71.01 y=42.01\n')


def lehigh(extra='', without_coordinates=False):
	'''
	:param extra: lines to add before Lehigh's first existing generator
	:type extra: str
	:param without_coordinates: whether to leave out every setbusxy line
	:type without_coordinates: bool
	:return: the text of the Lehigh circuit with the changes
	:rtype: str
	'''
	text = LEHIGH.read_text().replace('new object=generator.solar_634_existing', extra + 'new object=generator.solar_634_existing', 1)
	if without_coordinates:
		text = ''.join(line for line in text.splitlines(True) if not line.startswith('setbusxy'))
	return text


def zipped(files):
	'''
	:param files: file name to text
	:type files: dict
	:return: the bytes of a zip that holds the files
	:rtype: bytes
	'''
	buffer = BytesIO()
	with zipfile.ZipFile(buffer, 'w') as zf:
		for name, text in files.items():
			zf.writestr(name, text)
	return buffer.getvalue()


class UploadTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / 'projects' / 'west'
		self.project.mkdir(parents=True)
		self.uploads = self.root / 'uploads'
		for change in (patch.object(mgu, 'MGU_DIR', str(self.root)), patch.object(mgu, 'PROJ_DIR', str(self.project.parent))):
			change.start()
			self.addCleanup(change.stop)
		self.client = gui.app.test_client()

	def upload(self, content, name, latitude='', longitude=''):
		if isinstance(content, str):
			content = content.encode()
		return self.client.post('/uploadDss', data=dict(MODEL_DIR='west', onEditFlow='true', uploadLatitude=latitude, uploadLongitude=longitude,
			BASE_DSS_NAME=(BytesIO(content), name)))

	def staged(self):
		'''The files that the uploads leave beside the staged circuit, without the lock file of the project'''
		return sorted(path.name for path in self.uploads.iterdir() if not path.name.startswith('.project-'))

	def refused(self, response, message):
		'''Check that an upload is refused with the message, and that the staged circuit and its files are those of the first upload'''
		self.assertEqual((response.status_code, response.get_json()['message']), (400, message))
		self.assertEqual(self.staged(), ['BASE_DSS_west', 'BASE_DSS_west_original.dss'])
		self.assertEqual((self.uploads / 'BASE_DSS_west_original.dss').read_text(), LEHIGH.read_text())

	def test_a_zip_with_its_csv_file_uploads_with_the_notes_of_the_import_and_of_microgridup(self):
		response = self.upload(zipped({'master.dss': lehigh(PV_LINES), 'pv_gen.csv': PV_CSV}), 'lehigh_pv.zip')
		self.assertEqual(response.status_code, 200, response.data)
		answer = response.get_json()
		self.assertEqual(len(answer['loads']), 15)
		self.assertEqual(answer['import_notes'], [{'text': PV_SENTENCE, 'estimate': False}, {'text': SHAPES_SENTENCE, 'estimate': False}])
		self.assertEqual(self.staged(), ['BASE_DSS_west', 'BASE_DSS_west_importWarning.txt', 'BASE_DSS_west_original.zip'])
		self.assertEqual((self.uploads / 'BASE_DSS_west_importWarning.txt').read_text(), f'{PV_SENTENCE}\n{SHAPES_SENTENCE}\n')
		stored = (self.uploads / 'BASE_DSS_west').read_text()
		self.assertIn('new object=generator.solar_pvsite_existing bus1=634.1 phases=1 kv=0.277 kw=50 pf=1\n', stored)
		self.assertNotIn('pvsystem', stored)
		# - The CSV's values are in the clean copy, which names no file
		self.assertNotIn('pv_gen.csv', stored)
		self.assertEqual(answer['circuit_version'], gui._circuit_version(self.uploads / 'BASE_DSS_west'))

	def test_a_refused_upload_leaves_the_staged_circuit_in_place(self):
		self.assertEqual(self.upload(LEHIGH.read_text(), 'lehigh.dss').status_code, 200)
		stored = (self.uploads / 'BASE_DSS_west').read_text()
		# - The circuit alone, without its CSV file
		self.refused(self.upload(lehigh(PV_LINES), 'lehigh_pv.dss'), 'OpenDSS could not read the circuit. (#70401) CSV file "pv_gen.csv" could not be '
			'opened [file: "lehigh_pv.dss", line: 54] Correct the circuit file, or put it in a .zip with every file that it reads, and upload it again.')
		# - A file outside the upload, a warning of OpenDSS, a zip without master.dss, and a convention that no change can meet. The import names the
		#   outside file as the upload names it
		self.refused(self.upload(lehigh('redirect ../outside.dss\n'), 'lehigh.dss'), 'lehigh.dss line 54 names the file "../outside.dss" outside the '
			'upload (redirect). Correct the circuit file, or put it in a .zip with every file that it reads, and upload it again.')
		duplicate = 'new object=load.634b_radar bus1=634.1 phases=1 conn=wye model=1 kv=0.277 kw=120 kvar=90\n'
		self.refused(self.upload(lehigh(duplicate), 'lehigh.dss'), 'OpenDSS reported "(#266) Warning: Duplicate new element definition: '
			'"Load.634b_radar". Element being redefined. [file: "lehigh.dss", line: 54]". Correct the circuit file, or put it in a .zip with every file '
			'that it reads, and upload it again.')
		self.refused(self.upload(zipped({'a.dss': LEHIGH.read_text(), 'b.dss': LEHIGH.read_text()}), 'two.zip'), 'The zip has no file named master.dss. '
			'Its .dss files are a.dss, b.dss. Correct the circuit file, or put it in a .zip with every file that it reads, and upload it again.')
		self.refused(self.upload(lehigh('new object=generator.dg1 bus1=634.1 phases=1 kv=0.277 kw=10\n'), 'lehigh.dss'), 'MicrogridUP can\'t use the '
			'uploaded circuit as it is.\n- The generator "dg1" doesn\'t say what kind of generator it is. MicrogridUP counts an existing generator only '
			'when its name starts with solar_, wind_ or fossil_ and ends with _existing, such as "fossil_dg1_existing". Rename it in the circuit file '
			'and upload it again.')
		self.refused(self.upload(LEHIGH.read_text(), 'lehigh.txt'), 'The circuit file must be a .dss file, or a .zip file that holds the circuit\'s '
			'files. Choose such a file and upload it again.')
		self.assertEqual((self.uploads / 'BASE_DSS_west').read_text(), stored)
		# - The import's folder goes with the request
		self.assertEqual([path.name for path in self.uploads.iterdir() if path.name.startswith('.import-')], [])

	def test_a_circuit_without_a_real_place_needs_the_latitude_and_longitude_of_the_form(self):
		text = lehigh(without_coordinates=True)
		response = self.upload(text, 'lehigh.dss')
		self.assertEqual((response.status_code, response.get_json()['message']), (400, 'The circuit file gives no coordinates on a real map, so '
			'MicrogridUP can\'t tell where the circuit is. Enter its Latitude and Longitude in the upload form and upload it again.'))
		for latitude, longitude, message in (('39.78', '', 'Enter both the latitude and the longitude of the circuit, or leave both empty, and upload '
			'the circuit again.'), ('north', '-89.65', 'The latitude and the longitude of the circuit must be numbers in degrees, such as 32.4 and -106.1. '
			'Correct them and upload the circuit again.'), ('95', '-89.65', 'Latitude must be between -90 and 90 and longitude between -180 and 180.')):
			with self.subTest(latitude=latitude, longitude=longitude):
				response = self.upload(text, 'lehigh.dss', latitude, longitude)
				self.assertEqual((response.status_code, response.get_json()['message']), (400, message))
		self.assertFalse((self.uploads / 'BASE_DSS_west').exists())
		response = self.upload(text, 'lehigh.dss', '39.78', '-89.65')
		self.assertEqual(response.status_code, 200, response.data)
		notes = response.get_json()['import_notes']
		self.assertEqual(len(notes), 1)
		self.assertTrue(notes[0]['estimate'])
		self.assertTrue(notes[0]['text'].startswith('The file has no coordinates in a real place, so the import placed all '), notes[0]['text'])
		self.assertIn('around latitude 39.78 and longitude -89.65', notes[0]['text'])
		stored = (self.uploads / 'BASE_DSS_west').read_text()
		self.assertIn('setbusxy bus=sourcebus ', stored)
		# - A circuit with a real place keeps its own coordinates and gets no note, whatever the form says
		response = self.upload(LEHIGH.read_text(), 'lehigh.dss', '39.78', '-89.65')
		self.assertEqual(response.get_json()['import_notes'], [])
		self.assertRegex((self.uploads / 'BASE_DSS_west').read_text(), r'\nsetbusxy bus=sourcebus x=-84\.07149\d* y=30\.28501\d*\n')


class RunTests(unittest.TestCase):
	'''A run brings the original upload and importWarning.txt into the project folder, where they stay beside circuit.dss.'''
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / 'projects' / 'west'
		self.project.parent.mkdir(parents=True)
		for change in (patch.object(mgu, 'MGU_DIR', str(self.root)), patch.object(mgu, 'PROJ_DIR', str(self.project.parent)), patch.object(gui.time, 'sleep')):
			change.start()
			self.addCleanup(change.stop)
		self.client = gui.app.test_client()

	def run_project(self, version, dss_path='Direct to uploads folder.', gen_bus='site'):
		example = Path(__file__).resolve().parents[1] / 'static' / 'lehigh_3mg_inputs.json'
		reopt = json.loads(example.read_text())['REOPT_INPUTS']
		form = {k: json.dumps(v) if isinstance(v, bool) else str(v) for k, v in reopt.items()}
		group = dict(loads=['school'], gen_bus=gen_bus, switch='main', gen_obs_existing=[], parameter_overrides={'reopt_inputs': {}})
		form.update(MODEL_DIR='west', DESCRIPTION='', QSTS_STEPS='10', singlePhaseRelayCost='300', threePhaseRelayCost='1000', OUTAGES_PATH='',
			HISTORICAL_OUTAGES=(BytesIO(), ''), DSS_PATH=dss_path, FAULTED_LINES='', CRITICAL_LOADS='["school"]', MG_DEF_METHOD='', mgQuantity='1',
			PARTITION_PARAMS=json.dumps({'mg0': group}), mgParameterOverrides='{}', onEditFlow='true', circuit_version=version,
			LOAD_CSV=(BytesIO(('school\n' + '90\n' * 8760).encode()), 'loads.csv'))
		with patch.object(gui.multiprocessing, 'Process') as worker:
			response = self.client.post('/run', data=form)
		self.assertEqual(response.status_code, 302, response.data)
		worker.assert_called_once()
		data, = worker.call_args.kwargs['args']
		gui._prepare_original(self.project, self.project, data)

	def test_the_run_keeps_the_original_and_the_notes_beside_the_circuit(self):
		response = self.client.post('/uploadDss', data=dict(MODEL_DIR='west', onEditFlow='false', BASE_DSS_NAME=(BytesIO(SCHOOL.encode()), 'school.dss')))
		self.assertEqual(response.status_code, 200, response.data)
		self.assertFalse(self.project.exists())
		self.run_project(response.get_json()['circuit_version'])
		self.assertEqual((self.project / 'circuit_original.dss').read_text(), SCHOOL)
		self.assertEqual((self.project / 'importWarning.txt').read_text(), (self.root / 'uploads' / 'BASE_DSS_west_importWarning.txt').read_text())
		self.assertIn('generator.solar_roof_existing', (self.project / 'importWarning.txt').read_text())
		# - A run that reuses the project's circuit keeps them
		(self.project / 'circuit.dss').write_bytes((self.root / 'uploads' / 'BASE_DSS_west').read_bytes())
		self.run_project(response.get_json()['circuit_version'], 'circuit.dss')
		self.assertTrue((self.project / 'circuit_original.dss').is_file())
		self.assertTrue((self.project / 'importWarning.txt').is_file())
		# - A circuit built on the page has neither, so the staged ones go when it is submitted, and the project's go at its run
		wizard = [dict(type='substation', name='north', basekv=12.47), dict(type='feeder', name='main', parent='north'),
			dict(type='load', name='school', parent='main', kw=100)]
		path = gui.wizard_to_dss('west', 42, -71, wizard, True, 'true')
		self.assertEqual(sorted(p.name for p in (self.root / 'uploads').iterdir() if p.name.startswith('BASE_DSS_')), ['BASE_DSS_west'])
		self.run_project(gui._circuit_version(path), gen_bus='main_end')
		self.assertFalse((self.project / 'circuit_original.dss').exists())
		self.assertFalse((self.project / 'importWarning.txt').exists())


if __name__ == '__main__':
	unittest.main()
