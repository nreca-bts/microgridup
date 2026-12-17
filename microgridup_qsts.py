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


def normalize_monitors(prefix, tree):
	"""Recover phase-voltage pu and signed source output kW from OMF's raw phasors."""
	load_file = Path(f'{prefix}_load.csv')
	if load_file.exists():
		loads = pd.read_csv(load_file)
		# Monitors measure phase-to-ground volts. Multiphase DSS loads are
		# rated line-to-line. Single-phase wye loads are already phase-neutral.
		bases = {}
		for ob in tree:
			if ob.get('object', '').startswith('load.'):
				kv = float(ob.get('kv', 1))
				if int(ob.get('phases', 3)) > 1 or ob.get('conn', '').lower() in ('delta', 'd', 'll'):
					kv /= math.sqrt(3)
				bases['monload-' + ob['object'][5:].lower()] = 1000 * kv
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
