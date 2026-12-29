import random, json, re, shutil, csv
from calendar import isleap
from math import fsum
from pathlib import Path
from random import randint
from datetime import datetime as dt
from datetime import timedelta as td
from tempfile import TemporaryDirectory
import pandas as pd
from numpy.random import exponential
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
# - MicrogridUP's own warnings and workflow of the replay, in the project's folder beside the tab's page. The model keeps its own two logs in its folder
WARNINGS_FILE = 'microgridUP_resilience_warnings.csv'
WORKFLOW_FILE = 'microgridUP_resilience_workflow.csv'
# - An interruption is sustained when it is longer than this
SUSTAINED_SECONDS = 200
# - What the model's page and logs call the two circuits and an island, what the page shows and how its timeline is colored. omf's Help page of the model explains each input
PAGE_INPUTS = {
	'existingCircuitName': 'Without microgrid',
	'upgradedCircuitName': 'Microgrid',
	'existingCircuitPhrase': 'the circuit without the microgrids',
	'upgradedCircuitPhrase': 'the circuit with the microgrids',
	'islandName': 'microgrid',
	'shownSections': 'logs restoration reliability timeline outageLog',
	'showDollars': 'off',
	'timelineColors': 'circuit'}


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
	:return: the record, whose outage_id is the line of the CSV row of the outage that starts first, why each row that was left out is not in it, keyed
		by line, and the lines that became one outage, as lists that start with the line of its outage_id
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
	:return: the islands as (name, switch, loads, hours) rows, the names of the microgrids whose load year is a leap year, and warnings
	:rtype: tuple
	'''
	islands = []
	warnings = []
	names = set()
	legacy, no_hours, leap = [], [], []
	for mg_name, mg in data['MICROGRIDS'].items():
		loads = _connected_loads(mg['loads'], feeder)
		switch = str(validation._microgrid_switch(mg) or '').strip()
		problem = _switch_problem(feeder, mg_name, switch, loads) if loads else 'None of its loads is in service and connected to the source.'
		if problem:
			warnings.append(f'Microgrid {mg_name} is left out of the replay. {problem} Its loads get no backup and count as outside a microgrid.')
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
		warnings.append(f'REopt has no December 31 start hours for {", ".join(sorted(leap))}, whose load year is a leap year. '
			'An outage that starts on that day gets no backup from them.')
	if legacy:
		warnings.append(f'Legacy average survival used for {", ".join(sorted(legacy))} because hourly profiles were unavailable.')
	if no_hours:
		warnings.append(f'No REopt survival hours were found for {", ".join(sorted(no_hours))}. Their critical loads get no backup in the replay.')
	return islands, sorted(leap), warnings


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


def _warning_rows(outages, left_out, input_warnings, island_warnings):
	'''
	Gather what the user should check about the outage file and the microgrids

	:param outages: the outages, as read by validation._read_outages_csv(), with parsed times and the lines of the file as the index
	:type outages: DataFrame
	:param left_out: why each row that was left out is not in the record, keyed by line
	:type left_out: dict
	:param input_warnings: the warnings of validation.get_outages_csv_warnings()
	:type input_warnings: list
	:param island_warnings: the warnings of _model_islands()
	:type island_warnings: list
	:return: the warnings
	:rtype: list
	'''
	warnings = [*input_warnings, *(f'Line {line} of the outage file is left out. {reason}' for line, reason in left_out.items())]
	years = {line: start.year for line, start in outages['Start'].items()}
	# A year without a row in the record would look like a year of perfect service.
	empty = sorted({years[line] for line in left_out} - {year for line, year in years.items() if line not in left_out})
	if empty:
		warnings.append(f'Every row of the outage file that starts in {", ".join(map(str, empty))} is left out. The results say nothing about the '
			'outages of that time, even where they show no interruptions.')
	return warnings + island_warnings


def _workflow_rows(outages, joined, leap):
	'''
	Say what MicrogridUP does to the outage file and the microgrids before the model runs, and what it sets in the model. How the model computes its
	results is in the model's own workflow log and isn't repeated here

	:param outages: the outages, as read by validation._read_outages_csv(), with parsed times and the lines of the file as the index
	:type outages: DataFrame
	:param joined: the lines that became one outage, as _convert_record() returns them
	:type joined: list
	:param leap: the microgrids whose load year is a leap year, as _model_islands() returns them
	:type leap: list
	:return: the steps, a sentence or more each
	:rtype: list
	'''
	steps = [
		'MicrogridUP replays the outage file with OMF\'s outageResilience model, on the circuit with the microgrids\' equipment. How the model computes its results is in '
			f'{OUTAGE_MODEL_DIR}/{outageResilience.METHODS_LOG_FILE}.',
		'An outage has the line of its row in the outage file as its ID. The header is line 1.',
		'An outage lasts from its Start to its Finish, whatever its Duration_min. Every cause is unknown, since MicrogridUP reads none from the file. A Meters '
			'Affected column is ignored, since the model works out which loads lose power.',
		'A row that the model can\'t use, such as one whose component isn\'t in the circuit, is left out, and a warning gives the reason.']
	if outages['Start'].dt.tz is not None:
		steps.append('The outage file gives time zones. The replay uses the clock time of each start as written, drops the zone and keeps each outage\'s true length, even '
			'when the clock changes during it. REopt\'s hours follow the local clock, so write the file in local time.')
	steps += [f'{validation._line_list(sorted(group)).capitalize()} of the outage file name {outages.at[group[0], "ComponentAff"]} at overlapping times, so '
		f'they are one outage, from the earliest start to the latest finish. Its ID is {group[0]}, the line of the row that starts first.' for group in joined]
	steps += [
		'Each microgrid of the project goes to the model with its switch and with its loads that are in service and connected to the source. A microgrid without such a '
			'load, or without a switch that cuts its loads off from the rest of the circuit, is left out with a warning, and its loads count as outside a microgrid. The '
			'comparison designs mgCentral and mgEconomic are never passed to the model.',
		'The hours that a microgrid carries its critical loads come from REopt\'s outage simulation, which gives them for each hour of the year in which an outage can '
			'start. A microgrid whose results give only the average gets the average for every hour, and one whose results give neither gets 0 hours, each with a warning.']
	if leap:
		steps.append(f'The load year of {", ".join(leap)} is a leap year. REopt\'s hours of a leap year include February 29 and end on December 30, and the model reads a year of '
			'365 days. MicrogridUP leaves out the hours of February 29 and gives December 31 no hours.')
	return steps + [
		'Island Load Shedding is On in the model, since REopt\'s hours are for the critical loads alone.',
		f'The Momentary Threshold of the model is {SUSTAINED_SECONDS} seconds.',
		'The model searches for no upgrades, and MicrogridUP gives it none but the microgrids.',
		f'The tab hides the model\'s dollar figures. They are in the model\'s files in the folder {OUTAGE_MODEL_DIR}.']


def _write_logs(warnings, workflow):
	"""Write MicrogridUP's own two files, the warnings only if there are any, and describe them for the line at the top of the model's page."""
	pd.DataFrame({'workflow': workflow}).to_csv(WORKFLOW_FILE, index=False)
	if warnings:
		pd.DataFrame({'warning': warnings}).to_csv(WARNINGS_FILE, index=False)
	return {'name': 'MicrogridUP', 'warningCount': len(warnings), 'warnings': WARNINGS_FILE if warnings else None, 'workflow': WORKFLOW_FILE}


def _run_outage_model(in_csv, data, in_dss):
	'''
	Run omf's outageResilience on the outage record, with the microgrids as its islands and no search for upgrades. Its folder is remade on each run

	:param in_csv: the path of the outage CSV
	:type in_csv: str
	:param data: the data which contains the microgrid definitions
	:type data: dict or MappingProxyType
	:param in_dss: the path of the circuit file that contains the microgrids
	:type in_dss: str
	:return: the model's folder, with its results, and MicrogridUP's own two files as _write_logs() describes them
	:rtype: tuple
	'''
	outages = validation._read_outages_csv(in_csv)
	# Name rows by their line of the CSV, as the input warnings do. The header is line 1.
	outages.index += 2
	for column in ('Start', 'Finish'):
		outages[column] = validation._outage_times(outages[column])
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
	islands, leap, island_warnings = _model_islands(data, feeder)
	if not islands:
		raise ValueError('No microgrid can be replayed. ' + ' '.join(island_warnings))
	record.to_csv(folder / outageResilience.DEFAULT_OUTAGES, index=False)
	_write_islands(folder, islands)
	pd.DataFrame({'load_name': _connected_loads(data['CRITICAL_LOADS'], feeder)}).to_csv(folder / outageResilience.DEFAULT_CRITICAL_LOADS, index=False)
	input_warnings = validation.get_outages_csv_warnings(in_csv, json.loads(circuit.read_text())['tree'])
	logs = _write_logs(_warning_rows(outages, left_out, input_warnings, island_warnings), _workflow_rows(outages, joined, leap))
	inputs.update({
		**PAGE_INPUTS,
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
	if not (folder / 'allOutputData.json').is_file():
		raise ValueError(_model_error(folder))
	return folder, logs


def main(in_csv, data, in_dss, out_html):
	'''
	Replay the outage record with omf's outageResilience model, before and after microgrid deployment, and write the model's own page

	:param in_csv: the path of the outage CSV. See docs/input_formats.md
	:type csv_path: str
	:param data: the data which contains the microgrid definitions
	:type data: dict
	:param in_dss: the path of the circuit file that contains the microgrids
	:type in_dss: str
	:param out_html: the path of the HTML file that will be created in this function. The page's links go to the model's logs in OUTAGE_MODEL_DIR
		and to WARNINGS_FILE and WORKFLOW_FILE, all beside it in the working directory
	:type out_html: str
	:raises Exception: if outageResilience can't run on the circuit, the record or the microgrids. The message is the model's own where it has one
	:rtype: None
	'''
	# An earlier run's files must not stand beside this run's page, even if this run fails.
	for name in (WARNINGS_FILE, WORKFLOW_FILE):
		Path(name).unlink(missing_ok=True)
	try:
		folder, logs = _run_outage_model(in_csv, data, in_dss)
	except Exception as error:
		_clean_model_folder(str(error))
		raise
	_clean_model_folder()
	outageResilience.writeStandalonePage(folder, out_html, callerLogs=logs)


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