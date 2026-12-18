"""Exercise REopt equipment limits and the boundary between grid and outage operation."""
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest

import microgridup_design as design
from tests.test_reopt_cache import write_solved_profiles


class SizingLimitTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		self.folder = Path('reopt_east')
		self.folder.mkdir()
		self.inputs = dict(outage_start_hour=8758, outageDuration=3, minGenLoading=.3,
			dieselOnlyRunsDuringOutage=True, fuelAvailable=10, genExisting=2, dieselMin=0, dieselMax=8,
			solarExisting=0, solarMin=0, solarMax=0, windExisting=0, windMin=0, windMax=0,
			batteryKwExisting=0, batteryKwhExisting=0, batteryPowerMin=0, batteryPowerMax=0,
			batteryCapacityMin=0, batteryCapacityMax=0, loadShape='10\n' * 8760,
			criticalLoadShape='10\n' * 8758 + '0\n1\n')
		for key in ('loadShape', 'criticalLoadShape'):
			(self.folder / (key + '.csv')).write_text(self.inputs[key])
		self.save('allInputData', self.inputs)
		write_solved_profiles(self.folder)
		self.results = json.loads((self.folder / 'results.json').read_text())
		self.outputs = json.loads((self.folder / 'allOutputData.json').read_text())

	def save(self, name, data):
		(self.folder / (name + '.json')).write_text(json.dumps(data))

	def verify(self, status='optimal', error=None):
		self.results['status'] = self.outputs['solverStatus1'] = status
		self.save('results', self.results)
		self.save('allOutputData', self.outputs)
		self.save('allInputData', self.inputs)
		self.assertEqual(design._reopt_cache_matches(self.folder, self.inputs), error is None)
		if error:
			with self.assertRaisesRegex(design.ReoptRunError, error):
				design._raise_for_failed_reopt_run(str(self.folder))
		else:
			design._raise_for_failed_reopt_run(str(self.folder))

	def test_optimal_status_cannot_hide_grid_supply_during_an_outage(self):
		self.verify()
		self.results['ElectricUtility']['electric_to_load_series_kw'][-1] = 1
		self.verify(error='Grid imports')

	def test_generator_limit_applies_to_new_power(self):
		self.verify('timed-out')  # 2 kW existing plus 8 kW new.
		self.inputs['dieselMax'] = 7
		self.verify('timed-out', 'outside the requested range')

	def test_pv_additions_wind_ceiling_and_total_storage_limits(self):
		self.inputs.update(solarExisting=5, solarMin=2, solarMax=3, windExisting=4, windMax=2,
			batteryPowerMax=8, batteryCapacityMax=12)
		self.results.update(PV=dict(size_kw=7), Wind=dict(size_kw=6), ElectricStorage=dict(size_kw=8, size_kwh=12))
		design._validate_sizes(self.inputs, self.results)
		for tech, key, value in (('PV', 'size_kw', 6), ('Wind', 'size_kw', 7),
				('ElectricStorage', 'size_kw', 9), ('ElectricStorage', 'size_kwh', 13)):
			with self.subTest(technology=tech, field=key), self.assertRaisesRegex(ValueError, tech):
				design._validate_sizes(self.inputs, dict(self.results, **{tech: {**self.results[tech], key: value}}))

	def test_fuel_must_match_report_and_dispatch(self):
		self.outputs['fuelUsedDiesel1'] = 0
		self.verify('timed-out', 'fuel use does not match')
		self.results['Generator']['annual_fuel_consumption_gal'] = 0
		self.verify('timed-out', 'fuel use is inconsistent')

	def test_no_reported_battery_capacity_with_storage_disabled(self):
		self.outputs['capacityBattery1'] = 100
		self.verify(error='Battery capacity does not match')

	def test_grid_connected_generation_respects_operating_rules(self):
		self.results['Generator']['electric_to_load_series_kw'][0] = self.outputs['powerDiesel1'][0] = 1
		self.results['ElectricUtility']['electric_to_load_series_kw'][0] -= 1
		self.results['Generator']['annual_fuel_consumption_gal'] = self.outputs['fuelUsedDiesel1'] = .92
		self.verify(error='Outage-only generator')
		self.inputs['dieselOnlyRunsDuringOutage'] = False
		self.verify(error='below minimum loading')
		self.inputs['minGenLoading'] = .1
		self.verify()

	def test_low_outage_loading_warns_on_last_hour_without_counting_stopped_hours(self):
		self.outputs.update(powerGenerationData1='[]', solarData1='[]', windData1='[]', dieselData1='[]')
		self.verify('timed-out')
		design._microgrid_design_output(str(self.folder), logging.getLogger(__name__))
		for path in (self.folder / 'cleanMicrogridDesign.html', Path('user_warnings.txt')):
			text = path.read_text()
			self.assertIn('east reached the REopt time limit', text)
			self.assertIn('30% minimum (3.00 kW) in 1 of 3 outage hours, reaching 1.000 kW', text)
		self.inputs['minGenLoading'] = 0
		self.assertIsNone(design._generator_loading_warning(self.inputs, self.outputs))

	def test_no_phantom_outage_in_economic_benchmark(self):
		self.inputs.update(outage_start_hour=0, outageDuration=0)
		self.verify(error='outage differs')
