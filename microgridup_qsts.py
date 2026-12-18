"""Conversions shared by the grid-connected and islanded OpenDSS studies."""
import math
from pathlib import Path

import numpy as np
import pandas as pd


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


def clear_optional_monitors(prefix):
	"""OMF skips any group without enabled monitors, including loads and sources."""
	for group in ('gen', 'control', 'load', 'source', 'source_and_gen'):
		csv = Path(f'{prefix}_{group}.csv')
		csv.unlink(missing_ok=True)
		csv.with_suffix('.csv.plot.html').unlink(missing_ok=True)
	for metric in ('battery_cycles', 'fossil_loading', 'fuel_consumption'):
		Path(f'{prefix}_source_and_gen.csv_{metric}.plot.html').unlink(missing_ok=True)


def _load_voltages(loads, tree):
	"""Keep OMF's measured phase channels and add actual line-to-line load voltages."""
	settings = {}
	for row in tree:
		obj = row.get('object', '').lower()
		if not obj.startswith('load.'):
			continue
		name = 'monload-' + obj[5:]
		if row.get('!CMD', 'new') == 'new':
			settings[name] = row.copy()
		elif row['!CMD'] == 'edit' and name in settings:
			settings[name].update(row)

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
		nodes = load.get('bus1', '').split('.')[1:] or ['1', '2', '3']
		phases = int(load.get('phases', 3))
		line_to_line = load.get('conn', '').lower() in ('delta', 'd', 'll') or (
			phases == 1 and len(nodes) == 2 and all(n in ('1', '2', '3') for n in nodes))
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


def normalize_monitors(prefix, tree):
	"""Recover terminal voltage pu and signed source output kW from OMF's raw phasors."""
	load_file = Path(f'{prefix}_load.csv')
	if load_file.exists():
		loads = pd.read_csv(load_file)
		_load_voltages(loads, tree)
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
