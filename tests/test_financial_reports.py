"""Read the CSV output as a project report, preserving island and equipment IDs."""
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_hosting_cap as hosting


class ProjectSummaryTests(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(temp.name)
		Path('loads.csv').write_text('small,large\n' + '0.4,0.6\n' * 8760)

	def island(self, name, meter, kw, renewable, last=False, circuit=None, **equipment):
		folder = Path('reopt_' + name)
		folder.mkdir()
		(folder / 'loadShape.csv').write_text(f'{kw}\n' * 8760)
		(folder / 'criticalLoadShape.csv').write_text(f'{kw}\n' * 8760)
		(folder / 'allOutputData.json').write_text(json.dumps({
			'initial_capital_costs1': 1000, 'initial_capital_costs_after_incentives1': 800,
			'savings1': 300, 'yearOnePercentRenewable1': renewable, **equipment}))
		Path(f'mg_add_cost_{name}.csv').write_text('Microgrid,Location,Recommended Upgrade,Component Count,Cost Estimate ($)\n'
			f'{name},00017,SCADA disconnect switch,1,250\n')
		data = mgu.get_immutable_dict({'MICROGRIDS': {name: {'gen_bus': '0005', 'loads': [meter]}}})
		tag = 'mgAll' if last else name
		circuit = circuit or f'circuit_plus_{tag}.dss'
		hosting._microgrid_report_csv(data, name, f'ultimate_rep_{circuit}.csv', logging.getLogger(__name__))

	def test_island_named_mgAll_keeps_its_own_report(self):
		names = ['mgAll', 'west']
		files = dict(mgu._island_circuits(names))
		self.assertEqual(files['west'], 'circuit_plus_mgAll.dss')
		self.island('mgAll', 'small', .4, 100, circuit=files['mgAll'])
		self.island('west', 'large', .6, 0, circuit=files['west'])
		stats, _ = mgu._project_summary(names)
		self.assertEqual(stats['Microgrid Name'], names + ['Summary'])
		self.assertEqual(stats['Renewable Generation (% of Annual kWh)'], [100, 0, 40])

	def test_intermediate_circuit_cannot_collide_with_another_island(self):
		files = dict(mgu._island_circuits(['mgAll', 'mgAll_island', 'west']))
		self.assertEqual(len(set(files.values())), 3)

	def test_legal_island_names_cannot_collapse_into_the_same_profile(self):
		names = ['001', '1', 'null', 'true']
		for name in names:
			self.island(name, 'small' if name == '001' else 'large', .4 if name == '001' else .6, 50, last=name == 'true')
		stats, costs = mgu._project_summary(names)
		self.assertEqual(stats['Microgrid Name'], names + ['Summary'])
		self.assertEqual(stats['Generation Bus'][:-1], ['0005'] * 4)
		self.assertEqual(stats['CapEx ($)'][-1], 5000)
		self.assertEqual(stats['Net Present Value ($)'], [50, 50, 50, 50, None])
		self.assertIsNone(stats['Average Outage Survived (h)'][0])
		self.assertEqual([row[:2] for row in costs], [[name, '00017'] for name in names])

	def test_single_island_charts_omit_only_the_aggregate(self):
		self.island('Summary', 'small', .4, 100, last=True)
		Path('reopt_Summary/allInputData.json').write_text('{}')
		stats, _ = mgu._project_summary(['Summary'])
		with patch.object(mgu.go.Figure, 'to_html', autospec=True, return_value='') as render:
			mgu.summary_charts(stats)
		self.assertEqual(render.call_count, 5)
		for call in render.call_args_list:
			for bar in call.args[0].data:
				self.assertEqual(list(bar.x), ['Summary'])
				self.assertEqual(len(bar.y), 1)
		# The overview table still needs the complete portfolio statistics.
		self.assertEqual(stats['Microgrid Name'], ['Summary', 'Portfolio Summary'])
		self.assertEqual(stats['CapEx ($)'], [1250, 1250])

	def test_fractional_purchases_reach_the_island_and_portfolio_totals(self):
		for name, meter in [('a', 'small'), ('b', 'large')]:
			self.island(name, meter, .4 if name == 'a' else .6, 0, last=name == 'b', sizePV1=.4123,
				powerBattery1=.38, capacityBattery1=1.25)
		stats, _ = mgu._project_summary(['a', 'b'])
		self.assertEqual(stats['New Solar (kW)'], [.4123, .4123, .8246])
		self.assertEqual(stats['New Battery Power (kW)'], [.38, .38, .76])
		self.assertEqual(stats['New Battery Energy Storage (kWh)'], [1.25, 1.25, 2.5])
		self.assertEqual(stats['Total Generation on Microgrid (kW)'], [.7923, .7923, 1.5846])
		self.assertEqual(stats['Maximum 1 hr Load (kW)'], [.4, .6, 1])

	def test_renewable_share_uses_annual_energy_before_rounding(self):
		self.island('a', 'small', .4, 100)
		self.island('b', 'large', .6, 0, last=True)
		stats, _ = mgu._project_summary(['a', 'b'])
		self.assertEqual(stats['Renewable Generation (% of Annual kWh)'][-1], 40)
		# REopt's annual denominator excludes non-critical load shed during an outage.
		for name, kwh, share in [('a', 1752, 0.996), ('b', 5256, 0.003)]:
			Path(f'reopt_{name}/results.json').write_text(json.dumps({
				'ElectricLoad': {'annual_electric_load_with_thermal_conversions_kwh': kwh},
				'Site': {'onsite_and_grid_renewable_energy_fraction_of_total_load': share}}))
		stats, _ = mgu._project_summary(['a', 'b'])
		self.assertEqual(stats['Renewable Generation (% of Annual kWh)'][-1], 25)

	def test_missing_annual_metrics_are_not_reported_as_zero(self):
		self.island('a', 'small', .4, 50)
		self.island('b', 'large', .6, 0, last=True)
		folder = Path('reopt_a')
		output = json.loads((folder / 'allOutputData.json').read_text())
		del output['yearOnePercentRenewable1']
		(folder / 'allOutputData.json').write_text(json.dumps(output))
		data = mgu.get_immutable_dict({'MICROGRIDS': {'a': {'gen_bus': '0005', 'loads': ['small']}}})
		hosting._microgrid_report_csv(data, 'a', 'ultimate_rep_circuit_plus_a.dss.csv', logging.getLogger(__name__))
		stats, _ = mgu._project_summary(['a', 'b'])
		self.assertEqual(stats['Emissions (Yr 1 Tons CO2)'], [None, None, None])
		self.assertEqual(stats['Renewable Generation (% of Annual kWh)'], [None, 0, None])

	def test_raw_site_metrics_survive_missing_cached_summary_fields(self):
		self.island('a', 'small', .4, 50, last=True)
		folder = Path('reopt_a')
		(folder / 'results.json').write_text(json.dumps({'Site': {
			'annual_emissions_tonnes_CO2': 30, 'annual_emissions_tonnes_CO2_bau': 40,
			'onsite_and_grid_renewable_energy_fraction_of_total_load': .62}}))
		data = mgu.get_immutable_dict({'MICROGRIDS': {'a': {'gen_bus': '0005', 'loads': ['small']}}})
		hosting._microgrid_report_csv(data, 'a', 'ultimate_rep_circuit_plus_mgAll.dss.csv', logging.getLogger(__name__))
		stats, _ = mgu._project_summary(['a'])
		self.assertEqual(stats['Emissions (Yr 1 Tons CO2)'], [30, 30])
		self.assertEqual(stats['Emissions Reduction (Yr 1 % CO2)'], [25, 25])
		self.assertEqual(stats['Renewable Generation (% of Annual kWh)'], [62, 62])

	def test_missing_baseline_does_not_discard_unrounded_emissions(self):
		sites = [{'annual_emissions_tonnes_CO2': .4}, {'annual_emissions_tonnes_CO2': .4}]
		self.assertEqual(mgu._portfolio_emissions(['a', 'b'], [0, 0], [None, None], sites), (1, None))
