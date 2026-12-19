"""Inject accounting faults into copies of a real solved Lehigh island, without running Julia."""
import json
import logging
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from omf.solvers.opendss import dssConvert
from openpyxl import Workbook
import pandas as pd

import microgridup as mgu
import microgridup_design as design
import microgridup_hosting_cap as hosting
from tests import backend_results as checks


class ResultAccountingTests(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		# The single-island solution purchases both PV and storage, so a
		# shifted PV schedule and an altered ending charge can be detected.
		project = Path(mgu.PROJ_DIR, 'lehigh1mg')
		temp = TemporaryDirectory()
		cls.addClassCleanup(temp.cleanup)
		root = Path(temp.name)
		for name in ('loads.csv', 'circuit.dss', 'production_factor_series.csv'):
			shutil.copy(project / name, root)
		cls.folder = root / 'reopt_mg0'
		shutil.copytree(project / 'reopt_mg0', cls.folder, ignore=shutil.ignore_patterns('*.xlsx', '*.html'))
		data = json.loads((project / 'allInputData.json').read_text())
		cls.island = data['MICROGRIDS']['mg0']
		current = Path.cwd()
		try:
			os.chdir(root)
			hosting.run(mgu.get_immutable_dict(data), 'mg0', 'circuit.dss', 'study.dss', logging.getLogger(__name__))
		finally:
			os.chdir(current)
		cls.feeder = {row['object']: row for row in dssConvert.dssToTree(root / 'study.dss') if row.get('!CMD') == 'new'}
		cls.row = pd.read_csv(root / 'ultimate_rep_study.dss.csv').iloc[0]
		cls.costs = pd.read_csv(root / 'mg_add_cost_mg0.csv')['Cost Estimate ($)'].sum()
		cls.inputs = json.loads((cls.folder / 'allInputData.json').read_text())
		cls.scenario = json.loads((cls.folder / 'REoptInputs.json').read_text())['s']
		cls.outputs = json.loads((cls.folder / 'allOutputData.json').read_text())

	def setUp(self):
		self.result = json.loads((self.folder / 'results.json').read_text())
		self.finance = self.result['Financial']

	def energy(self, feeder=None):
		start = int(self.inputs['outage_start_hour']) - 1
		checks.check_energy('mg0', self.island, feeder or self.feeder, self.result,
			self.scenario, self.inputs, slice(start, start + 48))

	def test_same_annual_generation_shifted_one_hour_in_dss(self):
		self.energy()
		key = 'loadshape.' + self.feeder['generator.solar_' + self.island['gen_bus']]['yearly']
		shape = self.feeder[key]
		values = shape['mult'][1:-1].split(',')
		shifted = dict(shape, mult='[' + ','.join(values[1:] + values[:1]) + ']')
		with self.assertRaisesRegex(AssertionError, 'OpenDSS PV'):
			self.energy({**self.feeder, key: shifted})

	def test_storage_losses_must_explain_the_ending_charge(self):
		self.result['ElectricStorage']['soc_series_fraction'][-1] = .95
		with self.assertRaisesRegex(AssertionError, 'storage losses'):
			self.energy()

	def test_grid_and_fuel_must_match_the_hourly_flows(self):
		self.result['ElectricUtility']['annual_energy_supplied_kwh'] += 100
		with self.assertRaisesRegex(AssertionError, 'grid purchases'):
			self.energy()
		self.result['ElectricUtility']['annual_energy_supplied_kwh'] -= 100
		self.result['Generator']['annual_fuel_consumption_gal'] += 100
		with self.assertRaisesRegex(AssertionError, 'diesel fuel'):
			self.energy()

	def test_opposite_capital_and_npv_errors_cannot_cancel(self):
		row = self.row.copy()
		checks.check_costs('mg0', row, self.costs, self.result, self.scenario, self.feeder, self.island['gen_bus'])
		row['CapEx after Tax Incentives ($)'] += 500
		row['Net Present Value ($)'] -= 500
		with self.assertRaisesRegex(AssertionError, 'CapEx after Tax Incentives'):
			checks.check_costs('mg0', row, self.costs, self.result, self.scenario, self.feeder, self.island['gen_bus'])

	def test_overview_preserves_dollars_and_gallons_across_print_groups(self):
		names = [f'mg{i}' for i in range(5)]
		npv = 'Net Present Value ($)'
		capital = 'CapEx ($)'
		budgets = {name: self.row[[npv, capital]] for name in names}
		gallons = {name: self.result['Generator']['annual_fuel_consumption_gal'] for name in names}
		summary = {'Microgrid Name': names + ['Summary'],
			npv: [self.row[npv]] * 5 + [None], capital: [self.row[capital]] * 5 + [5 * self.row[capital]]}
		service = [dict(name=n, count=8760, gallons=gallons[n]) for n in names]
		template = Path(mgu.MGU_DIR) / 'templates/template_overview.html'
		page = mgu.j2.Template(template.read_text()).render(summary=summary, service=service, inputs={})
		overview = self.folder / 'overview.html'
		overview.write_text(page)
		checks.check_overview(self.folder, budgets, gallons)
		overview.write_text(page.replace(f"{summary[capital][-1]:,}", '1'))
		with self.assertRaisesRegex(AssertionError, 'Summary CapEx'):
			checks.check_overview(self.folder, budgets, gallons)

	def test_export_credit_enters_the_first_year_bill_once(self):
		tariff = self.result['ElectricTariff']
		tariff['year_one_export_benefit_before_tax'] = 125
		report = dict(self.outputs, yearOneExportBenefit1=125, netYearOneBill1=self.outputs['yearOneBill1'] - 125)
		design._validate_financials(self.result, report)
		report['netYearOneBill1'] -= 125
		with self.assertRaisesRegex(ValueError, 'netYearOneBill1'):
			design._validate_financials(self.result, report)

	def test_final_year_must_reach_the_report_and_workbook(self):
		flows = np.subtract(self.finance['offtaker_annual_free_cashflows'], self.finance['offtaker_annual_free_cashflows_bau'])
		report = dict(self.outputs, projectFreeCashFlows1=flows.tolist())
		design._validate_financials(self.result, report)
		report['projectFreeCashFlows1'][-1] += 10
		with self.assertRaisesRegex(ValueError, 'Project cash flows'):
			design._validate_financials(self.result, report)
		book = Workbook()
		book.active.append(['Project Free Cash Flow', *flows])
		book.active.append(['Cumulative Project Free Cash Flow', *flows.cumsum()])
		path = self.folder / 'ProForma.xlsx'
		book.save(path)
		years = int(self.inputs['analysisYears'])
		checks.check_proforma(self.folder, self.finance, years)
		book.active.cell(row=2, column=years + 2).value = 0
		book.save(path)
		with self.assertRaisesRegex(AssertionError, 'Cumulative Project Free Cash Flow'):
			checks.check_proforma(self.folder, self.finance, years)
