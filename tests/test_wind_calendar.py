"""Hourly weather must describe the same calendar as the requested load."""
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup_design as design


class WindCalendarTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(temp.name)
		self.logger = logging.getLogger(__name__)
		location = patch.object(design.microgridup, 'PROJ_DIR', str(Path.cwd() / 'projects'))
		location.start()
		self.addCleanup(location.stop)
		self.dates = []
		self.damage = {}
		# Do not record request URLs in a mock or send network traffic.
		for stub in (patch.object(design.requests, 'get', self.daily),
				patch.object(design, '_wind_toolkit_covers', return_value=False)):
			stub.start()
			self.addCleanup(stub.stop)

	def daily(self, url, timeout):
		date = datetime.fromisoformat(url.split('?')[0].split(',')[-1]).replace(tzinfo=timezone.utc)
		self.dates.append(date)
		rows = [dict(time=date.timestamp() + 3600 * hour, windSpeed=7, windBearing=0,
			temperature=date.month, pressure=1013.25) for hour in range(24)]
		if date.day == 1 and date.month in self.damage:
			self.damage[date.month](rows)

		class Reply:
			def raise_for_status(self):
				pass

			def json(self):
				return {'hourly': {'data': rows}, 'timezone': 'UTC'}

		return Reply()

	def inject(self, year):
		path = Path('allInputData.json')
		path.write_text(json.dumps(dict(wind=False, windExisting=5, year=str(year))))
		design._maybe_inject_wind_speed_fallback('.', 42, -71, self.logger)
		return json.loads(path.read_text())

	def test_preserve_weather_year_and_use_load_calendar(self):
		for year, february_end in ((2023, 28), (2024, 29)):
			with self.subTest(year=year):
				self.dates.clear()
				values = self.inject(year)
				temp = values['windTemperatureCelsius']
				self.assertEqual(len(temp), 8760)
				self.assertEqual(temp[(31 + february_end) * 24], 3)
				self.assertEqual(temp[-1], 12)
				self.assertEqual(len(self.dates), 365)
				self.assertEqual({date.year for date in self.dates}, {2012})
				self.assertEqual(max(self.dates).day, 31 if february_end == 28 else 30)
				self.assertEqual(self.inject(year), values)
				self.assertEqual(len(self.dates), 365)

	def test_staged_rerun_reuses_shared_cache_outside_projects(self):
		values = self.inject(2017)
		self.dates.clear()
		projects = Path(design.microgridup.PROJ_DIR)
		with patch.object(design.microgridup, 'PROJ_DIR', str(projects / '.runs')):
			self.assertEqual(self.inject(2017), values)
		self.assertEqual(len(self.dates), 0)
		self.assertFalse((projects / 'pirate_wind_cache').exists())

	def test_north_bearing_and_reopt_units(self):
		values = self.inject(2017)
		self.assertEqual(set(values['windDirectionDegrees']), {0.})
		self.assertEqual(values['windMetersPerSec'][0], round(7 * (80 / 10) ** (1 / 7), 4))
		self.assertEqual(values['windPressureAtmospheres'][0], 1.)

	def test_omf_translates_aligned_resource_without_losing_units(self):
		design.microgridDesign.new('wind')
		path = Path('wind/allInputData.json')
		inputs = json.loads(path.read_text())
		inputs.update(wind=True, windMax=12, year='2017')
		path.write_text(json.dumps(inputs))
		design._maybe_inject_wind_speed_fallback('wind', 42, -71, self.logger)
		with patch.object(design.reopt_jl, 'run_reopt_jl', side_effect=StopIteration):
			with self.assertRaises(StopIteration):
				design.microgridDesign.work('wind', json.loads(path.read_text()))
		scenario = json.loads(Path('wind/Scenario_test_POST.json').read_text())
		self.assertEqual(scenario['ElectricLoad']['year'], 2017)
		wind = scenario['Wind']
		self.assertEqual(wind['temperature_celsius'][59 * 24], 3)
		self.assertEqual(wind['pressure_atmospheres'][0], 1)
		self.assertEqual(wind['wind_direction_degrees'][0], 0)
		self.assertEqual(len(wind['wind_meters_per_sec']), 8760)

	def test_missing_auxiliary_values_preserve_valid_wind_speed(self):
		self.damage[1] = lambda rows: rows[0].update(temperature=None, pressure=None, windBearing=None)
		values = self.inject(2017)
		self.assertGreater(values['windMetersPerSec'][0], 0)
		self.assertEqual(values['windDirectionDegrees'][:2], [180, 0])
		self.assertEqual(values['windTemperatureCelsius'][:2], [15, 1])
		self.assertEqual(values['windPressureAtmospheres'][0], 1)
		self.assertIn('defaults', Path('user_warnings.txt').read_text())
		self.assertFalse(list(Path('pirate_wind_cache').glob('*.json')))

	def test_bad_days_keep_their_slots_and_are_retried(self):
		self.damage = {
			1: lambda rows: rows.pop(),
			2: lambda rows: rows.append(rows[-1]),
			3: lambda rows: rows[4].update(time=rows[3]['time']),
			4: lambda rows: rows[2].update(windSpeed=float('nan')),
			5: lambda rows: rows.clear(),
			6: lambda rows: [h.update(time=h['time'] + 86400) for h in rows],
		}
		values = self.inject(2017)
		speed = values['windMetersPerSec']
		self.assertEqual(len(speed), 8760)
		for month in self.damage:
			start = (datetime(2017, month, 1) - datetime(2017, 1, 1)).days * 24
			self.assertEqual(speed[start:start + 24], [0.] * 24)
			self.assertGreater(speed[start + 24], 0)
		self.assertIn('6', Path('user_warnings.txt').read_text())
		self.damage.clear()
		self.assertTrue(all(v > 0 for v in self.inject(2017)['windMetersPerSec']))

	def test_corrupt_weather_cache_is_replaced(self):
		self.inject(2017)
		cache, = Path('pirate_wind_cache').glob('*.json')
		for damaged in ('{', '{"speed": [1]}', '[]'):
			with self.subTest(damaged=damaged):
				cache.write_text(damaged)
				self.assertEqual(len(self.inject(2017)['windMetersPerSec']), 8760)
				self.assertEqual(len(json.loads(cache.read_text())['pressure_mb']), 8760)

	def test_reopt_rejects_stale_or_incomplete_injected_weather(self):
		inputs = dict(wind=False, windExisting=5, year='2017', loadShape='1', criticalLoadShape='1')
		path = Path('allInputData.json')
		Path('cleanMicrogridDesign.html').write_text('report')
		Path('loadShape.csv').write_text('1')
		Path('criticalLoadShape.csv').write_text('1')
		with patch.object(design, '_check_solution'):
			def cached(values):
				path.write_text(json.dumps({**inputs, **values}))
				return design._reopt_cache_matches('.', inputs)
			self.assertTrue(cached({}))
			self.assertTrue(cached(dict(windMetersPerSec=[])))
			self.assertFalse(cached(dict(windMetersPerSec=[1.] * 8760)))
			values = self.inject(2017)
			self.assertTrue(cached(values))
			values['windTemperatureCelsius'].pop()
			self.assertFalse(cached(values))
