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
		self.data['CRITICAL_LOADS'].append('004')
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
		# Isolate fault location from the available fuel and battery charge. With
		# unlimited backup only three internal lines and transformer xfm1 interrupt
		# critical loads in the 100 recorded events.
		report = Path('report.html').resolve()
		os.chdir(Path(resilience.microgridup.PROJ_DIR) / 'lehigh4mgs')
		data = json.loads(Path('allInputData.json').read_text())
		with patch.object(resilience, 'hourly_survival', return_value=[8760] * 8760), \
				patch.object(resilience.go.Figure, 'to_html', return_value=''):
			resilience.main('outages.csv', data, 'circuit_plus_mgAll.dss', report)
		table = pd.read_html(io.StringIO(report.read_text()), keep_default_na=False, index_col=0)[0]
		self.assertEqual(len(table), 100)
		critical = set(data['CRITICAL_LOADS'])
		interruptions = {'645646': 0, '692675': 0, '684652': 0, 'xfm1': 0}
		for _, row in table.iterrows():
			residual = set(row['Microgrid Meters Affected'].split()) - {'None'}
			self.assertEqual(residual - critical, set(row['Meters Affected'].split()) - critical - {'None'})
			actual = critical & residual
			component = str(row['ComponentAff'])
			expected = critical.intersection(row['Meters Affected'].split()) if component in interruptions else set()
			self.assertEqual(actual, expected)
			if component in interruptions:
				interruptions[component] += len(actual)
		self.assertEqual(interruptions, {'645646': 8, '692675': 21, '684652': 6, 'xfm1': 12})

	def test_shed_noncritical_meters_receive_no_coverage(self):
		table = self.replay(
			'01,2020-01-01 01:00,2020-01-01 01:30,30,004 clinic',
			'01,2020-01-01 02:00,2020-01-01 03:30,90,004 clinic')
		self.assertEqual(table['Microgrid Meters Affected'].tolist(), ['004', '004 clinic'])
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [30, 120])
		self.assertEqual(self.charts['Noncritical Inside Microgrid']['CAIDI'], 60)
		self.assertIn('Noncritical loads are shed', Path('report.html').read_text())

	def test_hourly_critical_survival_uses_start_hour_on_a_nonleap_calendar(self):
		hours = [0] * 8760
		hours[0] = 0.5
		hours[(31 + 27) * 24 + 1] = 0.25  # February 28 at 01:00
		hours[-1] = 2
		Path('reopt_mg/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': hours}))
		table = self.replay(
			'01,2020-01-01 00:30,2020-01-01 02:00,90,clinic',
			'01,2020-02-29 01:10,2020-02-29 02:10,60,clinic',
			'01,2020-03-01 01:10,2020-03-01 02:10,60,clinic',
			'01,2020-12-31 23:15,2021-01-01 00:45,90,clinic',
			'001,2020-12-31 23:00,2020-12-31 23:20,20,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [60, 45, 60, 0, 20])
		report = Path('report.html').read_text()
		self.assertIn('February 29', report)
		self.assertNotIn('Legacy average', report)

	def test_leap_load_year_keeps_february_29_and_ends_december_30(self):
		self.data['REOPT_INPUTS'] = {'year': 2024}
		hours = [0] * 8760
		hours[58 * 24 + 1] = 0.25  # February 28
		hours[59 * 24 + 1] = 0.5   # February 29
		hours[60 * 24 + 1] = 0.75  # March 1
		hours[-1] = 0.25  # December 30 at 23:00
		Path('reopt_mg/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': hours}))
		table = self.replay(
			'01,2020-02-28 01:10,2020-02-28 02:10,60,clinic',
			'01,2020-02-29 01:10,2020-02-29 02:10,60,clinic',
			'01,2021-03-01 01:10,2021-03-01 02:10,60,clinic',
			'01,2021-12-30 23:15,2021-12-31 00:15,60,clinic',
			'01,2021-12-31 23:15,2022-01-01 00:15,60,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [45, 30, 15, 45, 60])
		self.assertIn('December 31', Path('report.html').read_text())

	def test_load_year_override_and_legacy_average_use_different_calendars(self):
		self.data['REOPT_INPUTS'] = {'year': 2023}
		self.data['MICROGRIDS']['mg']['parameter_overrides'] = {'reopt_inputs': {'year': '2024'}}
		event = '01,2021-12-31 23:15,2022-01-01 00:45,90,clinic'
		self.assertEqual(self.replay(event)['Microgrid Customer Outage Minutes'][0], 30)
		Path('reopt_mg/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': [1] * 8760}))
		self.assertEqual(self.replay(event)['Microgrid Customer Outage Minutes'][0], 90)
		del self.data['MICROGRIDS']['mg']['parameter_overrides']
		self.assertEqual(self.replay(event)['Microgrid Customer Outage Minutes'][0], 30)

	def test_unmodeled_start_gets_no_new_credit_from_overlapping_january_fault(self):
		self.data['REOPT_INPUTS'] = {'year': 2024}
		Path('reopt_mg/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': [1] * 8760}))
		self.replay(
			'01,2020-12-31 23:30,2021-01-01 00:15,45,clinic',
			'1,2021-01-01 00:00,2021-01-01 00:45,45,clinic',
			'1,2021-01-01 01:00,2021-01-01 01:45,45,clinic')
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-12': 75, '2021-01': 0})

	def test_internal_faults_and_shed_meters_need_no_profile(self):
		Path('reopt_mg/allOutputData.json').unlink()
		table = self.replay(
			'001,2020-01-01 01:00,2020-01-01 01:30,30,clinic',
			'01,2020-01-01 02:00,2020-01-01 02:15,15,004')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [30, 15])
		self.assertNotIn('Legacy average', Path('report.html').read_text())

	def test_embedded_hourly_profile_precedes_legacy_average(self):
		output = Path('reopt_mg/allOutputData.json')
		output.write_text(json.dumps({'resilience1': [0, 2] * 4380, 'avgOutage1': 1}))
		table = self.replay(
			'01,2020-01-01 00:00,2020-01-01 00:30,30,clinic',
			'01,2020-01-01 01:00,2020-01-01 02:30,90,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [30, 0])
		self.assertNotIn('Legacy average', Path('report.html').read_text())
		output.write_text(json.dumps({'resilience1': [True] * 8760, 'avgOutage1': 1}))
		with self.assertRaisesRegex(ValueError, 'resilience1'):
			self.replay('01,2020-01-01 00:00,2020-01-01 00:30,30,clinic')

	def test_legacy_average_fallback_is_labeled(self):
		table = self.replay('01,2020-03-01 01:00,2020-03-01 02:30,90,clinic')
		self.assertEqual(table['Microgrid Customer Outage Minutes'][0], 30)
		self.assertIn('Legacy average survival used for mg', Path('report.html').read_text())

	def test_invalid_hourly_profiles_do_not_silently_use_the_average(self):
		for hours in ([1], [-1] * 8760, [None] * 8760):
			Path('reopt_mg/resultsResilience.json').write_text(json.dumps({'resilience_by_time_step': hours}))
			with self.assertRaisesRegex(ValueError, 'resilience_by_time_step'):
				self.replay('01,2020-03-01 01:00,2020-03-01 02:30,90,clinic')

	def test_no_interrupted_meters(self):
		table = self.replay('1,2020-01-01 01:00,2020-01-01 02:00,60,  ')
		self.assertEqual(table['Customer Outage Minutes'][0], 0)
		self.assertEqual(table['Microgrid Customer Outage Minutes'][0], 0)
		self.assertEqual(self.charts['Microgrid (2020)']['ASAI'], 1)

	def test_duplicate_meters_count_once_per_outage(self):
		table = self.replay(
			'001,2020-01-01 01:00,2020-01-01 01:30,30,Clinic CLINIC 004 004',
			'001,2020-01-02 01:00,2020-01-02 01:15,15,Clinic')
		self.assertIn('line 2', self.warnings[0])
		self.assertEqual(table['Meter Count'].tolist(), [2, 1])
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [60, 15])
		self.assertEqual(self.charts['Microgrid (2020)']['SAIFI'], 1)

	def test_monthly_timeline_sums_in_date_order_before_rounding(self):
		self.replay(
			'001,2020-02-01 01:00:00,2020-02-01 01:10:00,10.004,clinic',
			'001,2020-01-01 01:00:00,2020-01-01 01:05:00,5,004',
			'001,2020-02-02 01:00:00,2020-02-02 01:20:00,20.004,004')
		for name in ['Customer Outage Minutes', 'Microgrid Customer Outage Minutes']:
			self.assertEqual(list(self.charts[name].items()), [('2020-01', 5), ('2020-02', 30.01)])

	def test_precise_availability_leap_year_and_momentary_threshold(self):
		self.replay(
			'001,2020-02-29 01:00:00,2020-02-29 01:03:20,3.3333,004',
			'001,2020-02-29 03:00:00,2020-02-29 03:15:00,15,004')
		metrics = self.charts['Microgrid (2020)']
		self.assertAlmostEqual(metrics['ASAI'], 1 - 15 / (3 * 366 * 1440), places=8)
		self.assertEqual(metrics['MAIFI'], 0.333)
		self.assertEqual(metrics['SAIDI'], 5)
		self.assertEqual(metrics['CAIDI'], 15)

	def test_reversed_line_and_nested_switch(self):
		self.data['CRITICAL_LOADS'].append('004')
		# Reverse the feeder and put the clinic inside a second island.
		path = Path('circuit.dss')
		path.write_text(path.read_text().replace('bus1=island.1 bus2=branch.1', 'bus1=branch.1 bus2=island.1')
			.replace('load.004 bus1=end.1', 'load.004 bus1=branch.1'))
		self.data['MICROGRIDS'] = {
			'mg': {'gen_bus': 'island', 'switch': '1', 'loads': ['004']},
			'inner': {'gen_bus': 'secondary', 'switch': 'txa', 'loads': ['clinic']}}
		Path('reopt_inner').mkdir()
		Path('reopt_inner/allOutputData.json').write_text('{"avgOutage1": 1}')
		table = self.replay(
			'001,2020-01-01 01:00,2020-01-01 01:30,30,004 clinic',
			'na,2020-01-02 01:00,2020-01-02 01:15,15,clinic')
		self.assertEqual(table['Microgrid Meters Affected'].tolist(), ['004', 'clinic'])
		self.assertEqual(table['Microgrid Customer Outage Minutes'].tolist(), [30, 15])

	def test_invalid_duration_and_incompatible_times_fail_early(self):
		for row in ('1,2020-01-01,2020-01-02,inf,clinic', '1,2020-01-01,2020-01-02,True,clinic',
				'1,2020-01-01 01:00+00:00,2020-01-01 01:15,15,clinic'):
			with self.subTest(row=row), self.assertRaises(ValueError):
				self.replay(row)

	def test_required_outage_headers_are_unambiguous(self):
		headings = ['ComponentAff', 'Start', 'Finish', 'Duration_min', 'Meters Affected']
		values = ['001', '2020-01-01', '2020-01-02', '1440', 'outside']
		for key, other in zip(headings, ['01', '2019-01-01', '2021-01-02', '60', 'clinic']):
			with self.subTest(key=key):
				Path('outages.csv').write_text(','.join(headings + [key]) + '\n' + ','.join(values + [other]))
				with self.assertRaisesRegex(ValueError, f'duplicate.*{key}'):
					validation.raise_for_invalid_outages_csv('outages.csv')

	def test_missing_meter_field_is_not_a_meterless_event(self):
		with self.assertRaisesRegex(ValueError, 'line 3.*Meters Affected'):
			self.replay('001,2020-01-01,2020-01-02,1440,clinic', '001,2020-01-03,2020-01-04,1440')
		table = self.replay('001,2020-01-03,2020-01-04,1440,')
		self.assertEqual(table['Customer Outage Minutes'][0], 0)

	def test_null_bytes_cannot_truncate_meter_identifiers(self):
		with self.assertRaisesRegex(ValueError, 'null byte.*line 2'):
			self.replay('1,2020-02-01 01:00,2020-02-01 01:30,30,clinic\x00outside')

	def test_messages_name_the_line_of_the_file_after_blank_lines(self):
		Path('outages.csv').write_text('\nComponentAff,Start,Finish,Duration_min,Meters Affected\n\n'
			'001,2020-01-01,2020-01-02,1440,clinic\n\n001,2020-01-03,2020-01-04,-5,clinic\n')
		with self.assertRaisesRegex(ValueError, 'negative on line 6'):
			validation.raise_for_invalid_outages_csv('outages.csv')

	def test_null_byte_diagnostics_use_physical_lines_before_csv_parsing(self):
		header = 'ComponentAff,Start,Finish,Duration_min,Meters Affected,Notes\n'
		for line, text in [(1, header.replace('Notes', 'Not\x00es')),
				(3, header + '1,2020-01-01,2020-01-02,1440,clinic,"first\nsecond\x00line"')]:
			with self.subTest(line=line):
				Path('outages.csv').write_text(text)
				with self.assertRaisesRegex(ValueError, f'null byte.*line {line}'):
					validation.raise_for_invalid_outages_csv('outages.csv')

	def test_reordered_outage_columns_and_optional_notes(self):
		Path('outages.csv').write_text(
			'\ufeff\nStart,Finish,ComponentAff,Duration_min,Meters Affected,Note\n'
			'20200101,20200102,001,1440,004,"outside, behind line"\n'
			'20200102,20200103,NA,1440,clinic\n')
		validation.raise_for_invalid_outages_csv('outages.csv')
		data = validation._read_outages_csv('outages.csv')
		self.assertEqual(data['ComponentAff'].tolist(), ['001', 'NA'])
		self.assertEqual(data['Meters Affected'].tolist(), ['004', 'clinic'])

	def test_reject_unquoted_extra_fields(self):
		with self.assertRaisesRegex(ValueError, 'more fields'):
			self.replay('equipment,2020-01-01,2020-01-02,1440,clinic,004')

	def test_optional_columns_do_not_replace_report_values(self):
		self.replay('001,2020-01-01,2020-01-02,1440,clinic')
		csv = Path('outages.csv')
		csv.write_text(csv.read_text().replace('Meters Affected', 'Meters Affected,Microgrid Meter Count') + ',999')
		with patch.object(resilience.go.Figure, 'to_html', return_value=''):
			resilience.main(csv, self.data, 'circuit.dss', 'report.html')
		table = pd.read_html(io.StringIO(Path('report.html').read_text()), keep_default_na=False, index_col=0)[0]
		self.assertEqual(table['Microgrid Meter Count'][0], 1)

	def test_date_only_numeric_fields_are_dates(self):
		self.replay('001,20200101,20200102,1440,clinic')
		self.assertEqual(self.charts['Microgrid (2020)']['SAIDI'], 480)

	def test_unmatched_meters_stay_in_history_but_cannot_change_either_scenario(self):
		table = self.replay('01,2020-01-01 00:00,2020-01-01 01:00,60,outside Missing missing')
		self.assertEqual(table['Meters Affected'][0], 'outside Missing')
		self.assertEqual(table['Unmatched Meters'][0], 'Missing')
		for prefix in ['', 'Microgrid ']:
			self.assertEqual(table[prefix + 'Meter Count'][0], 1)
			self.assertEqual(table[prefix + 'Customer Outage Minutes'][0], 60)
			self.assertEqual(self.charts[prefix + 'Customer Outage Minutes']['2020-01'], 60)
		for prefix in ['Without Microgrid', 'Microgrid']:
			self.assertEqual(self.charts[prefix + ' (2020)']['SAIDI'], 20)
			self.assertEqual(self.charts[prefix + ' (2020)']['SAIFI'], .333)

	def test_no_matched_meters_does_not_claim_full_availability(self):
		table = self.replay('01,2020-01-01 00:00,2020-01-01 01:00,60,missing')
		self.assertEqual(table['Unmatched Meters'][0], 'missing')
		self.assertNotIn('Microgrid (2020)', self.charts)
		self.assertIn('Unmatched meters', Path('report.html').read_text())

	def test_year_rollover_and_unknown_ids(self):
		self.replay(
			'01,2020-12-31 23:30,2021-01-01 01:00,90,clinic',
			'x99,2020-01-01 01:00,2020-01-01 01:30,30,missing')
		self.assertIn('missing', self.warnings[0])
		self.assertIn('x99', self.warnings[1])
		# The missing meter cannot contribute interruption minutes to this feeder.
		self.assertEqual(self.charts['Microgrid (2020)']['SAIDI'], 0)
		self.assertEqual(self.charts['Microgrid (2021)']['SAIDI'], 10)
		self.assertEqual(self.charts['Microgrid Customer Outage Minutes'], {'2020-01': 0, '2020-12': 0, '2021-01': 30})


if __name__ == '__main__':
	unittest.main()
