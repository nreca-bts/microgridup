"""Small, solver-free annotations for the existing Overview."""
import json
import math
import os
from pathlib import Path
import re
from urllib.parse import quote

RUN_FILE = Path('study_run.json')
VERSION = re.compile(r'v[0-9]+[.][0-9]+[.][0-9]+(?:[+](?:changes|rebuild))?')


def build_info():
	"""Expose only release metadata supplied when building the image."""
	def revision(name):
		value = os.getenv(name, '')
		return value if re.fullmatch(r'[0-9a-f]{40}', value) else None

	version = os.getenv('MGU_VERSION', '')
	if not VERSION.fullmatch(version):
		version = 'development'
	return dict(version=version, microgridup=revision('MGU_REV'), omf=revision('OMF_REV'))


def record_run(seconds):
	"""Use the original release even if a report is refreshed on a newer host."""
	RUN_FILE.write_text(json.dumps(dict(**build_info(), analysis_seconds=round(seconds, 1)), indent=2))


def saved_metadata(path):
	"""Older projects may lack solve status or the original build record."""
	try:
		data = json.loads(path.read_text())
	except (OSError, ValueError):
		return {}
	return data if isinstance(data, dict) else {}


def software_versions(run):
	"""Retain exact revisions for comparison, even if two builds display the same tag."""
	versions = {}
	version = run.get('version')
	if isinstance(version, str) and VERSION.fullmatch(version):
		versions['MicrogridUP'] = version
	for key, label in [('microgridup', 'MicrogridUP revision'), ('omf', 'OMF revision')]:
		revision = run.get(key)
		if isinstance(revision, str) and re.fullmatch(r'[0-9a-f]{40}', revision):
			versions[label] = revision
	return versions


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


def relative_gap(results, suffix=''):
	gap = results.get('relative_gap' + suffix)
	if type(gap) in (int, float) and math.isfinite(gap) and gap >= 0:
		return f'{gap:.2%}'


def solver_warnings(name, results, saved_status=None):
	"""Qualify the estimate for the case that stopped early, including a baseline-only stop."""
	warnings = []
	for suffix, case in (('', name), ('_bau', name + ' existing-system baseline')):
		status = results.get('status' + suffix, saved_status if not suffix else None)
		if status not in ('timed-out', 'suboptimal'):
			continue
		stop = results.get('termination_status' + suffix)
		limit = 'time limit' if status == 'timed-out' else 'solver limit'
		if status == 'suboptimal' and stop in ('ITERATION_LIMIT', 'NODE_LIMIT', 'OBJECTIVE_LIMIT', 'SOLUTION_LIMIT'):
			limit = stop.lower().replace('_', ' ')
		gap = relative_gap(results, suffix)
		detail = f' (relative gap {gap})' if gap else ''
		effect = 'Estimated savings may change.' if suffix else 'A lower-cost design may exist.'
		warnings.append(f'{case} reached the REopt {limit}. Using a feasible solution{detail}. {effect}')
	return warnings


def details(inputs, folders):
	"""Read saved data only, including for projects created before build IDs were captured."""
	rows = []
	run = saved_metadata(RUN_FILE)
	versions = software_versions(run)
	for label in ('MicrogridUP', 'OMF'):
		if revision := versions.get(label) or versions.get(label + ' revision', '')[:12]:
			rows.append((label, revision))
	if not versions:
		rows.append(('Build revisions', 'Not recorded'))
	if run.get('analysis_seconds') is not None:
		rows.append(('Analysis time', f"{run['analysis_seconds']} s"))
	files = [Path(str(inputs[k]).replace('\\', '/')).name
		for k in ('BASE_DSS', 'LOAD_CSV', 'OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV') if inputs.get(k)]
	rows.append(('Saved inputs', ', '.join(files)))
	settings = inputs.get('REOPT_INPUTS', {})
	for key, label in [('year', 'Load year'), ('analysisYears', 'Analysis years')]:
		if key in settings:
			rows.append((label, settings[key]))
	quick = settings.get('solverTolerance') == .15
	if quick:
		rows.append(('Solver mode', 'Quick solve (15% target)'))
	for name, folder in folders.items():
		path = Path(folder, 'results.json')
		if path.is_file():
			solve = saved_metadata(path)
			seconds = solve.get('solver_seconds')
			timing = f' ({seconds:.1f} s)' if isinstance(seconds, (int, float)) else ''
			status = str(solve.get('status') or 'Status not recorded')
			if quick and status == 'optimal':
				status = '15% target met'
				if gap := relative_gap(solve):
					status += f' · relative gap {gap}'
			rows.append((f'REopt · {name}', status + timing))
			if solve.get('status_bau') in ('timed-out', 'suboptimal'):
				rows.append((f'REopt · {name} baseline', solve['status_bau']))
	return rows


