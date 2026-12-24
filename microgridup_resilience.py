import random, json, re, shutil, csv
from calendar import isleap
from html import escape, unescape
from math import fsum
from pathlib import Path
from random import randint
from datetime import datetime as dt
from datetime import timedelta as td
from tempfile import TemporaryDirectory
import pandas as pd
from numpy.random import exponential
import plotly.graph_objects as go
from microgridup_plot import style_chart
from microgridup_assets import project_plotlyjs
import microgridup
import microgridup_validation as validation
from omf.models import outageResilience, __neoMetaModel__
from omf.solvers import opendss
from omf.solvers.opendss import dssConvert
from omf.models.microgridControl import customerCost1, utilityOutageTable


# - The project's subfolder for the run of omf's outageResilience
OUTAGE_MODEL_DIR = 'outage_resilience'
# - The model's copy of the circuit in that folder
CIRCUIT_FILE = 'circuit.omd'
# - An interruption is sustained when it is longer than this
SUSTAINED_SECONDS = 200


def _valid_hours(hours):
	# REopt stops at one full year even when backup is still available.
	return type(hours) in (int, float) and 0 <= hours <= 8760


def hourly_survival(folder, outputs=None):
	"""Read REopt start hours from either export and reject mixed or invalid results."""
	path = folder / 'resultsResilience.json'
	results = json.loads(path.read_text()) if path.is_file() else {}
	report = folder / 'allOutputData.json'
	if outputs is None:
		outputs = json.loads(report.read_text()) if report.is_file() else {}
	profile = None
	for source, record, field, stats in (
		(path, results, 'resilience_by_time_step', ('resilience_hours_min', 'resilience_hours_max', 'resilience_hours_avg')),
		(report, outputs, 'resilience1', ('minOutage1', 'maxOutage1', 'avgOutage1'))):
		if not isinstance(record, dict):
			raise ValueError(f'{source} must contain a JSON object.')
		if field not in record:
			continue
		values = record[field]
		if not isinstance(values, list) or len(values) != 8760 or not all(map(_valid_hours, values)):
			raise ValueError(f'{source} must contain 8760 values between 0 and 8760 hours in {field}.')
		if profile is not None and profile != values:
			raise ValueError('REopt survival hours differ from the report.')
		profile = values
		# REopt exports the mean to two decimal places.
		for key, actual, precision in zip(stats, (min(values), max(values), fsum(values) / 8760), (0, 0, .005000001)):
			if key in record and (not _valid_hours(record[key]) or abs(record[key] - actual) > precision):
				raise ValueError(f'{source} {key} is inconsistent with hourly survival.')
	return profile


def _critical_survival_profile(name):
	"""Return REopt hours of critical service for each start hour and flag legacy averages. None without either."""
	folder = Path(f'reopt_{name}')
	profile = hourly_survival(folder)
	if profile is not None:
		return profile, False
	# Older saved projects may only have the annual mean.
	report = folder / 'allOutputData.json'
	average = json.loads(report.read_text()).get('avgOutage1') if report.is_file() else None
	if average is None:
		return None, False
	if not _valid_hours(average):
		raise ValueError(f'Microgrid {name} has neither hourly survival data nor a valid avgOutage1.')
	return [average] * 8760, True


def _model_year(hours, load_year):
	"""Fit REopt's hours for its load year to the 365-day year that outageResilience reads."""
	# Saved projects without a load year used the nonleap convention.
	if load_year is None or not isleap(int(load_year)):
		return hours
	# REopt uses the first 8,760 hours of a leap year, which end on December 30.
	february_29 = 59 * 24
	return hours[:february_29] + hours[february_29 + 24:] + [0] * 24


def _model_text(error):
	"""Drop the place that outageResilience names before its sentence, e.g. a line of a file that MicrogridUP wrote."""
	text = re.sub(r'^(?:row|Islands file .*?, line \d+): ', '', str(error))
	return re.sub(r'^the ', 'The ', text)


