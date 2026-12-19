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


def write_solved_profiles(directory):
	"""Supply normal load from the grid and critical load from a generator during the outage."""
	folder = Path(directory)
	inputs = json.loads((folder / 'allInputData.json').read_text())
	normal = pd.read_csv(folder / 'loadShape.csv', header=None)[0].tolist()
	critical = pd.read_csv(folder / 'criticalLoadShape.csv', header=None)[0].tolist()
	load = dict(load_series_kw=normal, critical_load_series_kw=critical)
	start = int(inputs['outage_start_hour'])
	duration = int(inputs['outageDuration'])
	end = start + duration - 1 if duration else 0
	grid = dict(outage_start_time_step=start, outage_end_time_step=end)
	generator = dict(electric_efficiency_full_load=.322, electric_efficiency_half_load=.322,
		fuel_higher_heating_value_kwh_per_gal=40.7)
	zeros = [0.] * 8760
	dispatch = zeros.copy()
	utility = normal.copy()
	if duration:
		dispatch[start-1:end] = critical[start-1:end]
		utility[start-1:end] = zeros[:duration]
	size = max(max(dispatch), inputs['genExisting'])
	fuel = round(sum(dispatch) / (.322 * 40.7), 2)
	results = dict(status='optimal', Financial={'lcc':42}, ElectricLoad=load,
		ElectricUtility=dict(electric_to_load_series_kw=utility, electric_to_storage_series_kw=zeros),
		Generator=dict(size_kw=size, electric_to_load_series_kw=dispatch, electric_to_grid_series_kw=zeros,
			electric_to_storage_series_kw=zeros, annual_fuel_consumption_gal=fuel))
	outputs = dict(solverStatus1='optimal', totalCost1=42, load1=normal,
		sizeDiesel1=size, powerDiesel1=dispatch, fuelUsedDiesel1=fuel,
		sizePVExisting1=inputs['solarExisting'], sizeDieselExisting1=inputs['genExisting'],
		windExisting1=inputs['windExisting'], batteryKwExisting1=inputs.get('batteryKwExisting', 0),
		batteryKwhExisting1=inputs.get('batteryKwhExisting', 0))
	results['Financial'].update(lcc_bau=40, npv=-2, initial_capital_costs=11,
		initial_capital_costs_after_incentives=9, year_one_om_costs_before_tax=1.2)
	results['ElectricTariff'] = dict(lifecycle_demand_cost_after_tax_bau=10, lifecycle_demand_cost_after_tax=5,
		lifecycle_energy_cost_after_tax_bau=30, lifecycle_energy_cost_after_tax=25)
	outputs.update(totalCostBAU1=40, savings1=-2, initial_capital_costs1=11,
		initial_capital_costs_after_incentives1=9, yearOneOMCostsBeforeTax1=1,
		demandCostBAU1=10, demandCost1=5, energyCostBAU1=30, energyCost1=25)
	if inputs['solarExisting']:
		results['PV'] = dict(size_kw=inputs['solarExisting'], production_factor_series=zeros,
			electric_to_load_series_kw=zeros, electric_to_grid_series_kw=zeros, electric_to_storage_series_kw=zeros)
		outputs.update(sizePV1=inputs['solarExisting'], powerPV1=zeros, powerPVCurtailed1=zeros)
	(folder / 'REoptInputs.json').write_text(json.dumps({'s': {'electric_utility': grid, 'generator': generator}}))
	(folder / 'allOutputData.json').write_text(json.dumps(outputs))
	(folder / 'results.json').write_text(json.dumps(results))
	(folder / 'cleanMicrogridDesign.html').write_text('<html></html>')


