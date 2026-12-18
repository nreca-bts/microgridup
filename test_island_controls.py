"""Dispatch, fuel and equipment assignment during island operation."""
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import microgridup
import microgridup_control as control


class IslandControlsTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(temp.name)
		self.logger = logging.getLogger(__name__)

	def run_island(self, load_kw, devices, existing, profiles=None,
			connection='bus1=remote.1.2.3 phases=3', kvar=0, switch='island', noncritical=()):
		# The feeder switch and the generator can be on different buses.
		shapes = []
		for name, values in {'demand': load_kw, **(profiles or {})}.items():
			pad = [10 if name == 'demand' else 0] * 24
			mult = pad + values + pad
			actual = 'yes' if name in ('demand', 'sun', 'wind') else 'no'
			qmult = ''
			if name == 'demand' and kvar:
				qmult = ' qmult=[' + ','.join(map(str, [kvar] * len(mult))) + ']'
			shapes.append(f'new object=loadshape.{name} npts={len(mult)} interval=1 useactual={actual} '
				f'mult=[{",".join(map(str, mult))}]{qmult}\n')
		Path('circuit_plus_mgAll.dss').write_text(
			'clear\nnew object=circuit.test basekv=4.16 phases=3 bus1=grid\n'
			'new object=line.island bus1=grid bus2=pcc phases=3 length=0.01\n'
			'new object=line.branch bus1=pcc bus2=remote phases=3 length=0.01\n'
			+ ''.join(shapes) +
			f'new object=load.critical {connection} kv=4.16 kw=10 kvar=0 yearly=demand\n'
			+ devices + 'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')
		data = microgridup.get_immutable_dict({
			'MODEL_DIR': Path.cwd().name, 'FAULTED_LINES': ['island'],
			'REOPT_INPUTS': {'year': 2017}, 'CRITICAL_LOADS': ['critical'],
			'MICROGRIDS': {'mg': {'switch': switch, 'gen_bus': 'pcc',
				'loads': ['critical', *noncritical], 'gen_obs_existing': existing}}})
		with patch.object(microgridup, 'PROJ_DIR', str(Path.cwd().parent)), patch.object(control.offline, 'plot') as plot:
			control.play(data, 24, len(load_kw), self.logger)
		return {call.kwargs['filename']: call.args[0] for call in plot.call_args_list}

	def test_manual_chart_matches_dispatch_for_devices_on_der_bus(self):
		# A generator or storage unit on the DER bus participates even when
		# its name is absent from the explicit remote equipment list.
		plots = self.run_island([14],
			'new object=generator.solar_pcc_backup_existing bus1=pcc phases=3 kv=4.16 kw=20 pf=1 yearly=sun\n'
			'new object=storage.battery_pcc_backup_existing bus1=pcc phases=3 kv=4.16 kwrated=4 kwhrated=10 '
			'kwhstored=10 %reserve=0 %effcharge=100 %effdischarge=100 %idlingkw=0 dispmode=follow yearly=store\n',
			[], {'sun': [10], 'store': [0]})
		traces = plots['timezcontrol_source_and_gen.csv.plot.html'].data
		for device, expected in [('solar_pcc_backup_existing', 10), ('battery_pcc_backup_existing', 4)]:
			with self.subTest(device=device):
				matches = [t for t in traces if device in t.name]
				self.assertAlmostEqual(sum(t.y[24] for t in matches), expected)
				self.assertTrue(all(t.legendgroup.startswith('mg ') for t in matches))

	def test_control_chart_groups_the_lead_switch_with_its_island(self):
		plots = self.run_island([50], 'new object=generator.fossil_pcc bus1=pcc phases=3 kv=4.16 kw=100 pf=1\n', [])
		traces = plots['timezcontrol_control.csv.plot.html'].data
		group = {trace.name: trace.legendgroup for trace in traces}
		self.assertEqual(group['line.line_for_leadgen_pcc (1 = closed)'], 'mg')
		self.assertEqual(group['line.island (1 = closed)'], 'mg')

	def test_hyphenated_switch_name_keeps_its_island(self):
		pd.DataFrame({'Name': 'line.sw-2', 'Type': 'Switch', 'hour': [25, 26], 'Tap(pu)': [0, 1]}).to_csv('switch.csv', index=False)
		traces = control.extract_charting_data('switch.csv', {'mg': {'gen_bus': '2', 'switch': 'sw-2'}},
			['Tap(pu)'], 24, 1, {}, {}, 2017, {}, {}, {}, {}, self.logger)[-1]
		self.assertEqual(traces[0].legendgroup, 'mg')

	def test_existing_generator_away_from_new_der_bus_can_form_an_island(self):
		self.run_island([50], 'new object=generator.fossil_remote_existing bus1=remote.1.2.3 '
			'phases=3 kv=4.16 kw=100 pf=1\n', ['fossil_remote_existing'], switch=['island', ''])
		monitors = pd.read_csv('timezcontrol_source.csv')
		lead = monitors[monitors.Name == 'monvsource-leadgen_remote']
		self.assertEqual(len(lead), 49)
		self.assertAlmostEqual(lead.iloc[24][['P1(kW)', 'P2(kW)', 'P3(kW)']].sum(), 50, delta=.02)
		table = pd.read_html('timezcontrol_sizing_chart.html', index_col=1)[0]
		self.assertAlmostEqual(table.loc['Diesel fuel (gallons)', 'mg'], control.estimate_diesel_consumption(100, .5), delta=.01)

	def test_fuel_and_overload_assigned_to_exact_source(self):
		mgs = {'small': {'gen_bus': '1', 'loads': []}, 'large': {'gen_bus': '10', 'loads': []}}
		pd.DataFrame({'Name': 'monvsource-leadgen_10', 'P1(kW)': [0]*24 + [101] + [0]*24}).to_csv('gen.csv', index=False)
		_, diesel, _, traces, _, _ = control.extract_charting_data('gen.csv', mgs, ['P1(kW)'], 24, 1, {},
			{'small': {'leadgen_1': 20}, 'large': {'leadgen_10': 100}}, 2017, {}, {}, {}, {}, self.logger)
		self.assertEqual(diesel, {'large': control.estimate_diesel_consumption(100, 1)})
		self.assertEqual(traces[0].legendgroup, 'large')
		self.assertIn('large generator leadgen_10', Path('user_warnings.txt').read_text())

	def test_disabled_remote_generator_cannot_energize_an_island(self):
		self.run_island([50], 'new object=generator.fossil_remote_existing bus1=remote '
			'phases=3 kv=4.16 kw=100 pf=1 enabled=n\n', ['fossil_remote_existing'])
		sources = pd.read_csv('timezcontrol_source.csv')
		self.assertNotIn('monvsource-leadgen_remote', set(sources['Name']))
		report = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')[0]
		self.assertEqual(report.loc[0, 'Island model'], 'Energy balance only')
		self.assertEqual(report.loc[0, 'Renewable + storage shortfall (h)'], 1)

	def test_island_devices_match_opendss_enabled_flags(self):
		flags = ('no', 'n', 'off', 'f', 'false', '1', '0', 'Y', 'yes', 'T', 'true')
		tree = [{'object': f'storage.battery_{flag}', 'bus1': 'pcc', 'enabled': flag} for flag in flags]
		devices = control._island_devices({'gen_bus': 'pcc'}, tree)
		self.assertEqual([ob['enabled'] for ob in devices], ['Y', 'yes', 'T', 'true'])

	def test_manual_outage_charts_use_available_wind_solar_and_each_inverter_dispatch(self):
		# First hour: wind serves 4 of 14 kW. The 1 kW / 100 kWh battery
		# cannot supply 9 kW just because it holds most of the fleet energy.
		# Second hour: solar supplies demand and recharges both units.
		plots = self.run_island([14, 4],
			'new object=generator.solar_pcc bus1=pcc phases=3 kv=4.16 kw=20 pf=1 yearly=sun\n'
			'new object=generator.wind_pcc bus1=pcc phases=3 kv=4.16 kw=20 pf=1 yearly=wind\n'
			'new object=storage.battery_slow_existing bus1=remote phases=3 kv=4.16 kwrated=1 kwhrated=100 '
			'kwhstored=100 %reserve=0 %effcharge=100 %effdischarge=100 %idlingkw=0 dispmode=follow yearly=slow\n'
			'new object=storage.battery_pcc bus1=pcc phases=3 kv=4.16 kwrated=9 kwhrated=10 '
			'kwhstored=10 %reserve=0 %effcharge=100 %effdischarge=100 %idlingkw=0 dispmode=follow yearly=fast\n',
			['battery_slow_existing'], {'sun': [0, 20], 'wind': [4, 0], 'slow': [0, 0], 'fast': [0, 0]})
		traces = plots['timezcontrol_source_and_gen.csv.plot.html'].data
		for device, expected in [('battery_slow_existing', [1, -1]), ('battery_pcc', [9, -9]),
				('wind_pcc', [4, 0]), ('solar_pcc', [0, 14])]:
			with self.subTest(device=device):
				total = np.sum([trace.y[24:26] for trace in traces if device in trace.name], axis=0)
				np.testing.assert_allclose(total, expected)
		cycles = plots['timezcontrol_source_and_gen.csv_battery_cycles.plot.html'].data[0]
		cycles_by_name = dict(zip(cycles.x, cycles.y))
		self.assertAlmostEqual(cycles_by_name['mongenerator-battery_slow_existing'], .01, delta=.0001)
		self.assertAlmostEqual(cycles_by_name['mongenerator-battery_pcc'], .9, delta=.0001)

	def test_delta_source_uses_both_legs_for_fuel_and_phase_voltage(self):
		connection = 'bus1=remote.2.3 phases=1 conn=delta'
		self.run_island([80], f'new object=generator.fossil_remote_existing {connection} kv=4.16 kw=100 pf=1\n',
			['fossil_remote_existing'], connection=connection, kvar=80)
		monitors = pd.read_csv('timezcontrol_source.csv')
		source = monitors[monitors.Name == 'monvsource-leadgen_remote'].iloc[24]
		self.assertAlmostEqual(source[['P1(kW)', 'P2(kW)']].sum(), 80, delta=.05)
		table = pd.read_html('timezcontrol_sizing_chart.html', index_col=1)[0]
		self.assertAlmostEqual(table.loc['Diesel fuel (gallons)', 'mg'], control.estimate_diesel_consumption(100, .8), delta=.01)
		report = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')[0]
		# A floating 4.16 kV source in the island has two opposing 2.08 kV
		# legs, versus 4.16/sqrt(3) kV to ground on the three-phase feeder.
		self.assertAlmostEqual(report.loc[0, 'Minimum phase voltage (pu)'], np.sqrt(3)/2, delta=.01)
		sample = pd.read_csv('timezcontrol_load.csv').iloc[24]
		v = [sample[f'V{i}'] * np.exp(1j * np.deg2rad(sample[f'VAngle{i}'])) for i in (2, 3)]
		self.assertAlmostEqual(abs(v[0] - v[1]), 4160, delta=2)
		self.assertFalse(list(Path.cwd().glob('*mgu_return_*.csv')))

	def test_reactive_demand_exceeds_explicit_kva_even_below_kw_rating(self):
		self.run_island([80], 'new object=generator.fossil_pcc bus1=pcc.1.2.3 phases=3 '
			'kv=4.16 kw=100 kva=100 pf=1\n', [], kvar=80)
		warnings = Path('user_warnings.txt').read_text()
		self.assertIn('leadgen_pcc', warnings)
		self.assertIn('100 kVA', warnings)
		peak = float(warnings.split('Peak apparent power was ')[1].split()[0])
		self.assertAlmostEqual(peak, np.hypot(80, 80), delta=.05)
		self.assertNotIn('kW rating', warnings)

	def test_explicit_mva_and_kva_use_last_opendss_assignment(self):
		for rating, exceeded in [('mva=0.1', True), ('kva=100 mva=0.2', False), ('mva=0.2 kva=100', True)]:
			with self.subTest(rating=rating):
				warnings = Path('user_warnings.txt')
				warnings.unlink(missing_ok=True)
				self.run_island([80], 'new object=generator.fossil_pcc bus1=pcc phases=3 '
					f'kv=4.16 kw=100 pf=1 {rating}\n', [], kvar=80)
				self.assertEqual('100 kVA' in (warnings.read_text() if warnings.exists() else ''), exceeded)

	def test_two_phase_meter_uses_actual_nodes_for_voltage_summary(self):
		load = {'phases': '2', 'bus1': 'remote.2.3'}
		frame = pd.DataFrame({'V2(PU)': [1, 1], 'V3(PU)': [.99, 0]}, index=[25, 26])
		self.assertEqual(control._outage_voltage_summary({'a': load}, {'monload-a': frame}, 24, 2), (0, 1))

	def test_default_delta_source_uses_both_live_terminals(self):
		switch, source = control._leadgen_objects({'object': 'generator.fossil_a', 'bus1': 'a',
			'kv': '4.16', 'phases': '1', 'conn': 'll'})
		self.assertEqual(switch['bus1'], 'a.1.2')
		self.assertEqual(source['bus2'], 'bus_for_leadgen_a.2')

	def test_control_sizing_excludes_disabled_equipment(self):
		self.run_island([50],
			'new object=generator.fossil_pcc bus1=pcc phases=3 kv=4.16 kw=100 pf=1\n'
			'new object=generator.fossil_backup_existing bus1=remote phases=3 kv=4.16 kw=40 pf=1 enabled=n\n'
			'new object=generator.wind_turbine_existing bus1=remote phases=3 kv=4.16 kw=70 pf=1 enabled=no\n'
			'new object=generator.solar_panel_existing bus1=remote phases=3 kv=4.16 kw=25 pf=1 enabled=false\n'
			'new object=storage.battery_store_existing bus1=remote phases=3 kv=4.16 kwrated=25 kwhrated=50 enabled=no\n',
			['fossil_backup_existing', 'wind_turbine_existing', 'solar_panel_existing', 'battery_store_existing'])
		size = pd.read_html('timezcontrol_sizing_chart.html', index_col=1)[0]
		self.assertEqual(size.loc['Fossil generation size (kW)', 'mg'], 100)
		for row in ('Wind generation size (kW)', 'Solar generation size (kW)', 'Battery storage size (kWh)'):
			self.assertEqual(size.loc[row, 'mg'], 0)
		land = pd.read_html('timezcontrol_land_use_chart.html', index_col=1)[0]
		for row in ('Wind generation', 'Solar generation', 'Battery storage'):
			self.assertEqual(land.loc[f'{row} land use (acres)', 'mg'], 0)

	def test_island_voltage_chart_and_screen_show_the_delta_load_terminals(self):
		connection = 'bus1=remote.2.3 phases=1 conn=delta'
		plots = self.run_island([80], f'new generator.fossil_remote_existing {connection} kv=4.16 kw=100 pf=1\n',
			['fossil_remote_existing'], connection=connection)
		# The 4.16 kV floating source has two 2.08 kV legs. Both are
		# 0.866 pu to ground, while the meter sees nearly 1 pu across them.
		traces = plots['timezcontrol_load.csv.plot.html'].data
		pairs = [trace for trace in traces if 'V2-3(PU)' in trace.name]
		self.assertEqual(len(pairs), 1)
		self.assertAlmostEqual(pairs[0].y[24], 1, delta=.001)
		summary = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')[0]
		self.assertAlmostEqual(summary.loc[0, 'Minimum phase voltage (pu)'], np.sqrt(3)/2, delta=.001)
		self.assertAlmostEqual(summary.loc[0, 'Minimum line-to-line voltage (pu)'], 1, delta=.001)

	def test_outage_report_distinguishes_the_simulated_interval_from_sizing(self):
		# REopt sized for the last two hours of a leap-year profile.
		folder = Path('reopt_mg')
		folder.mkdir()
		(folder / 'allInputData.json').write_text('{"year": 2020, "outage_start_hour": 8759, "outageDuration": 2}')
		self.run_island([25, 26], 'new object=generator.fossil_pcc bus1=pcc phases=3 kv=4.16 kw=100 pf=1\n', [])
		report = Path('output_control.html').read_text()
		self.assertIn('2017-01-02 00:00', report)
		self.assertIn('2020-12-30 22:00', report)
		self.assertIn('REopt', report)
		self.assertIn('sizing', Path('user_warnings.txt').read_text())

	def test_matching_control_and_sizing_hours_are_not_flagged(self):
		folder = Path('reopt_mg')
		folder.mkdir()
		(folder / 'allInputData.json').write_text('{"year": 2017, "outage_start_hour": 25, "outageDuration": 2}')
		self.run_island([25, 26], 'new object=generator.fossil_pcc bus1=pcc phases=3 kv=4.16 kw=100 pf=1\n', [])
		report = Path('output_control.html').read_text()
		self.assertIn('2017-01-02 00:00', report)
		self.assertIn('2 hours', report)
		self.assertNotIn('REopt sizing', report)
		if Path('user_warnings.txt').is_file():
			self.assertNotIn('sizing intervals', Path('user_warnings.txt').read_text())

	def test_omitted_generator_node_does_not_lose_fuel_or_outage_kwh(self):
		# OMF exports either no measured phases or a partial total on
		# this 20 kW generator when one conductor maps to node 4.
		for phases, service, device, kv in [(1, '1', '4', 2.4), (2, '1.2', '1.4', 4.16)]:
			with self.subTest(phases=phases):
				plots = self.run_island([70],
					f'new line.svc bus1=pcc.{service} bus2=spur.{device} phases={phases} length=.1 units=kft\n'
					'new generator.fossil_pcc bus1=pcc phases=3 kv=4.16 kw=100 pf=1\n'
					f'new generator.fossil_spur_existing bus1=spur.{device}.0 phases={phases} kv={kv} kw=20 pf=1\n',
					['fossil_spur_existing'])
				sizing = pd.read_html('timezcontrol_sizing_chart.html', index_col=1)[0]
				# 4.1 gallons for the lead unit plus 1.6 for the other generator.
				self.assertAlmostEqual(sizing.loc['Diesel fuel (gallons)', 'mg'], 5.7, delta=.01)
				loading = plots['timezcontrol_source_and_gen.csv_fossil_loading.plot.html'].data
				percent = {trace.name: trace.y[24] for trace in loading}
				self.assertAlmostEqual(percent['monvsource-leadgen_pcc'], 50, delta=.01)
				self.assertAlmostEqual(percent['mongenerator-fossil_spur_existing'], 100, delta=.01)
				power = plots['timezcontrol_source_and_gen.csv.plot.html'].data
				spur, = [trace for trace in power if 'fossil_spur' in trace.name]
				self.assertAlmostEqual(spur.y[24], 20, delta=.01)
				self.assertIsNone(spur.y[25])
				self.assertFalse(list(Path.cwd().glob('*mgu_fossil_*.csv')))

	def test_motor_screen_uses_the_base_kw_set_by_the_actual_load_profile(self):
		self.run_island([80], 'new generator.fossil_pcc bus1=pcc phases=3 kv=4.16 kw=100 pf=1\n', [])
		motors = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')[1]
		self.assertEqual(motors.loc[0, 'Base load (kW)'], 80)
		self.assertEqual(motors.loc[0, 'Input load (kW)'], 10)
		self.assertAlmostEqual(motors.loc[0, 'Nominal motor current (A)'], 40 / (np.sqrt(3) * 4.16), places=2)

	def test_reclosed_critical_meter_keeps_its_profile_and_motor_rating(self):
		self.run_island([50],
			'open load.critical 1\nclose load.critical 1\n'
			'new generator.fossil_pcc bus1=pcc phases=3 kv=4.16 kw=100 pf=1\n', [])
		summary, motors = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')
		self.assertEqual(summary.loc[0, 'Peak demand (kW)'], 50)
		self.assertAlmostEqual(summary.loc[0, 'Minimum phase voltage (pu)'], 1, places=2)
		self.assertEqual(motors.loc[0, 'Base load (kW)'], 50)
		self.assertAlmostEqual(motors.loc[0, 'Nominal motor current (A)'], 25 / (np.sqrt(3) * 4.16), places=2)
		source = pd.read_csv('timezcontrol_source.csv')
		lead = source[source.Name == 'monvsource-leadgen_pcc'].iloc[24]
		self.assertAlmostEqual(sum(lead[f'P{i}(kW)'] for i in (1, 2, 3)), 50, delta=.02)

	def storage_case(self, settings, commands, first_kw=0):
		from microgridup_hosting_cap import _dispatch_tree
		profile = ','.join(map(str, [first_kw / 10] + [0] * 25))
		Path('case.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 bus1=site\n'
			'new loadshape.demand npts=26 interval=1 useactual=yes mult=[' + '10,' * 25 + '10]\n'
			f'new loadshape.store npts=26 interval=1 mult=[{profile}]\n'
			'new load.critical bus1=site kv=4.16 kw=10 pf=1 yearly=demand\n'
			f'new storage.battery_site bus1=site kv=4.16 kwrated=10 {settings} '
			'%reserve=0 %effcharge=100 %effdischarge=100 %idlingkw=0 dispmode=follow yearly=store\n'
			+ commands + 'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')
		tree, _ = _dispatch_tree('case.dss')
		balance = control.compute_manual_balance(25, 26, {'gen_bus': 'site', 'loads': ['critical']}, tree, self.logger)
		replay = control.apply_manual_balance_to_tree(balance, tree, self.logger)
		control.dssConvert.treeToDss(replay, 'replay.dss')
		return balance, tree, replay

	def stored_energy(self, filename):
		import opendssdirect as dss
		cwd = Path.cwd()
		try:
			engine = dss.NewContext()
			engine.Basic.AllowChangeDir(False)
			engine.Text.Command(f'redirect "{cwd / filename}"')
			engine.Circuit.SetActiveElement('storage.battery_site')
			return float(engine.Properties.Value('kwhstored'))
		finally:
			os.chdir(cwd)

	def test_storage_balance_uses_the_last_energy_setting_in_opendss_order(self):
		for settings, edit in [('kwhrated=10 kwhstored=10', '%stored=20'),
				('kwhrated=10 %stored=20', 'kwhstored=10'), ('kwhrated=10 kwhstored=1', 'kwhrated=10')]:
			with self.subTest(settings=settings, edit=edit):
				result, _, _ = self.storage_case(settings, 'edit storage.battery_site ' + edit + '\n')
				expected = self.stored_energy('case.dss')
				self.assertEqual(result['initial_energy']['storage.battery_site'], expected)
				self.assertEqual(result['storage_kw']['battery_site'], [expected])
				self.assertEqual(control._outage_balance_summary(result), (10, int(expected < 10)))

	def test_storage_warmup_cannot_be_reset_by_rating_or_switch_rows(self):
		for edit in ('', 'edit storage.battery_site kv=4.16\n'):
			with self.subTest(edit=edit):
				result, before, after = self.storage_case('kwhstored=10 kwhrated=10',
					'open storage.battery_site 1\nclose storage.battery_site 1\n' + edit, first_kw=2)
				# One 2 kWh discharge precedes the 24-hour warm-up.
				self.assertEqual(result['initial_energy']['storage.battery_site'], 8)
				self.assertEqual(self.stored_energy('replay.dss'), 8)
				self.assertEqual([ob for ob in before if ob['!CMD'] != 'new'], [ob for ob in after if ob['!CMD'] != 'new'])

	def test_lead_source_retains_implicit_three_phase_nodes(self):
		for suffix in ('.1', '.1.2'):
			with self.subTest(suffix=suffix):
				self.run_island([60],
					f'new generator.fossil_pcc bus1=pcc{suffix} phases=3 kv=4.16 kw=100 pf=1\n', [])
				source = pd.read_csv('timezcontrol_source.csv')
				lead = source[source.Name == 'monvsource-leadgen_pcc'].iloc[24]
				for phase in (1, 2, 3):
					self.assertAlmostEqual(lead[f'P{phase}(kW)'], 20, delta=.02)
				summary = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')[0]
				self.assertAlmostEqual(summary.loc[0, 'Minimum phase voltage (pu)'], 1, places=2)

	def test_abbreviated_phase_count_matches_single_phase_source_and_meter(self):
		for generator, meter in [('ph=1', 'p=1'), ('ph="1"', 'pha=1.0')]:
			with self.subTest(generator=generator, meter=meter):
				self.run_island([60], f'new generator.fossil_pcc bus1=pcc.2 {generator} kv=4.16 kw=100 pf=1\n',
					[], connection=f'bus1=remote.2.0 {meter}')
				summary, motors = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')
				self.assertEqual(motors.loc[0, 'Phases'], 1)
				self.assertAlmostEqual(motors.loc[0, 'Nominal motor current (A)'], 30 / 4.16, places=2)
				self.assertAlmostEqual(summary.loc[0, 'Minimum phase voltage (pu)'], 1, places=2)

	def test_single_phase_live_return_keeps_its_line_voltage_with_ph_abbreviation(self):
		self.run_island([60], 'new generator.fossil_pcc bus1=pcc.2.3 phases=1 conn=delta kv=4.16 kw=100 pf=1\n',
			[], connection='bus1=remote.2.3 ph=1')
		summary = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')[0]
		self.assertAlmostEqual(summary.loc[0, 'Minimum line-to-line voltage (pu)'], 1, places=2)

	def test_single_phase_uses_first_two_explicit_terminals_only(self):
		# OpenDSS ignores surplus bus nodes. A single-phase device with
		# bus1=bus.1.2.3 connects to .1.2 even with the default wye setting.
		self.run_island([60], 'new generator.fossil_pcc bus1=pcc.1.2.3 phases=1 kv=4.16 kw=100 pf=1\n',
			[], connection='bus1=remote.1.2.3 phases=1')
		source = pd.read_csv('timezcontrol_source.csv')
		lead = source[source.Name == 'monvsource-leadgen_pcc'].iloc[24]
		self.assertAlmostEqual(lead[['P1(kW)', 'P2(kW)']].sum(), 60, delta=.02)
		summary = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')[0]
		self.assertAlmostEqual(summary.loc[0, 'Minimum line-to-line voltage (pu)'], 1, places=2)

	def test_abbreviated_delta_connection_keeps_both_load_branches(self):
		self.run_island([60],
			'new generator.fossil_pcc bus1=pcc.1.2.3 phases=2 conn=wye co=ll kv=4.16 kw=100 pf=1\n',
			[], connection='bus1=remote.1.2.3 phases=2 c=y con=ll')
		source = pd.read_csv('timezcontrol_source.csv')
		lead = source[source.Name == 'monvsource-leadgen_pcc'].iloc[24]
		self.assertAlmostEqual(sum(lead[f'P{i}(kW)'] for i in (1, 2, 3)), 60, delta=.02)
		summary, motors = pd.read_html('timezcontrol_inrush_plot.html', encoding='utf-8')
		self.assertAlmostEqual(summary.loc[0, 'Minimum line-to-line voltage (pu)'], 1, places=2)
		self.assertEqual(motors.loc[0, 'Nominal motor current (A)'], '—')

	def test_noncritical_fixed_reactive_demand_is_disconnected_during_outage(self):
		for model in (6, 7):
			with self.subTest(model=model):
				kw = [40] * 24 + [80] + [20] * 24
				self.run_island([10],
					'new object=generator.fossil_pcc bus1=pcc phases=3 kv=4.16 kw=100 pf=1\n'
					'new object=loadshape.npts_meter npts=49 interval=1 useactual=yes '
					f'mult=[{",".join(map(str, kw))}] qmult=[{",".join(str(v * .75) for v in kw)}]\n'
					f'new object=load.store bus1=remote phases=3 kv=4.16 model={model} yearly=npts_meter kw=100 kvar=75\n',
					[], noncritical=['store'])
				monitors = pd.read_csv('timezcontrol_source.csv')
				lead = monitors[monitors.Name == 'monvsource-leadgen_pcc']
				grid = monitors[monitors.Name != 'monvsource-leadgen_pcc']
				for row, kw, kvar in [(grid.iloc[23], 50, 75), (lead.iloc[24], 10, 0), (grid.iloc[25], 30, 75)]:
					kva = sum(row[f'V{i}'] * row[f'I{i}'] for i in (1, 2, 3)) / 1000
					self.assertAlmostEqual(kva, np.hypot(kw, kvar), delta=.03)
					self.assertAlmostEqual(sum(row[f'P{i}(kW)'] for i in (1, 2, 3)), kw, delta=.03)
