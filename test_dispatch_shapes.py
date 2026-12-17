"""Ensure fleet dispatch reaches OpenDSS once across existing and new equipment."""
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest

import numpy as np
import opendssdirect as dss
import pandas as pd
from omf.solvers.opendss import dssConvert

from microgridup_control import apply_manual_balance_to_tree, compute_manual_balance
from microgridup_hosting_cap import _build_new_gen_ob_and_shape, _make_full_dss


def hourly(*values):
	return list(values) + [0] * (8760 - len(values))


class DispatchShapeTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(temp.name)
		Path('reopt_test').mkdir()
		self.batteries = {'battery_a_existing': 5, 'battery_b_existing': 15}
		self.output = {
			'batteryKwExisting1': 20, 'batteryKwhExisting1': 100,
			'powerBattery1': 0.38, 'capacityBattery1': 0.5,
			'powerBatteryToLoad1': hourly(0.378, 0), 'powerGridToBattery1': hourly(0, 0.25),
		}

	def build(self, generators=None):
		generators = generators or {}
		objects = [
			f'new object=storage.{name} bus1=mg phases=3 kv=4.16 kwrated={kw} kwhrated={5*kw} '
			f'kwhstored={4*kw} dispmode=follow %idlingkw=0' for name, kw in self.batteries.items()
		]
		objects.extend(f'new object=generator.{name} bus1=mg phases=3 kv=4.16 kw={kw} pf=1'
			for name, kw in generators.items())
		Path('base.dss').write_text('\n'.join([
			'clear', 'new object=circuit.test basekv=4.16 phases=3 bus1=mg pu=1',
			'new object=load.demand bus1=mg.1.2.3 phases=3 kv=4.16 kw=100 pf=1',
			*objects, 'makebuslist', 'set voltagebases=[4.16]', 'calcvoltagebases',
		]) + '\n')
		Path('reopt_test/allOutputData.json').write_text(json.dumps(self.output))
		self.mg = MappingProxyType({
			'loads': ['demand'], 'gen_bus': 'mg', 'gen_obs_existing': [*self.batteries, *generators],
		})
		data = MappingProxyType({'MICROGRIDS': {'test': self.mg}})
		self.added, self.retired = _build_new_gen_ob_and_shape(data, 'test', 'base.dss', logging.getLogger(__name__))
		return pd.read_csv('generation.csv')

	def assemble(self):
		Path('loads.csv').write_text('demand\n' + '100\n' * 8760)
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')
		_make_full_dss(self.mg, self.added, 'base.dss', 'result.dss', self.retired)
		return dssConvert.dssToTree('result.dss')

	def test_small_economic_size_uses_the_actual_fleet_nameplate(self):
		shapes = self.build()
		self.assertEqual(self.added, [])
		for name in self.batteries:
			np.testing.assert_allclose(shapes[name][:2], [0.378 / 20, -0.25 / 20])
		kw = sum(shapes[name] * rated for name, rated in self.batteries.items())
		np.testing.assert_allclose(kw, hourly(0.378, -0.25))

	def test_energy_expansion_allocates_by_kwh_and_delivers_requested_kw(self):
		self.output.update(powerBattery1=10, capacityBattery1=150,
			powerBatteryToLoad1=hourly(9), powerGridToBattery1=hourly(0, 6))
		shapes = self.build()
		self.assertEqual(float(self.added[0]['kwrated']), 20)
		self.assertEqual(float(self.added[0]['kwhrated']), 50)
		existing_kw = sum(shapes[name] * rated for name, rated in self.batteries.items())
		np.testing.assert_allclose(existing_kw, hourly(6, -4))
		np.testing.assert_allclose(shapes.battery_mg * 20, hourly(3, -2))
		self.assemble()
		dss.Text.Command(f'redirect "{Path("result.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		for expected in (9, -6):
			dss.Solution.Solve()
			self.assertTrue(dss.Solution.Converged())
			actual = 0
			for name in [*self.batteries, 'battery_mg']:
				self.assertGreater(dss.Circuit.SetActiveElement('storage.' + name), 0)
				actual -= sum(dss.CktElement.Powers()[::2])
			self.assertAlmostEqual(actual, expected, delta=0.01)

	def test_power_upgrade_disables_prior_storage(self):
		self.output.update(powerBattery1=30, capacityBattery1=150,
			powerBatteryToLoad1=hourly(25), powerGridToBattery1=hourly(0, 10))
		shapes = self.build()
		self.assertEqual(float(self.added[0]['kwrated']), 30)
		np.testing.assert_allclose(shapes.battery_mg * 30, hourly(25, -10))
		for name in self.batteries:
			self.assertFalse(shapes[name].any())
		storage = [ob['object'] for ob in self.assemble() if ob.get('object', '').startswith('storage.')]
		self.assertEqual(storage, ['storage.battery_mg'])

	def test_unused_storage_needs_no_dispatch_arrays(self):
		self.output = {'powerBattery1': 0, 'capacityBattery1': 0}
		shapes = self.build()
		self.assertEqual(list(shapes), list(self.batteries))
		self.assertFalse(shapes.to_numpy().any())
		self.assertFalse(any(ob.get('object', '').startswith('storage.') for ob in self.assemble()))

	def test_standby_storage_with_zero_grid_dispatch_can_supply_an_outage(self):
		self.output.update(powerBattery1=20, capacityBattery1=100,
			powerBatteryToLoad1=hourly(), powerGridToBattery1=hourly())
		self.assertFalse(self.build().to_numpy().any())
		tree = self.assemble()
		logger = logging.getLogger(__name__)
		result = compute_manual_balance(1, 2, self.mg, tree, logger)
		self.assertEqual((result['batt_kw'], result['batt_kwh']), (20, 100))
		dssConvert.treeToDss(apply_manual_balance_to_tree(result, tree, logger), 'control.dss')
		dss.Text.Command(f'redirect "{Path("control.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		for expected in (0, 20, 0):
			dss.Solution.Solve()
			self.assertTrue(dss.Solution.Converged())
			actual = 0
			for name in self.batteries:
				self.assertGreater(dss.Circuit.SetActiveElement('storage.' + name), 0)
				actual -= sum(dss.CktElement.Powers()[::2])
			self.assertAlmostEqual(actual, expected, delta=0.01)

	def test_rounding_cannot_command_more_than_rated_power(self):
		self.output.update(powerBattery1=20, capacityBattery1=100,
			powerBatteryToLoad1=hourly(20.004), powerGridToBattery1=hourly(0, 20.004))
		with self.assertLogs(__name__, level='WARNING') as messages:
			shapes = self.build()
		self.assertIn('20.0040 kW', messages.output[0])
		for name in self.batteries:
			np.testing.assert_allclose(shapes[name], hourly(1, -1))

	def test_generation_excludes_curtailment_and_charges_storage_once(self):
		# OMF's PV and Wind totals include curtailment. Its Diesel total does not.
		self.output.update(
			sizePV1=100, sizePVExisting1=50, powerPV1=hourly(100), powerPVCurtailed1=hourly(25),
			sizeWind1=10, windExisting1=40, powerWind1=hourly(10), powerWindCurtailed1=hourly(2),
			sizeDiesel1=40, sizeDieselExisting1=10, powerDiesel1=hourly(32),
			powerBattery1=20, capacityBattery1=100, powerBatteryToLoad1=hourly(),
			powerGridToBattery1=hourly(1), powerPVToBattery1=hourly(5),
			powerWindToBattery1=hourly(2), powerDieselToBattery1=hourly(4),
		)
		shapes = self.build({'solar_a_existing': 20, 'solar_b_existing': 30,
			'wind_a_existing': 40, 'fossil_a_existing': 10})
		for name, expected in {
			'solar_a_existing': 15, 'solar_b_existing': 22.5, 'solar_mg': 37.5,
			'wind_a_existing': 8, 'fossil_a_existing': 8, 'fossil_mg': 24,
		}.items():
			np.testing.assert_allclose(shapes[name], hourly(expected))
		kw = sum(shapes[name] * rated for name, rated in self.batteries.items())
		np.testing.assert_allclose(kw, hourly(-12))

	def test_incomplete_hourly_series_reports_the_source_field(self):
		self.output['powerGridToBattery1'] = [1, 2]
		with self.assertRaisesRegex(ValueError, 'powerGridToBattery1'):
			self.build()
