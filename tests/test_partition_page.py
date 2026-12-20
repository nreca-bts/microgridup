"""Check the one page path of Preview, Run, the saved map, the count list, the Go button and the upload, on Lehigh and copies of it."""
from io import BytesIO
import json
import multiprocessing
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gen_mgs as partition
import microgridup_gui as gui
from tests.test_partition_checks import BREAKER_ON_ONE_BUS, CRITICAL, FIXTURES, LEHIGH, TIE_646_611, LehighCopies


# - The end of a count list whose counts were all checked in time
CHECKED = {'checked': True, 'checkLimitSeconds': gui.PARTITION_COUNT_TIME_LIMIT_S}
# - The microgrids of Lehigh as written, as each method makes them with the 8 test critical loads
LEHIGH_FEEDERS = [('632633', ['634a_data_center', '634b_radar', '634c_atc_tower']), ('632645', ['645_hangar', '646_office']),
	('632670', ['611_runway', '652_residential', '670a_residential2', '670b_residential2', '670c_residential2', '675a_hospital', '675b_residential1',
	'675c_residential1', '684_command_center', '692_warehouse2'])]
NO_SOURCE = ('The load "611_runway" is in a part of the circuit that no source is connected to. The circuit has a source at "680", "sourcebus". '
	'Connect that part to a source, or remove it from the circuit file.')
SHARED_SOURCES = ('The circuit has more than one source that feeds loads, on the buses "680" and "sourcebus". Closed lines or transformers join '
	'them, so the same loads are fed by more than one source. Open the tie between their feeders in the circuit file, or remove the extra sources.')
LOOP = ('The circuit has a closed loop. The lines "684611", "tie_646_611" both end at the bus "611". Remove one line of the loop from the circuit '
	'file.')
# - The changes of B's page cases. A meter on a line and a bus without coordinates, a line written from its load-side bus, the line to 611 left out
#   and the tie to the second source closed
METER = 'new object=energymeter.m1 element=line.650632 terminal=1\n'
NO_XY_680 = ('setbusxy bus=680 ', '! setbusxy bus=680 ')
NO_XY_671 = ('setbusxy bus=671 ', '! setbusxy bus=671 ')
REVERSED_692675 = ('bus1=692.1.2.3 bus2=675.1.2.3', 'bus1=675.1.2.3 bus2=692.1.2.3')
NO_684611 = ('new object=line.684611 ', '! new object=line.684611 ')
TIE_CLOSED = ('open object=line.671680 term=1', '')


def summary(microgrids):
	'''
	:param microgrids: the microgrids keyed by name
	:type microgrids: dict
	:return: the switch and the sorted loads of each microgrid, sorted by switch
	:rtype: list
	'''
	return sorted((mg['switch'], sorted(mg['loads'])) for mg in microgrids.values())


def load_grouping_params():
	'''
	:return: the PARTITION_PARAMS of Load Grouping with one load of each feeder in a microgrid of its own
	:rtype: str
	'''
	return json.dumps({'pairings': {'mg0': ['634a_data_center'], 'mg1': ['645_hangar'], 'mg2': ['670a_residential2']},
		'mg_name': {'mg0': '', 'mg1': '', 'mg2': ''}, 'switch': {'mg0': '', 'mg1': '', 'mg2': ''}, 'gen_bus': {'mg0': '', 'mg1': '', 'mg2': ''}})


def manual_params():
	'''
	:return: the PARTITION_PARAMS of Manual with the three feeders of Lehigh typed in full
	:rtype: str
	'''
	feeders = dict(LEHIGH_FEEDERS)
	return json.dumps({'pairings': {'mg0': feeders['632633'], 'mg1': feeders['632645'], 'mg2': feeders['632670']},
		'mg_name': {'mg0': '', 'mg1': '', 'mg2': ''}, 'switch': {'mg0': '632633', 'mg1': '632645', 'mg2': '632670'},
		'gen_bus': {'mg0': '634', 'mg1': '646', 'mg2': '670'},
		'gen_obs_existing': {'mg0': 'solar_634_existing,battery_634_existing', 'mg1': '', 'mg2': 'solar_675_existing,fossil_684_existing,battery_684_existing'}})


