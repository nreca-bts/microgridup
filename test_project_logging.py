"""Run diagnostics should belong to one project and appear only once."""
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import microgridup as mgu


class ProjectLogTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.first = Path(temp.name, 'first.log')
		self.second = Path(temp.name, 'second.log')
		for name in ('', 'reopt_west'):
			logger = logging.getLogger(name)
			self.addCleanup(self.restore_logger, logger, logger.handlers.copy(), logger.level)

	@staticmethod
	def restore_logger(logger, original, level):
		for handler in logger.handlers.copy():
			if handler not in original:
				logger.removeHandler(handler)
				handler.close()
		logger.setLevel(level)

	def test_island_warning_written_once_even_after_multiple_jobs(self):
		mgu.setup_logging(self.first)
		mgu.setup_logging(self.first, 'west')
		mgu.setup_logging(self.first, 'west').warning('incomplete weather')
		self.assertEqual(self.first.read_text().count('incomplete weather'), 1)

	def test_next_project_does_not_append_to_previous_run(self):
		mgu.setup_logging(self.first).warning('first project')
		mgu.setup_logging(self.first, 'west').warning('first island')
		previous = self.first.read_bytes()
		mgu.setup_logging(self.second).warning('second project')
		mgu.setup_logging(self.second, 'west').warning('second island')
		self.assertEqual(self.first.read_bytes(), previous)
		self.assertIn('second island', self.second.read_text())

	def test_project_cleanup_keeps_the_callers_handler(self):
		caller = logging.NullHandler()
		root = logging.getLogger()
		root.addHandler(caller)
		mgu.setup_logging(self.first)
		mgu._close_project_log()
		self.assertIn(caller, root.handlers)
		root.warning('after cleanup')
		self.assertEqual(self.first.read_text(), '')
