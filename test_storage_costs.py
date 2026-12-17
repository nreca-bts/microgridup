"""Regression tests for the REopt-to-microgrid report cost adjustments."""
import csv
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from types import MappingProxyType

import microgridup_hosting_cap as hosting


class StorageReportTest(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(temp.name)
		self.reopt = Path('reopt_mg0')
		self.reopt.mkdir()
		Path('loads.csv').write_text('load\n' + '1\n' * 8760)
		(self.reopt / 'criticalLoadShape.csv').write_text('1\n' * 8760)
		Path('mg_add_cost_mg0.csv').write_text('Cost Estimate ($)\n333300\n')
		self.data = MappingProxyType({'MICROGRIDS': {'mg0': {'gen_bus': '671', 'loads': ['load']}}})

	def report(self, **overrides):
		# Extracted fields from Lehigh's central island at bus 671.
		output = {
			'batteryKwExisting1': 99, 'batteryKwhExisting1': 407,
			'powerBattery1': 0, 'capacityBattery1': 0,
			'batteryPowerCost1': 840, 'batteryCapacityCost1': 420,
			'batteryPowerCostReplace1': 410, 'batteryCapacityCostReplace1': 200,
			'batteryPowerReplaceYear1': 10, 'batteryCapacityReplaceYear1': 10,
			'discountRate1': 8.3, 'savings1': 129980.75,
			'initial_capital_costs1': 5220950.5707,
			'initial_capital_costs_after_incentives1': 4451916.2759,
		}
		output.update(overrides)
		(self.reopt / 'allOutputData.json').write_text(json.dumps(output))
		logger = logging.getLogger(__name__)
		with self.assertLogs(logger, level='WARNING'):
			hosting._microgrid_report_csv(self.data, 'mg0', 'report.csv', logger)
		with open('report.csv') as f:
			row = next(csv.DictReader(f))
		return {name: int(value) for name, value in row.items() if name != 'Microgrid Name' and value}

	def test_unused_battery_cannot_make_negative_npv_positive(self):
		row = self.report()
		self.assertEqual(row['CapEx ($)'], 5554251)
		self.assertEqual(row['CapEx after Tax Incentives ($)'], 4785216)
		self.assertEqual(row['Net Present Value ($)'], -203319)
		self.assertEqual(row['Existing Battery Power (kW)'], 99)
		self.assertEqual(row['New Battery Power (kW)'], 0)
		self.assertEqual(row['Total Generation on Microgrid (kW)'], 0)

	def test_partial_reuse_credits_only_selected_kw_and_kwh(self):
		row = self.report(powerBattery1=10, capacityBattery1=30, batteryItcFraction1=0.25)
		credit = 10 * 840 + 30 * 420
		self.assertEqual(row['CapEx ($)'], 5554251 - credit)
		self.assertEqual(row['CapEx after Tax Incentives ($)'], 4785216 - credit * 0.75)
		self.assertEqual(row['Net Present Value ($)'], -203319 + credit * 0.75)

	def test_credit_excludes_replacements_and_fixed_costs(self):
		# Inverter replacement is inside the horizon. Battery replacement is at the horizon.
		scenario = {
			'financial': {'analysis_years': 10, 'owner_tax_rate_fraction': 0.25,
				'owner_discount_rate_fraction': 0.10},
			'storage': {'attr': {'ElectricStorage': {
				'net_present_cost_per_kw': 705, 'net_present_cost_per_kwh': 300,
				'inverter_replacement_year': 1, 'battery_replacement_year': 10,
				'replace_cost_per_kw': 110, 'replace_cost_per_kwh': 200,
				'installed_cost_constant': 222115,
			}}},
		}
		(self.reopt / 'REoptInputs.json').write_text(json.dumps({'s': scenario}))
		row = self.report(powerBattery1=10, capacityBattery1=30)
		credit = 10 * (705 - 75) + 30 * 300
		self.assertEqual(row['CapEx after Tax Incentives ($)'], 4785216 - credit)
		self.assertEqual(row['Net Present Value ($)'], -203319 + credit)

	def test_power_upgrade_replaces_decommissioned_storage(self):
		row = self.report(powerBattery1=130, capacityBattery1=500)
		self.assertEqual(row['New Battery Power (kW)'], 130)
		self.assertEqual(row['New Battery Energy Storage (kWh)'], 500)
		self.assertEqual(row['Total Generation on Microgrid (kW)'], 130)
		self.assertEqual(row['CapEx ($)'], 5554251)

	def test_energy_expansion_needs_a_second_inverter(self):
		row = self.report(powerBattery1=99, capacityBattery1=500)
		self.assertEqual(row['New Battery Power (kW)'], 99)
		self.assertEqual(row['New Battery Energy Storage (kWh)'], 93)
		self.assertEqual(row['Total Generation on Microgrid (kW)'], 198)
		self.assertEqual(row['CapEx ($)'], 5554251 - 407 * 420)

	def test_partial_wind_reuse_uses_project_incentive(self):
		(self.reopt / 'allInputData.json').write_text(json.dumps({'windItcPercent': 0.3}))
		row = self.report(sizeWind1=4, windExisting1=8, windCost1=1000)
		self.assertEqual(row['CapEx ($)'], 5554251 - 4000)
		self.assertEqual(row['Net Present Value ($)'], -203319 + 2800)

	def test_second_inverter_is_costed_at_its_installed_rating(self):
		row = self.report(powerBattery1=80, capacityBattery1=500)
		self.assertEqual(row['New Battery Power (kW)'], 99)
		self.assertEqual(row['CapEx ($)'], 5554251 - 407 * 420 + (99 - 80) * 840)

	def test_credit_cannot_offset_additional_project_costs(self):
		row = self.report(powerBattery1=99, capacityBattery1=407,
			initial_capital_costs1=150, initial_capital_costs_after_incentives1=100)
		self.assertEqual(row['CapEx ($)'], 333300)
		self.assertEqual(row['CapEx after Tax Incentives ($)'], 333300)
		self.assertEqual(row['Net Present Value ($)'], -203319 + 100)
