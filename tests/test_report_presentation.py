"""Check the generated tables and project controls without running a study."""
import datetime
from pathlib import Path
import re
import unittest

from jinja2 import Template


TEMPLATES = Path(__file__).resolve().parents[1] / 'templates'


class ReportPresentationTests(unittest.TestCase):
	def overview(self, **data):
		data.setdefault('summary', {'Microgrid Name': []})
		data.setdefault('inputs', {})
		return Template((TEMPLATES / 'template_overview.html').read_text()).render(**data)

	def test_project_columns_stay_aligned_across_print_groups(self):
		# Numeric bus IDs must remain strings. The portfolio NPV is unavailable.
		page = self.overview(summary={
			'Microgrid Name': ['a', 'b', 'c', 'd', 'e', '<clinic>', 'Summary'],
			'Generation Bus': ['001', '002', '003', '004', '005', '006', ''],
			'NPV ($)': [0, 1000, -2500, 50, 75, 6000, None],
		})
		tables = re.findall(r'<table class="metrics">(.*?)</table>', page, re.S)
		self.assertEqual(len(tables), 2)
		self.assertEqual(re.findall(r'<td>(.*?)</td>', tables[0]), [
			'Generation Bus', '001', '002', '003', '004', '005',
			'NPV ($)', '0', '1,000', '-2,500', '50', '75'])
		self.assertEqual(re.findall(r'<th>(.*?)</th>', tables[1]), ['Microgrid Name', '&lt;clinic&gt;', 'Summary'])
		self.assertEqual(re.findall(r'<td>(.*?)</td>', tables[1]), [
			'Generation Bus', '006', '', 'NPV ($)', '6,000', '&mdash;'])

	def test_warnings_are_distinct_and_project_text_is_escaped(self):
		page = self.overview(warnings='A < B\n\n  A < B \nBus A\nBus a',
			inputs={'DESCRIPTION': '<b>Clinic & school</b>'}, chart_html='<div id="chart"></div>')
		self.assertEqual(re.findall(r'<li>(.*?)</li>', page), ['A &lt; B', 'Bus A', 'Bus a'])
		self.assertIn('Design warnings (3)', page)
		self.assertIn('&lt;b&gt;Clinic &amp; school&lt;/b&gt;', page)
		self.assertIn('<div id="chart"></div>', page)
		for empty in (None, 'None', '  \n'):
			self.assertNotIn('Design warnings', self.overview(warnings=empty))

	def test_shortfalls_include_missing_replay_but_exclude_full_coverage(self):
		page = self.overview(service=[dict(name=name, count=count, target=48)
			for name, count in [('a', 8760), ('b', 8759), ('All islands together', None)]],
			control_completed=False)
		self.assertIn('Electrical performance unverified', page)
		self.assertIn('<td>8,760 / 8,760', page)
		self.assertIn('<td class="shortfall">8,759 / 8,760', page)
		self.assertIn('<td class="shortfall">Unavailable</td>', page)

	def test_project_cards_keep_identifiable_actions_and_sortable_timestamps(self):
		template = Template((TEMPLATES / 'template_home.html').read_text(), autoescape=True)
		page = template.render(projects=['a', 'b'], project_descriptions={'a': '<clinic>'},
			project_timestamps={'a': datetime.datetime(2026, 12, 1, 17, 8, 9)})
		self.assertIn('&lt;clinic&gt;', page)
		self.assertIn('datetime="2026-12-01T17:08:09"', page)
		self.assertEqual(page.count('<time '), 1)
		for name in ('a', 'b'):
			for action in ('Edit', 'Duplicate', 'Delete'):
				self.assertIn(f'aria-label="{action} {name}"', page)
