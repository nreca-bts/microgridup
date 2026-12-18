"""Check the original circuit separately from trials that add generation."""
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import opendssdirect as dss

import microgridup_hosting_cap as hosting


class HostingBaselineTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(temp.name)
		dss.Basic.DataPath(temp.name)
		self.folder = Path('hosting_capacity')
		self.snapshot = self.folder / 'circuit.dss'

	def test_preexisting_overloads_and_low_voltage_explain_zero_headroom(self):
		# Use OMF's actual OMD conversion and hosting trials on the bundled example.
		fixtures = Path(__file__).resolve().parent / 'testfiles'
		shutil.copy(fixtures / 'wizard_base_3mg.dss', 'circuit.dss')
		shutil.copy(fixtures / 'lehigh_load.csv', 'loads.csv')
		with patch.object(hosting.go.Figure, 'write_html'):
			hosting.run_hosting_capacity()
		rows = json.loads((self.folder / 'allOutputData.json').read_text())['modelBasedHCResults']
		self.assertEqual(len(rows), 4)
		self.assertTrue(all(row['thermally_limited'] and row['max_kw'] == 0 for row in rows))
		overview = Path('user_warnings.txt').read_text()
		table = (self.folder / 'traditionalGraphTable.html').read_text()
		for text in ('4 elements', '477.7%', 'regnone', '0.787 pu'):
			self.assertIn(text, overview)
			self.assertIn(text, table)

	def test_thermal_bar_shows_last_feasible_kw(self):
		Path('loads.csv').write_text('clinic\n' + '1000\n' * 24)
		Path('circuit.dss').write_text('clear\nnew object=circuit.test basekv=12.47 bus1=source\n'
			'new object=line.main phases=3 bus1=source bus2=bus length=1.333 units=kft normamps=60\n'
			'new object=load.clinic bus1=bus phases=3 kv=12.47 kw=1000 kvar=660\n'
			'set voltagebases=[12.47]\ncalcvoltagebases\n')
		with patch.object(hosting.go.Figure, 'write_html', autospec=True) as write:
			hosting.run_hosting_capacity()
		self.assertFalse(Path('user_warnings.txt').exists())
		bar = next(trace for trace in write.call_args.args[0].data if trace.marker.color == 'orange')
		kw, = bar.y
		self.assertGreater(kw, 0)
		trial = hosting.opendss.check_hosting_capacity_of_single_bus
		self.assertFalse(trial(str(self.snapshot), 'bus', kw)['thermally_limited'])
		self.assertTrue(trial(str(self.snapshot), 'bus', kw + 1)['thermally_limited'])
		self.assertIn('Thermally limited', bar.name)
		self.assertIn('capacity', bar.hovertemplate)

	def test_allocated_loads_without_explicit_kw_reach_hosting_chart(self):
		Path('loads.csv').write_text('clinic,school\n' + '264,40\n' * 24)
		Path('circuit.dss').write_text('clear\nnew object=circuit.test basekv=12.47 bus1=source\n'
			'new object=line.main phases=3 bus1=source bus2=bus length=1.333 units=kft normamps=60\n'
			'new object=load.clinic bus1=bus phases=3 kv=12.47 xfkva=500 allocationfactor=.6 pf=.88\n'
			'new object=load.school bus1=bus phases=3 kv=12.47 kwh=14400 kwhdays=30 cfactor=2 pf=.8\n'
			'set voltagebases=[12.47]\ncalcvoltagebases\n')
		dss.Text.Command(f'redirect "{Path("circuit.dss").resolve()}"')
		demand = 0
		for name in ('clinic', 'school'):
			dss.Loads.Name(name)
			demand += dss.Loads.kW()
		with patch.object(hosting.go.Figure, 'write_html', autospec=True) as write:
			hosting.run_hosting_capacity()
		bar = next(trace for trace in write.call_args.args[0].data if trace.name == 'Bus Existing kW Load')
		self.assertAlmostEqual(sum(bar.y), demand)

	def test_shunts_are_excluded_from_opendss_overload_export(self):
		self.folder.mkdir()
		self.snapshot.write_text('clear\nnew circuit.test basekv=12.47 bus1=source\n'
			'new capacitor.bank phases=3 bus1=source kv=12.47 kvar=1200 normamps=40 emergamps=50\n'
			'set voltagebases=[12.47]\ncalcvoltagebases\n')
		self.assertEqual(hosting._hosting_baseline_warning(str(self.snapshot)), '')

	def test_transformer_percent_uses_its_own_winding_rating(self):
		self.folder.mkdir()
		for kva, expected in [(1500, ''), (700, 'transformer.sub')]:
			with self.subTest(kva=kva):
				self.snapshot.write_text('clear\nnew circuit.test basekv=12.47 bus1=source\n'
					'new transformer.sub phases=3 windings=2 buses=[source,bus] conns=[wye,wye] '
					f'kvs=[12.47,0.48] kvas=[{kva},{kva}] xhl=4\n'
					'new load.request bus1=bus phases=3 kv=0.48 kw=1000 kvar=660\n'
					'set voltagebases=[12.47,0.48]\ncalcvoltagebases\n')
				warning = hosting._hosting_baseline_warning(str(self.snapshot))
				if expected:
					self.assertIn(expected, warning.lower())
					self.assertIn('163.4%', warning)
				else:
					self.assertEqual(warning, '')

	def test_voltage_at_unmetered_bus_and_emergency_rating(self):
		self.folder.mkdir()
		for pu, amps, expected in [(1, 600, ''), (1.07, 600, 'maximum voltage'), (1, 40, 'emergency')]:
			with self.subTest(pu=pu, amps=amps):
				self.snapshot.write_text(f'clear\nnew circuit.test basekv=12.47 bus1=source pu={pu}\n'
					f'new line.main bus1=source bus2=bus phases=3 length=1.333 units=kft normamps=400 emergamps={amps}\n'
					'new load.request bus1=bus phases=3 kv=12.47 kw=1000 kvar=660\n'
					'set voltagebases=[12.47]\ncalcvoltagebases\n')
				warning = hosting._hosting_baseline_warning(str(self.snapshot))
				if expected:
					self.assertIn(expected, warning)
					if pu > 1:
						self.assertIn('source.', warning)
				else:
					self.assertEqual(warning, '')

	def test_failed_diagnostic_and_omitted_bus_preserve_valid_result(self):
		Path('loads.csv').write_text('clinic\n' + '50\n' * 24)
		Path('circuit.dss').write_text('new load.clinic bus1=mg kw=50\n')
		self.folder.mkdir()
		(self.folder / 'default.omd').touch()
		(self.folder / 'allInputData.json').write_text('{"feederName1":"default"}')
		row = dict(bus='mg', max_kw=80, thermally_limited=False, voltage_limited=False)
		(self.folder / 'allOutputData.json').write_text(json.dumps({
			'modelBasedHCResults': [row], 'modelBasedFailedBuses': ['spare<2>']}))
		cwd = os.getcwd()
		data_path = dss.Basic.DataPath()

		def failed_solve(filename, strict):
			dss.Basic.DataPath(str(self.folder.resolve()))
			raise ValueError('did not converge')

		with patch.object(hosting.omf.models.hostingCapacity, 'new'), \
				patch.object(hosting.dssConvert, 'dssToOmd'), \
				patch.object(hosting.omf.models.__neoMetaModel__, 'runForeground'), \
				patch.object(hosting.opendss, 'runDSS', side_effect=failed_solve) as solve, \
				patch.object(hosting.go.Figure, 'write_html'):
			hosting.run_hosting_capacity()
		solve.assert_called_once_with(str(self.snapshot), strict=True)
		self.assertEqual(os.getcwd(), cwd)
		self.assertEqual(dss.Basic.DataPath(), data_path)
		warnings = Path('user_warnings.txt').read_text()
		self.assertIn('could not be verified', warnings)
		self.assertIn('spare<2>', warnings)
		table = (self.folder / 'traditionalGraphTable.html').read_text()
		self.assertIn('spare&lt;2&gt;', table)
		self.assertIn('<td>80</td>', table)

	def test_hosting_load_bar_excludes_disabled_meters_and_counts_restored_ones(self):
		Path('loads.csv').write_text('clinic,offline,spare,backup,restored\n' + '70,0,0,0,20\n' * 24)
		Path('circuit.dss').write_text(
			'clear\nnew object=circuit.test basekv=12.47 bus1=source\n'
			'new object=line.main phases=3 bus1=source bus2=bus length=1.333 units=kft normamps=60\n'
			'new object=load.clinic bus1=bus phases=3 kv=12.47 kw=70 kvar=0\n'
			'new object=load.offline bus1=bus phases=3 kv=12.47 kw=500 kvar=0 enabled=no\n'
			'new object=load.spare bus1=bus phases=3 kv=12.47 kw=100 kvar=0\n'
			'disable load.spare\n'
			'new object=load.backup bus1=bus phases=3 kv=12.47 kw=200 kvar=0 en=1\n'
			'new object=load.restored bus1=bus phases=3 kv=12.47 kw=20 kvar=0 enabled=yes\n'
			'edit load.restored en=no\nenable load.restored\n'
			'set voltagebases=[12.47]\ncalcvoltagebases\n')
		with patch.object(hosting.go.Figure, 'write_html', autospec=True) as write:
			hosting.run_hosting_capacity()
		self.assertEqual(list(write.call_args.args[0].data[0].y), [90])
