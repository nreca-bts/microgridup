"""Exercise cache decisions with OMF inputs, without running Julia."""

import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

import microgridup
import microgridup_design as design


class ReoptCacheTests(unittest.TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(folder.name)
		example = Path(microgridup.PROJ_DIR) / 'lehigh4mgs'
		self.data = json.loads((example / 'allInputData.json').read_text())
		self.logger = logging.getLogger(__name__)
		for filename in ('circuit.dss', 'loads.csv'):
			shutil.copy(example / filename, filename)
		self.folder = Path('reopt_mg0')
		report = patch.object(design, '_microgrid_design_output')
		report.start()
		self.addCleanup(report.stop)
		solve = patch.object(design.__neoMetaModel__, 'runForeground', side_effect=self.solve)
		self.solver = solve.start()
		self.addCleanup(solve.stop)

	@staticmethod
	def solve(directory):
		folder = Path(directory)
		normal = pd.read_csv(folder / 'loadShape.csv', header=None)[0].tolist()
		critical = pd.read_csv(folder / 'criticalLoadShape.csv', header=None)[0].tolist()
		load = dict(load_series_kw=normal, critical_load_series_kw=critical)
		(folder / 'allOutputData.json').write_text(json.dumps(dict(solverStatus1='optimal', load1=normal)))
		(folder / 'results.json').write_text(json.dumps(dict(status='optimal', ElectricLoad=load)))
		(folder / 'cleanMicrogridDesign.html').write_text('<html></html>')

	def run_island(self, invalidate=False):
		design._run(microgridup.get_immutable_dict(self.data), 'mg0', self.logger, invalidate)

	def test_reuses_only_current_settings_and_profiles(self):
		self.run_island()
		self.run_island()
		self.solver.assert_called_once()
		self.data['MICROGRIDS']['mg0']['parameter_overrides']['reopt_inputs']['energyCost'] = .65
		self.run_island()
		self.assertEqual(self.solver.call_count, 2)
		self.data['CRITICAL_LOADS'].remove('634b_radar')
		self.run_island()
		self.assertEqual(self.solver.call_count, 3)
		self.run_island(invalidate=True)
		self.assertEqual(self.solver.call_count, 4)

	def test_replaces_feeder_wide_island_and_discards_stale_output(self):
		meters = pd.read_csv('loads.csv').drop(columns=['hour'])
		assigned = self.data['MICROGRIDS']['mg0']['loads']
		self.data['MICROGRIDS']['mg0']['loads'] = list(meters.columns)
		self.run_island()
		self.data['MICROGRIDS']['mg0']['loads'] = assigned
		self.run_island()
		self.assertEqual(self.solver.call_count, 2)
		pd.testing.assert_series_equal(pd.read_csv(self.folder / 'loadShape.csv', header=None)[0],
			meters[assigned].sum(axis=1), check_names=False)
		for filename in ('loadShape.csv', 'criticalLoadShape.csv', 'results.json', 'allOutputData.json'):
			with self.subTest(filename=filename):
				self.solver.reset_mock()
				(self.folder / filename).write_text('0\n')
				self.run_island()
				self.solver.assert_called_once()
		path = self.folder / 'results.json'
		results = json.loads(path.read_text())
		results['ElectricLoad']['critical_load_series_kw'][0] += 10
		path.write_text(json.dumps(results))
		self.solver.reset_mock()
		self.run_island()
		self.solver.assert_called_once()

	def test_economic_cache_includes_unassigned_meters(self):
		data = microgridup.get_immutable_dict(self.data)
		for _ in range(2):
			design.create_economic_microgrid(data, self.logger, False)
		self.solver.assert_called_once_with('reopt_mgEconomic')
		meters = pd.read_csv('loads.csv')
		meters.loc[0, '670a_residential2'] += 5
		meters.to_csv('loads.csv', index=False)
		design.create_economic_microgrid(data, self.logger, False)
		self.assertEqual(self.solver.call_count, 2)

	def test_pooled_comparison_checks_current_meter_readings(self):
		data = microgridup.get_immutable_dict(self.data)
		for _ in range(2):
			self.assertTrue(design.create_central_microgrid(data, self.logger, False))
		self.solver.assert_called_once_with('reopt_mgCentral')
		meters = pd.read_csv('loads.csv')
		meters.loc[0, '634b_radar'] += 5
		meters.to_csv('loads.csv', index=False)
		self.assertTrue(design.create_central_microgrid(data, self.logger, False))
		self.assertEqual(self.solver.call_count, 2)


if __name__ == '__main__':
	unittest.main()
