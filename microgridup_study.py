"""Small, solver-free annotations for the existing Overview."""
import json
import math
import os
from pathlib import Path
import re

RUN_FILE = Path('study_run.json')


def record_run(seconds):
	"""Store the analysis environment once. A later report refresh may run on another build."""
	def revision(name):
		value = os.getenv(name, '')
		return value if re.fullmatch(r'[0-9a-f]{40}', value) else None

	RUN_FILE.write_text(json.dumps(dict(microgridup=revision('MGU_REV'), omf=revision('OMF_REV'),
		analysis_seconds=round(seconds, 1)), indent=2))


def headline(inputs, summary, service):
	"""Use the same assigned meters and synchronized starts as the design calculation."""
	islands = inputs['MICROGRIDS']
	assigned = {load.casefold() for mg in islands.values() for load in mg['loads']}
	count = len(assigned.intersection(load.casefold() for load in inputs['CRITICAL_LOADS']))
	cost = summary['CapEx ($)'][-1]
	if cost is None or not math.isfinite(cost):
		return ''
	budget = f'Estimated capital cost is ${cost:,.0f} before incentives'
	if not count:
		return budget + ' with no critical loads assigned.'
	# A pooled comparison, if present, comes after the island and joint rows.
	row = service[len(islands) if len(islands) > 1 else 0]
	target = 'individual island targets' if row['target'] == 'Per island' else f"the {row['target']}-hour target"
	loads = f"{count:,} critical load{'s' if count != 1 else ''}"
	if row['count'] is None:
		return f'{budget} for {loads}. Outage coverage is unknown.'
	return (f'The ${cost:,.0f} design (before incentives) meets {target} for {loads} '
		f"in {row['count']:,} of 8,760 modeled starts.")


def procurement(summary, service):
	"""Aggregate island nameplates once, excluding the portfolio and any pooled scenarios."""
	names = summary['Microgrid Name'][:-1]
	if not names:
		return []

	def total(values):
		if len(values) != len(names) or not all(isinstance(v, (int, float)) and 0 <= v < math.inf for v in values):
			return None
		value = round(math.fsum(values), 4)
		return int(value) if value.is_integer() else value

	installed = {row['name']: row['installed_storage'] for row in service[:len(names)] if 'installed_storage' in row}
	rows = []
	for field, label, storage_index in (
			('Solar (kW)', 'Solar PV (kW)', None),
			('Wind (kW)', 'Wind (kW)', None),
			('Fossil Generation (kW)', 'Fossil generation (kW)', None),
			('Battery Power (kW)', 'Battery power (kW)', 0),
			('Battery Energy Storage (kWh)', 'Battery energy (kWh)', 1)):
		existing = total(summary.get('Existing ' + field, [])[:-1])
		new = total(summary.get('New ' + field, [])[:-1])
		if storage_index is not None:
			in_service = total([installed[name][storage_index] for name in names if name in installed])
		else:
			in_service = round(existing + new, 4) if existing is not None and new is not None else None
		rows.append((label, existing, new, in_service))
	return rows


def details(inputs, folders):
	"""Read saved data only, including for projects created before build IDs were captured."""
	rows = []
	try:
		run = json.loads(RUN_FILE.read_text())
	except (OSError, ValueError):
		run = {}
	if isinstance(run, dict):
		for key, label in [('microgridup', 'MicrogridUP'), ('omf', 'OMF')]:
			revision = run.get(key)
			if isinstance(revision, str) and re.fullmatch(r'[0-9a-f]{40}', revision):
				rows.append((label, revision[:12]))
		if run.get('analysis_seconds') is not None:
			rows.append(('Analysis time', f"{run['analysis_seconds']} s"))
	if not any(label in ('MicrogridUP', 'OMF') for label, _ in rows):
		rows.insert(0, ('Build revisions', 'Not recorded'))
	files = [Path(str(inputs[k]).replace('\\', '/')).name
		for k in ('BASE_DSS', 'LOAD_CSV', 'OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV') if inputs.get(k)]
	rows.append(('Saved inputs', ', '.join(files)))
	settings = inputs.get('REOPT_INPUTS', {})
	for key, label in [('year', 'Load year'), ('analysisYears', 'Analysis years')]:
		if key in settings:
			rows.append((label, settings[key]))
	for name, folder in folders.items():
		path = Path(folder, 'results.json')
		if path.is_file():
			solve = json.loads(path.read_text())
			seconds = solve.get('solver_seconds')
			timing = f' ({seconds:.1f} s)' if isinstance(seconds, (int, float)) else ''
			rows.append((f'REopt · {name}', str(solve.get('status') or 'Status not recorded') + timing))
	return rows


def warning_hint(message):
	"""Link common messages to existing evidence. Keep unrecognized warnings visible."""
	if message.startswith('Supporting critical loads across microgrids assumes'):
		return 'Note', 'Upgrade costs', '#upgrades'
	if message.startswith(('Skipping the central comparison', 'Skipping the economic comparison')):
		return 'Note', 'Inputs', 'view_inputs.html'
	if 'outage starts' in message or 'hourly survival' in message:
		return 'Warning', 'Coverage', '#coverage'
	if 'Oneline diagram' in message and Path('circuit_oneline.html').is_file():
		return 'Warning', 'Oneline', 'circuit_oneline.html'
	if 'Oneline diagram' in message or 'loads use phases' in message or 'no coordinates' in message:
		return 'Warning', 'Map', 'circuit_map/geoJson_offline.html'
	if message.startswith('Pre-existing battery') or 'of existing storage' in message:
		return 'Warning', 'Equipment', '#island-results'
	if message.startswith('Outages CSV:'):
		return 'Warning', 'Resilience', 'output_resilience.html'
	if 'hosting capacity snapshot' in message or message.startswith('Hosting capacity'):
		return 'Warning', 'Interconnection', 'hosting_capacity/traditionalGraphTable.html'
	if message.startswith(('Grid-connected OpenDSS power', 'Grid-connected dispatch')):
		chart = 'timeseries_gen.csv.plot.html'
		return ('Warning', 'Interconnection', chart) if Path(chart).is_file() else ('Warning', '', '')
	if message.startswith('Grid-connected'):
		return 'Warning', 'Interconnection', 'timeseries_load.csv.plot.html'
	if message.startswith(('Control simulation', 'Control simulates', 'Islanded')) or any(phrase in message for phrase in (
		'simulated outage dispatch', 'critical service voltage', 'outage power readings',
		'missing its power monitor', 'kVA rating in', 'outside the fuel tables')):
		return 'Warning', 'Control', 'output_control.html'
	if 'logs.log' in message:
		return 'Warning', 'Files', 'logs.log'
	return 'Warning', 'Inputs', 'view_inputs.html'


def warnings_by_priority(text):
	"""Keep actionable warnings above informational notes and suppress exact duplicates."""
	items = {}
	for message in text.splitlines():
		message = message.strip()
		if message and message != 'None':
			items[message] = warning_hint(message)

	def priority(row):
		message, (kind, label, _) = row
		if any(phrase in message for phrase in ('simulated outage dispatch', 'critical service voltage', 'kVA rating in')):
			return 0
		if label == 'Coverage':
			return 1
		return 3 if kind == 'Note' else 2

	return dict(sorted(items.items(), key=priority))
