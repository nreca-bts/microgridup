"""Check automatic and manual partitions against the saved examples."""
import json

from omf.solvers import opendss
import microgridup
from microgridup_gen_mgs import form_mg_groups, form_microgrids


def check_gen_mgs():
	with open(f'{microgridup.MGU_DIR}/tests/fixtures/test_params.json') as file:
		test_params = json.load(file)
	MICROGRIDS = test_params['MICROGRIDS']
	algo_params = test_params['algo_params']
	crit_loads = test_params['crit_loads']
	lehigh_dss_path = f'{microgridup.MGU_DIR}/tests/fixtures/lehigh_base_phased.dss'
	wizard_dss_path = f'{microgridup.MGU_DIR}/tests/fixtures/wizard_base_3mg.dss'
	# Testing microgridup_gen_mgs.mg_group().
	for _dir in MICROGRIDS:
		partitioning_method = MICROGRIDS[_dir][1]
		# HACK: loadGrouping accepts pairings but not gen_obs_existing. manual accepts both. Other algos accept neither.
		if partitioning_method == 'loadGrouping':
			params = algo_params.copy()
			del params['gen_obs_existing']
			# - Load Grouping takes a typed switch in place of the bus where the loads meet. The typed switches are those of Lehigh, and a circuit
			#   built on the page has no Switch input
			if 'wizard' in _dir:
				del params['gen_bus']
				del params['switch']
		elif partitioning_method == 'manual':
			params = algo_params.copy()
			if 'wizard' in _dir:
				del params['gen_bus']
				del params['switch']
		elif partitioning_method in ('bottomUp', 'criticalLoads'):
			# - Bottom-Up and Critical Loads make exactly the count of microgrids that they are asked for, which is the count of the saved example
			params = {'num_mgs': len(MICROGRIDS[_dir][0])}
		else:
			params = {}
		if 'wizard' in _dir:
			G = opendss.dssConvert.dss_to_networkx(wizard_dss_path)
			omd = opendss.dssConvert.dssToOmd(wizard_dss_path, '', RADIUS=0.0004, write_out=False)
			params['omd'] = omd
			MG_GROUPS_TEST = form_mg_groups(G, crit_loads, partitioning_method, params)
			MICROGRIDS_TEST = form_microgrids(G, MG_GROUPS_TEST, omd) if partitioning_method != 'manual' else form_microgrids(G, MG_GROUPS_TEST, omd, params.get('switch'), params.get('gen_bus')) # No valid gen_bus in MG_GROUPS_TEST. When using manual partitioning, the user should specify gen_bus and switch.
		else:
			G = opendss.dssConvert.dss_to_networkx(lehigh_dss_path)
			omd = opendss.dssConvert.dssToOmd(lehigh_dss_path, '', RADIUS=0.0004, write_out=False)
			params['omd'] = omd
			MG_GROUPS_TEST = form_mg_groups(G, crit_loads, partitioning_method, params)
			MICROGRIDS_TEST = form_microgrids(G, MG_GROUPS_TEST, omd, params.get('switch'), params.get('gen_bus'))
		# - Austin (8/1/2024): the "parameter_overrides" key is now a part of the schema for microgrid dicts. The "parameter_overrides" key is
		#   only used to store information about REopt parameters that are overridden on a per-microgrid basis by the user through the front-end
		#   GUI or through Python. I add the "parameter_overrides" key here so that these tests pass, but the key could be added to the microgrid
		#   generation code in this module if desired, in which case these lines of code could be removed
		for mg in MICROGRIDS_TEST.values():
			mg['parameter_overrides'] = {
				'reopt_inputs': {}
			}
		assert MICROGRIDS_TEST == MICROGRIDS[_dir][0], f'MGU_MICROGRIDS_{_dir} did not match expected output.\nExpected output: {MICROGRIDS[_dir][0]}.\nReceived output: {MICROGRIDS_TEST}.'
	return print('Ran all tests for microgridup_gen_mgs.py.')
