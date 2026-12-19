"""Validate outage sizing, coincident control and year-round replay separately."""
import gc
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import microgridup as mgu
from tests import backend_full as examples
from tests import backend_results


class ServiceCoverageTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		self.logger = logging.getLogger(__name__)

	def write_island(self, name, target, hours, profile=None):
		folder = Path('reopt_' + name)
		folder.mkdir()
		(folder / 'allInputData.json').write_text(json.dumps(dict(outageDuration=target, outage_start_hour=1)))
		if profile is None:
			profile = [1.] * 8760
		(folder / 'criticalLoadShape.csv').write_text(''.join(f'{v}\n' for v in profile))
		(folder / 'results.json').write_text(json.dumps(dict(ElectricLoad=dict(critical_load_series_kw=profile))))
		if hours is not None:
			(folder / 'resultsResilience.json').write_text(json.dumps(dict(resilience_by_time_step=hours)))

	def test_joint_pass_requires_same_start_and_respects_different_targets(self):
		self.write_island('a', 48, [47, 48, 48, 48] * 2190)
		self.write_island('b', 24, [24, 23, 24, 24] * 2190)
		rows = mgu._service_screen(['a', 'b'], False, self.logger)
		self.assertEqual([r['count'] for r in rows], [6570, 6570, 4380])
		self.assertEqual(rows[-1]['target'], 'Per island')
		self.assertIn('2,190 of 8,760', Path('user_warnings.txt').read_text())

	def test_one_failed_hour_is_visible_even_when_the_average_exceeds_target(self):
		self.write_island('a', 48, [0] + [500] * 8759)
		self.write_island('b', 48, [48] * 8760)
		self.write_island('mgCentral', 48, [100] * 8760)
		rows = mgu._service_screen(['a', 'b'], True, self.logger)
		self.assertEqual([r['count'] for r in rows], [8759, 8760, 8759, 8760])
		self.assertEqual(rows[0]['minimum'], 0)
		template = Path(mgu.MGU_DIR or '/') / 'templates/template_overview.html'
		page = mgu.j2.Template(template.read_text()).render(service=rows, control_completed=False,
			central_available=True, inputs={}, summary={'Microgrid Name': []})
		self.assertIn('8,759 / 8,760', page)
		self.assertIn('99.99%', page)
		self.assertIn('no completed electrical control simulation', page)

	def test_backend_requires_a_successful_control_run_even_with_a_final_report(self):
		Path('output_final.html').write_text('<iframe src="output_control.html"></iframe>')
		Path('output_control.html').write_text('<h1>Error</h1>Control simulation failed.')
		with self.assertRaisesRegex(AssertionError, 'failed 48-hour control'):
			backend_results.check_project(Path.cwd(), examples._lehigh_four_islands())

	def test_backend_rejects_incorrect_joint_coverage_in_rendered_table(self):
		a = np.arange(8760) != 0
		b = np.arange(8760) != 1
		self.write_island('a', 48, (a * 48).tolist())
		self.write_island('b', 48, (b * 48).tolist())
		rows = mgu._service_screen(['a', 'b'], False, self.logger)
		template = Path(mgu.MGU_DIR or '/') / 'templates/template_overview.html'
		page = mgu.j2.Template(template.read_text()).render(service=rows, control_completed=True,
			inputs={}, summary={'Microgrid Name': []})
		Path('overview.html').write_text(page)
		backend_results.check_coverage(Path.cwd(), {'a': a, 'b': b})
		Path('overview.html').write_text(page.replace('8,758 /', '8,759 /'))
		with self.assertRaisesRegex(AssertionError, 'All islands together'):
			backend_results.check_coverage(Path.cwd(), {'a': a, 'b': b})

	def test_missing_replay_cannot_be_replaced_by_average_or_other_island(self):
		self.write_island('a', 48, [48] * 8760)
		self.write_island('b', 48, None)
		Path('reopt_b/allOutputData.json').write_text('{"avgOutage1":8760}')
		rows = mgu._service_screen(['a', 'b'], False, self.logger)
		self.assertEqual([r['count'] for r in rows], [8760, None, None])
		self.assertIn('unknown', Path('user_warnings.txt').read_text())

	def test_power_screen_counts_all_renewable_channels_and_excludes_outage_diesel_hours(self):
		results = dict(ElectricLoad=dict(critical_load_series_kw=[15, 6, 7, 8]),
			Generator=dict(size_kw=4, electric_to_load_series_kw=[2, 3, 0, 0],
				electric_to_storage_series_kw=[1, 0, 0, 1], annual_fuel_consumption_gal=1.5),
			ElectricStorage=dict(size_kw=2), Wind=dict(electric_to_load_series_kw=[1, 0, 0, 0]),
			PV=dict(electric_to_load_series_kw=[1, 0, 0, 0], electric_to_storage_series_kw=[1, 0, 0, 0],
				electric_to_grid_series_kw=[1, 0, 0, 0], electric_curtailed_series_kw=[1, 0, 0, 0]))
		self.assertEqual(mgu._dispatch_screen(results, 1, 2), dict(gap=4., grid_hours=2, gallons=1.5))
		self.assertEqual(mgu._dispatch_screen(results, 0, 4)['grid_hours'], 0)

	def test_control_uses_combined_peak_and_longest_requested_duration(self):
		self.write_island('a', 1, None, [10, 0, 9, 0, 0])
		self.write_island('b', 3, None, [0, 0, 9, 0, 11])
		for order in (['a', 'b'], ['b', 'a']):
			self.assertEqual(mgu._control_window(order), (1, 3))
		self.assertEqual(mgu._control_window(['b']), (2, 3))

	def test_lehigh_uses_same_mission_and_explicitly_sheds_unassigned_residences(self):
		with patch.object(examples, '_run_case') as run:
			examples.test_1mg()
		central = run.call_args.args[0]
		islands = examples._lehigh_four_islands()
		self.assertEqual(central['CRITICAL_LOADS'], islands['CRITICAL_LOADS'])
		pooled, separate = (project['REOPT_INPUTS'].copy() for project in (central, islands))
		self.assertEqual(pooled.pop('fuelAvailable'), 12000)
		self.assertEqual(separate.pop('fuelAvailable') * len(islands['MICROGRIDS']), 12000)
		self.assertTrue(pooled['dieselOnlyRunsDuringOutage'])
		self.assertEqual(pooled, separate)
		meters = pd.read_csv(central['LOAD_CSV'])
		self.assertCountEqual(central['MICROGRIDS']['mg0']['loads'], list(meters.columns)[1:])
		for name, group in islands['MICROGRIDS'].items():
			critical = [x for x in group['loads'] if x in islands['CRITICAL_LOADS']]
			self.write_island(name, 48, None, meters[critical].sum(axis=1).tolist())
		self.assertEqual(mgu._control_window(sorted(islands['MICROGRIDS'])), (5463, 48))

	def test_misses_export_per_design_preserves_targets_dates_ties_and_previous_report(self):
		self.write_island('a', 48, [48] * 1416 + [0, 0, 47.5] + [48] * 7341)
		self.write_island('b', 24, None)
		self.write_island('mgCentral', 12, [12] * 8759 + [11])
		Path('reopt_a/allInputData.json').write_text('{"year": 2020, "outageDuration": 48, "outage_start_hour": 1}')
		csv = Path('missed_starts.csv')
		saved = Path('old.csv')
		saved.write_text('previous report')
		os.link(saved, csv)
		rows = mgu._service_screen(['a', 'b'], True, self.logger)
		self.assertEqual(saved.read_text(), 'previous report')
		self.assertEqual(rows[0]['worst'], '2020-02-29 00:00 (hour 1,417)')
		self.assertNotIn('worst', rows[1])
		self.assertNotIn('worst', rows[2])  # Joint summary is not a separate simulation.
		self.assertEqual(rows[3]['worst'], 'hour 8,760')
		self.assertEqual(pd.read_csv(csv, keep_default_na=False).values.tolist(), [
			['a', 1417, '2020-02-29 00:00', 48, 0], ['a', 1418, '2020-02-29 01:00', 48, 0],
			['a', 1419, '2020-02-29 02:00', 48, 47.5], ['mgCentral', 8760, '', 12, 11]])
		template = mgu.j2.Template((Path(mgu.MGU_DIR or '/') / 'templates/template_overview.html').read_text())
		page = template.render(service=rows, inputs={}, summary={'Microgrid Name': []})
		self.assertIn('href="missed_starts.csv" download', page)
		self.assertIn('2020-02-29 00:00', page)
		self.assertIn('exceeds generator and battery ratings', page)
		self.write_island('c', 48, [8760] * 8760)
		rows = mgu._service_screen(['c'], False, self.logger)
		page = template.render(service=rows, inputs={}, summary={'Microgrid Name': []})
		self.assertIn('≥8,760', page)
		self.assertNotIn('missed_starts.csv', page)
		self.assertFalse(csv.exists())

	def test_allowance_compares_each_selected_generator_with_its_own_full_year(self):
		for name, kw in [('a', 10), ('b', 20), ('c', 0)]:
			self.write_island(name, 48, [48] * 8760)
			folder = Path('reopt_' + name)
			data = json.loads((folder / 'results.json').read_text())
			data['Generator'] = {'size_kw': kw}
			(folder / 'results.json').write_text(json.dumps(data))
			gen = dict(fuel_avail_gal=10000, electric_efficiency_full_load=.25, fuel_higher_heating_value_kwh_per_gal=40)
			(folder / 'REoptInputs.json').write_text(json.dumps({'s': {'generator': gen}}))
		rows = mgu._service_screen(['a', 'b', 'c'], False, self.logger)
		self.assertEqual([r.get('allowance') for r in rows], [10000, 10000, None, None])
		self.assertIn('rated output in a.', Path('user_warnings.txt').read_text())

	def test_free_equipment_warning_requires_an_explicit_zero_and_a_purchase(self):
		self.write_island('a', 48, [48] * 8760)
		output = dict(sizePV1=100, sizePVExisting1=100, solarCost1=0, sizeWind1=10, windCost1=0, sizeDiesel1=1,
			batteryKwExisting1=10, batteryKwhExisting1=20, powerBattery1=10, capacityBattery1=20,
			batteryPowerCost1=0, batteryCapacityCost1=0)
		Path('reopt_a/allOutputData.json').write_text(json.dumps(output))
		mgu._service_screen(['a'], False, self.logger)
		self.assertIn('Zero unit cost for new equipment in a (Wind).', Path('user_warnings.txt').read_text())

	def test_fuel_reader_preserves_collection_state_even_with_damaged_inputs(self):
		self.addCleanup(gc.enable if gc.isenabled() else gc.disable)
		path = Path('REoptInputs.json')
		gen = dict(fuel_avail_gal=900, electric_efficiency_full_load=.25, fuel_higher_heating_value_kwh_per_gal=40)
		for enabled in (True, False):
			(gc.enable if enabled else gc.disable)()
			for raw, gallons in [(json.dumps({'s': {'generator': gen}}), 900), ('{', 500)]:
				path.write_text(raw)
				self.assertEqual(mgu._fuel_allowance(Path('.'), {'fuelAvailable': 500}, 10), (gallons, False))
				self.assertEqual(gc.isenabled(), enabled)
