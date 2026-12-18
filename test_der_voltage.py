"""OpenDSS regressions for REopt dispatch and the island's lead generator."""
import json
import logging
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest

import opendssdirect as dss
from omf.solvers.opendss import check_hosting_capacity_of_single_bus, dssConvert

from microgridup_control import _leadgen_objects
from microgridup_hosting_cap import _build_new_gen_ob_and_shape, _make_full_dss, _mg_phase_and_kv


class DERVoltageTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(temp.name)
		self.logger = logging.getLogger(__name__)
		self.mg = MappingProxyType({'loads': ['demand'], 'gen_bus': 'mg', 'gen_obs_existing': []})
		self.data = MappingProxyType({'MICROGRIDS': {'test': self.mg}})

	def write_circuit(self, nodes, phases, conn='wye'):
		kv = 4.16 if phases > 1 or conn == 'delta' else 4.16 / math.sqrt(3)
		Path('base.dss').write_text(
			'clear\nnew object=circuit.test basekv=4.16 phases=3 bus1=mg pu=1\n'
			f'new object=load.demand bus1=mg{nodes} phases={phases} conn={conn} kv={kv} kw=50 pf=1\n'
			'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n'
		)

	def test_hosting_capacity_trial_injects_requested_kw_on_actual_phases(self):
		for nodes in ('.1.2.3', '.2'):
			with self.subTest(nodes=nodes):
				phases = nodes.count('.')
				Path('base.dss').write_text(
					'clear\nnew object=circuit.test basekv=4.16 phases=3 bus1=source pu=1\n'
					f'new object=line.feeder bus1=source{nodes} bus2=mg{nodes} phases={phases} length=0.01\n'
					f'new object=load.demand bus1=mg{nodes} phases={phases} kw=50 pf=1 kv={4.16 if phases == 3 else 2.4}\n'
					'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n'
				)
				check_hosting_capacity_of_single_bus('base.dss', 'mg', 100)
				self.assertTrue(dss.Solution.Converged())
				self.assertGreater(dss.Generators.First(), 0)
				self.assertEqual(dss.CktElement.NumPhases(), phases)
				self.assertAlmostEqual(-sum(dss.CktElement.Powers()[::2]), 100, delta=0.01)
				self.assertEqual(dss.Error.Description(), '')

	def test_power_delivered_by_generated_dss(self):
		# A nominal 759 kW schedule used to deliver over 1.8 MW at this bus.
		Path('reopt_test').mkdir()
		Path('reopt_test/allOutputData.json').write_text(json.dumps({
			'sizeDiesel1': 900, 'powerDiesel1': [759] * 8760,
			'sizePV1': 100, 'powerPV1': [80] * 8760,
			'sizeWind1': 50, 'powerWind1': [35] * 8760,
			'powerBattery1': 100, 'capacityBattery1': 1000, 'powerBatteryToLoad1': [50] * 8760,
			'powerGridToBattery1': [0] * 8760, 'powerDieselToBattery1': [0] * 8760,
			'powerPVToBattery1': [0] * 8760, 'powerWindToBattery1': [0] * 8760,
		}))
		Path('loads.csv').write_text('demand\n50\n50\n')
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')
		for nodes, phases in (('.2.0', 1), ('.1.3', 2), ('', 3)):
			with self.subTest(phases=phases):
				self.write_circuit(nodes, phases)
				objects, retired = _build_new_gen_ob_and_shape(self.data, 'test', 'base.dss', self.logger)
				_make_full_dss(self.mg, objects, 'base.dss', 'result.dss', retired)
				dss.Text.Command(f'redirect "{Path("result.dss").resolve()}"')
				dss.Text.Command('set mode=yearly stepsize=1h number=1')
				dss.Solution.Solve()
				self.assertTrue(dss.Solution.Converged())
				for device, expected in (
					('generator.fossil', 759), ('generator.solar', 80),
					('generator.wind', 35), ('storage.battery', 50),
				):
					self.assertGreater(dss.Circuit.SetActiveElement(device + '_mg'), 0)
					self.assertEqual(dss.CktElement.NumPhases(), phases)
					self.assertAlmostEqual(-sum(dss.CktElement.Powers()[::2]), expected, delta=0.01)

	def test_island_source_energizes_only_generator_phases_at_nominal_voltage(self):
		for nodes in ('2', '1.3', '1.2.3'):
			with self.subTest(nodes=nodes):
				phases = len(nodes.split('.'))
				self.write_circuit('.' + nodes, phases)
				rating = _mg_phase_and_kv(self.data, 'test', 'base.dss', self.logger)
				switch, source = _leadgen_objects({
					'object': 'generator.fossil_mg', 'bus1': 'mg.' + nodes,
					'phases': str(phases), 'kv': str(rating['kv']),
				})
				dssConvert.treeToDss([switch, source], 'source.dss')
				dss.Text.Command('clear')
				dss.Text.Command('new circuit.island basekv=4.16 bus1=disconnected')
				dss.Text.Command(f'redirect "{Path("source.dss").resolve()}"')
				dss.Solution.Solve()
				self.assertTrue(dss.Solution.Converged())
				dss.Circuit.SetActiveBus('mg')
				self.assertEqual(dss.Bus.Nodes(), [int(n) for n in nodes.split('.')])
				for magnitude in dss.Bus.VMagAngle()[::2]:
					self.assertAlmostEqual(magnitude, 4160 / math.sqrt(3), delta=0.1)

	def test_existing_delta_source_keeps_its_line_to_line_rating(self):
		generator = {
			'object': 'generator.fossil_existing', 'bus1': 'mg.2.3',
			'phases': '1', 'conn': 'delta', 'kv': '4.16',
		}
		original = generator.copy()
		switch, source = _leadgen_objects(generator)
		self.assertEqual(generator, original)
		dssConvert.treeToDss([switch, source], 'source.dss')
		dss.Text.Command('clear')
		dss.Text.Command('new circuit.island basekv=4.16 bus1=disconnected')
		dss.Text.Command(f'redirect "{Path("source.dss").resolve()}"')
		dss.Text.Command('new load.demand phases=1 conn=delta bus1=mg.2.3 kw=100 kv=4.16')
		dss.Solution.Solve()
		self.assertTrue(dss.Solution.Converged())
		dss.Circuit.SetActiveBus('mg')
		self.assertEqual(dss.Bus.Nodes(), [2, 3])
		self.assertAlmostEqual(math.hypot(*dss.Bus.VLL()), 4160, delta=1)

	def test_single_phase_delta_load_uses_both_explicit_nodes(self):
		self.write_circuit('.1.3', 1, 'delta')
		rating = _mg_phase_and_kv(self.data, 'test', 'base.dss', self.logger)
		self.assertEqual(rating['phases'], ['1', '3'])
		self.assertAlmostEqual(rating['kv'], 4.16)

	def test_missing_bus_does_not_write_a_bogus_kv(self):
		self.write_circuit('.1.2.3', 3)
		data = MappingProxyType({'MICROGRIDS': {'test': dict(self.mg, gen_bus='unknown')}})
		with self.assertRaisesRegex(ValueError, 'unknown'):
			_mg_phase_and_kv(data, 'test', 'base.dss', self.logger)
