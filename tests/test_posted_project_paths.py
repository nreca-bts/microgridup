"""The routes of the page that build a path from a posted project name or circuit name read and write only inside the project's own folders."""
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


LEHIGH = Path(__file__).resolve().parent / 'fixtures' / 'lehigh_base_phased.dss'


class PostedPathTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		projects = self.root / 'data' / 'projects'
		(projects / 'west').mkdir(parents=True)
		(projects / 'south').mkdir()
		(self.root / 'uploads').mkdir()
		# - The staged upload of "west", the saved circuit of "west", another project's circuit and a circuit file just outside the projects folder
		self.staged = self.root / 'uploads' / 'BASE_DSS_west'
		for path in (self.staged, projects / 'west' / 'circuit.dss', projects / 'south' / 'circuit.dss', self.root / 'data' / 'circuit.dss'):
			shutil.copyfile(LEHIGH, path)
		self.users = self.root / 'data' / 'static' / 'users.json'
		self.users.parent.mkdir()
		self.users.write_text(json.dumps({'alice': 'secret-password'}))
		for change in (patch.object(mgu, 'MGU_DIR', str(self.root)), patch.object(mgu, 'PROJ_DIR', str(projects))):
			change.start()
			self.addCleanup(change.stop)
		# - A preview writes its map below static/ of the working folder
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(self.root)
		self.client = gui.app.test_client()

	def counts(self, file_name, model='west'):
		return self.client.post('/getPartitionCounts', json={'modelDir': model, 'fileName': file_name, 'critLoads': ['634a_data_center'],
			'method': 'branch'})

	def test_step_3_reads_only_the_circuits_that_the_page_names(self):
		with patch.object(gui, 'get_partition_counts', return_value={}) as counts:
			for path in ('/etc/passwd', str(self.users), str(self.root / 'data' / 'projects' / 'south' / 'circuit.dss'), '../south/circuit.dss',
					str(self.root / 'uploads' / 'BASE_DSS_south')):
				with self.subTest(path=path):
					response = self.counts(path)
					self.assertEqual(response.status_code, 400)
					self.assertEqual(response.get_json()['message'], f'"{path}" is not a circuit of the project "west". Select the saved circuit or upload '
						'a new one before previewing.')
					response = self.client.post('/previewPartitions', json={'modelDir': 'west', 'fileName': path, 'critLoads': ['634a_data_center'],
						'method': 'branch', 'mgQuantity': 3})
					self.assertEqual(response.status_code, 400)
					self.assertNotIn('secret-password', response.get_data(as_text=True))
			counts.assert_not_called()
			# - The staged upload of the project and its saved circuit are read
			for path, read in ((str(self.staged), str(self.staged)), ('circuit.dss', str(self.root / 'data' / 'projects' / 'west' / 'circuit.dss'))):
				with self.subTest(path=path):
					self.assertEqual(self.counts(path).status_code, 200)
					self.assertEqual(counts.call_args.args[0], read)

	def test_a_posted_project_name_is_checked_before_a_path_is_built_from_it(self):
		message = 'Invalid project name "../../escaped". A project name has only lowercase letters, digits and hyphens.'
		# - "../../escaped" names the folder escaped of the working folder below static/preview_partition_maps. The methods don't run
		with patch.object(gui, '_make_microgrids', side_effect=AssertionError), patch.object(gui, '_prepare_circuit', side_effect=AssertionError):
			response = self.client.post('/previewPartitions', json={'modelDir': '../../escaped', 'fileName': str(self.staged),
				'critLoads': ['634a_data_center'], 'method': 'branch', 'mgQuantity': 3})
			self.assertEqual((response.status_code, response.get_json()['message']), (400, message))
			response = self.client.post('/previewOldPartitions', json={'MODEL_DIR': '../../escaped', 'MICROGRIDS': {}, 'CRITICAL_LOADS': []})
			self.assertEqual((response.status_code, response.get_json()['message']), (400, message))
			self.assertFalse((self.root / 'escaped').exists())
			# - ".." names the data folder, which holds a circuit.dss
			for route in ('/getLoadsFromExistingFile', '/has_cycles'):
				with self.subTest(route=route), patch.object(gui, '_circuit_inventory', side_effect=AssertionError):
					response = self.client.post(route, json={'MODEL_DIR': '..', 'CRITICAL_LOADS': [], 'DSS_PATH_INDICATOR': 'circuit.dss'})
					self.assertEqual((response.status_code, response.get_json()['message']), (400, message.replace('../../escaped', '..')))

	def test_the_loop_check_names_an_unknown_circuit_indicator(self):
		response = self.client.post('/has_cycles', json={'MODEL_DIR': 'west', 'DSS_PATH_INDICATOR': 'something else'})
		self.assertEqual((response.status_code, response.get_json()['message']), (400, 'Unknown DSS_PATH_INDICATOR "something else". It must be '
			'"DIRECT TO UPLOADS FOLDER" or "circuit.dss".'))
		for indicator in ('DIRECT TO UPLOADS FOLDER', 'circuit.dss'):
			with self.subTest(indicator=indicator):
				response = self.client.post('/has_cycles', json={'MODEL_DIR': 'west', 'DSS_PATH_INDICATOR': indicator})
				self.assertEqual((response.status_code, response.get_json()), (200, {'result': False}))


if __name__ == '__main__':
	unittest.main()
