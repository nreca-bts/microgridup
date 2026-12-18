"""Feeder dispatch should match the enabled equipment in the solved design."""
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest

import opendssdirect as dss
from omf.solvers.opendss import dssConvert

from microgridup_hosting_cap import _build_new_gen_ob_and_shape, _make_full_dss, get_microgrid_existing_generation_dict


class EditedDERTests(unittest.TestCase):
	def setUp(self):
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(tmp.name)
		Path('reopt_test').mkdir()
		Path('loads.csv').write_text('clinic\n' + '50\n' * 8760)
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n' + '.4\n' * 8760)

	def assemble(self, equipment, names, **solution):
		Path('circuit.dss').write_text('\n'.join([
			'clear', 'new circuit.test basekv=12.47 bus1=src',
			'new line.f bus1=src bus2=mg r1=.05 x1=.2',
			'new load.clinic bus1=mg kv=12.47 kw=50 pf=.95',
			*equipment, 'makebuslist', 'set voltagebases=[12.47]', 'calcvoltagebases',
		]) + '\n')
		Path('reopt_test/allOutputData.json').write_text(json.dumps(solution))
		mg = MappingProxyType({'loads': ['clinic'], 'gen_bus': 'mg', 'gen_obs_existing': names})
		ratings = get_microgrid_existing_generation_dict(mg)
		self.assertEqual(ratings['solar_kw_existing'], solution.get('sizePVExisting1', 0))
		self.assertEqual(ratings['battery_kw_existing'], solution.get('batteryKwExisting1', 0))
		self.assertEqual(ratings['battery_kwh_existing'], solution.get('batteryKwhExisting1', 0))
		data = MappingProxyType({'MICROGRIDS': {'test': mg}})
		added, retired = _build_new_gen_ob_and_shape(data, 'test', 'circuit.dss', logging.getLogger(__name__))
		_make_full_dss(mg, added, 'circuit.dss', 'result.dss', retired)
		dss.Text.Command(f'redirect "{Path("result.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		dss.Solution.Solve()
		self.assertTrue(dss.Solution.Converged())
		return dssConvert.dssToTree('result.dss')

	def power(self, name):
		self.assertGreater(dss.Circuit.SetActiveElement(name), 0)
		return -sum(dss.CktElement.Powers()[::2])

	def test_disabled_units_do_not_absorb_a_share_of_dispatch(self):
		self.assemble([
			'new generator.solar_a_existing bus1=mg kv=12.47 kw=10 pf=1',
			'new generator.solar_b_existing bus1=mg kv=12.47 kw=50 pf=1 enabled=no',
			'new generator.solar_c_existing bus1=mg kv=12.47 kw=15 pf=1 enabled=1',
		], ['solar_a_existing', 'solar_b_existing', 'solar_c_existing'], sizePV1=10, sizePVExisting1=10, powerPV1=[7] * 8760)
		self.assertAlmostEqual(self.power('generator.solar_a_existing'), 7, delta=.01)

	def test_edited_unassigned_pv_uses_final_nameplate_once(self):
		tree = self.assemble([
			'new generator.solar_a_existing bus1=mg kv=12.47 kw=10 pf=1',
			'new generator.solar_b_existing bus1=mg kv=12.47 kw=50 pf=1',
			'edit generator.solar_b_existing kw=20',
		], ['SOLAR_A_EXISTING'], sizePV1=10, sizePVExisting1=10, powerPV1=[7] * 8760)
		self.assertAlmostEqual(self.power('generator.solar_b_existing'), 8, delta=.01)
		self.assertAlmostEqual(self.power('generator.solar_a_existing'), 7, delta=.01)
		self.assertEqual(sum(ob.get('object') == 'loadshape.solar_b_existing_shape' for ob in tree), 1)

	def test_existing_daily_multipliers_are_replaced_with_hourly_dispatch(self):
		self.assemble([
			'new loadshape.solar_a_existing_shape npts=24 interval=1 useactual=no mult=[' + '.8,' * 23 + '.8]',
			'new generator.solar_a_existing bus1=mg kv=12.47 kw=10 pf=1 yearly=solar_a_existing_shape',
			'new loadshape.battery_a_existing_shape npts=24 interval=1 useactual=no mult=[' + '0,' * 23 + '0]',
			'new storage.battery_a_existing bus1=mg kv=12.47 kwrated=5 kwhrated=25 yearly=battery_a_existing_shape',
		], ['solar_a_existing', 'battery_a_existing'], sizePV1=10, sizePVExisting1=10,
			powerPV1=[7] + [0] * 23 + [3] + [0] * 8735, batteryKwExisting1=5, batteryKwhExisting1=25,
			powerBattery1=5, capacityBattery1=25, powerBatteryToLoad1=[4] + [0] * 8759)
		self.assertAlmostEqual(self.power('generator.solar_a_existing'), 7, delta=.01)
		self.assertAlmostEqual(self.power('storage.battery_a_existing'), 4, delta=.01)
		for _ in range(24):
			dss.Solution.Solve()
		self.assertAlmostEqual(self.power('generator.solar_a_existing'), 3, delta=.01)
		self.assertAlmostEqual(self.power('storage.battery_a_existing'), 0, delta=.01)

	def test_enable_and_partial_edits_preserve_battery_rating(self):
		self.assemble([
			'new storage.battery_a_existing bus1=mg kv=12.47 kwrated=5 kwhrated=25 enabled=no',
			'enable storage.battery_a_existing', 'edit storage.battery_a_existing kwhstored=20',
			'new storage.battery_b_existing bus1=mg kv=12.47 kwrated=15 kwhrated=75',
			'disable storage.battery_b_existing',
		], ['battery_a_existing', 'battery_b_existing'], batteryKwExisting1=5, batteryKwhExisting1=25,
			powerBattery1=5, capacityBattery1=25, powerBatteryToLoad1=[4] + [0] * 8759)
		self.assertAlmostEqual(self.power('storage.battery_a_existing'), 4, delta=.01)
