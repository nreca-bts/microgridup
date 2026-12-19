"""Check the Lehigh design against real REopt dispatch."""
import json

import numpy as np
import omf.solvers.reopt_jl as reopt_jl
import microgridup
import microgridup_validation
from microgridup_design import SOLUTION_STOPS, _run
from tests.smoke_projects import working_directory


def check_design():
	# - Assert that REopt's own tests pass
	reopt_jl._test()
	# - Load lehigh1mg to use as test input
	test_model = 'lehigh1mg'
	absolute_model_directory = f'{microgridup.PROJ_DIR}/{test_model}'
	with working_directory(absolute_model_directory):
		with open('allInputData.json') as file:
			data = microgridup.get_immutable_dict(json.load(file))
		mg_name = 'mg0'
		logger = microgridup.setup_logging('logs.log', mg_name)
		print(f'----------microgrid_design.py testing {test_model}----------')
		logger.warning(f'----------microgrid_design.py testing {test_model}----------')
		_run(data, mg_name, logger, False)
		# - Assert that we got valid output from REopt
		with open(f'reopt_{mg_name}/REoptInputs.json') as f:
			inputs = json.load(f)
		with open(f'reopt_{mg_name}/results.json') as f:
			results = json.load(f)
		_check_lehigh_design(data, mg_name, inputs, results)
	print('Ran all tests for microgridup_design.py.')


def _check_lehigh_design(data, mg_name, inputs, results):
	'''Check the assigned-meter case against the source data and its hourly dispatch.'''
	# The old equipment-size assertions described an optimization of the entire
	# feeder. Different solver versions may choose different feasible portfolios.
	meters = microgridup_validation.read_meter_loads('loads.csv')
	meters.columns = meters.columns.str.lower()
	names = [meter.lower() for meter in data['MICROGRIDS'][mg_name]['loads']]
	critical = {name.lower() for name in data['CRITICAL_LOADS']}
	load = meters[names].sum(axis=1).clip(lower=0)
	priority = meters[[n for n in names if n in critical]].sum(axis=1).clip(lower=0)
	# _run validates the solver status and the full dispatch before this smoke test.
	assert results['status'] in SOLUTION_STOPS
	np.testing.assert_allclose(inputs['s']['electric_load']['loads_kw'], load)
	np.testing.assert_allclose(results['ElectricLoad']['load_series_kw'], load)
	np.testing.assert_allclose(results['ElectricLoad']['critical_load_series_kw'], priority)
	grid = inputs['s']['electric_utility']
	start, stop = grid['outage_start_time_step'] - 1, grid['outage_end_time_step']
	assert stop - start == data['REOPT_INPUTS']['outageDuration']
	assert start <= priority.idxmax() < stop
	np.testing.assert_allclose(results['ElectricUtility']['electric_to_load_series_kw'][start:stop], 0, atol=1e-3)
	served = np.zeros(stop - start)
	for tech in ('PV', 'Wind', 'Generator', 'ElectricStorage'):
		key = 'storage_to_load_series_kw' if tech == 'ElectricStorage' else 'electric_to_load_series_kw'
		series = results.get(tech, {}).get(key)
		if series:
			served += series[start:stop]
	# The individual dispatch series in results.json are rounded.
	np.testing.assert_allclose(served, priority.iloc[start:stop], atol=0.01)
	# A feasible incumbent can fall outside the optimal cost regression band.
	lcc = results['Financial']['lcc']
	assert np.isfinite(lcc) and lcc > 0
	if results['status'] == 'optimal':
		# Cost of the bundled ten-meter, 12,000-gallon Lehigh solve.
		assert abs(1 - lcc / 19_663_600) < 0.05
