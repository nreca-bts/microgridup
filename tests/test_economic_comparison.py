"""The no-outage benchmark separates utility bills, operating costs and NPV."""
import json
import os
from pathlib import Path
import tempfile
import unittest

import microgridup as mgu


class EconomicComparisonTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		self.folder = Path('reopt_mgEconomic')
		self.folder.mkdir()
		self.results = {
			'status': 'timed-out',
			'ElectricTariff': {
				'year_one_bill_before_tax_bau': 1000.25, 'year_one_bill_before_tax': 720.10,
				'year_one_export_benefit_before_tax_bau': 80.25, 'year_one_export_benefit_before_tax': 120.10,
			},
			'Financial': {
				'year_one_fuel_cost_before_tax_bau': 0, 'year_one_fuel_cost_before_tax': 105,
				'year_one_om_costs_before_tax_bau': 20, 'year_one_om_costs_before_tax': 35,
				'year_one_total_operating_cost_before_tax_bau': 940, 'year_one_total_operating_cost_before_tax': 740,
			},
		}
		(self.folder / 'allInputData.json').write_text(json.dumps({'windItcPercent': .2}))
		(self.folder / 'allOutputData.json').write_text(json.dumps({
			'analysisYears1': 18, 'initial_capital_costs1': 5200, 'initial_capital_costs_after_incentives1': 4160,
			'savings1': -700, 'sizeWind1': 2, 'windExisting1': 1, 'windCost1': 1000,
		}))

	def compare(self):
		(self.folder / 'results.json').write_text(json.dumps(self.results))
		return mgu._economic_comparison()

	def render(self, economic):
		template = Path(__file__).resolve().parents[1] / 'templates' / 'template_overview.html'
		return mgu.j2.Template(template.read_text()).render(summary={'Microgrid Name': ['mg1', 'Summary']},
			inputs={}, economic_available=economic is not None, economic=economic)

	def test_both_bills_include_export_credits_once(self):
		rows = self.compare()['rows']
		self.assertEqual(rows[0][1:], (920, 600, 320))
		self.assertEqual(rows[1][1:], (0, 105, -105))
		self.assertEqual(rows[2][1:], (20, 35, -15))
		self.assertEqual(rows[-1][1:], (940, 740, 200))

	def test_saved_first_year_generator_fuel_costs_survive_without_a_financial_fuel_row(self):
		# Older comparisons report these fields under Generator.
		fuel = 'year_one_fuel_cost_before_tax'
		generator = self.results['Generator'] = {fuel: 240000.25, fuel + '_bau': 150.25}
		self.assertEqual(self.compare()['rows'][1], ('Fuel', 0, 105, -105))
		del self.results['Financial'][fuel], self.results['Financial'][fuel + '_bau']
		self.results['Financial'].update(year_one_total_operating_cost_before_tax_bau=1090.25,
			year_one_total_operating_cost_before_tax=240635.25)
		report = self.compare()
		self.assertEqual(report['rows'][1][:3], ('Generator fuel', 150.25, 240000.25))
		self.assertAlmostEqual(report['rows'][1][3], -239850)
		self.assertIn('240,000.25', self.render(report))
		self.assertEqual(report['rows'][-1][1:3], (1090.25, 240635.25))
		del generator[fuel + '_bau']
		self.assertEqual(self.compare()['rows'][1][1:], (None, 240000.25, None))
		# Never mix a full-site figure on one side with a generator-only figure on the other.
		self.results['Financial'][fuel + '_bau'] = 100
		self.assertEqual(self.compare()['rows'][1], ('Fuel', 100, None, None))

	def test_same_equipment_credits_as_detail_and_no_island_upgrade_costs(self):
		Path('mg_add_cost_mgEconomic.csv').write_text('Cost Estimate ($)\n250000\n')
		report = self.compare()
		self.assertEqual(report['capital'], 4200)
		self.assertEqual(report['net_capital'], 3360)
		self.assertEqual(report['npv'], 100)
		html = self.render(report)
		for text in ('18 years', 'time limit', '320.00', '200.00', '4,200.00', '3,360.00', '100.00'):
			self.assertIn(text, html)
		self.assertNotIn('mgEconomic', self.render(None))

	def test_missing_or_invalid_annual_metrics_do_not_imply_free_service(self):
		del self.results['ElectricTariff']['year_one_export_benefit_before_tax_bau']
		self.results['Financial']['year_one_fuel_cost_before_tax'] = float('nan')
		self.results['Financial']['year_one_om_costs_before_tax_bau'] = False
		report = self.compare()
		self.assertEqual(report['rows'][0][1:], (None, 600, None))
		self.assertEqual(report['rows'][1][1:], (0, None, None))
		self.assertEqual(report['rows'][2][1:], (None, 35, None))
		self.assertEqual(report['rows'][-1][1:], (940, 740, 200))
		html = self.render(report)
		self.assertNotIn('<td>nan</td>', html)
		self.assertEqual(html.count('<td>—</td>'), 6)
