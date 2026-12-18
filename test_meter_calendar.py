"""Protect hourly data before growth, full-site sizing and feeder simulation."""
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import microgridup
import microgridup_design as design
import microgridup_hosting_cap as hosting
import microgridup_validation as validation


TESTFILES = Path(__file__).resolve().parent / 'testfiles'


class MeterCalendarTests(unittest.TestCase):
	def setUp(self):
		folder = TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(folder.name)
		self.csv = Path('meters.csv')
		self.islands = {'west': {'loads': ['004'], 'parameter_overrides': {}}}

	def test_malformed_hour_index_never_becomes_demand(self):
		for name in ('hour', 'Hour', 'timeseries', ''):
			for offset in (0, 1):
				with self.subTest(name=name, offset=offset):
					hours = np.arange(8760) + offset
					hours[24] = hours[23]
					pd.DataFrame({name: hours, '004': 5}).to_csv(self.csv, index=False)
					with self.assertRaisesRegex(ValueError, 'hour'):
						validation.raise_for_invalid_loads_csv(self.csv, self.islands)

	def test_misplaced_index_and_blank_meter_headings(self):
		for name in ('hour', '', '   '):
			with self.subTest(name=name):
				pd.DataFrame({'004': 5, name: range(8760)}).to_csv(self.csv, index=False)
				with self.assertRaisesRegex(ValueError, 'heading|hour'):
					validation.raise_for_invalid_loads_csv(self.csv, self.islands)

	def test_real_meter_named_hour_is_valid(self):
		self.islands['west']['loads'].append('Hour')
		self.csv.write_text('hour,004\n' + '8,5\n' * 8760)
		validation.raise_for_invalid_loads_csv(self.csv, self.islands)
		self.assertEqual(validation.read_meter_loads(self.csv).sum().sum(), 13 * 8760)

	def test_duplicated_headings_after_leading_blank_row(self):
		self.csv.write_text('\ufeff\n004,004\n' + '5,5\n' * 8760)
		with self.assertRaisesRegex(ValueError, 'unique'):
			validation.raise_for_invalid_loads_csv(self.csv, self.islands)

	def test_meter_outside_the_island_still_needs_a_profile(self):
		# OpenDSS needs every meter even when the optimizer sizes only one island.
		loads = pd.read_csv(TESTFILES / 'lehigh_load.csv')
		loads.drop(columns='611_runway').to_csv(self.csv, index=False)
		data = dict(MICROGRIDS={'west': {'loads': ['645_hangar'], 'parameter_overrides': {'reopt_inputs': {}}}},
			CRITICAL_LOADS=['645_hangar'], BASE_DSS=str(TESTFILES / 'lehigh_base_phased.dss'),
			QSTS_STEPS=24, FAULTED_LINES=[], LOAD_CSV=self.csv, LOAD_GROWTH_SPECIFIC={},
			ADDITIONAL_LOADSHAPE_CSV=None, OUTAGE_CSV=None, REOPT_INPUTS={'energyCost': 0.1, 'demandCost': 10})
		with self.assertRaisesRegex(ValueError, '611_runway'):
			validation.raise_for_invalid_run_inputs(data)
		loads.to_csv(self.csv, index=False)
		validation.raise_for_invalid_run_inputs(data)

	def test_critical_meter_uses_the_same_alias_for_validation_and_sizing(self):
		islands = {'west': {'loads': ['straße', '004']}}
		data = microgridup.get_immutable_dict({'MICROGRIDS': islands, 'CRITICAL_LOADS': ['STRASSE']})
		validation.raise_for_unassigned_critical_loads(islands, data['CRITICAL_LOADS'])
		Path('loads.csv').write_text('straße,004\n' + '20,1\n' * 8759 + '60,1\n')
		validation.raise_for_invalid_loads_csv('loads.csv', islands)
		Path('allInputData.json').write_text('{}')
		design._set_allinputdata_load_shape_parameters(data, 'west', '.', logging.getLogger(__name__))
		design._set_allinputdata_outage_parameters('.', 24)
		np.testing.assert_array_equal(np.loadtxt('criticalLoadShape.csv'), [20] * 8759 + [60])
		self.assertEqual(json.loads(Path('allInputData.json').read_text())['outage_start_hour'], 8737)

	def test_meter_alias_preserves_feeder_and_report_demand(self):
		islands = {'west': {'loads': ['µgrid', '004'], 'gen_obs_existing': []}}
		data = microgridup.get_immutable_dict({'MICROGRIDS': islands, 'CRITICAL_LOADS': ['µgrid']})
		# Micro sign and Greek small mu are different characters with the same case fold.
		Path('loads.csv').write_text('ΜGRID,004\n' + '30,8\n' * 8760)
		validation.raise_for_invalid_loads_csv('loads.csv', islands, ['µgrid', '004'])
		log = logging.getLogger(__name__)
		np.testing.assert_array_equal(hosting._get_microgrid_load_series(data, 'west', '.', log), [38] * 8760)
		Path('allInputData.json').write_text('{}')
		design._set_allinputdata_load_shape_parameters(data, 'west', '.', log)
		np.testing.assert_array_equal(np.loadtxt('loadShape.csv'), [38] * 8760)
		Path('base.dss').write_text('clear\nnew circuit.test bus1=mg basekv=4.16\n'
			'new load.µgrid bus1=mg kv=4.16 kw=30 pf=1\nnew load.004 bus1=mg kv=4.16 kw=8 pf=1\n')
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')
		hosting._make_full_dss(data['MICROGRIDS']['west'], [], 'base.dss', 'built.dss')
		profiles = {ob['object']: ob for ob in hosting.dssConvert.dssToTree('built.dss') if 'mult' in ob}
		np.testing.assert_array_equal(json.loads(profiles['loadshape.µgrid_shape']['mult']), [30] * 8760)

	def test_two_distinct_dss_loads_cannot_reuse_the_same_meter_alias(self):
		self.csv.write_text('STRASSE,004\n' + '30,8\n' * 8760)
		with self.assertRaisesRegex(ValueError, 'ambiguous'):
			validation.raise_for_invalid_loads_csv(self.csv, self.islands, ['straße', 'strasse', '004'])

	def test_adjusted_demand_can_look_like_an_hour_index(self):
		# Once growth has removed the index, even a perfect ramp is actual kW.
		ramp = np.arange(8760)
		pd.DataFrame({'hour': ramp + 1, '004': ramp / 2, 'plant': 5}).to_csv(self.csv, index=False)
		log = logging.getLogger(__name__)
		microgridup._prepare_load_files(str(self.csv), '.', log)
		design.apply_load_growth({'LOAD_GROWTH_SPECIFIC': {'004': 100}}, log)
		site = {'MICROGRIDS': {'west': {'loads': ['004'], 'gen_obs_existing': [],
			'gen_bus': 'bus', 'parameter_overrides': {}}}, 'REOPT_INPUTS': {}}
		def check_inputs(directory, *_):
			np.testing.assert_array_equal(np.loadtxt(Path(directory, 'loadShape.csv')), ramp + 5)
			raise StopIteration

		with patch.object(hosting, 'get_microgrid_coordinates', return_value=(42, -71)), \
				patch.object(design, '_set_allinputdata_user_parameters', side_effect=check_inputs):
			with self.assertRaises(StopIteration):
				design.create_economic_microgrid(microgridup.get_immutable_dict(site), log, True)
		folder = Path('hosting_capacity')
		folder.mkdir()
		(folder / 'default.omd').touch()
		inputs = folder / 'allInputData.json'
		inputs.write_text(json.dumps({'feederName1': 'default'}))
		with patch.object(hosting.omf.models.hostingCapacity, 'new'), \
				patch.object(hosting.dssConvert, 'dssToOmd'), \
				patch.object(hosting.omf.models.__neoMetaModel__, 'runForeground', side_effect=StopIteration):
			with self.assertRaises(StopIteration):
				hosting.run_hosting_capacity()
		self.assertEqual(json.loads(inputs.read_text())['modelBasedHCMaxTestKw'], 4 * (8759 + 5))

	def test_reusing_original_preserves_year_end_peak_and_hour_number(self):
		log = logging.getLogger(__name__)
		for name, offset in [('', 0), ('hour', 1)]:
			with self.subTest(name=name):
				pd.DataFrame({name: np.arange(8760) + offset, '004': 5}).to_csv(self.csv, index=False)
				profile = np.zeros(8760)
				profile[-1] = 7
				np.savetxt('additional_loadshape.csv', profile)
				for source in (self.csv, Path('loads_original.csv'), Path('loads.csv')):
					microgridup._prepare_load_files(str(source), '.', log)
					data = dict(LOAD_GROWTH_PERCENT=20, LOAD_GROWTH_SPECIFIC={'004': 50},
						ADDITIONAL_LOADSHAPE_CSV='additional_loadshape.csv', ADDITIONAL_LOADSHAPE_METER='004')
					design.apply_load_growth(data, log)
					meters = validation.read_meter_loads('loads.csv')
					self.assertEqual(meters.columns.tolist(), ['004'])
					np.testing.assert_array_equal(meters['004'], 9 + profile)
					self.assertEqual(Path('loads_original.csv').read_bytes(), self.csv.read_bytes())