def saved_microgrids():
	'''
	:return: the three feeders of Lehigh as saved microgrids, as a project saves them
	:rtype: dict
	'''
	return {f'mg{i}': {'switch': switch, 'gen_bus': gen_bus, 'loads': loads, 'gen_obs_existing': []}
		for i, ((switch, loads), gen_bus) in enumerate(zip(LEHIGH_FEEDERS, ('634', '645', '670')))}


def _sleep(*args):
	time.sleep(30)


def _exit(*args):
	os._exit(1)


class PageCopies(LehighCopies):
	'''Copies of Lehigh, a project folder and an uploads folder in a temporary MGU_DIR, and a working folder for the preview maps.'''
	def setUp(self):
		super().setUp()
		self.project = self.tmp / 'projects' / 'west'
		self.project.mkdir(parents=True)
		(self.tmp / 'uploads').mkdir()
		for change in (patch.object(mgu, 'MGU_DIR', str(self.tmp)), patch.object(mgu, 'PROJ_DIR', str(self.project.parent))):
			change.start()
			self.addCleanup(change.stop)
		# - A preview writes its map below static/ of the working folder
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(self.tmp)
		self.client = gui.app.test_client()

	def staged(self, path):
		'''
		Copy a circuit to the staged upload of the project "west", whose path is the "fileName" that the page posts for an uploaded circuit

		:return: the path of the staged circuit
		:rtype: str
		'''
		staged = self.tmp / 'uploads' / 'BASE_DSS_west'
		shutil.copyfile(path, staged)
		return str(staged)

	def preview(self, path, method, quantity=0, critical=CRITICAL):
		return self.client.post('/previewPartitions', json={'modelDir': 'west', 'fileName': self.staged(path), 'critLoads': critical, 'method': method,
			'mgQuantity': quantity})

	def run_microgrids(self, path, method, quantity=0, params='{}', critical=CRITICAL):
		return gui._get_microgrids(critical, method, quantity, str(path), params)


class PreparationTests(PageCopies):
	def test_only_the_part_that_a_source_feeds_is_partitioned(self):
		# - Without its coordinates and behind the open tie, the bus 680 is no node of the graph at all
		lehigh = gui._prepare_circuit(str(LEHIGH))[2]
		self.assertEqual(len(lehigh), 38)
		self.assertTrue({'sourcebus', '680'} <= set(lehigh))
		path = self.copy([NO_XY_680], METER)
		G = gui._prepare_circuit(str(path))[2]
		self.assertEqual(set(G), set(lehigh) - {'680'})
		for method, quantity in (('branch', 0), ('bottomUp', 3)):
			with self.subTest(method=method):
				self.assertEqual(summary(self.run_microgrids(path, method, quantity)), LEHIGH_FEEDERS)

	def test_a_bus_without_coordinates_stays_in_the_graph_and_gets_a_warning(self):
		path = self.copy([NO_XY_671])
		self.assertIn('671', gui._prepare_circuit(str(path))[2])
		response = self.preview(path, 'branch')
		self.assertEqual(response.status_code, 200, response.data)
		self.assertEqual(summary(response.get_json()['MICROGRIDS']), LEHIGH_FEEDERS)
		self.assertEqual(response.get_json()['warnings'], ['The bus "671" has no coordinates, so the map draws it at a made-up place.'])

	def test_preview_and_run_make_the_same_microgrids(self):
		for changes, extra in (([], ''), ([NO_XY_680], METER), ([REVERSED_692675], '')):
			path = self.copy(changes, extra)
			for method, quantity in (('branch', 0), ('bottomUp', 1), ('bottomUp', 3), ('bottomUp', 5), ('criticalLoads', 1), ('criticalLoads', 3)):
				with self.subTest(changes=changes, method=method, quantity=quantity):
					response = self.preview(path, method, quantity)
					self.assertEqual(response.status_code, 200, response.data)
					self.assertEqual(response.get_json()['MICROGRIDS'], self.run_microgrids(path, method, quantity))

	def test_a_line_written_from_the_load_side_gives_the_microgrids_of_lehigh(self):
		path = self.copy([REVERSED_692675])
		for method, quantity in (('branch', 0), ('bottomUp', 3)):
			with self.subTest(method=method):
				self.assertEqual(summary(self.run_microgrids(path, method, quantity)), summary(self.run_microgrids(LEHIGH, method, quantity)))

	def test_the_circuit_file_is_not_changed(self):
		path = self.copy([REVERSED_692675], BREAKER_ON_ONE_BUS)
		before = path.read_text()
		self.preview(path, 'branch')
		self.assertEqual((self.tmp / 'uploads' / 'BASE_DSS_west').read_text(), before)


