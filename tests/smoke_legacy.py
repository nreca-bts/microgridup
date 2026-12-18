"""Exercise historical wizard and Lehigh projects end to end."""
import json
import os
import sys

from omf.runAllTests import _print_header
from microgridup import MGU_DIR, PROJ_DIR, main


def check_legacy():
	data = {
		'MODEL_DIR': '<replace me>',
		'BASE_DSS': '<replace_me>',
		'LOAD_CSV': f'{MGU_DIR}/tests/fixtures/lehigh_load.csv',
		'QSTS_STEPS': 480,
		'LOAD_GROWTH_PERCENT': 0.0,
		'LOAD_GROWTH_SPECIFIC': {},
		'ADDITIONAL_LOADSHAPE_CSV': None,
		'ADDITIONAL_LOADSHAPE_METER': '',
		'REOPT_INPUTS': {
			'energyCost': 0.12,
			'wholesaleCost': 0.034,
			'demandCost': 20.0,
			'solarCanCurtail': True,
			'solarCanExport': True,
			'urdbResponse': '',
			'year': 2017,
			'analysisYears': 25,
			'outageDuration': 48,
			'value_of_lost_load': 100.0,
			'omCostEscalator': 0.025,
			'discountRate': 0.083,
			'solar': True,
			'battery': True,
			'fossil': True,
			'wind': False,
			'solarCost': 1600.0,
			'solarMax': 10000.0,
			'solarMin': 0.0,
			'solarMacrsOptionYears': 0,
			'solarItcPercent': 0.26,
			'batteryCapacityCost': 420.0,
			'batteryCapacityMax': 100000.0,
			'batterySocMinFraction': 0.2,
			'batteryCapacityMin': 0.0,
			'batteryPowerCost': 840.0,
			'batteryPowerMax': 10000.0,
			'batteryPowerMin': 0.0,
			'batteryMacrsOptionYears': 0,
			'batteryItcPercent': 0.0,
			'batteryPowerCostReplace': 410.0,
			'batteryCapacityCostReplace': 200.0,
			'batteryPowerReplaceYear': 10,
			'batteryCapacityReplaceYear': 10,
			'dieselGenCost': 1000.0,
			'dieselMax': 10000.0,
			'dieselMin': 0.0,
			'fuelAvailable': 150000.0,
			'minGenLoading': 0.3,
			'dieselFuelCostGal': 1.5,
			'dieselCO2Factor': 24.1,
			'dieselOMCostKw': 35.0,
			'dieselOMCostKwh': 0.02,
			'dieselOnlyRunsDuringOutage': False,
			'dieselMacrsOptionYears': 0,
			'windCost': 4989.0,
			'windMax': 1000.0,
			'windMin': 0.0,
			'windMacrsOptionYears': 0,
			'windItcPercent': 0.26,
			'maxRuntimeSeconds': 240,
		},
		'MICROGRIDS': '<replace me>',
		'FAULTED_LINES': '<replace me>',
		'OUTAGE_CSV': None,
		'CRITICAL_LOADS': [
			'634a_data_center',
			'634b_radar',
			'634c_atc_tower',
			'675a_hospital',
			'675b_residential1',
			'675c_residential1',
			"645_hangar",
			"646_office",
			#'692_warehouse2',
			#'611_runway',
			#'652_residential'
			#'684_command_center',
		],
		'DESCRIPTION': '',
		'singlePhaseRelayCost': 300.0,
		'threePhaseRelayCost': 20000.0,
	}
	# Test of main()
	successful_tests = []
	failed_tests = []
	untested = ['3mgs_wizard_lukes', '3mgs_lehigh_lukes']
	with open(f'{MGU_DIR}/tests/fixtures/test_params.json') as file:
		test_params = json.load(file)
	# - It appears that, for these tests, all we need from test_params.json are the microgrid definitions. We can ignore everything else
	MICROGRIDS = test_params['MICROGRIDS']
	for model_name in MICROGRIDS:
		data['MODEL_DIR'] = model_name
		data['MICROGRIDS'] = MICROGRIDS[model_name][0]
		if 'wizard' in model_name:
			data['BASE_DSS'] = f'{MGU_DIR}/tests/fixtures/wizard_base_3mg.dss'
			data['FAULTED_LINES'] = ['reg1']
		else:
			data['BASE_DSS'] = f'{MGU_DIR}/tests/fixtures/lehigh_base_phased.dss'
			data['FAULTED_LINES'] = ['670671']
		print(f'---------------------------------------------------------\nBeginning end-to-end backend test of {model_name}.\n---------------------------------------------------------')
		main(data, invalidate_cache=False)
		if untested.count(model_name) == 0 and os.path.isfile(f'{PROJ_DIR}/{model_name}/0crashed.txt'):
			failed_tests.append(model_name)
		else:
			successful_tests.append(model_name)
	_print_header('Successful Tests Report')
	print(f'Number of successful tests: {len(successful_tests)}')
	print(successful_tests)
	_print_header('Failed Tests Report')
	print(f'Number of failed tests: {len(failed_tests)}')
	print(failed_tests)
	_print_header('Untested Circuits Report')
	print(f'Number of untested circuits: {len(untested)}')
	print(untested)
	if len(failed_tests) > 0:
		sys.exit(1) # trigger failure
	print('\nSuccessfully completed tests for microgridup.py.')
