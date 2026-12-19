"""Check the same meter set, tariffs and operating assumptions used in the model."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import opendssdirect as dss

import microgridup
import microgridup_validation as validation


class SiteInputTests(unittest.TestCase):
	def setUp(self):
		t = TemporaryDirectory()
		self.addCleanup(t.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(t.name)
		Path('circuit.dss').write_text(
			'new circuit.f bus1=src basekv=12.47\n'
			'new line.sw bus1=src bus2=site\n'
			'new load.clinic bus1=site kw=30\nnew load.spare bus1=site kw=50\n'
			'new load.004 bus1=src kw=5\nmakebuslist\nsetbusxy bus=site x=-71 y=42\n')
		self.loads = Path('loads.csv')
		self.loads.write_text('Clinic,spare,004,unused\n' + '30,50,5,1000\n' * 8760)
		self.overrides = {}
		self.mg = dict(loads=['clinic'], gen_bus='site', switch='sw',
			parameter_overrides={'reopt_inputs': self.overrides})
		self.settings = dict(energyCost=.1, demandCost=10, dieselMax=100, minGenLoading=.3, solar=True)
		self.data = dict(MICROGRIDS={'east': self.mg}, CRITICAL_LOADS=['clinic'], QSTS_STEPS='24',
			BASE_DSS='circuit.dss', LOAD_CSV='loads.csv', LOAD_GROWTH_SPECIFIC={},
			ADDITIONAL_LOADSHAPE_CSV=None, OUTAGE_CSV=None, FAULTED_LINES=[], REOPT_INPUTS=self.settings)

	@patch.object(microgridup, 'PROJ_DIR', 'projects')
	def test_invalid_numbers_fail_before_writing_project_files(self):
		project = dict(self.data, MODEL_DIR='west', DESCRIPTION='', singlePhaseRelayCost='5',
			threePhaseRelayCost='15', LOAD_GROWTH_PERCENT=0, ADDITIONAL_LOADSHAPE_METER='')
		for key, value, message in [('QSTS_STEPS', 1.5, 'Interconnection'), ('QSTS_STEPS', True, 'Interconnection'),
				('singlePhaseRelayCost', True, 'singlePhaseRelayCost'), ('threePhaseRelayCost', 'inf', 'threePhaseRelayCost')]:
			with self.subTest(key=key), self.assertRaisesRegex(ValueError, message):
				microgridup.main({**project, key: value})
		self.assertFalse(Path('projects').exists())
		self.assertEqual(validation.interconnection_steps('480'), 480)
		self.assertEqual(validation.relay_cost('1.25', 'singlePhaseRelayCost'), 1.25)

	def test_site_includes_unassigned_active_loads_only(self):
		for command, kw in [('disable load.spare', 35), ('enable load.spare', 85),
				('open load.spare 1', 35), ('close load.spare 1', 85)]:
			with self.subTest(command=command):
				with open('circuit.dss', 'a') as circuit:
					circuit.write(command + '\n')
				validation.raise_for_invalid_inputs(self.data)
				site = validation.read_project_loads()
				self.assertEqual(site.sum().sum(), kw * 8760)
				self.assertIn('004', site.columns)
				warnings = validation.get_input_warnings(self.data)
				self.assertTrue(any('unused' in w for w in warnings))
				self.assertEqual(len(validation.read_meter_loads(self.loads).columns), 4)

	def test_one_validation_pass_reads_the_year_and_circuit_once(self):
		Path('extra.csv').write_text('1\n' * 8760)
		self.data.update(ADDITIONAL_LOADSHAPE_CSV='extra.csv', ADDITIONAL_LOADSHAPE_METER='Clinic',
			LOAD_GROWTH_SPECIFIC={'Clinic': 3})
		expected = validation.get_input_warnings(self.data)
		with patch.object(validation.dssConvert, 'dssToOmd', wraps=validation.dssConvert.dssToOmd) as circuit, \
				patch.object(validation, 'read_meter_loads', wraps=validation.read_meter_loads) as meters:
			self.assertEqual(validation.raise_for_invalid_inputs(self.data, include_warnings=True), expected)
			circuit.assert_called_once()
			meters.assert_called_once()
		# A later edit under the same filename must be rechecked.
		self.loads.write_text('Clinic,spare,004,unused\n30,50,5,1000\n')
		with self.assertRaisesRegex(ValueError, '8760'):
			validation.raise_for_invalid_inputs(self.data, include_warnings=True)

	def test_blank_rows_cannot_shift_hourly_values(self):
		self.loads.write_text('Clinic,004\n' + '5,2\n' * 5 + '\n' + '5,2\n' * 8755)
		with self.assertRaisesRegex(ValueError, 'line 7'):
			validation.raise_for_invalid_loads_csv(self.loads, self.data['MICROGRIDS'])
		self.loads.write_text('Clinic,004\n' + '5,2\n' * 8760)
		Path('extra.csv').write_text('\n' + '3\n' * 8760)
		with self.assertRaisesRegex(ValueError, 'line 1'):
			validation.raise_for_invalid_additional_loadshape('extra.csv', 'Clinic', self.loads)

	def test_bad_technology_overrides_fail_before_sizing(self):
		for key, value in [('minGenLoading', 30), ('dieselMin', 101), ('solar', 'off'),
				('batterySocMinFraction', -1), ('fuelAvailable', float('inf')), ('batteryPowerCost', -25),
				('analysisYears', 1.5), ('outageDuration', 8761), ('solarItcPercent', 26),
				('dieselCO2Factor', -1), ('dieselMacrsOptionYears', 15), ('windMacrsOptionYears', 10),
				('omCostEscalator', float('nan')), ('discountRate', -1)]:
			with self.subTest(key=key):
				self.overrides.clear()
				self.overrides[key] = value
				with self.assertRaisesRegex(ValueError, f'east.*{key}'):
					validation.raise_for_invalid_inputs(microgridup.get_immutable_dict(self.data))
		self.overrides.clear()
		self.overrides.update(dieselMin=101, fossil=False, solar=False, batterySocMinFraction=0)
		validation.raise_for_invalid_inputs(self.data)

	def test_storage_minimum_needs_both_power_and_energy(self):
		self.settings.update(battery=True, batteryPowerMax=10, batteryCapacityMax=100)
		for minimum, maximum in [('batteryPowerMin', 'batteryCapacityMax'), ('batteryCapacityMin', 'batteryPowerMax')]:
			self.overrides.clear()
			self.overrides.update({minimum: 3, maximum: 0})
			with self.assertRaisesRegex(ValueError, f'east.*{minimum}.*{maximum}'):
				validation.raise_for_invalid_run_inputs(self.data)
			self.overrides['battery'] = False
			validation.raise_for_invalid_run_inputs(self.data)

	def test_generation_bus_coordinates_are_geographic(self):
		omd = validation.dssConvert.dssToOmd('circuit.dss', '', RADIUS=0, write_out=False)
		site = next(ob for ob in omd.values() if ob['object'] == 'bus' and ob['name'] == 'site')
		for lat, lon in [(91, 0), (0, 'inf'), ('nan', 1), ('', -70), (42, -181)]:
			site.update(latitude=lat, longitude=lon)
			with self.assertRaisesRegex(ValueError, 'site.*coordinates'):
				validation.raise_for_invalid_gen_buses(self.data['MICROGRIDS'], omd)
		site.update(latitude=42, longitude=0)
		validation.raise_for_invalid_gen_buses(self.data['MICROGRIDS'], omd)

	def test_live_source_on_load_side_prevents_islanding(self):
		# Opening the only feeder line does not isolate a second utility feed.
		base = ('new circuit.f bus1=src basekv=12.47\n'
			'new line.sw bus1=src bus2=site\nnew load.clinic bus1=site kv=12.47 kw=30 pf=1\n'
			'new vsource.second bus1=site basekv=12.47\n')
		for command, energized in [('', True), ('disable vsource.second', False),
				('edit vsource.second en=no', False),
				('open vsource.second 1', False), ('open vsource.second 2', False),
				('edit vsource.second enabled=no', False), ('edit vsource.second bus1=src', False),
				('disable vsource.second\nedit vsource.second bus1=site', False),
				('open vsource.second 1\nclose vsource.second 1', True)]:
			with self.subTest(command=command):
				text = base + command + '\n'
				engine = dss.NewContext()
				engine.Text.Commands(text + 'open line.sw 1\nsolve')
				self.assertTrue(engine.Solution.Converged())
				engine.Circuit.SetActiveElement('load.clinic')
				self.assertEqual(engine.CktElement.VoltagesMagAng()[0] > 7000, energized)
				tree = validation.dssConvert.dssToTree(text, is_path=False)
				omd = validation.dssConvert.evilDssTreeToGldTree(tree)
				if energized:
					with self.assertRaisesRegex(ValueError, 'clinic.*connected to the substation'):
						validation.raise_for_invalid_switches(self.data['MICROGRIDS'], omd)
				else:
					validation.raise_for_invalid_switches(self.data['MICROGRIDS'], omd)

	def test_disabled_main_source_cannot_be_replaced_by_a_graph_root(self):
		with Path('circuit.dss').open('a') as circuit:
			circuit.write('disable vsource.source\n')
		with self.assertRaisesRegex(ValueError, 'clinic.*substation'):
			validation.raise_for_invalid_inputs(self.data)

	def test_rates_cannot_use_boolean_or_out_of_range_inputs(self):
		for bad in [True, 10 ** 400]:
			with self.assertRaisesRegex(ValueError, 'finite'):
				validation.raise_for_invalid_rates(dict(self.settings, energyCost=bad), {})
			self.assertFalse(validation._is_number(bad))

	def test_invalid_relay_cost_cannot_reduce_capital(self):
		self.mg['parameter_overrides']['singlePhaseRelayCost'] = -100
		with self.assertRaisesRegex(ValueError, 'east.*singlePhaseRelayCost'):
			validation.raise_for_invalid_run_inputs(self.data)

	def test_custom_demand_units_and_lookback(self):
		schedule = [[0] * 24] * 12
		rate = dict(energyratestructure=[[{'rate': .12}]], energyweekdayschedule=schedule,
			energyweekendschedule=schedule, flatdemandstructure=[[{'rate': 40}]], flatdemandmonths=[0] * 12,
			demandratestructure=[[{'rate': 8}]], demandweekdayschedule=schedule, demandweekendschedule=schedule)
		for key, value in [('demandrateunit', 'kVA'), ('flatdemandunit', 'kVA'),
				('lookbackpercent', 75), ('lookbackmonths', [1, 0, 0]), ('lookbackmonths', [2] * 12), ('lookbackrange', -1)]:
			with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
				validation.raise_for_invalid_urdb_response(json.dumps({**rate, key: value}))
		rate.update(demandrateunit='kW', flatdemandunit='kW', lookbackpercent=.75, lookbackmonths=[True, False] * 6)
		validation.raise_for_invalid_urdb_response(json.dumps(rate))

	def test_outages_require_unambiguous_time_zones(self):
		path = Path('outages.csv')
		for zone in ['PDT', 'EST', 'UTC', '+00:00']:
			path.write_text('ComponentAff,Start,Finish,Duration_min,Meters Affected\n'
				f'sw,2022-11-06 01:30 {zone},2022-11-06 02:30 {zone},60,clinic\n')
			if zone in ['UTC', '+00:00']:
				validation.raise_for_invalid_outages_csv(path)
			else:
				with self.assertRaisesRegex(ValueError, 'time zone'):
					validation.raise_for_invalid_outages_csv(path)
