"""Only unscheduled existing generators need a separate renewable resource solve."""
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


class ReferenceResourceTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		example = Path(microgridup.PROJ_DIR, 'lehigh4mgs')
		for name in ('loads.csv', 'circuit.dss'):
			shutil.copy(example / name, name)
		self.data = microgridup.get_immutable_dict(json.loads((example / 'allInputData.json').read_text()))
		self.logger = logging.getLogger(__name__)
		self.requests = []
		wind = patch.object(design, '_wind_toolkit_covers', return_value=True)
		self.wind = wind.start()
		self.addCleanup(wind.stop)
		model = patch.object(design.__neoMetaModel__, 'runForeground', side_effect=self.solve)
		model.start()
		self.addCleanup(model.stop)

	def solve(self, folder):
		inputs = json.loads(Path(folder, 'allInputData.json').read_text())
		enabled = [tech for tech, flag in (('PV', 'solar'), ('Wind', 'wind')) if inputs[flag]]
		self.requests.append(enabled)
		result = {tech: {'production_factor_series': [.3] * 8760} for tech in enabled}
		Path(folder, 'results.json').write_text(json.dumps(result))

	def profiles(self):
		design._create_production_factor_series_csv(self.data, self.logger, False)
		return pd.read_csv('production_factor_series.csv')

	def test_lehigh_needs_no_wind_data_until_an_existing_turbine_is_enabled(self):
		pv = self.profiles()
		self.profiles()
		self.assertEqual(self.requests, [['PV']])
		self.wind.assert_not_called()
		self.assertFalse(Path('user_warnings.txt').exists())
		self.assertTrue((pv['wind_production_factor_series'] == 0).all())
		with open('circuit.dss', 'a') as circuit:
			circuit.write('\nnew generator.wind_spare_existing bus1=675 kw=60 enabled=no\n')
		self.profiles()
		self.wind.assert_not_called()
		with open('circuit.dss', 'a') as circuit:
			circuit.write('enable generator.wind_spare_existing\n')
		both = self.profiles()
		self.wind.assert_called_once()
		self.assertEqual(self.requests, [['PV'], ['PV', 'Wind']])
		self.assertTrue((both['wind_production_factor_series'] == .3).all())

	def test_no_solve_when_existing_renewables_disabled_or_already_scheduled(self):
		self.profiles()
		with open('circuit.dss', 'a') as circuit:
			circuit.write('\ndisable generator.solar_634_existing\nedit generator.solar_675_existing yearly=my_shape\n')
		profiles = self.profiles()
		self.assertEqual(self.requests, [['PV']])
		self.assertEqual(profiles.shape, (8760, 2))
		self.assertTrue((profiles == 0).all().all())
		self.assertFalse(Path('user_warnings.txt').exists())

	def test_negative_reference_output_is_warned_and_retried(self):
		def bad_profile(folder):
			profile = {'PV': {'production_factor_series': [-.5] + [0.] * 8759}}
			Path(folder, 'results.json').write_text(json.dumps(profile))

		with patch.object(design.__neoMetaModel__, 'runForeground', side_effect=bad_profile):
			self.assertTrue((self.profiles() == 0).all().all())
		self.assertIn('PV', Path('user_warnings.txt').read_text())
		self.assertTrue((self.profiles()['pv_production_factor_series'] == .3).all())