def _find_component(name, feeder):
	"""Resolve a failed component as outageResilience does. Return its name and type for the record, or why it can't be there."""
	if not name:
		return None, None, 'The row names no component.'
	key = name.lower()
	bare = key.removeprefix('load.')
	if bare in feeder.unreachable and (key != bare or not (key in feeder.elements or feeder.byName.get(key))):
		return None, None, f'{name} carries no power in the circuit, since it is cut off from the source.'
	try:
		component = feeder.component(name, 'row')
	except Exception as error:
		# An unknown name, or one that several classes share. The model raises nothing more specific.
		return None, None, _model_text(error)
	kind = feeder.componentType(component)
	if component in feeder.loads:
		return f'load.{component}', kind, None
	if component not in feeder.up:
		state = 'normally open' if component in feeder.normallyOpen else 'cut off from the source'
		return None, None, f'{name} carries no power in the circuit, since it is {state}.'
	if kind not in outageResilience.COMPONENT_TYPES:
		return None, None, f'{name} is a {kind.replace("_", " ")}, which outageResilience does not accept as a failed component.'
	return component, kind, None


def _convert_record(outages, feeder):
	'''
	Turn the outage CSV into outageResilience's record. The model stops at a row that it can't use, so those rows stay out of the record

	:param outages: the outages, as read by validation._read_outages_csv(), with parsed times
	:type outages: DataFrame
	:param feeder: the circuit, as outageResilience reads it
	:type feeder: omf.models.outageResilience.Feeder
	:return: the record, whose outage_id is the line of the first CSV row of the outage, why each row that was left out is not in it, keyed by line,
		and the lines that became one outage, as lists that start with the line of its outage_id
	:rtype: tuple
	'''
	left_out = {}
	rows = []
	for line, name, start, finish in zip(outages.index, outages['ComponentAff'], outages['Start'], outages['Finish']):
		# REopt's hours follow the local clock, so use the clock time of the start as written. The elapsed time gives the end, because the offset
		# can change during an outage. The record holds microseconds.
		elapsed = finish - start
		start = start.tz_localize(None).floor('us')
		finish = (start + elapsed).floor('us')
		component, kind, reason = _find_component(name, feeder)
		if reason is None and finish <= start:
			reason = 'The outage starts and finishes at the same time.'
		if reason:
			left_out[line] = reason
		else:
			rows.append((component, start, line, finish, kind))
	# One component can't fail twice at once, so its overlapping rows are one outage.
	record = []
	groups = []
	for component, start, line, finish, kind in sorted(rows):
		if record and record[-1]['component_name'] == component and start < record[-1]['outage_end']:
			record[-1]['outage_end'] = max(record[-1]['outage_end'], finish)
			groups[-1].append(line)
		else:
			record.append(dict(outage_id=line, component_name=component, component_type=kind, outage_start=start, outage_end=finish, cause='unknown'))
			groups.append([line])
	return pd.DataFrame(record, columns=outageResilience.OUTAGE_COLUMNS), left_out, [group for group in groups if len(group) > 1]


def _write_islands(folder, islands):
	"""Write the model's two island files from (name, switch, loads, hours) rows."""
	pd.DataFrame([(name, switch, load) for name, switch, loads, _ in islands for load in loads],
		columns=outageResilience.ISLAND_COLUMNS).to_csv(folder / outageResilience.DEFAULT_ISLANDS, index=False)
	pd.DataFrame({name: hours for name, _, _, hours in islands}).to_csv(folder / outageResilience.DEFAULT_ISLAND_HOURS, index=False)


def _switch_problem(feeder, name, switch, loads):
	"""Ask the model whether opening this switch islands these loads. Return its answer if it doesn't."""
	if not switch:
		return 'It has no switch.'
	with TemporaryDirectory() as folder:
		_write_islands(Path(folder), [(name, switch, loads, [0] * 8760)])
		try:
			outageResilience.readIslands(Path(folder, outageResilience.DEFAULT_ISLANDS), Path(folder, outageResilience.DEFAULT_ISLAND_HOURS), feeder)
		except Exception as error:
			# The model raises nothing more specific.
			return _model_text(error)


