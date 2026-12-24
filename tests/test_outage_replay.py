"""Tests of the historical outage replay through omf's outageResilience. No optimization or network access required."""
import copy
import io
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import opendssdirect as dss
import pandas as pd

import microgridup as mgu
import microgridup_resilience as resilience
import microgridup_validation as validation


# A feeder with one microgrid behind switch 1, whose recloser clears every fault behind it. The transformer has a fuse. A fault on line 01 is
# cleared at the source.
CIRCUIT = """clear
new object=circuit.small bus1=source.1.2.3 basekv=12.47 pu=1.0 phases=3
new object=line.01 bus1=source.1.2.3 bus2=upstream.1.2.3 phases=3 length=0.1 units=mi
new object=line.1 bus1=upstream.1.2.3 bus2=island.1.2.3 phases=3 length=0.1 units=mi switch=y
new object=line.001 bus1=island.1.2.3 bus2=branch.1.2.3 phases=3 length=0.1 units=mi
new object=transformer.txa phases=3 windings=2 buses=[branch.1.2.3,secondary.1.2.3] conns=[wye,wye] kvs=[12.47,0.48] kvas=[500,500] xhl=5
new object=line.na bus1=secondary.1.2.3 bus2=end.1.2.3 phases=3 length=0.01 units=mi
new object=line.open bus1=source.1.2.3 bus2=spare.1.2.3 phases=3 length=0.1 units=mi enabled=false
new object=load.004 bus1=branch.1.2.3 phases=3 kv=12.47 kw=10
new object=load.clinic bus1=end.1.2.3 phases=3 kv=0.48 kw=10
new object=load.outside bus1=upstream.1.2.3 phases=3 kv=12.47 kw=10
new object=recloser.r1 monitoredobj=line.1 monitoredterm=1 phasetrip=100 groundtrip=50
set voltagebases=[12.47,0.48]
calcvoltagebases
solve
"""
# The minutes that a load is out while the microgrid takes over
TAKEOVER = 10 / 60
FIXTURES = Path(__file__).resolve().parent / 'fixtures'


