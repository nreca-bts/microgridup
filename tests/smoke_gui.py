"""Check the wizard against the saved OpenDSS model."""
from collections import OrderedDict
import json

from omf.solvers.opendss import dssConvert
from microgridup_gui import wizard_to_dss


def check_gui():
	lat = 39.7817
	lon = -89.6501
	with open('tests/fixtures/test_params.json') as file:
		test_params = json.load(file)
	MICROGRIDS = test_params['MICROGRIDS']
	wizard_dir = [_dir for _dir in MICROGRIDS if 'wizard' in _dir]
	elements = test_params['elements']
	templateDssTree = [OrderedDict(item) for item in test_params['templateDssTree']]
	# Testing wizard_to_dss().
	for _dir in wizard_dir:
		dssFilePath = wizard_to_dss(_dir, lat, lon, elements, True, 'true')
		dssTree = dssConvert.dssToTree(dssFilePath)
		expectedDssTree = templateDssTree
		expectedDssTree[2] = OrderedDict([('!CMD', 'new'), ('object', f'circuit.{_dir.lower()}')])
		# Find index of 'makebuslist' because NetworkX shifts coordinates around each run and it is useless to compare them.
		mbl = [y for y in expectedDssTree if y.get('!CMD') == 'makebuslist']
		idx = expectedDssTree.index(mbl[0])
		assert dssTree[:idx] == expectedDssTree[:idx], f'dssTree did not match expectedDssTree when testing {_dir}.\nExpected output: {expectedDssTree[:idx]}.\nReceived output: {dssTree[:idx]}.'
	return print('Ran all tests for microgridup_gui.py.')
