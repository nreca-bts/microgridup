"""Run all test modules, keeping OpenDSS and working directories process-local."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import io
from pathlib import Path
import sys
import time
import unittest


def run_module(name):
	suite = unittest.defaultTestLoader.loadTestsFromName(name)
	log = io.StringIO()
	result = unittest.TextTestRunner(stream=log, verbosity=1).run(suite)
	return name, result.testsRun, len(result.skipped), result.wasSuccessful(), log.getvalue()


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument('-j', '--jobs', type=int, default=1, help='number of worker processes')
	args = parser.parse_args()
	if args.jobs < 1:
		parser.error('jobs must be positive')
	# Queue the two longest modules early. Each worker can reuse its OMF imports.
	modules = sorted('tests.' + p.stem for p in Path(__file__).parent.glob('test_*.py'))
	modules.sort(key=lambda name: name not in ('tests.test_reopt_consistency', 'tests.test_island_controls'))
	start = time.monotonic()
	count = skipped = 0
	passed = True

	def report(results):
		nonlocal count, skipped, passed
		for name, number, skips, ok, log in results:
			skipped += skips
			print(f'{name} ({number})', flush=True)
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
