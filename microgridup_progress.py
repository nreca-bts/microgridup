"""Progress, cancellation and incremental logs for GUI runs.

Only the supervisor can signal its own child. A browser can request cancellation
of the specific attempt it viewed, never name a process or cancel a later run.
The CLI keeps its independent marker conventions.
"""
import json
import multiprocessing
from multiprocessing.connection import wait
import os
from pathlib import Path
import re
import signal
import time
import traceback
from uuid import uuid4


# The coordinator writes one small snapshot per stage and finished island.
# Tokens, raw exceptions and solver files stay out of the progress summary.
STAGES = {
	'inputs': 'Checking inputs',
	'hosting': 'Checking hosting capacity',
	'resources': 'Preparing renewable generation profiles',
	'sizing': 'Sizing microgrids with REopt',
	'circuit': 'Adding equipment to the circuit',
	'powerflow': 'Simulating grid-connected power flow',
	'map': 'Drawing the circuit map',
	'control': 'Simulating island controls',
	'outages': 'Replaying historical outages',
	'comparisons': 'Evaluating comparison designs',
	'report': 'Writing the report',
}
HINTS = {
	'resources': 'Check the site coordinates and weather service connection, then retry the run.',
	'memory': 'The solver process stopped unexpectedly. Check available memory before retrying.',
	'baseline': 'REopt could not compare the existing system and proposed design. Check existing generation and outage duration. This does not establish infeasibility.',
	'timeout': 'REopt ran out of time without a usable result. Retry with more time or review Simulation settings.',
	'fuel': 'Check the diesel inventory and any tank limit for this microgrid against the outage duration.',
	'battery': 'Check battery power, energy limits and minimum state of charge for this microgrid.',
	'result': 'The saved dispatch did not pass verification. Review the first failed check in the log before retrying.',
	'design': 'Check the selected critical loads, outage duration, fuel and equipment limits. See the log for the solver message.',
	'worker': 'Check the log for the failed step before retrying this microgrid.',
}


def solver_issue(error):
	"""Match known failures only. A failed solve alone says nothing about feasibility."""
	message = str(error).lower()
	if any(key in message for key in ('pvwatts', 'wind toolkit', 'resource data', 'pirateweather', 'solar dataset')):
		return 'resources'
	if 'existing-system baseline' in message:
		return 'baseline'
	if 'enough memory' in message or 'outofmemoryerror' in message:
		return 'memory'
	if 'time limit' in message or 'status timed-out' in message:
		return 'timeout'
	if 'generator fuel use exceeds' in message:
		return 'fuel'
	if 'battery' in message and 'minimum' in message:
		return 'battery'
	if message.startswith('unusable reopt result'):
		return 'result'
	return 'design'


def record_stage(stage, **details):
	"""Best effort, only for supervised GUI attempts in the current project."""
	try:
		if Path('.mgu-run').is_file():
			if stage not in ('inputs', 'hosting', 'resources', 'sizing'):
				# Sizing can finish between polls. Preserve its final rows through report generation.
				islands = _snapshot(Path.cwd()).get('islands')
				if islands:
					details['islands'] = islands
			tmp = Path('.mgu-stage.tmp')
			tmp.write_text(json.dumps(dict(stage=stage, **details)))
			tmp.replace('.mgu-stage')
	except OSError:
		pass  # A missing status update must never change the analysis.


def _snapshot(directory):
	try:
		value = json.loads((directory / '.mgu-stage').read_text())
		if isinstance(value, dict) and isinstance(value.get('stage'), str):
			return value
	except (OSError, ValueError):
		pass
	return {}


