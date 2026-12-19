"""Compare hourly charts against the measurements from the compiled circuit."""
import logging
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import microgridup_hosting_cap as hosting


class HourlyMonitorTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(temp.name)

	def charts(self, commands, source='phases=3 bus1=src basekv=4.16'):
		Path('circuit_plus_mgAll.dss').write_text(
			f'clear\nnew circuit.test {source}\n{commands}\n'
			'makebuslist\nset voltagebases=[4.16,0.48,1.0]\ncalcvoltagebases\n')
		with patch.object(hosting.plotly.offline, 'plot') as plot:
			hosting.gen_powerflow_results(2024, 2, logging.getLogger(__name__))
		return {call.kwargs['filename'].split('.')[0]: call.args[0] for call in plot.call_args_list}

	def test_kw_edits_cannot_hide_voltage_violations(self):
		fig = self.charts(
			'new load.single bus1=src.2 phases=1 kv=.64 kw=10 kvar=5\n'
			'edit load.single kw=7\n'
			'new load.three bus1=src phases=3 kv=.9 kw=10 kvar=5\n'
			'edit load.three kw=7',
			'phases=3 bus1=src basekv=1.0')['timeseries_load']
		# All four measurements were shown as 1 pu after changing only kW.
		self.assertEqual(len(fig.data), 4)
		for trace in fig.data:
			if trace.name.startswith('monload-single'):
				self.assertIn('V2(PU)', trace.name)
				np.testing.assert_allclose(trace.y, 1 / math.sqrt(3) / .64, atol=.0001)
			else:
				np.testing.assert_allclose(trace.y, 1 / .9, atol=.0001)
			self.assertIn('outside', trace.name)
		self.assertEqual([line.y0 for line in fig.layout.shapes], [.95, 1.05])

	def test_secondary_and_load_edits_preserve_monitored_base(self):
		fig = self.charts(
			'new transformer.t phases=3 windings=2 buses=[src,bus] kvs=[4.16,.6] kvas=[1000,1000] xhl=4\n'
			'edit transformer.t wdg=2 kv=.48\n'
			'new load.demand bus1=bus phases=3 kv=.48 kw=80 kvar=45\n'
			'edit load.demand pf=.99')['timeseries_load']
		samples = pd.read_csv('timeseries_load.csv')
		self.assertEqual(len(fig.data), 3)
		for phase, trace in enumerate(fig.data, 1):
			np.testing.assert_allclose(trace.y, samples[f'V{phase}'] / (480 / math.sqrt(3)))
			self.assertTrue(all(.99 < pu < 1.01 for pu in trace.y))

	def test_delta_load_shows_low_terminal_voltage_even_when_both_legs_are_in_band(self):
		fig = self.charts(
			'new vsource.phase1 bus1=src.1 phases=1 basekv=2.4 angle=-100\n'
			'new load.demand bus1=src.3.1 phases=1 conn=delta kv=4.16 kw=100 kvar=50\n'
			'edit load.demand kw=90',
			'phases=1 bus1=src.3 basekv=2.4 angle=0')['timeseries_load']
		self.assertEqual(len(fig.data), 3)
		line = next(trace for trace in fig.data if 'V1-3(PU)' in trace.name)
		# Two 2.4 kV phasors separated by 100 degrees.
		np.testing.assert_allclose(line.y, 2 * 2400 * math.sin(math.radians(50)) / 4160, atol=.0001)
		self.assertIn('outside', line.name)
		for trace in fig.data:
			if trace is not line:
				self.assertNotIn('V2', trace.name)
				np.testing.assert_allclose(trace.y, 1, atol=.001)

	def test_delta_branches_follow_conductor_order_and_exclude_wye_loads(self):
		fig = self.charts(
			'new load.pair bus1=src.3.1.2 phases=2 conn=delta kv=4.16 kw=10 kvar=1\n'
			'new load.delta bus1=src phases=3 conn=delta kv=4.16 kw=10 kvar=1\n'
			'new load.wye bus1=src.3.1 phases=2 conn=wye kv=4.16 kw=10 kvar=1')['timeseries_load']
		pairs = {t.name for t in fig.data if '-' in t.name.split('_')[-1]}
		self.assertEqual(pairs, {'monload-pair_V1-3(PU)', 'monload-pair_V1-2(PU)',
			'monload-delta_V1-2(PU)', 'monload-delta_V1-3(PU)', 'monload-delta_V2-3(PU)'})

	def test_capacitor_steps_are_discrete_and_separate_from_regulator_taps(self):
		for with_regulator in (False, True):
			with self.subTest(regulator=with_regulator):
				commands = (
					'new transformer.t phases=3 windings=2 buses=[src,bus] kvs=[4.16,.48] kvas=[1000,1000] xhl=4\n'
					'new load.demand bus1=bus phases=3 kv=.48 kw=40 kvar=30\n'
					'new capacitor.cap bus1=src phases=3 kv=4.16 numsteps=3 kvar=[10,20,30] states=[1,0,1]\n')
				if with_regulator:
					commands += 'new regcontrol.ctrl transformer=t winding=2 vreg=120 band=2 ptratio=2.3 ctprim=100\n'
				fig = self.charts(commands)['timeseries_control']
				steps = [t for t in fig.data if t.name.startswith('moncapacitor-')]
				self.assertEqual(len(steps), 3)
				for step, trace in enumerate(steps, 1):
					self.assertIn(f'Step_{step}', trace.name)
					np.testing.assert_array_equal(trace.y, [int(step != 2)] * 2)
					self.assertEqual(trace.line.shape, 'hv')
					self.assertEqual(pd.Timestamp(trace.x[0]), pd.Timestamp('2024-01-01'))
				axis = fig.layout.yaxis2 if with_regulator else fig.layout.yaxis
				self.assertEqual(list(axis.ticktext), ['Off', 'On'])
				if with_regulator:
					tap = next(t for t in fig.data if t.name.startswith('monregcontrol-'))
					self.assertNotEqual(tap.yaxis, steps[0].yaxis)
					self.assertEqual(tap.line.shape, 'hv')
				else:
					self.assertNotIn('Tap', fig.layout.title.text)

	def test_unmapped_node_is_reported_without_inventing_a_phase(self):
		charts = self.charts(
			'new line.svc bus1=src.1 bus2=bus.4 phases=1 length=.1 units=kft\n'
			'new load.visible bus1=src.1 phases=1 kv=2.4 kw=40 kvar=10\n'
			'new load.other bus1=bus.4.0 phases=1 kv=2.4 kw=60 kvar=20')
		# Both loads draw power but OMF exports only nodes 1, 2 and 3.
		np.testing.assert_allclose(charts['timeseries_source'].data[0].y, 100, atol=.01)
		fig = charts['timeseries_load']
		self.assertEqual(len(fig.data), 1)
		self.assertIn('monload-visible', fig.data[0].name)
		self.assertIn('unavailable', fig.layout.title.text)
		warnings = Path('user_warnings.txt').read_text()
		self.assertIn('monload-other', warnings)
		self.assertNotIn('monload-visible', warnings)

	def test_missing_monitor_group_cannot_reuse_previous_run(self):
		demand = 'new load.demand bus1=src.1 phases=1 kv=2.4 kw=40 kvar=10'
		solve = hosting.opendss.newQstsPlot
		for group in ('load', 'source'):
			with self.subTest(group=group):
				self.charts(demand)
				csv = Path(f'timeseries_{group}.csv')
				self.assertTrue(csv.is_file())
				old_plot = Path(f'{csv}.plot.html')
				old_plot.write_text('previous run')
				# Disabling the only source can fail the solve before any
				# exports are written. Omit one export from a converged run.
				def missing_export(*args, **kwargs):
					self.assertFalse(csv.exists())
					self.assertFalse(old_plot.exists())
					solve(*args, **kwargs)
					csv.unlink()

				with patch.object(hosting.opendss, 'newQstsPlot', missing_export):
					with self.assertRaisesRegex(FileNotFoundError, csv.name):
						self.charts(demand)
				self.assertFalse(csv.exists())
				self.assertFalse(old_plot.exists())

	def test_hourly_axis_includes_leap_day_and_accepts_limit_values(self):
		pd.DataFrame({'hour': [1, 1417, 8760], 'Name': 'monload-site',
			'V1(PU)': [.95, 1.05, 1.0]}).to_csv('load.csv', index=False)
		with patch.object(hosting.plotly.offline, 'plot') as plot:
			hosting._make_chart('load.csv', 'Name', 'hour', ['V1(PU)'], 2024, 8760, 'Load Voltage', 'PU', True)
		trace, = plot.call_args.args[0].data
		self.assertEqual(list(pd.to_datetime(trace.x)),
			list(pd.to_datetime(['2024-01-01 00:00', '2024-02-29 00:00', '2024-12-30 23:00'])))
		self.assertEqual(trace.name, 'monload-site_V1(PU)')
		self.assertIn('%{y:.4f} pu', trace.hovertemplate)
		self.assertIn('%H:%M', plot.call_args.args[0].layout.xaxis.hoverformat)

	def test_derived_outage_plots_cannot_reuse_a_previous_source(self):
		files = [Path('timezcontrol_source_and_gen.csv' + ext) for ext in (
			'', '.plot.html', '_battery_cycles.plot.html', '_fossil_loading.plot.html', '_fuel_consumption.plot.html')]
		for file in files:
			file.write_text('previous source')
		Path('loads.csv').write_text('input')
		hosting.clear_optional_monitors('timezcontrol')
		self.assertFalse(any(file.exists() for file in files))
		self.assertEqual(Path('loads.csv').read_text(), 'input')

	def stressed_feeder(self):
		# Hour two fails with default DSS settings. Hour three converges.
		Path('circuit_plus_mgAll.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 bus1=src\n'
			'new line.f phases=3 bus1=src bus2=town r1=.1 x1=.1 r0=.1 x0=.1 c1=0 c0=0 length=1\n'
			'new loadshape.m npts=3 interval=1 useactual=yes mult=[10,100000,10]\n'
			'new load.clinic bus1=town phases=3 kv=4.16 kw=10 pf=1 yearly=m\n'
			'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')

	def test_duplicate_or_shifted_hours_cannot_hide_a_missing_solve(self):
		for hours in ([1, 1, 3], [2, 3, 4], [1, 2.5, 3]):
			with self.subTest(hours=hours), patch.object(hosting.microgridup, '_warn_user') as warn:
				with hosting.monitor_convergence(4, 'Grid-connected', logging.getLogger(__name__)) as actions:
					monitor = actions[4].split()[2]
					pd.DataFrame({'hour': hours, 'Converged': [1, 1, 1]}).to_csv(monitor + '.csv', index=False)
				self.assertIn('could not verify convergence', warn.call_args.args[0])
				self.assertFalse(list(Path.cwd().glob('*mgu_solution_*.csv')))

	def test_meter_and_phase_coverage_use_the_circuit(self):
		# Each live meter should provide both hours. Introduce four kinds
		# of missing data after OpenDSS solves a real circuit.
		solve = hosting.opendss.newQstsPlot

		def drop_samples(*args, **kwargs):
			solve(*args, **kwargs)
			path = 'timeseries_load.csv'
			frame = pd.read_csv(path)
			frame.loc[frame.Name == 'monload-repeated', 'hour'] = 1
			frame.loc[(frame.Name == 'monload-partial') & (frame.hour == 2), 'V3(PU)'] = np.nan
			frame.loc[frame.Name == 'monload-whole', 'V2(PU)'] = np.nan
			frame[frame.Name != 'monload-absent'].to_csv(path, index=False)

		commands = '\n'.join(f'new load.{name} bus1=src phases=3 kv=4.16 kw=10 pf=1'
			for name in ('repeated', 'partial', 'whole', 'absent', 'disabled'))
		commands += '\ndisable load.disabled\nnew load.single bus1=src.3 phases=1 kv=2.4 kw=10 pf=1'
		with patch.object(hosting.opendss, 'newQstsPlot', drop_samples):
			fig = self.charts(commands)['timeseries_load']
		self.assertIn('4 monitors incomplete', fig.layout.title.text)
		warning = Path('user_warnings.txt').read_text()
		for name in ('repeated', 'partial', 'whole', 'absent'):
			self.assertIn('monload-' + name, warning)
		self.assertNotIn('monload-disabled', warning)
		self.assertNotIn('monload-single', warning)

	def test_intermediate_nonconvergence_is_visible_even_if_the_final_solve_passes(self):
		self.stressed_feeder()
		with patch.object(hosting, '_make_chart'):
			hosting.gen_powerflow_results(2017, 3, logging.getLogger(__name__))
		warnings = Path('user_warnings.txt').read_text()
		self.assertIn('Grid-connected', warnings)
		self.assertIn('did not converge in 1 of 3', warnings)
		self.assertIn('OpenDSS hours 2.', warnings)
		self.assertEqual(list(pd.read_csv('timeseries_load.csv').hour), [1, 2, 3])
		self.assertFalse(list(Path.cwd().glob('*mgu_solution_*.csv')))

	def test_final_nonconvergence_is_still_an_error(self):
		self.stressed_feeder()
		with self.assertRaisesRegex(ValueError, 'did not converge'):
			hosting.gen_powerflow_results(2017, 2, logging.getLogger(__name__))
		self.assertFalse(list(Path.cwd().glob('*mgu_solution_*.csv')))

	def test_outage_clock_and_switch_actions_survive_solution_monitoring(self):
		self.stressed_feeder()
		actions = {1: 'set hour=8736', 3: 'open line.f 1\nclose line.f 1'}
		with hosting.monitor_convergence(3, 'Outage control', logging.getLogger(__name__), actions) as schedule:
			hosting.opendss.newQstsPlot('circuit_plus_mgAll.dss', 60, 3, actions=schedule, filePrefix='control')
		self.assertIn('OpenDSS hours 8738.', Path('user_warnings.txt').read_text())
		self.assertEqual(list(pd.read_csv('control_load.csv').hour), [8737, 8738, 8739])
		self.assertEqual(list(pd.read_csv('control_control.csv')['Tap(pu)']), [0, 1])
		self.assertEqual(actions, {1: 'set hour=8736', 3: 'open line.f 1\nclose line.f 1'})