class CircuitCheckTests(PageCopies):
	methods = (('branch', 0, '{}'), ('bottomUp', 3, '{}'), ('criticalLoads', 3, '{}'), ('loadGrouping', 0, load_grouping_params()),
		('manual', 0, manual_params()))

	def test_a_load_without_a_source_stops_every_method(self):
		path = self.copy([NO_684611])
		for method, quantity, params in self.methods:
			with self.subTest(method=method), self.assertRaises(ValueError) as error:
				self.run_microgrids(path, method, quantity, params)
			self.assertEqual(str(error.exception), NO_SOURCE)
		response = self.preview(path, 'branch')
		self.assertEqual((response.status_code, response.get_json()['message']), (400, NO_SOURCE))

	def test_two_sources_that_feed_the_same_loads_stop_every_method_and_a_saved_partition(self):
		path = self.copy([TIE_CLOSED])
		for method, quantity, params in self.methods:
			with self.subTest(method=method), self.assertRaises(ValueError) as error:
				self.run_microgrids(path, method, quantity, params)
			self.assertEqual(str(error.exception), SHARED_SOURCES)
		with self.assertRaises(ValueError) as error:
			self.run_microgrids(path, '', 0, json.dumps(saved_microgrids()))
		self.assertEqual(str(error.exception), SHARED_SOURCES)

	def test_sources_that_feed_loads_of_their_own_stop_only_the_one_source_methods(self):
		path = self.copy([('bus1=632.2 bus2=645.2', 'bus1=src2.2 bus2=645.2')],
			'new object=vsource.src2 basekv=4.16 bus1=src2.1.2.3 pu=1.00 r1=0 x1=0.0001 r0=0 x0=0.0001\n')
		with self.assertRaisesRegex(ValueError, 'Each of them feeds loads of its own, and Branch partitions the feeder of one source'):
			self.run_microgrids(path, 'branch')
		feeders = summary(self.run_microgrids(path, 'manual', 0, manual_params()))
		self.assertEqual(feeders, LEHIGH_FEEDERS)

	def test_a_closed_loop_stops_every_method_but_manual(self):
		path = self.copy(extra=TIE_646_611)
		for method, quantity, params in self.methods[:4]:
			with self.subTest(method=method), self.assertRaises(ValueError) as error:
				self.run_microgrids(path, method, quantity, params)
			self.assertEqual(str(error.exception), LOOP)
		with self.assertRaises(ValueError) as error:
			self.run_microgrids(path, 'manual', 0, manual_params())
		self.assertNotIn('closed loop', str(error.exception))
		self.assertIn('opening switch "632645" leaves', str(error.exception))

	def test_an_unknown_method_is_named_before_the_circuit_is_read(self):
		message = ('"kmeans" is not a partition method. Choose one of "bottomUp", "branch", "criticalLoads", "loadGrouping", "manual".')
		with patch.object(gui.dssConvert, 'dssToOmd') as read, self.assertRaises(ValueError) as error:
			self.run_microgrids(LEHIGH, 'kmeans')
		self.assertEqual(str(error.exception), message)
		read.assert_not_called()
		response = self.preview(LEHIGH, 'kmeans')
		self.assertEqual((response.status_code, response.get_json()['message']), (400, message))


