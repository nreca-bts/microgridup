"""Local regression checks for the pooled comparison. No web or Julia calls."""

import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import microgridup
import microgridup_design as design


EXAMPLE = Path(__file__).resolve().parent / 'data' / 'projects' / 'lehigh4mgs'


class ComparisonTests(unittest.TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(folder.name)
		self.data = json.loads((EXAMPLE / 'allInputData.json').read_text())
		self.logger = logging.getLogger(__name__)

	def compare(self):
		return design.create_central_microgrid(microgridup.get_immutable_dict(self.data), self.logger, True)

	def test_pooled_design_uses_island_meters_assets_and_settings(self):
		for filename in ('loads.csv', 'circuit.dss'):
			shutil.copy(EXAMPLE / filename, filename)
		islands = self.data['MICROGRIDS']
		assigned = [meter for mg in islands.values() for meter in mg['loads']]
		# A duplicate reference must not create a second copy of an asset or load.
		islands['mg1']['gen_obs_existing'].append('solar_634_existing')
		islands['mg1']['loads'].append('634a_data_center')
		for mg in islands.values():
			mg['parameter_overrides']['reopt_inputs']['solarMax'] = 2500
		# An explicit default is equivalent to no override.
		islands['mg1']['parameter_overrides']['reopt_inputs']['wind'] = False

		def solve(directory):
			Path(directory, 'allOutputData.json').write_text('{}')

		with patch.object(design.__neoMetaModel__, 'runForeground', side_effect=solve) as solver, \
				patch.object(design, '_microgrid_design_output'):
			self.assertTrue(self.compare())
			solver.assert_called_once_with('reopt_mgCentral')

		inputs = json.loads(Path('reopt_mgCentral/allInputData.json').read_text())
		self.assertEqual(inputs['solarExisting'], 1240)
		self.assertEqual(inputs['genExisting'], 81)
		self.assertEqual(inputs['batteryKwExisting'], 99)
		self.assertEqual(inputs['batteryKwhExisting'], 407)
		self.assertFalse(inputs['wind'])
		self.assertEqual(inputs['windMax'], 0)
		self.assertEqual(inputs['solarMax'], 2500)
		self.assertEqual(inputs['outageDuration'], 48)
		self.assertEqual(inputs['outage_start_hour'], 5464)
		readings = pd.read_csv('loads.csv')
		critical = readings[self.data['CRITICAL_LOADS']].sum(axis=1)
		np.testing.assert_allclose(np.fromstring(inputs['criticalLoadShape'], sep='\n'), critical)
		np.testing.assert_allclose(np.fromstring(inputs['loadShape'], sep='\n'), readings[assigned].sum(axis=1))
		self.assertAlmostEqual(inputs['batteryCapacityMax'], critical.iloc[5463:5511].sum() / .8)
		# Check the actual OMF translation, stopping just before the Julia process.
		with patch.object(design.reopt_jl, 'run_reopt_jl', side_effect=StopIteration) as julia:
			with self.assertRaises(StopIteration):
				design.microgridDesign.work('reopt_mgCentral', inputs)
			self.assertTrue(julia.call_args.kwargs['outages'])
		scenario = json.loads(Path('reopt_mgCentral/Scenario_test_POST.json').read_text())
		self.assertEqual(scenario['ElectricUtility']['outage_start_time_step'], 5464)
		self.assertEqual(scenario['ElectricUtility']['outage_end_time_step'], 5511)
		np.testing.assert_allclose(scenario['ElectricLoad']['critical_loads_kw'], critical)
		np.testing.assert_allclose(scenario['ElectricLoad']['loads_kw'], readings[assigned].sum(axis=1))
		self.assertEqual(scenario['PV']['existing_kw'], 1240)
		self.assertEqual(scenario['Generator']['existing_kw'], 81)

	@patch.object(design, '_run')
	def test_different_effective_inputs_skip_comparison(self, run):
		self.data['MICROGRIDS']['mg1']['parameter_overrides']['reopt_inputs']['wind'] = True
		self.assertFalse(self.compare())
		self.assertIn('different REopt settings', Path('user_warnings.txt').read_text())
		run.assert_not_called()

	@patch.object(design, '_run')
	def test_single_island_needs_no_duplicate_solve(self, run):
		self.data['MICROGRIDS'] = {'mg0': self.data['MICROGRIDS']['mg0']}
		self.assertFalse(self.compare())
		run.assert_not_called()

	@patch.object(design, '_run', side_effect=design.ReoptRunError('infeasible'))
	def test_infeasible_comparison_warns_without_losing_islands(self, run):
		self.assertFalse(self.compare())
		self.assertIn('could not solve the central comparison', Path('user_warnings.txt').read_text())

	def test_inclusive_outage_and_battery_cap_at_boundaries(self):
		for peak_index, duration, start_hour in (
			(0, 48, 1), (8759, 48, 8713), (8759, 1, 8760), (40, 3, 40), (40, 8760, 1)
		):
			with self.subTest(peak_index=peak_index, duration=duration):
				critical = np.arange(8760)
				critical[peak_index] = 9000
				np.savetxt('criticalLoadShape.csv', critical, fmt='%d')
				path = Path('allInputData.json')
				path.write_text(json.dumps(dict(battery=True, batteryCapacityMax=1e9, batterySocMinFraction=.25, outageDuration=duration)))
				design._set_allinputdata_outage_parameters('.', duration)
				design._set_allinputdata_battery_parameters('.', 0., 0.)
				inputs = json.loads(path.read_text())
				self.assertEqual(inputs['outage_start_hour'], start_hour)
				start = start_hour - 1
				self.assertAlmostEqual(inputs['batteryCapacityMax'], critical[start:start + duration].sum() / .75)

	def test_full_reserve_keeps_user_limit(self):
		path = Path('allInputData.json')
		path.write_text(json.dumps(dict(battery=True, batteryCapacityMax=600, batterySocMinFraction=1,
									   outage_start_hour=1, outageDuration=2)))
		Path('criticalLoadShape.csv').write_text('2\n3\n')
		design._set_allinputdata_battery_parameters('.', 0., 0.)
		self.assertEqual(json.loads(path.read_text())['batteryCapacityMax'], 600)

	def test_overview_does_not_count_unused_capacity_as_negative_equipment(self):
		overview = design._generation_overview(
			dict(batteryKwExisting=99, batteryKwhExisting=407, solarExisting=100, windExisting=0, genExisting=0),
			dict(powerBattery1=40, capacityBattery1=202, sizePV1=80),
			dict(load_series_kw=[3, 2], critical_load_series_kw=[1, 1]))
		self.assertEqual(overview.loc['New'].sum(), 0)
		self.assertEqual(overview.loc['Total', 'Storage kW'], 99)
		self.assertEqual(overview.loc['Total', 'Storage kWh'], 407)
		self.assertEqual(overview.loc['Total', 'Solar kW'], 100)


if __name__ == '__main__':
	unittest.main()
