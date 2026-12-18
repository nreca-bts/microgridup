"""Run compatible module checks in one interpreter, without rewriting the test fixtures."""
import argparse
import importlib
import os
from pathlib import Path


def main():
	checks = ('gen_mgs', 'gui', 'resilience', 'control', 'hosting_cap', 'design', 'legacy')
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument('modules', nargs='+', choices=checks)
	root = Path.cwd()
	for name in parser.parse_args().modules:
		try:
			print(f'Running {name} smoke tests', flush=True)
			module = importlib.import_module('microgridup' if name == 'legacy' else 'microgridup_' + name)
			module._tests()
		finally:
			os.chdir(root)


if __name__ == '__main__':
	main()