def warning_hint(message, directory=Path('.')):
	"""Link common messages to existing evidence. Keep unrecognized warnings visible."""
	if ' reached the REopt ' in message and 'limit.' in message:
		return 'Solver', 'Study details', '#study-details'
	if match := re.match(r'([^/\\]+) — Generator output falls below the selected ', message):
		folder = 'reopt_' + match[1]
		return 'Warning', 'Dispatch', f'{quote(folder)}/cleanMicrogridDesign.html#generator-dispatch'
	if message.startswith('Supporting critical loads across microgrids assumes'):
		return 'Note', 'Upgrade costs', '#upgrades'
	if message.startswith(('Skipping the central comparison', 'Skipping the economic comparison')):
		return 'Note', 'Inputs', 'view_inputs.html'
	if 'outage starts' in message or 'hourly survival' in message:
		return 'Warning', 'Coverage', '#coverage'
	if 'Oneline diagram' in message and (directory / 'circuit_oneline.html').is_file():
		return 'Warning', 'Oneline', 'circuit_oneline.html'
	if 'Oneline diagram' in message or 'loads use phases' in message or 'no coordinates' in message:
		return 'Warning', 'Map', 'circuit_map/geoJson_offline.html'
	if message.startswith('Pre-existing battery') or 'of existing storage' in message:
		return 'Warning', 'Equipment', '#island-results'
	if message.startswith(('Outages CSV:', 'Historical outage replay')):
		return 'Warning', 'Resilience', 'output_resilience.html'
	if 'hosting capacity snapshot' in message or message.startswith('Hosting capacity'):
		return 'Warning', 'Interconnection', 'hosting_capacity/traditionalGraphTable.html'
	if message.startswith(('Grid-connected OpenDSS power', 'Grid-connected dispatch')):
		chart = 'timeseries_gen.csv.plot.html'
		return ('Warning', 'Interconnection', chart) if (directory / chart).is_file() else ('Warning', '', '')
	if message.startswith('Grid-connected'):
		return 'Warning', 'Interconnection', 'timeseries_load.csv.plot.html'
	if message.startswith(('Control simulation', 'Control simulates', 'Islanded')) or any(phrase in message for phrase in (
		'simulated outage dispatch', 'critical service voltage', 'outage power readings',
		'missing its power monitor', 'kVA rating in', 'outside the fuel tables')):
		return 'Warning', 'Control', 'output_control.html'
	if 'logs.log' in message:
		return 'Warning', 'Files', 'logs.log'
	return 'Warning', 'Inputs', 'view_inputs.html'


def warnings_by_priority(text, directory=Path('.')):
	"""Keep actionable warnings above informational notes and suppress exact duplicates."""
	items = {}
	for message in text.splitlines():
		message = message.strip()
		if message and message != 'None':
			items[message] = warning_hint(message, directory)

	def priority(row):
		message, (kind, label, _) = row
		if any(phrase in message for phrase in ('simulated outage dispatch', 'critical service voltage', 'kVA rating in')):
			return 0
		if label == 'Coverage':
			return 1
		if label in ('Dispatch', 'Interconnection'):
			return 2
		return {'Warning': 3, 'Solver': 4, 'Note': 5}[kind]

	return dict(sorted(items.items(), key=priority))


