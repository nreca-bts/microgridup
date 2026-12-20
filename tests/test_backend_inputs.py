"""Exercise the full backend examples through OMF's REopt request without running Julia."""
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import microgridup as mgu
import microgridup_design as design
from tests import backend_full


class BackendInputTests(unittest.TestCase):
	def check_project(self, scenario, switches):
		projects = TemporaryDirectory()
		self.addCleanup(projects.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		self.addCleanup(logging.getLogger().setLevel, logging.getLogger().level)
		# Run the same input preparation, validation and growth as a full run.
		# Stop before dispatching workers so we can inspect each request in this process.
		with patch.object(mgu, 'PROJ_DIR', projects.name), \
				patch.object(mgu.microgridup_hosting_cap, 'run_hosting_capacity'), \
				patch.object(design, 'run_reopt', side_effect=SystemExit('design ready')) as run, \
				self.assertRaisesRegex(SystemExit, 'design ready'):
			scenario()
		data = mgu.get_immutable_dict(run.call_args.args[0])
		os.chdir(Path(projects.name, data['MODEL_DIR']))
		islands = data['MICROGRIDS']
		self.assertCountEqual([mg['switch'] for mg in islands.values()], switches)
		assigned = [meter for mg in islands.values() for meter in mg['loads']]
		self.assertEqual(len(assigned), len(set(assigned)))
		self.assertTrue(set(data['CRITICAL_LOADS']).issubset(assigned))
		# All six cases specify zero growth. Compare to the original meter readings.
		meters = pd.read_csv(data['LOAD_CSV'])
		self.assertEqual(len(meters), 8760)
		for name, mg in islands.items():
			with self.subTest(island=name):
				request = self.request_for(data, name)
				if len(islands) == 1:
					# Quick solve changes only the gap target. The scenario must stay identical.
					original = run.call_args.args[0]
					quick = dict(original, REOPT_INPUTS=dict(original['REOPT_INPUTS'], solverTolerance=0.15))
					self.assertEqual(request, self.request_for(mgu.get_immutable_dict(quick), name, tolerance=0.15))
				loads = list(mg['loads'])
				critical = [meter for meter in loads if meter in data['CRITICAL_LOADS']]
				priority = meters[critical].sum(axis=1)
				np.testing.assert_allclose(request['ElectricLoad']['loads_kw'], meters[loads].sum(axis=1))
				np.testing.assert_allclose(request['ElectricLoad']['critical_loads_kw'], priority)
				# A 48-hour window around the first peak, with inclusive one-based hours.
				# Mackelroy's first island has no critical meters, so its window starts at 1.
				start = max(1, int(priority.argmax()) + 1 - 24)
				self.assertEqual(request['ElectricUtility']['outage_start_time_step'], start)
				self.assertEqual(request['ElectricUtility']['outage_end_time_step'], start + 47)

	def request_for(self, data, name, tolerance=0.05):
		# SystemExit bypasses OMF's ordinary exception handler, which writes solver failures to disk.
		with patch.object(design, '_wind_toolkit_covers', return_value=True), \
				patch.object(design.reopt_jl, 'run_reopt_jl', side_effect=SystemExit('request ready')) as julia, \
				self.assertRaisesRegex(SystemExit, 'request ready'):
			design._run(data, name, logging.getLogger(__name__), invalidate_cache=True)
		self.assertTrue(julia.call_args.kwargs['outages'])
		directory, filename = julia.call_args.args
		request = json.loads(Path(directory, filename).read_text())
		# Verify what reaches Julia, including every island in the parallel run.
		mackelroy = data['MODEL_DIR'] == 'mackelroy'
		self.assertEqual(julia.call_args.kwargs['max_runtime_s'], 360 if mackelroy else 240)
		self.assertEqual(julia.call_args.kwargs['tolerance'], tolerance)
		if mackelroy:
			self.assertFalse(request['Generator']['only_runs_during_grid_outage'])
		return request

	def test_lehigh_one(self):
		self.check_project(backend_full.test_1mg, ['650632'])

	def test_lehigh_two(self):
		self.check_project(backend_full.test_2mg, ['632633', '671692'])

	def test_lehigh_three(self):
		self.check_project(backend_full.test_3mg, ['632633', '671692', '632645'])

	def test_lehigh_four(self):
		self.check_project(backend_full.test_4mg, ['632633', '671692', '671684', '632645'])

	def test_lehigh_automatic(self):
		self.check_project(backend_full.test_auto3mg, ['632633', '632645', '632670'])

	def test_mackelroy(self):
		self.check_project(backend_full.test_mackelroy, ['l_3003_3002', 'l_3003_3004', 'cb_101', 'cb_201', 'l_3003_3005'])
