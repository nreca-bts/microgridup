"""Smoke tests that replay saved OpenDSS and outage examples."""
from contextlib import contextmanager
import json
import os
from pathlib import Path

import microgridup
from microgridup_control import play
from microgridup_hosting_cap import run, run_hosting_capacity
from microgridup_resilience import main


@contextmanager
def working_directory(directory):
	previous = Path.cwd()
	try:
		os.chdir(directory)
		yield
	finally:
		os.chdir(previous)


def check_resilience():
	with working_directory(Path(microgridup.PROJ_DIR) / 'lehigh1mg'):
		with open('allInputData.json') as file:
			data = json.load(file)
		main('outages.csv', data, 'circuit.dss', 'zoutput.html')
		assert os.path.isfile('zoutput.html')


def check_hosting_cap():
	test_model = 'lehigh4mgs'
	with working_directory(Path(microgridup.PROJ_DIR) / test_model):
		with open('allInputData.json') as file:
			immutable_data = microgridup.get_immutable_dict(json.load(file))
		print(f'----------microgridup_hosting_cap.py testing {test_model}----------')
		mg_names_sorted = sorted(immutable_data['MICROGRIDS'].keys())
		for i in range(0, len(mg_names_sorted)):
			mg_name = mg_names_sorted[i]
			logger = microgridup.setup_logging('logs.log', mg_name)
			if i == 0:
				input_dss_filename = 'circuit.dss'
			else:
				input_dss_filename = f'circuit_plus_{mg_names_sorted[i-1]}.dss'
			if i == len(mg_names_sorted) - 1:
				output_dss_filename = 'circuit_plus_mgAll.dss'
			else:
				output_dss_filename = f'circuit_plus_{mg_name}.dss'
			run(immutable_data, mg_name, input_dss_filename, output_dss_filename, logger)
		run_hosting_capacity()
		print('Ran all tests for microgridup_hosting_cap.py.')


def check_control():
	test_model = 'lehigh4mgs'
	with working_directory(Path(microgridup.PROJ_DIR) / test_model):
		with open('allInputData.json') as file:
			immutable_data = microgridup.get_immutable_dict(json.load(file))
		mg_name = list(immutable_data['MICROGRIDS'].keys())[0]
		with open(f'reopt_{mg_name}/allInputData.json') as file:
			allInputData = json.load(file)
		outage_start = int(allInputData['outage_start_hour']) - 1  # REopt hours start at one
		outage_length = int(allInputData['outageDuration'])
		logger = microgridup.setup_logging('logs.log')
		print(f'----------microgridup_control.py testing {test_model}----------')
		logger.warning(f'----------microgridup_control.py testing {test_model}----------')
		play(immutable_data, outage_start, outage_length, logger)
		return print('Ran all tests for microgridup_control.py.')