def _hosting_explanation():
	"""Use only measured buses. Unavailable results tell us nothing about headroom."""
	try:
		data = json.loads(Path('hosting_capacity/allOutputData.json').read_text())
	except (OSError, ValueError):
		return
	rows = data.get('modelBasedHCResults') if isinstance(data, dict) else None
	if not isinstance(rows, list):
		return
	known = [r for r in rows if isinstance(r, dict) and type(r.get('max_kw')) in (int, float)
		and math.isfinite(r['max_kw']) and r['max_kw'] >= 0]
	zero = [r for r in known if r['max_kw'] == 0]
	if not zero:
		return
	thermal = sum(r.get('thermally_limited') is True for r in zero)
	voltage = sum(r.get('voltage_limited') is True for r in zero)
	text = f'The snapshot found no additional headroom at {len(zero)} of {len(known)} buses with results.'
	if thermal or voltage:
		text += f' Thermal limits were flagged at {thermal} and voltage limits at {voltage} of those buses.'
	return text + ' Check existing feeder violations before interpreting this as a limit on a proposed design.'


def _generation_explanation(inputs, name, metrics):
	technologies = [('Solar', 'solar', 'solarMax'), ('Wind', 'wind', 'windMax'),
		('Fossil Generation', 'fossil', 'dieselMax')]
	if any(metrics.get(f'New {label} (kW)') != 0 for label, _, _ in technologies):
		return
	settings = dict(inputs.get('REOPT_INPUTS', {}))
	overrides = inputs['MICROGRIDS'][name].get('parameter_overrides') or {}
	settings.update(overrides.get('reopt_inputs') or {})
	excluded = [label.lower() for label, flag, limit in technologies
		if settings.get(flag) is False or settings.get(limit) == 0]
	text = 'The design adds no solar, wind or fossil generation.'
	if excluded:
		text += f" Disabled or capped at zero in Inputs — {', '.join(excluded)}."
	existing = [metrics.get(f'Existing {label} (kW)') for label, _, _ in technologies]
	if all(isinstance(v, (float, int)) and math.isfinite(v) for v in existing) and sum(existing):
		text += f' Existing generation totals {sum(existing):,g} kW of nameplate capacity.'
	if metrics.get('New Battery Power (kW)', 0) > 0:
		text += f" The design adds {metrics['New Battery Power (kW)']:,g} kW of battery power."
	return text


def explain_results(inputs, summary, service, upgrades):
	"""Explain observable differences only. Never infer solver motives or add island NPVs."""
	notes = []
	hosting = _hosting_explanation()
	if hosting:
		notes.append(('Zero hosting capacity', hosting, 'Interconnection', 'hosting_capacity/traditionalGraphTable.html'))
	# Summary includes a final portfolio column. Only the preceding columns are island designs.
	for i, name in enumerate(summary['Microgrid Name'][:-1]):
		metrics = {key: values[i] for key, values in summary.items()}
		generation = _generation_explanation(inputs, name, metrics)
		if generation:
			notes.append((f'{name} generation', generation, 'Equipment', '#island-results'))
		npv = metrics.get('Net Present Value ($)')
		if npv is None or not math.isfinite(npv) or npv >= 0:
			continue
		text = f'The project falls ${-npv:,.0f} short of break-even in present dollars.'
		costs = [row[-1] for row in upgrades if row[0] == name]
		if costs and all(isinstance(c, (int, float)) and math.isfinite(c) for c in costs):
			added = math.fsum(costs)
			before = npv + added
			text += (f' Before ${added:,.0f} of design, controls and distribution upgrades, '
				f"the NPV was {'−' if before < 0 else ''}${abs(before):,.0f}.")
			notes.append((f'{name} negative NPV', text, 'Upgrade costs', '#upgrades'))
		else:
			notes.append((f'{name} negative NPV', text, 'Island results', '#island-results'))
	islands = service[:len(inputs['MICROGRIDS'])]
	known = [r for r in islands if r.get('count') is not None and r['count'] < 8760]
	if known:
		weakest = min(known, key=lambda r: r['count'])
		missed = 8760 - weakest['count']
		text = (f"{weakest['name']} missed its {weakest['target']}-hour target for {missed:,} starts. "
			'The sizing outage covers one window. Load, renewable output and available stored energy can differ at other starts.')
		if len(islands) > 1 and len(service) > len(islands):
			joint = service[len(islands)].get('count')
			if joint is not None and joint < weakest['count']:
				text += (f" Other islands missed {weakest['count'] - joint:,} additional starts "
					f"when {weakest['name']} met its target.")
		notes.append(('Outage timing', text, 'Coverage', '#coverage'))
	return notes
