"""Upgrade budgets use the same switch and effective loads as the circuit."""
import csv
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest

import opendssdirect as dss

import microgridup as mgu
import microgridup_hosting_cap as hosting


class UpgradeCostTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)

	def costs(self, commands, switch='main'):
		Path('base.dss').write_text('new load.clinic phases=1 bus1=town.1.0 kv=.12 kw=6 pf=.95\n' + commands)
		data = mgu.get_immutable_dict({
			'MICROGRIDS': {'mg': {'switch': switch, 'loads': ['clinic'], 'parameter_overrides': {}}},
			'singlePhaseRelayCost': 300, 'threePhaseRelayCost': 20000})
		hosting._mg_add_cost(data, 'mg', 'base.dss', logging.getLogger(__name__))
		with open('mg_add_cost_mg.csv') as f:
			return list(csv.DictReader(f))

	def test_partial_load_edits_keep_the_original_service_type(self):
		for edit in ('edit load.clinic kw=8\n', 'edit load.clinic bus1=town.2.0\n', 'enable load.clinic\n'):
			with self.subTest(edit=edit):
				item = self.costs(edit)[-1]
				self.assertEqual(item['Recommended Upgrade'], 'AMI disconnect meter(s)')
				self.assertEqual(float(item['Cost Estimate ($)']), 300)

	def test_a_subsequent_edit_does_not_undo_a_phase_change(self):
		item = self.costs('edit load.clinic phases=3 bus1=town.1.2.3\nedit load.clinic pf=.9\n')[-1]
		self.assertEqual(item['Recommended Upgrade'], '3-phase relay(s)')
		self.assertEqual(float(item['Cost Estimate ($)']), 20000)

	def test_single_bus_node_does_not_set_a_single_phase_service(self):
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		data = mgu.get_immutable_dict({
			'MICROGRIDS': {'mg': {'switch': 'main', 'loads': ['clinic'], 'parameter_overrides': {}}},
			'singlePhaseRelayCost': 300, 'threePhaseRelayCost': 20000})
		for setting, phases in [('', 3), ('phases=1', 1), ('ph=1', 1), ('like=reference', 1)]:
			with self.subTest(setting=setting):
				Path('base.dss').write_text(
					'clear\nnew circuit.test basekv=12.47 bus1=town\n'
					'new load.reference phases=1 bus1=town.1 kv=12.47 kw=2 pf=.95\n'
					f'new load.clinic {setting} bus1=town.1 kv=12.47 kw=6 pf=.95\n')
				dss.Text.Command(f'redirect "{Path("base.dss").resolve()}"')
				dss.Text.Command('solve')
				self.assertTrue(dss.Solution.Converged())
				dss.Circuit.SetActiveElement('load.clinic')
				self.assertEqual(dss.CktElement.NumPhases(), phases)
				hosting._mg_add_cost(data, 'mg', 'base.dss', logging.getLogger(__name__))
				with open('mg_add_cost_mg.csv') as f:
					item = list(csv.DictReader(f))[-1]
				self.assertEqual(float(item['Cost Estimate ($)']), 300 if phases == 1 else 20000)

	def test_unsuffixed_bus_keeps_abbreviated_and_inherited_phases(self):
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		data = mgu.get_immutable_dict({
			'MICROGRIDS': {'mg': {'switch': 'main', 'loads': ['clinic', 'school'], 'parameter_overrides': {}}},
			'singlePhaseRelayCost': 300, 'threePhaseRelayCost': 20000})
		Path('base.dss').write_text(
			'clear\nnew circuit.test basekv=12.47 bus1=town\n'
			'new load.clinic p=1 bus1=town kv=7.2 kw=6 pf=.95\n'
			'new load.school like=clinic bus1=town kw=5\n')
		dss.Text.Command(f'redirect "{Path("base.dss").resolve()}"')
		dss.Text.Command('solve')
		self.assertTrue(dss.Solution.Converged())
		for name in ('clinic', 'school'):
			dss.Loads.Name(name)
			self.assertEqual(dss.CktElement.NumPhases(), 1)
		hosting._mg_add_cost(data, 'mg', 'base.dss', logging.getLogger(__name__))
		with open('mg_add_cost_mg.csv') as f:
			items = list(csv.DictReader(f))[3:]
		self.assertEqual([float(item['Cost Estimate ($)']) for item in items], [300, 300])

	def test_switch_location_matches_the_selected_boundary(self):
		rows = self.costs('', switch=['upstream', 'main', ''])
		self.assertEqual(rows[2]['Location'], 'main')

	def test_chart_distinguishes_design_and_controls_from_distribution_equipment(self):
		self.costs('')
		folder = Path('reopt_mg')
		folder.mkdir()
		(folder / 'allInputData.json').write_text('{}')
		(folder / 'allOutputData.json').write_text(json.dumps({'sizePV1': 12, 'solarCost1': 1000}))
		items = mgu._capital_breakdown('mg', 262300)
		self.assertEqual(items['Distribution Upgrades'], 50300)
		self.assertEqual(items['Microgrid Design'], 100000)
		self.assertEqual(items['Microgrid Controls'], 100000)
		self.assertEqual(items['Solar PV'], 12000)
		self.assertEqual(sum(items.values()), 262300)
