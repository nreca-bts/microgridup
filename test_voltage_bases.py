"""Line-to-line load monitors on three-phase and split-phase supplies."""
import math
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from microgridup_qsts import normalize_monitors


class VoltageBaseTests(unittest.TestCase):
	def test_line_to_line_loads_use_phase_voltage_on_each_service(self):
		tree = [
			{'object': 'load.hp', 'phases': '1', 'conn': 'delta', 'kv': '0.24', 'bus1': 'split.1.2'},
			{'object': 'load.ac', 'phases': '1', 'conn': 'delta', 'kv': '4.16', 'bus1': 'feeder.2.3'},
			{'object': 'load.lt', 'phases': '1', 'conn': 'wye', 'kv': '0.12', 'bus1': 'split.1.0'},
		]
		with tempfile.TemporaryDirectory() as folder:
			prefix = Path(folder) / 'run'
			file = Path(f'{prefix}_load.csv')
			v = 4160 / math.sqrt(3)
			pd.DataFrame({
				'Name': ['monload-hp', 'monload-hp', 'monload-ac', 'monload-lt'],
				'V1': [120, 114, None, 120], 'V2': [120, 120, v, 0], 'V3': [None, None, v, None],
				'VAngle1': [179, 179, None, 0], 'VAngle2': [-1, -1, -120, 0],
				'VAngle3': [None, None, 120, None]
			}).to_csv(file, index=False)
			normalize_monitors(prefix, tree)
			out = pd.read_csv(file)
			self.assertAlmostEqual(out.loc[0, 'V1(PU)'], 1)
			self.assertAlmostEqual(out.loc[1, 'V1(PU)'], .95)
			self.assertAlmostEqual(out.loc[2, 'V3(PU)'], 1)
			self.assertAlmostEqual(out.loc[3, 'V1(PU)'], 1)
