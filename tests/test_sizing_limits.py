"""Exercise REopt equipment limits and the boundary between grid and outage operation."""
from datetime import datetime, timedelta
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import microgridup_design as design
import microgridup_study as study
from tests.test_reopt_cache import write_solved_profiles


class SizingLimitTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		self.folder = Path('reopt_east')
		self.folder.mkdir()
		self.inputs = dict(outage_start_hour=8758, outageDuration=3, minGenLoading=.3,
			dieselOnlyRunsDuringOutage=True, fuelAvailable=10, genExisting=2, dieselMin=0, dieselMax=8,
			solarExisting=0, solarMin=0, solarMax=0, windExisting=0, windMin=0, windMax=0,
			batteryKwExisting=0, batteryKwhExisting=0, batteryPowerMin=0, batteryPowerMax=0,
			batteryCapacityMin=0, batteryCapacityMax=0, loadShape='10\n' * 8760,
			criticalLoadShape='10\n' * 8758 + '0\n1\n')
		for key in ('loadShape', 'criticalLoadShape'):
			(self.folder / (key + '.csv')).write_text(self.inputs[key])
		self.save('allInputData', self.inputs)
		write_solved_profiles(self.folder)
		self.results = json.loads((self.folder / 'results.json').read_text())
		self.outputs = json.loads((self.folder / 'allOutputData.json').read_text())

	def save(self, name, data):
		(self.folder / (name + '.json')).write_text(json.dumps(data))

	def verify(self, status='optimal', error=None):
		self.results['status'] = self.outputs['solverStatus1'] = status
		self.save('results', self.results)
		self.save('allOutputData', self.outputs)
		self.save('allInputData', self.inputs)
		self.assertEqual(design._reopt_cache_matches(self.folder, self.inputs), error is None)
		if error:
			with self.assertRaisesRegex(design.ReoptRunError, error):
				design._raise_for_failed_reopt_run(str(self.folder))
		else:
			design._raise_for_failed_reopt_run(str(self.folder))

	def test_quick_solve_marks_report_and_keeps_feasibility_checks(self):
		self.inputs['solverTolerance'] = 0.15
		self.outputs.update(powerGenerationData1='[]', solarData1='[]', windData1='[]', dieselData1='[]')
		self.verify()
		self.assertFalse(design._reopt_cache_matches(self.folder, dict(self.inputs, solverTolerance='0.05')))
		self.assertFalse(design._prepare_reopt_run(None, str(self.folder), self.inputs, False, logging.getLogger(__name__)))
		self.assertIn('Quick solve (15% gap target)', (self.folder / 'cleanMicrogridDesign.html').read_text())
		self.results['ElectricUtility']['electric_to_load_series_kw'][-1] = 1
		self.verify(error='Grid imports')

	def test_verified_early_stop_keeps_dispatch_and_warns_in_report_and_cache(self):
		self.results.update(primal_status='FEASIBLE_POINT', termination_status='SOLUTION_LIMIT', relative_gap=.125,
			status_bau='optimal', primal_status_bau='FEASIBLE_POINT', termination_status_bau='OPTIMAL')
		self.outputs.update(powerGenerationData1='[]', solarData1='[]', windData1='[]', dieselData1='[]')
		self.verify('suboptimal')
		self.assertFalse(design._prepare_reopt_run(None, str(self.folder), self.inputs, False, logging.getLogger(__name__)))
		for path in (self.folder / 'cleanMicrogridDesign.html', Path('user_warnings.txt')):
			text = path.read_text()
			self.assertIn('east reached the REopt solution limit', text)
			self.assertIn('feasible solution (relative gap 12.50%)', text)
			self.assertNotIn('existing-system baseline', text)
		self.results['ElectricUtility']['electric_to_load_series_kw'][-1] = 1
		self.verify('suboptimal', 'Grid imports')

	def test_status_alone_cannot_license_an_incomplete_or_invalid_solution(self):
		self.verify('suboptimal', 'No verified feasible')
		complete = dict(primal_status='FEASIBLE_POINT', termination_status='ITERATION_LIMIT',
			status_bau='optimal', primal_status_bau='FEASIBLE_POINT', termination_status_bau='OPTIMAL')
		for changes in (dict(termination_status='NUMERICAL_ERROR'), dict(primal_status='NO_SOLUTION'),
				dict(termination_status='OPTIMAL'), dict(primal_status_bau='NEARLY_FEASIBLE_POINT'),
				dict(status_bau='error'), dict(status_bau=None)):
			with self.subTest(changes=changes):
				self.results.update(complete | changes)
				self.verify('suboptimal', 'No verified feasible')
		self.results.update(complete, Messages={'errors': ['solver failure']})
		self.verify('suboptimal', 'No consistent solution')

	def test_baseline_only_timeout_qualifies_savings(self):
		self.results.update(primal_status='FEASIBLE_POINT', termination_status='OPTIMAL',
			status_bau='timed-out', primal_status_bau='FEASIBLE_POINT', termination_status_bau='TIME_LIMIT')
		self.verify()
		warnings = study.solver_warnings('east', self.results)
		self.assertEqual(len(warnings), 1)
		self.assertIn('existing-system baseline reached the REopt time limit', warnings[0])
		self.assertIn('Estimated savings may change', warnings[0])
		self.results['primal_status_bau'] = 'NO_SOLUTION'
		self.verify('optimal', 'No verified feasible REopt existing-system baseline')

	def test_optimal_status_cannot_hide_grid_supply_during_an_outage(self):
		self.verify()
		self.results['ElectricUtility']['electric_to_load_series_kw'][-1] = 1
		self.verify(error='Grid imports')

	def test_generator_limit_applies_to_new_power(self):
		self.verify('timed-out')  # 2 kW existing plus 8 kW new.
		self.inputs['dieselMax'] = 7
		self.verify('timed-out', 'outside the requested range')

	def test_pv_additions_wind_ceiling_and_total_storage_limits(self):
		self.inputs.update(solarExisting=5, solarMin=2, solarMax=3, windExisting=4, windMax=2,
			batteryPowerMax=8, batteryCapacityMax=12)
		self.results.update(PV=dict(size_kw=7), Wind=dict(size_kw=6), ElectricStorage=dict(size_kw=8, size_kwh=12))
		design._validate_sizes(self.inputs, self.results)
		for tech, key, value in (('PV', 'size_kw', 6), ('Wind', 'size_kw', 7),
				('ElectricStorage', 'size_kw', 9), ('ElectricStorage', 'size_kwh', 13)):
			with self.subTest(technology=tech, field=key), self.assertRaisesRegex(ValueError, tech):
				design._validate_sizes(self.inputs, dict(self.results, **{tech: {**self.results[tech], key: value}}))

	def test_fuel_must_match_report_and_dispatch(self):
		self.outputs['fuelUsedDiesel1'] = 0
		self.verify('timed-out', 'fuel use does not match')
		self.results['Generator']['annual_fuel_consumption_gal'] = 0
		self.verify('timed-out', 'fuel use is inconsistent')

	def test_no_reported_battery_capacity_with_storage_disabled(self):
		self.outputs['capacityBattery1'] = 100
		self.verify(error='Battery capacity does not match')

	def test_grid_connected_generation_respects_operating_rules(self):
		self.results['Generator']['electric_to_load_series_kw'][0] = self.outputs['powerDiesel1'][0] = 1
		self.results['ElectricUtility']['electric_to_load_series_kw'][0] -= 1
		self.results['Generator']['annual_fuel_consumption_gal'] = self.outputs['fuelUsedDiesel1'] = .92
		self.verify(error='Outage-only generator')
		self.inputs['dieselOnlyRunsDuringOutage'] = False
		self.verify(error='below minimum loading')
		self.inputs['minGenLoading'] = .1
		self.verify()

	def test_low_outage_loading_warns_on_last_hour_without_counting_stopped_hours(self):
		self.outputs.update(powerGenerationData1='[]', solarData1='[]', windData1='[]', dieselData1='[]')
		self.verify('timed-out')
		design._microgrid_design_output(str(self.folder), logging.getLogger(__name__))
		for path in (self.folder / 'cleanMicrogridDesign.html', Path('user_warnings.txt')):
			text = path.read_text()
			self.assertIn('east reached the REopt time limit', text)
			self.assertIn('30% minimum (3.00 kW) in 1 of 3 outage hours, reaching 1.000 kW', text)
		self.inputs['minGenLoading'] = 0
		self.assertIsNone(design._generator_loading_warning(self.inputs, self.outputs))

	def test_outage_markers_match_warning_and_use_each_plots_calendar(self):
		# A stopped hour and the first hour at full load must not be marked.
		def stack(x):
			return json.dumps([{'x': x, 'y': self.outputs['powerDiesel1'], 'stackgroup': 'one'}])
		hours = list(range(8760))
		dates = [(datetime(2017, 1, 1) + timedelta(hours=i)).isoformat() for i in hours]
		self.outputs.update(powerGenerationData1=stack(hours), dieselData1=stack(dates), solarData1=stack(hours), windData1='[]')
		self.verify()
		with patch.object(design.go.Figure, 'to_html', autospec=True, return_value='') as render:
			design._microgrid_design_output(str(self.folder), logging.getLogger(__name__), strict=True)
		load, solar, diesel = [call.args[0] for call in render.call_args_list[:3]]
		self.assertEqual(render.call_args_list[2].kwargs['div_id'], 'generator-dispatch')
		self.assertEqual(len(solar.data), 1)
		self.assertFalse(solar.layout.updatemenus)
		for fig, times in ((load, hours), (diesel, dates)):
			self.assertEqual(len(fig.data), 2)
			flag = fig.data[1]
			self.assertEqual(list(flag.x), [times[-1]])
			self.assertEqual(list(flag.customdata[0]), [8760, 1])
			self.assertIsNone(flag.stackgroup)
			self.assertIn('Minimum 3.00 kW', flag.hovertemplate)
			zoom, reset = fig.layout.updatemenus[0].buttons
			self.assertEqual(zoom.args[0]['xaxis.range'], [times[-4], times[-1]])
			self.assertTrue(reset.args[0]['xaxis.autorange'])
		self.assertEqual(load.data[1].yaxis, 'y2')
		self.assertEqual(list(diesel.data[1].y), [1])
		self.assertEqual(diesel.data[0].customdata[-2], '')
		self.assertIn('Hour 8760 · Generator output 1.000 kW', diesel.data[0].customdata[-1])

	def test_mark_only_running_hours_strictly_below_the_outage_minimum(self):
		self.inputs.update(outage_start_hour=1, outageDuration=5)
		self.outputs['powerDiesel1'][:6] = [1.5, 0, .001, 2.99, 3, 1.25]
		loading = design._generator_loading_warning(self.inputs, self.outputs)
		self.assertEqual(loading['indices'], [0])
		self.assertEqual(loading['output'], [1.5])
		partial = design.go.Figure([{'x': [1], 'y': [1.5]}])
		design._mark_low_generation(partial, loading, detail=True)
		self.assertEqual(len(partial.data), 1)
		self.outputs['powerDiesel1'][0] = 3
		self.assertIsNone(design._generator_loading_warning(self.inputs, self.outputs))

	def test_no_phantom_outage_in_economic_benchmark(self):
		self.inputs.update(outage_start_hour=0, outageDuration=0)
		self.verify(error='outage differs')
