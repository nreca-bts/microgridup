"""Read two finished studies without changing the working directory or starting a solver."""
import csv
import filecmp
import json
import math
from pathlib import Path

import microgridup
from microgridup_resilience import hourly_survival
from microgridup_study import warnings_by_priority


# Only additive measures can be totaled across islands. A shared-meter NPV
# cannot be inferred by summing separate electric bills.
COSTS = ('CapEx ($)', 'CapEx after Tax Incentives ($)', 'O+M Costs (Yr 1 $ before tax)')
EQUIPMENT = ('New Fossil Generation (kW)', 'New Solar (kW)', 'New Wind (kW)',
	'New Battery Power (kW)', 'New Battery Energy Storage (kWh)')


def _number(value):
	number = float(value)
	if not math.isfinite(number):
		raise ValueError('Invalid saved number.')
	return number


def _study(directory, inputs):
	islands = inputs['MICROGRIDS']
	if not isinstance(islands, dict) or not islands or any(not name or Path(name).name != name for name in islands):
		raise ValueError('Invalid microgrid list.')
	meters = {load.casefold() for island in islands.values() for load in island['loads']}
	critical = meters.intersection(load.casefold() for load in inputs['CRITICAL_LOADS'])
	reports, durations, fuel = [], [], []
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
		if covered is not None:
			try:
				profile = hourly_survival(folder)
			except (OSError, TypeError, ValueError, OverflowError):
				profile = None
			covered = None if profile is None else [ok and hours >= duration for ok, hours in zip(covered, profile)]

	def total(field):
		if any(not row.get(field) for row in reports):
			return None
		return math.fsum(_number(row[field]) for row in reports)

	values = {field: total(field) for field in COSTS + EQUIPMENT}
	values['Net present value ($)'] = total('Net Present Value ($)') if len(reports) == 1 else None
	values.update({'Islands': len(islands), 'Assigned loads': len(meters), 'Assigned critical loads': len(critical),
		'Total fuel allowance (gal)': sum(fuel) if None not in fuel else None,
		'Starts meeting target (of 8,760)': sum(covered) if covered is not None else None})
	warnings = directory / 'user_warnings.txt'
	messages = warnings_by_priority(warnings.read_text()) if warnings.is_file() else {}
	electrical = [text for text, (_, label, _) in messages.items() if label in ('Interconnection', 'Control')
		or text.startswith('Grid-connected') or 'Oneline diagram' in text]
	settings = inputs['REOPT_INPUTS']
	checks = {'assigned meters': meters, 'critical loads': critical, 'target hours': tuple(durations) if len(set(durations)) > 1 else durations[0],
		'load year': settings.get('year'), 'total fuel allowance': values['Total fuel allowance (gal)'],
		'fuel per island': tuple(fuel), 'electrical simulation hours': inputs.get('QSTS_STEPS'),
		'economic or sizing inputs': {k: v for k, v in settings.items() if k not in ('year', 'outageDuration', 'fuelAvailable')},
		'relay prices': (inputs.get('singlePhaseRelayCost'), inputs.get('threePhaseRelayCost')),
		'island overrides': {json.dumps(island.get('parameter_overrides'), sort_keys=True) for island in islands.values()}}
	return dict(name=directory.name, values=values, checks=checks, electrical=electrical,
		target=', '.join(map(str, sorted(set(durations)))), fuel=', '.join(_display(v) for v in sorted(set(fuel), key=str)))


def _display(value, signed=False):
	if value is None:
		return '—'
	# Keep small but nonzero equipment ratings visible, as in Overview.
	text = f'{value:,.4f}'.rstrip('0').rstrip('.')
	return '+' + text if signed and value > 0 else text


def compare(directories, inputs):
	left, right = studies = [_study(folder, data) for folder, data in zip(directories, inputs)]
	different = [label for label, value in left['checks'].items() if value != right['checks'][label]]
	for label, file in [('load profiles', 'loads.csv'), ('circuit files', 'circuit.dss')]:
		paths = [folder / file for folder in directories]
		if not all(path.is_file() for path in paths) or not filecmp.cmp(*paths, shallow=False):
			different.append(label)
	rows = []
	for key in ('Islands', 'Assigned loads', 'Assigned critical loads', 'Total fuel allowance (gal)', 'Fuel per island (gal)', 'Outage target (h)',
			'Starts meeting target (of 8,760)', *COSTS, 'Net present value ($)', *EQUIPMENT):
		if key in ('Outage target (h)', 'Fuel per island (gal)'):
			metric = 'target' if key == 'Outage target (h)' else 'fuel'
			rows.append((key, left[metric], right[metric], '—'))
			continue
		a, b = left['values'][key], right['values'][key]
		delta = round(b - a, 4) if a is not None and b is not None else None
		rows.append((key, _display(a), _display(b), _display(delta, signed=True)))
	return dict(studies=studies, rows=rows, different=different)