@unittest.skipUnless(multiprocessing.get_start_method() == 'fork', 'The patched method reaches the process of the method only when it is forked.')
class MethodRunnerTests(PageCopies):
	def groups(self, method):
		_, omd, G = gui._prepare_circuit(str(LEHIGH))
		return gui.get_method_mg_groups(G, CRITICAL, method, {'omd': omd, 'num_mgs': 3})

	def test_a_method_that_takes_too_long_is_stopped(self):
		start = time.monotonic()
		with patch.object(gui, 'PARTITION_METHOD_TIME_LIMIT_S', 1), patch.object(gui, 'form_mg_groups', _sleep), self.assertRaises(ValueError) as error:
			self.groups('bottomUp')
		self.assertEqual(str(error.exception), 'Bottom-Up did not finish within 1 seconds on this circuit. Please choose a different partitioning method.')
		self.assertLess(time.monotonic() - start, 10)
		self.assertEqual(multiprocessing.active_children(), [])

	def test_a_python_error_names_the_method_and_the_error(self):
		with patch.object(gui, 'form_mg_groups', side_effect=IndexError('list index out of range')), self.assertRaises(ValueError) as error:
			self.groups('branch')
		self.assertEqual(str(error.exception), 'Branch failed on this circuit with the Python error "IndexError" (list index out of range). Please choose '
			'a different partitioning method.')
		with patch.object(gui, 'form_mg_groups', side_effect=KeyError('pairings')):
			response = self.preview(LEHIGH, 'criticalLoads', 2)
		self.assertEqual(response.status_code, 400)
		self.assertEqual(response.get_json()['message'], 'Critical Loads failed on this circuit with the Python error "KeyError" (\'pairings\'). Please '
			'choose a different partitioning method.')

	def test_a_method_that_stops_without_a_result_is_named(self):
		with patch.object(gui, 'form_mg_groups', _exit), self.assertRaises(ValueError) as error:
			self.groups('criticalLoads')
		self.assertEqual(str(error.exception), 'Critical Loads stopped without a result on this circuit. Please choose a different partitioning method.')

	def test_an_error_with_a_message_for_the_user_is_passed_on(self):
		with patch.object(gui, 'form_mg_groups', side_effect=partition.SwitchNotFoundError('No valid switch')), \
				self.assertRaisesRegex(partition.SwitchNotFoundError, '^No valid switch$'):
			self.groups('branch')
		params = json.dumps({'pairings': {'mg0': ['no_such_load']}})
		with self.assertRaisesRegex(ValueError, '^Microgrid "mg0" contains unknown loads'):
			self.run_microgrids(LEHIGH, 'loadGrouping', 0, params)

	def test_the_groups_come_back_from_the_process(self):
		_, omd, G = gui._prepare_circuit(str(LEHIGH))
		params = {'omd': omd}
		self.assertEqual(gui.get_method_mg_groups(G, CRITICAL, 'branch', params), partition.form_mg_groups(G, CRITICAL, 'branch', params))


