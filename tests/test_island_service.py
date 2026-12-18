"""Hourly service checks during island operation."""
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

import microgridup_control as control


class CriticalServiceTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.report = Path(temp.name) / 'outage.html'
		self.csv = Path(temp.name) / 'load.csv'
		self.load = {'object': 'load.hospital', 'phases': '1', 'bus1': 'b.2', 'kv': '2.4'}

	def run_screen(self, frames, *, loads=None, start=5463, duration=3, source=True):
		loads = loads or [self.load]
		pd.concat(frames).to_csv(self.csv, index=False)
		names = [row['object'][5:] for row in loads]
		mgs = {'mg': {'loads': [*names, 'shed']}}
		sources = {'mg': {'leadgen_b': 100}} if source else {}
		with patch.object(control, '_warn_once') as warn:
			control.plot_inrush_data(loads, mgs, names, self.report, start, duration,
				{'mg': (100, 0)}, sources, self.csv, year=2017, logger=logging.getLogger(__name__))
		html = self.report.read_text(encoding='utf-8')
		for call in warn.call_args_list:
			self.assertIn(call.args[0], html)
		return [call.args[0] for call in warn.call_args_list]

	def test_counts_coincident_violations_once_and_reports_extrema(self):
		hours = range(5463, 5468)
		hospital = pd.DataFrame({'Name': 'monload-hospital', 'hour': hours, 'V2(PU)': [0, .936, 1, 1.06, 2]})
		clinic = pd.DataFrame({'Name': 'monload-clinic', 'hour': hours, 'V2(PU)': [1, .94, .95, .93, 1]})
		shed = pd.DataFrame({'Name': 'monload-shed', 'hour': hours, 'V2(PU)': [0]*5})
		message, = self.run_screen([hospital, clinic, shed], loads=[self.load, dict(self.load, object='load.clinic')])
		self.assertIn('2 of 3', message)
		self.assertIn('0.9300 pu at clinic', message)
		self.assertIn('1.0600 pu at hospital', message)
		self.assertIn('2017-08-16 17:00', message)
		self.assertNotIn('shed', message)

	def test_missing_service_samples_do_not_conceal_other_violations(self):
		frame = pd.DataFrame({'Name': 'monload-hospital', 'hour': [8761, 8763], 'V2(PU)': [1, .94]})
		message, = self.run_screen([frame], start=0)
		self.assertIn('incomplete', message)
		self.assertIn('2017-01-01 02:00', message)
		self.assertIn('0.9400 pu', message)
		summary = pd.read_html(self.report, encoding='utf-8')[0]
		self.assertEqual(summary.loc[0, 'Minimum phase voltage (pu)'], '—')

	def test_measures_voltage_across_the_load_and_includes_limits(self):
		# Two floating legs can be low to ground with full voltage across the meter.
		load = dict(self.load, bus1='b.2.3', kv='4.16', conn='delta')
		frame = pd.DataFrame({'Name': 'monload-hospital', 'hour': range(5464, 5467),
			'V2(PU)': .866, 'V3(PU)': .866, 'V2-3(PU)': [.95, 1.05, 1]})
		self.assertEqual(self.run_screen([frame], loads=[load]), [])
		frame.loc[1, 'V2-3(PU)'] = 0
		message, = self.run_screen([frame], loads=[load])
		self.assertIn('1 of 3', message)
		self.assertIn('V2-3', message)
		self.assertIn('2017-08-16 16:00', message)
		self.assertEqual(self.run_screen([frame], loads=[load], source=False), [])

	def test_missing_line_readings_are_not_a_pass(self):
		frame = pd.DataFrame({'Name': 'monload-hospital', 'hour': range(5464, 5467),
			'V2(PU)': 1., 'V3(PU)': 1.})
		message, = self.run_screen([frame], loads=[dict(self.load, bus1='b.2.3')])
		self.assertIn('incomplete', message)
		self.assertIn('hospital', message)


class ControlSourceTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.project = Path(temp.name) / 'project'
		self.project.mkdir()
		self.data = control.microgridup.get_immutable_dict({
			'MODEL_DIR': self.project.name, 'FAULTED_LINES': ['island'],
			'REOPT_INPUTS': {'year': 2017}, 'CRITICAL_LOADS': ['critical'],
			'MICROGRIDS': {'mg': {'switch': 'island', 'gen_bus': 'pcc',
				'loads': ['critical'], 'gen_obs_existing': ['fossil_spur']}}})
		self.logger = logging.getLogger(__name__)

	def test_source_connects_every_live_terminal_even_on_node_four(self):
		# The generator connects to the feeder's local nodes 1, 4 and 3.
		# The replacement Vsource always has conductors on nodes 1, 2 and 3.
		(self.project / 'circuit_plus_mgAll.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 phases=3 bus1=grid\n'
			'new line.island bus1=grid bus2=pcc phases=3 length=.01\n'
			'new line.branch bus1=pcc.1.2.3 bus2=spur.1.4.3 phases=3 length=.01 units=kft\n'
			'new loadshape.demand npts=49 interval=1 useactual=yes mult=[' + ','.join(['60']*49) + ']\n'
			'new load.critical bus1=pcc phases=3 kv=4.16 kw=60 kvar=0 yearly=demand\n'
			'new generator.fossil_spur bus1=spur.1.4.3 phases=3 kv=4.16 kw=100 pf=1\n'
			'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')
		before = Path.cwd()
		with patch.object(control.microgridup, 'PROJ_DIR', self.project.parent), patch.object(control.offline, 'plot'):
			control.play(self.data, 24, 1, self.logger)
		self.assertEqual(Path.cwd(), before)
		monitors = pd.read_csv(self.project / 'timezcontrol_source.csv')
		lead = monitors[monitors.Name == 'monvsource-leadgen_spur'].iloc[24]
		for phase in (1, 2, 3):
			self.assertAlmostEqual(lead[f'P{phase}(kW)'], 20, delta=.02)

	def test_failed_standalone_simulation_restores_callers_directory(self):
		before = Path.cwd()
		with patch.object(control.microgridup, 'PROJ_DIR', self.project.parent), \
				patch.object(control.microgridup_validation, 'faulted_lines_in_graph', return_value=True), \
				patch.object(control.dssConvert, 'dssToTree', side_effect=ValueError('bad circuit')):
			with self.assertRaisesRegex(ValueError, 'bad circuit'):
				control.play(self.data, 24, 1, self.logger)
		self.assertEqual(Path.cwd(), before)

	def test_missing_source_does_not_look_like_zero_fuel(self):
		# OpenDSS still exports the utility source if the lead monitor is missing.
		file = self.project / 'sources.csv'
		pd.DataFrame({'Name': 'monvsource-source', 'hour': range(1, 50),
			'P1(kW)': [0]*49}).to_csv(file, index=False)
		with patch.object(control, '_warn_once') as warn, patch.object(control, 'make_fossil_loading_chart') as chart, \
				patch.object(control.offline, 'plot'):
			diesel, gas = control.make_chart_from_csv(str(file), ['P1(kW)'], 2017,
				self.data['MICROGRIDS'], 'Generator Output', 'kW', 24, 1, {}, {}, self.logger,
				vsource_kw_ratings={'mg': {'leadgen_spur': 100}})
		self.assertIsNone(chart.call_args.args[2])
		self.assertEqual(diesel, {'mg': None})
		self.assertEqual(gas, {'mg': None})
		self.assertIn('leadgen_spur', warn.call_args.args[0])

	def test_shed_meter_does_not_claim_service_in_energy_only_island(self):
		demand = ','.join(['10']*49)
		(self.project / 'circuit_plus_mgAll.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 phases=3 bus1=grid\n'
			'new line.island bus1=grid bus2=pcc phases=3 length=.01\n'
			f'new loadshape.demand npts=49 interval=1 useactual=yes mult=[{demand}]\n'
			'new load.critical bus1=pcc phases=3 kv=4.16 kw=10 kvar=0 yearly=demand\n'
			'new load.office bus1=pcc phases=3 kv=4.16 kw=10 kvar=0 yearly=demand\n'
			'new generator.solar_pcc bus1=pcc phases=3 kv=4.16 kw=10 pf=1 yearly=demand\n'
			'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')
		data = control.microgridup.get_immutable_dict({
			'MODEL_DIR': self.project.name, 'FAULTED_LINES': ['island'],
			'REOPT_INPUTS': {'year': 2017}, 'CRITICAL_LOADS': ['critical'],
			'MICROGRIDS': {'mg': {'gen_bus': 'pcc', 'switch': 'island',
				'loads': ['critical', 'Office'], 'gen_obs_existing': ['solar_pcc']}}})
		with patch.object(control.microgridup, 'PROJ_DIR', self.project.parent), patch.object(control.offline, 'plot') as plot:
			control.play(data, 24, 1, self.logger)
		chart, = [call.args[0] for call in plot.call_args_list if call.kwargs['filename'] == 'timezcontrol_load.csv.plot.html']
		trace = {t.name: t for t in chart.data}
		self.assertEqual(trace['monload-critical_V1(PU)'].y[24], 1)
		office = trace['monload-office_V1(PU)']
		self.assertIsNone(office.y[24])
		self.assertIn('shed', office.legendgroup)
