"""Progress, cancellation and incremental logs for GUI runs.

Only the supervisor can signal its own child. A browser can request cancellation
of the specific attempt it viewed, never name a process or cancel a later run.
The CLI keeps its independent marker conventions.
"""
import fcntl
import multiprocessing
from multiprocessing.connection import wait
import os
from pathlib import Path
import re
import signal
import time
import traceback
from uuid import uuid4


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
	for name in ('.mgu-run', '0cancelled.txt', '0interrupted.txt', '0running.txt', '0crashed.txt'):
		(directory / name).unlink(missing_ok=True)
	for request in directory.glob('.cancel-*'):
		if re.fullmatch(r'\.cancel-[0-9a-f]{32}', request.name):
			request.unlink(missing_ok=True)


def supervise(directory, target, data):
	"""Run target(data) in a fresh attempt directory under the GUI project lock."""
	directory = Path(directory)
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
			lines = [line.decode('utf-8', errors='replace') for line in log]
			return dict(logs=lines, offset=log.tell(), file_id=identity, reset=reset)
	except FileNotFoundError:
		return dict(logs=[], offset=0, file_id='', reset=True)
