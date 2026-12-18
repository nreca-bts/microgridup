"""Feeder dispatch should match the enabled equipment in the solved design."""
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest
from unittest.mock import patch

import opendssdirect as dss
from omf.solvers.opendss import dssConvert

from microgridup_hosting_cap import (
	_build_new_gen_ob_and_shape, _make_full_dss, gen_powerflow_results, get_microgrid_existing_generation_dict,
)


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

	def test_abbreviated_disable_does_not_give_missing_assets_sizing_credit(self):
		self.assemble([
			'new generator.solar_a_existing bus1=mg kv=12.47 kw=10 pf=1 enabled=no',
			'edit generator.solar_a_existing en=yes',
			'new generator.solar_b_existing bus1=mg kv=12.47 kw=50 pf=1 e=no',
			'new storage.battery_a_existing bus1=mg kv=12.47 kwrated=40 kwhrated=200',
			'edit storage.battery_a_existing en=no',
		], ['solar_a_existing', 'solar_b_existing', 'battery_a_existing'],
			sizePV1=10, sizePVExisting1=10, powerPV1=[7] * 8760)
		self.assertAlmostEqual(self.power('generator.solar_a_existing'), 7, delta=.01)
		for unit in ('generator.solar_b_existing', 'storage.battery_a_existing'):
			self.assertGreater(dss.Circuit.SetActiveElement(unit), 0)
			self.assertFalse(dss.CktElement.Enabled())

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

	def test_new_der_dispatch_does_not_depend_on_unused_shape_names(self):
		tree = self.assemble([
			'new loadshape.solar_mg_shape npts=2 interval=1 mult=[.1,.2]',
			'new loadshape.battery_mg_shape npts=2 interval=1 mult=[0,0]',
		], [], sizePV1=20, powerPV1=[7, 4] + [0] * 8758,
			powerBattery1=8, capacityBattery1=50, powerBatteryToLoad1=[5, 2] + [0] * 8758)
		for solar, storage in [(7, 5), (4, 2)]:
			self.assertAlmostEqual(self.power('generator.solar_mg'), solar, delta=.01)
			self.assertAlmostEqual(self.power('storage.battery_mg'), storage, delta=.01)
			dss.Solution.Solve()
		shapes = [ob['object'] for ob in tree if ob.get('object', '').startswith('loadshape.')]
		self.assertEqual(len(set(shapes)), len(shapes))
		dss.LoadShape.Name('solar_mg_shape')
		self.assertEqual(dss.LoadShape.PMult(), [.1, .2])

	def test_unassigned_pv_keeps_its_explicit_shared_profile(self):
		self.assemble([
			'new loadshape.solar_a_existing_shape npts=2 interval=1 mult=[.2,.3]',
			'new generator.solar_a_existing bus1=mg kv=12.47 kw=10 pf=1 yearly=solar_a_existing_shape',
			'new generator.solar_b_existing bus1=mg kv=12.47 kw=50 pf=1 yearly=solar_a_existing_shape',
		], ['solar_a_existing'], sizePV1=10, sizePVExisting1=10, powerPV1=[7] * 8760)
		for expected in (10, 15):
			self.assertAlmostEqual(self.power('generator.solar_a_existing'), 7, delta=.01)
			self.assertAlmostEqual(self.power('generator.solar_b_existing'), expected, delta=.01)
			dss.Solution.Solve()

	def test_retiring_storage_preserves_shared_shape(self):
		self.assemble([
			'new loadshape.battery_a_existing_shape npts=2 interval=1 mult=[.2,.3]',
			'new storage.battery_a_existing bus1=mg kv=12.47 kwrated=5 kwhrated=25 yearly=battery_a_existing_shape',
			'new generator.solar_b_existing bus1=mg kv=12.47 kw=50 pf=1 yearly=battery_a_existing_shape',
		], ['battery_a_existing'], batteryKwExisting1=5, batteryKwhExisting1=25,
			powerBattery1=0, capacityBattery1=0)
		self.assertNotIn('battery_a_existing', dss.Storages.AllNames())
		self.assertAlmostEqual(self.power('generator.solar_b_existing'), 10, delta=.01)

	def test_next_island_keeps_previous_schedule_and_unrelated_generator(self):
		self.assemble([
			'new generator.reserve bus1=mg kv=12.47 kw=3 pf=1',
			'new generator.solar_a_existing bus1=mg kv=12.47 kw=10 pf=1',
			'new generator.solar_b_existing bus1=mg kv=12.47 kw=50 pf=1',
		], ['solar_a_existing'], sizePV1=10, sizePVExisting1=10, powerPV1=[7] * 8760)
		self.assertAlmostEqual(self.power('generator.solar_b_existing'), 20, delta=.01)
		Path('generation.csv').write_text('solar_b_existing\n' + '11\n' * 8760)
		second = MappingProxyType({'gen_obs_existing': ['solar_b_existing']})
		_make_full_dss(second, [], 'result.dss', 'two.dss')
		dss.Text.Command(f'redirect "{Path("two.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		dss.Solution.Solve()
		self.assertTrue(dss.Solution.Converged())
		self.assertAlmostEqual(self.power('generator.solar_a_existing'), 7, delta=.01)
		self.assertAlmostEqual(self.power('generator.solar_b_existing'), 11, delta=.01)
		self.assertAlmostEqual(self.power('generator.reserve'), 3, delta=.01)

	def test_load_and_generator_share_a_leaf_name_but_not_a_profile(self):
		Path('loads.csv').write_text('clinic,solar_mg\n' + '50,30\n' * 8760)
		self.assemble(['new load.solar_mg bus1=mg kv=12.47 kw=10 pf=.8'],
			[], sizePV1=20, powerPV1=[7] * 8760)
		self.assertAlmostEqual(self.power('generator.solar_mg'), 7, delta=.01)
		self.assertAlmostEqual(self.power('load.solar_mg'), -30, delta=.01)
		self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), 22.5, delta=.01)

	def test_explicit_reactive_generation_survives_actual_kw_dispatch(self):
		self.assemble([
			'new generator.solar_a_existing bus1=mg kv=12.47 kw=100 kvar=75',
			'edit generator.solar_a_existing kw=50',
			'new generator.solar_b_existing bus1=mg kv=12.47 kw=50 kvar=5',
			'edit generator.solar_b_existing pf=-.8',
		], ['solar_a_existing', 'solar_b_existing'], sizePV1=100, sizePVExisting1=100,
			powerPV1=[40, 20] + [0] * 8758)
		for kw in (20, 10):
			for key, ratio in [('a', .75), ('b', -.75)]:
				self.assertAlmostEqual(self.power(f'generator.solar_{key}_existing'), kw, delta=.01)
				self.assertAlmostEqual(-sum(dss.CktElement.Powers()[1::2]), kw * ratio, delta=.01)
			dss.Solution.Solve()

	def test_adding_capacity_keeps_both_pv_units_when_name_is_taken(self):
		tree = self.assemble([
			'new generator.solar_mg bus1=mg kv=12.47 kw=10 pf=1',
		], ['solar_mg'], sizePV1=30, sizePVExisting1=10, powerPV1=[18] * 8760)
		units = {ob['object']: float(ob['kw']) for ob in tree if ob.get('object', '').startswith('generator.solar_')}
		self.assertEqual(sorted(units.values()), [10, 20])
		for key, rating in units.items():
			self.assertAlmostEqual(self.power(key), .6 * rating, delta=.01)

	def test_battery_upgrade_cannot_retire_its_own_replacement(self):
		tree = self.assemble([
			'new storage.battery_mg bus1=mg kv=12.47 kwrated=5 kwhrated=25',
		], ['battery_mg'], batteryKwExisting1=5, batteryKwhExisting1=25,
			powerBattery1=10, capacityBattery1=50, powerBatteryToLoad1=[8] + [0] * 8759)
		units = [ob for ob in tree if ob.get('object', '').startswith('storage.battery_')]
		self.assertEqual(len(units), 1)
		self.assertEqual(float(units[0]['kwrated']), 10)
		self.assertAlmostEqual(self.power(units[0]['object']), 8, delta=.01)

	def test_renamed_storage_profile_still_reports_missed_charge(self):
		self.assemble(['new loadshape.battery_mg_shape npts=2 interval=1 mult=[0,0]'],
			[], powerBattery1=8, capacityBattery1=50, powerBatteryToLoad1=[0] * 8760,
			powerGridToBattery1=[5] + [0] * 8759)
		# Legacy projects start full. No charge can reach this bank.
		self.assertAlmostEqual(self.power('storage.battery_mg'), 0, delta=.01)
		Path('result.dss').rename('circuit_plus_mgAll.dss')
		with patch('microgridup_hosting_cap._make_chart'):
			gen_powerflow_results(2017, 1, logging.getLogger(__name__))
		warnings = Path('user_warnings.txt').read_text()
		self.assertIn('battery_mg differed', warnings)
		self.assertIn('5.00 kW', warnings)

	def test_initial_kvar_before_kw_uses_native_generator_power_factor(self):
		self.assemble([
			'new generator.solar_a_existing bus1=mg kv=12.47 kvar=75 kw=100',
			'edit generator.solar_a_existing kw=50',
		], ['solar_a_existing'], sizePV1=50, sizePVExisting1=50, powerPV1=[20] * 8760)
		kw = self.power('generator.solar_a_existing')
		kvar = -sum(dss.CktElement.Powers()[1::2])
		self.assertAlmostEqual(kw, 20, delta=.01)
		# Compare the replay to the power factor OpenDSS actually derived.
		dss.Text.Command(f'redirect "{Path("circuit.dss").resolve()}"')
		dss.Solution.Solve()
		rated = self.power('generator.solar_a_existing')
		self.assertAlmostEqual(kvar, -sum(dss.CktElement.Powers()[1::2]) * kw / rated, delta=.01)

	def test_open_battery_gets_no_sizing_credit_or_share_of_dispatch(self):
		for state in (['open storage.battery_b_existing 1', 'enable storage.battery_b_existing'],
				[f'open storage.battery_b_existing 1 {pole}' for pole in (1, 2, 3)]):
			with self.subTest(state=state):
				self.assemble([
					'new storage.battery_a_existing bus1=mg kwrated=5 kwhrated=25 kv=12.47',
					'new storage.battery_b_existing bus1=mg kwrated=40 kwhrated=200 kv=12.47', *state,
				], ['battery_a_existing', 'battery_b_existing'], batteryKwExisting1=5, batteryKwhExisting1=25,
					powerBattery1=5, capacityBattery1=25, powerBatteryToLoad1=[4] + [0] * 8759)
				self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 46, delta=.01)
				site = get_microgrid_existing_generation_dict(MappingProxyType({}), full_site=True)
				self.assertEqual((site['battery_kw_existing'], site['battery_kwh_existing']), (5, 25))

	def test_closing_the_storage_terminal_restores_the_whole_unit(self):
		self.assemble([
			'new storage.battery_a_existing bus1=mg kwrated=5 kwhrated=25 kv=12.47',
			'open storage.battery_a_existing 1', 'close storage.battery_a_existing 1'
		], ['battery_a_existing'], batteryKwExisting1=5, batteryKwhExisting1=25,
			powerBattery1=5, capacityBattery1=25, powerBatteryToLoad1=[4] + [0] * 8759)
		self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 46, delta=.01)

	def test_retired_battery_does_not_leave_dangling_switch_commands(self):
		tree = self.assemble([
			'new storage.battery_a_existing bus1=mg kwrated=5 kwhrated=25 kv=12.47',
			'open storage.battery_a_existing 1', 'close storage.battery_a_existing 1'
		], ['battery_a_existing'], batteryKwExisting1=5, batteryKwhExisting1=25,
			powerBattery1=0, capacityBattery1=0)
		self.assertFalse(any(ob.get('object') == 'storage.battery_a_existing' for ob in tree))
		self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 50, delta=.01)

	def test_partial_battery_connection_warns_without_inventing_a_derating(self):
		import microgridup_validation as validation
		mg = {'switch': 'f', 'gen_bus': 'mg', 'loads': ['clinic'], 'gen_obs_existing': ['battery_a_existing']}
		data = {'BASE_DSS': 'circuit.dss', 'MICROGRIDS': {'island': mg}, 'CRITICAL_LOADS': ['clinic'],
			'OUTAGE_CSV': None, 'REOPT_INPUTS': {}}
		self.assemble([
			'new storage.battery_a_existing bus1=mg kwrated=5 kwhrated=25 kv=12.47',
			'open storage.battery_a_existing 1 3',
		], ['battery_a_existing'], batteryKwExisting1=5, batteryKwhExisting1=25,
			powerBattery1=5, capacityBattery1=25, powerBatteryToLoad1=[5] + [0] * 8759)
		self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 50 - 2 * 5 / 3, delta=.01)
		self.assertTrue(any('battery_a_existing' in warning and 'partly open' in warning
			for warning in validation.get_input_warnings(data)))
		with Path('circuit.dss').open('a') as circuit:
			circuit.write('close storage.battery_a_existing 1\n')
		self.assertFalse(any('partly open' in warning for warning in validation.get_input_warnings(data)))

	def test_two_wire_storage_needs_both_conductors_and_delta_needs_a_pair(self):
		for connection, poles in [('ph=1 kv=7.2', [1]), ('phases=1 kv=7.2', [2]),
				('phases=1 conn=delta kv=12.47', [2]), ('conn=delta kv=12.47', [1, 2])]:
			with self.subTest(connection=connection, poles=poles):
				self.assemble([
					f'new storage.battery_a_existing bus1=mg {connection} kwrated=5 kwhrated=25',
					*(f'open storage.battery_a_existing 1 {pole}' for pole in poles),
				], ['battery_a_existing'], powerBattery1=0, capacityBattery1=0)
				self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 50, delta=.01)

	def test_storage_terminal_rebuild_does_not_replay_obsolete_opens(self):
		for edit in ('phases=1 kv=7.2', 'phases=2', 'conn=delta'):
			with self.subTest(edit=edit):
				self.assemble([
					'new storage.battery_a_existing bus1=mg kv=12.47 kwrated=5 kwhrated=25',
					'open storage.battery_a_existing 1', f'edit storage.battery_a_existing {edit}',
				], ['battery_a_existing'], batteryKwExisting1=5, batteryKwhExisting1=25,
					powerBattery1=5, capacityBattery1=25, powerBatteryToLoad1=[4, 1] + [0] * 8758)
				self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 46, delta=.01)
				dss.Solution.Solve()
				self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 49, delta=.01)

	def test_storage_edit_preserves_opens_when_the_conductor_count_is_unchanged(self):
		self.assemble([
			'new storage.battery_a_existing bus1=mg conn=delta kv=12.47 kwrated=5 kwhrated=25',
			'open storage.battery_a_existing 1', 'edit storage.battery_a_existing phases=2 conn=wye',
		], ['battery_a_existing'], powerBattery1=0, capacityBattery1=0)
		self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 50, delta=.01)

	def test_partial_close_preserves_real_storage_dispatch(self):
		self.assemble([
			'new storage.battery_a_existing bus1=mg phases=1 kv=7.2 kwrated=5 kwhrated=25',
			'open storage.battery_a_existing 1', 'close storage.battery_a_existing 1 2',
		], ['battery_a_existing'], batteryKwExisting1=5, batteryKwhExisting1=25,
			powerBattery1=5, capacityBattery1=25, powerBatteryToLoad1=[4] + [0] * 8759)
		self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 46, delta=.01)

	def test_last_terminal_edit_wins_even_when_an_earlier_key_is_reused(self):
		from microgridup_hosting_cap import _dispatch_tree

		def terminals(filename):
			dss.Text.Command(f'redirect "{Path(filename).resolve()}"')
			dss.Text.Command('solve')
			self.assertTrue(dss.Solution.Converged())
			dss.Circuit.SetActiveElement('load.clinic')
			return dss.CktElement.NumPhases(), dss.CktElement.NodeOrder(), dss.Loads.IsDelta()

		for first, middle, last in [('phases=3', 'ph=2', 'phases=1'), ('ph=3', 'p=2', 'ph=1'),
				('conn=y', 'co=delta', 'conn=y')]:
			with self.subTest(first=first):
				Path('base.dss').write_text(
					'clear\nnew circuit.test basekv=4.16 bus1=src\n'
					f'new load.clinic bus1=src.1.2.3 {first} kv=4.16 kw=60 pf=1\n'
					f'edit load.clinic {middle}\nedit load.clinic {last}\n')
				tree, _ = _dispatch_tree('base.dss')
				dssConvert.treeToDss(tree, 'replay.dss')
				self.assertEqual(terminals('replay.dss'), terminals('base.dss'))

	def test_cost_phase_count_agrees_with_quoted_and_decimal_dss_settings(self):
		from microgridup_hosting_cap import _load_phase_counts
		Path('base.dss').write_text(
			'clear\nnew circuit.test bus1=src\n'
			'new load.a bus1=src ph="1"\nnew load.b bus1=src pha=2.5\n')
		dss.Text.Command(f'redirect "{Path("base.dss").resolve()}"')
		counts = _load_phase_counts('base.dss')
		for name in counts:
			dss.Circuit.SetActiveElement(name)
			self.assertEqual(counts[name], dss.CktElement.NumPhases())

	def test_pooled_decimal_nameplates_do_not_require_a_new_battery(self):
		from microgridup_hosting_cap import _generation_financials, _get_gen_ob_from_reopt
		names = ['battery_a_existing', 'battery_b_existing']
		# A tiny deficit in either total can trigger a full replacement
		# or a second inverter, even if REopt selects the exact fleet.
		for power, energy, kw, kwh in [((10.1, 10.2), (50.5, 51), 20.3, 101.5),
				((10, 10), (200.1, 200.2), 20, 400.3)]:
			with self.subTest(power=power):
				equipment = [f'new storage.{name} bus1=mg kv=12.47 kwrated={kw} kwhrated={kwh}'
					for name, kw, kwh in zip(names, power, energy)]
				Path('circuit.dss').write_text('\n'.join(equipment) + '\n')
				mg = MappingProxyType({'gen_obs_existing': names})
				existing = get_microgrid_existing_generation_dict(mg)
				self.assertEqual(existing, get_microgrid_existing_generation_dict(mg, full_site=True))
				output = dict(powerBattery1=kw, capacityBattery1=kwh,
					batteryKwExisting1=existing['battery_kw_existing'], batteryKwhExisting1=existing['battery_kwh_existing'],
					powerBatteryToLoad1=[4] + [0] * 8759, batteryPowerCost1=840, batteryCapacityCost1=420,
					initial_capital_costs1=kw * 840 + kwh * 420, initial_capital_costs_after_incentives1=kw * 840 + kwh * 420,
					savings1=-30000)
				tree = self.assemble(equipment, names, **output)
				units = [ob['object'] for ob in tree if ob.get('object', '').startswith('storage.')]
				self.assertEqual(units, ['storage.' + name for name in names])
				self.assertAlmostEqual(sum(self.power(unit) for unit in units), 4, delta=.01)
				sizes = _get_gen_ob_from_reopt('reopt_test', output)
				cost = _generation_financials('reopt_test', output, sizes)
				self.assertAlmostEqual(cost['CapEx ($)'], 0)
				self.assertAlmostEqual(cost['Net Present Value ($)'], output['initial_capital_costs1'] - 30000)
