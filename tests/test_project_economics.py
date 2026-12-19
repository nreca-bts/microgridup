"""Project costs, detail reports and pooled comparisons."""
import csv
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_hosting_cap as hosting


class ProjectEconomicsTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		self.logger = logging.getLogger(__name__)

	def upgrades(self, loads, composite=None):
		tree = [dict(ob, object='load.' + name) for name, ob in loads.items()]
		data = {
			'MICROGRIDS': {'mg0': {'switch': 'A', 'loads': list(loads),
				'parameter_overrides': {'singlePhaseRelayCost': '22.25'}}},
			'singlePhaseRelayCost': 100.50, 'threePhaseRelayCost': 1000.50,
		}
		if composite:
			data['jsCircuitModel'] = json.dumps([json.dumps(composite)])
		with patch.object(hosting.dssConvert, 'dssToTree', return_value=tree):
			hosting._mg_add_cost(mgu.get_immutable_dict(data), 'mg0', 'circuit.dss', self.logger)
		with open('mg_add_cost_mg0.csv') as file:
			return list(csv.DictReader(file))[3:]  # Omit design, controls and switch.

	def test_both_types_of_meter_in_a_composite_load_are_costed(self):
		rows = self.upgrades({'site': {'bus1': 'bus.1.2.3'}},
			{'name': 'Site', 'singlePhaseLoadCount': 12, 'threePhaseLoadCount': 2})
		self.assertEqual(len(rows), 2)
		self.assertEqual(sum(float(row['Cost Estimate ($)']) for row in rows), 2268)

	def test_dss_phases_take_precedence_over_terminal_count(self):
		rows = self.upgrades({
			'a': {'bus1': 'b.1.0', 'phases': '1'},
			'b': {'bus1': 'b.1.3', 'phases': '1'},
			'c': {'bus1': 'b', 'phases': '3'},
			'd': {'bus1': 'b'},
		})
		self.assertEqual([float(row['Cost Estimate ($)']) for row in rows], [22.25, 22.25, 1000.50, 1000.50])

	def save_run(self, name, gross, net, savings, **other):
		folder = Path('reopt_' + name)
		folder.mkdir()
		output = {'initial_capital_costs1': gross, 'initial_capital_costs_after_incentives1': net,
			'savings1': savings, **other}
		(folder / 'allOutputData.json').write_text(json.dumps(output))
		(folder / 'allInputData.json').write_text('{}')
		Path(f'mg_add_cost_{name}.csv').write_text('Cost Estimate ($)\n250000\n')

	def test_cost_bars_reconcile_fixed_storage_cost_and_fractional_ratings(self):
		self.save_run('mg0', 225115, 200000, 1000, powerBattery1=0.5,
			capacityBattery1=3.25, batteryPowerCost1=800, batteryCapacityCost1=800)
		items = mgu._capital_breakdown('mg0', 475115)
		self.assertEqual(items['Battery Power'], 400)
		self.assertEqual(items['Battery Energy'], 2600)
		self.assertEqual(items['Other capital costs and rounding'], 222115)
		self.assertEqual(sum(items.values()), 475115)

	def test_central_and_island_comparison_excludes_distribution_from_both(self):
		self.save_run('a', 1000, 800, 100)
		self.save_run('b', 2000, 1500, 200)
		self.save_run('mgCentral', 3000, 2000, -100, batteryKwExisting1=15,
			batteryKwhExisting1=50, powerBattery1=1, capacityBattery1=2,
			batteryPowerCost1=30, batteryCapacityCost1=10)
		self.assertEqual(mgu._central_comparison(['a', 'b']), [
			('CapEx ($)', 3000, 2950), ('CapEx after Tax Incentives ($)', 2300, 1950),
			('Net Present Value ($)', None, -50)])

	def test_real_bau_can_recover_a_portfolio_with_full_reduction_on_one_island(self):
		for name, tons, baseline in [('a', 0, 150), ('b', 50, 100)]:
			folder = Path('reopt_' + name)
			folder.mkdir()
			(folder / 'results.json').write_text(json.dumps({'Site': {
				'annual_emissions_tonnes_CO2': tons, 'annual_emissions_tonnes_CO2_bau': baseline}}))
		self.assertEqual(mgu._portfolio_emissions(['a', 'b'], [0, 50], [100, 50]), (50, 80))

	def test_undefined_emissions_reduction_is_blank(self):
		self.save_run('a', 1000, 800, 100, yearOneEmissionsTons1=10, yearOneEmissionsTonsBAU1=0)
		Path('reopt_a/criticalLoadShape.csv').write_text('1\n' * 8760)
		Path('loads.csv').write_text('meter\n' + '1\n' * 8760)
		data = mgu.get_immutable_dict({'MICROGRIDS': {'a': {'gen_bus': 'B', 'loads': ['meter']}}})
		hosting._microgrid_report_csv(data, 'a', 'result.csv', self.logger)
		with open('result.csv') as file:
			self.assertEqual(next(csv.DictReader(file))['Emissions Reduction (Yr 1 % CO2)'], '')
		self.assertEqual(mgu._portfolio_emissions(['a'], [10], [float('nan')]), (10, None))

	def test_old_and_new_plots_show_the_same_hours_and_percentages(self):
		for offset, charge in [(0, [.005]), (1, [.5])]:
			name = f'mg{offset}'
			self.save_run(name, 12345, 8000, -1234, demandCostBAU1=1, demandCost1=2,
				energyCostBAU1=3, energyCost1=4, totalCostBAU1=5, totalCost1=6,
				powerGenerationData1='[]', solarData1='[]', windData1='[]', dieselData1='[]',
				chargeLevelBattery1=[.005], batteryChargeData1=json.dumps([{'y': charge}]),
				resilienceData1=json.dumps([{'x': list(range(offset, 8760 + offset)), 'y': [0] * 8760}]))
			folder = Path('reopt_' + name)
			(folder / 'allInputData.json').write_text(json.dumps({
				'solarExisting': 0, 'windExisting': 0, 'genExisting': 0,
				'batteryKwExisting': 0, 'batteryKwhExisting': 0,
			}))
			(folder / 'results.json').write_text(json.dumps({
				'ElectricLoad': {'load_series_kw': [3], 'critical_load_series_kw': [2]}}))
			with patch.object(mgu.go.Figure, 'to_html', autospec=True, return_value='') as render:
				mgu.microgridup_design._microgrid_design_output(str(folder), self.logger, strict=True)
			soc, hours = [call.args[0] for call in render.call_args_list[:2]]
			self.assertEqual(list(soc.data[0].y), charge)
			self.assertEqual(soc.layout.yaxis.tickformat, None if offset else '.0%')
			self.assertEqual(soc.layout.yaxis.ticksuffix, '%' if offset else None)
			self.assertIn('%{y:.2f}%' if offset else '%{y:.2%}', soc.data[0].hovertemplate)
			self.assertIn('Start hour', hours.data[0].hovertemplate)
			self.assertIn('h served', hours.data[0].hovertemplate)
			equipment, costs = [call.args[0] for call in render.call_args_list[2:]]
			self.assertEqual(list(equipment.data[1].customdata[2]), ['Storage', 'kW'])
			self.assertEqual(list(equipment.data[1].customdata[3]), ['Storage', 'kWh'])
			self.assertIn('%{y:$,.2f}', costs.data[0].hovertemplate)
			self.assertEqual(list(hours.data[0].x), list(range(1, 8761)))
			self.assertEqual(len(hours.layout.annotations), 1)

	def test_detail_html_uses_annual_fuel_and_one_offline_plotly_bundle(self):
		self.save_run('mgCentral', 12345, 8000, -1234,
			fuelUsedDieselRounded1=2500, demandCostBAU1=1, demandCost1=2,
			energyCostBAU1=3, energyCost1=4, totalCostBAU1=5, totalCost1=6,
			solverStatus1='timed-out', powerGenerationData1='[]', solarData1='[]', windData1='[]', dieselData1='[]')
		folder = Path('reopt_mgCentral')
		(folder / 'allInputData.json').write_text(json.dumps({
			'solarExisting': 0, 'windExisting': 0, 'genExisting': 0,
			'batteryKwExisting': 0, 'batteryKwhExisting': 0,
		}))
		(folder / 'results.json').write_text(json.dumps({
			'ElectricLoad': {'load_series_kw': [3], 'critical_load_series_kw': [2]}}))
		mgu.microgridup_design._microgrid_design_output(str(folder), self.logger)
		html = (folder / 'cleanMicrogridDesign.html').read_text()
		self.assertIn('mgCentral reached the REopt time limit', html)
		self.assertIn('mgCentral reached the REopt time limit', Path('user_warnings.txt').read_text())
		self.assertIn('Annual diesel use (thousand gal): 2.5', html)
		self.assertIn('12,345', html)
		self.assertIn('-1,234', html)
		self.assertEqual(html.count('plotly.js v'), 1)
		self.assertEqual(html.count('class="plotly-graph-div"'), 2)
