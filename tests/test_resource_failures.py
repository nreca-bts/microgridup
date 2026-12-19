"""A failed request for the weather of the site stops the run with a message wherever the results depend on it."""
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
import requests

import microgridup
import microgridup_design as design


class WindToolkitProbeTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.folder = tmp.name
		Path(self.folder, 'allInputData.json').write_text(json.dumps(dict(wind=True, windMax=1000, year=2017)))
		self.logger = logging.getLogger(__name__)

	def test_unanswered_probe_stops_without_a_year_of_weather_requests(self):
		# A probe that times out or cannot connect says nothing about coverage, so no PirateWeather request follows.
		for failure in (requests.Timeout, requests.ConnectionError):
			with self.subTest(failure=failure.__name__), \
					patch.object(design.requests, 'get', side_effect=failure('https://developer.nlr.gov/?api_key=SECRET')) as get, \
					patch.object(design, '_fetch_pirate_wind_10m') as pirate:
				with self.assertRaises(design.ReoptRunError) as raised:
					design._maybe_inject_wind_speed_fallback(self.folder, 32.4, -106.1, self.logger)
				self.assertEqual(get.call_count, 1)
				pirate.assert_not_called()
				# The message names the failure and the site, and never the API key of the request.
				self.assertIn(failure.__name__, str(raised.exception))
				self.assertIn('(32.4000, -106.1000)', str(raised.exception))
				self.assertNotIn('SECRET', str(raised.exception))

	def test_answered_probe_decides_coverage(self):
		# Only HTTP 400 means that the Wind Toolkit has no data for the site.
		for status, covered in ((200, True), (400, False), (503, True)):
			with self.subTest(status=status), patch.object(design.requests, 'get') as get:
				get.return_value.status_code = status
				self.assertEqual(design._wind_toolkit_covers(32.4, -106.1, self.logger), covered)


class ProductionProfileTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		# lehigh4mgs has solar_634_existing in mg0 and solar_675_existing in mg1, with no yearly shape and no existing wind.
		example = Path(microgridup.PROJ_DIR, 'lehigh4mgs')
		for name in ('loads.csv', 'circuit.dss'):
			shutil.copy(example / name, name)
		self.inputs = json.loads((example / 'allInputData.json').read_text())
		self.logger = logging.getLogger(__name__)
		wind = patch.object(design, '_wind_toolkit_covers', return_value=True)
		wind.start()
		self.addCleanup(wind.stop)

	def run_step(self, solve, without=()):
		# Leave the named microgrids out, so that their existing units lie outside every microgrid.
		data = dict(self.inputs, MICROGRIDS={k: v for k, v in self.inputs['MICROGRIDS'].items() if k not in without})
		with patch.object(design.__neoMetaModel__, 'runForeground', side_effect=solve):
			design._create_production_factor_series_csv(microgridup.get_immutable_dict(data), self.logger, True)

	@staticmethod
	def failed(folder):
		# omf writes the error of a failed solve to stderr.txt and no outputs.
		Path(folder, 'stderr.txt').write_text('Traceback\nRuntimeError: results.json file not found. Output: \nERROR: LoadError: PVWatts failed\nStacktrace:\n')

	def test_failed_solve_stops_for_a_unit_outside_every_microgrid(self):
		# Without mg1, solar_675_existing lies outside every microgrid, and only it is named.
		with self.assertRaises(design.ReoptRunError) as raised:
			self.run_step(self.failed, without=('mg1',))
		message = str(raised.exception)
		self.assertIn('solar production profile', message)
		self.assertIn('The existing units solar_675_existing lie outside every microgrid', message)
		self.assertNotIn('solar_634_existing', message)
		self.assertIn('ERROR: LoadError: PVWatts failed', message)
		self.assertIn('From stderr.txt', message)
		self.assertFalse(Path('production_factor_series.csv').exists())
		self.assertFalse(Path('production_factor_series.sha256').exists())

	def test_invalid_profile_stops_for_a_unit_outside_every_microgrid(self):
		# A profile with a negative hour is not a production profile.
		def invalid(folder):
			Path(folder, 'results.json').write_text(json.dumps({'PV': {'production_factor_series': [-.5] + [0.] * 8759}}))
			Path(folder, 'allOutputData.json').write_text('{}')

		with self.assertRaises(design.ReoptRunError) as raised:
			self.run_step(invalid, without=('mg1',))
		self.assertIn('not 8,760 finite, nonnegative hourly values', str(raised.exception))

	def test_failed_solve_warns_when_every_unit_is_inside_a_microgrid(self):
		# Each island's own dispatch replaces the profile of its units, so the run goes on with zeros, a warning and a retry next time.
		self.run_step(self.failed)
		profiles = pd.read_csv('production_factor_series.csv')
		self.assertTrue((profiles == 0).all().all())
		self.assertFalse(Path('production_factor_series.sha256').exists())
		self.assertIn('REopt did not provide a valid PV production profile', Path('user_warnings.txt').read_text())

	def test_timed_out_lookup_is_retried_before_the_run_stops(self):
		# _run_reopt_model() runs the solve three times while PVWatts times out, and only then does the missing profile stop the run.
		calls = []

		def timed_out(folder):
			calls.append(folder)
			Path(folder, 'stderr.txt').write_text('RuntimeError: results.json file not found. Output: \n'
				'ERROR: Error occurred when calling PVWatts: HTTP.Exceptions.TimeoutError(10)\nStacktrace:\n')

		with patch.object(design.time, 'sleep'), self.assertRaises(design.ReoptRunError) as raised:
			self.run_step(timed_out, without=('mg1',))
		self.assertEqual(len(calls), 3)
		self.assertIn('PVWatts timed out while fetching resource data for the production factor solve.', str(raised.exception))
		self.assertNotIn('/profiles', str(raised.exception))


if __name__ == '__main__':
	unittest.main()
