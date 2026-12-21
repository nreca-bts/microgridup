import os, json, shutil, statistics, logging
import requests
import tempfile
import time
from hashlib import sha256
from types import MappingProxyType
from pathlib import Path
import jinja2 as j2
import plotly.graph_objects as go
from microgridup_plot import equipment_colors, style_chart
from microgridup_assets import project_plotlyjs
import numpy as np
import pandas as pd
import microgridup
import microgridup_hosting_cap
import microgridup_validation
import microgridup_resilience
import microgridup_study
import microgridup_resume as resume
from microgridup_progress import record_stage, solver_issue
from omf.models import microgridDesign, __neoMetaModel__
import omf.solvers.reopt_jl as reopt_jl
import concurrent.futures


class ReoptRunError(Exception):
	'''Raised by _raise_for_failed_reopt_run() with a message that says why a REopt run failed.'''
	pass


# - The seconds to wait before each repeat of a Wind Toolkit probe that is answered with a data processing failure, the pauses of
#   _run_reopt_model() for the same failure of REopt's own request
WIND_TOOLKIT_PROBE_RETRY_DELAYS_S = (2, 5)

def _wind_toolkit_covers(lat, lon, logger):
	'''
	Return True if the NREL Wind Toolkit API serves data for (lat, lon). Makes a lightweight probe request and treats HTTP 400 as "not covered".
	A probe that gets no answer says nothing about coverage, so it stops the run with a ReoptRunError instead of starting the year of
	PirateWeather requests that a site outside the Wind Toolkit needs

	- A 400 whose text holds "Data processing failure." says nothing about coverage either. It is the passing fault that _retryable_resource_error()
	  retries for REopt's own request, so the probe is repeated after the pauses of WIND_TOOLKIT_PROBE_RETRY_DELAYS_S, and the run stops with a
	  ReoptRunError when the last probe meets it too
	- Only the text of a 400 is read. The text of any other answer is the download of the wind data, which the probe doesn't need

	:param lat: the latitude of the site
	:type lat: float
	:param lon: the longitude of the site
	:type lon: float
	:param logger: the logger of the run, which gets a warning before each repeat of the probe
	:type logger: logging.Logger
	:rtype: bool
	'''
	api_key = reopt_jl.get_randomized_api_key()
	url = (
		'https://developer.nlr.gov/api/wind-toolkit/v2/wind/wtk-srw-download'
		f'?api_key={api_key}&lat={lat}&lon={lon}&hubheight=80&year=2012'
	)
	for delay in WIND_TOOLKIT_PROBE_RETRY_DELAYS_S + (None,):
		try:
			r = requests.get(url, stream=True, timeout=15)
			try:
				processing_failure = r.status_code == 400 and '"Data processing failure."' in r.text
			finally:
				r.close()
		except requests.RequestException as e:
			# - Name only the kind of failure. The text of a requests error holds the URL, and the URL holds the API key
			raise ReoptRunError(f'MicrogridUP could not reach NREL\'s Wind Toolkit to check whether it has wind data for the site at ({lat:.4f}, {lon:.4f}). '
				f'The request failed with {type(e).__name__}. Check the internet connection of the computer that runs MicrogridUP and run the model again.') from None
		if not processing_failure:
			return r.status_code != 400
		if delay is None:
			raise ReoptRunError(f'NREL\'s Wind Toolkit reported a data processing failure each of the {len(WIND_TOOLKIT_PROBE_RETRY_DELAYS_S) + 1} times '
				f'that MicrogridUP checked whether it has wind data for the site at ({lat:.4f}, {lon:.4f}). This is a passing fault of the Wind Toolkit, '
				'so run the model again later.')
		logger.warning('Wind Toolkit reported a data processing failure for the probe of (%.4f, %.4f). Retrying in %s seconds.', lat, lon, delay)
		time.sleep(delay)


_WIND_FIELDS = ('speed', 'direction', 'temp_c', 'pressure_mb')
_WIND_INPUTS = ('windMetersPerSec', 'windDirectionDegrees', 'windTemperatureCelsius', 'windPressureAtmospheres')


def _valid_wind_series(data, fields, hours):
	"""Check all four series before giving the resource to REopt or reusing a cache."""
	try:
		values = np.asarray([data[name] for name in fields])
		return (values.shape == (4, hours) and values.dtype.kind in 'iuf' and np.isfinite(values).all()
			and (values[0] >= 0).all() and (values[1] >= 0).all() and (values[1] <= 360).all()
			and (values[3] > 0).all())
	except (KeyError, ValueError, TypeError):
		return False


def _fetch_pirate_wind_10m(lat, lon, year=2012, load_year=None):
	"""Align 10 m observations from the historical weather year to REopt's load calendar."""
	# REopt.jl uses 2012 as the Wind Toolkit reference year. Its load calendar
	# covers the first 365 days, including Feb 29 instead of Dec 31 in leap years.
	from pandas import date_range as _date_range
	calendar = _date_range(f'{int(load_year or year)}-01-01', periods=365)
	dates = [day.replace(year=int(year)) for day in calendar]
	projects = Path(microgridup.PROJ_DIR)
	if projects.name == '.runs':  # Staged replacements share the published projects' weather cache.
		projects = projects.parent
	cache_path = projects.parent / 'pirate_wind_cache'
	cache_path.mkdir(parents=True, exist_ok=True)
	calendar_type = 'leap' if calendar[0].is_leap_year else 'common'
	cache_file = cache_path / f'{lat:.4f}_{lon:.4f}_{year}_{calendar_type}_v2.json'
	if cache_file.exists():
		try:
			cached = json.loads(cache_file.read_text())
		except (OSError, ValueError):
			cached = None
		if not _valid_wind_series(cached, _WIND_FIELDS, 8760):
			cached = None
		if isinstance(cached, dict) and 'speed' in cached:
			return cached
		cache_file.unlink()  # old list-only format, re-fetch with all fields
	api_key = 'xclxUibBDfg2pVwjHkfDBVVyMrFTTfc0'  # PirateWeather key from omf/weather.py
	coords = f'{lat:.2f},{lon:.2f}'
	urls = [
		f'https://timemachine.pirateweather.net/forecast/{api_key}/{coords},'
		f'{t.isoformat()}?exclude=daily&units=si'
		for t in _date_range(f'{year}-01-01', f'{year}-12-31')
	]
	def _fetch_day(day):
		try:
			r = requests.get(urls[day.dayofyear - 1], timeout=60)
			r.raise_for_status()
			payload = r.json()
			hourly = payload['hourly']['data']
			if len(hourly) != 24:
				raise ValueError('Expected one day of weather.')
			if any('time' in h for h in hourly):
				seconds = [float(h['time']) for h in hourly]
				if not np.all(np.diff(seconds) == 3600):
					raise ValueError('Nonconsecutive weather hours.')
				if payload.get('timezone'):
					start = pd.Timestamp(seconds[0], unit='s', tz='UTC').tz_convert(payload['timezone'])
					if start.tz_localize(None) != day:
						raise ValueError('Unexpected weather date.')
			# Preserve the existing per-hour defaults for missing auxiliary
			# observations. A north bearing of zero degrees is valid.
			defaults = {'windBearing': 180., 'temperature': 15., 'pressure': 1013.25}
			missing = False
			for h in hourly:
				for field, default in defaults.items():
					if h.get(field) is None:
						h[field] = default
						missing = True
			values = {
				'_partial': missing,
				'speed': [float(h['windSpeed']) for h in hourly],
				'direction': [float(h['windBearing']) for h in hourly],
				'temp_c': [float(h['temperature']) for h in hourly],
				'pressure_mb': [float(h['pressure']) for h in hourly],
				'_ok': True,
			}
			if not _valid_wind_series(values, _WIND_FIELDS, 24):
				raise ValueError('Invalid hourly weather.')
			return values
		except Exception:
			# Keep each missing day in its original slot. Never shift later observations.
			return {'speed': [0.0]*24, 'direction': [180.0]*24, 'temp_c': [15.0]*24, 'pressure_mb': [1013.25]*24, '_ok': False}
	with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
		days = list(pool.map(_fetch_day, dates))
	failed = sum(1 for day in days if not day['_ok'])
	if failed == len(days):
		raise RuntimeError('All PirateWeather requests failed — no wind data retrieved.')
	if failed > len(days) * 0.1:
		raise RuntimeError(
			f'Too many PirateWeather requests failed ({failed}/{len(days)} days). '
			'Check network connectivity and retry.'
		)
	result = {k: [v for day in days for v in day[k]] for k in _WIND_FIELDS}
	partial = sum(1 for day in days if day.get('_partial'))
	if failed or partial:
		result['_failed_days'] = failed
		result['_partial_days'] = partial
	else:
		# Concurrent island solves may share a weather cache. Publish only a complete file.
		with tempfile.TemporaryDirectory(dir=cache_path) as staging:
			tmp = Path(staging, 'wind.json')
			tmp.write_text(json.dumps(result))
			tmp.replace(cache_file)
	return result


def _maybe_inject_wind_speed_fallback(reopt_dirname, lat, lon, logger):
	'''If wind is enabled in reopt_dirname but Wind Toolkit does not cover
	(lat, lon), fetch hourly wind resource from PirateWeather and write all four
	resource arrays (speed, direction, temperature, pressure) to allInputData.json.
	microgridDesign.py reads those keys and passes them to REopt, bypassing the
	Wind Toolkit API call entirely.

	REopt requires all four resource arrays to bypass Wind Toolkit — providing
	only wind speed is not sufficient. PirateWeather wind speed at 10 m is scaled
	to 80 m hub height via the power-law shear model (alpha = 1/7).'''
	with open(f'{reopt_dirname}/allInputData.json') as f:
		allInputData = json.load(f)
	# Existing turbines need a resource series even when new wind is disabled.
	new_wind = allInputData.get('wind') and float(allInputData.get('windMax', 0)) > 0
	if not new_wind and float(allInputData.get('windExisting', 0)) <= 0:
		return
	if _wind_toolkit_covers(lat, lon, logger):
		return
	logger.warning(
		f'Wind Toolkit does not cover ({lat:.4f}, {lon:.4f}). '
		'Fetching wind speed fallback from PirateWeather.'
	)
	try:
		wind_data = _fetch_pirate_wind_10m(lat, lon, load_year=allInputData.get('year', 2017))
	except Exception as e:
		logger.warning(
			f'PirateWeather wind fetch failed: {e}. '
			'Proceeding without wind speed data — REopt will attempt Wind Toolkit and may fail.'
		)
		return
	failed = wind_data.get('_failed_days', 0)
	if failed:
		microgridup._warn_user(f'Wind data missing or invalid on {failed} days in {reopt_dirname}. '
			'Using zero wind on those days. The next run will retry the weather request.', logger)
	partial = wind_data.get('_partial_days', 0)
	if partial:
		microgridup._warn_user(f'Using defaults for missing bearing, temperature or pressure on {partial} days '
			f'in {reopt_dirname}. The next run will retry the weather request.', logger)
	allInputData['windFallbackCalendarVersion'] = 0 if failed or partial else 2
	shear_factor = (80 / 10) ** (1 / 7)
	allInputData['windMetersPerSec'] = [round(v * shear_factor, 4) for v in wind_data['speed']]
	allInputData['windDirectionDegrees'] = [round(v, 2) for v in wind_data['direction']]
	allInputData['windTemperatureCelsius'] = [round(v, 2) for v in wind_data['temp_c']]
	allInputData['windPressureAtmospheres'] = [round(v / 1013.25, 6) for v in wind_data['pressure_mb']]
	with open(f'{reopt_dirname}/allInputData.json', 'w') as f:
		json.dump(allInputData, f, indent=4)
	logger.info(
		f'Injected {len(allInputData["windMetersPerSec"])}-point wind resource from PirateWeather '
		f'into {reopt_dirname}.'
	)