def _model_islands(data, feeder):
	'''
	Describe each microgrid as an island of outageResilience. The model stops at an island that it can't use, so a microgrid without a usable switch
	is left out and its loads count as outside

	:param data: the data which contains the microgrid definitions
	:type data: dict or MappingProxyType
	:param feeder: the circuit, as outageResilience reads it
	:type feeder: omf.models.outageResilience.Feeder
	:return: the islands as (name, switch, loads, hours) rows, and the notes for the report, as escaped HTML
	:rtype: tuple
	'''
	islands = []
	notes = []
	names = set()
	legacy, no_hours, leap = [], [], []
	for mg_name, mg in data['MICROGRIDS'].items():
		loads = _connected_loads(mg['loads'], feeder)
		switch = str(validation._microgrid_switch(mg) or '').strip()
		problem = _switch_problem(feeder, mg_name, switch, loads) if loads else 'None of its loads is in service and connected to the source.'
		if problem:
			notes.append(f'Microgrid {escape(mg_name)} is left out of the replay. {escape(problem)} Its loads get no backup and count as outside a microgrid.')
			continue
		hours, used_average = _critical_survival_profile(mg_name)
		if hours is None:
			no_hours.append(mg_name)
			hours = [0] * 8760
		elif used_average:
			legacy.append(mg_name)
		else:
			overrides = mg.get('parameter_overrides', {}).get('reopt_inputs', {})
			year = overrides.get('year', data.get('REOPT_INPUTS', {}).get('year'))
			fitted = _model_year(hours, year)
			if fitted is not hours:
				leap.append(mg_name)
			hours = fitted
		# The model tells islands apart without regard to case.
		name = mg_name
		while name.lower() in names:
			name += '_'
		names.add(name.lower())
		islands.append((name, switch, loads, hours))
	if leap:
		notes.append(f'REopt has no December 31 start hours for {escape(", ".join(sorted(leap)))}, whose load year is a leap year. '
			'An outage that starts on that day gets no backup from them.')
	if legacy:
		notes.append(f'Legacy average survival used for {escape(", ".join(sorted(legacy)))} because hourly profiles were unavailable.')
	if no_hours:
		notes.append(f'No REopt survival hours were found for {escape(", ".join(sorted(no_hours)))}. Their critical loads get no backup in the replay.')
	return islands, notes


def _connected_loads(names, feeder):
	"""List each load once in the model's spelling, without the ones that the circuit disables or cuts off."""
	keys = dict.fromkeys(str(name).strip().lower() for name in names)
	return [key for key in keys if key in feeder.loads]


def _model_error(folder):
	"""Read the message of the exception that stopped the model from the traceback in its stderr.txt."""
	path = folder / 'stderr.txt'
	if not path.is_file():
		return 'The model wrote no results.'
	# The exception follows the last frame, whose source lines are indented.
	last = re.split(r'^  File .*\n(?:    .*\n)*', path.read_text().strip(), flags=re.MULTILINE)[-1]
	return last.removeprefix('Exception: ')


def _clean_model_folder(error=''):
	"""Drop the model's copy of the circuit and its scratch folder, which nothing reads later. Keep the scratch files that an error names."""
	folder = Path(OUTAGE_MODEL_DIR)
	(folder / CIRCUIT_FILE).unlink(missing_ok=True)
	if f'{outageResilience.RUNTIME_DIR}/' not in error:
		shutil.rmtree(folder / outageResilience.RUNTIME_DIR, ignore_errors=True)


