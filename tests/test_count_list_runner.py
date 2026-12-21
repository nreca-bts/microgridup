"""The count list runs its method as a preview does, in a process of its own with the time limit and the named errors of a preview."""
import json
import multiprocessing
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gen_mgs as partition
import microgridup_gui as gui


FIXTURES = Path(__file__).resolve().parent / 'fixtures'
LEHIGH = FIXTURES / 'lehigh_base_phased.dss'
CRITICAL = json.loads((FIXTURES / 'test_params.json').read_text())['crit_loads']


def _sleep(*args):
	time.sleep(30)


def _exit(*args):
	os._exit(1)


class CountListRoute(unittest.TestCase):
	'''The route of the count list, asked through Flask's test client'''
	def setUp(self):
		# - Lehigh is the staged upload of the project "west" in a temporary MGU_DIR, as the page names an uploaded circuit
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.staged = Path(tmp.name, 'uploads', 'BASE_DSS_west')
		self.staged.parent.mkdir()
		shutil.copyfile(LEHIGH, self.staged)
		change = patch.object(mgu, 'MGU_DIR', tmp.name)
		change.start()
		self.addCleanup(change.stop)
		self.client = gui.app.test_client()

	def counts(self, method):
		'''Ask the route of the count list for Lehigh with the 8 test critical loads, and return the status and the answer'''
		response = self.client.post('/getPartitionCounts', json={'modelDir': 'west', 'fileName': str(self.staged), 'critLoads': CRITICAL, 'method': method})
		return response.status_code, response.get_json()


class CountListTests(CountListRoute):
	def test_the_counts_come_back_from_the_process_of_the_method(self):
		_, omd, G = gui._prepare_circuit(str(LEHIGH))
		missing = partition.get_bottom_up_missing_counts(G, CRITICAL, omd)
		self.assertEqual(self.counts('bottomUp'), (200, {'counts': [1, 3, 4, 5], 'dropped': [], 'checked': True,
			'checkLimitSeconds': gui.PARTITION_COUNT_TIME_LIMIT_S, 'missing': [{'count': count, 'criticalLoads': loads} for count, loads in sorted(missing.items())]}))
		self.assertEqual(self.counts('criticalLoads')[1]['counts'], [1, 3])
		self.assertEqual(self.counts('branch')[1]['counts'], [3])


@unittest.skipUnless(multiprocessing.get_start_method() == 'fork', 'The patched method reaches the process of the method only when it is forked.')
class CountListMethodErrorTests(CountListRoute):
	def test_a_python_error_of_the_method_gets_the_message_of_a_preview(self):
		with patch.object(gui, 'get_count_partitions', side_effect=IndexError('list index out of range')):
			self.assertEqual(self.counts('bottomUp'), (400, {'error': 'ValueError', 'message': 'Bottom-Up failed on this circuit with the Python error '
				'"IndexError" (list index out of range). Please choose a different partitioning method.'}))

	def test_a_method_that_takes_too_long_is_stopped(self):
		start = time.monotonic()
		with patch.object(gui, 'PARTITION_METHOD_TIME_LIMIT_S', 1), patch.object(gui, 'get_count_partitions', _sleep):
			status, answer = self.counts('criticalLoads')
		self.assertEqual((status, answer['message']), (400, 'Critical Loads did not finish within 1 seconds on this circuit. Please choose a different '
			'partitioning method.'))
		self.assertLess(time.monotonic() - start, 10)
		self.assertEqual(multiprocessing.active_children(), [])

	def test_a_method_that_stops_without_a_result_is_named(self):
		# - The method's process ends at once, and the process of the request answers
		with patch.object(gui, 'get_count_partitions', _exit):
			status, answer = self.counts('branch')
		self.assertEqual((status, answer['message']), (400, 'Branch stopped without a result on this circuit. Please choose a different partitioning '
			'method.'))

	def test_an_error_with_a_message_for_the_user_is_passed_on(self):
		with patch.object(gui, 'get_bottom_up_missing_counts', side_effect=ValueError('A message for the user.')):
			self.assertEqual(self.counts('bottomUp'), (400, {'error': 'ValueError', 'message': 'A message for the user.'}))
		with patch.object(gui, 'get_count_partitions', side_effect=partition.SwitchNotFoundError('No valid switch')):
			self.assertEqual(self.counts('branch'), (422, {'error': 'SwitchNotFoundError', 'message': 'No valid switch'}))


if __name__ == '__main__':
	unittest.main()
