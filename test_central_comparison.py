"""Local regression checks for the pooled comparison. No web or Julia calls."""

import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import microgridup
import microgridup_design as design


EXAMPLE = Path(microgridup.PROJ_DIR) / 'lehigh4mgs'


class ComparisonTests(unittest.TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(folder.name)
		self.data = json.loads((EXAMPLE / 'allInputData.json').read_text())
		self.logger = logging.getLogger(__name__)

		for filename in ('loads.csv', 'circuit.dss'):
			shutil.copy(EXAMPLE / filename, filename)

	def compare(self, invalidate_cache=True):
		return design.create_central_microgrid(microgridup.get_immutable_dict(self.data), self.logger, invalidate_cache)

	def scenario(self, directory, outages):
		# Translate through OMF, stopping just before the Julia process.
		inputs = json.loads(Path(directory, 'allInputData.json').read_text())
		with patch.object(design.reopt_jl, 'run_reopt_jl', side_effect=StopIteration) as julia:
			with self.assertRaises(StopIteration):
				design.microgridDesign.work(directory, inputs)
			self.assertEqual(julia.call_args.kwargs['outages'], outages)
		return json.loads(Path(directory, 'Scenario_test_POST.json').read_text())

	def test_pooled_design_uses_island_meters_assets_and_settings(self):
		# A failed run can leave the directory without usable results.
		Path('reopt_mgCentral').mkdir()
		islands = self.data['MICROGRIDS']
		assigned = [meter for mg in islands.values() for meter in mg['loads']]
		# A duplicate reference must not create a second copy of an asset or load.
		islands['mg1']['gen_obs_existing'].append('solar_634_existing')
		islands['mg1']['loads'].append('634a_data_center')
		for mg in islands.values():
			mg['parameter_overrides']['reopt_inputs']['solarMax'] = 2500
		# An explicit default is equivalent to no override.
		islands['mg1']['parameter_overrides']['reopt_inputs']['wind'] = False

		def solve(directory):
			Path(directory, 'allOutputData.json').write_text('{}')

		with patch.object(design.__neoMetaModel__, 'runForeground', side_effect=solve) as solver, \
				patch.object(design, '_microgrid_design_output'):
			self.assertTrue(self.compare(invalidate_cache=False))
			solver.assert_called_once_with('reopt_mgCentral')

		inputs = json.loads(Path('reopt_mgCentral/allInputData.json').read_text())
		self.assertEqual(inputs['solarExisting'], 1240)
		self.assertEqual(inputs['genExisting'], 81)
		self.assertEqual(inputs['batteryKwExisting'], 99)
		self.assertEqual(inputs['batteryKwhExisting'], 407)
		self.assertFalse(inputs['wind'])
		self.assertEqual(inputs['windMax'], 0)
		self.assertEqual(inputs['solarMax'], 2500)
		self.assertEqual(inputs['outageDuration'], 48)
		self.assertEqual(inputs['outage_start_hour'], 5464)
		readings = pd.read_csv('loads.csv')
		critical = readings[self.data['CRITICAL_LOADS']].sum(axis=1)
		np.testing.assert_allclose(np.fromstring(inputs['criticalLoadShape'], sep='\n'), critical)
		np.testing.assert_allclose(np.fromstring(inputs['loadShape'], sep='\n'), readings[assigned].sum(axis=1))
		self.assertEqual(inputs['batteryCapacityMax'], self.data['REOPT_INPUTS']['batteryCapacityMax'])
		scenario = self.scenario('reopt_mgCentral', outages=True)
		self.assertEqual(scenario['ElectricStorage']['max_kwh'], self.data['REOPT_INPUTS']['batteryCapacityMax'])
		self.assertEqual(scenario['ElectricUtility']['outage_start_time_step'], 5464)
		self.assertEqual(scenario['ElectricUtility']['outage_end_time_step'], 5511)
		np.testing.assert_allclose(scenario['ElectricLoad']['critical_loads_kw'], critical)
		np.testing.assert_allclose(scenario['ElectricLoad']['loads_kw'], readings[assigned].sum(axis=1))
		self.assertEqual(scenario['PV']['existing_kw'], 1240)
		self.assertEqual(scenario['Generator']['existing_kw'], 81)

	@patch.object(design, '_run')
	def test_different_effective_inputs_skip_comparison(self, run):
		self.data['MICROGRIDS']['mg1']['parameter_overrides']['reopt_inputs']['wind'] = True
		self.assertFalse(self.compare())
		self.assertIn('different REopt settings', Path('user_warnings.txt').read_text())
		run.assert_not_called()

	@patch.object(design, '_run')
	def test_single_island_needs_no_duplicate_solve(self, run):
		self.data['MICROGRIDS'] = {'mg0': self.data['MICROGRIDS']['mg0']}
		self.assertFalse(self.compare())
		run.assert_not_called()

	@patch.object(design, '_run', side_effect=design.ReoptRunError('infeasible'))
	def test_infeasible_comparison_warns_without_losing_islands(self, run):
		self.assertFalse(self.compare())
		self.assertIn('could not solve the central comparison', Path('user_warnings.txt').read_text())

	def test_inclusive_outage_at_boundaries(self):
		for peak_index, duration, start_hour in (
			(0, 48, 1), (8759, 48, 8713), (8759, 1, 8760), (40, 3, 40), (40, 8760, 1)
		):
			with self.subTest(peak_index=peak_index, duration=duration):
				critical = np.arange(8760)
				critical[peak_index] = 9000
				np.savetxt('criticalLoadShape.csv', critical, fmt='%d')
				path = Path('allInputData.json')
				path.write_text('{}')
				design._set_allinputdata_outage_parameters('.', duration)
				inputs = json.loads(path.read_text())
				self.assertEqual(inputs['outage_start_hour'], start_hour)
				self.assertLessEqual(start_hour + duration - 1, 8760)

	def test_economic_preserves_settings_and_does_not_double_existing_wind(self):
		circuit = Path('circuit.dss')
		circuit.write_text(circuit.read_text().replace('! new object=generator.wind_634_existing', 'new object=generator.wind_634_existing'))
		self.data['MICROGRIDS']['mg0']['gen_obs_existing'].append('wind_634_existing')
		self.data['MICROGRIDS']['mg1']['gen_obs_existing'].append('solar_634_existing')
		self.data['REOPT_INPUTS'].update(
			solarMax=25000, wind=False, windMin=200, fossil=False, dieselMin=30,
			battery=False, batteryPowerMin=400, batteryCapacityMin=2000)
		with patch.object(design, '_wind_toolkit_covers', return_value=True) as weather, \
				patch.object(design.__neoMetaModel__, 'runForeground',
					side_effect=lambda folder: Path(folder, 'allOutputData.json').write_text('{}')), \
				patch.object(design, '_microgrid_design_output'):
			design.create_economic_microgrid(microgridup.get_immutable_dict(self.data), self.logger, True)
			weather.assert_called_once()
		scenario = self.scenario('reopt_mgEconomic', outages=False)
		self.assertEqual(scenario['ElectricUtility']['outage_start_time_step'], 0)
		self.assertEqual(scenario['ElectricUtility']['outage_end_time_step'], 0)
		readings = pd.read_csv('loads.csv').drop(columns='hour')
		np.testing.assert_allclose(scenario['ElectricLoad']['loads_kw'], readings.sum(axis=1))
		self.assertEqual(scenario['PV']['existing_kw'], 1240)
		self.assertEqual(scenario['PV']['max_kw'], 25000)
		self.assertEqual(scenario['Generator']['existing_kw'], 81)
		self.assertEqual(scenario['Generator']['max_kw'], 0)
		self.assertEqual(scenario['Wind']['max_kw'], 300)
		self.assertEqual(scenario['ElectricStorage']['max_kw'], 99)
		self.assertEqual(scenario['ElectricStorage']['max_kwh'], 407)
		for technology in ('Wind', 'Generator', 'ElectricStorage'):
			self.assertEqual(scenario[technology]['min_kw'], 0)
		self.assertEqual(scenario['ElectricStorage']['min_kwh'], 0)

	def test_explicit_minimums_and_storage_cap(self):
		assets = design.microgridup_hosting_cap.get_microgrid_existing_generation_dict(
			microgridup.get_immutable_dict(self.data['MICROGRIDS']['mg0']))
		for reserve in (0, .2, 1):
			with self.subTest(reserve=reserve):
				inputs = dict(self.data['REOPT_INPUTS'], wind=True, windMin=25, dieselMin=15,
							  solarMin=50, batterySocMinFraction=reserve, batteryCapacityMax=600)
				design._set_technology_parameters(inputs, assets, critical_peak=10)
				self.assertEqual(inputs['windMax'], 25)
				self.assertEqual(inputs['dieselMax'], 15)
				self.assertEqual(inputs['solarMax'], 50)
				self.assertEqual(inputs['batteryCapacityMax'], 600)
				self.assertEqual(inputs['batterySocMinFraction'], reserve)

	def test_invalid_user_limits_fail_before_solve(self):
		with patch.object(design.__neoMetaModel__, 'runForeground') as solve:
			for params in (dict(dieselMin=30, dieselMax=29), dict(batterySocMinFraction=1.1)):
				with self.subTest(params=params):
					data = microgridup.get_immutable_dict(dict(self.data, REOPT_INPUTS=dict(self.data['REOPT_INPUTS'], **params)))
					with self.assertRaises(design.ReoptRunError):
						design._run(data, 'mg0', self.logger, True)
			solve.assert_not_called()

	def test_weather_solve_has_no_outage_and_warns_on_incomplete_profile(self):
		def solve(folder):
			scenario = self.scenario(folder, outages=False)
			self.assertEqual(scenario['ElectricUtility']['outage_start_time_step'], 0)
			self.assertEqual(scenario['Generator']['max_kw'], 0)
			self.assertEqual(scenario['ElectricStorage']['max_kwh'], 0)
			result = {'PV': {'production_factor_series': [.25] * 8760}, 'Wind': {'production_factor_series': [1]}}
			Path(folder, 'results.json').write_text(json.dumps(result))

		with patch.object(design, '_wind_toolkit_covers', return_value=True), \
				patch.object(design.__neoMetaModel__, 'runForeground', side_effect=solve):
			design._create_production_factor_series_csv(microgridup.get_immutable_dict(self.data), self.logger, True)
		profiles = pd.read_csv('production_factor_series.csv')
		self.assertEqual(len(profiles), 8760)
		self.assertTrue((profiles['pv_production_factor_series'] == .25).all())
		self.assertTrue((profiles['wind_production_factor_series'] == 0).all())
		self.assertIn('Wind', Path('user_warnings.txt').read_text())

	def test_overview_does_not_count_unused_capacity_as_negative_equipment(self):
		overview = design._generation_overview(
			dict(batteryKwExisting=99, batteryKwhExisting=407, solarExisting=100, windExisting=0, genExisting=0),
			dict(powerBattery1=40, capacityBattery1=202, sizePV1=80),
			dict(load_series_kw=[3, 2], critical_load_series_kw=[1, 1]))
		self.assertEqual(overview.loc['New'].sum(), 0)
		self.assertEqual(overview.loc['Total', 'Storage kW'], 99)
		self.assertEqual(overview.loc['Total', 'Storage kWh'], 407)
		self.assertEqual(overview.loc['Total', 'Solar kW'], 100)


if __name__ == '__main__':
	unittest.main()
