"""Check fresh and cached REopt reports with storage excluded from the solve."""
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest

import pandas as pd

import microgridup_design as design
from tests.smoke_design import _check_lehigh_design
from tests.test_reopt_cache import write_solved_profiles


class InventoryTests(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(temp.name)
		self.folder = Path('reopt_east')
		self.folder.mkdir()
		self.inputs = dict(outage_start_hour=1, outageDuration=48, minGenLoading=0,
			dieselOnlyRunsDuringOutage=True, fuelAvailable=10000, genExisting=0, dieselMin=0, dieselMax=350,
			solarExisting=0, solarMin=0, solarMax=0, windExisting=0, windMin=0, windMax=0,
			batteryKwExisting=79, batteryKwhExisting=307, batteryPowerMin=0, batteryPowerMax=0,
			batteryCapacityMin=0, batteryCapacityMax=0, loadShape='300\n' * 8760, criticalLoadShape='200\n' * 8760,
			latitude=30.287013, longitude=-84.072993, dieselCO2Factor=24.1, value_of_lost_load=100)
		for key in ('loadShape', 'criticalLoadShape'):
			(self.folder / (key + '.csv')).write_text(self.inputs[key])
		self.save('allInputData', self.inputs)
		write_solved_profiles(self.folder)
		self.out = self.read('allOutputData')
		# Pinned OMF only passes the inventory through when REopt includes ElectricStorage.
		del self.out['batteryKwExisting1'], self.out['batteryKwhExisting1']
		self.out.update(powerBattery1=0, capacityBattery1=0,
			powerGenerationData1='[]', solarData1='[]', windData1='[]', dieselData1='[]')
		self.save('allOutputData', self.out)

	def save(self, name, data):
		(self.folder / (name + '.json')).write_text(json.dumps(data))

	def read(self, name):
		return json.loads((self.folder / (name + '.json')).read_text())

	def test_fresh_and_cached_disabled_storage_keep_inventory_without_buying_it(self):
		result = self.read('results')
		for power, energy in ((0, 0), (0, 400), (100, 0)):
			self.inputs.update(batteryPowerMax=power, batteryCapacityMax=energy)
			self.save('allInputData', self.inputs)
			for cache in (False, True):
				with self.subTest(power=power, energy=energy, cache=cache):
					self.save('allOutputData', self.out)
					if cache:
						self.assertTrue(design._reopt_cache_matches(self.folder, self.inputs))
					else:
						design._raise_for_failed_reopt_run(str(self.folder))
					sizes = design.microgridup_hosting_cap._get_gen_ob_from_reopt(str(self.folder))
					self.assertEqual((sizes['battery_pow_existing'], sizes['battery_cap_existing']), (79, 307))
					self.assertEqual((sizes['battery_pow_new'], sizes['battery_cap_new']), (0, 0))
					self.assertEqual(self.read('results'), result)
		design._microgrid_design_output(str(self.folder), logging.getLogger(__name__))
		for path in (Path('user_warnings.txt'), self.folder / 'cleanMicrogridDesign.html'):
			self.assertIn('79 kW / 307 kWh', path.read_text())

	def test_bad_reports_are_neither_repaired_nor_reused(self):
		for overrides in (dict(batteryKwExisting1=100), dict(batteryKwhExisting1=100),
				dict(powerBattery1=2), dict(powerBatteryToLoad1=[1.] * 8760), dict(savings1=50000)):
			with self.subTest(fields=list(overrides)):
				out = dict(self.out, **overrides)
				self.save('allOutputData', out)
				self.assertFalse(design._reopt_cache_matches(self.folder, self.inputs))
				with self.assertRaises(design.ReoptRunError):
					design._raise_for_failed_reopt_run(str(self.folder))
				self.assertEqual(self.read('allOutputData'), out)

	def test_missing_inventory_with_storage_enabled_is_still_an_error(self):
		self.inputs.update(batteryPowerMax=100, batteryCapacityMax=400)
		self.save('allInputData', self.inputs)
		self.assertFalse(design._reopt_cache_matches(self.folder, self.inputs))
		with self.assertRaisesRegex(design.ReoptRunError, 'batteryKwExisting1'):
			design._raise_for_failed_reopt_run(str(self.folder))

	def test_lehigh_smoke_test_checks_dispatch_even_when_solver_times_out(self):
		self.out['solverStatus1'] = 'timed-out'
		self.save('allOutputData', self.out)
		result = self.read('results')
		result['status'] = 'timed-out'
		self.save('results', result)
		design._raise_for_failed_reopt_run(str(self.folder))
		Path('loads.csv').write_text('critical,other\n' + '200,100\n' * 8760)
		data = dict(MICROGRIDS={'east': dict(loads=['critical', 'other'])},
			CRITICAL_LOADS=['critical'], REOPT_INPUTS=self.inputs)
		model = self.read('REoptInputs')
		model['s']['electric_load'] = {'loads_kw': [300] * 8760}
		_check_lehigh_design(data, 'east', model, result)
		with self.assertRaises(AssertionError):
			_check_lehigh_design(data, 'east', model, dict(result, status='optimal'))
		result['Generator']['electric_to_load_series_kw'][0] = 0
		with self.assertRaises(AssertionError):
			_check_lehigh_design(data, 'east', model, result)

	def test_other_site_or_cost_assumptions_cannot_be_reused(self):
		self.save('allOutputData', dict(self.out, batteryKwExisting1=79, batteryKwhExisting1=307))
		model = self.read('REoptInputs')
		scenario = model['s']
		scenario.update(site=dict(latitude=30.287013, longitude=-84.072993), financial=dict(value_of_lost_load_per_kwh=100))
		scenario['generator']['emissions_factor_lb_CO2_per_gal'] = 24.1
		self.save('REoptInputs', model)
		self.assertTrue(design._reopt_cache_matches(self.folder, self.inputs))
		for group, key in (('site', 'latitude'), ('site', 'longitude'), ('financial', 'value_of_lost_load_per_kwh'),
				('generator', 'emissions_factor_lb_CO2_per_gal')):
			with self.subTest(setting=key):
				scenario[group][key] += 1
				self.save('REoptInputs', model)
				scenario[group][key] -= 1
				self.assertFalse(design._reopt_cache_matches(self.folder, self.inputs))
				with self.assertRaisesRegex(design.ReoptRunError, key):
					design._raise_for_failed_reopt_run(str(self.folder))


class PeakWindowTests(unittest.TestCase):
	def test_zero_based_window_uses_first_peak_and_respects_year_boundaries(self):
		series = pd.Series([1, 2, 5, 5, 2, 1], index=range(10, 16))
		self.assertEqual(design._peak_outage_start(series, 3), 1)
		self.assertEqual(design._peak_outage_start(series, 4), 0)
		self.assertEqual(design._peak_outage_start([5, 2, 1], 2), 0)
		self.assertEqual(design._peak_outage_start([1, 2, 5], 2), 1)
		for duration in (0, 4):
			with self.assertRaises(ValueError):
				design._peak_outage_start([1, 2, 5], duration)
