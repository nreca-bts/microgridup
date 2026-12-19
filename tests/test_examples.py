"""Run the non-optimizing smoke tests without modifying uploads or saved projects."""
import json
import logging
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import opendssdirect as dss
import pandas as pd

import microgridup as mgu
import microgridup_control as control
import microgridup_gen_mgs as gen_mgs
import microgridup_gui as gui
import microgridup_hosting_cap as hosting
import microgridup_resilience as resilience
from tests import backend_results


class ExampleTests(unittest.TestCase):
	def setUp(self):
		# OpenDSS can change both directories. Restore them before another
		# test inherits a path into a deleted temporary project.
		self.addCleanup(os.chdir, Path.cwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		self.addCleanup(logging.getLogger().setLevel, logging.getLogger().level)

	def test_partition(self):
		gen_mgs._tests()

	def test_wizard(self):
		with TemporaryDirectory() as root, patch.object(mgu, 'MGU_DIR', root):
			gui._tests()

	def test_gui(self):
		client = gui.app.test_client()
		self.assertEqual(client.get('/').status_code, 200)
		self.assertEqual(client.get('/healthcheck').get_json()['status'], 'running')

	def run_example(self, project, check, verify=None):
		# Control reads the solved circuit that hosting would otherwise overwrite.
		# Start each check from the original project and discard its outputs.
		with TemporaryDirectory() as root:
			shutil.copytree(Path(mgu.PROJ_DIR, project), Path(root, project),
				ignore=shutil.ignore_patterns('*.html', '*.xlsx', 'hosting_capacity'))
			with patch.object(mgu, 'PROJ_DIR', root):
				try:
					check()
					if verify:
						verify(Path(root, project))
				finally:
					mgu._close_project_log()

	def test_resilience(self):
		self.run_example('lehigh1mg', resilience._tests)

	def test_control(self):
		def verify(project):
			data = json.loads((project / 'allInputData.json').read_text())
			# The saved example's standalone Control uses the first island's sizing outage.
			inputs = json.loads((project / 'reopt_mg0/allInputData.json').read_text())
			backend_results.check_control(project, data, int(inputs['outage_start_hour']) - 1, 48)

		self.run_example('lehigh4mgs', control._tests, verify)

	def test_hosting_capacity(self):
		def verify(project):
			data = json.loads((project / 'allInputData.json').read_text())
			# The bundled legacy solve used site-wide normal demand at each island.
			# Its outage demand is island-specific. Full runs check all 8,760 hours.
			backend_results.check_design(project, data, pd.read_csv(project / 'loads.csv'), check_normal_load=False)

		self.run_example('lehigh4mgs', hosting._tests, verify)
