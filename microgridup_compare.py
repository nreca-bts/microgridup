"""Read two finished studies without changing the working directory or starting a solver."""
import csv
from datetime import datetime, timedelta
import filecmp
from io import StringIO
import json
import math
from pathlib import Path
import re

import microgridup
import microgridup_design as design
from microgridup_reports import report_folders
from microgridup_resilience import hourly_survival
import microgridup_study as study_info


# Only additive measures can be totaled across islands. A shared-meter NPV
# cannot be inferred by summing separate electric bills.
STARTS = 'Starts meeting target (of 8,760)'
COSTS = ('CapEx ($)', 'CapEx after Tax Incentives ($)', 'O+M Costs (Yr 1 $ before tax)')
EQUIPMENT = ('New Fossil Generation (kW)', 'New Solar (kW)', 'New Wind (kW)',
	'New Battery Power (kW)', 'New Battery Energy Storage (kWh)')
CAPACITIES = EQUIPMENT + tuple(key.replace('New ', 'Existing ') for key in EQUIPMENT)
LABELS = {
	'LOAD_GROWTH_PERCENT': 'Site load growth (%)', 'ADDITIONAL_LOADSHAPE_METER': 'Additional load meter',
	'QSTS_STEPS': 'Electrical simulation hours', 'FAULTED_LINES': 'Outage lines',
	'singlePhaseRelayCost': 'Single-phase disconnect ($)', 'threePhaseRelayCost': 'Three-phase disconnect ($)',
	'year': 'Load year', 'analysisYears': 'Analysis period (years)', 'outageDuration': 'Outage target (h)',
	'energyCost': 'Energy price ($/kWh)', 'demandCost': 'Demand charge ($/kW-month)', 'wholesaleCost': 'Export credit ($/kWh)',
	'value_of_lost_load': 'Value of lost load ($/kWh)', 'urdbResponse': 'Custom tariff (URDB JSON)',
	'fuelAvailable': 'Fuel limit (gal)', 'dieselFuelCostGal': 'Fuel price ($/gal)', 'dieselMax': 'Generator maximum (kW)',
	'discountRate': 'Discount rate (%/year)', 'omCostEscalator': 'O&M escalation (%/year)',
	'minGenLoading': 'Minimum generator loading (%)', 'batterySocMinFraction': 'Minimum state of charge (%)',
	'solverTolerance': 'REopt target gap (%)',
}


def _number(value):
	number = float(value)
	if isinstance(value, bool) or not math.isfinite(number):
		raise ValueError('Invalid saved number.')
	return number


def _setting(key, value):
	"""Use the editor's units, including the fractions saved by REopt."""
	label = LABELS.get(key) or re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', key).replace('_', ' ').capitalize()
	if key in ('discountRate', 'omCostEscalator', 'minGenLoading', 'batterySocMinFraction', 'solverTolerance') or key.endswith('ItcPercent'):
		if key.endswith('ItcPercent'):
			label = key.removesuffix('ItcPercent').capitalize() + ' tax credit (%)'
		if value is not None:
			value = round(100 * _number(value), 10)
	if isinstance(value, (dict, list)):
		value = json.dumps(value, sort_keys=True, ensure_ascii=False)
	return label, value


def _project_settings(inputs):
	# Older projects used the standard 5% target implicitly.
	settings = {'solverTolerance': .05, **inputs['REOPT_INPUTS']}
	project = dict(_setting(key, value) for key, value in settings.items())
	for key in ('QSTS_STEPS', 'FAULTED_LINES', 'LOAD_GROWTH_PERCENT', 'ADDITIONAL_LOADSHAPE_METER',
			'singlePhaseRelayCost', 'threePhaseRelayCost'):
		if key in inputs:
			label, value = _setting(key, inputs[key])
			project[label] = value
	for meter, rate in (inputs.get('LOAD_GROWTH_SPECIFIC') or {}).items():
		project[f'{meter} · Load growth (%)'] = rate
	return project


