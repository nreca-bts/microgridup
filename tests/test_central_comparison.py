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
from tests.test_reopt_cache import write_solved_profiles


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

	def custom_rate(self):
		return dict(energyratestructure=[[{'rate': .41}]],
			energyweekdayschedule=[[0] * 24 for _ in range(12)],
			energyweekendschedule=[[0] * 24 for _ in range(12)])

	def solve_comparisons(self):
		data = microgridup.get_immutable_dict(self.data)
		design._run(data, 'mg0', self.logger, False)
		self.assertTrue(design.create_central_microgrid(data, self.logger, False))
		design.create_economic_microgrid(data, self.logger, False)

	@patch.object(design, '_microgrid_design_output')
	@patch.object(design, '_maybe_inject_wind_speed_fallback')
	@patch.object(design.__neoMetaModel__, 'runForeground', side_effect=write_solved_profiles)
	def test_removing_custom_rate_discards_the_previous_tariff(self, solve, *_):
		self.data['REOPT_INPUTS']['urdbResponse'] = json.dumps(self.custom_rate())
		self.solve_comparisons()
		# Older projects and Python callers can omit the optional setting.
		del self.data['REOPT_INPUTS']['urdbResponse']
		self.solve_comparisons()
		self.solve_comparisons()
		self.assertEqual(solve.call_count, 6)
		for name in ('mg0', 'mgCentral', 'mgEconomic'):
			tariff = self.scenario(f'reopt_{name}', name != 'mgEconomic')['ElectricTariff']
			self.assertNotIn('urdb_response', tariff)
			self.assertEqual(tariff['blended_annual_energy_rate'], self.data['REOPT_INPUTS']['energyCost'])

	@patch.object(design, '_microgrid_design_output')
	@patch.object(design, '_maybe_inject_wind_speed_fallback')
	@patch.object(design.__neoMetaModel__, 'runForeground', side_effect=write_solved_profiles)
	def test_optional_overrides_work_without_project_defaults(self, *_):
		for key in ('urdbResponse', 'batterySocMinFraction'):
			self.data['REOPT_INPUTS'].pop(key, None)
		for mg in self.data['MICROGRIDS'].values():
			mg['parameter_overrides']['reopt_inputs'].update(
				urdbResponse=json.dumps(self.custom_rate()), batterySocMinFraction=.35)
		self.solve_comparisons()
		for name in ('mg0', 'mgCentral'):
			scenario = self.scenario(f'reopt_{name}', True)
			self.assertEqual(scenario['ElectricTariff']['urdb_response'], self.custom_rate())
			self.assertEqual(scenario['ElectricStorage']['soc_min_fraction'], .35)
		site = self.scenario('reopt_mgEconomic', False)
		self.assertNotIn('urdb_response', site['ElectricTariff'])
		self.assertEqual(site['ElectricStorage']['soc_min_fraction'], .2)

	@patch.object(design, '_microgrid_design_output')
	@patch.object(design, '_maybe_inject_wind_speed_fallback')
	@patch.object(design.__neoMetaModel__, 'runForeground', side_effect=write_solved_profiles)
	def test_python_rate_objects_reach_the_solver_and_input_form(self, *_):
		self.data['REOPT_INPUTS']['urdbResponse'] = self.custom_rate()
		for mg in self.data['MICROGRIDS'].values():
			mg['parameter_overrides']['reopt_inputs']['urdbResponse'] = self.custom_rate()
		data = microgridup.get_immutable_dict(self.data)
		design.microgridup_validation.raise_for_invalid_rates(data['REOPT_INPUTS'], data['MICROGRIDS'])
		self.solve_comparisons()
		for name in ('mg0', 'mgCentral', 'mgEconomic'):
			request = self.scenario(f'reopt_{name}', name != 'mgEconomic')
			self.assertEqual(request['ElectricTariff']['urdb_response'], self.custom_rate())
		form = microgridup._form_inputs(self.data, EXAMPLE)
		self.assertEqual(json.loads(form['REOPT_INPUTS']['urdbResponse']), self.custom_rate())
		override = form['MICROGRIDS']['mg0']['parameter_overrides']['reopt_inputs']['urdbResponse']
		self.assertEqual(json.loads(override), self.custom_rate())
		self.assertEqual(self.data['MICROGRIDS']['mg0']['parameter_overrides']['reopt_inputs']['urdbResponse'], self.custom_rate())

	@patch.object(design, '_run')
	def test_pool_compares_the_rate_sent_to_reopt(self, run):
		rate = self.custom_rate()
		self.data['REOPT_INPUTS']['urdbResponse'] = json.dumps(rate)
		overrides = self.data['MICROGRIDS']['mg1']['parameter_overrides']['reopt_inputs']
		# Formatting and inactive blended rates don't change a custom tariff.
		overrides.update(urdbResponse=json.dumps(rate, indent=2), energyCost=.06, demandCost=3)
		self.assertTrue(self.compare())
		rate['energyratestructure'][0][0]['rate'] = .55
		overrides['urdbResponse'] = json.dumps(rate)
		self.assertFalse(self.compare())
		overrides['urdbResponse'] = ''
		self.assertFalse(self.compare())
		run.assert_called_once()

	def test_nonfinite_prices_fail_before_sizing(self):
		settings = self.data['REOPT_INPUTS']
		islands = self.data['MICROGRIDS']
		overrides = islands['mg1']['parameter_overrides']['reopt_inputs']
		for key in ('energyCost', 'demandCost', 'wholesaleCost'):
			with self.subTest(key=key):
				overrides[key] = float('nan')
				with self.assertRaisesRegex(ValueError, 'mg1'):
					design.microgridup_validation.raise_for_invalid_rates(settings, islands)
				overrides.clear()
		settings.update(urdbResponse=json.dumps(self.custom_rate()), wholesaleCost=float('inf'))
		with self.assertRaisesRegex(ValueError, 'Exported Power Cost'):
			design.microgridup_validation.raise_for_invalid_rates(settings, islands)

	@patch.object(design, '_microgrid_design_output')
	@patch.object(design.__neoMetaModel__, 'runForeground', side_effect=write_solved_profiles)
	def test_pooled_design_uses_allocated_tanks_once(self, *_):
		self.data['SITE_FUEL_GAL'] = 12000
		self.data['REOPT_INPUTS']['fuelAvailable'] = 3500
		self.data['MICROGRIDS']['mg0']['parameter_overrides']['reopt_inputs']['fuelAvailable'] = 1500
		self.assertTrue(self.compare())
		design.create_economic_microgrid(microgridup.get_immutable_dict(self.data), self.logger, False)
		for name in ('mgCentral', 'mgEconomic'):
			inputs = json.loads(Path('reopt_' + name, 'allInputData.json').read_text())
			self.assertEqual(inputs['fuelAvailable'], 12000)
		self.assertEqual(self.data['REOPT_INPUTS']['fuelAvailable'], 3500)

	@patch.object(design, '_microgrid_design_output')
	@patch.object(design.__neoMetaModel__, 'runForeground', side_effect=write_solved_profiles)
	def test_pooled_design_gets_the_fuel_of_every_island(self, *_):
		# The example enters 3,000 gal for each of its four microgrids. The test solver serves the pooled critical meters with diesel alone.
		self.assertEqual(self.data['REOPT_INPUTS']['fuelAvailable'], 3000)
		self.assertNotIn('SITE_FUEL_GAL', self.data)
		self.assertTrue(self.compare())
		inputs = json.loads(Path('reopt_mgCentral', 'allInputData.json').read_text())
		self.assertEqual(inputs['fuelAvailable'], 12000)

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

		with patch.object(design.__neoMetaModel__, 'runForeground', side_effect=write_solved_profiles) as solver, \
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
		design.microgridDesign.new('boundary')
		path = Path('boundary/allInputData.json')
		inputs = json.loads(path.read_text())
		for peak_index, duration, start_hour in (
			(0, 48, 1), (8759, 48, 8713), (8759, 1, 8760), (40, 3, 40), (40, 8760, 1)
		):
			with self.subTest(peak_index=peak_index, duration=duration):
				critical = np.arange(8760)
				critical[peak_index] = 9000
				profile = Path('boundary/criticalLoadShape.csv')
				np.savetxt(profile, critical, fmt='%d')
				inputs.update(loadShape=profile.read_text(), criticalLoadShape=profile.read_text(), outageDuration=duration)
				path.write_text(json.dumps(inputs))
				design._set_allinputdata_outage_parameters('boundary', duration)
				inputs = json.loads(path.read_text())
				self.assertEqual(inputs['outage_start_hour'], start_hour)
				self.assertLessEqual(start_hour + duration - 1, 8760)
				# Check the actual REopt request. Older OMF capped its end at 8759.
				grid = self.scenario('boundary', outages=True)['ElectricUtility']
				self.assertEqual(grid['outage_start_time_step'], start_hour)
				self.assertEqual(grid['outage_end_time_step'], start_hour + duration - 1)

	def test_economic_preserves_settings_and_does_not_double_existing_wind(self):
		# Exercise uploads with an hour column, which normal processing removes.
		shutil.copy(EXAMPLE / 'loads_original.csv', 'loads.csv')
		circuit = Path('circuit.dss')
		circuit.write_text(circuit.read_text().replace('! new object=generator.wind_634_existing', 'new object=generator.wind_634_existing'))
		self.data['MICROGRIDS']['mg0']['gen_obs_existing'].append('wind_634_existing')
		self.data['MICROGRIDS']['mg1']['gen_obs_existing'].append('solar_634_existing')
		self.data['REOPT_INPUTS'].update(
			solarMax=25000, wind=False, windMin=200, fossil=False, dieselMin=30,
			battery=False, batteryPowerMin=400, batteryCapacityMin=2000)
		with patch.object(design, '_wind_toolkit_covers', return_value=True) as weather, \
				patch.object(design.__neoMetaModel__, 'runForeground',
					side_effect=write_solved_profiles), \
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

	def test_low_sun_outage_preserves_island_pv_limit(self):
		# Lehigh hour 9 has a 0.149635 PV production factor. The former
		# 4 x critical peak cap allowed only 40 kW, less than 6 kW output.
		loads = np.full(8760, 5.0)
		loads[8:10] = 9.99, 10.0
		pd.DataFrame({'675a_hospital': loads}).to_csv('loads.csv', index=False)
		self.data['CRITICAL_LOADS'] = ['675a_hospital']
		self.data['REOPT_INPUTS'].update(
			solar=True, wind=False, fossil=False, battery=False, outageDuration=2, solarMax=200)
		island = self.data['MICROGRIDS']['mg1']
		island.update(loads=['675a_hospital'], gen_obs_existing=[])
		island['parameter_overrides']['reopt_inputs']['solarMax'] = 100
		with patch.object(design.__neoMetaModel__, 'runForeground', side_effect=StopIteration):
			with self.assertRaises(StopIteration):
				design._run(microgridup.get_immutable_dict(self.data), 'mg1', self.logger, True)
		scenario = self.scenario('reopt_mg1', outages=True)
		self.assertEqual(scenario['ElectricUtility']['outage_start_time_step'], 9)
		self.assertEqual(scenario['ElectricUtility']['outage_end_time_step'], 10)
		self.assertEqual(scenario['PV']['max_kw'], 100)
		self.assertEqual(scenario['PV']['existing_kw'], 0)
		for tech in ('Wind', 'Generator', 'ElectricStorage'):
			self.assertEqual(scenario[tech]['max_kw'], 0)

	def test_island_without_critical_meters_keeps_normal_operation_choices(self):
		self.data['CRITICAL_LOADS'] = ['634a_data_center']  # Assigned to mg0, outside mg1.
		self.data['REOPT_INPUTS'].update(
			solar=True, solarMax=150, wind=True, windMax=60,
			fossil=True, dieselMax=75, dieselOnlyRunsDuringOutage=False)
		with patch.object(design, '_wind_toolkit_covers', return_value=True), \
				patch.object(design.__neoMetaModel__, 'runForeground', side_effect=StopIteration):
			with self.assertRaises(StopIteration):
				design._run(microgridup.get_immutable_dict(self.data), 'mg1', self.logger, True)
		scenario = self.scenario('reopt_mg1', outages=True)
		self.assertEqual(max(scenario['ElectricLoad']['critical_loads_kw']), 0)
		self.assertGreater(max(scenario['ElectricLoad']['loads_kw']), 0)
		self.assertEqual(scenario['PV']['max_kw'], 150)
		self.assertEqual(scenario['Wind']['max_kw'], 60)
		self.assertEqual(scenario['Generator']['max_kw'], 75)

	def test_explicit_minimums_and_storage_cap(self):
		assets = design.microgridup_hosting_cap.get_microgrid_existing_generation_dict(
			microgridup.get_immutable_dict(self.data['MICROGRIDS']['mg0']))
		for reserve in (0, .2, 1):
			with self.subTest(reserve=reserve):
				inputs = dict(self.data['REOPT_INPUTS'], wind=True, windMin=25, dieselMin=15,
							  solarMin=50, batterySocMinFraction=reserve, batteryCapacityMax=600)
				design._set_technology_parameters(inputs, assets)
				for tech, minimum in (('wind', 25), ('diesel', 15), ('solar', 50)):
					self.assertEqual(inputs[tech + 'Min'], minimum)
					self.assertEqual(inputs[tech + 'Max'], self.data['REOPT_INPUTS'][tech + 'Max'])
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

	def test_resource_cache_tracks_site_year_load_and_profile_contents(self):
		def solve(folder):
			result = {tech: {'production_factor_series': [.25] * 8760} for tech in ('PV', 'Wind')}
			Path(folder, 'results.json').write_text(json.dumps(result))

		def run():
			design._create_production_factor_series_csv(microgridup.get_immutable_dict(self.data), self.logger, False)

		with patch.object(design, '_maybe_inject_wind_speed_fallback'), \
				patch.object(design.microgridup_hosting_cap, 'get_microgrid_coordinates', return_value=(38., -77.)) as coords, \
				patch.object(design.__neoMetaModel__, 'runForeground', side_effect=solve) as model:
			run()
			run()
			self.assertEqual(model.call_count, 1)
			coords.return_value = (42., -71.)
			run()
			self.assertEqual(model.call_count, 2)
			self.data['REOPT_INPUTS']['year'] += 1
			run()
			self.assertEqual(model.call_count, 3)
			loads = pd.read_csv('loads.csv')
			loads.iloc[0, :] = 1000
			loads.to_csv('loads.csv', index=False)
			run()
			self.assertEqual(model.call_count, 4)
			Path('production_factor_series.csv').write_text('truncated')
			run()
			self.assertEqual(model.call_count, 5)
			self.assertEqual(len(pd.read_csv('production_factor_series.csv')), 8760)

	def test_missing_weather_results_do_not_permanently_disable_renewables(self):
		with patch.object(design, '_maybe_inject_wind_speed_fallback'), \
				patch.object(design.__neoMetaModel__, 'runForeground') as model:
			for _ in range(2):
				design._create_production_factor_series_csv(microgridup.get_immutable_dict(self.data), self.logger, False)
			self.assertEqual(model.call_count, 2)
			self.assertIn('PV', Path('user_warnings.txt').read_text())

	def test_incomplete_weather_fallback_is_retried_even_with_full_output_arrays(self):
		def inject(folder, *args):
			path = Path(folder, 'allInputData.json')
			inputs = json.loads(path.read_text())
			inputs['windFallbackCalendarVersion'] = 0
			path.write_text(json.dumps(inputs))

		def solve(folder):
			result = {tech: {'production_factor_series': [.25] * 8760} for tech in ('PV', 'Wind')}
			Path(folder, 'results.json').write_text(json.dumps(result))

		with patch.object(design, '_maybe_inject_wind_speed_fallback', side_effect=inject), \
				patch.object(design.__neoMetaModel__, 'runForeground', side_effect=solve) as model:
			for _ in range(2):
				design._create_production_factor_series_csv(microgridup.get_immutable_dict(self.data), self.logger, False)
			self.assertEqual(model.call_count, 2)

	def test_weather_run_preserves_island_named_loadshapes(self):
		self.data['MICROGRIDS'] = {'loadshapes': self.data['MICROGRIDS']['mg0']}
		saved = Path('reopt_loadshapes', 'results.json')
		saved.parent.mkdir()
		saved.write_text('{}')
		# The only island holds solar_634_existing, so solar_675_existing lies outside every microgrid and the failed solve stops the run.
		with patch.object(design, '_maybe_inject_wind_speed_fallback'), \
				patch.object(design.__neoMetaModel__, 'runForeground'), \
				self.assertRaises(design.ReoptRunError):
			design._create_production_factor_series_csv(microgridup.get_immutable_dict(self.data), self.logger, True)
		self.assertEqual(saved.read_text(), '{}')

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
