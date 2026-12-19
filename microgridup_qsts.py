"""Conversions shared by the grid-connected and islanded OpenDSS studies."""
import math
import re
from contextlib import contextmanager
from uuid import uuid4
from pathlib import Path

import numpy as np
import pandas as pd


def fixed_reactive_load(load):
	"""DSS models 6 and 7 use rated kvar or a fixed shunt, ignoring Qmult."""
	model = next((load[k] for k in reversed(load) if k and 'model'.startswith(k)), '1')
	try:
		return float(str(model).strip("'\"")) in (6, 7)
	except ValueError:
		return False


def load_kvar_profile(load, kw_series):
	"""Apply the DSS load's power factor to an hourly actual-kW profile."""
	# With UseActual=yes and no Qmult, OpenDSS assigns zero reactive power
	# even when the original load specifies nonzero kvar or a power factor.
	if 'kvar' in load:
		kw = float(load.get('kw', 0))
		if kw == 0:
			return None
		ratio = float(load['kvar']) / kw
	elif 'pf' in load:
		pf = float(load['pf'])
		if not 0 < abs(pf) <= 1:
			raise ValueError(f"Invalid power factor for {load['object']}: {pf}")
		ratio = math.copysign(math.tan(math.acos(abs(pf))), pf)
	else:
		return None
	if ratio == 0:
		return None
	return '[' + ','.join(str(float(kw) * ratio) for kw in kw_series) + ']'


def complete_hours(hours, steps, offset=0):
	"""Hourly OpenDSS solves advance the clock once before the first sample."""
	return np.array_equal(hours, np.arange(offset + 1, offset + steps + 1))


@contextmanager
def monitor_convergence(steps, study, logger, actions=None):
	"""Check all earlier solves. OMF already checks the last one."""
	from microgridup import _warn_user

	schedule = dict(actions or {})
	if steps <= 1:
		yield schedule
		return
	# Mode 5 records solution status in the same run as the power monitors.
	# Actions execute before each solve, so export at the last step to read
	# the first N-1 hours without inserting an extra solve or moving a switch.
	name = 'mgu_solution_' + uuid4().hex
	schedule[1] = f'new monitor.{name} element=vsource.source terminal=1 mode=5\n' + schedule.get(1, '')
	schedule[steps] = f'export monitors {name}\n' + schedule.get(steps, '')
	folder = Path.cwd()
	try:
		yield schedule
		try:
			export, = folder.glob(f'*{name}*.csv')
			samples = pd.read_csv(export, usecols=['hour', 'Converged'])
			# The outage warm-up can start in December and continue beyond 8760.
			initial = re.search(r'(?im)^\s*set\s+hour\s*=\s*(\d+)\b', schedule[1])
			offset = int(initial[1]) if initial else 0
			if (not complete_hours(samples.hour, steps - 1, offset)
					or not samples.Converged.isin([0, 1]).all()):
				raise ValueError('Incomplete OpenDSS solution monitor.')
		except (ValueError, OSError):
			_warn_user(f'{study} power flow could not verify convergence before the last step.', logger)
			return
		failed = samples.loc[samples.Converged == 0, 'hour']
		if len(failed):
			hours = ', '.join(str(h) for h in failed.iloc[:8])
			if len(failed) > 8:
				hours += f' and {len(failed) - 8} more'
			_warn_user(f'{study} power flow did not converge in {len(failed)} of {steps} steps. '
				f'Check the results at OpenDSS hours {hours}. Voltage and power at those times are unreliable.', logger)
	finally:
		for export in folder.glob(f'*{name}*.csv'):
			export.unlink(missing_ok=True)


def clear_optional_monitors(prefix):
	"""OMF skips any group without enabled monitors, including loads and sources."""
	for group in ('gen', 'control', 'load', 'source', 'source_and_gen'):
		csv = Path(f'{prefix}_{group}.csv')
		csv.unlink(missing_ok=True)
		csv.with_suffix('.csv.plot.html').unlink(missing_ok=True)
	for metric in ('battery_cycles', 'fossil_loading', 'fuel_consumption'):
		Path(f'{prefix}_source_and_gen.csv_{metric}.plot.html').unlink(missing_ok=True)


def device_phases(device):
	"""DSS accepts Phases abbreviations down to p on loads and generators."""
	for key in reversed(device):
		if key and 'phases'.startswith(key):
			return round(float(str(device[key]).strip("'\"")))
	return 3


def device_delta(device):
	"""Use the last Conn setting, including aliases such as co=ll."""
	for key in reversed(device):
		if key and 'conn'.startswith(key):
			return str(device[key]).strip("'\"").lower().startswith(('d', 'll'))
	return False


def apply_load_edit(load, edit):
	"""Keep the order of phase, connection, model and status settings across DSS edits."""
	for key, value in edit.items():
		if key in ('!CMD', 'object'):
			continue
		# If phases=3 is followed by ph=2 then phases=1, a plain
		# dict.update leaves the last phases setting before ph=2.
		if key and ('phases'.startswith(key) or 'conn'.startswith(key) or 'model'.startswith(key)
				or 'status'.startswith(key) or 'bus1'.startswith(key)):
			load.pop(key, None)
		load[key] = value