class RouteTests(PageCopies):
	def old_partitions(self, microgrids, circuit=LEHIGH):
		shutil.copyfile(circuit, self.project / 'circuit.dss')
		return self.client.post('/previewOldPartitions', json={'MODEL_DIR': 'west', 'MICROGRIDS': microgrids, 'CRITICAL_LOADS': ['634a_data_center']})

	def test_the_saved_map_gets_the_checks_and_warnings_of_a_preview(self):
		response = self.old_partitions(saved_microgrids())
		self.assertEqual(response.status_code, 200, response.data)
		self.assertEqual(response.get_json()['warnings'], ['Microgrid "mg1" has no critical loads, so there is nothing for it to keep powered during an outage.',
			'Microgrid "mg2" has no critical loads, so there is nothing for it to keep powered during an outage.'])
		page = (self.tmp / response.get_json()['map_url'].lstrip('/')).read_text()
		self.assertIn('<strong>3 microgrids</strong>', page)
		for group, mg in saved_microgrids().items():
			self.assertIn(f'data-switch="{mg["switch"]}"', page)
			self.assertIn(f'{group}<span> · {len(mg["loads"])} loads', page)
		bad = saved_microgrids()
		bad['mg0']['switch'] = 'no_such_line'
		response = self.old_partitions(bad)
		self.assertEqual(response.status_code, 400)
		self.assertIn('Microgrid "mg0": the switch "no_such_line" is not a closed, enabled line or transformer in the circuit.', response.get_json()['message'])
		response = self.old_partitions(saved_microgrids(), self.copy([NO_XY_671]))
		self.assertEqual(response.get_json()['warnings'][-1], 'The bus "671" has no coordinates, so the map draws it at a made-up place.')
		response = self.old_partitions(saved_microgrids(), self.copy([TIE_CLOSED]))
		self.assertEqual((response.status_code, response.get_json()['message']), (400, SHARED_SOURCES))

	def has_cycles(self, circuit):
		shutil.copyfile(circuit, self.tmp / 'uploads' / 'BASE_DSS_west')
		return self.client.post('/has_cycles', json={'MODEL_DIR': 'west', 'DSS_PATH_INDICATOR': 'DIRECT TO UPLOADS FOLDER'})

	def test_the_go_button_asks_the_loop_check(self):
		for circuit in (LEHIGH, self.copy(extra=BREAKER_ON_ONE_BUS)):
			with self.subTest(circuit=circuit.name):
				response = self.has_cycles(circuit)
				self.assertEqual((response.status_code, response.get_json()), (200, {'result': False}))
		for tie in (TIE_646_611, TIE_646_611.replace('bus1=646.2 bus2=611.3', 'bus1=611.3 bus2=646.2')):
			with self.subTest(tie=tie):
				response = self.has_cycles(self.copy(extra=tie))
				self.assertEqual((response.status_code, response.get_json()['message']), (400, LOOP))

	def upload(self, circuit):
		return self.client.post('/uploadDss', data=dict(MODEL_DIR='west', onEditFlow='true', BASE_DSS_NAME=(BytesIO(circuit.read_bytes()), 'circuit.dss')))

	def test_the_upload_stops_a_load_without_a_source_and_shared_sources(self):
		response = self.upload(LEHIGH)
		self.assertEqual(response.status_code, 200, response.data)
		self.assertEqual(len(response.get_json()['loads']), 15)
		# - The staged circuit is the import's clean copy of the upload
		staged = (self.tmp / 'uploads' / 'BASE_DSS_west').read_text()
		for changes, message in (([NO_684611], NO_SOURCE), ([TIE_CLOSED], SHARED_SOURCES)):
			with self.subTest(message=message):
				response = self.upload(self.copy(changes))
				self.assertEqual((response.status_code, response.get_json()['message']), (400, message))
				self.assertEqual((self.tmp / 'uploads' / 'BASE_DSS_west').read_text(), staged)
		# - Sources that each feed loads of their own wait for the method, which is not chosen at the upload
		path = self.copy([('bus1=632.2 bus2=645.2', 'bus1=src2.2 bus2=645.2')],
			'new object=vsource.src2 basekv=4.16 bus1=src2.1.2.3 pu=1.00 r1=0 x1=0.0001 r0=0 x0=0.0001\n')
		self.assertEqual(self.upload(path).status_code, 200)


class CountRouteTests(PageCopies):
	'''The route that fills the dropdown of counts of Step 3.'''
	def counts(self, method, critical=CRITICAL, file_name=None, **extra):
		file_name = file_name if file_name == 'circuit.dss' else self.staged(file_name or LEHIGH)
		return self.client.post('/getPartitionCounts', json={'modelDir': 'west', 'fileName': file_name, 'critLoads': critical,
			'method': method, **extra})

	def test_the_route_offers_the_counts_of_each_method(self):
		for method, critical, answer in (
			('branch', CRITICAL, {'counts': [3], 'missing': [], 'dropped': [], **CHECKED}),
			('bottomUp', CRITICAL, {'counts': [1, 3, 4, 5], 'missing': [], 'dropped': [], **CHECKED}),
			('criticalLoads', CRITICAL, {'counts': [1, 3], 'missing': [], 'dropped': [], **CHECKED}),
			# - With 670a_residential2 critical too, Bottom-Up's rounds still give 4 and 5, but each leaves that load in no microgrid
			('bottomUp', CRITICAL + ['670a_residential2'], {'counts': [1, 3], 'missing': [{'count': 4, 'criticalLoads': ['670a_residential2']},
				{'count': 5, 'criticalLoads': ['670a_residential2']}], 'dropped': [], **CHECKED})):
			with self.subTest(method=method, critical=len(critical)):
				response = self.counts(method, critical)
				self.assertEqual((response.status_code, response.get_json()), (200, answer))
		# - The saved circuit of an edited project is named by its file name in the project folder
		shutil.copyfile(LEHIGH, self.project / 'circuit.dss')
		self.assertEqual(self.counts('branch', file_name='circuit.dss').get_json(), {'counts': [3], 'missing': [], 'dropped': [], **CHECKED})

	def test_the_route_refuses_what_a_preview_refuses(self):
		for method, critical, path, message in (
			('branch', [], LEHIGH, 'No critical loads are selected. Select at least one critical load and try again.'),
			('loadGrouping', CRITICAL, LEHIGH, 'Load Grouping offers no counts of microgrids. Choose Branch, Bottom-Up or Critical Loads.'),
			('lukes', CRITICAL, LEHIGH, '"lukes" is not a partition method. Choose one of "bottomUp", "branch", "criticalLoads", "loadGrouping", "manual".'),
			('bottomUp', CRITICAL, self.copy([TIE_CLOSED]), SHARED_SOURCES)):
			with self.subTest(method=method, message=message):
				response = self.counts(method, critical, str(path))
				self.assertEqual((response.status_code, response.get_json()['message']), (400, message))
		# - A circuit that changed after the page was given it gets the stale-circuit answer of a preview
		response = self.counts('branch', circuit_version='not the version of the file')
		self.assertEqual(response.status_code, 409)
		self.assertIn('The circuit changed after it was selected.', response.get_json()['message'])
		self.assertEqual(self.counts('branch', circuit_version=gui._circuit_version(str(LEHIGH))).status_code, 200)