class OutageReplayTest(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(tmp.name)
		Path('circuit.dss').write_text(CIRCUIT)
		Path('reopt_mg').mkdir()
		Path('reopt_mg/allOutputData.json').write_text('{"avgOutage1": 1}')
		self.data = {'MICROGRIDS': {'mg': {'switch': '1', 'loads': ['004', 'Clinic']}}, 'CRITICAL_LOADS': ['CLINIC']}

	def set_hours(self, hours, name='mg'):
		Path(f'reopt_{name}/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': hours}))

	def replay(self, *rows, header='ComponentAff,Start,Finish,Duration_min'):
		Path('outages.csv').write_text(header + '\n' + '\n'.join(rows))
		validation.raise_for_invalid_outages_csv('outages.csv')
		tree = resilience.dssConvert.dssToTree('circuit.dss')
		self.warnings = validation.get_outages_csv_warnings('outages.csv', resilience.dssConvert.evilDssTreeToGldTree(tree))
		with patch.object(resilience.go.Figure, 'to_html', autospec=True, return_value='') as render:
			resilience.main('outages.csv', self.data, 'circuit.dss', 'report.html')
		self.charts = {trace.name: dict(zip(trace.x, trace.y)) for call in render.call_args_list for trace in call.args[0].data}
		self.report = Path('report.html').read_text()
		self.output = json.loads(Path('outage_resilience/allOutputData.json').read_text())
		return pd.read_html(io.StringIO(self.report), keep_default_na=False, index_col=0)[0]

	def assertMinutes(self, table, before, after):
		"""Compare the customer-minutes of each row without and with the microgrid."""
		for column, expected in (('Customer Outage Minutes', before), ('Microgrid Customer Outage Minutes', after)):
			actual = [float(value) if value != '' else None for value in table[column]]
			self.assertEqual(actual, [None if value is None else round(value, 2) for value in expected])

	def assertTabMatchesModel(self, table):
		"""Tie the table and the charts to the model's results, and those to the stretches of its interruptions file."""
		results = self.output['recordResults']
		by_line = {int(row['outage_id']): row for row in results['outages']}
		for line, row in table.iterrows():
			if line not in by_line:
				self.assertEqual((row['Meters Affected'], row['Meter Count'], row['Customer Outage Minutes']), ('', '', ''))
				self.assertNotEqual(row['Replay Note'], '')
				continue
			for prefix, circuit in (('', 'existing'), ('Microgrid ', 'upgraded')):
				outage = by_line[line][circuit]
				self.assertEqual(row[f'{prefix}Meters Affected'], ' '.join(outage['loads']) or 'None')
				self.assertEqual(int(row[f'{prefix}Meter Count']), outage['load_count'])
				self.assertAlmostEqual(float(row[f'{prefix}Customer Outage Minutes']), outage['customer_minutes'], delta=.0051)
			self.assertEqual(row['Microgrid Meters Carried'], ' '.join(by_line[line]['upgraded']['carried_loads']) or 'None')
		self.assertEqual(set(by_line) - set(table.index), set())
		stretches = pd.read_csv('outage_resilience/existing_vs_upgraded_interruptions.csv', parse_dates=['start', 'end'])
		for circuit, scenario, minutes in (('Existing circuit', 'Without Microgrid', 'Customer Outage Minutes'),
				('Upgraded circuit', 'Microgrid', 'Microgrid Customer Outage Minutes')):
			out = stretches[(stretches['circuit'] == circuit) & (stretches['kind'] != 'fed')]
			months = out.groupby(out['start'].dt.strftime('%Y-%m'))['minutes'].sum()
			for month, value in self.charts[minutes].items():
				self.assertAlmostEqual(value, months.get(month, 0), delta=.0051)
			self.assertAlmostEqual(sum(self.charts[minutes].values()), out['minutes'].sum(), delta=.01 * len(months))
			for year in {int(name[-5:-1]) for name in self.charts if name.startswith(f'{scenario} (')}:
				inYear = out[out['start'].dt.year == year]
				sustained = inYear.loc[inYear['minutes'] > 200 / 60, 'minutes']
				chart = self.charts[f'{scenario} ({year})']
				self.assertAlmostEqual(chart['SAIDI'], sustained.sum() / self.load_count, delta=.00051)
				self.assertAlmostEqual(chart['SAIFI'], len(sustained) / self.load_count, delta=.00051)
				self.assertAlmostEqual(chart['CAIDI'], sustained.mean() if len(sustained) else 0, delta=.00051)
				self.assertAlmostEqual(chart['MAIFI'], (len(inYear) - len(sustained)) / self.load_count, delta=.00051)

	# - Who is out, and what the microgrid carries

	def test_small_case_by_hand(self):
		# Three loads. Line 01 puts all of them out. The microgrid carries the clinic for one hour of the two and sheds 004. Line 001 is inside the
		# microgrid, so its recloser puts out both loads of the microgrid and nothing carries them. The recloser clears the short fault too.
		table = self.replay(
			'01,2020-01-01 01:00,2020-01-01 03:00,120',
			'001,2020-02-01 01:00,2020-02-01 02:00,60',
			'TXa,2020-02-02 01:00:00,2020-02-02 01:03:20,3.3333')
		self.assertEqual(self.warnings, [])
		self.assertEqual(table.index.tolist(), [2, 3, 4])
		self.assertEqual(table['Meters Affected'].tolist(), ['004 clinic outside', '004 clinic', '004 clinic'])
		self.assertEqual(table['Microgrid Meters Affected'].tolist(), ['004 clinic outside', '004 clinic', '004 clinic'])
		self.assertEqual(table['Microgrid Meters Carried'].tolist(), ['clinic', 'None', 'None'])
		self.assertMinutes(table, [360, 120, 400 / 60], [300 + TAKEOVER, 120, 400 / 60])
		self.assertEqual(table['Average Microgrid Duration_min'].tolist(), [100.06, 60, 3.33])
		self.assertEqual(table['Meter Count'].tolist(), [3, 2, 2])
		# Exactly 200 seconds is momentary. With the microgrid, the clinic's takeover is momentary too, and its last hour is sustained.
		hours = 3 * 366 * 1440
		self.assertEqual(self.charts['Without Microgrid (2020)'],
			dict(SAIDI=160, SAIFI=1.667, CAIDI=96, ASAI=round(1 - 480 / hours, 8), MAIFI=.667))
		self.assertEqual(self.charts['Microgrid (2020)'],
			dict(SAIDI=140, SAIFI=1.667, CAIDI=84, ASAI=round(1 - 420 / hours, 8), MAIFI=1))
		self.assertEqual({name: trace['CAIDI'] for name, trace in self.charts.items() if name.endswith('side Microgrid')}, {
			'Noncritical Outside Microgrid': 120, 'Noncritical Inside Microgrid': 90, 'Critical Inside Microgrid': 60, 'Critical Outside Microgrid': 0})
		self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-01': 360, '2020-02': 126.67})
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-01': 300.17, '2020-02': 126.67})
		# The tab shows the model's own numbers.
		results = self.output['recordResults']
		self.assertEqual([row['outage_id'] for row in results['outages']], ['3', '2', '4'])
		self.assertAlmostEqual(results['years'][0]['upgraded']['saidi'], 140)

	def test_model_runs_without_a_search_and_with_shedding(self):
		self.replay('01,2020-01-01 01:00,2020-01-01 03:00,120')
		inputs = json.loads(Path('outage_resilience/allInputData.json').read_text())
		self.assertEqual({key: inputs[key] for key in ('defaultModelUpgrades', 'budget', 'islandLoadShedding', 'outageSource')},
			dict(defaultModelUpgrades='off', budget='', islandLoadShedding='on', outageSource='outages'))
		self.assertEqual(float(inputs['momentaryMinutes']) * 60, 200)
		self.assertEqual(self.output['greedySteps'], [])
		self.assertEqual(self.output['settings']['islands'], 1)
		self.assertTrue(Path(dss.Basic.DataPath()).is_dir())
		# The folder is remade, and the example files of the model are gone.
		Path('outage_resilience/stale.csv').touch()
		self.replay('01,2020-01-01 01:00,2020-01-01 03:00,120')
		names = {path.name for path in Path('outage_resilience').iterdir()}
		self.assertFalse(names & {'stale.csv', 'iowa240.clean.dss.omd', 'input_customers.csv', 'input_customUserUpgrades.csv', 'runtime', 'circuit.omd'})
		self.assertLessEqual({'allInputData.json', 'allOutputData.json', 'input_outages.csv', 'log_warnings.csv', 'island_loads.csv'}, names)

	def test_model_warnings_are_shown_verbatim(self):
		self.replay('01,2020-01-01 01:00,2020-01-01 03:00,120')
		warnings = pd.read_csv('outage_resilience/log_warnings.csv')['warning']
		self.assertTrue(any('cleared at the source' in warning for warning in warnings))
		section = self.report[self.report.index('Warnings from outageResilience'):]
		for warning in warnings:
			self.assertIn(f'<li>{resilience.escape(warning)}</li>', section)

	def test_reversed_line_and_nested_switch(self):
		# Reverse a line of the feeder and put the clinic in a second microgrid behind the transformer.
		self.data['CRITICAL_LOADS'].append('004')
		path = Path('circuit.dss')
		path.write_text(path.read_text().replace('bus1=island.1.2.3 bus2=branch.1.2.3', 'bus1=branch.1.2.3 bus2=island.1.2.3'))
		self.data['MICROGRIDS'] = {
			'mg': {'gen_bus': 'island', 'switch': ['', '1'], 'loads': ['004']},
			'inner': {'gen_bus': 'secondary', 'switch': 'txa', 'loads': ['clinic']}}
		Path('reopt_inner').mkdir()
		Path('reopt_inner/allOutputData.json').write_text('{"avgOutage1": 1}')
		table = self.replay(
			'001,2020-01-01 01:00,2020-01-01 01:30,30',
			'na,2020-01-02 01:00,2020-01-02 01:15,15')
		self.assertEqual(table['Microgrid Meters Carried'].tolist(), ['clinic', 'None'])
		self.assertMinutes(table, [60, 15], [30 + TAKEOVER, 15])

	def add_commands(self, *commands):
		path = Path('circuit.dss')
		path.write_text(path.read_text().replace('set voltagebases', '\n'.join(commands) + '\nset voltagebases'))

	def test_fault_location_uses_the_edited_terminal_of_a_line(self):
		# Line 001 starts outside the microgrid until the edit moves it behind the switch.
		path = Path('circuit.dss')
		path.write_text(path.read_text().replace('bus1=island.1.2.3 bus2=branch', 'bus1=upstream.1.2.3 bus2=branch'))
		self.add_commands('edit line.001 bus1=island.1.2.3')
		table = self.replay('001,2020-01-01 01:00,2020-01-01 01:15,15', '01,2020-01-02 01:00,2020-01-02 01:15,15')
		self.assertEqual(table['Meters Affected'].tolist(), ['004 clinic', '004 clinic outside'])
		self.assertEqual(table['Microgrid Meters Carried'].tolist(), ['None', 'clinic'])
		self.assertMinutes(table, [30, 45], [30, 30 + TAKEOVER])

	def test_disabled_line_carries_no_power(self):
		# The spare line would close a loop from the source to the end of the feeder. The last two commands are how omf's import_circuit() writes a
		# disabled line.
		spare = 'new object=line.spare bus1=source.1.2.3 bus2=branch.1.2.3 phases=3 length=0.1 units=mi'
		for commands in ([spare, 'disable line.spare'], [spare + ' enabled=yes', 'edit object=line.spare enabled=no']):
			with self.subTest(commands=commands):
				Path('circuit.dss').write_text(CIRCUIT)
				self.add_commands(*commands)
				table = self.replay('spare,2020-01-01 01:00,2020-01-01 02:00,60', '001,2020-01-02 01:00,2020-01-02 01:15,15')
				self.assertEqual(table['Replay Note'].tolist(), ['Left out. spare carries no power in the circuit, since it is normally open.', ''])
				self.assertEqual(table['Meters Affected'][3], '004 clinic')
		Path('circuit.dss').write_text(CIRCUIT)
		self.add_commands(spare)
		with self.assertRaisesRegex(Exception, 'closed loop'):
			self.replay('001,2020-01-02 01:00,2020-01-02 01:15,15')

	def test_imported_circuit_keeps_its_disabled_line_open(self):
		self.add_commands('new object=line.spare bus1=source.1.2.3 bus2=branch.1.2.3 phases=3 length=0.1 units=mi', 'disable line.spare')
		Path('circuit.dss').rename('upload.dss')
		resilience.dssConvert.import_circuit('upload.dss', 'circuit.dss')
		self.assertIn('edit object=line.spare enabled=no', Path('circuit.dss').read_text().lower())
		table = self.replay('spare,2020-01-01 01:00,2020-01-01 02:00,60', '001,2020-01-02 01:00,2020-01-02 01:15,15')
		self.assertIn('normally open', table['Replay Note'][2])
		self.assertMinutes(table, [None, 30], [None, 30])

	def test_disabled_loads_are_not_customers(self):
		# 004 is a critical load of the microgrid and the disabled one. The model stops at a disabled load in its islands or critical loads file.
		self.data['CRITICAL_LOADS'].append('004')
		row = '01,2020-01-01 01:00,2020-01-01 02:00,60'
		self.replay(row)
		self.assertEqual(self.charts['Without Microgrid (2020)']['SAIFI'], 1)
		for command in ('disable load.004', 'edit object=load.004 enabled=no', None):
			with self.subTest(command=command):
				Path('circuit.dss').write_text(CIRCUIT if command else CIRCUIT.replace('bus1=branch.1.2.3 phases=3 kv=12.47 kw=10',
					'bus1=branch.1.2.3 phases=3 kv=12.47 kw=10 enabled=no'))
				if command:
					self.add_commands(command)
				table = self.replay(row, 'load.004,2020-02-01 01:00,2020-02-01 02:00,60')
				self.assertEqual(table['Meters Affected'][2], 'clinic outside')
				self.assertIn('Left out.', table['Replay Note'][3])
				self.assertMinutes(table, [120, None], [60 + TAKEOVER, None])
				# Two customers are left, and both are out once.
				self.assertEqual(self.charts['Without Microgrid (2020)']['SAIFI'], 1)
				self.assertEqual(self.charts['Without Microgrid (2020)']['SAIDI'], 60)
				for name in ('input_islands.csv', 'input_criticalLoads.csv'):
					self.assertNotIn('004', Path('outage_resilience', name).read_text())
				self.assertIn('004', self.report[self.report.index('Warnings from outageResilience'):self.report.index('Full Outage History')])

	def test_wizard_circuit_with_one_substation(self):
		# The page writes a circuit object that feeds nothing and a Vsource at the substation. Each feeder starts there with a breaker.
		shutil.copy(FIXTURES / 'wizard_base_3mg.dss', 'circuit.dss')
		self.data = {'MICROGRIDS': {'mg': {'switch': 'reg1', 'loads': ['675a_hospital', '675b_residential1', '675c_residential1']}},
			'CRITICAL_LOADS': ['675a_hospital']}
		table = self.replay('reg1,2020-01-01 01:00,2020-01-01 03:00,120', 'reg2,2020-02-01 01:00,2020-02-01 02:00,60')
		self.assertEqual(self.warnings, [])
		self.assertEqual(table['Microgrid Meters Carried'].tolist(), ['675a_hospital', 'None'])
		self.assertMinutes(table, [360, 120], [300 + TAKEOVER, 120])
		self.load_count = 15
		self.assertTabMatchesModel(table)

	def test_mackelroy_internal_transformer_overlaps_protected_feeder(self):
		# On a feeder of 194 loads, the feeder breaker, a transformer inside the microgrid and the microgrid's switch fail in turn over New Year.
		# load_3002 is out from 23:30 to 02:00 without the microgrid. Its hour of backup starts at 23:30. The transformer cuts it off from 00:15 to
		# 00:45, and by then the hour is over, so it is out for 105 minutes and the takeover.
		shutil.copy(FIXTURES / 'mackelroy.dss', 'circuit.dss')
		self.data = {'MICROGRIDS': {'mg': {'switch': 'l_3003_3002', 'gen_bus': 'bus3002', 'loads': ['load_3002']}}, 'CRITICAL_LOADS': ['load_3002']}
		table = self.replay('CB_301,2020-12-31 23:30,2021-01-01 01:40,130', 'Line.l_3003_3002,2021-01-01 00:30,2021-01-01 02:00,90',
			'Transformer.t_3002,2021-01-01 00:15,2021-01-01 00:45,30')
		self.assertEqual(self.warnings, [])
		stretches = pd.read_csv('outage_resilience/existing_vs_upgraded_interruptions.csv')
		out = stretches[(stretches['load_name'] == 'load_3002') & (stretches['kind'] != 'fed')].groupby('circuit')['minutes'].sum()
		self.assertAlmostEqual(out['Existing circuit'], 150, places=4)
		self.assertAlmostEqual(out['Upgraded circuit'], 105 + TAKEOVER, places=4)
		self.load_count = 194
		self.assertTabMatchesModel(table)

	def test_overlapping_and_touching_outages_match_a_minute_by_minute_check(self):
		# Each case is a day of random faults above the microgrid, which has 15 minutes of backup. The clinic is out for every faulted minute
		# without backup, and for one takeover in each interruption that the backup carries.
		import random
		rng = random.Random(741)
		self.set_hours([.25] * 8760)
		rows, before, after = [], 0, 0
		for day in range(1, 13):
			faults = [(0, 15), (15, 21)] + [(start := rng.randrange(20, 60), start + rng.randrange(4, 12)) for _ in range(4)]
			# The converter joins overlapping rows of one component, so alternate two components above the clinic's loads.
			rows += [f'{("01", "1")[i % 2]},2021-03-{day:02} 01:{start:02},2021-03-{day:02} {1 + end // 60:02}:{end % 60:02},{end - start}'
				for i, (start, end) in enumerate(faults)]
			interruptions = []
			for start, end in sorted(faults):
				if interruptions and start < interruptions[-1][1]:
					interruptions[-1][1] = max(end, interruptions[-1][1])
				else:
					interruptions.append([start, end])
			previous_end = cutoff = None
			for start, end in interruptions:
				if previous_end is None or start > previous_end:
					cutoff = start + 15
				carried = max(0, min(end, cutoff) - start)
				before += end - start
				after += end - start - carried + (TAKEOVER if carried else 0)
				previous_end = end
		self.replay(*rows)
		stretches = pd.read_csv('outage_resilience/existing_vs_upgraded_interruptions.csv')
		out = stretches[(stretches['load_name'] == 'clinic') & (stretches['kind'] != 'fed')].groupby('circuit')['minutes'].sum()
		self.assertAlmostEqual(out['Existing circuit'], before, places=3)
		self.assertAlmostEqual(out['Upgraded circuit'], after, places=3)
		self.assertLess(after, before)

	# - The survival hours

	def test_hours_use_the_start_hour_on_a_nonleap_calendar(self):
		hours = [0] * 8760
		hours[0] = 0.5
		hours[(31 + 27) * 24 + 1] = 0.25  # February 28 at 01:00
		hours[-1] = 2
		self.set_hours(hours)
		self.data['CRITICAL_LOADS'] = ['clinic', '004', 'outside']
		self.data['MICROGRIDS']['mg']['loads'] = ['Clinic', '004']
		table = self.replay(
			'01,2020-01-01 00:30,2020-01-01 02:00,90',
			'01,2020-02-29 01:10,2020-02-29 02:10,60',
			'01,2020-03-01 01:10,2020-03-01 02:10,60',
			'01,2020-12-31 23:15,2021-01-01 00:45,90')
		self.assertMinutes(table, [270, 180, 180, 270], [90 + 2 * (60 + TAKEOVER), 60 + 2 * (45 + TAKEOVER), 180, 90 + 2 * TAKEOVER])
		self.assertIn('February 29', self.report)
		self.assertNotIn('Legacy average', self.report)
		self.assertNotIn('December 31', self.report)

	def test_leap_load_year_becomes_a_365_day_year(self):
		hours = list(range(8760))
		fitted = resilience._model_year(hours, '2024')
		self.assertEqual(len(fitted), 8760)
		# February 28 and March 1 follow each other. REopt's last hour is December 30 at 23:00, and December 31 has none.
		self.assertEqual(fitted[58 * 24 + 23:59 * 24 + 1], [58 * 24 + 23, 60 * 24])
		self.assertEqual(fitted[363 * 24 + 23:], [8759] + [0] * 24)
		for year in (None, 2023, 2100):
			self.assertIs(resilience._model_year(hours, year), hours)
		self.data['REOPT_INPUTS'] = {'year': 2024}
		self.set_hours([1] * 8760)
		table = self.replay(
			'01,2021-12-30 23:15,2021-12-31 00:15,60',
			'01,2021-12-31 23:15,2022-01-01 00:15,60')
		self.assertMinutes(table, [180, 180], [120 + TAKEOVER, 180])
		self.assertIn('REopt has no December 31 start hours for mg', self.report)

	def test_load_year_override_and_legacy_average_use_different_calendars(self):
		self.data['REOPT_INPUTS'] = {'year': 2023}
		self.data['MICROGRIDS']['mg']['parameter_overrides'] = {'reopt_inputs': {'year': '2024'}}
		event = '01,2021-12-31 23:15,2022-01-01 00:15,60'
		self.assertMinutes(self.replay(event), [180], [120 + TAKEOVER])
		self.assertIn('Legacy average survival used for mg', self.report)
		self.set_hours([1] * 8760)
		self.assertMinutes(self.replay(event), [180], [180])
		del self.data['MICROGRIDS']['mg']['parameter_overrides']
		self.assertMinutes(self.replay(event), [180], [120 + TAKEOVER])
		self.assertNotIn('Legacy average', self.report)

	def test_embedded_hourly_profile_precedes_legacy_average(self):
		output = Path('reopt_mg/allOutputData.json')
		output.write_text(json.dumps({'resilience1': [0, 2] * 4380, 'avgOutage1': 1}))
		table = self.replay(
			'01,2020-01-01 00:00,2020-01-01 00:30,30',
			'01,2020-01-01 01:00,2020-01-01 02:30,90')
		self.assertMinutes(table, [90, 270], [90, 180 + TAKEOVER])
		self.assertNotIn('Legacy average', self.report)
		output.write_text(json.dumps({'resilience1': [True] * 8760, 'avgOutage1': 1}))
		with self.assertRaisesRegex(ValueError, 'resilience1'):
			self.replay('01,2020-01-01 00:00,2020-01-01 00:30,30')

	def test_invalid_hourly_profiles_do_not_silently_use_the_average(self):
		for hours in ([1], [-1] * 8760, [None] * 8760):
			self.set_hours(hours)
			with self.assertRaisesRegex(ValueError, 'resilience_by_time_step'):
				self.replay('01,2020-03-01 01:00,2020-03-01 02:30,90')

	# - The microgrids

	def test_microgrid_without_a_usable_switch_is_left_out(self):
		self.data['MICROGRIDS']['mg']['loads'] = ['004']
		for name, mg, reason in (
				('blank', {'switch': '', 'loads': ['clinic']}, 'It has no switch.'),
				('idle', {'switch': 'open', 'loads': ['clinic']}, 'open carries no power in the circuit as uploaded'),
				('gone', {'switch': 'x99', 'loads': ['clinic']}, 'The circuit has no element named "x99".'),
				('empty', {'switch': 'txa', 'loads': ['x99']}, 'None of its loads is in service and connected to the source.')):
			with self.subTest(name=name):
				self.data['MICROGRIDS'] = {'mg': self.data['MICROGRIDS']['mg'], name: mg}
				self.replay('01,2020-03-01 01:00,2020-03-01 01:30,30')
				self.assertIn(f'Microgrid {name} is left out of the replay. {resilience.escape(reason)}', self.report)
				self.assertEqual(self.charts['Critical Outside Microgrid']['CAIDI'], 30)
		self.data['MICROGRIDS'] = {name: mg}
		with self.assertRaisesRegex(ValueError, 'No microgrid can be replayed.*None of its loads'):
			self.replay('01,2020-03-01 01:00,2020-03-01 01:30,30')

	def test_unconnected_and_repeated_load_names_do_not_stop_the_model(self):
		self.data['MICROGRIDS'] = {'MG': {'switch': '1', 'loads': ['CLINIC', 'clinic', '004', 'x99']}, 'mg': {'switch': 'open', 'loads': ['outside']}}
		self.data['CRITICAL_LOADS'] = ['clinic', 'Clinic', 'x99']
		Path('reopt_MG').mkdir(exist_ok=True)
		Path('reopt_MG/allOutputData.json').write_text('{"avgOutage1": 1}')
		self.assertMinutes(self.replay('01,2020-03-01 01:00,2020-03-01 01:30,30'), [90], [60 + TAKEOVER])

	# - The rows of the record

	def test_rows_that_the_model_refuses_are_left_out_with_the_reason(self):
		path = Path('circuit.dss')
		path.write_text(path.read_text().replace('new object=load.004', 'new object=reactor.coil bus1=source.1.2.3 bus2=far.1.2.3 phases=3 r=.01 x=.01\n'
			'new object=line.twin bus1=upstream.1.2.3 bus2=twin.1.2.3 phases=3 length=0.1 units=mi\n'
			'new object=load.twin bus1=twin.1.2.3 phases=3 kv=12.47 kw=1\n'
			'new object=load.dark bus1=spare.1.2.3 phases=3 kv=12.47 kw=1\nnew object=load.004'))
		time = ',2020-01-01 01:00,2020-01-01 02:00,60'
		table = self.replay('01' + time, 'x<99' + time, time, 'twin' + time, 'open' + time, 'dark' + time, 'coil' + time,
			'001,2020-01-01 01:00,2020-01-01 01:00,60')
		reasons = {
			3: 'The circuit has no element or load named "x<99".',
			4: 'The row names no component.',
			5: '"twin" names both load.twin and line.twin; write the one you mean with its class, e.g. load.twin.',
			6: 'open carries no power in the circuit, since it is normally open.',
			7: 'dark carries no power in the circuit, since it is cut off from the source.',
			8: 'coil is a reactor, which outageResilience does not accept as a failed component.',
			9: 'The outage starts and finishes at the same time.'}
		self.assertEqual(table['Replay Note'].tolist(), [''] + [f'Left out. {reason}' for reason in reasons.values()])
		for line, reason in reasons.items():
			self.assertIn(f'<li>Line {line}: {resilience.escape(reason)}</li>', self.report)
		self.assertIn('(7 of 8)', self.report)
		self.assertEqual(table['Meter Count'].tolist(), ['4'] + [''] * 7)
		self.assertEqual(len(self.output['recordResults']['outages']), 1)
		# The input check warns about the ones it can tell from the names and the times.
		for warning in ('x<99', 'twin', 'at the same time on line 9'):
			self.assertTrue(any(warning in text and 'leaves these rows out' in text for text in self.warnings), warning)

	def test_a_record_without_a_usable_row_says_why(self):
		with self.assertRaisesRegex(ValueError, 'No outage of the record can be replayed. Line 2: The circuit has no element or load named "x99"'):
			self.replay('x99,2020-01-01 01:00,2020-01-01 02:00,60')

	def test_year_whose_rows_were_all_left_out_is_not_reported_as_perfect(self):
		self.replay('01,2020-01-01 01:00,2020-01-01 02:00,60', 'x99,2021-01-01 01:00,2021-01-01 02:00,60', '01,2022-01-01 01:00,2022-01-01 02:00,60')
		self.assertNotIn('Microgrid (2021)', self.charts)
		self.assertIn('Microgrid (2022)', self.charts)
		self.assertIn('Every row that starts in 2021 was left out', self.report)

	def test_overlapping_rows_of_one_component_become_one_outage(self):
		table = self.replay(
			'Line.01,2020-01-01 02:00,2020-01-01 04:00,120',
			'01,2020-01-01 01:00,2020-01-01 03:00,120',
			'01,2020-01-01 01:30,2020-01-01 01:40,10',
			'01,2020-01-01 04:00,2020-01-01 05:00,60',
			'1,2020-02-01 04:00,2020-02-01 05:00,60')
		self.assertEqual(table['Replay Note'].tolist(), ['Joined with line 3, which has the results.', 'Joined with lines 4, 2.',
			'Joined with line 3, which has the results.', '', ''])
		self.assertIn('<li>Lines 2, 3, 4: 01</li>', self.report)
		# The touching row stays an outage of its own, and shares the first one's hour of backup.
		self.assertMinutes(table, [None, 540, None, 180, 120], [None, 480 + TAKEOVER, None, 180, 60 + TAKEOVER])

	def test_time_zones_are_dropped_and_the_clock_time_kept(self):
		hours = [0] * 8760
		hours[1] = 9  # January 1 at 01:00
		self.set_hours(hours)
		table = self.replay('01,2020-01-01 01:00-05:00,2020-01-01 02:00-05:00,60')
		self.assertMinutes(table, [180], [120 + TAKEOVER])
		self.assertIn('drops the zone', self.report)
		record = pd.read_csv('outage_resilience/input_outages.csv')
		self.assertEqual(record['outage_start'].tolist(), ['2020-01-01 01:00:00'])
		# A clock change during the outage does not change its length.
		table = self.replay('01,2020-03-08 01:00-05:00,2020-03-08 04:00-04:00,120')
		self.assertMinutes(table, [360], [360])

	def test_iso_history_allows_different_precision(self):
		rows = ('001,2020-02-29,2020-02-29 00:30,30', '001,2020-02-29 01:00,2020-02-29T01:12:30,12.5',
			'001,2020-02-29T02:00:00.500,2020-02-29 02:12:30.500,12.5')
		for events in (rows, rows[::-1]):
			self.replay(*events)
			self.assertEqual(self.warnings, [])
			self.assertEqual(self.charts['Customer Outage Minutes'], {'2020-02': 110})

	def test_conflicting_duration_is_shown_and_the_timestamps_count(self):
		table = self.replay('01,2020-01-01 01:00,2020-01-01 03:00,12')
		self.assertIn('line 2', self.warnings[0])
		self.assertEqual(table['Duration_min'][2], 12)
		self.assertEqual(table['Replay Duration_min'][2], 120)
		self.assertMinutes(table, [360], [300 + TAKEOVER])
		self.assertIn('Compare Duration_min and Replay Duration_min', self.report)

	def test_loads_and_qualified_names_can_fail(self):
		table = self.replay('LINE.001,2020-01-01 01:00,2020-01-01 01:15,15', 'Transformer.TXA,2020-01-01 02:00,2020-01-01 02:30,30',
			'load.004,2020-01-01 03:00,2020-01-01 03:30,30', 'clinic,2020-01-01 04:00,2020-01-01 04:30,30')
		self.assertEqual(self.warnings, [])
		self.assertEqual(table['Meters Affected'].tolist(), ['004 clinic', 'clinic', '004', 'clinic'])

	def test_same_name_line_and_transformer_keep_distinct_fault_locations(self):
		path = Path('circuit.dss')
		path.write_text(path.read_text().replace('transformer.txa', 'transformer.001'))
		table = self.replay('Transformer.001,2020-01-01 01:00,2020-01-01 01:10,10', 'Line.001,2020-01-01 02:00,2020-01-01 02:15,15')
		self.assertEqual(self.warnings, [])
		self.assertEqual(table['Meters Affected'].tolist(), ['clinic', '004 clinic'])
		table = self.replay('Line.001,2020-01-01 02:00,2020-01-01 02:15,15', '001,2020-01-01 04:00,2020-01-01 04:15,15')
		self.assertIn('multiple components', self.warnings[0])
		self.assertIn('names line.001 and transformer.001', table['Replay Note'][3])

	def test_year_rollover_splits_availability_only(self):
		self.replay('01,2020-12-31 23:30,2021-01-01 01:00,90')
		before = self.charts['Without Microgrid (2020)']
		self.assertEqual((before['SAIDI'], before['SAIFI'], before['CAIDI']), (90, 1, 90))
		self.assertAlmostEqual(before['ASAI'], 1 - 3 * 30 / (3 * 366 * 1440), places=8)
		self.assertAlmostEqual(self.charts['Without Microgrid (2021)']['ASAI'], 1 - 3 * 60 / (3 * 365 * 1440), places=8)
		# The clinic's sustained interruption starts at 00:30, when the backup ends.
		self.assertEqual(self.charts['Microgrid (2021)']['SAIDI'], 10)
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-12': 180.17, '2021-01': 30})

	def test_outage_over_a_whole_year_without_new_starts(self):
		self.replay('01,2019-12-31,2021-01-01,528480')
		for scenario in ('Without Microgrid', 'Microgrid'):
			self.assertAlmostEqual(self.charts[f'{scenario} (2019)']['ASAI'], 1 - 1 / 365, places=3)
			self.assertEqual(self.charts[f'{scenario} (2020)'], dict(SAIDI=0, SAIFI=0, CAIDI=0, ASAI=0, MAIFI=0))
			self.assertNotIn(f'{scenario} (2022)', self.charts)

	# - The file

	def test_meters_affected_is_optional_and_ignored(self):
		rows = ['01,2020-01-01 01:00,2020-01-01 03:00,120', '001,2020-02-01 01:00,2020-02-01 02:00,60']
		without = self.replay(*rows)
		header = 'ComponentAff,Start,Finish,Duration_min,Meters Affected'
		for meters in ('outside', '', 'x99 x99 clinic'):
			with self.subTest(meters=meters):
				table = self.replay(*(f'{row},{meters}' for row in rows), header=header)
				pd.testing.assert_frame_equal(table, without)
				self.assertEqual(self.warnings, [])
		self.assertIn('Meters Affected column is ignored', self.report)

	def test_optional_columns_do_not_replace_report_values(self):
		table = self.replay('001,2020-01-01,2020-01-02,1440,999', header='ComponentAff,Start,Finish,Duration_min,Microgrid Meter Count')
		self.assertEqual(table['Microgrid Meter Count'][2], 2)

	def test_reordered_outage_columns_and_optional_notes(self):
		Path('outages.csv').write_text(
			'\ufeff\nStart,Finish,ComponentAff,Duration_min,Note\n'
			'20200101,20200102,001,1440,"outside, behind line"\n'
			'20200102,20200103,NA,1440\n')
		validation.raise_for_invalid_outages_csv('outages.csv')
		self.assertEqual(validation._read_outages_csv('outages.csv')['ComponentAff'].tolist(), ['001', 'NA'])

	def test_invalid_duration_and_incompatible_times_fail_early(self):
		for row in ('1,2020-01-01,2020-01-02,inf', '1,2020-01-01,2020-01-02,True', '1,2020-01-01 01:00+00:00,2020-01-01 01:15,15'):
			with self.subTest(row=row), self.assertRaises(ValueError):
				self.replay(row)

	def test_historical_times_cannot_default_to_the_day_of_the_run(self):
		for start, end in [('01:00', '01:30'), ('00:15:00-05:00', '00:45:00-05:00'), ('1:00 PM', '1:30 PM'), ('now', 'now'), ('today', 'today')]:
			with self.subTest(start=start), self.assertRaisesRegex(ValueError, 'calendar date'):
				self.replay(f'001,{start},{end},30')

	def test_mixed_precision_keeps_date_validation(self):
		for start in ('2020-02-30 03:00', '2020-02-01T01:00:00Z'):
			with self.subTest(start=start), self.assertRaises(ValueError):
				self.replay('001,2020-01-01,2020-01-02,1440', f'001,{start},2020-03-02,10')

	def test_required_outage_headers_are_unambiguous(self):
		headings = ['ComponentAff', 'Start', 'Finish', 'Duration_min']
		values = ['001', '2020-01-01', '2020-01-02', '1440']
		for key, other in zip(headings, ['01', '2019-01-01', '2021-01-02', '60']):
			with self.subTest(key=key):
				Path('outages.csv').write_text(','.join(headings + [key]) + '\n' + ','.join(values + [other]))
				with self.assertRaisesRegex(ValueError, f'duplicate.*{key}'):
					validation.raise_for_invalid_outages_csv('outages.csv')

	def test_short_rows_extra_fields_and_null_bytes_fail(self):
		for row, message in (('001,2020-01-03,2020-01-04', 'line 3.*Duration_min'), ('001,2020-01-03,2020-01-04,1440,clinic', 'more fields'),
				('00\x001,2020-01-03,2020-01-04,1440', 'null byte.*line 3')):
			with self.subTest(row=row), self.assertRaisesRegex(ValueError, message):
				self.replay('001,2020-01-01,2020-01-02,1440', row)

	def test_messages_name_the_line_of_the_file_after_blank_lines(self):
		Path('outages.csv').write_text('\nComponentAff,Start,Finish,Duration_min,Meters Affected\n\n'
			'001,2020-01-01,2020-01-02,1440,clinic\n\n001,2020-01-03,2020-01-04,-5,clinic\n')
		with self.assertRaisesRegex(ValueError, 'negative on line 6'):
			validation.raise_for_invalid_outages_csv('outages.csv')

	def test_null_byte_diagnostics_use_physical_lines_before_csv_parsing(self):
		header = 'ComponentAff,Start,Finish,Duration_min,Notes\n'
		for line, text in [(1, header.replace('Notes', 'Not\x00es')), (3, header + '1,2020-01-01,2020-01-02,1440,"first\nsecond\x00line"')]:
			with self.subTest(line=line):
				Path('outages.csv').write_text(text)
				with self.assertRaisesRegex(ValueError, f'null byte.*line {line}'):
					validation.raise_for_invalid_outages_csv('outages.csv')


