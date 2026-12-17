"""Regression tests for historical outage replay. No optimization or network access required."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

import microgridup_resilience as resilience
import microgridup_validation as validation


class OutageReplayTest(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(tmp.name)
		Path('circuit.dss').write_text("""new object=line.01 bus1=source.1 bus2=upstream.1
new object=line.1 bus1=upstream.1 bus2=island.1
new object=line.001 bus1=island.1 bus2=branch.1
new object=transformer.txa buses=[branch.1,secondary.1]
new object=line.na bus1=secondary.1 bus2=end.1
new object=load.004 bus1=end.1
new object=load.clinic bus1=end.1
new object=load.outside bus1=upstream.1
""")
		Path('reopt_mg').mkdir()
		Path('reopt_mg/allOutputData.json').write_text('{"avgOutage1": 1}')
		self.data = {'MICROGRIDS': {'mg': {'switch': '1', 'loads': ['004', 'Clinic']}}, 'CRITICAL_LOADS': ['CLINIC']}

	def replay(self, *rows):
		Path('outages.csv').write_text('ComponentAff,Start,Finish,Duration_min,Meters Affected\n' + '\n'.join(rows))
		validation.raise_for_invalid_outages_csv('outages.csv')
		tree = resilience.dssConvert.dssToTree('circuit.dss')
		self.warnings = validation.get_outages_csv_warnings('outages.csv', resilience.dssConvert.evilDssTreeToGldTree(tree))
		with patch.object(resilience.go.Figure, 'to_html', autospec=True, return_value='') as render:
			resilience.main('outages.csv', self.data, 'circuit.dss', 'report.html')
		self.charts = {trace.name: dict(zip(trace.x, trace.y)) for call in render.call_args_list for trace in call.args[0].data}
		return pd.read_html(io.StringIO(Path('report.html').read_text()), keep_default_na=False, index_col=0)[0]

	def test_numeric_ids_are_identifiers_in_all_numeric_columns(self):
		table = self.replay(
			' 001 ,2020-01-01 01:00,2020-01-01 01:30,30, 004 ',
			'1,2020-01-01 02:00,2020-01-01 02:30,30,004',
			'01,2020-01-01 03:00,2020-01-01 04:30,90,004')
		self.assertEqual(self.warnings, [])
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [30, 0, 30])
		self.assertEqual(table['Customer Outage Minutes'].tolist(), [30, 30, 90])
		self.assertEqual(self.charts['Microgrid (2020)']['SAIDI'], 20)

	def test_transformer_literal_na_and_case_insensitive_names(self):
		table = self.replay(
			' TXa ,2020-01-01 01:00,2020-01-01 01:15,15,cLinIc',
			'NA,2020-01-01 02:00,2020-01-01 02:45,45,clinic',
			'1,2020-01-01 03:00,2020-01-01 03:15,15,CLINIC')
		self.assertEqual(self.warnings, [])
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [15, 45, 0])
		self.assertEqual(self.charts['Critical Inside Microgrid']['CAIDI'], 30)

	def test_history_and_timeline_include_meters_outside_island(self):
		table = self.replay(
			'01,2020-01-01 01:00,2020-01-01 01:15,15,clinic outside',
			'01,2020-02-01 01:00,2020-02-01 02:30,90,clinic outside',
			'1,2020-03-01 01:00,2020-03-01 01:20,20,  ')
		self.assertEqual(table['Microgrid Meters Affected'][0], 'outside')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [15, 120, 0])
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-01': 15, '2020-02': 120, '2020-03': 0})
		self.assertEqual(self.charts['Microgrid (2020)']['SAIDI'], 45)

	def test_fully_mitigated_year_has_full_availability(self):
		table = self.replay('1,2020-01-01 01:00,2020-01-01 02:00,60,clinic')
		self.assertEqual(table['Microgrid Meter Count'][0], 0)
		self.assertEqual(self.charts['Microgrid (2020)']['ASAI'], 1)

	def test_lehigh_four_microgrid_history(self):
		# The bundled example has 100 numeric component IDs. Each island survives
		# every external event, while three internal lines interrupt critical loads.
		report = Path('report.html').resolve()
		os.chdir(Path(__file__).resolve().parent / 'data/projects/lehigh4mgs')
		data = json.loads(Path('allInputData.json').read_text())
		with patch.object(resilience.go.Figure, 'to_html', return_value=''):
			resilience.main('outages.csv', data, 'circuit_plus_mgAll.dss', report)
		table = pd.read_html(io.StringIO(report.read_text()), keep_default_na=False, index_col=0)[0]
		self.assertEqual(len(table), 100)
		critical = set(data['CRITICAL_LOADS'])
		interruptions = 0
		for _, row in table.iterrows():
			actual = critical.intersection(row['Microgrid Meters Affected'].split())
			expected = critical.intersection(row['Meters Affected'].split()) if row['ComponentAff'] in (645646, 692675, 684652) else set()
			self.assertEqual(actual, expected)
			interruptions += len(actual)
		self.assertEqual(interruptions, 46)

	def test_no_interrupted_meters(self):
		table = self.replay('1,2020-01-01 01:00,2020-01-01 02:00,60,  ')
		self.assertEqual(table['Customer Outage Minutes'][0], 0)
		self.assertEqual(table['Microgrid Customer Outage Minutes'][0], 0)
		self.assertEqual(self.charts['Microgrid (2020)']['ASAI'], 1)

	def test_year_rollover_and_unknown_ids(self):
		self.replay(
			'01,2020-12-31 23:30,2021-01-01 01:00,90,clinic',
			'x99,2020-01-01 01:00,2020-01-01 01:30,30,missing')
		self.assertIn('missing', self.warnings[0])
		self.assertIn('x99', self.warnings[1])
		self.assertEqual(self.charts['Microgrid (2020)']['SAIDI'], 10)
		self.assertEqual(self.charts['Microgrid (2021)']['SAIDI'], 10)


if __name__ == '__main__':
	unittest.main()