class ReoptCacheTests(unittest.TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(folder.name)
		example = Path(microgridup.PROJ_DIR) / 'lehigh4mgs'
		self.data = json.loads((example / 'allInputData.json').read_text())
		self.logger = logging.getLogger(__name__)
		shutil.copy(example / 'circuit.dss', 'circuit.dss')
		# Keep exercising uploads that include the original hour column.
		shutil.copy(example / 'loads_original.csv', 'loads.csv')
		self.folder = Path('reopt_mg0')
		report = patch.object(design, '_microgrid_design_output')
		report.start()
		self.addCleanup(report.stop)
		solve = patch.object(design.__neoMetaModel__, 'runForeground', side_effect=write_solved_profiles)
		self.solver = solve.start()
		self.addCleanup(solve.stop)

	def run_island(self, invalidate=False):
		design._run(microgridup.get_immutable_dict(self.data), 'mg0', self.logger, invalidate)

	@patch('time.sleep')
	def test_solar_timeouts_retry_only_the_failed_solve(self, sleep):
		services = iter(['PVWatts', 'Solar Dataset Query API', None])
		def solve(directory):
			service = next(services)
			if service is None:
				return write_solved_profiles(directory)
			Path(directory, 'stderr.txt').write_text(
				f'┌ REopt | Error: Error occurred when calling {service}: HTTP.Exceptions.TimeoutError(10)\n'
				'ERROR: LoadError: nothing\nStacktrace:\n')

		self.solver.side_effect = solve
		self.run_island()
		self.run_island()  # The successful result still passes cache validation.
		self.assertEqual([c.args for c in self.solver.call_args_list], [('reopt_mg0',)] * 3)
		self.assertEqual(sleep.call_count, 2)

	@patch('time.sleep')
	def test_second_solar_lookup_can_fail_inside_results(self, sleep):
		# REopt catches failures during the second input construction. OMF then
		# reports a missing cost field instead of the original HTTP error.
		def solve(directory):
			if self.solver.call_count == 2:
				return write_solved_profiles(directory)
			error = 'Error occurred when calling Solar Dataset Query API: HTTP.Exceptions.TimeoutError(10)'
			Path(directory, 'results.json').write_text(json.dumps({
				'status': 'error', 'Messages': {'errors': [['core_utils.jl_453', [error]]]}}))
			Path(directory, 'stderr.txt').write_text("KeyError: 'ElectricTariff'")

		self.solver.side_effect = solve
		self.run_island()
		self.assertEqual(self.solver.call_count, 2)
		sleep.assert_called_once_with(2)

	@patch('time.sleep')
	def test_wind_processing_failure_retries_without_changing_resource(self, sleep):
		def solve(directory):
			if self.solver.call_count == 2:
				return write_solved_profiles(directory)
			Path(directory, 'stderr.txt').write_text(
				'Error occurred when calling Wind Toolkit: HTTP.Exceptions.StatusError(400, "GET",\n'
				'│ {"status":400,"errors":["Data processing failure."]}\nERROR: LoadError: nothing')

		self.solver.side_effect = solve
		self.run_island()
		self.assertEqual(self.solver.call_count, 2)
		sleep.assert_called_once_with(2)

	@patch('time.sleep')
	def test_persistent_timeout_names_the_service_and_stops(self, sleep):
		def timeout(directory):
			Path(directory, 'stderr.txt').write_text(
				'Error occurred when calling PVWatts: HTTP.Exceptions.TimeoutError(10)\nERROR: LoadError: nothing')

		self.solver.side_effect = timeout
		with self.assertRaisesRegex(design.ReoptRunError, 'PVWatts.*timed out'):
			self.run_island()
		self.assertEqual(self.solver.call_count, 3)
		self.assertEqual(sleep.call_count, 2)

	def test_solver_or_input_errors_are_not_retried(self):
		for message, result in [('ERROR: infeasible', False),
			('Error occurred when calling PVWatts: invalid location', False),
			('Error occurred when calling Wind Toolkit: HTTP.Exceptions.StatusError(400, "invalid location")', False),
			('Error occurred when calling PVWatts: HTTP.Exceptions.TimeoutError(10)', True)]:
			with self.subTest(message=message):
				def fail(directory):
					Path(directory, 'stderr.txt').write_text(message)
					if result:
						Path(directory, 'results.json').write_text('{"status":"error"}')
				self.solver.reset_mock()
				self.solver.side_effect = fail
				with self.assertRaises(design.ReoptRunError):
					self.run_island()
				self.solver.assert_called_once()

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
		# The synthetic generator supplies the whole feeder without renewables or storage.
		self.data["REOPT_INPUTS"]["fuelAvailable"] = 12000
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

	def test_time_limit_requires_a_usable_dispatch(self):
		self.run_island()
		folder = self.folder
		inputs = json.loads((folder / 'allInputData.json').read_text())
		results = json.loads((folder / 'results.json').read_text())
		outputs = json.loads((folder / 'allOutputData.json').read_text())
		results['status'] = outputs['solverStatus1'] = 'timed-out'
		start = inputs['outage_start_hour'] - 1
		grid = results['ElectricUtility']['electric_to_load_series_kw']
		dispatch = results['Generator']['electric_to_load_series_kw']
		results['ElectricStorage'] = dict(size_kw=0, size_kwh=0, storage_to_load_series_kw=[])
		(folder / 'allOutputData.json').write_text(json.dumps(outputs))
		path = folder / 'results.json'
		path.write_text(json.dumps(results))
		design._raise_for_failed_reopt_run(str(folder))
		self.run_island()
		self.solver.assert_called_once()
		for obj, field, value in (
			(dispatch, start, 0), (grid, start, 1), (grid, 0, float('nan')),
			(results['Financial'], 'lcc', 0), (results['Generator'], 'size_kw', 0),
			(results['Generator'], 'annual_fuel_consumption_gal', float(inputs['fuelAvailable']) + 1),
			(results['Generator'], 'electric_to_load_series_kw', []), (results, 'status', 'error')
		):
			with self.subTest(field=field, value=value):
				old = obj[field]
				obj[field] = value
				path.write_text(json.dumps(results))
				self.assertFalse(design._reopt_cache_matches(folder, inputs))
				with self.assertRaises(design.ReoptRunError):
					design._raise_for_failed_reopt_run(str(folder))
				obj[field] = old

	def test_stale_and_missing_financials_are_not_usable_results(self):
		self.run_island()
		folder = self.folder
		inputs = json.loads((folder / 'allInputData.json').read_text())
		output_path = folder / 'allOutputData.json'
		report = json.loads(output_path.read_text())
		self.assertTrue(design._reopt_cache_matches(folder, inputs))
		# The baseline has a valid negative NPV. A plausible LCC by itself
		# cannot establish the matching baseline, savings or equipment budget.
		missing = dict(report)
		del missing['initial_capital_costs1']
		for invalid in (missing, dict(report, savings1=[-2]), dict(report, savings1=9999998), dict(report, totalCostBAU1=0),
				dict(report, energyCost1=float('nan')), dict(report, initial_capital_costs_after_incentives1=100)):
			output_path.write_text(json.dumps(invalid))
			self.assertFalse(design._reopt_cache_matches(folder, inputs))
			with self.assertRaises(design.ReoptRunError):
				design._raise_for_failed_reopt_run(str(folder))
		path = folder / 'results.json'
		results = json.loads(path.read_text())
		results['Financial']['npv'] = report['savings1'] = 9999998
		path.write_text(json.dumps(results))
		output_path.write_text(json.dumps(report))
		with self.assertRaisesRegex(design.ReoptRunError, 'Net present value'):
			design._raise_for_failed_reopt_run(str(folder))

	def test_mismatched_outage_invalidates_cache(self):
		self.run_island()
		path = self.folder / 'REoptInputs.json'
		scenario = json.loads(path.read_text())
		scenario['s']['electric_utility']['outage_end_time_step'] -= 1
		path.write_text(json.dumps(scenario))
		self.run_island()
		self.assertEqual(self.solver.call_count, 2)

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
		# The synthetic generator supplies the whole feeder without renewables or storage.
		self.data["REOPT_INPUTS"]["fuelAvailable"] = 12000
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
