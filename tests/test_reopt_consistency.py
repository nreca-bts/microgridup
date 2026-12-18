"""Cross-check the solver inputs, annual totals and individual OMF power channels."""
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

import microgridup_design as design
from tests.test_reopt_cache import write_solved_profiles
from tests.test_solver_dispatch import series


class SolveConsistencyTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.folder = Path(tmp.name)
		self.inputs = dict(outage_start_hour=8759, outageDuration=2, minGenLoading=.3,
			dieselOnlyRunsDuringOutage=True, fuelAvailable=10, genExisting=1, dieselMin=0, dieselMax=8,
			solarExisting=2, solarMin=0, solarMax=0, solarCanExport=True, solarCanCurtail=True,
			windExisting=0, windMin=0, windMax=0, batteryPowerMin=0, batteryPowerMax=0,
			batteryCapacityMin=0, batteryCapacityMax=0, loadShape='6\n' * 8760, criticalLoadShape='4\n' * 8760)
		for key in ('loadShape', 'criticalLoadShape'):
			(self.folder / (key + '.csv')).write_text(self.inputs[key])
		(self.folder / 'allInputData.json').write_text(json.dumps(self.inputs))
		write_solved_profiles(self.folder)
		self.result, self.out, self.model = [json.loads((self.folder / (name + '.json')).read_text())
			for name in ('results', 'allOutputData', 'REoptInputs')]
		self.result['status'] = self.out['solverStatus1'] = 'timed-out'
		# A 2 kW array produces 1.5 kW at hour 1. Serve 1 kW and curtail the remainder.
		self.pv = self.result['PV']
		self.pv.update(production_factor_series=series(.75), electric_to_load_series_kw=series(1),
			electric_curtailed_series_kw=series(.5))
		self.result['ElectricUtility']['electric_to_load_series_kw'][0] -= 1
		self.result['ElectricLoad']['annual_calculated_kwh'] = 6 * 8760
		self.result['Generator']['annual_energy_produced_kwh'] = 8
		self.out.update(powerGridToLoad1=self.result['ElectricUtility']['electric_to_load_series_kw'].copy(),
			powerPV1=series(1.5), powerPVCurtailed1=series(.5), powerDieselToGrid1=series(),
			dieselAnnualEnergyProduced1=8)
		self.model.update(time_steps_without_grid=[8759, 8760], time_steps_with_grid=list(range(1, 8759)),
			techs={'all': ['PV', 'Generator']}, production_factor=[[.75, 1]] + [[0, 1]] * 8759)
		self.scenario = self.model['s']
		self.scenario['electric_load'] = dict(loads_kw=[6] * 8760, critical_loads_kw=[4] * 8760)
		self.scenario['generator'].update(existing_kw=1, min_kw=0, max_kw=8, fuel_avail_gal=10,
			min_turn_down_fraction=.3, only_runs_during_grid_outage=True)

	def verify(self, error=None):
		for name, data in [('allInputData', self.inputs), ('REoptInputs', self.model),
				('allOutputData', self.out), ('results', self.result)]:
			(self.folder / (name + '.json')).write_text(json.dumps(data))
		self.assertEqual(design._reopt_cache_matches(self.folder, self.inputs), error is None)
		if error:
			with self.assertRaisesRegex(design.ReoptRunError, error):
				design._raise_for_failed_reopt_run(str(self.folder))
		else:
			design._raise_for_failed_reopt_run(str(self.folder))

	def test_time_limited_survival_profiles_must_describe_the_same_start_hours(self):
		self.out.update(resilience1=[0, 3, 4] * 2920, avgOutage1=2.33, minOutage1=0, maxOutage1=4)
		self.verify()
		path = self.folder / 'resultsResilience.json'
		path.write_text(json.dumps({'resilience_by_time_step': self.out['resilience1']}))
		self.verify()
		# Same extrema and average but different outage coverage.
		path.write_text(json.dumps({'resilience_by_time_step': [4, 3, 0] * 2920}))
		self.verify('survival')

	def test_stale_survival_statistics_do_not_reach_the_overview(self):
		self.out.update(resilience1=[0, 3, 4] * 2920, avgOutage1=2.33, minOutage1=0, maxOutage1=4)
		for key in ('minOutage1', 'maxOutage1', 'avgOutage1'):
			with self.subTest(key=key):
				self.out[key] += 1
				self.verify('survival')
				self.out[key] -= 1

	def test_mixed_scenario_load_and_outage(self):
		self.verify()
		for name in ('loads_kw', 'critical_loads_kw'):
			with self.subTest(name=name):
				self.scenario['electric_load'][name][-1] += 1
				self.verify('load profile')
				self.scenario['electric_load'][name][-1] -= 1
		self.model['time_steps_without_grid'] = [8758, 8759]
		self.verify('outage')

	def test_parser_cannot_ignore_malformed_trailing_load_data(self):
		self.inputs['loadShape'] += 'bad trailing row\n'
		(self.folder / 'loadShape.csv').write_text(self.inputs['loadShape'])
		self.verify('load profile')

	def test_fractional_outage_does_not_round_down(self):
		self.inputs['outageDuration'] = 2.5
		self.verify('outage')

	def test_existing_equipment_cannot_be_reclassified_as_new(self):
		# The feeder installs the difference between total and existing kW.
		self.out.update(sizePVExisting1=2, sizeDieselExisting1=1)
		self.verify()
		for key in ('sizePVExisting1', 'sizeDieselExisting1', 'windExisting1', 'batteryKwExisting1', 'batteryKwhExisting1'):
			with self.subTest(key=key):
				old = self.out.pop(key, 0)
				self.out[key] = 0 if old else 20
				self.verify(key)
				self.out[key] = old
		del self.out['sizePVExisting1']
		self.verify('sizePVExisting1')

	def test_numeric_strings_cannot_reach_feeder_arithmetic(self):
		for key in ('sizePV1', 'sizePVExisting1', 'sizeDiesel1'):
			with self.subTest(key=key):
				old, self.out[key] = self.out[key], str(self.out[key])
				self.verify(key)
				self.out[key] = old

	def test_reported_price_and_horizon_match_this_project(self):
		self.inputs.update(solarCost=1300.25, analysisYears=20)
		self.out.update(solarCost1=1300.25, analysisYears1=20)
		self.verify()
		self.out['solarCost1'] = 10
		self.verify('solarCost1')
		self.out.update(solarCost1=1300.25, analysisYears1=25)
		self.verify('analysisYears1')

	def test_renewable_settings_must_match_even_if_installed_kw_fits(self):
		self.inputs.update(windExisting=7, windMax=3)
		pv = dict(min_kw=0, max_kw=0, existing_kw=2, can_curtail=True)
		self.scenario.update(pvs=[pv], wind=dict(min_kw=0, max_kw=10))
		self.out['windExisting1'] = 7
		self.verify()
		for key, value in [('existing_kw', 0), ('max_kw', 250), ('can_curtail', False)]:
			with self.subTest(key=key):
				old, pv[key] = pv[key], value
				self.verify('PV')
				pv[key] = old
		self.scenario['wind']['max_kw'] = 3
		self.verify('Wind')

	def test_flat_tariff_must_match_the_solver_even_without_a_saved_request(self):
		self.inputs.update(energyCost=.12, demandCost=20, wholesaleCost=.034)
		tariff = self.scenario['electric_tariff'] = dict(energy_rates=[[.12] * 8760],
			monthly_demand_rates=[[20] * 12], export_rates={'WHL': [-.034] * 8760})
		self.verify()
		for key, series in (('energyCost', tariff['energy_rates'][0]),
				('demandCost', tariff['monthly_demand_rates'][0]), ('wholesaleCost', tariff['export_rates']['WHL'])):
			with self.subTest(key=key):
				series[-1] *= 2
				self.verify(key)
				series[-1] /= 2

	def test_solver_cannot_supply_partial_flat_rate_calendars(self):
		self.inputs.update(energyCost=.12, demandCost=20, wholesaleCost=.034)
		for field, data in [('energyCost', dict(energy_rates=[[.12] * 8759])),
				('demandCost', dict(monthly_demand_rates=[])),
				('wholesaleCost', dict(export_rates={'WHL': [-.034] * 24}))]:
			with self.subTest(field=field):
				self.scenario['electric_tariff'] = data
				self.verify(field)

	def test_submitted_tariff_uses_the_active_price_schedule(self):
		self.inputs.update(energyCost=.12, demandCost=20, wholesaleCost=.034)
		path = self.folder / 'Scenario_test_POST.json'
		rate = dict(energyratestructure=[[{'rate': .41}]], energyweekdayschedule=[[0] * 24] * 12,
			energyweekendschedule=[[0] * 24] * 12)
		self.inputs['urdbResponse'] = json.dumps(rate, indent=2)
		self.scenario['electric_tariff'] = dict(energy_rates=[[.41] * 8760])
		path.write_text(json.dumps({'ElectricTariff': dict(wholesale_rate=.034, urdb_response=rate)}))
		self.verify()
		self.inputs['wholesaleCost'] = .01
		self.verify('tariff')
		self.inputs['wholesaleCost'] = .034
		rate['energyratestructure'][0][0]['rate'] = .19
		self.inputs['urdbResponse'] = json.dumps(rate)
		self.verify('tariff')
		del self.inputs['urdbResponse']
		self.verify('tariff')

	def test_pv_price_checked_before_any_solver_cost_curve_conversion(self):
		self.inputs.update(solarCost=1300, energyCost=.12, demandCost=20, wholesaleCost=0)
		self.scenario['pvs'] = [dict(installed_cost_per_kw=[1600, 1200], tech_sizes_for_cost_curve=[1, 100])]
		tariff = dict(wholesale_rate=0, blended_annual_energy_rate=.12, blended_annual_demand_rate=20)
		path = self.folder / 'Scenario_test_POST.json'
		for price in (1300, 900):
			path.write_text(json.dumps({'ElectricTariff': tariff, 'PV': dict(installed_cost_per_kw=price)}))
			self.verify(None if price == 1300 else 'solarCost')

	def test_same_size_and_cost_report_cannot_hide_different_pv_prices_or_depreciation(self):
		self.inputs.update(solarCost=1200, solarMacrsOptionYears=5, windMacrsOptionYears=5,
			batteryMacrsOptionYears=5, dieselMacrsOptionYears=5)
		pv = dict(installed_cost_per_kw=1200, macrs_option_years=5)
		battery = dict(macrs_option_years=5)
		self.scenario.update(pvs=[pv], wind=dict(macrs_option_years=5),
			storage={'attr': {'ElectricStorage': battery}})
		self.scenario['generator']['macrs_option_years'] = 5
		self.verify()
		pv['installed_cost_per_kw'] = 900
		self.verify('solarCost')
		pv['installed_cost_per_kw'] = 1200
		for label, settings in [('PV', pv), ('Wind', self.scenario['wind']),
				('Generator', self.scenario['generator']), ('Battery', battery)]:
			with self.subTest(label=label):
				settings['macrs_option_years'] = 7
				self.verify(label + ' macrs_option_years')
				settings['macrs_option_years'] = 5

	def test_cannot_reuse_another_projects_cost_assumptions(self):
		self.inputs.update(analysisYears=25, discountRate=.08, dieselFuelCostGal=3,
			batteryPowerCost=900, batteryCapacityCostReplace=125)
		financial = self.scenario['financial'] = dict(analysis_years=25, offtaker_discount_rate_fraction=.08)
		storage = dict(installed_cost_per_kw=900, replace_cost_per_kwh=125)
		self.scenario['storage'] = {'attr': {'ElectricStorage': storage}}
		self.scenario['generator']['fuel_cost_per_gallon'] = 3
		self.verify()
		for group, key in ((financial, 'analysis_years'), (financial, 'offtaker_discount_rate_fraction'),
				(self.scenario['generator'], 'fuel_cost_per_gallon'), (storage, 'installed_cost_per_kw'),
				(storage, 'replace_cost_per_kwh')):
			with self.subTest(key=key):
				group[key] *= 2
				self.verify(key)
				group[key] /= 2

	def test_mismatched_generator_overrides_even_if_size_is_in_range(self):
		gen = self.scenario['generator']
		for key, value in [('max_kw', 80), ('fuel_avail_gal', 100), ('only_runs_during_grid_outage', False)]:
			with self.subTest(key=key):
				old, gen[key] = gen[key], value
				self.verify('Generator')
				gen[key] = old

	def test_solver_clock_and_storage_overrides(self):
		self.model['hours_per_time_step'] = .5
		self.verify('hourly')
		self.model['hours_per_time_step'] = 1
		self.inputs['year'] = 2017
		self.scenario['electric_load']['year'] = 2019
		self.verify('year')
		self.scenario['electric_load']['year'] = 2017
		self.scenario['storage'] = {'attr': {'ElectricStorage': {'max_kw': 5}}}
		self.verify('Battery')

	def test_generator_cannot_sell_to_grid_when_disabled(self):
		self.inputs['dieselOnlyRunsDuringOutage'] = False
		self.scenario['generator'].update(only_runs_during_grid_outage=False, sells_energy_back_to_grid=False)
		gen = self.result['Generator']
		gen['electric_to_grid_series_kw'][0] = self.out['powerDieselToGrid1'][0] = self.out['powerDiesel1'][0] = 2
		gen['annual_energy_produced_kwh'] = self.out['dieselAnnualEnergyProduced1'] = 10
		gen['annual_fuel_consumption_gal'] = self.out['fuelUsedDiesel1'] = .76
		self.verify('export')
		self.scenario['generator']['sells_energy_back_to_grid'] = True
		self.verify()

	def test_per_destination_report_flows_during_outage(self):
		for key in ('powerGridToLoad1', 'powerDieselToGrid1'):
			with self.subTest(key=key):
				self.out[key][-1] = 25
				self.verify(key)
				self.out[key][-1] = 0

	def test_annual_totals_must_agree_with_hourly_data(self):
		self.result['ElectricLoad']['annual_calculated_kwh'] += 1000
		self.verify('annual')
		self.result['ElectricLoad']['annual_calculated_kwh'] -= 1000
		self.result['Generator']['annual_energy_produced_kwh'] = self.out['dieselAnnualEnergyProduced1'] = 1000
		self.verify('annual')

	def test_inflated_resource_or_hidden_generation(self):
		self.pv['production_factor_series'][0] = 1
		self.verify('production factor')
		self.pv['production_factor_series'][0] = .75
		# Gross output exceeds the available resource even though net dispatch is unchanged.
		self.pv['electric_curtailed_series_kw'][0] = self.out['powerPVCurtailed1'][0] = 1.5
		self.out['powerPV1'][0] = 2.5
		self.verify('available power')

	def test_pv_curtailment_cannot_move_between_hours_with_the_same_annual_total(self):
		# At a 90% levelization factor both hours produce 1.35 kW.
		self.model['techs']['no_turndown'] = ['PV']
		self.model['levelization_factor'] = {'PV': .9}
		self.model['production_factor'][1] = [.75, 1]
		self.pv['production_factor_series'][1] = .75
		for shift in (0, .1):
			self.pv['electric_curtailed_series_kw'] = self.out['powerPVCurtailed1'] = series(.35 - shift, 1.35 + shift)
			self.out['powerPV1'] = series(1.35 - shift, 1.35 + shift)
			self.verify('PV production' if shift else None)

	def test_wind_production_includes_curtailment_and_allows_rounded_capacity(self):
		self.model['techs'].update(no_turndown=['Wind'], all=['PV', 'Generator', 'Wind'])
		self.model['production_factor'] = [[.75, 1, 1]] + [[0, 1, 0]] * 8759
		self.inputs['windMax'] = 3
		self.result['Wind'] = dict(size_kw=2, production_factor_series=series(1), electric_to_load_series_kw=series(),
			electric_to_storage_series_kw=series(), electric_to_grid_series_kw=series(), electric_curtailed_series_kw=series(1.996))
		self.out.update(powerWind1=series(1.996), powerWindCurtailed1=series(1.996), sizeWind1=2)
		self.verify()
		self.result['Wind']['electric_curtailed_series_kw'][0] = self.out['powerWind1'][0] = self.out['powerWindCurtailed1'][0] = 0
		self.verify('Wind production')

	def test_grid_sales_require_an_export_path_and_respect_the_solver_meter_setting(self):
		self.pv['electric_curtailed_series_kw'][0] = self.out['powerPVCurtailed1'][0] = 0
		self.pv['electric_to_grid_series_kw'][0] = .5
		self.model['export_bins_by_tech'] = {'PV': ['WHL'], 'Generator': []}
		utility = self.scenario['electric_utility']
		# The solver normally permits simultaneous grid purchases and exports.
		self.verify()
		utility['allow_simultaneous_export_import'] = False
		self.verify('simultaneous')
		utility['allow_simultaneous_export_import'] = True
		self.verify()
		self.model['export_bins_by_tech']['PV'] = []
		self.verify('export path')

	def test_annual_exports_use_the_rounded_hourly_exports(self):
		# REopt rounds this total to whole kWh.
		self.pv['electric_curtailed_series_kw'][0] = self.out['powerPVCurtailed1'][0] = .001
		self.pv['electric_to_grid_series_kw'][0] = .499
		self.pv['annual_energy_exported_kwh'] = 0
		self.verify()
		self.pv['annual_energy_exported_kwh'] = 250
		self.verify('annual exports')

	def test_enforce_curtailment_and_export_overrides(self):
		self.inputs['solarCanCurtail'] = False
		self.verify('curtail')
		self.inputs['solarCanExport'] = False
		self.pv['electric_curtailed_series_kw'][0] = self.out['powerPVCurtailed1'][0] = 0
		self.pv['electric_to_grid_series_kw'][0] = .5
		self.verify('export')

	def test_opposing_battery_flows_cannot_cancel_a_report_error(self):
		inputs = dict(outage_start_hour=2, outageDuration=1, batterySocMinFraction=.2)
		scenario = {'storage': {'attr': {'ElectricStorage': dict(soc_init_fraction=.5,
			charge_efficiency=.9, grid_charge_efficiency=.8, discharge_efficiency=.9)}}}
		battery = dict(size_kw=5, size_kwh=10, storage_to_load_series_kw=series(0, 3.6),
			soc_series_fraction=[.9] + [.5] * 8759)
		grid = dict(electric_to_load_series_kw=series(2), electric_to_storage_series_kw=series(5))
		output = dict(powerBattery1=5, capacityBattery1=10, chargeLevelBattery1=battery['soc_series_fraction'].copy(),
			powerBatteryToLoad1=series(0, 3.6), powerGridToBattery1=series(5))
		def validate():
			design._validate_dispatch(inputs, dict(ElectricStorage=battery, ElectricUtility=grid),
				output, scenario, np.array(series(2, 10)), np.array(series(1, 3.6)))
		validate()
		attr = scenario['storage']['attr']['ElectricStorage']
		attr['can_grid_charge'] = False
		with self.assertRaisesRegex(ValueError, 'grid charging'):
			validate()
		attr['can_grid_charge'] = True
		output['powerPVToBattery1'] = output.pop('powerGridToBattery1')
		with self.assertRaisesRegex(ValueError, 'report'):
			validate()
		output['powerGridToBattery1'] = output.pop('powerPVToBattery1')
		output['chargeLevelBattery1'][1] = .8
		with self.assertRaisesRegex(ValueError, 'chargeLevelBattery1'):
			validate()
		output['chargeLevelBattery1'][1] = .5
		output['powerGridToBattery1'][1] += 4
		output['powerBatteryToLoad1'][1] += 4
		with self.assertRaisesRegex(ValueError, 'report'):
			validate()
