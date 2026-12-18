"""Check the bundled Mackelroy feeder against its meter data in OpenDSS."""
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest

import opendssdirect as dss
import pandas as pd

from microgridup_hosting_cap import _make_full_dss


FIXTURES = Path(__file__).resolve().parent / 'testfiles'


class MackelroyVoltageTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(temp.name)
		dss.Basic.DataPath(temp.name)
		# This sample circuit exports data when redirected. Keep it off the source tree.
		Path('base.dss').write_bytes((FIXTURES / 'mackelroy.dss').read_bytes())

	def test_bus_bases_follow_source_and_transformer_ratings(self):
		dss.Text.Command(f'redirect "{Path("base.dss").resolve()}"')
		for bus, kv in [('eq_source_bus', 69), ('bus_xfmr', 13.8), ('bus1001', 13.8),
		                ('t_bus1006_l', 0.208), ('t_bus1011_l', 0.208), ('t_bus1003_l', 0.208)]:
			with self.subTest(bus=bus):
				self.assertGreaterEqual(dss.Circuit.SetActiveBus(bus), 0)
				self.assertAlmostEqual(dss.Bus.kVBase() * math.sqrt(3), kv, places=5)

	def test_first_day_loads_match_meter_profiles(self):
		meters = pd.read_csv(FIXTURES / 'mackelroy.csv', nrows=24).set_index('hour')
		meters.to_csv('loads.csv')
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')
		_make_full_dss(MappingProxyType({'gen_obs_existing': []}), [], 'base.dss', 'profile.dss')
		dss.Text.Command(f'redirect "{Path("profile.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		self.assertEqual(meters.shape, (24, 194))
		self.assertEqual(set(dss.Loads.AllNames()), set(meters.columns))
		for hour, row in meters.iterrows():
			dss.Solution.Solve()
			self.assertTrue(dss.Solution.Converged())
			total = 0.0
			for name, expected in row.items():
				dss.Loads.Name(name)
				actual = sum(dss.CktElement.Powers()[::2])
				self.assertAlmostEqual(actual, expected, delta=0.01, msg=f'{name}, hour {hour}')
				total += actual
			self.assertAlmostEqual(total, row.sum(), delta=0.1, msg=f'hour {hour}')
			# This baseline has no DER. Grid kW should cover demand and circuit losses.
			grid_kw = -dss.Circuit.TotalPower()[0]
			loss_kw = dss.Circuit.Losses()[0] / 1000
			self.assertAlmostEqual(grid_kw, total + loss_kw, delta=0.1, msg=f'hour {hour}')
