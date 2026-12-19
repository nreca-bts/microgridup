"""Run all test modules, keeping OpenDSS and working directories process-local."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import io
import os
from pathlib import Path
import sys
import time
import unittest


def run_module(name):
	start = time.monotonic()
	suite = unittest.defaultTestLoader.loadTestsFromName(name)
	log = io.StringIO()
	result = unittest.TextTestRunner(stream=log, verbosity=1).run(suite)
	return name, result.testsRun, len(result.skipped), result.wasSuccessful(), log.getvalue(), time.monotonic() - start


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument('-j', '--jobs', type=int, default=min(4, os.cpu_count() or 1),
		help='number of worker processes (default: up to 4)')
	args = parser.parse_args()
	if args.jobs < 1:
		parser.error('jobs must be positive')
	# Real circuit uploads launch several isolated OpenDSS processes per test.
	# Start these and the larger solver checks early to keep workers busy.
	long_modules = ('test_circuit_upload', 'test_partition_page', 'test_saved_upload_inputs',
		'test_reopt_consistency', 'test_examples', 'test_backend_inputs', 'test_island_controls')
	paths = sorted(Path(__file__).parent.glob('test_*.py'))
	modules = ['tests.' + p.stem for p in sorted(paths, key=lambda p: p.stem not in long_modules)]
	start = time.monotonic()
	count = skipped = 0
	passed = True

	def report(results):
		nonlocal count, skipped, passed
		for name, number, skips, ok, log, elapsed in results:
			skipped += skips
			print(f'{name} ({number}, {elapsed:.2f}s)', flush=True)
			if not ok or not number:
				print(log, file=sys.stderr)
				passed = False
			count += number

	if args.jobs == 1:
		report(map(run_module, modules))
	else:
		with ProcessPoolExecutor(max_workers=min(args.jobs, len(modules))) as pool:
			report(pool.map(run_module, modules))
	print(f'Ran {count} tests in {time.monotonic() - start:.2f}s')
	if not count or not passed:
		sys.exit(1)
	print(f'OK (skipped={skipped})' if skipped else 'OK')


if __name__ == '__main__':
	main()