def retry_limits(directory, inputs):
	"""Suggest extra seconds only for islands that timed out in the last attempt."""
	state = _snapshot(directory)
	issues = state.get('issues')
	jobs = state.get('islands', {})
	if state.get('stage') != 'sizing' or not isinstance(issues, dict) or not isinstance(jobs, dict):
		return {}
	islands = inputs.get('MICROGRIDS')
	if not isinstance(islands, dict):
		return {}
	limits = {}
	for name, island in islands.items():
		if issues.get(name) != 'timeout':
			continue
		try:
			settings = island.get('parameter_overrides', {}).get('reopt_inputs', {})
			original = settings.get('maxRuntimeSeconds', inputs['REOPT_INPUTS']['maxRuntimeSeconds'])
			seconds = int(jobs.get(name, {}).get('limit', original))
		except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
			continue
		if 0 < seconds < 86400:
			limits[name] = min(86400, max(30, seconds + (seconds + 1) // 2))
	return limits


def island_activity(state, now=None):
	"""Expose only fixed states and elapsed times, never worker exceptions or absolute times."""
	jobs = state.get('islands')
	if not isinstance(jobs, dict):
		return []
	rows = []
	for name, job in jobs.items():
		if not isinstance(job, dict) or job.get('status') not in ('queued', 'running', 'complete', 'reused', 'failed'):
			continue
		if now is None and job['status'] in ('queued', 'running'):
			continue
		row = dict(name=name, status=job['status'])
		if job['status'] == 'running' and type(job.get('started')) in (float, int) and 0 < job['started'] <= now:
			row['seconds'] = int(now - job['started'])
		elif type(job.get('seconds')) is int and job['seconds'] >= 0:
			row['seconds'] = job['seconds']
		rows.append(row)
	return rows


def stopped_islands(directory):
	return island_activity(_snapshot(directory))


def activity(directory):
	"""Ages are server-relative so refreshing or changing the client clock is harmless."""
	state = _snapshot(directory)
	label = STAGES.get(state.get('stage'), 'Starting analysis')
	finished, total = state.get('finished'), state.get('total')
	if state.get('stage') == 'sizing' and type(finished) is int and type(total) is int and 0 <= finished <= total:
		label += f' · {finished} of {total} jobs finished'
	try:
		started = (directory / '.mgu-run').stat().st_mtime
	except OSError:
		return {}  # The supervisor finished between polls.
	now = time.time()
	data = dict(stage=label, elapsed_seconds=max(0, int(now - started)))
	islands = island_activity(state, now)
	if islands:
		data['islands'] = islands
	try:
		updated = (directory / 'logs.log').stat().st_mtime
		if updated >= started:
			data['log_age_seconds'] = max(0, int(now - updated))
	except OSError:
		pass
	return data


def failure_hints(directory, inputs):
	"""Only report failures from this attempt and islands listed in its saved inputs."""
	state = _snapshot(directory)
	if state.get('stage') == 'resources':
		return [('Site', HINTS['resources'])]
	issues = state.get('issues')
	islands = inputs.get('MICROGRIDS')
	if not isinstance(issues, dict) or not isinstance(islands, dict):
		return []
	return [(name, HINTS[code]) for name, code in issues.items()
		if name in islands and isinstance(code, str) and code in HINTS]


def _solver(directory, target, data):
	# The whole calculation, including REopt subprocesses, owns a new session.
	# Do not inherit a web server's graceful shutdown handler in this process.
	signal.signal(signal.SIGTERM, signal.SIG_DFL)
	os.setsid()
	try:
		target(data)
	except Exception:
		# Errors during import and setup precede the regular run logger.
		with (directory / 'logs.log').open('a') as log:
			traceback.print_exc(file=log)
		(directory / '0crashed.txt').touch()


def _stop(process):
	"""Stop only our unreaped child and its session. No PID is read from disk."""
	try:
		if os.getpgid(process.pid) == process.pid:
			os.killpg(process.pid, signal.SIGTERM)
			# Leave the leader unreaped until the last signal to prevent PID
			# reuse, including when a solver outlives the Python process.
			time.sleep(1)
			os.killpg(process.pid, signal.SIGKILL)
		else:
			# The child's interpreter has not yet entered _solver.
			process.kill()
	except ProcessLookupError:
		pass
	process.join()


def clear_markers(directory):
	"""Reset a previous attempt only under the caller's exclusive project lock."""
	directory = Path(directory)
	for name in ('.mgu-run', '.mgu-stage', '.mgu-stage.tmp', '0cancelled.txt', '0interrupted.txt', '0running.txt', '0crashed.txt'):
		(directory / name).unlink(missing_ok=True)
	for request in directory.glob('.cancel-*'):
		if re.fullmatch(r'\.cancel-[0-9a-f]{32}', request.name):
			request.unlink(missing_ok=True)


def supervise(directory, target, data):
	"""Run target(data) in a fresh attempt directory under the GUI project lock."""
	directory = Path(directory)
	import fcntl
	token = uuid4().hex
	marker = directory / '.mgu-run'
	requested = directory / f'.cancel-{token}'
	# Forkserver would create grandchildren outside the solver's session.
	# Spawn keeps the process tree in the group and gives us a direct child.
	method = multiprocessing.get_start_method()
	context = multiprocessing.get_context('spawn' if method == 'forkserver' else method)
	process = context.Process(target=_solver, args=(directory, target, data))
	stopping = False

	def shutdown(signum, frame):
		# The solver is outside our process group. Stop it too when the
		# service is shut down, then leave its attempt available for review.
		nonlocal stopping
		stopping = True

	result = 'interrupted'
	with marker.open('w') as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		lock.write(token)
		lock.flush()
		previous = signal.signal(signal.SIGTERM, shutdown)
		try:
			process.start()
			while not wait([process.sentinel], timeout=0.5):
				if stopping or requested.exists():
					_stop(process)
					result = 'interrupted' if stopping else 'cancelled'
					break
			else:
				process.join()
				if (directory / '0crashed.txt').is_file():
					result = 'crashed'
				elif process.exitcode == 0 and (directory / 'output_final.html').is_file():
					result = 'complete'
		except BaseException:
			if process.pid and process.exitcode is None:
				_stop(process)
			raise
		finally:
			signal.signal(signal.SIGTERM, previous)
			(directory / '0running.txt').unlink(missing_ok=True)
			if result != 'complete':
				(directory / f'0{result}.txt').touch()
			marker.unlink(missing_ok=True)
			requested.unlink(missing_ok=True)
	return result


def run_id(directory):
	"""Report a cancellable attempt only while its owner holds the lock."""
	import fcntl
	try:
		with (Path(directory) / '.mgu-run').open() as lock:
			try:
				fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
			except BlockingIOError:
				token = lock.read()
				if re.fullmatch('[0-9a-f]{32}', token):
					return token
	except FileNotFoundError:
		pass
	return None


def status(directory):
	"""Detect an abandoned GUI attempt without treating CLI jobs as stale."""
	directory = Path(directory)
	token = run_id(directory)
	if token:
		return 'cancelling' if (directory / f'.cancel-{token}').exists() else 'in_progress'
	for state in ('cancelled', 'interrupted', 'crashed'):
		if (directory / f'0{state}.txt').exists():
			return state
	if (directory / '.mgu-run').exists():
		return 'interrupted'
	return None


def cancel(directory, token):
	"""Request cancellation through the supervisor. A stale tab cannot stop a rerun."""
	if not token or run_id(directory) != token:
		return {'message': 'This run is no longer active. Refresh to see its current status.'}, 409
	try:
		(Path(directory) / f'.cancel-{token}').touch()
	except FileNotFoundError:
		return {'message': 'This run has already ended.'}, 409
	return {'status': 'cancelling'}, 202


def log_line(line):
	# Weather services sometimes include the request URL in an error.
	return re.sub(r'(?i)(\bapi_key=)[^&"\s]+', r'\1[redacted]', line)


def log_page(directory, args):
	"""Return new lines using a byte offset. Restart if a log was replaced or truncated."""
	try:
		position = max(0, int(args.get('offset', 0)))
	except (TypeError, ValueError):
		position = 0
	try:
		with (Path(directory) / 'logs.log').open('rb') as log:
			stat = os.fstat(log.fileno())
			identity = f'{stat.st_dev}-{stat.st_ino}'
			reset = args.get('file_id') != identity or position > stat.st_size
			if not reset:
				log.seek(position)
			lines = [log_line(line.decode('utf-8', errors='replace')) for line in log]
			return dict(logs=lines, offset=log.tell(), file_id=identity, reset=reset)
	except FileNotFoundError:
		return dict(logs=[], offset=0, file_id='', reset=True)
