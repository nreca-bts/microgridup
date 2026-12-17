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
	"""OMF only exports the generator and control groups when they have monitors."""
	for group in ('gen', 'control'):
		csv = Path(f'{prefix}_{group}.csv')
		csv.unlink(missing_ok=True)
		csv.with_suffix('.csv.plot.html').unlink(missing_ok=True)


def normalize_monitors(prefix, tree):
	"""Recover phase-voltage pu and signed source output kW from OMF's raw phasors."""
	load_file = Path(f'{prefix}_load.csv')
	if load_file.exists():
		loads = pd.read_csv(load_file)
		# Monitors measure phase-to-ground volts. Multiphase DSS loads are
		# rated line-to-line. Single-phase wye loads are already phase-neutral.
		bases = {}
		samples = {row['Name'].lower(): row for row in loads.drop_duplicates('Name').to_dict('records')}
		for ob in tree:
			if ob.get('object', '').startswith('load.'):
				kv = float(ob.get('kv', 1))
				name = 'monload-' + ob['object'][5:].lower()
				nodes = ob.get('bus1', '').split('.')[1:]
				if int(ob.get('phases', 3)) > 1:
					kv /= math.sqrt(3)
				elif (ob.get('conn', '').lower() in ('delta', 'd', 'll')
						or (len(nodes) == 2 and all(n in ('1', '2', '3') for n in nodes))):
					# A line-to-line load can span two phases (120 degrees)
					# or opposite legs of a split-phase service (180 degrees).
					sample = samples.get(name, {})
					angles = [sample[f'VAngle{n}'] for n in (1, 2, 3)
						if sample.get(f'V{n}', 0) > 0 and f'VAngle{n}' in sample]
					split = len(angles) == 2 and abs(math.remainder(angles[0] - angles[1], 360)) > 150
					kv /= 2 if split else math.sqrt(3)
				bases[name] = 1000 * kv
		base_volts = loads['Name'].str.lower().map(bases)
		for n in (1, 2, 3):
			if f'V{n}' in loads:
				loads[f'V{n}(PU)'] = loads[f'V{n}'] / base_volts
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