def _island_details(details, name, island, critical, report):
	"""Compare by island and asset name, even when study-wide totals are identical."""
	for load in island['loads']:
		key = load.casefold()
		if key in details['assigned meters']:
			raise ValueError('Meter assigned more than once.')
		details['assigned meters'][key] = name + (' · Critical' if key in critical else '')
	for asset in island.get('gen_obs_existing', []):
		details['existing equipment'][asset.casefold()] = name
	for field in CAPACITIES:
		if report.get(field):
			details['equipment ratings'][f'{name} · {field}'] = _number(report[field])
	overrides = island.get('parameter_overrides') or {}
	reopt = overrides.get('reopt_inputs') or {}
	for key, value in {**overrides, **reopt}.items():
		if key != 'reopt_inputs':
			label, value = _setting(key, value)
			details['island overrides'][f'{name} · {label}'] = value


def _solver_notes(folder, name, quick, messages):
	"""Only compare the islands that contributed to the displayed costs."""
	result = study_info.saved_metadata(folder / 'results.json')
	if not result.get('status'):
		result['status'] = study_info.saved_metadata(folder / 'allOutputData.json').get('solverStatus1')
	limits, gaps = study_info.solver_warnings(name, result), []
	for suffix, case in (('', name), ('_bau', name + ' existing-system baseline')):
		status = result.get('status' + suffix)
		if not status:
			# Some older runs retained the warning but no structured status.
			limits.extend(message for message in messages if message.startswith(case + ' reached the REopt '))
		elif status == 'optimal' and quick:
			if gap := study_info.relative_gap(result, suffix):
				gaps.append(f'{case} met the Quick solve target with a relative gap of {gap}.')
	return limits, gaps


def _study(directory, inputs):
	islands = inputs['MICROGRIDS']
	if not isinstance(islands, dict) or not islands or any(not name or Path(name).name != name for name in islands):
		raise ValueError('Invalid microgrid list.')
	meters = {load.casefold() for island in islands.values() for load in island['loads']}
	critical = meters.intersection(load.casefold() for load in inputs['CRITICAL_LOADS'])
	details = {'assigned meters': {}, 'existing equipment': {}, 'study inputs': _project_settings(inputs), 'fuel per island': {},
		'island settings': {}, 'island overrides': {}, 'equipment ratings': {}}
	details['software versions'] = study_info.software_versions(study_info.saved_metadata(directory / study_info.RUN_FILE))
	warnings = directory / 'user_warnings.txt'
	text = warnings.read_text() if warnings.is_file() else ''
	# The overview checks the generator output of every design page it shows each time it is built, and a report refresh keeps the
	# saved user_warnings.txt as it was. Check the same REopt folders the same way, so the low generator output warnings match the
	# overview. A warning that user_warnings.txt already holds is counted once
	for name, folder in report_folders(directory, sorted(islands))[0].items():
		loading = design._generator_loading_warning(json.loads((directory / folder / 'allInputData.json').read_text()),
			json.loads((directory / folder / 'allOutputData.json').read_text()))
		if loading:
			text += f'\n{name} — {loading["message"]}'
	messages = study_info.warnings_by_priority(text, directory)
	quick = inputs['REOPT_INPUTS'].get('solverTolerance') == .15
	solver, solved_gaps = [], []
	reports, durations, fuel, years = [], [], [], set()
	# Keep one mask for the same 8,760 start hours across every island.
	covered = [True] * 8760 if critical else None
	for name, circuit in microgridup._island_circuits(sorted(islands)):
		with (directory / f'ultimate_rep_{circuit}.csv').open(newline='') as file:
			report, = csv.DictReader(file)
		if report['Microgrid Name'] != name:
			raise ValueError('Saved island does not match the project.')
		reports.append(report)
		folder = directory / f'reopt_{name}'
		settings = json.loads((folder / 'allInputData.json').read_text())
		duration = _number(settings['outageDuration'])
		if not duration.is_integer() or not 0 < duration <= 8760:
			raise ValueError('Invalid outage duration.')
		durations.append(int(duration))
		fuel.append(_number(settings['fuelAvailable']) if settings.get('fuelAvailable') is not None else None)
		island = islands[name]
		_island_details(details, name, island, critical, report)
		reopt = (island.get('parameter_overrides') or {}).get('reopt_inputs') or {}
		limits, gaps = _solver_notes(folder, name, quick, messages)
		solver.extend(limits)
		solved_gaps.extend(gaps)
		year = settings.get('year', reopt.get('year', inputs['REOPT_INPUTS'].get('year')))
		years.add(str(year))
		details['fuel per island'][f'{name} (gal)'] = fuel[-1]
		for label, value in [('Switch', island.get('switch')), ('Generation bus', island.get('gen_bus')),
				('Load year', year), ('Target (h)', int(duration)), ('Sizing start (hour)', settings.get('outage_start_hour'))]:
			if value is not None:
				details['island settings'][f'{name} · {label}'] = value
		if covered is not None:
			try:
				profile = hourly_survival(folder)
			except (OSError, TypeError, ValueError, OverflowError):
				profile = None
			covered = None if profile is None else [ok and hours >= duration for ok, hours in zip(covered, profile)]

	def total(field):
		if any(not row.get(field) for row in reports):
			return None
		return round(math.fsum(_number(row[field]) for row in reports), 4)

	values = {field: total(field) for field in COSTS + EQUIPMENT}
	values['Net present value ($)'] = total('Net Present Value ($)') if len(reports) == 1 else None
	values.update({'Islands': len(islands), 'Assigned loads': len(meters), 'Assigned critical loads': len(critical),
		'Total fuel allowance (gal)': sum(fuel) if None not in fuel else None,
		STARTS: sum(covered) if covered is not None else None})
	electrical = [text for text, (_, label, _) in messages.items() if label in ('Interconnection', 'Control', 'Dispatch')
		or text.startswith('Grid-connected') or 'Oneline diagram' in text]
	# Keep early stops visible even when other islands met the Quick solve target.
	if quick:
		solver.append('Quick solve used a 15% target. A lower-cost design may exist.')
		solver.extend(solved_gaps)
	return dict(name=directory.name, values=values, details=details, electrical=electrical, solver=solver,
		covered=covered, years=years, critical=critical, durations=set(durations),
		target=', '.join(map(str, sorted(set(durations)))), fuel=sorted(set(fuel), key=lambda v: math.inf if v is None else v))


