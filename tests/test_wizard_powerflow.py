"""Exercise Circuit Builder output in OpenDSS, including the solved power."""
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import opendssdirect as dss

import microgridup_gui as gui


class WizardPowerFlowTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(temp.name)
		dss.Basic.DataPath(temp.name)
		root = patch.object(gui.microgridup, 'MGU_DIR', temp.name)
		root.start()
		self.addCleanup(root.stop)
		self.elements = [
			{'type': 'substation', 'name': 'north', 'basekv': 2.4},
			{'type': 'feeder', 'name': 'main', 'parent': 'north'},
			{'type': 'load', 'name': 'hospital', 'parent': 'main', 'kw': 200},
		]

	def build(self):
		return Path(gui.wizard_to_dss('example', 42, -71, self.elements, True, 'true'))

	def solve(self):
		dss.Text.Command(f'redirect "{self.build()}"')
		dss.Solution.Solve()
		self.assertTrue(dss.Solution.Converged())

	def test_feeder_impedance_and_delivered_power(self):
		self.solve()
		dss.Lines.Name('main')
		self.assertAlmostEqual(dss.Lines.R1() * dss.Lines.Length(), 0.058 * 1.333)
		self.assertAlmostEqual(dss.Lines.X1() * dss.Lines.Length(), 0.1206 * 1.333)
		dss.Circuit.SetActiveBus('main_end')
		self.assertAlmostEqual(dss.Bus.kVBase() * math.sqrt(3), 2.4)
		for voltage in dss.Bus.puVmagAngle()[::2]:
			self.assertTrue(0.97 < voltage < 1)
		dss.Loads.Name('hospital')
		self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), 200, delta=0.1)
		self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), 660, delta=0.1)

	def test_meter_power_factor_scales_reactive_power_with_load(self):
		self.elements[2]['pf'] = .95
		self.elements.append({'type': 'load', 'name': 'clinic', 'parent': 'main', 'kw': 20, 'pf': '0.80'})
		self.solve()
		for name, kw, pf in [('hospital', 200, .95), ('clinic', 20, .8)]:
			with self.subTest(load=name):
				dss.Loads.Name(name)
				self.assertAlmostEqual(dss.Loads.PF(), pf)
				self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), kw * math.tan(math.acos(pf)), delta=.1)

	def test_legacy_load_can_override_reactive_power(self):
		self.elements[2]['kvar'] = '37.5'
		self.solve()
		dss.Loads.Name('hospital')
		self.assertAlmostEqual(dss.Loads.kvar(), 37.5)

	def test_invalid_reactive_power_leaves_previous_circuit_intact(self):
		path = self.build()
		saved = path.read_bytes()
		for values in [{'pf': v} for v in [0, -1, 1.01, 'nan', None, True, 'bad']] + [
				{'kvar': 'inf'}, {'kvar': -1}, {'pf': .95, 'kvar': 30}]:
			with self.subTest(values=values), patch.dict(self.elements[2], values):
				with self.assertRaisesRegex(ValueError, 'hospital'):
					self.build()
				self.assertEqual(path.read_bytes(), saved)

	def test_each_feeder_uses_its_own_substation_voltage(self):
		# A saved circuit may list children before their parents.
		self.elements.extend([
			{'type': kind, 'name': name, 'parent': 'spur', 'kw': 10, 'kwh': 40}
			for kind, name in [('load', 'office'), ('solar', 'roof'), ('wind', 'turbine'),
			                   ('battery', 'backup'), ('fossil', 'diesel')]
		])
		self.elements.extend([
			{'type': 'feeder', 'name': 'spur', 'parent': 'south'},
			{'type': 'substation', 'name': 'south', 'basekv': '13.8'},
		])
		self.solve()
		for bus, kv in [('main_end', 2.4), ('spur_end', 13.8), ('south_bus', 13.8)]:
			self.assertGreaterEqual(dss.Circuit.SetActiveBus(bus), 0)
			self.assertAlmostEqual(dss.Bus.kVBase() * math.sqrt(3), kv)
		for obj in ['load.office', 'generator.solar_roof_existing', 'generator.wind_turbine_existing',
		            'generator.fossil_diesel_existing', 'storage.battery_backup_existing']:
			with self.subTest(obj=obj):
				self.assertGreaterEqual(dss.Circuit.SetActiveElement(obj), 0)
				self.assertAlmostEqual(float(dss.Properties.Value('kv')), 13.8)
		dss.Loads.Name('hospital')
		self.assertAlmostEqual(dss.Loads.kV(), 2.4)

	def test_invalid_source_or_parent_leaves_previous_circuit_intact(self):
		path = self.build()
		saved = path.read_bytes()
		for index, key, value in [(0, 'basekv', v) for v in [0, -1, 'nan', 'inf', None, 'bad']] + [
				(1, 'parent', 'missing_station'), (2, 'parent', 'missing_feeder')]:
			with self.subTest(index=index, value=value), patch.dict(self.elements[index], {key: value}):
				with self.assertRaises(ValueError):
					self.build()
				self.assertEqual(path.read_bytes(), saved)

	def test_substation_named_source_round_trips_through_hosting(self):
		# OpenDSS creates Vsource.source with the circuit. A second "new"
		# is a duplicate definition, which strict hosting trials reject.
		self.elements[0].update(name='SOURCE', basekv=12.47)
		self.elements[1]['parent'] = 'SOURCE'
		path = self.build()
		gui.dssConvert.dssToOmd(str(path), 'model.omd')
		gui.dssConvert.treeToDss(gui.dssConvert.omdToTree('model.omd'), 'roundtrip.dss')
		dss.Text.Command(f'redirect "{Path("roundtrip.dss").resolve()}"')
		dss.Solution.Solve()
		self.assertTrue(dss.Solution.Converged())
		dss.Loads.Name('hospital')
		self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), 200, delta=.1)
		self.assertEqual(gui.microgridup_validation.get_suggested_outage_locations('roundtrip.dss'), ['main'])

	def test_ambiguous_parent_names_do_not_replace_a_saved_circuit(self):
		path = self.build()
		saved = path.read_bytes()
		for duplicate in [{'type': 'substation', 'name': 'NORTH', 'basekv': 12.47},
				{'type': 'feeder', 'name': 'MAIN', 'parent': 'north'}]:
			with self.subTest(duplicate=duplicate), self.assertRaisesRegex(ValueError, 'duplicate'):
				gui.wizard_to_dss('example', 42, -71, self.elements + [duplicate], True, 'true')
			self.assertEqual(path.read_bytes(), saved)