def _run_outage_model(in_dss, data, outages):
	'''
	Run omf's outageResilience on the outage record, with the microgrids as its islands and no search for upgrades. Its folder is remade on each run

	:param in_dss: the path of the circuit file that contains the microgrids
	:type in_dss: str
	:param data: the data which contains the microgrid definitions
	:type data: dict or MappingProxyType
	:param outages: the outages, as read by validation._read_outages_csv(), with parsed times
	:type outages: DataFrame
	:return: the model's output, its warnings, the rows that were left out and joined, as _convert_record() returns them, and the notes of
		_model_islands()
	:rtype: tuple
	'''
	folder = Path(OUTAGE_MODEL_DIR).resolve()
	if folder.exists():
		shutil.rmtree(folder)
	outageResilience.new(str(folder))
	input_path = folder / 'allInputData.json'
	inputs = json.loads(input_path.read_text())
	# Take out the model's example circuit, customers and upgrades.
	(folder / f'{outageResilience.DEFAULT_FEEDER}.omd').unlink(missing_ok=True)
	for key in ('customers', 'customUserUpgrades'):
		(folder / inputs[f'{key}DataFileName']).unlink(missing_ok=True)
		inputs[f'{key}FileName'] = ''
	circuit = folder / CIRCUIT_FILE
	dssConvert.dssToOmd(in_dss, str(circuit))
	feeder = outageResilience.Feeder(outageResilience.readCircuit(circuit)[0], [], float(inputs['serviceTransformerKv']))
	record, left_out, joined = _convert_record(outages, feeder)
	if record.empty:
		raise ValueError('No outage of the record can be replayed. ' + ' '.join(f'Line {line}: {reason}' for line, reason in left_out.items()))
	islands, notes = _model_islands(data, feeder)
	if not islands:
		raise ValueError('No microgrid can be replayed. ' + ' '.join(unescape(note) for note in notes))
	record.to_csv(folder / outageResilience.DEFAULT_OUTAGES, index=False)
	_write_islands(folder, islands)
	pd.DataFrame({'load_name': _connected_loads(data['CRITICAL_LOADS'], feeder)}).to_csv(folder / outageResilience.DEFAULT_CRITICAL_LOADS, index=False)
	inputs.update({
		'feederName1': circuit.stem,
		'outageSource': 'outages',
		# A decimal such as 3.3333 would make an outage of exactly 200 seconds sustained.
		'momentaryMinutes': str(SUSTAINED_SECONDS / 60),
		'defaultModelUpgrades': 'off',
		'budget': '',
		'islandLoadShedding': 'on'})
	for key, name in (('outages', outageResilience.DEFAULT_OUTAGES), ('islands', outageResilience.DEFAULT_ISLANDS),
			('islandHours', outageResilience.DEFAULT_ISLAND_HOURS), ('criticalLoads', outageResilience.DEFAULT_CRITICAL_LOADS)):
		inputs[f'{key}DataFileName'] = inputs[f'{key}FileName'] = name
	input_path.write_text(json.dumps(inputs, indent=4))
	__neoMetaModel__.runForeground(str(folder))
	output = folder / 'allOutputData.json'
	if not output.is_file():
		raise ValueError(_model_error(folder))
	warnings = pd.read_csv(folder / outageResilience.WARNINGS_LOG_FILE, dtype=str, keep_default_na=False)['warning'].tolist()
	return json.loads(output.read_text()), warnings, left_out, joined, notes


def _outage_history(outages, results, left_out, joined, mismatch):
	"""Put the loads that each outage interrupted beside its row of the CSV. Rows without a replay of their own stay blank."""
	by_line = {int(row['outage_id']): row for row in results}
	replay_notes = {line: f'Left out. {reason}' for line, reason in left_out.items()}
	for first, *others in joined:
		replay_notes[first] = f'Joined with {validation._line_list(others)}.'
		replay_notes.update({line: f'Joined with line {first}, which has the results.' for line in others})
	names = lambda loads: ' '.join(loads) or 'None'
	rows = []
	for line in outages.index:
		row = by_line.get(line)
		if row is None:
			rows.append({})
			continue
		before, after = row['existing'], row['upgraded']
		rows.append({
			'Meters Affected': names(before['loads']),
			'Average Microgrid Duration_min': after['average_minutes'],
			'Microgrid Meters Affected': names(after['loads']),
			'Microgrid Meters Carried': names(after['carried_loads']),
			'Meter Count': before['load_count'],
			'Microgrid Meter Count': after['load_count'],
			'Customer Outage Minutes': before['customer_minutes'],
			'Microgrid Customer Outage Minutes': after['customer_minutes']})
	table = outages.join(pd.DataFrame(rows, index=outages.index))
	table['Date'] = table['Start'].dt.strftime('%Y-%m-%d')
	table['Replay Note'] = [replay_notes.get(line, '') for line in table.index]
	for column in ('Meter Count', 'Microgrid Meter Count'):
		table[column] = [str(int(value)) if value == value else '' for value in table[column]]
	table = table.reindex(columns=[
		'ComponentAff',
		'Start',
		'Finish',
		'Duration_min',
		*(['Replay Duration_min'] if mismatch else []),
		*(['Replay Note'] if replay_notes else []),
		'Meters Affected',
		'Average Microgrid Duration_min',
		'Microgrid Meters Affected',
		'Microgrid Meters Carried',
		'Date',
		'Meter Count',
		'Microgrid Meter Count',
		'Customer Outage Minutes',
		'Microgrid Customer Outage Minutes'])
	numbers = table.select_dtypes('float').columns
	table[numbers] = table[numbers].round(2)
	# The corner cell of the table says what its row labels are.
	table.columns.name = 'Line'
	return table


