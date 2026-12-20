"""Compare saved results without starting another run."""
import csv
import fcntl
from io import StringIO
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup_design as design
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
			for file in ('output_final.html', 'circuit.dss'):
				(directory / file).touch()
			(directory / 'loads.csv').write_text('0,1\n' + '25,10\n' * 8760)
			islands = {f'mg{i}': {'loads': [str(i)]} for i in range(count)}
			(directory / 'allInputData.json').write_text(json.dumps(dict(MODEL_DIR=project, MICROGRIDS=islands,
				CRITICAL_LOADS=['0', '1'], REOPT_INPUTS={'year': 2017})))
			for i, (name, circuit) in enumerate(gui.microgridup._island_circuits(sorted(islands))):
				(directory / f'ultimate_rep_{circuit}.csv').write_text(
					f'Microgrid Name,CapEx ($),Net Present Value ($),New Solar (kW)\n{name},2500,500,0.0125\n')
				folder = directory / f'reopt_{name}'
				folder.mkdir()
				(folder / 'allInputData.json').write_text(json.dumps(dict(outageDuration=48, fuelAvailable=100/count)))
				(folder / 'allOutputData.json').write_text('{}')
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
				'500</td><td>—</td><td>—', '8,759</td><td>8,758</td><td>—', '100</td><td>100</td><td>0',
				'assigned meters', 'fuel per island', 'Grid-connected load voltage &lt;script&gt;', '/load/two'):
			self.assertIn(row, page)

	def test_incomplete_hourly_evidence_is_unavailable(self):
		(self.root / 'two/reopt_mg1/resultsResilience.json').write_text('{}')
		(self.root / 'two/loads.csv').write_text('different')
		page = self.client.get(self.url).get_data(as_text=True)
		self.assertIn('8,759</td><td>—</td><td>—', page)
		self.assertIn('load profiles', page)

	def test_saved_cost_qualifications_stay_with_their_study_and_case(self):
		(self.root / 'one/reopt_mg0/results.json').write_text(json.dumps(dict(
			status='optimal', status_bau='timed-out', relative_gap_bau=.115)))
		(self.root / 'two/reopt_mg1/results.json').write_text(json.dumps(dict(
			status='suboptimal', termination_status='NODE_LIMIT', relative_gap=.078)))
		(self.root / 'two/user_warnings.txt').write_text(
			'mg1 reached the REopt node limit. Old copy.\nmgCentral reached the REopt time limit.\n'
			'mg0 — Generator output falls below the selected 30% minimum.\n')
		with patch.object(gui.microgridup, 'main') as solver:
			page = self.client.get(self.url).get_data(as_text=True)
			rows = self.export()
			solver.assert_not_called()
		self.assertIn('existing-system baseline reached the REopt time limit', page)
		self.assertIn('Estimated savings may change.', page)
		self.assertIn('mg1 reached the REopt node limit', page)
		self.assertIn('A lower-cost design may exist.', page)
		self.assertNotIn('Old copy', page)
		self.assertNotIn('mgCentral', page)
		self.assertLess(page.index('relative gap 11.50%'), page.index('Saved project results'))
		self.assertEqual(page.count('relative gap 7.80%'), 1)
		baseline, alternative = [row for row in rows if row[0] == 'Solver notes']
		self.assertIn('11.50%', baseline[2])
		self.assertEqual(baseline[3], '')
		self.assertEqual(alternative[2], '')
		self.assertIn('7.80%', alternative[3])
		self.assertTrue(any(row[0] == 'Electrical warnings' and 'Generator output' in row[3] for row in rows))

	def test_compare_tolerates_legacy_metadata_and_uses_saved_warnings(self):
		(self.root / 'one/reopt_mg0/results.json').write_text('broken')
		(self.root / 'one/reopt_mg0/allOutputData.json').write_text('{"solverStatus1":"timed-out"}')
		(self.root / 'two/reopt_mg1/results.json').write_text('[]')
		(self.root / 'two/user_warnings.txt').write_text('mg1 reached the REopt time limit. Cost <unknown>.')
		page = self.client.get(self.url).get_data(as_text=True)
		self.assertIn('mg0 reached the REopt time limit.', page)
		self.assertIn('Cost &lt;unknown&gt;', page)
		self.assertNotIn('relative gap 0.00%', page)
		self.assertEqual(len([r for r in self.export() if r[0] == 'Solver notes']), 2)

	def test_compare_uses_build_ids_even_when_displayed_release_matches(self):
		left, right = (self.root / project / 'study_run.json' for project in ('one', 'two'))
		run = dict(version='v2.0.0+changes', microgridup='a'*40, omf='c'*40)
		left.write_text(json.dumps(run))
		right.write_text(json.dumps(dict(run, analysis_seconds=180)))
		self.assertNotIn('software versions', self.client.get(self.url).get_data(as_text=True))
		right.write_text(json.dumps(dict(run, microgridup='b'*40, omf='d'*40)))
		page = self.client.get(self.url).get_data(as_text=True)
		self.assertIn('software versions', page)
		self.assertIn('OMF revision', page)
		self.assertIn('MicrogridUP revision', page)
		rows = self.export()
		self.assertIn(['Software versions', 'MicrogridUP revision', 'a'*40, 'b'*40, '', ''], rows)
		self.assertIn(['Software versions', 'OMF revision', 'c'*40, 'd'*40, '', ''], rows)
		right.write_text('broken')
		self.assertIn(['Software versions', 'MicrogridUP', 'v2.0.0+changes', '', '', ''], self.export())

	def test_implicit_standard_is_distinct_from_quick_solve_only(self):
		self.inputs('two', REOPT_INPUTS=dict(year=2017, solverTolerance=.05))
		self.assertFalse(any(r[1] == 'REopt target gap (%)' for r in self.export()))
		self.inputs('two', REOPT_INPUTS=dict(year=2017, solverTolerance=.15))
		(self.root / 'two/reopt_mg0/results.json').write_text('{"status":"optimal","relative_gap":0.1195}')
		page = self.client.get(self.url).get_data(as_text=True)
		self.assertIn('Quick solve used a 15% target.', page)
		self.assertIn('relative gap of 11.95%', page)
		self.assertIn(['Study inputs', 'REopt target gap (%)', '5.0', '15.0', '', ''], self.export())
		(self.root / 'two/reopt_mg1/results.json').write_text('{"status":"timed-out","relative_gap":0.21}')
		page = self.client.get(self.url).get_data(as_text=True)
		self.assertLess(page.index('relative gap 21.00%'), page.index('more REopt notes'))
		self.assertEqual(page.count('21.00%'), 1)

	def test_reject_invalid_unfinished_or_changed_studies(self):
		for name in ('', 'one', '../two'):
			self.assertEqual(self.client.get('/compare?baseline=one&alternative=' + name).status_code, 400)
		with patch.object(gui, '_input_revision', side_effect=['a', 'b', 'c']):
			self.assertEqual(self.client.get(self.url).status_code, 409)
		(self.root / 'two/ultimate_rep_circuit_plus_mgAll.dss.csv').unlink()
		self.assertIn(b'incomplete or inconsistent', self.client.get(self.url).data)
		(self.root / 'one/0running.txt').touch()
		self.assertIn(b'Both projects must have finished', self.client.get(self.url).data)

	def test_finished_study_compares_while_a_later_attempt_failed_or_runs(self):
		attempt = gui._pending(self.root / 'two')
		attempt.mkdir(parents=True)
		for marker in ('0crashed.txt', '0cancelled.txt'):
			with self.subTest(marker=marker):
				(attempt / marker).touch()
				self.assertEqual(self.client.get('/check_status/two').json['status'], marker[1:-4])
				self.assertTrue(self.client.get('/project_statuses').json['two']['finished'])
				self.assertEqual(self.client.get(self.url).status_code, 200)
				(attempt / marker).unlink()
		# A running attempt holds the lock of its .mgu-run and writes only in .runs until it publishes
		with (attempt / '.mgu-run').open('w') as lock:
			fcntl.flock(lock, fcntl.LOCK_EX)
			lock.write('0' * 32)
			lock.flush()
			self.assertEqual(self.client.get('/check_status/two').json['status'], 'in_progress')
			self.assertEqual(self.client.get(self.url).status_code, 200)
		# A study that never finished stays out
		(self.root / 'two/output_final.html').unlink()
		self.assertFalse(self.client.get('/project_statuses').json['two']['finished'])
		self.assertIn(b'Both projects must have finished', self.client.get(self.url).data)

	def test_report_replaced_during_the_comparison_reads_as_a_change(self):
		def publish(paths, inputs):
			# A rerun publishes its report with two renames while the files are read
			saved = self.root / 'two/allInputData.json'
			replacement = saved.with_name('replacement.json')
			replacement.write_text(saved.read_text())
			replacement.replace(saved)
			raise FileNotFoundError(2, 'No such file or directory', 'ultimate_rep_circuit_plus_mgAll.dss.csv')

		with patch('microgridup_compare.compare', side_effect=publish):
			page = self.client.get(self.url).data
		self.assertIn(b'A project changed while the comparison loaded', page)

	def test_low_generator_output_is_read_from_the_saved_dispatch_as_in_the_overview(self):
		# A report refresh shows this warning in the overview of an older study and keeps its user_warnings.txt as it was
		folder = self.root / 'two/reopt_mg1'
		inputs = dict(json.loads((folder / 'allInputData.json').read_text()), minGenLoading=.3, outage_start_hour=1)
		(folder / 'allInputData.json').write_text(json.dumps(inputs))
		dispatch = [100.] * 8760
		dispatch[0] = 20.
		outputs = dict(sizeDiesel1=100, powerDiesel1=dispatch)
		(folder / 'allOutputData.json').write_text(json.dumps(outputs))
		message = 'mg1 — ' + design._generator_loading_warning(inputs, outputs)['message']
		self.assertIn('in 1 of 48 outage hours', message)
		for saved in ('', message + '\n'):
			with self.subTest(saved=saved):
				(self.root / 'two/user_warnings.txt').write_text(saved)
				page = self.client.get(self.url).get_data(as_text=True)
				self.assertEqual(page.count('Generator output falls below the selected 30% minimum'), 1)
				self.assertNotIn('No electrical warnings were recorded', page.split('two · Electrical warnings')[1])
				rows = [row for row in self.export() if row[0] == 'Electrical warnings']
				self.assertEqual(rows, [['Electrical warnings', 'two', '', message, '', '']])

	def inputs(self, project, **updates):
		path = self.root / project / 'allInputData.json'
		data = json.loads(path.read_text())
		data.update(updates)
		path.write_text(json.dumps(data))
		return data

	def export(self, name='comparison'):
		response = self.client.get(self.url + '&download=' + name)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.mimetype, 'text/csv')
		self.assertEqual(response.headers['Content-Disposition'], f'attachment; filename="{name}.csv"')
		return list(csv.reader(StringIO(response.get_data(as_text=True))))

	def test_meter_assignments_ratings_overrides_and_csv_cells(self):
		one = self.inputs('one')['MICROGRIDS']
		one['mg0'].update(loads=['Clinic', 'library', '=SUM(A1:B1)'], gen_obs_existing=['solar_roof'],
			parameter_overrides={'reopt_inputs': {'dieselFuelCostGal': 3, 'discountRate': .085}})
		self.inputs('one', MICROGRIDS=one, CRITICAL_LOADS=['CLINIC'], LOAD_GROWTH_PERCENT=2)
		two = self.inputs('two')['MICROGRIDS']
		two['mg0'].update(loads=['library', 'school'], parameter_overrides={'reopt_inputs': {'discountRate': .1}},
			switch='  @cell', gen_bus='<script>alert(1)</script>')
		two['mg1'].update(loads=['clinic'], gen_obs_existing=['solar_roof'],
			parameter_overrides={'reopt_inputs': {'dieselFuelCostGal': 3}})
		self.inputs('two', MICROGRIDS=two, CRITICAL_LOADS=['library'], LOAD_GROWTH_PERCENT=3)
		page = self.client.get(self.url).get_data(as_text=True)
		self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', page)
		self.assertIn('assigned critical meters differ', page)
		rows = self.export()
		self.assertTrue(all(len(row) == 6 for row in rows))
		diff = {row[1]: row[2:4] for row in rows}
		self.assertEqual(diff['clinic'], ['mg0 · Critical', 'mg1'])
		self.assertEqual(diff['school'], ['Not assigned', 'mg0'])
		self.assertEqual(diff['library'], ['mg0', 'mg0 · Critical'])
		self.assertEqual(diff['solar_roof'], ['mg0', 'mg1'])
		self.assertEqual(diff['Site load growth (%)'], ['2', '3'])
		self.assertEqual(diff['mg0 · Fuel price ($/gal)'], ['3', ''])
		self.assertEqual(diff['mg1 · Fuel price ($/gal)'], ['', '3'])
		self.assertEqual(diff['mg0 · Discount rate (%/year)'], ['8.5', '10.0'])
		self.assertEqual(diff['mg1 · New Solar (kW)'], ['', '0.0125'])
		self.assertEqual(diff['mg0 (gal)'], ['100.0', '50.0'])
		self.assertEqual(diff['mg0 · Switch'], ['', "'  @cell"])
		self.assertIn("'=sum(a1:b1)", diff)
		self.assertEqual(next(row[4] for row in rows if row[1] == 'Starts meeting target (of 8,760)'), '')

	def test_critical_profile_comparison_uses_effective_hourly_readings_for_each_meter(self):
		self.inputs('one', MICROGRIDS={'mg0': {'loads': ['Clinic', '004']}}, CRITICAL_LOADS=['clinic', '004'])
		self.inputs('two', MICROGRIDS={'mg0': {'loads': ['004']}, 'mg1': {'loads': ['clinic']}},
			CRITICAL_LOADS=['CLINIC', '004'])
		for name in ('one', 'two'):
			(self.root / name / 'loads_original.csv').write_text('clinic,004\n' + '25,10\n' * 8760)
		(self.root / 'one/loads.csv').write_text('Clinic,004,extra\n' + '25,10,-3\n' * 8760)
		alternative = self.root / 'two/loads.csv'
		alternative.write_text('004,CLINIC,extra\n' + '10.00,25.0,87\n' * 8760)
		# Different column order, aliases and noncritical demand do not affect the comparison.
		self.assertIn('8,759</td><td>8,758</td><td>-1', self.client.get(self.url).get_data(as_text=True))
		self.assertEqual(self.export('changed-starts')[1][0], '2')
		# The same source CSV and same hourly sum can conceal different demand per meter.
		alternative.write_text('004,CLINIC,extra\n' + '10,25,87\n' * 8759 + '11,24,87\n')
		reason = 'Critical demand differs for meter “004” at hour 8,760.'
		html = self.client.get(self.url).get_data(as_text=True)
		self.assertIn(reason, html)
		self.assertIn('8,759</td><td>8,758</td><td>—', html)
		self.assertNotIn('Download changed starts', html)
		self.assertEqual(self.client.get(self.url + '&download=changed-starts').status_code, 409)
		rows = self.export()
		self.assertIn(['Start comparison unavailable', reason, '', '', '', ''], rows)
		self.assertIn(['Results', 'Starts meeting target (of 8,760)', '8759', '8758', '', ''], rows)

	def test_legacy_or_incomplete_meter_evidence_preserves_individual_results(self):
		self.inputs('two', CRITICAL_LOADS=['0'])
		path = self.root / 'two/loads.csv'
		for bad in ('', 'other', '0,0\n' + '25,25\n' * 8760, '0\n' + '25\n' * 8759,
				'0\n' + '25\n' * 8761, '0\nNaN\n' + '25\n' * 8759, '0\n' + '25\n' * 8759 + 'inf\n'):
			with self.subTest(prefix=bad[:8], length=len(bad)):
				path.write_text(bad)
				rows = self.export()
				self.assertIn(['Results', 'Starts meeting target (of 8,760)', '8759', '8758', '', ''], rows)
				self.assertTrue(any(row[0] == 'Start comparison unavailable' for row in rows))

	def test_match_the_actual_starts_including_both_directions(self):
		self.inputs('two', CRITICAL_LOADS=['0'])
		# Both miss hour 1, only one misses 2, only two misses 3.
		for project, hours in [('one/reopt_mg0', [47, 47, 48]), ('two/reopt_mg1', [48, 48, 47])]:
			(self.root / project / 'resultsResilience.json').write_text(json.dumps(
				dict(resilience_by_time_step=hours + [48] * 8757)))
		results = {row[1]: row[5] for row in self.export() if row[0] == '2017 · 48 h'}
		self.assertEqual(results, {'Both meet target': '8757', 'Baseline only': '1', 'Alternative only': '1',
			'Neither meets target': '1'})
		self.assertEqual(self.export('changed-starts')[1:], [
			['2', '2017-01-01 01:00', '48', 'Misses', 'Meets'],
			['3', '2017-01-01 02:00', '48', 'Meets', 'Misses']])

	def test_unmatched_or_missing_results_must_not_create_matched_hours(self):
		def unavailable(reason):
			url = self.url + '&download=changed-starts'
			self.assertEqual(self.client.get(url).status_code, 409)
			html = self.client.get(self.url).get_data(as_text=True)
			self.assertIn(reason, html)
			self.assertNotIn('Download changed starts', html)
			self.assertNotIn('Both meet target', html)
			rows = self.export()
			self.assertEqual(next(row[4] for row in rows if row[1] == 'Starts meeting target (of 8,760)'), '')
			self.assertIn(reason, next(row[1] for row in rows if row[0] == 'Start comparison unavailable'))

		unavailable('critical meters differ')
		self.inputs('two', CRITICAL_LOADS=['0'], REOPT_INPUTS={'year': 2020})
		unavailable('same known load year')
		self.inputs('two', REOPT_INPUTS={})
		unavailable('same known load year')
		self.inputs('two', REOPT_INPUTS={'year': 2017})
		folder = self.root / 'two/reopt_mg1'
		(folder / 'allInputData.json').write_text('{"outageDuration":72}')
		unavailable('common outage target')
		(folder / 'allInputData.json').write_text('{"outageDuration":48,"year":2018}')
		unavailable('same known load year')
		(folder / 'resultsResilience.json').write_text('{"resilience_by_time_step":[0]}')
		unavailable('complete hourly replays')

	def test_csv_links_detect_replaced_inputs(self):
		html = self.client.get(self.url).get_data(as_text=True)
		version = re.search(r'revision=([a-f0-9]{64})', html)[1]
		url = self.url + '&download=comparison&revision=' + version
		self.assertEqual(self.client.get(url).status_code, 200)
		self.inputs('two', LOAD_GROWTH_PERCENT=14)
		self.assertEqual(self.client.get(url).status_code, 409)

	def test_bundled_lehigh_results_including_unassigned_meters(self):
		self.url = '/compare?baseline=lehigh1mg&alternative=lehigh4mgs'
		root = Path(__file__).resolve().parents[1] / 'data/projects'
		with patch.object(gui.microgridup, 'PROJ_DIR', str(root)):
			comparison = self.export()
			changed = self.export('changed-starts')
		self.assertIn(['Assigned meters', '670a_residential2', 'mg0', 'Not assigned', '', ''], comparison)
		# Cross-check exports against the independent missed-starts files.
		misses = []
		for name in ('lehigh1mg', 'lehigh4mgs'):
			project = root / name
			islands = json.loads((project / 'allInputData.json').read_text())['MICROGRIDS']
			with (project / 'missed_starts.csv').open(newline='') as stream:
				misses.append({int(row[1]) for row in csv.reader(stream) if row[0] in islands})
		a, b = misses
		self.assertEqual([int(row[5]) for row in comparison[1:] if row[5]],
			[8760 - len(a | b), len(b - a), len(a - b), len(a & b)])
		self.assertEqual([int(row[0]) for row in changed[1:]], sorted(a ^ b))