def _display(value, signed=False):
	if value is None:
		return '—'
	# Keep small but nonzero equipment ratings visible, as in Overview.
	text = f'{value:,.4f}'.rstrip('0').rstrip('.')
	return '+' + text if signed and value > 0 else text


def _critical_demand_issue(directories, critical):
	"""Compare adjusted meter readings, before island grouping, in bounded memory."""
	# loads_original.csv omits growth and additional demand. Island totals can
	# conceal equal and opposite edits to meters that move between islands.
	a, b = (directory / 'loads.csv' for directory in directories)
	try:
		with a.open(encoding='utf-8-sig', newline='') as left, b.open(encoding='utf-8-sig', newline='') as right:
			readers = [csv.reader(f, strict=True) for f in (left, right)]
			indexes = []
			for reader in readers:
				header = next(reader)
				index = {name.casefold(): i for i, name in enumerate(header)}
				if len(index) != len(header) or not critical.issubset(index):
					return 'A saved load file has ambiguous or missing critical meter names.'
				indexes.append(index)
			columns = [(name, indexes[0][name], indexes[1][name]) for name in sorted(critical)]
			for hour in range(1, 8761):
				x, y = next(readers[0]), next(readers[1])
				if len(x) != len(indexes[0]) or len(y) != len(indexes[1]):
					raise ValueError('Incomplete meter row.')
				for name, i, j in columns:
					if _number(x[i]) != _number(y[j]):
						return f'Critical demand differs for meter “{name}” at hour {hour:,}.'
			if any(next(reader, None) is not None for reader in readers):
				raise ValueError('Extra readings.')
	except (OSError, ValueError, StopIteration, csv.Error):
		return 'Both studies need 8,760 valid hourly readings for each assigned critical meter.'


def _start_comparison(left, right, directories):
	"""Separate the shared service mission from the cost and equipment assumptions."""
	if any(study['covered'] is None for study in (left, right)):
		return dict(reason='Both studies need complete hourly replays for assigned critical loads.')
	if left['critical'] != right['critical']:
		return dict(reason='The assigned critical meters differ.')
	years = left['years'] | right['years']
	if len(years) != 1 or not re.fullmatch('[1-9][0-9]{3}', next(iter(years))):
		return dict(reason='The islands need the same known load year.')
	targets = left['durations'] | right['durations']
	if len(targets) != 1:
		return dict(reason='The islands need a common outage target.')
	if issue := _critical_demand_issue(directories, left['critical']):
		return dict(reason=issue)
	counts = {'Both meet target': 0, 'Baseline only': 0, 'Alternative only': 0, 'Neither meets target': 0}
	changed = []
	for i, (a, b) in enumerate(zip(left['covered'], right['covered'])):
		if a != b:
			counts['Baseline only' if a else 'Alternative only'] += 1
			changed.append((i, a, b))
		else:
			counts['Both meet target' if a else 'Neither meets target'] += 1
	return dict(year=int(next(iter(years))), target=next(iter(targets)), counts=counts, changed=changed)


