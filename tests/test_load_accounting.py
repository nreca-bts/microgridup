"""Regression tests for the distinction between island and portfolio quantities."""
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

import microgridup as mgu
import microgridup_design as design
import microgridup_hosting_cap as hosting


EXAMPLE = Path(__file__).resolve().parents[1] / 'data' / 'projects' / 'lehigh4mgs'


class LoadAccountingTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		self.logger = logging.getLogger(__name__)
		self.data = mgu.get_immutable_dict({
			'MICROGRIDS': {'mg_a': {'loads': ['a', 'Lights']}, 'mg_b': {'loads': ['B']}},
			'CRITICAL_LOADS': ['A', 'b'],
		})

	def prepare(self, names):
		# Stagger the two peaks and leave a large meter outside all islands.
		pd.DataFrame({'hour': range(24), 'A': [3, 1] * 12, 'lights': 1,
			'b': [2, 5] * 12, 'outside': 1000}).to_csv('loads.csv', index=False)
		for name in names:
			folder = Path('reopt_' + name)
			folder.mkdir()
			(folder / 'allInputData.json').write_text('{}')
			design._set_allinputdata_load_shape_parameters(self.data, name, str(folder), self.logger)
		reports = pd.read_csv(EXAMPLE / 'ultimate_rep_circuit_plus_mg0.dss.csv')
		rows = pd.concat([reports] * len(names), ignore_index=True)
		rows['Microgrid Name'] = names
		rows['Net Present Value ($)'] = 42
		return rows.to_dict(orient='list')

	def test_report_counts_each_assigned_meter_once(self):
		self.prepare(['mg_a'])
		data = mgu.get_immutable_dict({'MICROGRIDS': {'mg_a': {'loads': ['A', 'a', 'lights']}}})
		series = hosting._get_microgrid_load_series(data, 'mg_a', 'reopt_mg_a', self.logger)
		self.assertEqual(list(series), [4, 2] * 12)
		self.assertFalse(Path('user_warnings.txt').exists())

	def test_report_never_uses_partial_meter_totals(self):
		self.prepare(['mg_a'])
		for partial in ({'A': [3, 1] * 12}, {'A': [3, 1] * 12, 'lights': [1, None] * 12}):
			with self.subTest(columns=partial.keys()), self.assertLogs(self.logger, 'WARNING'):
				pd.DataFrame(partial).to_csv('loads.csv', index=False)
				series = hosting._get_microgrid_load_series(self.data, 'mg_a', 'reopt_mg_a', self.logger)
				self.assertEqual(list(series), [4, 2] * 12)
				self.assertIn('Falling back to loadShape.csv', Path('user_warnings.txt').read_text())

	def test_coincident_peaks_and_no_shared_bill_npv(self):
		rows = self.prepare(['mg_a', 'mg_b'])
		a = json.loads(Path('reopt_mg_a/allInputData.json').read_text())
		self.assertEqual(list(map(float, a['loadShape'].splitlines())), [4, 2] * 12)
		self.assertEqual(list(map(float, a['criticalLoadShape'].splitlines())), [3, 1] * 12)
		rows['Emissions Reduction (Yr 1 % CO2)'][0] = 100
		rows['Average Outage Survived (h)'][1] = float('nan')
		summary = mgu.summary_stats(rows)
		self.assertEqual(summary['Maximum 1 hr Load (kW)'][-1], 7)
		self.assertEqual(summary['Maximum 1 hr Critical Load (kW)'][-1], 6)
		self.assertEqual(summary['Minimum 1 hr Critical Load (kW)'][-1], 5)
		self.assertIsNone(summary['Net Present Value ($)'][-1])
		self.assertIsNone(summary['Average Outage Survived (h)'][-1])
		self.assertIsNone(summary['Emissions Reduction (Yr 1 % CO2)'][-1])

	def test_outage_survival_uses_same_start_hour(self):
		rows = self.prepare(['mg_a', 'mg_b'])
		for name, profile in [('mg_a', [2, 20]), ('mg_b', [12, 4])]:
			Path('reopt_' + name, 'resultsResilience.json').write_text(
				json.dumps({'resilience_by_time_step': profile * 4380}))
		self.assertEqual(mgu.summary_stats(rows)['Average Outage Survived (h)'][-1], 3)
		Path('reopt_mg_b/resultsResilience.json').write_text('{"resilience_by_time_step":[1]}')
		self.assertIsNone(mgu._portfolio_survival(['mg_a', 'mg_b']))

	def test_survival_combines_hourly_exports_without_substituting_averages(self):
		self.prepare(['mg_a', 'mg_b'])
		Path('reopt_mg_a/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': [2, 20] * 4380}))
		report = Path('reopt_mg_b/allOutputData.json')
		report.write_text(json.dumps({'resilience1': [12, 4] * 4380, 'avgOutage1': 8}))
		self.assertEqual(mgu._portfolio_survival(['mg_a', 'mg_b']), 3)
		report.write_text(json.dumps({'avgOutage1': 8}))
		self.assertIsNone(mgu._portfolio_survival(['mg_a', 'mg_b']))

	def test_one_island_retains_its_npv(self):
		summary = mgu.summary_stats(self.prepare(['mg_a']))
		self.assertEqual(summary['Net Present Value ($)'], [42, 42])

	def test_hosting_limit_reaches_omf_without_counting_the_hour_column(self):
		# OMF accepts an integer kW ceiling. Round the sum of meter peaks up.
		pd.DataFrame({'hour': range(24), 'a': [3.1, 1] * 12, 'b': [2, 5] * 12}).to_csv('loads.csv', index=False)
		folder = Path('hosting_capacity')
		folder.mkdir()
		(folder / 'default.omd').touch()
		inputs = folder / 'allInputData.json'
		inputs.write_text(json.dumps({'feederName1': 'default', 'modelBasedHCMaxTestKw': 50000}))
		with patch.object(hosting.omf.models.hostingCapacity, 'new'), \
				patch.object(hosting.dssConvert, 'dssToOmd'), \
				patch.object(hosting.omf.models.__neoMetaModel__, 'runForeground', side_effect=StopIteration):
			with self.assertRaises(StopIteration):
				hosting.run_hosting_capacity()
		self.assertEqual(json.loads(inputs.read_text())['modelBasedHCMaxTestKw'], 33)

	def test_hosting_chart_uses_only_enabled_generator_ratings_after_edits(self):
		Path('loads.csv').write_text('clinic\n' + '50\n' * 24)
		Path('circuit.dss').write_text(
			'new load.clinic bus1=mg kw=50\n'
			'new generator.solar_a_existing bus1=mg kw=50\n'
			'edit generator.solar_a_existing kw=20\n'
			'new generator.solar_b_existing bus1=mg kw=10 enabled=no\n'
			'new generator.fossil_c_existing bus1=spare kw=60\n'
			'disable generator.fossil_c_existing\n')
		folder = Path('hosting_capacity')
		folder.mkdir()
		(folder / 'default.omd').touch()
		(folder / 'allInputData.json').write_text('{"feederName1":"default"}')
		rows = [dict(bus=bus, max_kw=80, thermally_limited=False, voltage_limited=False)
			for bus in ('mg', 'spare')]
		(folder / 'allOutputData.json').write_text(json.dumps({'modelBasedHCResults': rows}))
		with patch.object(hosting.omf.models.hostingCapacity, 'new'), \
				patch.object(hosting.dssConvert, 'dssToOmd'), \
				patch.object(hosting.omf.models.__neoMetaModel__, 'runForeground'), \
				patch.object(hosting.go.Figure, 'write_html', autospec=True) as write:
			hosting.run_hosting_capacity()
		chart = write.call_args.args[0]
		self.assertEqual(list(chart.data[0].y), [50, 0])
		self.assertEqual(list(chart.data[1].y), [20, 0])

	def test_diagnostic_includes_first_hour(self):
		self.prepare(['mg_a'])
		Path('reopt_mg_a/allInputData.json').write_text('{"outage_start_hour":1,"outageDuration":1}')
		result = mgu._get_outage_feasibility_diagnostics('reopt_mg_a')
		self.assertEqual(result['outage_energy_kwh'], 3)

	def test_failed_and_stale_comparisons_do_not_replace_results(self):
		for folder in ['reopt_mgCentral', 'reopt_mgEconomic', 'reopt_stale']:
			Path(folder).mkdir()
		with patch.object(design, 'create_central_microgrid', return_value=False), \
				patch.object(design, 'create_economic_microgrid', side_effect=design.ReoptRunError()):
			folders, central, economic = mgu._comparison_folders(self.data, self.logger, True)
		self.assertEqual(folders, {'mg_a': 'reopt_mg_a', 'mg_b': 'reopt_mg_b'})
		self.assertFalse(central or economic)
		self.assertIn('economic comparison', Path('user_warnings.txt').read_text())
