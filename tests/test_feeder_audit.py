"""Check DER schedules and voltage warnings against OpenDSS, including edited feeders."""
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest
from unittest.mock import patch

import numpy as np
import opendssdirect as dss
import pandas as pd

import microgridup_hosting_cap as hosting
import microgridup_validation as validation


class FeederAuditTests(unittest.TestCase):
	def setUp(self):
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(tmp.name)
		self.logger = logging.getLogger(__name__)
		self.mg = MappingProxyType({'gen_obs_existing': ['solar_a'], 'gen_bus': 'site',
			'switch': 'f', 'loads': ['clinic']})
		self.data = MappingProxyType({'MICROGRIDS': {'hospital': self.mg}, 'BASE_DSS': 'circuit.dss',
			'CRITICAL_LOADS': ['clinic'], 'OUTAGE_CSV': None, 'REOPT_INPUTS': {}})

	def circuit(self, commands):
		Path('circuit.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 bus1=src\n'
			'new line.f bus1=src bus2=site r1=.001 x1=.001 length=.1\n'
			+ commands + '\nmakebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')

	def run_dispatch(self, settings):
		self.circuit('new load.clinic bus1=site kv=4.16 kw=50 pf=1\n'
			f'new generator.solar_a bus1=site kv=4.16 kw=10 pf=1 {settings}')
		Path('loads.csv').write_text('clinic\n50\n50\n50\n')
		Path('generation.csv').write_text('solar_a\n7\n0\n10\n')
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')
		hosting._make_full_dss(self.mg, [], 'circuit.dss', 'circuit_plus_mgAll.dss')
		with patch.object(hosting.plotly.offline, 'plot'):
			hosting.gen_powerflow_results(2017, 3, self.logger)
		sources = pd.read_csv('timeseries_source.csv')
		return sources[['P1(kW)', 'P2(kW)', 'P3(kW)']].sum(axis=1)

	def test_reopt_schedule_replaces_fixed_status_and_market_triggers(self):
		for prop in ('status=fixed', 'st=fixed', 'dispmode=price dispvalue=100',
				'\nedit generator.solar_a dispmode=loadlevel dispvalue=2'):
			with self.subTest(prop=prop):
				np.testing.assert_allclose(self.run_dispatch(prop), [43, 50, 40], atol=.01)

	def test_open_generator_is_ineligible_for_sizing_and_dispatch_until_restored(self):
		for command in ('open generator.solar_a 1\nenable generator.solar_a',
				'\n'.join(f'open generator.solar_a 1 {n}' for n in (1, 2, 3))):
			with self.subTest(command=command):
				np.testing.assert_allclose(self.run_dispatch('\n' + command), [50]*3, atol=.01)
				for site in (True, False):
					inventory = hosting.get_microgrid_existing_generation_dict(self.mg, full_site=site)
					self.assertEqual(inventory['solar_kw_existing'], 0)
				self.assertTrue(any('Open generator terminals' in warning for warning in validation.get_input_warnings(self.data)))
		power = self.run_dispatch('\nopen generator.solar_a 1\nclose generator.solar_a 1')
		np.testing.assert_allclose(power, [43, 50, 40], atol=.01)
		self.assertEqual(hosting.get_microgrid_existing_generation_dict(self.mg)['solar_kw_existing'], 10)

	def test_partially_open_generator_warns(self):
		self.circuit('new load.clinic bus1=site kv=4.16 kw=50 pf=1\n'
			'new generator.solar_a bus1=site kv=4.16 kw=10 pf=1\nopen generator.solar_a 1 2')
		self.assertTrue(any('partly open' in warning and 'solar_a' in warning
			for warning in validation.get_input_warnings(self.data)))

	def test_both_live_wye_conductors_are_needed_for_islanding(self):
		self.circuit('new load.clinic bus1=site.2.3 phases=1 kv=4.16 kw=30 pf=1')
		rating = hosting._mg_phase_and_kv(self.data, 'hospital', 'circuit.dss', self.logger)
		self.assertEqual(rating['phases'], ['2', '3'])
		self.assertAlmostEqual(rating['kv'], 4.16)

	def test_secondary_phase_name_cannot_put_the_generator_on_a_dead_primary_phase(self):
		Path('circuit.dss').write_text(
			'clear\nnew circuit.test basekv=12.47 phases=3 bus1=src\n'
			'new line.f bus1=src.2 bus2=site.2 phases=1 length=.1\n'
			'new transformer.service phases=1 windings=2 buses=[site.2.0,meter.1.0] '
			'kvs=[7.2,.12] kvas=[100,100] xhl=2\n'
			'new load.clinic bus1=meter.1 phases=1 kv=.12 kw=30 pf=1\n'
			'makebuslist\nset voltagebases=[12.47,.208]\ncalcvoltagebases\n')
		rating = hosting._mg_phase_and_kv(self.data, 'hospital', 'circuit.dss', self.logger)
		self.assertEqual(rating['phases'], ['2'])
		self.assertIn('generation bus site', Path('user_warnings.txt').read_text())
		dss.Text.Command(f"new generator.fossil_site bus1=site.{rating['phases'][0]} "
			f"phases=1 kv={rating['kv']} kw=15 pf=1")
		dss.Solution.Solve()
		self.assertTrue(dss.Solution.Converged())
		self.assertAlmostEqual(-dss.Circuit.TotalPower()[0], 15, delta=.1)

	def test_missing_hosting_results_restore_project_directory_and_report_the_failed_study(self):
		self.circuit('new load.clinic bus1=site kv=4.16 kw=50 pf=1')
		Path('loads.csv').write_text('clinic\n50\n')
		project = Path.cwd()
		with patch.object(hosting.omf.models.__neoMetaModel__, 'runForeground', side_effect=os.chdir):
			with self.assertRaisesRegex(ValueError, 'hosting_capacity/stderr.txt'):
				hosting.run_hosting_capacity()
		self.assertEqual(Path.cwd(), project)

	def test_delta_channels_follow_implicit_nodes_and_inherited_connections(self):
		self.circuit('new load.partial bus1=site.1 phases=3 conn=delta kv=4.16 kw=6 pf=1\n'
			'new load.clone like=partial bus1=site.2.1.3\n'
			'new load.two bus1=site.1 phases=2 conn=delta kv=4.16 kw=6 pf=1')
		Path('circuit.dss').rename('circuit_plus_mgAll.dss')
		with patch.object(hosting.plotly.offline, 'plot'):
			hosting.gen_powerflow_results(2017, 2, self.logger)
		frame = pd.read_csv('timeseries_load.csv')
		pairs = ['V1-2(PU)', 'V1-3(PU)', 'V2-3(PU)']
		for name in ('partial', 'clone'):
			np.testing.assert_allclose(frame.loc[frame.Name == 'monload-' + name, pairs], 1, atol=.001)
		two = frame[frame.Name == 'monload-two']
		np.testing.assert_allclose(two[pairs[0]], 1, atol=.001)
		self.assertTrue(two[pairs[1:]].isna().all().all())

	def test_grid_voltage_message_counts_hours_once_and_includes_line_to_line_readings(self):
		samples = pd.DataFrame({'hour': [1, 2, 3, 1, 2, 3], 'Name': ['monload-clinic']*3 + ['monload-school']*3,
			'V1(PU)': [.95, 1.1, 1.05, 1, .94, .93], 'V1-3(PU)': [1, .82, 1, np.nan, np.nan, np.nan]})
		hosting._warn_voltage_excursions(samples, ['V1(PU)', 'V1-3(PU)'], .95, 1.05)
		warning = Path('user_warnings.txt').read_text()
		self.assertIn('2 of 3 simulated hours', warning)
		self.assertIn('minimum 0.8200 pu at clinic V1-3(PU), hour 2', warning)
		self.assertIn('maximum 1.1000 pu at clinic V1(PU), hour 2', warning)

	def test_generator_output_deviations_are_visible(self):
		profile = {'!CMD': 'new', 'object': 'loadshape.solar_a_shape', 'interval': '1',
			'useactual': 'yes', 'mult': [30, 650] + [0]*8758}
		asset = {'!CMD': 'new', 'object': 'generator.solar_a', 'yearly': 'solar_a_shape'}
		pd.DataFrame({'Name': ['mongenerator-solar_a']*2, 'hour': [1, 2], 'P2(kW)': [-10, -325],
			'P3(kW)': [-10, -324.94]}).to_csv('timeseries_gen.csv', index=False)
		hosting._warn_dispatch_tracking([profile, asset], self.logger)
		warning = Path('user_warnings.txt').read_text()
		self.assertIn('solar_a differed', warning)
		self.assertIn('1 of 2 hours', warning)
		self.assertIn('scheduled 30.00, simulated 20.00', warning)

	def test_dispatch_check_requires_complete_live_channels_and_hours(self):
		profile = {'!CMD': 'new', 'object': 'loadshape.solar_a_shape', 'interval': '1',
			'useactual': 'yes', 'mult': [10] * 8760}
		asset = {'!CMD': 'new', 'object': 'generator.solar_a', 'yearly': 'solar_a_shape',
			'bus1': 'site.2.0', 'phases': '1'}
		path = Path('timeseries_gen.csv')
		samples = pd.DataFrame({'Name': ['mongenerator-solar_a'] * 3, 'hour': [1, 2, 3],
			'P1(kW)': np.nan, 'P2(kW)': -10, 'P3(kW)': np.nan})
		def check(frame, valid):
			if frame is not None:
				frame.to_csv(path, index=False)
			with patch.object(hosting.microgridup, '_warn_user') as warn:
				hosting._warn_dispatch_tracking([profile, asset], self.logger, 3)
				if valid:
					warn.assert_not_called()
				else:
					self.assertEqual(warn.call_count, 1)
					self.assertIn('solar_a is unverified', warn.call_args.args[0])

		check(None, False)
		check(samples, True)  # Unused phases are all NaN by design.
		check(samples.iloc[:2], False)
		check(samples.assign(hour=[1, 1, 3]), False)
		check(samples.assign(Name='mongenerator-solar_b'), False)
		check(samples.assign(**{'P2(kW)': [-10, np.nan, -10]}), False)
		asset.update(bus1='site.2.3', phases='2')
		check(samples, False)  # The third phase now needs readings.

	def test_dispatch_check_requires_a_complete_requested_year_even_for_short_studies(self):
		asset = {'!CMD': 'new', 'object': 'storage.battery_a', 'yearly': 'battery_a_dispatch_1_shape',
			'dispmode': 'follow', '%idlingkw': '0', 'kwrated': '20'}
		profile = {'!CMD': 'new', 'object': 'loadshape.' + asset['yearly'], 'interval': '1',
			'useactual': 'no', 'npts': '8760', 'mult': [0.5] * 8760}
		pd.DataFrame({'Name': ['mongenerator-battery_a'], 'hour': [1], 'P1(kW)': [-10]}).to_csv(
			'timeseries_gen.csv', index=False)
		for case, overrides in (
				('missing loadshape', None), ('unreadable', {'mult': '[bad]'}), ('missing', {'mult': None}),
				('short', {'mult': [0.5]}), ('truncated by npts', {'npts': '1'}),
				('NaN', {'mult': [np.nan] + [0.5] * 8759}),
				('infinite outside study', {'mult': [0.5] * 8759 + [np.inf]})):
			with self.subTest(case=case), patch.object(hosting.microgridup, '_warn_user') as warn:
				tree = [asset] if overrides is None else [asset, {**profile, **overrides}]
				hosting._warn_dispatch_tracking(tree, self.logger, 1)
				warn.assert_called_once()
				self.assertIn('battery_a is unverified', warn.call_args.args[0])
				self.assertIn('8760 finite', warn.call_args.args[0])
		with patch.object(hosting.microgridup, '_warn_user') as warn:
			hosting._warn_dispatch_tracking([asset, profile], self.logger, 1)
			warn.assert_not_called()

	def test_optimization_uses_the_final_coordinates_of_the_selected_bus(self):
		self.circuit('new load.clinic bus1=site kv=4.16 kw=50 pf=1')
		with Path('circuit.dss').open('a') as dss_file:
			dss_file.write('setbusxy bus=site x=-90 y=40\nsetbusxy bus=site x=-71 y=42\n')
		self.assertEqual(hosting.get_microgrid_coordinates(self.mg), (42, -71))


