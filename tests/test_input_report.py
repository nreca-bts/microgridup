"""The saved input report should initialize the same form as Edit."""
import json
from pathlib import Path
import unittest

import microgridup as mgu
import microgridup_gui as gui


class InputReportTests(unittest.TestCase):
	def setUp(self):
		self.project = Path(__file__).resolve().parents[1] / 'data' / 'projects' / 'lehigh4mgs'
		self.data = json.loads((self.project / 'allInputData.json').read_text())
		self.reopt = self.data['REOPT_INPUTS']
		for key in ('batterySocMinFraction', 'urdbResponse'):
			self.reopt.pop(key, None)

	def displayed_inputs(self):
		html = mgu._render_input_report(self.data, self.project)
		line = next(line for line in html.splitlines() if 'const in_data = ' in line)
		return json.loads(line.split(' = ', 1)[1].rstrip(';'))['REOPT_INPUTS']

	def test_legacy_form_uses_the_solver_defaults_without_changing_saved_inputs(self):
		original = json.dumps(self.data)
		displayed = self.displayed_inputs()
		self.assertEqual(displayed['urdbResponse'], '')
		self.assertEqual(displayed['batterySocMinFraction'], 0.2)
		self.assertEqual(json.dumps(self.data), original)

	def test_explicit_zero_reserve_and_custom_rate_survive_display(self):
		self.reopt.update(batterySocMinFraction=0, urdbResponse='{"label":"test"}')
		self.assertEqual(self.reopt, self.displayed_inputs())

	def test_form_accepts_omitted_optional_fields(self):
		form = {k: json.dumps(v) if isinstance(v, bool) else str(v) for k, v in self.reopt.items()}
		form['MODEL_DIR'] = 'test'
		result = gui._get_reopt_inputs(form)
		self.assertEqual(form, {'MODEL_DIR': 'test'})
		self.assertEqual(result['urdbResponse'], '')
		self.assertEqual(result['batterySocMinFraction'], 0.2)