def terminal_nodes(device):
	bus = next((device[key] for key in reversed(device) if key and 'bus1'.startswith(key)), '')
	nodes = bus.strip("'\"").split('.')[1:]
	phases = device_phases(device)
	# OpenDSS fills omitted phases by position. Any extra return
	# conductor defaults to ground, not the next phase. In particular,
	# a two-phase delta at b.1.2 has branches 1-2 and 2-0, not 2-3.
	nodes = nodes[:min(3, phases + 1)]
	nodes.extend(str(n + 1) for n in range(len(nodes), phases))
	if phases < 3 and len(nodes) == phases:
		nodes.append('0')
	return nodes


def _load_voltages(loads, tree):
	"""Keep OMF's measured phase channels and add actual line-to-line load voltages."""
	settings = {}
	for row in tree:
		obj = row.get('object', '').lower()
		if not obj.startswith('load.'):
			continue
		name = 'monload-' + obj[5:]
		cmd = row.get('!CMD', 'new')
		if cmd == 'new':
			settings[name] = {}
		if cmd in ('enable', 'disable') and name in settings:
			settings[name]['enabled'] = 'yes' if cmd == 'enable' else 'no'
		if cmd in ('new', 'edit') and name in settings:
			for key, value in row.items():
				if key and 'enabled'.startswith(key):
					settings[name]['enabled'] = value
				elif key == 'like':
					# LIKE copies the terminal configuration, not the bus.
					source = settings.get('monload-' + value.strip("'\"").lower())
					if source:
						apply_load_edit(settings[name], {'phases': device_phases(source),
							'conn': 'delta' if device_delta(source) else 'wye'})
				else:
					apply_load_edit(settings[name], {key: value})

	# OMF uses the compiled circuit, including edits and DSS defaults.
	# Recover phase bases from the input only for older raw monitors.
	raw = [n for n in (1, 2, 3) if f'V{n}' in loads and f'V{n}(PU)' not in loads]
	phase_bases, pair_bases = {}, {}
	for sample in loads.drop_duplicates('Name').to_dict('records'):
		name = sample['Name'].lower()
		load = settings.get(name)
		if not load:
			continue
		kv = float(sample.get('kv', load.get('kv', 0)))
		if not math.isfinite(kv) or kv <= 0:
			continue
		nodes = terminal_nodes(load)
		phases = device_phases(load)
		line_to_line = (phases > 1 and device_delta(load)) or (
			phases == 1 and all(n in ('1', '2', '3') for n in nodes))
		if line_to_line:
			# Delta branches join adjacent conductors in terminal order.
			# A two-phase delta has two branches, not the closing third one.
			for a, b in zip(nodes[:phases], nodes[1:] + nodes[:1]):
				if a != b and a in ('1', '2', '3') and b in ('1', '2', '3'):
					pair_bases.setdefault(tuple(sorted((a, b))), {})[name] = 1000 * kv
		if raw:
			if phases > 1:
				kv /= math.sqrt(3)
			elif line_to_line:
				angles = [sample[f'VAngle{n}'] for n in (1, 2, 3)
					if sample.get(f'V{n}', 0) > 0 and f'VAngle{n}' in sample]
				split = len(angles) == 2 and abs(math.remainder(angles[0] - angles[1], 360)) > 150
				kv /= 2 if split else math.sqrt(3)
			phase_bases[name] = 1000 * kv

	names = loads['Name'].str.lower()
	if raw:
		bases = names.map(phase_bases)
		for n in raw:
			loads[f'V{n}(PU)'] = loads[f'V{n}'] / bases
	for (a, b), ratings in pair_bases.items():
		if not all(f'V{n}' in loads and f'VAngle{n}' in loads for n in (a, b)):
			continue
		rows = names.isin(ratings)
		va, vb = (loads.loc[rows, f'V{n}'] * np.exp(1j * np.deg2rad(loads.loc[rows, f'VAngle{n}']))
			for n in (a, b))
		loads.loc[rows, f'V{a}-{b}(PU)'] = (va - vb).abs() / names[rows].map(ratings)

	# A monitor can be missing entirely, or one connected phase can be
	# blank in every sample. A grounded neutral needs no channel.
	expected = {name: {f'V{n}(PU)' for n in terminal_nodes(load) if n != '0'}
		for name, load in settings.items()
		if load.get('enabled', 'yes').strip("'\"").lower().startswith(('y', 't'))}
	for (a, b), ratings in pair_bases.items():
		for name in ratings:
			if name in expected:
				expected[name].add(f'V{a}-{b}(PU)')
	return expected


def normalize_monitors(prefix, tree):
	"""Recover terminal voltage pu and signed source output kW from OMF's raw phasors."""
	expected = {}
	load_file = Path(f'{prefix}_load.csv')
	if load_file.exists():
		loads = pd.read_csv(load_file)
		expected = _load_voltages(loads, tree)
		loads.to_csv(load_file, index=False)
	source_file = Path(f'{prefix}_source.csv')
	if source_file.exists():
		sources = pd.read_csv(source_file)
		for n in (1, 2, 3):
			if f'V{n}' not in sources:
				continue
			# DSS current is positive into the element. Positive reported
			# power means the source supplies the feeder, negative absorbs.
			angle = np.deg2rad(sources[f'VAngle{n}'] - sources[f'IAngle{n}'])
			sources[f'P{n}(kW)'] = -sources[f'V{n}'] * sources[f'I{n}'] * np.cos(angle) / 1000
		sources.to_csv(source_file, index=False)
	return expected
