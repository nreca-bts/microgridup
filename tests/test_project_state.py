"""A failed project or a save in progress must not interrupt other projects."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


class ProjectStateTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		root = Path(temp.name)
		project_dir = patch.object(mgu, 'PROJ_DIR', str(root))
		project_dir.start()
		self.addCleanup(project_dir.stop)
		self.client = gui.app.test_client()
		self.project = root / 'west'
		self.project.mkdir()
		self.saved = self.project / 'allInputData.json'
		self.saved.write_text('{"MODEL_DIR": "west"}')
		other = root / 'east'
		other.mkdir()
		(other / 'allInputData.json').write_text('{"DESCRIPTION":"East feeder","CREATION_DATE":"2025-11-30 08:00:00"}')

	def test_failed_save_preserves_previous_inputs_and_working_directory(self):
		previous = self.saved.read_bytes()
		before = Path.cwd()
		data = dict(MODEL_DIR='west', BASE_DSS='base.dss', LOAD_CSV='load.csv', QSTS_STEPS=24, FAULTED_LINES=[],
			OUTAGE_CSV=None, CRITICAL_LOADS=[], DESCRIPTION='', MICROGRIDS={}, REOPT_INPUTS={},
			singlePhaseRelayCost=0, threePhaseRelayCost=0, LOAD_GROWTH_PERCENT=0, LOAD_GROWTH_SPECIFIC={},
			ADDITIONAL_LOADSHAPE_CSV=None, ADDITIONAL_LOADSHAPE_METER='')

		def interrupted(inputs, file, **kwargs):
			file.write('{"MODEL_DIR":')
			raise OSError('interrupted write')

		with patch.object(mgu.json, 'dump', side_effect=interrupted), self.assertRaises(OSError):
			mgu.main(data)
		self.assertEqual(self.saved.read_bytes(), previous)
		self.assertEqual(Path.cwd(), before)
		self.assertEqual(list(self.project.iterdir()), [self.saved])

	def test_home_status_batch_skips_staging_and_never_rereads_inputs(self):
		root = self.project.parent
		(root / '.copy-partial').mkdir()
		(root / '.internal').mkdir()
		(root / 'readme.txt').touch()
		(root / 'east' / 'output_final.html').touch()
		with patch.object(gui, '_saved_inputs', side_effect=AssertionError('unexpected read')):
			self.assertEqual(self.client.get('/project_statuses').get_json(), {
				'east': {'status': 'complete', 'finished': True}, 'west': {'status': 'incomplete', 'finished': False}})
			(self.project / '0crashed.txt').touch()
			(root / 'east').rename(root / '.old')
			self.assertEqual(self.client.get('/project_statuses').get_json(), {'west': {'status': 'crashed', 'finished': False}})

	def test_one_incomplete_save_cannot_block_all_projects(self):
		for text in ('', '{"MODEL_DIR":', 'null', '[]', '{"CREATION_DATE":"unknown","DESCRIPTION":"West feeder"}'):
			with self.subTest(text=text):
				self.saved.write_text(text)
				response = self.client.get('/')
				self.assertEqual(response.status_code, 200)
				self.assertIn(b'East feeder', response.data)
				self.assertIn(b'2025-11-30 08:00:00', response.data)
				if 'West feeder' in text:
					self.assertIn(b'West feeder', response.data)

	def test_completed_report_still_opens_without_readable_inputs(self):
		self.saved.write_text('{')
		(self.project / 'output_final.html').write_text('report')
		response = self.client.get('/load/west')
		self.assertEqual(response.status_code, 302)
		self.assertTrue(response.location.endswith('/west/output_final.html'))
		self.assertEqual(self.client.get('/edit/west').status_code, 409)
		copy = self.client.post('/duplicate', json={'project': 'west', 'new_name': 'copy'})
		self.assertEqual(copy.status_code, 409)
		self.assertFalse((self.project.parent / 'copy').exists())

	def test_failed_and_running_projects_can_show_logs_without_inputs(self):
		self.saved.unlink()
		(self.project / 'logs.log').write_text('test progress')
		for marker, status in [('0running.txt', 'in_progress'), ('0crashed.txt', 'crashed')]:
			with self.subTest(marker=marker):
				(self.project / marker).touch()
				self.assertEqual(self.client.get('/check_status/west').get_json()['status'], status)
				self.assertEqual(self.client.get('/load/west').status_code, 200)
				self.assertEqual(self.client.get('/get_logs/west').get_json()['logs'], ['test progress'])
				(self.project / marker).unlink()

	def test_orphaned_inputs_do_not_claim_to_be_running(self):
		self.assertEqual(self.client.get('/check_status/west').get_json()['status'], 'incomplete')
		self.assertEqual(self.client.get('/check_status/unknown').status_code, 404)

	def test_partial_json_cannot_break_edit_or_publish_an_unusable_copy(self):
		(self.project / 'output_final.html').write_text('report')
		for fields in ({}, {'MICROGRIDS': None}, {'MICROGRIDS': {'mg': None}},
				{'MICROGRIDS': {}, 'REOPT_INPUTS': []}, {'MICROGRIDS': {}, 'LOAD_CSV': 42},
				{'MICROGRIDS': {}, 'FAULTED_LINES': [None]}, {'MICROGRIDS': {}, 'jsCircuitModel': '[{}]'}):
			with self.subTest(fields=fields):
				saved = json.dumps(dict(fields, MODEL_DIR='west', DESCRIPTION='West feeder'))
				self.saved.write_text(saved)
				self.assertEqual(self.client.get('/edit/west').status_code, 409)
				copy = self.client.post('/duplicate', json={'project': 'west', 'new_name': 'copy'})
				self.assertEqual(copy.status_code, 409)
				self.assertIn('incomplete', copy.get_json()['message'])
				self.assertEqual(self.saved.read_text(), saved)
				self.assertEqual(self.client.get('/load/west').status_code, 302)
				self.assertIn(b'West feeder', self.client.get('/').data)
				self.assertEqual({p.name for p in self.project.parent.iterdir()}, {'east', 'west'})