def compare(directories, inputs):
	left, right = studies = [_study(folder, data) for folder, data in zip(directories, inputs)]
	details = {}
	for label, a in left['details'].items():
		b = right['details'][label]
		missing = 'Not assigned' if label in ('assigned meters', 'existing equipment') else None
		changes = [(key, a.get(key, missing), b.get(key, missing)) for key in sorted(a.keys() | b.keys())
			if a.get(key) != b.get(key)]
		if changes:
			details[label] = changes
	different = list(details)
	for label, file in [('load profiles', 'loads.csv'), ('circuit files', 'circuit.dss')]:
		paths = [folder / file for folder in directories]
		if not all(path.is_file() for path in paths) or not filecmp.cmp(*paths, shallow=False):
			different.append(label)
	starts = _start_comparison(left, right, directories)
	rows, raw = [], []
	for key in ('Islands', 'Assigned loads', 'Assigned critical loads', 'Total fuel allowance (gal)', 'Fuel per island (gal)', 'Outage target (h)',
			STARTS, *COSTS, 'Net present value ($)', *EQUIPMENT):
		if key == 'Fuel per island (gal)':
			a, b = (study['fuel'] for study in studies)
			rows.append((key, ', '.join(map(_display, a)), ', '.join(map(_display, b)), '—'))
			raw.append((key, *[v[0] if len(v) == 1 else ', '.join(map(str, v)) for v in (a, b)], None))
			continue
		if key == 'Outage target (h)':
			rows.append((key, left['target'], right['target'], '—'))
			raw.append((key, left['target'], right['target'], None))
			continue
		a, b = left['values'][key], right['values'][key]
		comparable = key != STARTS or 'reason' not in starts
		delta = round(b - a, 4) if comparable and a is not None and b is not None else None
		rows.append((key, _display(a), _display(b), _display(delta, signed=True)))
		raw.append((key, a, b, delta))
	return dict(studies=studies, rows=rows, raw=raw, different=different, details=details, starts=starts)


def _csv_cell(value):
	# Keep computed negative numbers numeric. Treat project-supplied text
	# starting with formula characters as literal text in spreadsheets.
	if isinstance(value, str) and (value.startswith(('\r', '\n', '\t')) or value.lstrip().startswith(('=', '+', '-', '@'))):
		return "'" + value
	return value


def comparison_csv(results, download):
	"""Use the same study snapshot and pass masks as the HTML tables."""
	stream = StringIO(newline='')
	writer = csv.writer(stream)

	def write(*cells):
		writer.writerow(map(_csv_cell, cells))

	starts = results['starts']
	left, right = results['studies']
	headings = (f"Baseline ({left['name']})", f"Alternative ({right['name']})")
	if download == 'changed-starts':
		write('Start hour (1-8760)', 'Modeled start', 'Target (h)', *headings)
		origin = datetime(starts['year'], 1, 1)
		for i, a, b in starts['changed']:
			write(i + 1, (origin + timedelta(hours=i)).isoformat(' ', 'minutes'), starts['target'],
				'Meets' if a else 'Misses', 'Meets' if b else 'Misses')
	else:
		write('Section', 'Measure', *headings, 'Change', 'Starts (of 8,760)')
		if results['different']:
			write('Differences', ', '.join(results['different']), None, None, None, None)
		for row in results['raw']:
			write('Results', *row, None)
		for label, rows in results['details'].items():
			for key, a, b in rows:
				write(label.capitalize(), key, a, b, None, None)
		if 'reason' in starts:
			write('Start comparison unavailable', starts['reason'], None, None, None, None)
		else:
			for label, count in starts['counts'].items():
				write(f"{starts['year']} · {starts['target']} h", label, None, None, None, count)
		for study in results['studies']:
			for title, notes in [('Solver notes', study['solver']), ('Electrical warnings', study['electrical'])]:
				for warning in notes:
					write(title, study['name'], warning if study is left else None,
						warning if study is right else None, None, None)
	return stream.getvalue()
