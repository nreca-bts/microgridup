"""A microgrid whose existing generation carries only the first hours of its outage is run again at the nearest start REopt accepts."""
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import microgridup
import microgridup_design as design

# The generator inputs of REopt with no existing generator, as MicrogridUP sends them.
NO_GENERATOR = dict(existing_kw=0., fuel_avail_gal=10000., electric_efficiency_full_load=.322, electric_efficiency_half_load=.322,
	fuel_higher_heating_value_kwh_per_gal=40.7, min_turn_down_fraction=.3)
FAILED = {'status': 'error', 'Messages': {'errors': [['core_reopt.jl_156', ['REopt scenarios solved either with errors or non-optimal solutions.']]]}}


def solar_hours(*hours):
	'''Production factors of 1 at the given one-based hours of the year and 0 elsewhere, one row of PV and generator per hour'''
	factors = np.zeros((8760, 2))
	factors[np.asarray(hours) - 1, 0] = 1
	return factors


def write_failed_run(folder, start, duration, factors, critical_kw=20., solar_kw=100., generator=NO_GENERATOR):
	'''Write the files that omf leaves after REopt fails, with REopt's inputs for a constant critical load'''
	Path(folder).mkdir(exist_ok=True)
	scenario = {
		'electric_utility': {'outage_start_time_step': start, 'outage_end_time_step': start + duration - 1},
		'electric_load': {'critical_loads_kw': [critical_kw] * 8760},
		'pvs': [{'name': 'PV', 'existing_kw': solar_kw}],
		'generator': generator,
		'settings': {'time_steps_per_hour': 1},
	}
	model = {'s': scenario, 'techs': {'all': ['PV', 'Generator']}, 'production_factor': factors.tolist()}
	Path(folder, 'REoptInputs.json').write_text(json.dumps(model))
	Path(folder, 'results.json').write_text(json.dumps(FAILED))


class RecountTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.folder = str(Path(tmp.name, 'reopt_mg1'))

	def accepted(self, start, factors, duration=48, **kwargs):
		write_failed_run(self.folder, start, duration, factors, **kwargs)
		return design._accepted_outage_start(self.folder)

	def test_solar_for_the_first_hour_only_moves_the_start(self):
		# The solar carries hours 5560 and 5561, so at 5561 it carries one hour and REopt fails. 5562 is the nearest start it accepts.
		self.assertEqual(self.accepted(5561, solar_hours(5560, 5561)), (5562, 1))

	def test_two_equally_near_starts_take_the_later(self):
		# The solar carries hour 5560 alone, so 5559 and 5561 are both accepted, one hour away.
		self.assertEqual(self.accepted(5560, solar_hours(5560)), (5561, 1))

	def test_start_where_the_solar_carries_nothing_stays(self):
		# At night the solar carries no hour, so REopt's baseline has no outage load and this start needs no move.
		self.assertIsNone(self.accepted(5562, solar_hours(5560, 5561)))

	def test_start_where_the_solar_carries_the_whole_outage_stays(self):
		# The extra hour REopt asks for falls after the outage, when the grid is back.
		self.assertIsNone(self.accepted(5000, solar_hours(*range(4990, 5100))))

	def test_whole_outage_at_the_end_of_the_year_is_not_accepted(self):
		# The extra hour would be hour 8761, which REopt cannot read.
		critical, solar = np.full(8760, 20.), np.full(8760, 100.)
		self.assertFalse(design._baseline_accepts(critical, solar, NO_GENERATOR, 8713, 48))
		self.assertTrue(design._baseline_accepts(critical, solar, NO_GENERATOR, 8712, 48))

	def test_no_accepted_start_in_range_keeps_upstreams_message(self):
		# A 100 kW generator with fuel for about 10 hours of the 50 kW load carries 10 hours from any start, so no start within a day is accepted.
		generator = dict(NO_GENERATOR, existing_kw=100., fuel_avail_gal=40.)
		self.assertIsNone(self.accepted(5000, np.zeros((8760, 2)), critical_kw=50., solar_kw=0., generator=generator))
		self.assertEqual(design._baseline_carried_hours(np.full(48, 50.), None, generator), 10)
		with self.assertRaises(design.ReoptRunError) as raised:
			design._raise_for_failed_reopt_run(self.folder)
		self.assertIn('REopt returned no usable comparison of the existing-system baseline and proposed design.', str(raised.exception))

	def test_other_failures_and_one_hour_outages_are_not_moved(self):
		# A failure without REopt's baseline message, and a one-hour outage, keep upstream's handling.
		write_failed_run(self.folder, 5561, 48, solar_hours(5560, 5561))
		Path(self.folder, 'results.json').write_text(json.dumps({'status': 'error', 'Messages': {'errors': [['x', ['Some other error']]]}}))
		self.assertIsNone(design._accepted_outage_start(self.folder))
		self.assertIsNone(self.accepted(5561, solar_hours(5561), duration=1))

	def test_generator_count_follows_reopt(self):
		# A 30 kW generator under a 50 kW load with solar of 30 kW in the first two hours carries those two hours only.
		generator = dict(NO_GENERATOR, existing_kw=30.)
		critical = np.full(6, 50.)
		solar = np.array([30., 30., 0., 0., 0., 0.])
		self.assertEqual(design._baseline_carried_hours(critical, solar, generator), 2)


class RetryTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		example = Path(microgridup.PROJ_DIR) / 'lehigh4mgs'
		for name in ('loads.csv', 'circuit.dss'):
			shutil.copy(example / name, name)
		self.data = microgridup.get_immutable_dict(json.loads((example / 'allInputData.json').read_text()))
		self.logger = logging.getLogger(__name__)
		self.starts = []

	def solve(self, folder):
		# The first run fails with solar that carries only the first hour of the picked outage. The second run must start one hour later, from
		# the prepared inputs alone.
		inputs = json.loads(Path(folder, 'allInputData.json').read_text())
		start = int(inputs['outage_start_hour'])
		self.starts.append(start)
		if len(self.starts) == 1:
			write_failed_run(folder, start, int(inputs['outageDuration']), solar_hours(start))
		else:
			self.assertFalse(Path(folder, 'results.json').exists())
			self.assertNotIn('stderr', inputs)

	def test_failed_run_is_repeated_at_the_accepted_start_with_a_warning(self):
		with patch.object(design, '_maybe_inject_wind_speed_fallback'), \
				patch.object(design.__neoMetaModel__, 'runForeground', side_effect=self.solve), \
				patch.object(design, '_raise_for_failed_reopt_run'), \
				patch.object(design, '_microgrid_design_output'):
			design._run(self.data, 'mg0', self.logger, True)
		picked, used = self.starts
		self.assertEqual(used, picked + 1)
		self.assertEqual(json.loads(Path('reopt_mg0', 'allInputData.json').read_text())['outage_start_hour'], used)
		warning = Path('user_warnings.txt').read_text()
		self.assertIn(f'mg0 is sized for a 48-hour outage starting', warning)
		self.assertIn(f'(hour {used:,} of the year) instead of', warning)
		self.assertIn(f'(hour {picked:,}), the start MicrogridUP picked', warning)
		self.assertIn('for the first 1 hour of that outage', warning)

	def test_run_at_the_moved_start_retries_a_timed_out_lookup(self):
		# The run at the moved start first meets a PVWatts time-out, which _run_reopt_model() retries in the same folder before anything else acts.
		timeout = {'status': 'error', 'Messages': {'errors': [['core_utils.jl_481',
			['Error occurred when calling PVWatts: HTTP.Exceptions.TimeoutError(10)']]]}}

		def solve(folder):
			inputs = json.loads(Path(folder, 'allInputData.json').read_text())
			start = int(inputs['outage_start_hour'])
			self.starts.append(start)
			if len(self.starts) == 1:
				write_failed_run(folder, start, int(inputs['outageDuration']), solar_hours(start))
			elif len(self.starts) == 2:
				Path(folder, 'results.json').write_text(json.dumps(timeout))
			else:
				Path(folder, 'results.json').unlink()
				Path(folder, 'allOutputData.json').write_text('{}')

		with patch.object(design, '_maybe_inject_wind_speed_fallback'), \
				patch.object(design.__neoMetaModel__, 'runForeground', side_effect=solve), \
				patch.object(design.time, 'sleep'), \
				patch.object(design, '_raise_for_failed_reopt_run'), \
				patch.object(design, '_microgrid_design_output'):
			design._run(self.data, 'mg0', self.logger, True)
		picked = self.starts[0]
		self.assertEqual(self.starts, [picked, picked + 1, picked + 1])
		self.assertIn(f'(hour {picked + 1:,} of the year)', Path('user_warnings.txt').read_text())

	def test_solved_run_keeps_its_start(self):
		with patch.object(design, '_maybe_inject_wind_speed_fallback'), \
				patch.object(design.__neoMetaModel__, 'runForeground', side_effect=self.starts.append), \
				patch.object(design, '_raise_for_failed_reopt_run'), \
				patch.object(design, '_microgrid_design_output'):
			design._run(self.data, 'mg0', self.logger, True)
		self.assertEqual(len(self.starts), 1)
		self.assertFalse(Path('user_warnings.txt').exists())


if __name__ == '__main__':
	unittest.main()