def _bar_chart(title, traces, **html_options):
	"""Draw one of the report's grouped bar charts."""
	fig = go.Figure(data=traces)
	fig.update_layout(
		title = title,
		legend = {'orientation':'h', 'xanchor':'left'},
		font = dict(
			family="sans-serif",
			color="black"))
	style_chart(fig)
	return fig.to_html(full_html=False, **html_options)


def _html_list(items):
	return '<ul>' + ''.join(f'<li>{escape(item)}</li>' for item in items) + '</ul>\n'


def main(in_csv, data, in_dss, out_html):
	'''
	Replay the outage record with omf's outageResilience model, before and after microgrid deployment

	:param in_csv: the path of the outage CSV. See docs/input_formats.md
	:type csv_path: str
	:param data: the data which contains the microgrid definitions
	:type data: dict
	:param in_dss: the path of the circuit file that contains the microgrids
	:type in_dss: str
	:param out_html: the path of the HTML file that will be created in this function
	:type out_html: str
	:raises Exception: if outageResilience can't run on the circuit, the record or the microgrids. The message is the model's own where it has one
	:rtype: None
	'''
	outages = validation._read_outages_csv(in_csv)
	# Name rows by their line of the CSV, as the input warnings do. The header is line 1.
	outages.index += 2
	for column in ('Start', 'Finish'):
		outages[column] = validation._outage_times(outages[column])
	mismatched = validation._mismatched_durations(outages)
	outages['Replay Duration_min'] = (outages['Finish'] - outages['Start']).dt.total_seconds() / 60
	try:
		output, warnings, left_out, joined, island_notes = _run_outage_model(in_dss, data, outages)
	except Exception as error:
		_clean_model_folder(str(error))
		raise
	_clean_model_folder()
	results = output['recordResults']
	# - CAIDI by load category, with the microgrids
	caidi = {row['category']: round(row['upgraded']['caidi'], 3) for row in results['categories']}
	caidi_groupings_html = _bar_chart(
		'Average sustained interruption duration by load category (CAIDI, minutes)',
		[go.Bar(name=name, x=['CAIDI'], y=[caidi[category]], hoverlabel_namelength=-1) for name, category in (
			('Noncritical Outside Microgrid', 'noncritical_outside_islands'),
			('Noncritical Inside Microgrid', 'noncritical_in_island'),
			('Critical Inside Microgrid', 'critical_in_island'),
			('Critical Outside Microgrid', 'critical_outside_islands'))],
		include_plotlyjs=project_plotlyjs(out_html), default_height='300px')
	# - SAIDI, SAIFI, CAIDI, ASAI and MAIFI by year, without and with the microgrids
	metrics = ['SAIDI', 'SAIFI', 'CAIDI', 'ASAI', 'MAIFI']
	# Don't report perfect availability for a year whose every row was left out.
	skipped = {outages.at[line, 'Start'].year for line in left_out} - {outages.at[line, 'Start'].year for line in outages.index if line not in left_out}
	years = [row for row in results['years'] if row['year'] not in skipped or row['existing']['asai'] < 1]
	years_grouping_html = _bar_chart(
		'Original and Adjusted Resilience Metrics by Year',
		[go.Bar(name=f'{name} ({row["year"]})', x=metrics,
			y=[round(row[circuit][metric.lower()], 8 if metric == 'ASAI' else 3) for metric in metrics], marker_color=color,
			hovertemplate=['%{x} %{y:.8f}' if metric == 'ASAI' else '%{x} %{y:.3f}' for metric in metrics],
			hoverlabel_namelength=-1)
		for row in years
		for circuit, name, color in (('existing', 'Without Microgrid', '#c47736'), ('upgraded', 'Microgrid', '#237344'))],
		include_plotlyjs=False, default_height='300px')
	# - Customer-minutes by month
	outage_timeline_html = _bar_chart(
		'Outage Timeline, Original and Microgrid',
		[go.Bar(name=name, x=[row['month'] for row in results['months']], y=[round(row[circuit], 2) for row in results['months']])
			for circuit, name in (('existing', 'Customer Outage Minutes'), ('upgraded', 'Microgrid Customer Outage Minutes'))],
		include_plotlyjs=False, default_height='600px')
	# - Outage table
	table = _outage_history(outages, results['outages'], left_out, joined, mismatched.any())
	table_html = '<h1>Full Outage History and Microgrid Adjustments</h1>' + table.to_html(na_rep='')
	# A single standalone document keeps all three figures usable offline.
	with open(out_html, 'w', encoding='utf-8') as report:
		report.write(f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Historical outage replay</title>
<style>body {{font-family: sans-serif}} table {{border-collapse: collapse}} th, td {{padding: .4em}} li {{margin: .3em 0}}</style>
</head><body>
<p>OMF's outageResilience model replays each outage twice, on the circuit without the microgrids and on the circuit with them.
Its protection and restoration logic decides who is out. The protective device that clears the fault puts out every load behind it.
Loads that switching can restore return before the repair, and the others return when the outage finishes.
The record's Meters Affected column is ignored and can be left out of the file.</p>
<p>A critical load in a microgrid is carried for REopt's survival hours, counted from the start of the outage, by the month, day and hour of that start.
It first loses power for 10 seconds while the microgrid takes over, which counts as a momentary interruption, so MAIFI can rise with microgrids.
When the hours run out, the load is out until its power returns. Noncritical loads are shed and stay out as they would without the microgrid.
A fault inside a microgrid gets no cover from it. A microgrid acts only in interruptions longer than {SUSTAINED_SECONDS} seconds.
Outages that overlap or touch share the backup window of the first one if they interrupt critical loads of the same microgrid. Any gap starts a new window.
February 29 uses the hours of February 28.</p>
<p>Sustained interruptions exceed {SUSTAINED_SECONDS} seconds. SAIDI and CAIDI use minutes. SAIFI and MAIFI use interruptions per customer.
Each load that is in service and connected to the source counts as one customer.
These four indices and the timeline count each interruption in its start month and year. The timeline includes momentary interruptions.
ASAI measures availability over each calendar year. It counts only the portion of each sustained interruption that falls in that year.</p>
<p>The history keeps each row of the record, by its line in the file. Its meter columns list the loads that lost power in the model.
An interruption that overlapping outages share belongs to the outage that cut the load off first, so a later row can list fewer meters.
A load that a microgrid carries stays in Microgrid Meters Affected because of its 10 seconds, which lowers the average duration of that row.
Outage minutes never include the time that a microgrid carries a load.</p>
""")
		if mismatched.any():
			report.write('<p>Some supplied durations differ from the timestamps by at least one second. '
				'Both scenarios use elapsed time for those records. Compare Duration_min and Replay Duration_min below.</p>\n')
		if outages['Start'].dt.tz is not None:
			report.write('<p>The record gives time zones. The replay uses the clock time of each start as written and drops the zone. '
				'REopt\'s hours follow the local clock, so write the record in local time.</p>\n')
		for note in island_notes:
			report.write(f'<p>{note}</p>\n')
		if left_out:
			report.write(f'<p>These rows of the record are left out of both scenarios ({len(left_out)} of {len(outages)}).</p>\n'
				+ _html_list(f'Line {line}: {reason}' for line, reason in left_out.items()))
		if joined:
			report.write('<p>These rows name the same component at overlapping times, so each group is one outage, from the earliest start to the latest finish.</p>\n'
				+ _html_list(f'{validation._line_list(sorted(group)).capitalize()}: {outages.at[group[0], "ComponentAff"]}' for group in joined))
		if skipped:
			report.write(f'<p>Every row that starts in {", ".join(map(str, sorted(skipped)))} was left out, so the charts say nothing about the outages of that time.</p>\n')
		if warnings:
			report.write('<p>The model\'s own warnings, which follow the charts, change how to read these numbers. They name an outage by the line of its first row.</p>\n')
		report.write('\n'.join([caidi_groupings_html, years_grouping_html, outage_timeline_html]))
		if warnings:
			report.write('\n<h1>Warnings from outageResilience</h1>\n' + _html_list(warnings))
		report.write(table_html + '\n</body></html>')


def _customer_outage_cost(csv_path):
	rows = [x.split(',') for x in open(csv_path).readlines()]
	header = rows[0]
	values = rows[1:]
	# print(header, values)
	for in_row in values:
		payload = in_row[1:5]
		print(in_row[0], payload)
		out = customerCost1(*payload)
		print(out)


def _utility_outage_cost_TEST():
	# utilityOutageTable(average_lost_kwh, profit_on_energy_sales, restoration_cost, hardware_cost, outageDuration, output_dir)
	utilcost = utilityOutageTable([1000,1000,1000], 0.02, 5000, 9000, 5, None) #None = tempfile output.
	print(utilcost)


def __test_getting_affloads(affected_obj='692675', test_file='lehigh_base_phased.dss'):
	''' Test getting loads affected by an outage on a TREE. '''
	tree = dssConvert.dssToTree(test_file)
	sub_obs = opendss.get_subtree_obs(affected_obj, tree)
	print('SUB_OBS', len(sub_obs), sub_obs)
	sub_loads = [x['object'][5:] for x in sub_obs if x.get('object','').startswith('load.')]
	print('SUBLOAD_NAMES', len(sub_loads), sub_loads)


def _write_csv(filename, fields, rows):
	''' Helper function to write a CSV. '''
	with open(filename, 'w') as csvfile:
		csvwriter = csv.writer(csvfile)
		csvwriter.writerow(fields)
		csvwriter.writerows(rows)


def _random_outage(tree):
	''' Generate single random outage on a tree, return affected loads. '''
	all_line_names = [x.get('object')[5:] for x in tree if x.get('object','').startswith('line.')]
	all_transformer_names = [x.get('object')[12:] for x in tree if x.get('object', '').startswith('transformer.')]
	all_line_names.extend(all_transformer_names)
	# for lehigh: all_line_names = ['670671','645646','692675','684611','684652','671692','632633','671684','632645','632670','650632','671680']
	out_line = random.choice(all_line_names)
	duration = exponential(scale=100)
	start_date = f'{randint(2015, 2021)}-{randint(1,12)}-{randint(1,28)} {randint(0,23)}:{randint(0,59)}:{randint(0,59)}'
	start_date_dt = dt.strptime(start_date, '%Y-%m-%d %H:%M:%S')
	end_date_dt = start_date_dt + td(minutes=duration)
	end_date = dt.strftime(end_date_dt, '%Y-%-m-%-d %-H:%M:%S') # yuck! stftime and strptime have different format string syntaxes
	obs_affected = opendss.get_subtree_obs(out_line, tree)
	loads_affected = [x['object'][5:] for x in obs_affected if x.get('object','').startswith('load.')]
	return [out_line, start_date, end_date, duration, ' '.join(loads_affected)]


def _many_random_outages(count, out_filename, in_dss):
	''' Create <count> outages for the Lehigh circuit. '''
	tree = dssConvert.dssToTree(in_dss)
	rows = []
	for x in range(count):
		rows.append(_random_outage(tree))
	OUTAGE_CSV_COLS = ['ComponentAff', 'Start', 'Finish', 'Duration_min', 'Meters Affected']
	_write_csv(out_filename, OUTAGE_CSV_COLS, rows)


def _tests():
	from tests.smoke_projects import check_resilience
	return check_resilience()


if __name__ == '__main__':
	_tests()