class SavedStudyReplayTest(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(logging.getLogger().setLevel, logging.getLogger().level)
		self.addCleanup(mgu._close_project_log)
		self.project = Path(tmp.name, 'lehigh4mgs')
		shutil.copytree(Path(mgu.PROJ_DIR, 'lehigh4mgs'), self.project,
			ignore=shutil.ignore_patterns('*.html', 'hosting_capacity', 'circuit_map', 'reopt_mgCentral', 'reopt_mgEconomic', 'timez*', 'timeseries*'))
		self.data = json.loads((self.project / 'allInputData.json').read_text())
		os.chdir(self.project)

	def test_lehigh_four_microgrid_history(self):
		# With unlimited backup, the critical loads of a microgrid are carried in every sustained outage without a fault inside their microgrid.
		inside = {'645646': '632645', '692675': '671692', '684652': '671684', '684611': '671684', 'xfm1': '632633'}
		with patch.object(resilience, 'hourly_survival', return_value=[8760] * 8760), patch.object(resilience.go.Figure, 'to_html', return_value=''):
			resilience.main('outages.csv', self.data, 'circuit_plus_mgAll.dss', 'report.html')
		table = pd.read_html(io.StringIO(Path('report.html').read_text()), keep_default_na=False, index_col=0)[0]
		self.assertEqual(len(table), 100)
		self.assertEqual((table['Replay Note'] != '').sum(), 4)
		self.assertEqual(set(table.loc[table['Replay Note'] != '', 'ComponentAff'].astype(str)), {'671680'})
		critical = set(self.data['CRITICAL_LOADS'])
		checked = 0
		# The outages of lines 27 and 38 overlap. The first is above every microgrid and carries the loads again once the second one is over.
		self.assertEqual(table['Microgrid Meters Carried'][38], '652_residential 684_command_center')
		for line, row in table[table['Replay Note'] == ''].iterrows():
			if row['Duration_min'] < 3.5 or line == 38:
				continue
			switch = inside.get(str(row['ComponentAff']))
			uncovered = {load for mg in self.data['MICROGRIDS'].values() if mg['switch'] == switch for load in mg['loads']}
			carried = set(row['Microgrid Meters Carried'].split()) - {'None'}
			self.assertEqual(carried, critical & set(row['Meters Affected'].split()) - uncovered, row['ComponentAff'])
			checked += len(carried)
		self.assertGreater(checked, 100)

	def test_bundled_history_from_start_to_finish(self):
		# The saved REopt hours of four microgrids and the 100 rows of the bundled record, from the CSV to the tab.
		with patch.object(resilience.go.Figure, 'to_html', autospec=True, return_value='') as render:
			resilience.main('outages.csv', self.data, 'circuit_plus_mgAll.dss', 'report.html')
		self.charts = {trace.name: dict(zip(trace.x, trace.y)) for call in render.call_args_list for trace in call.args[0].data}
		self.output = json.loads(Path('outage_resilience/allOutputData.json').read_text())
		self.load_count = 15
		table = pd.read_html(io.StringIO(Path('report.html').read_text()), keep_default_na=False, index_col=0)[0]
		self.assertEqual(len(self.output['recordResults']['outages']), 96)
		OutageReplayTest.assertTabMatchesModel(self, table)
		# The fault of line 38 lies within the outage of line 27 above every load. Without microgrids each load is out once.
		self.assertEqual((table['Meter Count'][27], table['Meter Count'][38]), ('15', '0'))
		self.assertAlmostEqual(self.charts['Customer Outage Minutes']['2015-05'], sum(float(value) for date, value in
			zip(table['Date'], table['Customer Outage Minutes']) if date.startswith('2015-05') and value != ''), delta=.05)
		for year in range(2015, 2022):
			self.assertLess(self.charts[f'Microgrid ({year})']['SAIDI'], self.charts[f'Without Microgrid ({year})']['SAIDI'])

	def run_project(self):
		"""Run microgridup.main() on the saved REopt results, without the solvers, the maps and the reports."""
		# The model draws with omf's own geo module, so replace the names in microgridup.py alone.
		for module, name in ((mgu.microgridup_hosting_cap, 'run_hosting_capacity'), (mgu.microgridup_hosting_cap, 'run'),
				(mgu.microgridup_hosting_cap, 'gen_powerflow_results'), (mgu.microgridup_design, 'run_reopt'), (mgu, 'distNetViz'), (mgu, 'geo')):
			patcher = patch.object(module, name)
			patcher.start()
			self.addCleanup(patcher.stop)
		Path('hosting_capacity').mkdir(exist_ok=True)
		Path('hosting_capacity/colorByModelBased.csv').write_text('bus,value\n')
		self.data.update(MODEL_DIR='lehigh4mgs', FAULTED_LINES=[])
		os.chdir(self.project.parent)
		data = copy.deepcopy(self.data)
		data.pop('CREATION_DATE', None)
		data.pop('circuitSource', None)
		for key in ('BASE_DSS', 'LOAD_CSV', 'OUTAGE_CSV'):
			data[key] = data[key] and str(self.project / Path(data[key]).name)
		with patch.object(mgu, 'PROJ_DIR', str(self.project.parent)), patch.object(mgu, 'colorby_mgs', return_value={'coloringFiles': {}}), \
				patch.object(mgu, 'add_schematic'), patch.object(mgu, '_project_summary', return_value=({}, [])), \
				patch.object(mgu, '_comparison_folders', return_value=({}, False, False)), \
				patch.object(mgu.microgridup_study, 'record_run'), patch.object(mgu, '_write_reports') as reports:
			mgu.main(data, invalidate_cache=False)
		self.assertFalse((self.project / '0crashed.txt').exists(), (self.project / 'logs.log').read_text())
		reports.assert_called_once()
		self.assertEqual(Path.cwd(), self.project.parent)
		warnings = self.project / 'user_warnings.txt'
		return warnings.read_text() if warnings.exists() else ''

	def test_run_without_an_outage_file_skips_the_model(self):
		self.data['OUTAGE_CSV'] = None
		with patch.object(resilience, 'main') as step:
			self.run_project()
		step.assert_not_called()
		self.assertFalse((self.project / 'outage_resilience').exists())

	def test_run_with_an_outage_file_writes_the_tab(self):
		warnings = self.run_project()
		self.assertNotIn('Historical outage replay failed', warnings)
		self.assertIn('Full Outage History', (self.project / 'output_resilience.html').read_text())
		self.assertTrue((self.project / 'outage_resilience/allOutputData.json').is_file())

	def test_refused_circuit_shows_the_error_and_the_run_continues(self):
		# A second way to bus 646 closes a loop.
		with (self.project / 'circuit_plus_mgAll.dss').open() as file:
			lines = file.read().split('\n')
		at = next(i for i, line in enumerate(lines) if line.lower().startswith('new object=line.645646'))
		lines.insert(at + 1, 'new object=line.loop bus1=634.1.2.3 bus2=646.1.2.3 phases=3 length=1 units=ft')
		(self.project / 'circuit_plus_mgAll.dss').write_text('\n'.join(lines))
		warnings = self.run_project()
		tab = (self.project / 'output_resilience.html').read_text()
		[warning] = [line for line in warnings.splitlines() if 'replay failed' in line]
		self.assertIn('closed loop', warning)
		self.assertIn(resilience.escape(warning), tab)
		self.assertEqual(mgu.microgridup_study.warning_hint(warning), ('Warning', 'Resilience', 'output_resilience.html'))

	def test_two_substations_show_the_error_and_the_run_continues(self):
		circuit = (FIXTURES / 'wizard_base_3mg.dss').read_text()
		second = ('new object=vsource.sub2 basekv=2.4 bus1=sub2_bus.1.2.3 pu=1.00 r1=0 x1=0.0001 r0=0 x0=0.0001\n'
			'new object=line.far phases=3 bus1=sub2_bus.1.2.3 bus2=far_end.1.2.3 length=1 units=kft\n'
			'new object=load.farm bus1=far_end.1.2.3 phases=3 conn=wye model=1 kv=2.4 kw=100 pf=0.95\n')
		(self.project / 'circuit_plus_mgAll.dss').write_text(circuit.replace('makebuslist', second + 'makebuslist'))
		warnings = self.run_project()
		[warning] = [line for line in warnings.splitlines() if 'replay failed' in line]
		self.assertIn('The circuit has 2 sources, the Vsources sub at sub_bus and sub2 at sub2_bus', warning)
		self.assertIn(resilience.escape(warning), (self.project / 'output_resilience.html').read_text())
		self.assertFalse((self.project / 'outage_resilience/circuit.omd').exists())

	def test_failed_run_keeps_the_scratch_files_only_if_the_error_names_them(self):
		def fail(model_dir, _):
			Path(model_dir, 'runtime').mkdir()
			raise RuntimeError(message)
		for message, kept in (('Broken.', False), ('See runtime/ties.', True)):
			with self.subTest(message=message), patch.object(resilience.outageResilience, 'work', side_effect=fail):
				with self.assertRaisesRegex(ValueError, message):
					resilience.main('outages.csv', self.data, 'circuit_plus_mgAll.dss', 'report.html')
				self.assertEqual(Path('outage_resilience/runtime').exists(), kept)

	def test_model_exception_keeps_its_message(self):
		def fail(*_):
			raise RuntimeError('The first line.\n  And <a> second one.')
		with patch.object(resilience.outageResilience, 'work', side_effect=fail), self.assertRaises(ValueError) as caught:
			resilience.main('outages.csv', self.data, 'circuit_plus_mgAll.dss', 'report.html')
		self.assertEqual(str(caught.exception), 'RuntimeError: The first line.\n  And <a> second one.')


if __name__ == '__main__':
	unittest.main()
