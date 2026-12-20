"""The existing Overview reports saved numbers and original build details on refresh."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jinja2 import Template

import microgridup_study as study


class StudyDetailsTests(unittest.TestCase):
	def setUp(self):
		folder = TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(folder.name)
		self.inputs = dict(MICROGRIDS={'a': {'loads': ['School']}, 'b': {'loads': ['town']}},
			CRITICAL_LOADS=['school', 'unassigned', 'TOWN'], BASE_DSS='/private/site.dss',
			LOAD_CSV=r'C:\private\meter.csv', REOPT_INPUTS={'year': 2017, 'analysisYears': 25})
		self.costs = {'CapEx ($)': [1000, 500, 1500], 'Net Present Value ($)': [10, 10, None]}

	def test_joint_count_is_neither_best_island_nor_pooled_comparison(self):
		rows = [dict(target=24, count=8700), dict(target=48, count=8700),
			dict(target='Per island', count=8640), dict(target=48, count=8760)]
		sentence = study.headline(self.inputs, self.costs, rows)
		self.assertIn('$1,500', sentence)
		self.assertIn('individual island targets for 2 critical loads', sentence)
		self.assertIn('8,640 of 8,760', sentence)
		self.assertNotIn('NPV', sentence)
		rows[2]['count'] = None
		self.assertIn('unknown', study.headline(self.inputs, self.costs, rows))
		self.inputs['CRITICAL_LOADS'] = []
		self.assertIn('no critical loads', study.headline(self.inputs, self.costs, rows))

	def test_legacy_report_and_refresh_never_inherit_current_revisions(self):
		Path('reopt_a').mkdir()
		Path('reopt_a/results.json').write_text(json.dumps({'status': 'timed-out', 'solver_seconds': 21.12}))
		with patch.dict(os.environ, MGU_VERSION='development', MGU_REV='a'*40, OMF_REV='b'*40):
			self.assertIn(('Build revisions', 'Not recorded'), study.details(self.inputs, {}))
			study.record_run(45.02)
		with patch.dict(os.environ, MGU_REV='c'*40, OMF_REV='d'*40):
			details = dict(study.details(self.inputs, {'a': 'reopt_a'}))
			self.assertEqual(details['Saved inputs'], 'site.dss, meter.csv')
			self.assertEqual(details['MicrogridUP'], 'a'*12)
			self.assertEqual(details['OMF'], 'b'*12)
			self.assertEqual(details['Analysis time'], '45.0 s')
			self.assertEqual(details['REopt · a'], 'timed-out (21.1 s)')
			self.assertEqual(details['Load year'], 2017)
			study.RUN_FILE.write_text('broken')
			self.assertIn(('Build revisions', 'Not recorded'), study.details(self.inputs, {}))

	def test_quick_solve_reports_recorded_gap_and_distinguishes_limits(self):
		self.inputs['REOPT_INPUTS']['solverTolerance'] = .15
		Path('reopt_a').mkdir()
		Path('reopt_a/results.json').write_text(json.dumps(dict(status='optimal', relative_gap=.1234)))
		Path('reopt_b').mkdir()
		Path('reopt_b/results.json').write_text(json.dumps(dict(status='timed-out', relative_gap=.22)))
		details = dict(study.details(self.inputs, {'a': 'reopt_a', 'b': 'reopt_b'}))
		self.assertEqual(details['Solver mode'], 'Quick solve (15% target)')
		self.assertEqual(details['REopt · a'], '15% target met · relative gap 12.34%')
		self.assertEqual(details['REopt · b'], 'timed-out')

	def test_voltage_and_equipment_links_point_to_the_matching_evidence(self):
		message = 'More than one load voltage is specified on microgrid mg0. Check Oneline diagram.'
		self.assertEqual(study.warning_hint(message)[1], 'Map')
		Path('circuit_oneline.html').touch()
		self.assertEqual(study.warning_hint(message)[2], 'circuit_oneline.html')
		self.assertEqual(study.warning_hint('Pre-existing battery x will not be utilized.')[2], '#island-results')
		for warning in ('Control simulates one 48-hour outage.', 'mg2 critical service voltage was outside'):
			self.assertEqual(study.warning_hint(warning)[1], 'Control')
		self.assertEqual(study.warning_hint('Grid-connected load voltage outside')[2], 'timeseries_load.csv.plot.html')
		self.assertEqual(study.warning_hint('Hosting capacity results are unavailable for a.')[2],
			'hosting_capacity/traditionalGraphTable.html')
		dispatch = 'Grid-connected dispatch for battery_684 is unverified.'
		self.assertFalse(study.warning_hint(dispatch)[2])
		Path('timeseries_gen.csv.plot.html').touch()
		for warning in (dispatch, 'Grid-connected OpenDSS power for solar_684 differed from its schedule.'):
			self.assertEqual(study.warning_hint(warning)[1:], ('Interconnection', 'timeseries_gen.csv.plot.html'))

	def test_warnings_come_first_and_links_use_existing_sections(self):
		note = 'Supporting critical loads across microgrids assumes an AMI metering system.'
		warning = 'mg1 falls short of 48 hours for 50 of 8,760 outage starts.'
		hints = study.warnings_by_priority(f'{note}\n{warning}\n{warning}\n<unknown>')
		template = Path(__file__).resolve().parents[1] / 'templates/template_overview.html'
		page = Template(template.read_text()).render(inputs={}, summary={'Microgrid Name': []},
			warnings=hints, study=[('Load year', '<2017>')])
		self.assertEqual(page.count(warning), 1)
		self.assertLess(page.index(warning), page.index(note))
		self.assertIn('href="#coverage"', page)
		self.assertIn('href="#upgrades"', page)
		self.assertIn('href="view_inputs.html" data-report="Inputs"', page)
		self.assertIn('&lt;unknown&gt;', page)
		self.assertIn('&lt;2017&gt;', page)
		self.assertIn('<summary>Study details</summary>', page)
		self.assertIn('Design warnings and notes (3)', page)

	def test_early_stop_stays_visible_when_individual_warnings_collapse(self):
		limited = dict(status='optimal', status_bau='suboptimal', termination_status_bau='NODE_LIMIT')
		warning, = study.solver_warnings('clinic', limited)
		self.assertIn('existing-system baseline', warning)
		hints = study.warnings_by_priority('one\ntwo\nthree\n' + warning)
		template = Path(__file__).resolve().parents[1] / 'templates/template_overview.html'
		page = Template(template.read_text()).render(inputs={}, summary={'Microgrid Name': []}, warnings=hints)
		first, rest = page.split('<details class="review-group">', 1)
		self.assertIn('REopt stopped early', first)
		self.assertIn('Minimum cost was not proven', first)
		self.assertIn(warning, rest)
		self.assertIn('<summary>REopt limits (1)</summary>', rest)
		self.assertEqual(study.solver_warnings('clinic', dict(status='optimal', status_bau='optimal')), [])

	def test_long_lists_keep_electrical_limits_and_missed_starts_in_view(self):
		messages = ['Existing equipment', 'Before adding generation, the hosting capacity snapshot shows',
			'Supporting critical loads across microgrids assumes AMI', 'mg0 falls short for 8 outage starts',
			'mg1 critical service voltage was outside limits', 'mg2 cannot follow the simulated outage dispatch']
		hints = study.warnings_by_priority('\n'.join(messages))
		template = Path(__file__).resolve().parents[1] / 'templates/template_overview.html'
		page = Template(template.read_text()).render(inputs={}, summary={'Microgrid Name': []}, warnings=hints)
		first, rest = page.split('<details class="review-group">', 1)
		for message in messages[3:]:
			self.assertIn(message, first)
		for message in messages[:3]:
			self.assertIn(message, rest)
		self.assertIn('hosting_capacity/traditionalGraphTable.html', rest)
		for group in ('Interconnection', 'Inputs', 'Notes'):
			self.assertIn(f'<summary>{group} (1)</summary>', rest)

	def test_dispatch_warning_links_and_solver_notes_appear_once(self):
		warning = 'East & West — Generator output falls below the selected 30% minimum'
		limit, = study.solver_warnings('mgEconomic', {'status': 'timed-out'})
		hints = study.warnings_by_priority(f'{warning}\n{limit}\n{warning}')
		template = Path(__file__).resolve().parents[1] / 'templates/template_overview.html'
		page = Template(template.read_text()).render(inputs={}, summary={'Microgrid Name': []},
			warnings=hints, economic_available=True, economic=dict(solver_notes=[limit], rows=[], capital=1, net_capital=1, npv=0))
		self.assertEqual(page.count(limit), 1)
		self.assertEqual(page.count('East &amp; West — Generator'), 1)
		self.assertIn('href="reopt_East%20%26%20West/cleanMicrogridDesign.html#generator-dispatch" data-report="Dispatch"', page)
		self.assertNotIn('Dispatch', study.warning_hint('../bad — Generator output falls below the selected 30% minimum'))