def _get_max_reopt_workers(job_count, logger):
	'''
	Each REopt run starts its own Julia process, which peaks at about 1.5 GB. Starting one per microgrid at once gets them killed for lack of memory
	on a small machine (e.g. Docker Desktop with 2 GB), so only start as many at once as the available memory allows.

	:param job_count: the number of REopt runs
	:type job_count: int
	:param logger: a logger
	:type logger: Logger
	:return: how many REopt runs to start at once (at least 1)
	:rtype: int
	'''
	assert isinstance(job_count, int)
	assert isinstance(logger, logging.Logger)
	bytes_per_run = 1.5 * 2**30
	max_workers = min(job_count, os.cpu_count() or 1)
	available_bytes = _get_available_memory_bytes()
	if available_bytes is not None:
		max_workers = min(max_workers, int(available_bytes // bytes_per_run))
	max_workers = max(1, max_workers)
	if available_bytes is not None:
		logger.warning(f'{available_bytes / 2**30:.1f} GB of memory available. Running {max_workers} of {job_count} REopt runs at a time.')
	return max_workers


def _get_available_memory_bytes():
	'''
	:return: the memory available to new processes, or None where it can't be read (these files only exist on Linux). This is the smaller of (1)
		MemAvailable in /proc/meminfo, which inside Docker Desktop describes its virtual machine, and (2) the room left under a container memory limit
		(docker run --memory), which /proc/meminfo doesn't show. Inactive file cache can be reclaimed, so it doesn't count as used
	:rtype: int or None
	'''
	candidates = []
	try:
		with open('/proc/meminfo') as f:
			for line in f:
				if line.startswith('MemAvailable:'):
					candidates.append(int(line.split()[1]) * 1024)
	except (OSError, ValueError):
		pass
	try:
		with open('/sys/fs/cgroup/memory.max') as f:
			limit = f.read().strip()
		if limit != 'max':
			with open('/sys/fs/cgroup/memory.current') as f:
				current = int(f.read())
			with open('/sys/fs/cgroup/memory.stat') as f:
				stat = dict(line.split() for line in f)
			candidates.append(int(limit) - current + int(stat.get('inactive_file', 0)))
	except (OSError, ValueError):
		pass
	return min(candidates) if candidates else None


def run_reopt(data, logger, invalidate_cache):
	'''
	:param data: all of the data for a model containing the following relevant keys
		MICROGRIDS: a dict of the microgrid definitions (as defined by microgrid_gen_mgs.py) for the given circuit
		REOPT_INPUTS: a dict of REopt inputs that must be set by the user. All microgrids for a given circuit share these same REopt parameters
	:type data: dict
		In multiprocessing mode, the data must be transformed back into a dict so it can be pickeled because MappingProxyType objects cannot be
		pickled
	:param logger: a logger
	:type logger: logger
	:param invalidate_cache: whether to ignore an existing directory of cached REopt results for all of the microgrids of a circuit
	:return: don't return anything. Later on, read the corresponding allInputData.json and allOutputData.json file for each microgrid to build a new
		DSS file in microgridup_hosting_cap.py
	:rtype: None
	'''
	assert isinstance(data, dict)
	assert 'MICROGRIDS' in data
	assert 'REOPT_INPUTS' in data
	assert isinstance(logger, logging.Logger)
	assert isinstance(invalidate_cache, bool)
	# - immutable_data is only used as a precaution in single-processing mode
	immutable_data = microgridup.get_immutable_dict(data)
	version = resume.solver_version(logger)
	retry = resume.retrying()
	# An explicit retry must not fall back to the older CLI cache on a
	# missing checkpoint or an unknown solver version.
	if retry:
		invalidate_cache = True
	refresh_profiles = not version if retry else invalidate_cache
	record_stage('resources')
	resources = _create_production_factor_series_csv(immutable_data, logger, refresh_profiles, version=version)
	checkpoints = resume.IslandCheckpoints(retry, version, resources) if version and resources else None
	# Keep queued islands out of the elapsed time. The coordinator is the
	# only writer of the progress file, even with spawned workers.
	jobs = {name: dict(status='queued') for name in data['MICROGRIDS']}
	# A retry with more time gives the extra seconds of each microgrid that timed out in the failed attempt to the microgrid of this run with
	# the same loads, whatever its name is now. Loads are compared as sets of names that ignore case, as OpenDSS does
	limits = {}
	for timed_out, allowance in resume.retry_limits().items():
		loads = {load.casefold() for load in allowance['loads']}
		match = next((name for name, mg in data['MICROGRIDS'].items() if {load.casefold() for load in mg['loads']} == loads), None)
		if match is None:
			microgridup._warn_user(f'{timed_out} timed out in the failed attempt, but no microgrid of this run has the same loads. '
				'No microgrid gets its extra REopt time.', logger)
		else:
			limits[match] = allowance['seconds']
	max_workers = _get_max_reopt_workers(len(jobs), logger)
	waiting = iter(jobs)
	active = {}
	errors = []
	unexpected_error = None
	issues = {}
	with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
		finished = 0
		while True:
			while len(active) < max_workers and (name := next(waiting, None)) is not None:
				job = jobs[name]
				if name in limits:
					job['limit'] = max(limits[name], int(_get_mg_specific_reopt_inputs(immutable_data, name)['maxRuntimeSeconds']))
				try:
					active[executor.submit(_multiprocessing_run, data, name, checkpoints, invalidate_cache, job.get('limit'))] = name
					job.update(status='running', started=time.time())
				except concurrent.futures.process.BrokenProcessPool:
					job.update(status='failed')
					issues[name] = 'memory'
					errors.append(f'Microgrid "{name}": the REopt worker pool stopped before this job could start.')
					finished += 1
			record_stage('sizing', finished=finished, total=len(jobs), islands=jobs, issues=issues)
			if not active:
				break
			done, _ = concurrent.futures.wait(active, return_when=concurrent.futures.FIRST_COMPLETED)
			for future in done:
				name = active.pop(future)
				job = jobs[name]
				finished += 1
				job.update(seconds=max(0, int(time.time() - job.pop('started'))))
				e = future.exception()
				if e is None:
					job.update(status='reused' if future.result() else 'complete')
					continue
				job.update(status='failed')
				if isinstance(e, ReoptRunError):
					issues[name] = solver_issue(e)
					errors.append(f'Microgrid "{name}": {e}')
				elif isinstance(e, concurrent.futures.process.BrokenProcessPool):
					issues[name] = 'memory'
					errors.append(f'Microgrid "{name}": the process running its REopt step stopped abruptly, most likely because there wasn\'t enough memory.')
				else:
					issues[name] = 'worker'
					errors.append(f'Microgrid "{name}": {type(e).__name__}: {e}')
					unexpected_error = unexpected_error or e
		if errors:
			raise Exception('\n'.join(errors)) from unexpected_error


def _pooled_microgrid(microgrids):
	'''Use each assigned meter and existing asset once, with the first site's coordinates.'''
	first = next(iter(microgrids.values()))
	return MappingProxyType({
		'loads': tuple(dict.fromkeys(load for mg in microgrids.values() for load in mg['loads'])),
		'gen_obs_existing': tuple(dict.fromkeys(gen for mg in microgrids.values() for gen in mg['gen_obs_existing'])),
		'gen_bus': first['gen_bus'],
		'parameter_overrides': first['parameter_overrides'],
	})


def _allocated_site_fuel(data):
	"""Add up the fuel of every island, the pooled designs' fuel for the whole site.

	Each island has its own tank limit or the project's limit for each island. With a site budget, this excludes any unallocated inventory
	when every island has an explicit limit.
	"""
	return sum(float(mg['parameter_overrides']['reopt_inputs'].get('fuelAvailable', data['REOPT_INPUTS']['fuelAvailable']))
		for mg in data['MICROGRIDS'].values())


def create_central_microgrid(data, logger, invalidate_cache):
	'''Run one pooled resilience benchmark for the same loads and assets as the islands.

	Use the first generator bus for weather and the pooled critical peak for outage
	timing. This is a sizing comparison only, not a proposed switching configuration.
	Return True when the comparison is available for the report.
	'''
	microgrids = data['MICROGRIDS']
	if len(microgrids) < 2:
		return False
	if any(name.lower() == 'mgcentral' for name in microgrids):
		microgridup._warn_user('Skipping the central comparison because an island already uses the name mgCentral.', logger)
		return False

	def settings(name):
		# Compare the tariff OMF actually sends. A custom rate replaces
		# both blended rates, but not the export price.
		inputs = _get_mg_specific_reopt_inputs(data, name)
		rate = microgridup_validation._custom_rate_text(inputs)
		inputs['urdbResponse'] = json.loads(rate) if rate.strip() else None
		if inputs['urdbResponse'] is not None:
			inputs.pop('energyCost', None)
			inputs.pop('demandCost', None)
		inputs.setdefault('batterySocMinFraction', .2)
		if 'SITE_FUEL_GAL' in data:
			# Individual tank allocations can differ within the same site budget.
			inputs.pop('fuelAvailable', None)
		return inputs

	common_inputs = settings(next(iter(microgrids)))
	if any(settings(name) != common_inputs for name in microgrids):
		microgridup._warn_user('Skipping the central comparison because the islands have different REopt settings. A single pooled design cannot apply all the overrides.', logger)
		return False
	central = _pooled_microgrid(microgrids)
	# The pooled design serves every island, so it gets the fuel of all their tanks, whether the fuel was entered for the whole site or
	# for each microgrid
	overrides = central['parameter_overrides']
	pooled = MappingProxyType({**overrides['reopt_inputs'], 'fuelAvailable': _allocated_site_fuel(data)})
	central = MappingProxyType({**central, 'parameter_overrides': MappingProxyType({**overrides, 'reopt_inputs': pooled})})
	central_data = MappingProxyType({**data, 'MICROGRIDS': MappingProxyType({'mgCentral': central})})
	try:
		_run(central_data, 'mgCentral', logger, invalidate_cache)
	except ReoptRunError as error:
		logger.warning('Central comparison failed: %s', error)
		microgridup._warn_user('REopt could not solve the central comparison. See logs.log for details. The individual island results are still available.', logger)
		return False
	return True


def _retryable_resource_error(folder):
	"""Recognize specific data service failures during either REopt input construction."""
	try:
		if (folder / 'results.json').exists():
			# run_reopt catches the second lookup failure. OMF's stderr may
			# only mention a missing output field such as ElectricTariff.
			results = json.loads((folder / 'results.json').read_text())
			if results['status'] != 'error':
				return None
			# Only retry a single, explicit service error.
			[(_source, [error])] = results['Messages']['errors']
		else:
			# The first lookup can abort Julia before it writes any results.
			error = (folder / 'stderr.txt').read_text(errors='replace').rstrip()
			if error.endswith('Killed'):
				return None
	except (OSError, ValueError, KeyError, TypeError):
		return None
	if not isinstance(error, str):
		return None
	for service in ('PVWatts', 'Solar Dataset Query API', 'Wind Toolkit'):
		message = f'Error occurred when calling {service}: HTTP.Exceptions.TimeoutError('
		if message in error:
			return f'{service} timed out'
	# Wind Toolkit also uses 400 for invalid inputs. Only retry its explicit
	# processing failure, never a generic bad request or unsupported location.
	if ('Error occurred when calling Wind Toolkit: HTTP.Exceptions.StatusError(400,' in error
			and '"Data processing failure."' in error):
		return 'Wind Toolkit reported a data processing failure'
	return None


def _run_reopt_model(directory, logger):
	"""Retry only failed resource lookups. Keep result validation with each caller."""
	folder = Path(directory)
	# OMF records Julia failures in stderr.txt and resets it on each run.
	__neoMetaModel__.runForeground(directory)
	for delay in (2, 5):
		if (folder / 'allOutputData.json').exists():
			return
		detail = _retryable_resource_error(folder)
		if not detail:
			return
		logger.warning('%s in %s. Retrying in %s seconds.', detail, directory, delay)
		time.sleep(delay)
		__neoMetaModel__.runForeground(directory)


def create_economic_microgrid(data, logger, invalidate_cache):
	'''Optimize the full site with project-wide technology choices and no outage.'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(logger, logging.Logger)
	assert isinstance(invalidate_cache, bool)
	economic = _pooled_microgrid(data['MICROGRIDS'])
	lat, lon = microgridup_hosting_cap.get_microgrid_coordinates(economic)
	directory = 'reopt_mgEconomic'
	with tempfile.TemporaryDirectory(dir='.') as staging:
		fresh = str(Path(staging, 'inputs'))
		microgridDesign.new(fresh)
		load = microgridup_validation.read_project_loads().sum(axis=1).clip(lower=0)
		load.to_csv(Path(fresh, 'loadShape.csv'), header=False, index=False)
		shutil.copyfile(Path(fresh, 'loadShape.csv'), Path(fresh, 'criticalLoadShape.csv'))
		settings = dict(data['REOPT_INPUTS'])
		if 'SITE_FUEL_GAL' in data:
			settings['fuelAvailable'] = _allocated_site_fuel(data)
		_set_allinputdata_user_parameters(fresh, settings, lat, lon)
		inputs = json.loads(Path(fresh, 'allInputData.json').read_text())
		inputs['outage_start_hour'] = 0
		inputs['outageDuration'] = 0
		inputs['fileName'] = 'loadShape.csv'
		inputs['loadShape'] = Path(fresh, 'loadShape.csv').read_text()
		inputs['criticalFileName'] = 'criticalLoadShape.csv'
		inputs['criticalLoadShape'] = inputs['loadShape']
		# The site includes meters and existing equipment outside every island.
		try:
			existing = microgridup_hosting_cap.get_microgrid_existing_generation_dict(economic, full_site=True)
		except (KeyError, TypeError, ValueError) as error:
			raise ReoptRunError(f'Cannot determine site equipment ratings: {error}') from error
		_set_technology_parameters(inputs, existing)
		if not _prepare_reopt_run(fresh, directory, inputs, invalidate_cache, logger):
			return
	_maybe_inject_wind_speed_fallback(directory, lat, lon, logger)
	_run_reopt_model(directory, logger)
	_raise_for_failed_reopt_run(directory)
	_microgrid_design_output(directory, logger)


def _multiprocessing_run(data, mg_name, checkpoints, invalidate_cache, retry_limit=None):
	'''
	This function calls _run() with the expected argument types
	'''
	immutable_data = microgridup.get_immutable_dict(data)
	logger = microgridup.setup_logging('logs.log', mg_name)
	return _run(immutable_data, mg_name, logger, invalidate_cache, checkpoints, retry_limit)


def _run(data, mg_name, logger, invalidate_cache, checkpoints=None, retry_limit=None):
	'''
	Generate full microgrid design for given microgrid spec dictionary and circuit file (used to gather distribution assets). Generate the microgrid
	specs for REOpt.

	:param data: the data
	:type data: MappingProxyType (an immutable dict)
	:param mg_name: the name of the microgrid
	:type mg_name: str
	:param logger: a logger
	:type logger: Logger
	:returns: True when this retry reused a verified checkpoint.
	'''
	assert isinstance(data, MappingProxyType)
	assert 'MICROGRIDS' in data
	assert isinstance(mg_name, str)
	assert isinstance(logger, logging.Logger)
	assert isinstance(invalidate_cache, bool)
	# - Our convention for reopt folder names could change, so keep this variable even though it's effectively a constant right now
	reopt_dirname = f'reopt_{mg_name}'
	# Rebuild the requested inputs before checking a cache. Historical island
	# runs often used the entire feeder's normal load, even for a single meter.
	mg_specific_reopt_inputs = _get_mg_specific_reopt_inputs(data, mg_name)
	if retry_limit is not None:
		# Only this solver request gets extra time. Preserve the settings
		# used to compare islands and size the pooled design.
		mg_specific_reopt_inputs['maxRuntimeSeconds'] = retry_limit
		logger.warning('Retrying %s with a %s second REopt limit.', mg_name, retry_limit)
	lat, lon = microgridup_hosting_cap.get_microgrid_coordinates(data['MICROGRIDS'][mg_name])
	existing = microgridup_hosting_cap.get_microgrid_existing_generation_dict(data['MICROGRIDS'][mg_name])
	with tempfile.TemporaryDirectory(dir='.') as staging:
		fresh = str(Path(staging, 'inputs'))
		microgridDesign.new(fresh)
		_set_allinputdata_load_shape_parameters(data, mg_name, fresh, logger)
		_set_allinputdata_outage_parameters(fresh, mg_specific_reopt_inputs['outageDuration'])
		_set_allinputdata_user_parameters(fresh, mg_specific_reopt_inputs, lat, lon)
		input_path = Path(fresh, 'allInputData.json')
		inputs = json.loads(input_path.read_text())
		_set_technology_parameters(inputs, existing)
		# Only an explicit retry can bypass the GUI's fresh-run default. Keep
		# the existing consistency checks and regenerate reports on every hit.
		reuse = checkpoints is not None and checkpoints.matches(reopt_dirname, inputs)
		if not _prepare_reopt_run(fresh, reopt_dirname, inputs, invalidate_cache and not reuse, logger, resuming=reuse):
			if reuse:
				logger.warning('Resuming %s from the verified solve in the previous attempt.', reopt_dirname)
			return reuse
	# - Run REopt
	_maybe_inject_wind_speed_fallback(reopt_dirname, lat, lon, logger)
	# - Keep the prepared inputs, so that a second REopt run can start from them as the first did
	prepared = {path.name: path.read_bytes() for path in Path(reopt_dirname).iterdir() if path.is_file()}
	_run_reopt_model(reopt_dirname, logger)
	# - REopt fails when the existing generation carries the critical load for only the first hours of the outage. After the retries of failed
	#   resource lookups, run it once more with the nearest outage start it accepts, and warn the user that this microgrid is sized for another
	#   window
	moved = _accepted_outage_start(reopt_dirname)
	if moved is not None:
		_rerun_at_outage_start(reopt_dirname, prepared, moved[0], logger)
	_raise_for_failed_reopt_run(reopt_dirname)
	if moved is not None:
		microgridup._warn_user(_moved_outage_warning(mg_name, json.loads(prepared['allInputData.json']), *moved), logger)
	# - Write output
	_microgrid_design_output(reopt_dirname, logger)
	# A moved outage no longer solves the original request.
	if checkpoints and moved is None:
		checkpoints.save(reopt_dirname, inputs, logger)
	return False


def _prepare_reopt_run(fresh, directory, inputs, invalidate_cache, logger, *, resuming=False):
	'''Install refreshed model inputs unless a matching completed solve can be used.'''
	if not invalidate_cache and _reopt_cache_matches(directory, inputs, resuming=resuming):
		logger.info('Using cached REopt results for %s', directory)
		# Render again so cached designs also show current costs and solver warnings.
		_microgrid_design_output(directory, logger)
		return False
	Path(fresh, 'allInputData.json').write_text(json.dumps(inputs, indent=4))
	if Path(directory).is_dir():
		shutil.rmtree(directory)
	Path(fresh).rename(directory)
	return True


def _reopt_cache_matches(reopt_dirname, inputs, *, resuming=False):
	'''Require matching inputs and a complete solve of those profiles.'''
	folder = Path(reopt_dirname)
	try:
		report = folder / 'cleanMicrogridDesign.html'
		if not report.is_file() or not report.stat().st_size:
			return False
		cached = json.loads((folder / 'allInputData.json').read_text())
		# Fallback arrays are injected after preparing the normal inputs. Old
		# results may have a shifted calendar or include zero-filled failed days.
		if 'windFallbackCalendarVersion' in cached or any(cached.get(k) and k not in inputs for k in _WIND_INPUTS):
			if cached.get('windFallbackCalendarVersion') != 2 or not _valid_wind_series(cached, _WIND_INPUTS, 8760):
				return False
		# A removed custom rate restores the blended tariff. Legacy callers
		# omit this key entirely, so comparing only supplied keys misses it.
		if cached.get('urdbResponse', '') != inputs.get('urdbResponse', ''):
			return False
		# OMF stamps these fields during creation and execution.
		ignored = {'created', 'runTime', 'urdbResponse'}
		if resuming:
			ignored.add('maxRuntimeSeconds')
		if any(cached[k] != v for k, v in inputs.items() if k not in ignored):
			return False
		for key in ('loadShape', 'criticalLoadShape'):
			if (folder / (key + '.csv')).read_text() != inputs[key]:
				return False
		_check_solution(folder, inputs)
	except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
		return False
	return True


def _validate_dispatch(inputs, results, outputs, scenario, load, critical, *, solver_model=None):
	"""Verify fresh or cached results against the requested load and operating limits."""
	# REopt rounds equipment ratings to hundredths of a kW and dispatch to
	# thousandths. This tolerance covers the accumulated rounding at each bus.
	tol = 0.01

	def series(device, key):
		values = microgridup_hosting_cap._dispatch_series(device, key)
		if np.any(values < -tol):
			raise ValueError(f'Negative REopt flow in {key}.')
		return values

	def rating(device, key):
		value = float(device[key])
		if not np.isfinite(value) or value < 0:
			raise ValueError(f'Invalid REopt {key}.')
		return value

	def check_channel(key, flow, charging=False):
		# OMF copies individual series directly. Matching net power alone
		# can hide imports during an outage or a spurious battery cycle.
		if key in outputs:
			if not np.array_equal(series(outputs, key), flow):
				raise ValueError(f'{key} dispatch does not match the report.')
		elif charging and np.any(flow):
			raise ValueError(f'Missing {key} in the dispatch report.')

	def check_annual(device, key, flows, report_key=None):
		if key not in device and report_key not in outputs:
			return
		energy = rating(device, key)
		# Each hourly component rounds to .001 kW. REopt rounds annual
		# production to whole kWh and annual purchases to .01 kWh.
		margin = sum(flow.size for flow in flows) * .0005 + (.5 if report_key else .005) + tol
		if abs(energy - sum(flow.sum() for flow in flows)) > margin:
			raise ValueError(f'REopt {key} differs from annual dispatch.')
		if report_key and not np.isclose(energy, float(outputs[report_key]), rtol=0, atol=tol):
			raise ValueError(f'{report_key} differs from REopt annual generation.')

	start = int(inputs['outage_start_hour']) - 1
	duration = int(inputs['outageDuration'])
	window = slice(start, start + duration) if duration else slice(0, 0)
	target = load.copy()
	target[window] = critical[window]
	grid = results['ElectricUtility']
	served = series(grid, 'electric_to_load_series_kw')
	from_grid = series(grid, 'electric_to_storage_series_kw')
	charging = from_grid.copy()
	imports = served + charging
	exports = np.zeros(8760)
	solver_model = solver_model or {}
	export_bins = solver_model.get('export_bins_by_tech', {})
	no_turndown = solver_model.get('techs', {}).get('no_turndown', ())
	if np.any(imports[window] > 0.001):
		raise ValueError('Grid imports during the specified outage.')
	check_channel('powerGridToLoad1', served)
	check_channel('powerGridToBattery1', from_grid, charging=True)
	check_annual(grid, 'annual_energy_supplied_kwh', (served, from_grid))
	for source, label in (('PV', 'PV'), ('Wind', 'Wind'), ('Generator', 'Diesel')):
		unit = results.get(source)
		power = rating(unit, 'size_kw') if unit else 0
		if not np.isclose(power, float(outputs.get(f'size{label}1', 0)), rtol=0, atol=tol):
			raise ValueError(f'{source} capacity does not match the dispatch report.')
		if not unit:
			continue
		to_load = series(unit, 'electric_to_load_series_kw')
		to_storage = series(unit, 'electric_to_storage_series_kw')
		to_grid = series(unit, 'electric_to_grid_series_kw')
		if np.any(to_grid[window] > 0.001):
			raise ValueError(f'{source} exports power during the specified outage.')
		if source in export_bins and not export_bins[source] and np.any(to_grid > tol):
			raise ValueError(f'{source} exports power without an available export path.')
		exports += to_grid
		for sink, flow in (('Load', to_load), ('Battery', to_storage), ('Grid', to_grid)):
			check_channel(f'power{label}To{sink}1', flow, charging=sink == 'Battery')
		# OpenDSS reads OMF's report, which includes curtailed generation.
		if power or f'power{label}1' in outputs:
			reported = series(outputs, f'power{label}1')
			if source != 'Generator':
				reported -= series(outputs, f'power{label}Curtailed1')
			if np.any(np.abs(reported - to_load - to_storage - to_grid) > tol):
				raise ValueError(f'{source} output does not match the dispatch report.')
		flows = (to_load, to_storage, to_grid)
		if source == 'Generator':
			generation = to_load + to_storage + to_grid
			connected = generation.copy()
			connected[window] = 0
			if inputs['dieselOnlyRunsDuringOutage'] and np.any(connected > tol):
				raise ValueError('Outage-only generator runs while the grid is available.')
			if np.any((connected > tol) & (connected < power * float(inputs['minGenLoading']) - tol)):
				raise ValueError('Generator runs below minimum loading while connected to the grid.')
			fuel = rating(unit, 'annual_fuel_consumption_gal')
			if fuel > float(inputs['fuelAvailable']) + tol:
				raise ValueError('Generator fuel use exceeds the available fuel.')
			if not np.isclose(fuel, float(outputs['fuelUsedDiesel1']), rtol=0, atol=tol):
				raise ValueError('Generator fuel use does not match the report.')
			gen = scenario['generator']
			if not gen.get('sells_energy_back_to_grid', True) and np.any(to_grid > tol):
				raise ValueError('Generator exports power with grid sales disabled.')
			# With equal half- and full-load efficiencies the REopt fuel curve
			# has no intercept. Each AC flow rounds to .001 kW and fuel to .01 gal.
			if gen['electric_efficiency_full_load'] == gen['electric_efficiency_half_load']:
				kwh_per_gallon = gen['electric_efficiency_full_load'] * gen['fuel_higher_heating_value_kwh_per_gal']
				minimum = sum(np.maximum(flow - .0005, 0).sum() for flow in (to_load, to_storage, to_grid))
				maximum = generation.sum() + 3 * len(generation) * .0005
				margin = .005 * kwh_per_gallon + tol
				if not minimum - margin <= fuel * kwh_per_gallon <= maximum + margin:
					raise ValueError('Generator fuel use is inconsistent with its hourly dispatch.')
		else:
			# Both PV and wind use OMF's solar export and curtailment controls.
			curtailment = series(unit, 'electric_curtailed_series_kw') if 'electric_curtailed_series_kw' in unit else np.zeros(8760)
			check_channel(f'power{label}Curtailed1', curtailment)
			if not inputs.get('solarCanExport', True) and np.any(to_grid > tol):
				raise ValueError(f'{source} exports power with exports disabled.')
			if not inputs.get('solarCanCurtail', True) and np.any(curtailment > tol):
				raise ValueError(f'{source} curtails power with curtailment disabled.')
			flows += (curtailment,)
			power *= series(unit, 'production_factor_series')
		if np.any(sum(flows) > power + tol):
			raise ValueError(f'{source} output exceeds available power.')
		if source in ('PV', 'Wind'):
			# REopt reports the rounded sum of hourly exports to the nearest kWh.
			if ('annual_energy_exported_kwh' in unit and
					abs(rating(unit, 'annual_energy_exported_kwh') - to_grid.sum()) > .5 + tol):
				raise ValueError(f'{source} annual exports differ from hourly grid sales.')
			# For non-turndown resources every kW must be delivered or explicitly curtailed.
			# REopt reports levelized hourly PV production and first-year hourly wind.
			if source in no_turndown:
				factor = solver_model['levelization_factor'][source] if source == 'PV' else 1
				if not np.allclose(sum(flows), power * factor, rtol=0, atol=tol):
					raise ValueError(f'{source} production does not account for all available power.')
		check_annual(unit, 'annual_energy_produced_kwh', flows, f'{label.lower()}AnnualEnergyProduced1')
		served += to_load
		charging += to_storage
	if not scenario.get('electric_utility', {}).get('allow_simultaneous_export_import', True):
		if np.any((imports > tol) & (exports > tol)):
			raise ValueError('REopt disallows simultaneous imports and exports in this scenario.')
	battery = results.get('ElectricStorage')
	kw = rating(battery, 'size_kw') if battery else 0
	kwh = rating(battery, 'size_kwh') if battery else 0
	if not np.isclose(kw, float(outputs.get('powerBattery1', 0)), rtol=0, atol=tol) or np.any(charging > kw + tol):
		raise ValueError('Battery charging or reported power is inconsistent with its rating.')
	if not np.isclose(kwh, float(outputs.get('capacityBattery1', 0)), rtol=0, atol=tol):
		raise ValueError('Battery capacity does not match the report.')
	# A disabled battery has an empty discharge and state of charge series.
	if not kw and not kwh and (outputs.get('powerBatteryToLoad1') or outputs.get('chargeLevelBattery1')):
		raise ValueError('Battery dispatch reported without storage capacity.')
	if kw or kwh or (battery and battery.get('storage_to_load_series_kw')):
		discharge = series(battery, 'storage_to_load_series_kw')
		if not kwh or np.any(discharge + charging > kw + tol):
			raise ValueError('Invalid battery capacity or dispatch.')
		reported = series(outputs, 'powerBatteryToLoad1')
		for source in ('Grid', 'PV', 'Diesel', 'Wind'):
			reported -= microgridup_hosting_cap._dispatch_series(outputs, f'power{source}ToBattery1', optional=True)
		if np.any(np.abs(reported - discharge + charging) > tol):
			raise ValueError('Battery dispatch does not match the report.')
		check_channel('powerBatteryToLoad1', discharge)
		soc = series(battery, 'soc_series_fraction')
		check_channel('chargeLevelBattery1', soc)
		attr = scenario['storage']['attr']['ElectricStorage']
		if not attr.get('can_grid_charge', True) and np.any(from_grid > tol):
			raise ValueError('Battery draws from the grid with grid charging disabled.')
		# REopt divides stored kWh by the size rounded to .01 kWh, then
		# rounds SOC to .001. Require one possible unrounded capacity that
		# satisfies both SOC extremes and the requested capacity bounds.
		least_kwh = max(kwh - .005, float(attr.get('min_kwh', 0)), (soc.max() - .0005) * kwh)
		most_kwh = min(kwh + .005, float(attr.get('max_kwh', kwh + .005)))
		reserve = float(inputs['batterySocMinFraction']) * least_kwh
		if least_kwh > most_kwh + 1e-8 or reserve > (soc.min() + .0005) * kwh + 1e-8:
			raise ValueError('Battery state of charge is outside the operating range.')
		# Match REopt's hourly energy balance. The reported SOC at both
		# endpoints is rounded to 0.001 of capacity.
		initial = soc[-1] if attr.get('optimize_soc_init_fraction') else attr['soc_init_fraction']
		change = ((charging - from_grid) * attr['charge_efficiency'] + from_grid * attr['grid_charge_efficiency']
				  - discharge / attr['discharge_efficiency'])
		if not np.allclose(np.diff(soc, prepend=initial) * kwh, change, rtol=0, atol=kwh * .001 + tol):
			raise ValueError('Battery dispatch does not match its stored energy.')
		# A pair of rounded SOC readings can conceal a small energy change,
		# but each reading must also be consistent with the entire preceding
		# dispatch. Carry the range of possible stored kWh forward so repeated
		# steps cannot spend the same rounding allowance over and over.
		if attr.get('optimize_soc_init_fraction'):
			low, high = (initial - .0005) * kwh, (initial + .0005) * kwh
		else:
			low, high = initial * least_kwh, initial * most_kwh
		for hour, (delta, level) in enumerate(zip(change, soc), 1):
			low = max(low + delta - tol, (level - .0005) * kwh, reserve)
			high = min(high + delta + tol, (level + .0005) * kwh, most_kwh)
			if low > high + 1e-8:
				raise ValueError(f'Battery dispatch conflicts with stored energy at hour {hour}.')
		served += discharge
	if np.any(np.abs(served - target) > tol):
		raise ValueError('Hourly dispatch does not meet the requested load.')


def _validate_sizes(inputs, results):
	"""Compare total equipment ratings with the bounds sent to REopt."""
	def check(technology, setting, field='size_kw', minimum_offset=0, maximum_offset=0):
		size = float(results.get(technology, {}).get(field, 0))
		minimum = float(inputs[setting + 'Min']) + minimum_offset
		maximum = float(inputs[setting + 'Max']) + maximum_offset
		if not minimum - .01 <= size <= maximum + .01:
			raise ValueError(f'{technology} {field} {size} is outside the requested range {minimum} to {maximum}.')

	# PV and generators take bounds on new kW. OMF adds existing wind to
	# the upper bound alone. Both storage limits refer to total capacity.
	for source, setting, key in (('PV', 'solar', 'solarExisting'), ('Generator', 'diesel', 'genExisting')):
		existing = float(inputs[key])
		check(source, setting, minimum_offset=existing, maximum_offset=existing)
	check('Wind', 'wind', maximum_offset=float(inputs['windExisting']))
	check('ElectricStorage', 'batteryPower')
	check('ElectricStorage', 'batteryCapacity', 'size_kwh')


def _validate_report_inputs(inputs, outputs):
	"""OMF passes existing assets and unit costs through to the feeder and cost reports."""
	existing = {'sizePVExisting1': 'solarExisting', 'sizeDieselExisting1': 'genExisting',
		'windExisting1': 'windExisting', 'batteryKwExisting1': 'batteryKwExisting',
		'batteryKwhExisting1': 'batteryKwhExisting'}
	prices = ('analysisYears', 'solarCost', 'dieselGenCost', 'windCost', 'batteryPowerCost', 'batteryCapacityCost')
	# Feeder construction does arithmetic on the JSON values directly.
	sizes = ('sizePV1', 'sizeDiesel1', 'sizeWind1', 'powerBattery1', 'capacityBattery1')
	for key in (*sizes, *existing, *(setting + '1' for setting in prices)):
		if key in outputs and not microgridup_validation._is_number(outputs[key]):
			raise ValueError(f'Invalid numeric field in the dispatch report: {key}.')
	for key, setting in existing.items():
		# A missing field means zero in _get_gen_ob_from_reopt. Even with
		# correct total kW that can cause us to buy existing equipment twice.
		if outputs.get(key, 0) != float(inputs.get(setting, 0)):
			raise ValueError(f'{key} differs from the existing equipment.')
	for setting in prices:
		key = setting + '1'
		if key in outputs and outputs[key] != float(inputs[setting]):
			raise ValueError(f'{key} differs from the requested {setting}.')


def _validate_financials(results, outputs):
	"""Reconcile the report's unadjusted dollars with this REopt solve."""
	financial = results['Financial']
	tariff = results['ElectricTariff']
	amounts = {
		'totalCost1': financial['lcc'],
		'totalCostBAU1': financial['lcc_bau'],
		'savings1': financial['npv'],
		'initial_capital_costs1': financial['initial_capital_costs'],
		'initial_capital_costs_after_incentives1': financial['initial_capital_costs_after_incentives'],
		'yearOneOMCostsBeforeTax1': round(financial['year_one_om_costs_before_tax']),
		'demandCostBAU1': tariff['lifecycle_demand_cost_after_tax_bau'],
		'demandCost1': tariff['lifecycle_demand_cost_after_tax'],
		'energyCostBAU1': tariff['lifecycle_energy_cost_after_tax_bau'],
		'energyCost1': tariff['lifecycle_energy_cost_after_tax'],
	}
	# Keep the before-tax bill separate from the export credit in the pro forma.
	# Older OMF runs only include the gross bill.
	for scenario, suffix in (('', '1'), ('_bau', 'BAU1')):
		bill = 'year_one_bill_before_tax' + scenario
		credit = 'year_one_export_benefit_before_tax' + scenario
		if 'yearOneBill' + suffix in outputs:
			amounts['yearOneBill' + suffix] = tariff[bill]
		if 'netYearOneBill' + suffix in outputs:
			amounts['yearOneExportBenefit' + suffix] = tariff[credit]
			amounts['netYearOneBill' + suffix] = tariff[bill] - tariff[credit]
	if 'fuelUsedDieselRounded1' in outputs:
		amounts['fuelUsedDieselRounded1'] = round(results['Generator']['annual_fuel_consumption_gal'])
	for key, expected in amounts.items():
		reported = outputs[key]
		if (type(reported) not in (int, float) or type(expected) not in (int, float)
				or not np.isfinite(expected) or not np.isclose(reported, expected, rtol=0, atol=.01)):
			raise ValueError(f'Missing or inconsistent reported cost: {key}.')
	# REopt rounds the difference of the two lifecycle costs to cents.
	if not np.isclose(financial['lcc_bau'] - financial['lcc'], financial['npv'], rtol=0, atol=.01):
		raise ValueError('Net present value differs from the change in lifecycle cost.')
	# Free cash flows include year zero. The project series is incremental,
	# while freeCashFlows1 is the site's entire proposed operating scenario.
	if 'offtaker_annual_free_cashflows' in financial or 'freeCashFlows1' in outputs:
		years = int(outputs['analysisYears1']) + 1
		def cash_flow(source, key):
			values = np.asarray(source[key], dtype=float)
			if values.shape != (years,) or not np.isfinite(values).all():
				raise ValueError(f'Incomplete annual cash flow: {key}.')
			return values

		proposed = cash_flow(financial, 'offtaker_annual_free_cashflows')
		if not np.array_equal(proposed, cash_flow(outputs, 'freeCashFlows1')):
			raise ValueError('Site cash flows differ from REopt.')
		if 'projectFreeCashFlows1' in outputs:
			baseline = cash_flow(financial, 'offtaker_annual_free_cashflows_bau')
			if not np.allclose(proposed - baseline, cash_flow(outputs, 'projectFreeCashFlows1'), rtol=0, atol=.005):
				raise ValueError('Project cash flows differ from annual savings against the baseline.')


def _validate_solver_prices(folder, inputs, scenario):
	"""Check the prices sent to REopt even when its results and the OMF report agree."""
	# The raw OMF request preserves the custom tariff and pre-curve PV price.
	# Older saved runs may have only the serialized Julia inputs.
	rate = microgridup_validation._custom_rate_text(inputs)
	custom = json.loads(rate) if rate.strip() else None
	path = folder / 'Scenario_test_POST.json'
	if path.is_file():
		request = json.loads(path.read_text())
		expected = {'wholesale_rate': float(inputs['wholesaleCost'])}
		if custom is not None:
			expected['urdb_response'] = custom
		elif inputs.get('urdbLabelSwitch'):
			expected['urdb_label'] = str(inputs['urdbLabel'])
		else:
			expected.update(blended_annual_energy_rate=float(inputs['energyCost']),
				blended_annual_demand_rate=float(inputs['demandCost']))
		if request['ElectricTariff'] != expected:
			raise ValueError('Submitted electricity tariff differs from the requested rates.')
		if 'PV' in request and request['PV']['installed_cost_per_kw'] != float(inputs['solarCost']):
			raise ValueError('Submitted PV price differs from the requested solarCost.')

	# A flat rate must still be flat in the model. Custom rate schedules
	# replace both blended rates. REopt represents wholesale sales as credits.
	tariff = scenario.get('electric_tariff', {})
	def check_rate(rates, key, setting, count, sign=1):
		if key in rates:
			series = np.asarray(rates[key])
			if series.size != count or not np.all(series == sign * float(inputs[setting])):
				raise ValueError(f'REopt tariff differs from the requested {setting}.')

	if custom is None and not inputs.get('urdbLabelSwitch'):
		check_rate(tariff, 'energy_rates', 'energyCost', 8760)
		check_rate(tariff, 'monthly_demand_rates', 'demandCost', 12)
	check_rate(tariff.get('export_rates', {}), 'WHL', 'wholesaleCost', 8760, sign=-1)


def _validate_solver_inputs(model, inputs, results, start, duration):
	"""Check the actual REopt time index, equipment controls and resource profiles."""
	if model.get('hours_per_time_step', 1) != 1 or ('time_steps' in model and model['time_steps'] != list(range(1, 8761))):
		raise ValueError('REopt did not use the requested hourly calendar.')
	if 'time_steps_without_grid' in model and model['time_steps_without_grid'] != list(range(start, start + duration)):
		raise ValueError('REopt outage time steps differ from the requested window.')
	if 'time_steps_with_grid' in model:
		connected = [hour for hour in range(1, 8761) if not start <= hour < start + duration]
		if model['time_steps_with_grid'] != connected:
			raise ValueError('REopt grid-connected hours conflict with the requested outage.')
	# A feasible size can fall within both the old and new parameter bounds.
	# Compare the controls actually sent to REopt as well as the selected size.
	def check_settings(label, settings, mapping):
		for key, setting in mapping.items():
			if key in settings and float(settings[key]) != float(inputs[setting]):
				raise ValueError(f'{label} {key} differs from the requested {setting}.')

	scenario = model['s']
	check_settings('Site', scenario.get('site', {}), {'latitude': 'latitude', 'longitude': 'longitude'})
	check_settings('Financial', scenario.get('financial', {}), {
		'analysis_years': 'analysisYears', 'offtaker_discount_rate_fraction': 'discountRate',
		'value_of_lost_load_per_kwh': 'value_of_lost_load',
		'om_cost_escalation_rate_fraction': 'omCostEscalator'})
	renewable = {'can_curtail': 'solarCanCurtail', 'can_net_meter': 'solarCanExport',
		'can_wholesale': 'solarCanExport', 'can_export_beyond_nem_limit': 'solarCanExport'}
	if scenario.get('pvs'):
		# OMF supplies a single array of pooled PV, with limits on additions.
		pv = scenario['pvs'][0]
		if not isinstance(pv.get('installed_cost_per_kw'), list):
			check_settings('PV', pv, {'installed_cost_per_kw': 'solarCost'})
		check_settings('PV', pv, {
			**renewable, 'min_kw': 'solarMin', 'max_kw': 'solarMax', 'existing_kw': 'solarExisting',
			'federal_itc_fraction': 'solarItcPercent', 'macrs_option_years': 'solarMacrsOptionYears'})
	wind = scenario.get('wind', {})
	check_settings('Wind', wind, {**renewable, 'min_kw': 'windMin',
		'installed_cost_per_kw': 'windCost', 'federal_itc_fraction': 'windItcPercent',
		'macrs_option_years': 'windMacrsOptionYears'})
	if 'max_kw' in wind and float(wind['max_kw']) != float(inputs['windMax']) + float(inputs['windExisting']):
		raise ValueError('Wind max_kw differs from the total of windMax and windExisting.')
	check_settings('Generator', scenario.get('generator', {}), {
		'min_kw': 'dieselMin', 'max_kw': 'dieselMax', 'existing_kw': 'genExisting',
		'fuel_avail_gal': 'fuelAvailable', 'min_turn_down_fraction': 'minGenLoading',
		'installed_cost_per_kw': 'dieselGenCost', 'fuel_cost_per_gallon': 'dieselFuelCostGal',
		'emissions_factor_lb_CO2_per_gal': 'dieselCO2Factor',
		'om_cost_per_kw': 'dieselOMCostKw', 'om_cost_per_kwh': 'dieselOMCostKwh',
		'macrs_option_years': 'dieselMacrsOptionYears', 'only_runs_during_grid_outage': 'dieselOnlyRunsDuringOutage'})
	storage = scenario.get('storage', {}).get('attr', {}).get('ElectricStorage', {})
	check_settings('Battery', storage, {
		'min_kw': 'batteryPowerMin', 'max_kw': 'batteryPowerMax', 'min_kwh': 'batteryCapacityMin',
		'max_kwh': 'batteryCapacityMax', 'soc_min_fraction': 'batterySocMinFraction',
		'installed_cost_per_kw': 'batteryPowerCost', 'installed_cost_per_kwh': 'batteryCapacityCost',
		'replace_cost_per_kw': 'batteryPowerCostReplace', 'replace_cost_per_kwh': 'batteryCapacityCostReplace',
		'inverter_replacement_year': 'batteryPowerReplaceYear', 'battery_replacement_year': 'batteryCapacityReplaceYear',
		'total_itc_fraction': 'batteryItcPercent', 'macrs_option_years': 'batteryMacrsOptionYears'})
	# REopt serializes the production factors in techs.all order, one row per hour.
	if 'production_factor' in model:
		techs = model['techs']['all']
		factors = np.asarray(model['production_factor'], dtype=float)
		for source in ('PV', 'Wind'):
			if source in results and (source not in techs or factors.shape != (8760, len(techs)) or
					not np.array_equal(factors[:, techs.index(source)], results[source]['production_factor_series'])):
				raise ValueError(f'{source} production factor differs from the solver inputs.')


# REopt records the design and existing-system baseline separately. Old OMF
# releases recorded only the design status, without JuMP termination data.
SOLUTION_STOPS = {
	'optimal': ('OPTIMAL',),
	'timed-out': ('TIME_LIMIT',),
	'suboptimal': ('ITERATION_LIMIT', 'NODE_LIMIT', 'OBJECTIVE_LIMIT', 'SOLUTION_LIMIT'),
}


def _validate_solver_status(results, outputs):
	status = results['status']
	if outputs['solverStatus1'] != status or results.get('Messages', {}).get('errors'):
		raise ValueError(f'No consistent solution (REopt status {status}).')
	if status in ('optimal', 'timed-out') and not any(key in results for key in (
			'status_bau', 'termination_status', 'primal_status', 'termination_status_bau', 'primal_status_bau')):
		return  # Legacy pair. The hourly and financial checks below still apply.
	for suffix, case in (('', 'design'), ('_bau', 'existing-system baseline')):
		label = results.get('status' + suffix)
		stop = results.get('termination_status' + suffix)
		if (results.get('primal_status' + suffix) != 'FEASIBLE_POINT' or
				not isinstance(label, str) or stop not in SOLUTION_STOPS.get(label, ())):
			raise ValueError(f'No verified feasible REopt {case} (status {label}).')


def _check_solution(folder, inputs):
	"""Validate the same result files for fresh solves and cache hits."""
	results = json.loads((folder / 'results.json').read_text())
	outputs = json.loads((folder / 'allOutputData.json').read_text())
	_validate_solver_status(results, outputs)
	# REopt omits ElectricStorage when either capacity limit is zero. OMF
	# then skips the two inventory fields along with the storage dispatch.
	# Restore only missing metadata, never a conflicting rating or dispatch.
	inventory = {}
	if ('ElectricStorage' not in results and outputs.get('powerBattery1') == outputs.get('capacityBattery1') == 0
			and (float(inputs['batteryPowerMax']) == 0 or float(inputs['batteryCapacityMax']) == 0)):
		inventory = {key + '1': float(inputs[key]) for key in ('batteryKwExisting', 'batteryKwhExisting')
			if key + '1' not in outputs and key in inputs}
		outputs.update(inventory)
	_validate_report_inputs(inputs, outputs)
	_validate_financials(results, outputs)
	# An interrupted rerun can leave old result files alongside new inputs.
	# Parse every row. np.fromstring silently stops at the first invalid token.
	try:
		load = np.asarray(inputs['loadShape'].splitlines(), dtype=float)
		critical = np.asarray(inputs['criticalLoadShape'].splitlines(), dtype=float)
	except ValueError:
		raise ValueError('Invalid numeric row in the requested load profile.') from None
	model = json.loads((folder / 'REoptInputs.json').read_text())
	scenario = model['s']
	_validate_solver_prices(folder, inputs, scenario)
	demand = results['ElectricLoad']
	profiles = [(load, demand['load_series_kw']), (critical, demand['critical_load_series_kw']), (load, outputs['load1'])]
	if 'electric_load' in scenario:
		solver_load = scenario['electric_load']
		if 'year' in solver_load and float(solver_load['year']) != float(inputs['year']):
			raise ValueError('REopt load year differs from the requested year.')
		profiles.extend([(load, solver_load['loads_kw']), (critical, solver_load['critical_loads_kw'])])
	for expected, series in profiles:
		actual = np.asarray(series, dtype=float)
		if expected.shape != (8760,) or actual.shape != expected.shape or not np.isfinite(actual).all() or not np.allclose(expected, actual, rtol=1e-9, atol=1e-8):
			raise ValueError('REopt load profile differs from the requested profile.')
	if 'annual_calculated_kwh' in demand and not np.isclose(float(demand['annual_calculated_kwh']), load.sum(), rtol=0, atol=.01):
		raise ValueError('REopt annual energy differs from the requested load.')
	grid = scenario['electric_utility']
	start = int(inputs['outage_start_hour'])
	duration = int(inputs['outageDuration'])
	end = start + duration - 1 if duration else 0
	if (start != float(inputs['outage_start_hour']) or duration != float(inputs['outageDuration'])
			or not ((start == end == duration == 0) or 1 <= start <= end <= 8760)):
		raise ValueError('Invalid requested outage window.')
	if (grid['outage_start_time_step'], grid['outage_end_time_step']) != (start, end):
		raise ValueError('REopt outage differs from the requested window.')
	_validate_sizes(inputs, results)
	_validate_solver_inputs(model, inputs, results, start, duration)
	_validate_dispatch(inputs, results, outputs, scenario, load, critical, solver_model=model)
	microgridup_resilience.hourly_survival(folder, outputs)
	if inventory:
		# Downstream feeder construction and reports read this file directly.
		# Publish the updated report only after all consistency checks pass.
		with tempfile.TemporaryDirectory(dir=folder) as staging:
			report = Path(staging, 'allOutputData.json')
			report.write_text(json.dumps(outputs))
			report.replace(folder / report.name)
	return results['status']


def _reopt_baseline_error(folder, errors):
	"""Explain known REopt errors without inferring feasibility from a failed pair of solves."""
	# REopt.jl includes the full critical load series in this BoundsError.
	message = str(errors)
	for case in ('proposed design', 'existing system'):
		timeout = f'REopt reached the time limit without a feasible solution for the {case}.'
		if timeout in message:
			return timeout + ' Try increasing Maximum REopt Run-time.'
	if 'BoundsError(' in message and ':8761,' in message and 'bau_inputs.jl' in message:
		return ('REopt attempted to read hour 8761 while preparing the existing-system baseline. '
			'The proposed design could not be assessed.')
	if 'REopt scenarios solved either with errors or non-optimal solutions.' not in message:
		return None

	# REopt.jl reports a single error if either solve fails. In 0.59.2 it can
	# require unserved load in the baseline for one hour too many.
	detail = ('REopt returned no usable comparison of the existing-system baseline and proposed design. '
		'The solver did not identify which case failed.')
	try:
		scenario = json.loads((Path(folder) / 'REoptInputs.json').read_text())['s']
		grid = scenario['electric_utility']
		start, end = grid['outage_start_time_step'], grid['outage_end_time_step']
		if 1 <= start == end <= 8760:
			detail += ' For a one-hour outage, REopt can require the baseline to serve loads beyond existing capacity.'
		elif 1 <= start < end <= 8760 and (scenario['generator']['existing_kw'] > 0 or
				any(pv['existing_kw'] > 0 for pv in scenario['pvs'])):
			detail += ' If existing equipment can serve only part of the outage, check for an extra hour of required service in the baseline.'
	except (OSError, ValueError, TypeError, KeyError):
		pass  # Keep the original error when the scenario is missing or incomplete.
	return detail


def _baseline_carried_hours(critical, existing_solar, generator):
	'''
	Count the hours from the start of an outage for which the existing generation carries the critical load, the way REopt.jl 0.59.2 counts them
	for its business-as-usual baseline (bau_outage_check() in core/bau_inputs.jl). REopt then asks the baseline to serve one hour more than this
	count, so the baseline is infeasible unless the count is 0 or covers the whole outage

	:param critical: the critical load of each outage hour in kW
	:type critical: numpy.ndarray
	:param existing_solar: the output of the existing solar in each outage hour in kW, or None when the microgrid has no existing solar
	:type existing_solar: numpy.ndarray or None
	:param generator: REopt's generator inputs, with existing_kw, fuel_avail_gal, electric_efficiency_full_load, electric_efficiency_half_load,
		fuel_higher_heating_value_kwh_per_gal and min_turn_down_fraction
	:type generator: dict
	:return: the hours carried, from 0 to the length of the outage
	:rtype: int
	'''
	existing_kw = float(generator['existing_kw'])
	# - With no existing generation REopt counts no hour
	if existing_kw <= 0 and existing_solar is None:
		return 0
	if existing_kw <= 0:
		# - Solar alone carries an hour when it covers the whole critical load of that hour
		short = np.flatnonzero(critical - existing_solar > 0)
		return int(short[0]) if short.size else len(critical)
	# - A generator covers what the solar leaves, within its rating and its fuel, and runs at least at its minimum turn-down. Its fuel use per
	#   hour is a straight line through its full-load and half-load efficiencies, as utils.jl fuel_slope_and_intercept() has it
	solar = np.zeros(len(critical)) if existing_solar is None else existing_solar
	full_load_kwht = 1 / float(generator['electric_efficiency_full_load'])
	half_load_kwht = .5 / float(generator['electric_efficiency_half_load'])
	slope = (full_load_kwht - half_load_kwht) / .5 / float(generator['fuel_higher_heating_value_kwh_per_gal'])
	intercept = (full_load_kwht - (full_load_kwht - half_load_kwht) / .5) / float(generator['fuel_higher_heating_value_kwh_per_gal'])
	fuel = float(generator['fuel_avail_gal'])
	for hour, (load, output) in enumerate(zip(critical, solar)):
		unmet = load - output
		if unmet > 0:
			available = min((fuel - intercept) / slope if slope else np.inf, existing_kw)
			running = max(min(unmet, available), float(generator['min_turn_down_fraction']) * existing_kw)
			fuel -= intercept + slope * running
			if running < unmet:
				return hour
	return len(critical)


def _baseline_accepts(critical, existing_solar, generator, start, duration):
	'''
	Say whether REopt.jl 0.59.2 can build its business-as-usual baseline for an outage, which is when the existing generation carries the
	critical load for none of the outage, or for all of it with the hour after the outage still in the year

	:param critical: the critical load of the year in kW, 8,760 values
	:type critical: numpy.ndarray
	:param existing_solar: the output of the existing solar for the year in kW, 8,760 values, or None when the microgrid has no existing solar
	:type existing_solar: numpy.ndarray or None
	:param generator: REopt's generator inputs, as _baseline_carried_hours() takes them
	:type generator: dict
	:param start: the first hour of the outage, counted from 1 as REopt counts time steps
	:type start: int
	:param duration: the length of the outage in hours
	:type duration: int
	:rtype: bool
	'''
	window = slice(start - 1, start - 1 + duration)
	carried = _baseline_carried_hours(critical[window], None if existing_solar is None else existing_solar[window], generator)
	return carried == 0 or (carried == duration and start + duration <= len(critical))


def _accepted_outage_start(reopt_dirname):
	'''
	Find the outage start for a REopt run that failed only because its baseline must serve one hour more than the existing generation carries.
	The search goes out hour by hour to 24 hours either way, the later start first when two are equally near. Every other outcome, a run that
	solved, another failure, or no accepted start in range, returns None and keeps upstream's handling

	:param reopt_dirname: the folder of the REopt run
	:type reopt_dirname: str
	:return: the accepted start counted from 1 and the hours the existing generation carries at the requested start, or None
	:rtype: tuple or None
	'''
	assert isinstance(reopt_dirname, str)
	folder = Path(reopt_dirname)
	if (folder / 'allOutputData.json').is_file():
		return None
	try:
		results = json.loads((folder / 'results.json').read_text())
		model = json.loads((folder / 'REoptInputs.json').read_text())
	except (OSError, ValueError):
		return None
	# - REopt reports this failure only as one of its two models not solving
	if not isinstance(results, dict) or results.get('status') != 'error' or \
			'REopt scenarios solved either with errors or non-optimal solutions.' not in str(results.get('Messages')):
		return None
	try:
		scenario = model['s']
		start = int(scenario['electric_utility']['outage_start_time_step'])
		end = int(scenario['electric_utility']['outage_end_time_step'])
		critical = np.asarray(scenario['electric_load']['critical_loads_kw'], dtype=float)
		techs = model['techs']['all']
		# - REopt writes its production factors as one row of technologies for each hour
		factors = np.asarray(model['production_factor'], dtype=float)
		if factors.shape != (8760, len(techs)):
			raise ValueError('Unexpected layout of the production factors.')
		existing_solar = None
		for pv in scenario['pvs']:
			if float(pv['existing_kw']) > 0:
				output = float(pv['existing_kw']) * factors[:, techs.index(pv['name'])]
				existing_solar = output if existing_solar is None else existing_solar + output
		generator = scenario['generator']
		hourly = scenario['settings']['time_steps_per_hour'] == 1
		carried = _baseline_carried_hours(critical[start - 1:end], None if existing_solar is None else existing_solar[start - 1:end], generator)
	except (KeyError, TypeError, ValueError, IndexError):
		return None
	# - A one-hour outage fails in REopt for another reason, which upstream's message covers
	if not hourly or critical.shape != (8760,) or not 1 <= start < end <= 8760:
		return None
	duration = end - start + 1
	if _baseline_accepts(critical, existing_solar, generator, start, duration):
		return None
	for offset in range(1, 25):
		for candidate in (start + offset, start - offset):
			if 1 <= candidate and candidate + duration - 1 <= 8760 and _baseline_accepts(critical, existing_solar, generator, candidate, duration):
				return candidate, carried
	return None


def _rerun_at_outage_start(reopt_dirname, prepared, start, logger):
	'''
	Run REopt again in the same folder from the inputs prepared for the first run, with another outage start. The run goes through
	_run_reopt_model(), so that a failed resource lookup is retried as in the first run

	:param reopt_dirname: the folder of the REopt run
	:type reopt_dirname: str
	:param prepared: the name and content of every file of the folder before the first run
	:type prepared: dict
	:param start: the outage start, counted from 1 as REopt counts time steps
	:type start: int
	:param logger: a logger
	:type logger: Logger
	:rtype: None
	'''
	folder = Path(reopt_dirname)
	# - Clear what the failed run wrote, so that nothing of it can pass for a result of the second run
	for path in folder.iterdir():
		if path.is_dir():
			shutil.rmtree(path)
		else:
			path.unlink()
	for name, content in prepared.items():
		(folder / name).write_bytes(content)
	inputs = json.loads(prepared['allInputData.json'])
	inputs['outage_start_hour'] = start
	(folder / 'allInputData.json').write_text(json.dumps(inputs, indent=4))
	_run_reopt_model(reopt_dirname, logger)


def _moved_outage_warning(mg_name, inputs, start, carried):
	'''
	Return the warning for a microgrid whose outage was moved to a start that REopt accepts

	:param mg_name: the name of the microgrid
	:type mg_name: str
	:param inputs: the allInputData.json that MicrogridUP prepared for the microgrid, with the start it picked
	:type inputs: dict
	:param start: the start used, counted from 1 as REopt counts time steps
	:type start: int
	:param carried: the hours the existing generation carries at the picked start
	:type carried: int
	:rtype: str
	'''
	picked = int(inputs['outage_start_hour'])
	duration = int(inputs['outageDuration'])

	def date(step):
		# - Hour 1 of the year starts at midnight on January 1, as on the Control tab
		return (pd.Timestamp(int(inputs['year']), 1, 1) + pd.Timedelta(hours=step - 1)).strftime('%Y-%m-%d %H:%M')

	return (f'{mg_name} is sized for a {duration}-hour outage starting {date(start)} (hour {start:,} of the year) instead of {date(picked)} '
		f'(hour {picked:,}), the start MicrogridUP picked around its critical load peak. REopt finds no solution at the picked start, because the '
		f'existing generation of {mg_name} carries its critical load for the first {carried} {"hour" if carried == 1 else "hours"} of that outage '
		'but not for all of it.')


def _raise_for_failed_reopt_run(reopt_dirname):
	'''
	Raise a ReoptRunError that says why a REopt run failed when its folder has no allOutputData.json. omf doesn't raise an exception when a REopt run
	fails: it writes the error to stderr.txt and leaves allOutputData.json unwritten

	:param reopt_dirname: the folder of the REopt run
	:type reopt_dirname: str
	:rtype: None
	'''
	assert isinstance(reopt_dirname, str)
	if os.path.isfile(f'{reopt_dirname}/allOutputData.json'):
		folder = Path(reopt_dirname)
		try:
			_check_solution(folder, json.loads((folder / 'allInputData.json').read_text()))
		except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
			raise ReoptRunError(f'Unusable REopt result in {folder}: {exc}') from exc
		return
	detail = _retryable_resource_error(Path(reopt_dirname))
	if detail:
		raise ReoptRunError(f'{detail} while fetching resource data for {reopt_dirname}.')
	# OMF can fail reading missing outputs after REopt has written a more specific error.
	try:
		with open(f'{reopt_dirname}/results.json') as f:
			results = json.load(f)
			status = results.get('status')
	except (OSError, ValueError, AttributeError):
		status = None
	if status == 'timed-out':
		# A time-limited incumbent with output is already checked above.
		raise ReoptRunError(f'REopt reached its time limit without writing {reopt_dirname}/allOutputData.json.')
	if status == 'suboptimal':
		raise ReoptRunError(f'REopt stopped early without writing {reopt_dirname}/allOutputData.json. The dispatch cannot be verified.')
	if status == 'error':
		messages = results.get('Messages')
		detail = _reopt_baseline_error(reopt_dirname, messages.get('errors')) if isinstance(messages, dict) else None
		raise ReoptRunError(f'REopt failed ({reopt_dirname}/results.json). ' + (detail or 'Check the solver messages for details.'))
	try:
		with open(f'{reopt_dirname}/stderr.txt') as f:
			lines = f.read().rstrip().splitlines()
	except OSError:
		raise ReoptRunError(f'REopt stopped without writing {reopt_dirname}/allOutputData.json or {reopt_dirname}/stderr.txt.') from None
	if lines and lines[-1].strip().endswith('Killed'):
		raise ReoptRunError(f'The operating system stopped REopt ("Killed" at the end of {reopt_dirname}/stderr.txt), most likely because there wasn\'t enough memory.')
	# - When Julia fails, omf puts all of Julia's output in a Python error. Julia's own error starts at "ERROR: " and ends where its
	#   "Stacktrace:" starts. Otherwise the last lines of the Python traceback show the error and where it happened
	julia_error_start = next((i for i, line in enumerate(lines) if 'ERROR: ' in line), None)
	if julia_error_start is None:
		excerpt = lines[-3:]
	else:
		excerpt = [lines[julia_error_start][lines[julia_error_start].index('ERROR: '):]]
		for line in lines[julia_error_start + 1:julia_error_start + 10]:
			if line.strip() == 'Stacktrace:':
				break
			excerpt.append(line)
	raise ReoptRunError(f'REopt failed. From {reopt_dirname}/stderr.txt:\n' + '\n'.join(f'    {line[:300]}' for line in excerpt))


def _set_allinputdata_load_shape_parameters(data, mg_name, reopt_dirname, logger):
	'''
	Use the meters assigned to this island for both normal operation and outage sizing.
	Crediting a feeder's entire normal load to each island duplicates bill savings.

	:param data: the data
	:type data: MappingProxyType (an immutable dict)
	:param mg_name: the name of a microgrid
	:type mg_name: str
	:param reopt_dirname: a directory name within which to do a run of omf.models.microgridDesign
    :type reopt_dirname: str
    :param logger: a logger
	:type logger: Logger
	:rtype: None
	'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(mg_name, str)
	assert isinstance(reopt_dirname, str)
	assert isinstance(logger, logging.Logger)
	load_df = pd.read_csv('loads.csv')
	# Use the same meter aliases as validation and load shedding, including non-ASCII names.
	load_df.columns = load_df.columns.str.casefold()
	assigned = list(dict.fromkeys(name.casefold() for name in data['MICROGRIDS'][mg_name]['loads']))
	critical = {name.casefold() for name in data['CRITICAL_LOADS']}
	column_selection = [name for name in assigned if name in critical]
	load_shape_series = load_df[assigned].sum(axis=1).clip(lower=0)
	load_shape_series.to_csv(reopt_dirname + '/loadShape.csv', header=False, index=False)
	# - <reopt_dirname>/allInputData.json was already created by microgridDesign.new, so read it
	with open(reopt_dirname + '/allInputData.json') as f:
		allInputData = json.load(f)
	allInputData['fileName'] = 'loadShape.csv'
	with open(reopt_dirname + '/loadShape.csv') as f:
		allInputData['loadShape'] = f.read()
	critical_load_shape_series = load_df[column_selection].sum(axis=1).clip(lower=0)
	critical_load_shape_series.to_csv(reopt_dirname + '/criticalLoadShape.csv', header=False, index=False)
	with open(reopt_dirname + '/criticalLoadShape.csv') as f:
		allInputData['criticalLoadShape'] = f.read()
	allInputData['criticalFileName'] = 'criticalLoadShape.csv'
	with open(reopt_dirname + '/allInputData.json', 'w') as f:
		json.dump(allInputData, f, indent=4)


def _peak_outage_start(profile, duration):
	"""Zero-based start of a full outage window centered on the first critical peak."""
	if not 1 <= duration <= len(profile):
		raise ValueError('Outage duration must be positive and fit in the critical load profile.')
	return min(len(profile) - duration, max(0, int(np.argmax(profile)) - duration // 2))


def _set_allinputdata_outage_parameters(reopt_dirname, outage_duration):
	'''
	Set allInputData['outage_start_hour'] which is relevant for microgridDesign.py

	:param reopt_dirname: the REopt folder
    :type reopt_dirname: str
    :param outage_duration: the length of the outage
	:type outage_duration: int
    :rtype: None
	'''
	assert isinstance(reopt_dirname, str)
	assert isinstance(outage_duration, int)
	with open(reopt_dirname + '/allInputData.json') as f:
		allInputData = json.load(f)
	# REopt uses one-based inclusive hours. Keep the full duration at either year boundary.
	mg_load_series = pd.read_csv(f'{reopt_dirname}/criticalLoadShape.csv', header=None)[0]
	allInputData['outage_start_hour'] = _peak_outage_start(mg_load_series, outage_duration) + 1
	with open(reopt_dirname + '/allInputData.json', 'w') as f:
		json.dump(allInputData, f, indent=4)


def _set_allinputdata_user_parameters(reopt_dirname, mg_specific_reopt_inputs, lat, lon):
	'''
	- We used to use ["electric_load"]["critical_load_fraction"] to set ["electric_load"]["critical_loads_kw"], but we no longer do. Instead, we set
	  ["electric_load"]["critical_loads_kw"] directly
	- ["electric_load"]["critical_load_fraction"] is still set in microgridDesign.py, but the REopt output shows it isn't used when
	  ["electric_load"]["critical_loads_kw"] is set directly, so it's fine

	:param reopt_dirname: the REopt folder
	:type reopt_dirname: str
	:param mg_specific_reopt_inputs: the mg-specific REopt inputs specified by the user that are relevant for microgridDesign.py
	:type mg_specific_reopt_inputs: str
	:param lat: latitude
	:type lat: float
	:param lon: longitude
	:type lon: float
	:rtype: None
	'''
	assert isinstance(reopt_dirname, str)
	assert isinstance(mg_specific_reopt_inputs, dict)
	assert isinstance(lat, float)
	assert isinstance(lon, float)
	with open(reopt_dirname + '/allInputData.json') as f:
		allInputData = json.load(f)
	allInputData.update(mg_specific_reopt_inputs)
	allInputData['urdbResponse'] = microgridup_validation._custom_rate_text(mg_specific_reopt_inputs)
	allInputData['latitude'] = lat
	allInputData['longitude'] = lon
	with open(reopt_dirname + '/allInputData.json', 'w') as f:
		json.dump(allInputData, f, indent=4)


def _set_technology_parameters(inputs, existing):
	'''Apply existing assets, technology choices and user limits before OMF builds the REopt scenario.

	Critical peak demand does not bound generator nameplate capacity. Solar and
	wind may produce a fraction of their rating during the outage, and normal
	operation may serve additional loads. Preserve the user's capacity limits.
	'''
	def set_bounds(key, enabled, existing_limit=0):
		min_key, max_key = key + 'Min', key + 'Max'
		if not enabled:
			inputs[min_key] = 0
			inputs[max_key] = existing_limit
			return
		minimum, maximum = float(inputs[min_key]), float(inputs[max_key])
		if not (0 <= minimum <= maximum and np.isfinite(maximum)):
			raise ReoptRunError(f'Check {min_key} and {max_key}. Both must be finite and nonnegative, with minimum no larger than maximum.')
		inputs[max_key] = maximum

	inputs['solarExisting'] = existing['solar_kw_existing']
	inputs['windExisting'] = existing['wind_kw_existing']
	inputs['genExisting'] = existing['fossil_kw_existing']
	inputs['batteryKwExisting'] = existing['battery_kw_existing']
	inputs['batteryKwhExisting'] = existing['battery_kwh_existing']
	set_bounds('solar', inputs['solar'])
	set_bounds('diesel', inputs['fossil'])
	# OMF adds windExisting to windMax itself, including in older versions
	# that do so even when wind is disabled.
	set_bounds('wind', inputs['wind'])
	# Storage limits are total ratings. REopt models initial SOC and discharge
	# losses, so outage kWh divided by the usable fraction is not an upper bound.
	if 'batterySocMinFraction' in inputs and not 0 <= float(inputs['batterySocMinFraction']) <= 1:
		raise ReoptRunError('Battery minimum state of charge must be between 0 and 1.')
	set_bounds('batteryPower', inputs['battery'], existing_limit=inputs['batteryKwExisting'])
	set_bounds('batteryCapacity', inputs['battery'], existing_limit=inputs['batteryKwhExisting'])


def _generation_overview(all_input_data, all_output_data, electric_load):
	'''Return the equipment in service under the same installation rules as the DSS model.'''
	def generation(existing_key, size_key):
		existing = float(all_input_data[existing_key])
		added = max(0, float(all_output_data.get(size_key, 0)) - existing)
		return [existing, added, existing + added, 0, 0]

	def load(series):
		return [0, 0, 0, statistics.mean(series), max(series)]

	existing_kw = float(all_input_data['batteryKwExisting'])
	existing_kwh = float(all_input_data['batteryKwhExisting'])
	new_kw, new_kwh, total_kw, total_kwh = microgridup_hosting_cap._battery_installation(
		float(all_output_data.get('powerBattery1', 0)), float(all_output_data.get('capacityBattery1', 0)),
		existing_kw, existing_kwh)
	return pd.DataFrame({
		'Solar kW': generation('solarExisting', 'sizePV1'),
		'Wind kW': generation('windExisting', 'sizeWind1'),
		'Storage kW': [existing_kw, new_kw, total_kw, 0, 0],
		'Storage kWh': [existing_kwh, new_kwh, total_kwh, 0, 0],
		'Fossil kW': generation('genExisting', 'sizeDiesel1'),
		'Load kW': load(electric_load['load_series_kw']),
		'Critical Load kW': load(electric_load['critical_load_series_kw'])
	}, index=['Existing', 'New', 'Total', 'Average', 'Peak'], dtype=np.float64)


def _generator_loading_warning(inputs, outputs):
	"""REopt enforces generator turndown only in grid-connected hours for this model."""
	fraction = float(inputs.get('minGenLoading', 0))
	minimum = fraction * float(outputs.get('sizeDiesel1', 0))
	duration = int(inputs.get('outageDuration', 0))
	if not minimum or not duration:
		return None
	start = int(inputs['outage_start_hour']) - 1
	generation = microgridup_hosting_cap._dispatch_series(outputs, 'powerDiesel1')[start:start + duration]
	indices = np.flatnonzero((generation > .001) & (generation < minimum - .01))
	if indices.size:
		low = generation[indices]
		message = (f'Generator output falls below the selected {fraction * 100:.4g}% minimum '
			f'({minimum:,.2f} kW) in {low.size} of {duration} outage hours, reaching {low.min():,.3f} kW. '
			'REopt enforces minimum loading only while grid-connected. Check individual generator operating limits.')
		return dict(message=message, minimum=minimum, start=start, duration=duration,
			indices=(start + indices).tolist(), output=low.tolist())
	return None


def _mark_low_generation(fig, loading, *, detail):
	"""Use the plotted calendar and the same total generator output as the outage warning."""
	times = fig.data[0].x
	if times is None or len(times) != 8760:
		return  # A partial legacy chart cannot be indexed by hour of year.
	indices = loading['indices']
	output = loading['output']
	# The load stack excludes battery charging. Flag the hours above the
	# stack there and mark the actual kW on the generator detail chart.
	if detail:
		# Plotly can select the stack beneath a marker on hover.
		hints = [''] * len(times)
		for i, kw in zip(indices, output):
			hints[i] = (f'<br>Hour {i + 1} · Generator output {kw:,.3f} kW'
				f'<br>Minimum {loading["minimum"]:,.2f} kW')
		fig.update_traces(customdata=hints,
			hovertemplate='%{x}<br>%{fullData.name} · %{y:,.4~f} kW%{customdata}<extra></extra>')
	else:
		fig.update_layout(yaxis2=dict(overlaying='y', visible=False, range=[0, 1], fixedrange=True))
	fig.add_scatter(name='Generator below minimum', mode='markers',
		x=[times[i] for i in indices], y=output if detail else [.975] * len(indices),
		yaxis='y' if detail else 'y2', customdata=[[i + 1, kw] for i, kw in zip(indices, output)],
		marker=dict(symbol='triangle-down', size=10, color='#913915', line=dict(color='white', width=1)),
		hovertemplate=('%{x} · Hour %{customdata[0]}<br>Generator output %{customdata[1]:,.3f} kW'
			f'<br>Minimum {loading["minimum"]:,.2f} kW<extra></extra>'))
	# Even a two-day outage occupies only a few pixels in the annual view.
	start = loading['start']
	window = [times[max(0, start - 1)], times[min(8759, start + loading['duration'])]]
	fig.update_layout(margin_t=105, title_y=.95, title_yanchor='top', updatemenus=[dict(
		type='buttons', direction='right', showactive=False, x=0, xanchor='left', y=1.02, yanchor='bottom',
		font_size=12, buttons=[
			dict(label='Zoom to outage', method='relayout', args=[{'xaxis.range': window}]),
			dict(label='Full year', method='relayout', args=[{'xaxis.autorange': True}]),
		])])


def _microgrid_design_output(reopt_dirname, logger, *, strict=False):
	''' Generate a clean microgridDesign output with edge-to-edge design. '''
	assert isinstance(reopt_dirname, str)
	all_html = ''
	legend_spec = {'orientation':'h', 'xanchor':'left'}#, 'x':0, 'y':-0.2}
	with open(f'{reopt_dirname}/allOutputData.json') as file:
		allOutData = json.load(file)
	with open(f'{reopt_dirname}/allInputData.json') as f:
		all_input_data = json.load(f)
	loading = _generator_loading_warning(all_input_data, allOutData)
	anchor = 'dieselData1' if allOutData.get('dieselData1') not in (None, '[]') else 'powerGenerationData1'
	# Make timeseries charts
	plotlyData = {
		'Generation Serving Load':'powerGenerationData1',
		'Solar Generation Detail':'solarData1',
		'Wind Generation Detail':'windData1',
		'Fossil Generation Detail':'dieselData1',
	}
	# Sometimes missing, so only add if available.
	if 'batteryData1' in allOutData and allOutData['batteryData1'] != '[]':
		plotlyData['Storage Charge Source'] = 'batteryData1'
	if 'batteryChargeData1' in allOutData:
		plotlyData['Storage State of Charge'] = 'batteryChargeData1'
	if 'resilienceData1' in allOutData:
		plotlyData['Resilience Overview - Longest Outage Survived'] = 'resilienceData1'
	if 'resilienceProbData1' in allOutData:
		plotlyData['Outage Survival Probability'] = 'resilienceProbData1'
	for k, v in plotlyData.items():
		try:
			chart_data = json.loads(allOutData[v])
			if not chart_data:
				continue
			fig = go.Figure(chart_data)
			fig.update_layout(
				title = k,
				legend = legend_spec,
				font = dict(
					family="sans-serif",
					color="black"))
			if v == 'resilienceData1':
				profile = chart_data[0]
				# Older OMF plots numbered starts from zero. Use the same
				# one-based hours as REopt requests and current reports.
				if profile.get('x') == list(range(8760)):
					fig.data[0].x = list(range(1, 8761))
				hours = profile.get('y', [])
				if hours:
					mean = statistics.mean(hours)
					stdev = statistics.stdev(hours) if len(hours) > 1 else 0
					fig.add_annotation(xref='paper', yref='paper', x=0, y=1.04, xanchor='left', yanchor='bottom',
						text=f'Min {min(hours):,} h · Mean {mean:,.1f} h · Max {max(hours):,} h · σ {stdev:,.1f} h',
						hovertext='<br>'.join(f'Mean + {k}σ: {mean + k * stdev:,.3f} h' for k in (1, 2, 3)),
						showarrow=False, font_size=12)
				fig.update_traces(hovertemplate='Start hour %{x:,.0f}<br>%{y:,.4~f} h served<extra></extra>')
				fig.update_xaxes(title_text='Hour of year when outage starts', separatethousands=True)
				fig.update_yaxes(title_text='Hours', exponentformat='none', separatethousands=True)
			elif v == 'resilienceProbData1':
				fig.update_traces(hovertemplate='%{x:,.4~f} h outage<br>%{y:.2%} survival probability<extra></extra>')
				fig.update_xaxes(title_text='Length of outage (hours)')
				fig.update_yaxes(title_text='Probability', tickformat='.0%', hoverformat='.2%')
			elif v == 'batteryChargeData1':
				# Legacy OMF plotted the raw fractions. Modern OMF already
				# multiplies them by 100. Never guess from a small maximum.
				charge = allOutData.get('chargeLevelBattery1')
				values = chart_data[0].get('y')
				if charge and values == charge:
					fig.update_traces(hovertemplate='%{x}<br>Charge · %{y:.2%}<extra></extra>')
					fig.update_yaxes(tickformat='.0%', hoverformat='.2%')
				elif charge and values == [100 * x for x in charge]:
					fig.update_traces(hovertemplate='%{x}<br>Charge · %{y:.2f}%<extra></extra>')
					fig.update_yaxes(ticksuffix='%', hoverformat='.2f')
			else:
				equipment_colors(fig)
				fig.update_traces(hovertemplate='%{x}<br>%{fullData.name} · %{y:,.4~f} kW<extra></extra>')
				fig.update_yaxes(title_text='kW', exponentformat='none', separatethousands=True)
			if v not in ('resilienceData1', 'resilienceProbData1'):
				fig.update_xaxes(hoverformat='%b %d, %Y · %H:%M')
			fig.update_yaxes(rangemode="tozero")
			style_chart(fig)
			if loading and v in ('powerGenerationData1', 'dieselData1'):
				_mark_low_generation(fig, loading, detail=v == 'dieselData1')
			fig_html = fig.to_html(full_html=False, include_plotlyjs=False, default_height='600px',
				div_id='generator-dispatch' if v == anchor else None)
			all_html = all_html + fig_html
		except Exception as e:
			if strict and (v in allOutData or v == 'powerGenerationData1'):
				raise ValueError(f'Cannot rebuild {k} from {reopt_dirname}.') from e
			print(f'Failed to generate chart {k} from {reopt_dirname}: {e}')
			logger.warning(f'Failed to generate chart {k} from {reopt_dirname}: {e}')
			continue
	# Make generation overview chart
	with open(f'{reopt_dirname}/results.json') as f:
		results = json.load(f)
	df = _generation_overview(all_input_data, allOutData, results['ElectricLoad']).round(4)
	generation_fig = go.Figure(data=[
		go.Bar(name='Existing equipment', x=df.columns.to_series(), y=df.loc['Existing']),
		go.Bar(name='New equipment', x=df.columns.to_series(), y=df.loc['New']),
		go.Bar(name='Equipment in service', x=df.columns.to_series(), y=df.loc['Total']),
		go.Bar(name='Average Load (kW)', x=df.columns.to_series(), y=df.loc['Average']),
		go.Bar(name='Peak Load (kW)', x=df.columns.to_series(), y=df.loc['Peak']),
	])
	# This chart mixes power and energy, so each bar carries its own unit.
	generation_fig.update_traces(customdata=[column.rsplit(' ', 1) for column in df.columns],
		hovertemplate='%{customdata[0]}<br>%{fullData.name} · %{y:,.4~f} %{customdata[1]}<extra></extra>')
	generation_fig.update_layout(
		title='Generation Overview',
		font=dict(family="sans-serif",
		color="black"),
		xaxis=dict(tickmode='array', tickvals=list(df.columns),
			ticktext=[label.replace(' k', '<br>k') for label in df.columns]),
		yaxis_title='kW or kWh as indicated',
		legend=dict(orientation='h', y=-.22))
	if 'fuelUsedDieselRounded1' in allOutData:
		generation_fig.add_annotation(xref='paper', yref='paper', x=0, y=1.04, xanchor='left', yanchor='bottom',
			text=f'Annual diesel use (thousand gal): {allOutData["fuelUsedDieselRounded1"] / 1000.0}', showarrow=False)
	style_chart(generation_fig)
	generation_fig_html = generation_fig.to_html(full_html=False, include_plotlyjs=False, default_height='600px')
	all_html = generation_fig_html + all_html
	# Make financial overview chart
	fin_data_bau = {
		'Demand Cost ($)': allOutData["demandCostBAU1"],
		'Energy Cost ($)': allOutData["energyCostBAU1"],
		'Total Cost ($)': allOutData["totalCostBAU1"]
	}
	fin_data_microgrid = {
		'Demand Cost ($)': allOutData["demandCost1"],
		'Energy Cost ($)': allOutData["energyCost1"],
		'Total Cost ($)': allOutData["totalCost1"]
	}
	fin_fig = go.Figure(
		data=[
			go.Bar(
				name = 'Business as Usual',
				x=list(fin_data_bau.keys()),
				y=list(fin_data_bau.values()),
			),
			go.Bar(
				name = 'With Microgrid',
				x=list(fin_data_microgrid.keys()),
				y=list(fin_data_microgrid.values()),
			)
		]
	)
	fin_fig.update_layout(
		title = 'REopt lifecycle costs before project adjustments',
		yaxis_tickprefix='$',
		legend = legend_spec,
		font = dict(
			family="sans-serif",
			color="black"
		)
	)
	style_chart(fin_fig)
	fin_fig_html = fin_fig.to_html(full_html=False, include_plotlyjs=project_plotlyjs(Path(reopt_dirname) / 'cleanMicrogridDesign.html'), default_height='600px')
	all_html = fin_fig_html + all_html
	# Nice input display
	with open(f'{reopt_dirname}/allInputData.json') as inFile:
		allInputData = json.load(inFile)
	allInputData['loadShape'] = 'From File'
	allInputData['criticalLoadShape'] = 'From File'
	# Templating.
	with open(f'{microgridup.MGU_DIR}/templates/template_microgridDesign.html') as inFile:
		mgd_template = j2.Template(inFile.read())
	sizes = microgridup_hosting_cap._get_gen_ob_from_reopt(reopt_dirname, allOutData)
	financials = microgridup_hosting_cap._generation_financials(reopt_dirname, allOutData, sizes)
	name = Path(reopt_dirname).name.removeprefix('reopt_')
	warnings = microgridup_study.solver_warnings(name, results, allOutData.get('solverStatus1'))
	if loading:
		warnings.append(f'{name} — {loading["message"]}')
	if (sizes['battery_pow_existing'] or sizes['battery_cap_existing']) and not (sizes['battery_pow_total'] or sizes['battery_cap_total']):
		warnings.append(f"{name} has {sizes['battery_pow_existing']:g} kW / {sizes['battery_cap_existing']:g} kWh "
			"of existing storage. REopt selected no storage, so this design gives the batteries no dispatch or outage credit.")
	for warning in warnings:
		microgridup._warn_user(warning, logger)
	mgd = mgd_template.render(
		solver_warning=' '.join(warnings),
		chart_html=all_html,
		allInputData=allInputData,
		financials=financials,
	)
	with open(f'{reopt_dirname}/cleanMicrogridDesign.html', 'w') as outFile:
		outFile.write(mgd)


def _get_mg_specific_reopt_inputs(data, mg_name):
	'''
	:param data: the data
	:type data: MappingProxyType (an immutable dict)
	:param mg_name: the name of the microgrid
	:type mg_name: str
	:return: inputs to Julia REopt with microgrid-specific REopt parameter overrides applied
	:rtype: dict
	'''
	assert isinstance(data, MappingProxyType)
	assert isinstance(mg_name, str)
	mg_specific_parameters = dict(data['REOPT_INPUTS'])
	mg = data['MICROGRIDS'][mg_name]
	for k, v in mg['parameter_overrides']['reopt_inputs'].items():
		# These optional settings have defaults even on older projects.
		if k not in mg_specific_parameters and k not in ('urdbResponse', 'batterySocMinFraction'):
			raise KeyError(f'The parameter "{k}" could not be overriden on a per-microgrid basis because it does not exist as a default parameter.')
		mg_specific_parameters[k] = v
	return mg_specific_parameters


def _create_production_factor_series_csv(data, logger, invalidate_cache, *, version=None):
	"""Return a fingerprint of complete reference profiles, or None for degraded resources."""
	assert isinstance(data, MappingProxyType)
	assert isinstance(logger, logging.Logger)
	assert isinstance(invalidate_cache, bool)
	# Include devices outside the islands. New generation uses each island's
	# own dispatch. Do not make unrelated wind requests for a solar-only site.
	_, assets = microgridup_hosting_cap._dispatch_tree('circuit.dss')
	# - The existing solar and wind units with no schedule of their own take their output from these profiles, and their kinds are the
	#   profiles that the solve must give
	units = sorted(name for name, ob in assets.items()
		if name.startswith(('solar_', 'wind_')) and name.endswith('_existing')
		and ob.get('enabled') != 'no' and not ob.get('yearly'))
	required = {name.partition('_')[0] for name in units}
	# - A unit that a microgrid lists in gen_obs_existing takes that island's own dispatch in the final circuit. Only a unit outside every
	#   microgrid keeps the profile in the results
	inside = {name.casefold() for mg in data['MICROGRIDS'].values() for name in mg['gen_obs_existing']}
	profile_csv = Path('production_factor_series.csv')
	stamp = profile_csv.with_suffix('.sha256')
	resources = {'PV': 'solar', 'Wind': 'wind'}
	profiles = {f'{tech.lower()}_production_factor_series': np.zeros(8760) for tech in resources}
	if not required:
		stamp.unlink(missing_ok=True)
		pd.DataFrame(profiles).to_csv(profile_csv, index=False)
		return 'no-reference-profiles'
	# Use private scratch space. 'loadshapes' is also a valid island name.
	with tempfile.TemporaryDirectory(dir='.') as staging:
		folder = str(Path(staging, 'profiles'))
		microgridDesign.new(folder)
		# - The load shape for production_factor_series.csv needs to be the same as for the microgrid(s) in order to use the same wind turbine size
		#   class. This is tricky because technically different microgrids could have sufficiently different load shapes such that one microgrid could
		#   use a smaller size class and another microgrid would use a larger size class, so which size class should production_factor_series.csv use?
		#   For now, we just use whatever size class mg0 uses and assume all microgrids have similar load profiles (and thus, similar size classes)
		#   - We could make use of multiprocessing if we had to for 4 simultaneous REopt runs
		first_mg_name = list(data['MICROGRIDS'].keys())[0]
		_set_allinputdata_load_shape_parameters(data, first_mg_name, folder, logger)
		with open(Path(folder, 'allInputData.json')) as f:
			allInputData = json.load(f)
		settings = _get_mg_specific_reopt_inputs(data, first_mg_name)
		allInputData['maxRuntimeSeconds'] = settings['maxRuntimeSeconds']
		allInputData['year'] = settings['year']
		lat, lon = microgridup_hosting_cap.get_microgrid_coordinates(data['MICROGRIDS'][first_mg_name])
		# - The coordinates for production_factor_series.csv need to be the same as for the microgrid(s) in order to use the same historical REopt
		#   wind data
		allInputData['latitude'] = lat
		allInputData['longitude'] = lon
		for flag in resources.values():
			allInputData[flag] = flag in required
			if flag not in required:
				allInputData[flag + 'Max'] = 0
		allInputData['battery'] = False
		allInputData['fossil'] = False
		# This solve only supplies resource profiles. OMF defaults include an
		# outage and older versions use the numeric bounds regardless of flags.
		allInputData['outage_start_hour'] = 0
		allInputData['outageDuration'] = 0
		allInputData['dieselMax'] = 0
		allInputData['batteryPowerMax'] = 0
		allInputData['batteryCapacityMax'] = 0
		# Reuse only a complete pair of profiles for the same requested
		# location, calendar and effective load (which sets the turbine class).
		request = {k: v for k, v in allInputData.items() if k not in ('created', 'runTime', 'maxRuntimeSeconds')}
		key = sha256(json.dumps([version, request], sort_keys=True).encode())

		def fingerprint(contents):
			digest = key.copy()
			digest.update(contents)
			return digest.hexdigest()

		if not invalidate_cache and profile_csv.is_file() and stamp.is_file():
			try:
				contents = profile_csv.read_bytes()
				if stamp.read_bytes() == fingerprint(contents).encode():
					return sha256(contents).hexdigest()
			except OSError:
				pass  # Unreadable profiles require a fresh solve.
		stamp.unlink(missing_ok=True)
		with open(Path(folder, 'allInputData.json'), 'w') as f:
			json.dump(allInputData, f, indent=4)
		_maybe_inject_wind_speed_fallback(folder, lat, lon, logger)
		# The weather fallback can fill missing days with defaults. Such
		# profiles still have 8760 values but must be retried next time.
		weather_inputs = json.loads(Path(folder, 'allInputData.json').read_text())
		complete = weather_inputs.get('windFallbackCalendarVersion') != 0
		_run_reopt_model(folder, logger)
		try:
			results = json.loads(Path(folder, 'results.json').read_text())
			if not isinstance(results, dict):
				raise ValueError('Expected a JSON object with resource profiles.')
		except (OSError, ValueError) as exc:
			logger.warning('Could not read REopt resource profiles: %s', exc)
			results = {}
		# OpenDSS uses 8,760 hourly multipliers. Never pad a partial year with NaNs
		# or infer its length from an unrelated list in the input JSON.
		kinds, outside = [], []
		for technology, flag in resources.items():
			if flag not in required and technology not in results:
				continue
			try:
				profile = np.asarray(results[technology]['production_factor_series'], dtype=float)
				if profile.shape != (8760,) or not np.isfinite(profile).all() or np.any(profile < 0):
					raise ValueError('Expected 8760 finite, nonnegative hourly production factors')
			except (KeyError, TypeError, ValueError):
				# - A missing profile is critical only for the units of its kind outside every microgrid, which would produce nothing in the
				#   results, so they stop the run below. Units inside a microgrid lose it only in the intermediate island circuits, so a warning
				#   tells the user, and the run goes on with zeros and retries the solve next time
				stranded = [name for name in units if name.partition('_')[0] == flag and name.casefold() not in inside]
				if stranded:
					kinds.append(flag)
					outside.extend(stranded)
				else:
					microgridup._warn_user(
						f'REopt did not provide a valid {technology} production profile. '
						f'OpenDSS will use zero output for existing {technology} units that need a reference profile.', logger)
					complete = False
				continue
			profiles[f'{technology.lower()}_production_factor_series'] = profile
		if outside:
			raise ReoptRunError(_production_profile_error(folder, kinds, outside))
		pd.DataFrame(profiles).to_csv(profile_csv, index=False)
		# Retry incomplete results on the next run. A zero-filled fallback
		# must never silently replace missing renewable production for good.
		if complete:
			contents = profile_csv.read_bytes()
			stamp.write_text(fingerprint(contents))
			return sha256(contents).hexdigest()


def _production_profile_error(folder, kinds, units):
	'''
	Return the message of a failed production factor solve. It says which profiles are missing, which existing units outside every microgrid
	need them, why REopt gave none and what the user can do

	:param folder: the folder of the production factor solve
	:type folder: str
	:param kinds: the kinds of the missing profiles, "solar" or "wind"
	:type kinds: list
	:param units: the existing solar and wind units outside every microgrid that have no schedule of their own and need these profiles
	:type units: list
	:rtype: str
	'''
	assert isinstance(folder, str)
	assert isinstance(kinds, list)
	assert isinstance(units, list)
	# - The reason comes from REopt's own files. A solve that wrote no outputs left its error in results.json or stderr.txt, which
	#   _raise_for_failed_reopt_run() reads. The scratch folder is deleted after the solve, so the reason names its files without the folder
	if os.path.isfile(f'{folder}/allOutputData.json'):
		reason = 'REopt finished, but its profile is not 8,760 finite, nonnegative hourly values.'
	else:
		try:
			_raise_for_failed_reopt_run(folder)
			reason = 'REopt wrote no profile.'
		except ReoptRunError as e:
			reason = str(e).replace(folder + '/', '').replace(folder, 'the production factor solve')
	return (f'MicrogridUP could not get the {" and ".join(kinds)} production profile of the site from REopt. '
		f'The existing units {", ".join(units)} lie outside every microgrid and have no yearly load shape of their own, so they take their output '
		f'from this profile, and without it they would produce nothing in the power flow. {reason}\n'
		'REopt asks NREL for the weather of the site, so check the internet connection and run the model again. '
		'Or give each of these units a yearly load shape in the circuit file, which MicrogridUP then uses in place of the profile.')


def apply_load_growth(immutable_data, logger):
	'''Apply global growth, meter growth and the additional profile in that order to the working copy.'''
	load_df = microgridup_validation.read_meter_loads('loads.csv').astype(float)
	growth_percent = immutable_data.get('LOAD_GROWTH_PERCENT', 0.0)
	if growth_percent:
		load_df *= 1 + growth_percent / 100
		logger.info(f'Applied {growth_percent}% global load growth.')
	for meter, percent in immutable_data.get('LOAD_GROWTH_SPECIFIC', {}).items():
		load_df[meter] *= 1 + percent / 100
		logger.info(f'Applied {percent}% growth to meter "{meter}".')
	if immutable_data.get('ADDITIONAL_LOADSHAPE_CSV'):
		meter = immutable_data['ADDITIONAL_LOADSHAPE_METER']
		profile = microgridup_validation.read_load_csv('additional_loadshape.csv', header=None)
		if profile.shape != (len(load_df), 1):
			raise ValueError('The additional load shape must have one value for each hour in loads.csv.')
		load_df[meter] += profile.iloc[:, 0]
		logger.info(f'Added additional loadshape to meter "{meter}".')
	if not np.isfinite(load_df.to_numpy()).all():
		raise ValueError('The adjusted load CSV contains non-finite values. Check growth rates and meter readings.')
	load_df.to_csv('loads.csv', index=False)


def _tests():
	from tests.smoke_design import check_design
	return check_design()


if __name__ == '__main__':
	_tests()
