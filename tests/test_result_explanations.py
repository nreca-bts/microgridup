"""Check explanations against the evidence available in saved studies."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from jinja2 import Template

import microgridup_study as study


class ResultExplanationsTests(unittest.TestCase):
	def setUp(self):
		self.inputs = {'MICROGRIDS': {'mg': {}}}
		self.summary = {'Microgrid Name': ['mg', 'Summary']}

	def explain(self, service=(), costs=(), hosting=None):
		with patch.object(Path, 'read_text', return_value=json.dumps(hosting)):
			return study.explain_results(self.inputs, self.summary, service, costs)

	def test_zeros_require_real_bus_results(self):
		results = [None, {}, {'max_kw': None}, {'max_kw': -1}, {'max_kw': float('nan')}]
		self.assertEqual(self.explain(hosting={'modelBasedHCResults': results}), [])
		results.extend([dict(max_kw=2), dict(max_kw=0, thermally_limited=True, voltage_limited=True),
			dict(max_kw=0, voltage_limited=True)])
		note, = self.explain(hosting={'modelBasedHCResults': results, 'modelBasedFailedBuses': ['m']})
		self.assertIn('2 of 3 buses', note[1])
		self.assertIn('Thermal limits were flagged at 1 and voltage limits at 2', note[1])
		self.assertEqual(note[3], 'hosting_capacity/traditionalGraphTable.html')

	def test_negative_npv_with_and_without_project_costs(self):
		self.summary['Net Present Value ($)'] = [-150, -150]
		for added, before in [(200, '$50'), (90, '−$60')]:
			note, = self.explain(costs=[['mg', added], ['other', 2000]])
			self.assertIn('NPV was ' + before, note[1])
			self.assertEqual(note[3], '#upgrades')
		note, = self.explain()
		self.assertNotIn('Before', note[1])
		self.assertEqual(note[3], '#island-results')
		self.summary['Net Present Value ($)'] = [None, -150]
		self.assertEqual(self.explain(), [])

	def test_no_generation_uses_local_overrides_and_recognizes_storage(self):
		self.inputs['REOPT_INPUTS'] = {'solar': False, 'fossil': True, 'wind': False}
		self.inputs['MICROGRIDS']['mg']['parameter_overrides'] = {'reopt_inputs': {'solar': True, 'dieselMax': 0}}
		self.summary['New Battery Power (kW)'] = [12, 12]
		for tech in ('Solar', 'Wind', 'Fossil Generation'):
			self.summary[f'New {tech} (kW)'] = [0, 0]
			self.summary[f'Existing {tech} (kW)'] = [4, 4]
		note, = self.explain()
		self.assertIn('wind, fossil generation', note[1])
		self.assertIn('12 kW of battery power', note[1])
		self.assertIn('12 kW of nameplate', note[1])
		self.summary['New Wind (kW)'][0] = 0.0001
		self.assertEqual(self.explain(), [])

	def test_distinct_misses_exclude_pooled_comparison_and_unknowns(self):
		self.inputs['MICROGRIDS']['b'] = {}
		rows = [dict(name='<mg>', count=8000, target=48), dict(name='b', count=8100, target=72),
			dict(count=7900), dict(name='mgCentral', count=100)]
		note, = self.explain(rows)
		self.assertIn('760 starts', note[1])
		self.assertIn('100 additional starts', note[1])
		template = Path(__file__).resolve().parents[1] / 'templates/template_overview.html'
		page = Template(template.read_text()).render(inputs={}, summary=self.summary, explanations=[note])
		self.assertIn('&lt;mg&gt;', page)
		self.assertNotIn('<mg>', page)
		rows[1]['count'] = rows[2]['count'] = None
		self.assertNotIn('additional starts', self.explain(rows)[0][1])
		rows[0]['count'] = 8760
		self.assertEqual(self.explain(rows), [])
