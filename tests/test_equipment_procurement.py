"""The procurement table counts purchases once and excludes retired storage from service."""
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest

import microgridup as mgu
from microgridup_study import procurement


class EquipmentProcurementTests(unittest.TestCase):
	def test_existing_assets_and_purchases_exclude_summary_and_pooled_designs(self):
		summary = {
			'Microgrid Name': ['Summary', 'clinic', 'Portfolio Summary'],
			'Existing Solar (kW)': [1000, 8, 1008], 'New Solar (kW)': [0.0135, 40, 40.0135],
			'Existing Wind (kW)': [0, 0, 0], 'New Wind (kW)': [0, 0, 0],
			'Existing Fossil Generation (kW)': [150, 7, 157], 'New Fossil Generation (kW)': [50, 2, 52],
		}
		services = [dict(name='Summary', installed_storage=(1, 4)), dict(name='clinic', installed_storage=(2, 8)),
			dict(name='All islands together'), dict(name='mgCentral', installed_storage=(100, 400))]
		rows = procurement(summary, services)
		self.assertEqual(rows[:3], [('Solar PV (kW)', 1008, 40.0135, 1048.0135), ('Wind (kW)', 0, 0, 0),
			('Fossil generation (kW)', 157, 52, 209)])
		self.assertEqual(rows[3][-1], 3)
		self.assertEqual(rows[4][-1], 12)
		template = Path(__file__).resolve().parents[1] / 'templates/template_overview.html'
		page = mgu.j2.Template(template.read_text()).render(inputs={}, summary=summary, procurement=rows)
		self.assertIn('<summary>Equipment procurement</summary>', page)
		self.assertIn('1,048.0135</td>', page)
		self.assertIn('Battery energy (kWh)', page)
		self.assertIn('<td>—</td>', page)

	def test_incomplete_saved_values_are_unavailable(self):
		summary = {'Microgrid Name': ['east', 'west', 'Summary'],
			'Existing Solar (kW)': [None, 10, 10], 'New Solar (kW)': [3, 0, 3],
			'Existing Wind (kW)': [float('nan'), 20, 20], 'New Wind (kW)': [4, 0, 4]}
		rows = procurement(summary, [dict(name='east', installed_storage=(3, 8))])
		self.assertEqual(rows[0][1:], (None, 3, None))
		self.assertEqual(rows[1][1:], (None, 4, None))
		self.assertIsNone(rows[3][-1])
		self.assertIsNone(rows[4][-1])

	def test_replacements_expansions_and_retirements_use_the_installed_nameplates(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(temp.name)
		for name, kw, kwh in [('replace', 130, 500), ('expand', 80, 500), ('retire', 0, 0)]:
			folder = Path('reopt_' + name)
			folder.mkdir()
			(folder / 'allInputData.json').write_text(json.dumps(dict(outageDuration=12, outage_start_hour=1)))
			(folder / 'allOutputData.json').write_text(json.dumps(dict(powerBattery1=kw, capacityBattery1=kwh,
				batteryKwExisting1=99, batteryKwhExisting1=407)))
			(folder / 'results.json').write_text(json.dumps(dict(ElectricLoad=dict(critical_load_series_kw=[10]))))
			(folder / 'resultsResilience.json').write_text(json.dumps(dict(resilience_by_time_step=[12]*8760)))
		names = ['replace', 'expand', 'retire']
		services = mgu._service_screen(names, False, logging.getLogger(__name__))
		summary = {'Microgrid Name': names + ['Summary'],
			'Existing Battery Power (kW)': [99, 99, 99, 297], 'New Battery Power (kW)': [130, 99, 0, 229],
			'Existing Battery Energy Storage (kWh)': [407, 407, 407, 1221],
			'New Battery Energy Storage (kWh)': [500, 93, 0, 593]}
		self.assertEqual(procurement(summary, services)[3:], [
			('Battery power (kW)', 297, 229, 328),
			('Battery energy (kWh)', 1221, 593, 1000)])
