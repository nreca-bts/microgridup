"""Compare saved results without starting another run."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup_gui as gui


class CompareProjects(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		projects = patch.object(gui.microgridup, 'PROJ_DIR', temp.name)
		projects.start()
		self.addCleanup(projects.stop)
		self.client = gui.app.test_client()
		self.url = '/compare?baseline=one&alternative=two'
		for project, count in (('one', 1), ('two', 2)):
			directory = self.root / project
			directory.mkdir()
			for file in ('output_final.html', 'loads.csv', 'circuit.dss'):
				(directory / file).touch()
			islands = {f'mg{i}': {'loads': [str(i)]} for i in range(count)}
			(directory / 'allInputData.json').write_text(json.dumps(dict(MODEL_DIR=project, MICROGRIDS=islands,
				CRITICAL_LOADS=['0', '1'], REOPT_INPUTS={'year': 2017})))
			for i, (name, circuit) in enumerate(gui.microgridup._island_circuits(sorted(islands))):
				(directory / f'ultimate_rep_{circuit}.csv').write_text(
					f'Microgrid Name,CapEx ($),Net Present Value ($),New Solar (kW)\n{name},2500,500,0.0125\n')
				folder = directory / f'reopt_{name}'
				folder.mkdir()
				(folder / 'allInputData.json').write_text(json.dumps(dict(outageDuration=48, fuelAvailable=100/count)))
				hours = [48] * 8760
				hours[i] = 47
				(folder / 'resultsResilience.json').write_text(json.dumps(dict(resilience_by_time_step=hours)))

	def test_compare_totals_and_coincident_starts_without_solving(self):
		(self.root / 'two' / 'user_warnings.txt').write_text('Grid-connected load voltage <script>alert(1)</script>')
		with patch.object(gui.microgridup, 'main') as solver:
			response = self.client.get(self.url)
			solver.assert_not_called()
		self.assertEqual(response.status_code, 200)
		page = response.get_data(as_text=True)
		for row in ('2,500</td><td>5,000</td><td>+2,500', '0.0125</td><td>0.025</td><td>+0.0125',
				'500</td><td>—</td><td>—', '8,759</td><td>8,758</td><td>-1', '100</td><td>100</td><td>0',
				'assigned meters', 'fuel per island', 'Grid-connected load voltage &lt;script&gt;', '/load/two'):
			self.assertIn(row, page)

	def test_incomplete_hourly_evidence_is_unavailable(self):
		(self.root / 'two/reopt_mg1/resultsResilience.json').write_text('{}')
		(self.root / 'two/loads.csv').write_text('different')
		page = self.client.get(self.url).get_data(as_text=True)
		self.assertIn('8,759</td><td>—</td><td>—', page)
		self.assertIn('load profiles', page)

	def test_reject_invalid_unfinished_or_changed_studies(self):
		for name in ('', 'one', '../two'):
			self.assertEqual(self.client.get('/compare?baseline=one&alternative=' + name).status_code, 400)
		with patch.object(gui, '_input_revision', side_effect=['a', 'b', 'c']):
			self.assertEqual(self.client.get(self.url).status_code, 409)
		(self.root / 'two/ultimate_rep_circuit_plus_mgAll.dss.csv').unlink()
		self.assertIn(b'incomplete or inconsistent', self.client.get(self.url).data)
		(self.root / 'one/0running.txt').touch()
		self.assertIn(b'Both projects must have finished', self.client.get(self.url).data)
