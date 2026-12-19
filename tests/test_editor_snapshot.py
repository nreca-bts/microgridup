"""The advisory editor check must leave the staged circuit and web worker intact."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import microgridup_gui as gui


class EditorSnapshotTests(unittest.TestCase):
	def test_existing_overload_and_ratings_without_writing_to_the_project(self):
		source = Path(__file__).parent / 'fixtures' / 'wizard_base_3mg.dss'
		cwd = os.getcwd()
		with TemporaryDirectory() as folder:
			path = Path(folder, 'BASE_DSS_demo')
			path.write_bytes(source.read_bytes())
			loads, info = gui._circuit_inventory(str(path), screen=True)
			self.assertEqual(len(loads), 15)
			self.assertEqual(os.getcwd(), cwd)
			self.assertEqual(list(path.parent.iterdir()), [path])
			self.assertEqual(path.read_bytes(), source.read_bytes())
		self.assertTrue(info['snapshot']['warning'])
		for fact in ('0.822', 'Line.regnone', '458.2%', '4 overloaded'):
			self.assertIn(fact, info['snapshot']['text'])
		self.assertIn(dict(name='battery_634_existing', type='storage', kw=79, kwh=307), info['ratings'])
		self.assertIn(dict(name='fossil_675_existing', type='generator', kw=265), info['ratings'])

	def test_skip_external_references_and_scripts(self):
		with TemporaryDirectory() as folder, patch.object(gui.multiprocessing, 'Process') as start:
			path = Path(folder, 'circuit.dss')
			for command in ['redirect other.dss', 'set mode=yearly', 'new loadshape.series mult=(file=data.csv)']:
				path.write_text(command)
				self.assertIn('unavailable', gui._screen_circuit(path)['text'])
			start.assert_not_called()

	def test_nonconvergence_is_advisory(self):
		with TemporaryDirectory() as folder, patch.object(gui, 'editor_snapshot',
				side_effect=ValueError('OpenDSS power flow did not converge.')):
			receiver, sender = gui.multiprocessing.Pipe(False)
			with receiver, sender, patch.object(gui.os, 'chdir'):
				gui._screen_worker(sender, str(Path(folder, 'circuit.dss')))
				result = receiver.recv()
		self.assertTrue(result['warning'])
		self.assertIn('did not converge', result['text'])

	def test_timeout_ends_worker_and_keeps_form_available(self):
		with patch.object(gui.multiprocessing, 'Process') as worker, patch.object(gui.multiprocessing, 'Pipe') as pipe:
			receiver = MagicMock()
			receiver.poll.return_value = False
			pipe.return_value = receiver, MagicMock()
			result = gui._screen_circuit(Path(__file__).parent / 'fixtures' / 'wizard_base_3mg.dss', timeout=0)
			self.assertTrue(result['warning'])
			receiver.poll.assert_called_once_with(0)
			receiver.recv.assert_not_called()
			worker.return_value.kill.assert_called_once()
			worker.return_value.join.assert_called_once()