class AssignedPreviewTests(PageCopies):
	'''The preview of Load Grouping and Manual, which posts what the user assigned and typed as Run Project posts it.'''
	def assigned_preview(self, path, method, params, critical=CRITICAL, **extra):
		return self.client.post('/previewPartitions', json={'modelDir': 'west', 'fileName': self.staged(path), 'critLoads': critical, 'method': method,
			'mgQuantity': 0, 'partitionParams': json.loads(params), **extra})

	def test_load_grouping_and_manual_preview_the_microgrids_of_their_run(self):
		for method, params in (('loadGrouping', load_grouping_params()), ('manual', manual_params())):
			with self.subTest(method=method):
				response = self.assigned_preview(LEHIGH, method, params)
				self.assertEqual(response.status_code, 200, response.data)
				self.assertEqual(response.get_json()['MICROGRIDS'], self.run_microgrids(LEHIGH, method, params=params))
		# - Load Grouping names the loads that it added behind each switch, first under the map
		warnings = self.assigned_preview(LEHIGH, 'loadGrouping', load_grouping_params()).get_json()['warnings']
		self.assertEqual(warnings[1], 'Microgrid "mg1" holds the load "646_office" as well, which you didn\'t assign to it. It is behind its switch '
			'"632645", and Load Grouping makes every load behind the switch of a microgrid a member.')

	def test_a_preview_stops_where_the_run_stops(self):
		# - Manual stops a load behind the switch that the user didn't type, as its run does
		params = json.dumps({'pairings': {'mg0': ['634a_data_center']}, 'mg_name': {'mg0': ''}, 'switch': {'mg0': ''}, 'gen_bus': {'mg0': ''},
			'gen_obs_existing': {'mg0': ''}})
		response = self.assigned_preview(LEHIGH, 'manual', params)
		self.assertEqual(response.status_code, 400)
		self.assertIn('The loads "634b_radar", "634c_atc_tower" are behind the switch "xfm1" of the microgrid "mg0" but in no microgrid.',
			response.get_json()['message'])
		with self.assertRaises(ValueError) as raised:
			self.run_microgrids(LEHIGH, 'manual', params=params)
		self.assertEqual(str(raised.exception), response.get_json()['message'])

	def test_the_preview_reads_whether_the_circuit_was_built_on_the_page(self):
		# - A group with loads of two feeders of the page-built circuit is refused as a group on several feeders only on a page-built circuit
		params = json.dumps({'pairings': {'mg0': ['634a_data_center', '645_hangar']}, 'mg_name': {'mg0': ''}, 'switch': {'mg0': ''},
			'gen_bus': {'mg0': ''}})
		wizard = FIXTURES / 'wizard_base_3mg.dss'
		response = self.assigned_preview(wizard, 'loadGrouping', params, isWizardCircuit=True)
		self.assertEqual(response.status_code, 400)
		self.assertIn('mg0 spans multiple feeder buses', response.get_json()['message'])
		response = self.assigned_preview(wizard, 'loadGrouping', params, isWizardCircuit=False)
		self.assertEqual((response.status_code, response.get_json()['error']), (422, 'SwitchNotFoundError'))
