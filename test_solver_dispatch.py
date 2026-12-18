"""Verify dispatch and power-flow data for time-limited REopt designs."""
import unittest

import numpy as np

from microgridup_design import _validate_dispatch


def series(*values):
	return list(values) + [0.] * (8760 - len(values))


class IncumbentBatteryTests(unittest.TestCase):
	def setUp(self):
		# Charge from the grid for one hour, then island for one hour.
		self.inputs = dict(outage_start_hour=2, outageDuration=1, batterySocMinFraction=0.2)
		self.scenario = {'storage': {'attr': {'ElectricStorage': dict(soc_init_fraction=.5,
			charge_efficiency=.9, grid_charge_efficiency=.8, discharge_efficiency=.9)}}}
		self.load = np.array(series(2, 10))
		self.critical = np.array(series(1, 3.6))
		self.storage = dict(size_kw=5, size_kwh=10, storage_to_load_series_kw=series(0, 3.6),
			soc_series_fraction=[.9] + [.5] * 8759)
		self.grid = dict(electric_to_load_series_kw=series(2), electric_to_storage_series_kw=series(5))
		self.outputs = dict(powerBattery1=5, capacityBattery1=10,
			powerBatteryToLoad1=series(0, 3.6), powerGridToBattery1=series(5))

	def validate(self):
		_validate_dispatch(self.inputs, dict(ElectricStorage=self.storage, ElectricUtility=self.grid),
			self.outputs, self.scenario, self.load, self.critical)

	def test_usable_storage(self):
		self.validate()

	def test_soc_uses_rounded_energy_capacity(self):
		# The solver fills 1.503 kWh, but returns 1.50 kWh and reports
		# stored energy divided by that rounded size. 1.503 / 1.50 = 1.002.
		self.outputs['capacityBattery1'] = self.storage['size_kwh'] = 1.5
		self.grid['electric_to_storage_series_kw'][0] = self.outputs['powerGridToBattery1'][0] = .939
		self.outputs['powerBatteryToLoad1'][1] = self.storage['storage_to_load_series_kw'][1] = 1.082
		self.storage['soc_series_fraction'] = [1.002] + [.2] * 8759
		self.critical[1] = 1.082
		self.validate()
		# No unrounded capacity consistent with the reported size could hold this.
		self.storage['soc_series_fraction'][0] = 1.004
		with self.assertRaisesRegex(ValueError, 'state of charge'):
			self.validate()
		# A hard limit of 1.50 kWh rules out 1.503 kWh as well.
		self.storage['soc_series_fraction'][0] = 1.002
		self.scenario['storage']['attr']['ElectricStorage']['max_kwh'] = 1.5
		with self.assertRaisesRegex(ValueError, 'state of charge'):
			self.validate()

	def test_soc_at_the_reserve_when_capacity_rounds_up(self):
		# True size .496 kWh, fully charged then drained to 20%.
		self.outputs['capacityBattery1'] = self.storage['size_kwh'] = .5
		self.grid['electric_to_storage_series_kw'][0] = self.outputs['powerGridToBattery1'][0] = .31
		self.outputs['powerBatteryToLoad1'][1] = self.storage['storage_to_load_series_kw'][1] = .357
		self.storage['soc_series_fraction'] = [.992] + [.198] * 8759
		self.critical[1] = .357
		self.validate()
		# A peak requiring at least .5 kWh conflicts with that same reserve.
		self.storage['soc_series_fraction'][0] = 1
		with self.assertRaisesRegex(ValueError, 'state of charge'):
			self.validate()

	def test_inconsistent_energy_or_soc(self):
		self.outputs['capacityBattery1'] = self.storage['size_kwh'] = 1
		with self.assertRaisesRegex(ValueError, 'stored energy'):
			self.validate()
		self.storage['soc_series_fraction'][1] = .15
		with self.assertRaisesRegex(ValueError, 'state of charge'):
			self.validate()

	def test_combined_power_bound(self):
		self.storage['storage_to_load_series_kw'][0] = self.outputs['powerBatteryToLoad1'][0] = 1
		self.grid['electric_to_load_series_kw'][0] = 1
		with self.assertRaisesRegex(ValueError, 'capacity or dispatch'):
			self.validate()

	def test_stale_report_dispatch(self):
		self.outputs['powerBatteryToLoad1'][1] = 0
		with self.assertRaisesRegex(ValueError, 'does not match the report'):
			self.validate()

	def flat_dispatch(self, discharge, grid_charge):
		self.inputs.update(outage_start_hour=1, outageDuration=discharge.size)
		self.storage['size_kwh'] = self.outputs['capacityBattery1'] = 1000
		self.storage['storage_to_load_series_kw'] = self.outputs['powerBatteryToLoad1'] = series(*discharge)
		self.grid['electric_to_storage_series_kw'] = self.outputs['powerGridToBattery1'] = series(
			*([0] * discharge.size), *grid_charge)
		self.grid['electric_to_load_series_kw'] = series()
		self.load = self.critical = np.array(series(*discharge))
		self.storage['soc_series_fraction'] = [.5] * 8760

	def test_soc_rounding_cannot_supply_an_entire_outage(self):
		# Every individual step passes the 1 kWh SOC rounding check. Only
		# 270 kWh AC are available above reserve, yet this claims 600 kWh.
		self.flat_dispatch(np.full(1200, .5), [])
		with self.assertRaisesRegex(ValueError, 'stored energy'):
			self.validate()

	def test_annual_balance_cannot_hide_an_inconsistent_intermediate_state(self):
		# Withdraw .5 kWh DC per hour and restore it after the outage.
		self.flat_dispatch(np.full(24, .45), [.625] * 24)
		with self.assertRaisesRegex(ValueError, 'stored energy'):
			self.validate()
		# Correctly rounded hourly SOC (including identical consecutive
		# readings) is feasible for both fixed and optimized initial SOC.
		energy = np.r_[500 - .5 * np.arange(1, 25), 488 + .5 * np.arange(1, 25)]
		self.storage['soc_series_fraction'] = np.round(energy / 1000, 3).tolist() + [.5] * (8760 - 48)
		for optimized in (False, True):
			self.scenario['storage']['attr']['ElectricStorage']['optimize_soc_init_fraction'] = optimized
			self.validate()