class PartitionAuditTests(unittest.TestCase):
	def groups(self, method, equipment, **params):
		import json
		from microgridup_gui import _get_microgrids

		with TemporaryDirectory() as tmp:
			path = Path(tmp) / 'test.dss'
			path.write_text('clear\nnew circuit.test bus1=source basekv=12.47\n'
				'new line.trunk bus1=source bus2=main\n'
				'new line.e bus1=main bus2=east\nnew line.w bus1=main bus2=west\n'
				'new load.hospital bus1=east\nnew load.school bus1=west\n'
				+ equipment + '\nmakebuslist\n'
				+ ''.join(f'setbusxy bus={name} x=-71.{i} y=42.{i}\n'
					for i, name in enumerate(['source', 'main', 'east', 'west', 'spur'])))
			return _get_microgrids(['hospital', 'school'], method, 2, str(path), json.dumps(params))

	def test_generator_only_spur_is_not_an_island(self):
		for method in ('branch', 'bottomUp'):
			with self.subTest(method=method):
				groups = self.groups(method, 'new line.g bus1=main bus2=spur\nnew generator.solar_g bus1=spur')
				self.assertCountEqual([mg['switch'] for mg in groups.values()], ['e', 'w'])

	def test_shared_terminal_devices_stay_behind_one_switch(self):
		groups = self.groups('branch', 'new load.clinic bus1=main\nnew load.store bus1=main\n'
			'new generator.solar_g bus1=main')
		self.assertCountEqual([mg['switch'] for mg in groups.values()], ['e', 'w', 'trunk'])
		local = next(mg for mg in groups.values() if mg['switch'] == 'trunk')
		self.assertEqual(local['loads'], ['clinic', 'store'])
		self.assertEqual(local['gen_obs_existing'], ['solar_g'])

	def test_line_and_load_can_share_a_name_when_inferring_generation_bus(self):
		groups = self.groups('manual', 'new line.spare bus1=main bus2=spur\nnew load.spare bus1=east',
			pairings={'mg0': ['spare', 'hospital']}, gen_obs_existing={'mg0': ''})
		self.assertEqual(groups['mg0']['switch'], 'e')
		self.assertEqual(groups['mg0']['gen_bus'], 'east')
