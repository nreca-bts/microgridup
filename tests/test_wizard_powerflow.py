"""Exercise Circuit Builder output in OpenDSS, including the solved power."""
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest
from unittest.mock import patch

import opendssdirect as dss

import microgridup_gui as gui
from microgridup_hosting_cap import _make_full_dss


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
		path = self.build()
		dss.Text.Command(f'redirect "{path}"')
		dss.Solution.Solve()
		self.assertTrue(dss.Solution.Converged())
		return path

	def test_feeder_impedance_and_delivered_power(self):
		self.solve()
		dss.Lines.Name('main')
		self.assertEqual(dss.CktElement.NormalAmps(), 400)
		self.assertEqual(dss.CktElement.EmergAmps(), 600)
		self.assertAlmostEqual(dss.Lines.R1() * dss.Lines.Length(), 0.058 * 1.333)
		self.assertAlmostEqual(dss.Lines.X1() * dss.Lines.Length(), 0.1206 * 1.333)
		dss.Circuit.SetActiveBus('main_end')
		self.assertAlmostEqual(dss.Bus.kVBase() * math.sqrt(3), 2.4)
		for voltage in dss.Bus.puVmagAngle()[::2]:
			self.assertTrue(0.97 < voltage < 1)
		dss.Loads.Name('hospital')
		self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), 200, delta=0.1)
		self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), 200 * math.tan(math.acos(.95)), delta=0.1)

	def test_feeder_length_and_ratings_survive_hosting_conversion(self):
		self.elements[1].update(lengthFt='2500.5', normalAmps=650)
		self.elements.append({'type': 'feeder', 'name': 'spur', 'parent': 'north', 'normalAmps': '125'})
		path = self.build()
		gui.dssConvert.dssToOmd(str(path), 'model.omd')
		gui.dssConvert.treeToDss(gui.dssConvert.omdToTree('model.omd'), 'roundtrip.dss')
		for circuit in (path, Path('roundtrip.dss')):
			dss.Text.Command(f'redirect "{circuit.resolve()}"')
			for name, length_kft, amps in [('main', 2.5005, 650), ('spur', 1.333, 125)]:
				with self.subTest(circuit=circuit, feeder=name):
					dss.Lines.Name(name)
					self.assertAlmostEqual(dss.Lines.R1() * dss.Lines.Length(), 0.058 * length_kft)
					self.assertAlmostEqual(dss.Lines.X1() * dss.Lines.Length(), 0.1206 * length_kft)
					self.assertEqual(dss.CktElement.NormalAmps(), amps)
					self.assertEqual(dss.CktElement.EmergAmps(), 1.5 * amps)

	def test_invalid_feeder_properties_do_not_replace_the_saved_circuit(self):
		path = self.build()
		saved = path.read_bytes()
		self.elements[1].update(lengthFt=1333, normalAmps=400)
		self.assertEqual(self.build().read_bytes(), saved)
		for key in ('lengthFt', 'normalAmps'):
			for value in [None, True, 'nan', 'inf', 'bad', '', 0, -1]:
				with self.subTest(key=key, value=value), patch.dict(self.elements[1], {key: value}):
					with self.assertRaisesRegex(ValueError, 'Feeder "main"'):
						self.build()
					self.assertEqual(path.read_bytes(), saved)

	def test_meter_power_factors_and_kvar_at_peak_and_half_load(self):
		# Include the 35 kW example that previously received 660 kvar by default.
		ratings = {
			'library': ({'kw': 35}, 11.50394),
			'pump': ({'kw': '40', 'pf': '.8'}, 30),
			'leading': ({'kw': 20, 'pf': -.8}, -15),
			'unity': ({'kw': 15, 'pf': 1}, 0),
			'measured': ({'kw': 35, 'kvar': '12'}, 12),
			'capacitive': ({'kw': 10, 'kvar': -1.5}, -1.5),
			'idle': ({'kw': 0, 'pf': .95}, 0),
		}
		self.elements[2:] = [dict(type='load', name=name, parent='main', **rating)
			for name, (rating, _) in ratings.items()]

		def check_power(scale):
			for name, (rating, kvar) in ratings.items():
				with self.subTest(name=name, scale=scale):
					dss.Loads.Name(name)
					powers = dss.CktElement.Powers()
					self.assertAlmostEqual(sum(powers[::2]), float(rating['kw']) * scale, delta=.01)
					self.assertAlmostEqual(sum(powers[1::2]), kvar * scale, delta=.01)

		path = self.solve()
		check_power(1)
		# OpenDSS UseActual load shapes need the matching reactive profile.
		row = ','.join(str(float(rating['kw']) / 2) for rating, _ in ratings.values())
		Path('loads.csv').write_text(','.join(ratings) + '\n' + row + '\n')
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')
		_make_full_dss(MappingProxyType({'gen_obs_existing': []}), [], str(path), 'hourly.dss')
		dss.Text.Command(f'redirect "{Path("hourly.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		dss.Solution.Solve()
		self.assertTrue(dss.Solution.Converged())
		check_power(.5)

	def test_invalid_load_rating_leaves_previous_circuit_intact(self):
		path = self.build()
		saved = path.read_bytes()
		invalid = [{key: value} for key in ('kw', 'pf', 'kvar')
			for value in (None, True, 'bad', '', 'inf', 'nan')]
		invalid.extend([{'kw': -1}, {'pf': 0}, {'pf': 1.01}, {'pf': -1.01},
			{'pf': .9, 'kvar': 12}, {'kw': 0, 'kvar': 2}])
		for rating in invalid:
			with self.subTest(rating=rating), patch.dict(self.elements[-1], rating):
				with self.assertRaisesRegex(ValueError, 'hospital'):
					self.build()
				self.assertEqual(path.read_bytes(), saved)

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
		for values in [{'pf': v} for v in [0, -1.01, 1.01, 'nan', None, True, 'bad']] + [
				{'kvar': 'inf'}, {'kvar': 'NaN'}, {'pf': .95, 'kvar': 30}]:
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
		self.assertAlmostEqual(dss.Loads.PF(), .95)
		self.assertEqual(gui.microgridup_validation.get_suggested_outage_locations('roundtrip.dss'), ['main'])

	def test_ambiguous_parent_names_do_not_replace_a_saved_circuit(self):
		path = self.build()
		saved = path.read_bytes()
		for duplicate in [{'type': 'substation', 'name': 'NORTH', 'basekv': 12.47},
				{'type': 'feeder', 'name': 'MAIN', 'parent': 'north'}]:
			with self.subTest(duplicate=duplicate), self.assertRaisesRegex(ValueError, 'duplicate'):
				gui.wizard_to_dss('example', 42, -71, self.elements + [duplicate], True, 'true')
			self.assertEqual(path.read_bytes(), saved)
