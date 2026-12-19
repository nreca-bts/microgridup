"""The report URL and all its inputs are one version, even after a failed edit."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


class PublicationTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		root = Path(temp.name)
		self.project = root / 'projects' / 'west'
		self.project.mkdir(parents=True)
		for key, path in [('MGU_DIR', root), ('PROJ_DIR', self.project.parent)]:
			change = patch.object(mgu, key, str(path))
			change.start()
			self.addCleanup(change.stop)
		for name in ('circuit.dss', 'circuit_original.zip', 'allInputData.json', 'importWarning.txt', 'output_final.html'):
			(self.project / name).write_text('previous ' + name)
		self.saved = self.contents()
		self.pending = gui._pending(self.project)
		staged = root / 'uploads' / 'BASE_DSS_west'
		staged.parent.mkdir()
		staged.write_text('new circuit')
		Path(str(staged) + '_original.dss').write_text('new original')
		Path(str(staged) + '_importWarning.txt').write_text('new notes')
		self.data = {'MODEL_DIR':'west', 'BASE_DSS':str(staged)}
		self.client = gui.app.test_client()

	def contents(self):
		return {p.name: p.read_bytes() for p in self.project.iterdir()}

	def simulate(self, directory, target, data):
		self.assertEqual(directory, self.pending)
		with patch.object(mgu, 'PROJ_DIR', mgu.PROJ_DIR), patch.object(mgu, 'main') as main:
			target(data)
			main.assert_called_once_with(data)
		(directory / 'circuit.dss').write_text(Path(data['BASE_DSS']).read_text())
		(directory / 'logs.log').write_text('attempt details')
		(directory / 'allInputData.json').write_text(json.dumps({'BASE_DSS': str(directory / 'circuit.dss')}))
		self.assertEqual(self.contents(), self.saved)
		if self.result == 'complete':
			(directory / 'output_final.html').write_text('complete replacement')
		else:
			(directory / f'0{self.result}.txt').touch()
		return self.result

	def run_attempt(self, result):
		self.result = result
		with patch.object(gui.progress, 'supervise', side_effect=self.simulate), \
				patch.object(mgu, '_render_input_report', side_effect=lambda data, _: data['BASE_DSS']):
			gui._run_project(self.data)

	def test_fail_cancel_interrupt_then_replace(self):
		for status in ('crashed','cancelled','interrupted'):
			with self.subTest(status=status):
				self.run_attempt(status)
				self.assertEqual(self.contents(), self.saved)
				self.assertEqual(self.client.get('/check_status/west').json['status'], status)
				self.assertIn(b'Last successful report', self.client.get('/load/west').data)
				self.assertEqual(self.client.get('/get_logs/west?offset=0').json['logs'], ['attempt details'])
				self.assertEqual(gui.list_projects()[0], ['west'])
		self.run_attempt('complete')
		self.assertEqual(self.client.get('/check_status/west').json['status'], 'complete')
		self.assertEqual((self.project / 'output_final.html').read_text(), 'complete replacement')
		self.assertEqual((self.project / 'view_inputs.html').read_text(), str(self.project / 'circuit.dss'))
		self.assertEqual((self.project / 'circuit_original.dss').read_text(), 'new original')
		self.assertFalse((self.project / 'circuit_original.zip').exists())
		self.assertEqual((self.project / 'importWarning.txt').read_text(), 'new notes')
		self.assertFalse(self.pending.exists())

	def test_reuse_keeps_the_actual_source(self):
		self.data['BASE_DSS'] = str(self.project / 'circuit.dss')
		self.run_attempt('complete')
		for name in ('circuit.dss', 'circuit_original.zip', 'importWarning.txt'):
			self.assertEqual(self.contents()[name], self.saved[name])

	def test_failed_rename_or_interruption_preserves_report(self):
		rename = Path.rename

		def broken_publish(source, target):
			if source == self.pending:
				raise OSError('simulated rename failure')
			return rename(source, target)

		with patch.object(Path, 'rename', broken_publish), self.assertRaisesRegex(OSError, 'rename failure'):
			self.run_attempt('complete')
		self.assertEqual(self.contents(), self.saved)
		self.assertEqual(self.client.get('/check_status/west').json['status'], 'crashed')
		self.project.rename(gui._previous(self.project))
		self.assertEqual(gui.list_projects()[0], ['west'])
		self.assertEqual(self.contents(), self.saved)
