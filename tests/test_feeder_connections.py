"""Compare static switching decisions with the same circuits solved in OpenDSS."""
import unittest

import opendssdirect as dss
from omf.solvers.opendss import dssConvert

import microgridup_validation as validation


class FeederConnectionTests(unittest.TestCase):
	mgs = {'medical': {'switch': 'sw', 'gen_bus': 'mg', 'loads': ['clinic']}}
	line = 'new line.sw bus1=a bus2=mg phases=3'

	def feeder(self, changes='', boundary=None, source='new circuit.test bus1=src basekv=12.47'):
		text = '\n'.join([source, 'new line.in bus1=src bus2=a phases=3',
			boundary or self.line, 'new load.clinic bus1=mg.3 phases=1 kv=7.2 kw=1 pf=1',
			changes, 'makebuslist', 'setbusxy bus=mg x=1 y=2'])
		self.engine = dss.NewContext()
		self.engine.Text.Commands(text + '\nsolve')
		self.assertTrue(self.engine.Solution.Converged())
		self.engine.Circuit.SetActiveElement('load.clinic')
		tree = dssConvert.dssToTree(text, is_path=False)
		return dssConvert.evilDssTreeToGldTree(tree)

	def test_no_fictitious_source_below_an_open_or_disabled_feeder(self):
		for state in ('open line.in 1', 'disable line.in'):
			with self.subTest(state=state):
				omd = self.feeder(state)
				self.assertAlmostEqual(self.engine.CktElement.VoltagesMagAng()[0], 0)
				with self.assertRaisesRegex(ValueError, 'clinic.*substation'):
					validation.raise_for_invalid_microgrids(self.mgs, omd)

	def test_moving_the_source_does_not_leave_an_extra_substation(self):
		# The original circuit bus ends up on the island side of the switch.
		omd = self.feeder('edit vsource.source bus1=src', source='new circuit.test bus1=mg basekv=12.47')
		self.assertAlmostEqual(sum(self.engine.CktElement.Powers()[::2]), 1, places=3)
		validation.raise_for_invalid_microgrids(self.mgs, omd)

	def test_disconnected_meter_cannot_be_assigned_or_warn_as_an_outside_load(self):
		for state in ('disable load.clinic', 'edit load.clinic enabled=no', 'open load.clinic 1'):
			with self.subTest(state=state):
				omd = self.feeder()
				# Check the switch directly. Solving a circuit with an open
				# load terminal is not a reliable indicator of its open status.
				self.engine.Text.Command(state)
				self.engine.Circuit.SetActiveElement('load.clinic')
				command = dssConvert.dssToTree(state, is_path=False)
				omd['state'] = next(iter(dssConvert.evilDssTreeToGldTree(command).values()))
				if state.startswith('open'):
					self.assertTrue(self.engine.CktElement.IsOpen(1, 1))
				else:
					self.assertFalse(self.engine.CktElement.Enabled())
				with self.assertRaisesRegex(ValueError, 'clinic.*substation'):
					validation.raise_for_invalid_microgrids(self.mgs, omd)
				other = {'mg': dict(self.mgs['medical'], loads=['pumps'])}
				omd['pumps'] = {'object': 'load', 'name': 'pumps', 'parent': 'mg'}
				self.assertEqual(validation.get_outside_load_warnings(other, omd), [])

	def test_load_status_aliases_follow_the_last_assignment(self):
		for state in ('e=no', 'en=1', 'enabled=yes en=no', 'enabled=no en=yes', 'en=no enabled=true'):
			with self.subTest(state=state):
				omd = self.feeder('edit load.clinic ' + state)
				if self.engine.CktElement.Enabled():
					validation.raise_for_invalid_microgrids(self.mgs, omd)
				else:
					with self.assertRaisesRegex(ValueError, 'clinic.*substation'):
						validation.raise_for_invalid_microgrids(self.mgs, omd)

	def test_line_and_transformer_status_abbreviations_match_dss(self):
		for kind, boundary in [('line', self.line), ('transformer', 'new transformer.sw phases=3 '
				'windings=2 buses=[a,mg] kvs=[12.47,12.47]')]:
			for state in ('en=no', 'ena=1', 'enabled=no en=yes', 'en=no enabled=yes'):
				with self.subTest(kind=kind, state=state):
					omd = self.feeder(f'edit {kind}.sw {state}', boundary)
					self.engine.Circuit.SetActiveElement(f'{kind}.sw')
					if self.engine.CktElement.Enabled():
						validation.raise_for_invalid_switches(self.mgs, omd)
					else:
						with self.assertRaisesRegex(ValueError, 'not a closed, enabled'):
							validation.raise_for_invalid_switches(self.mgs, omd)
		# The single-letter E on a line is not Enabled.
		omd = self.feeder('edit line.sw e=200')
		self.engine.Circuit.SetActiveElement('line.sw')
		self.assertTrue(self.engine.CktElement.Enabled())
		validation.raise_for_invalid_switches(self.mgs, omd)

	def test_reenabled_meter_uses_final_open_state(self):
		omd = self.feeder('open load.clinic 1\ndisable load.clinic\nenable load.clinic\nclose load.clinic 1')
		self.assertAlmostEqual(sum(self.engine.CktElement.Powers()[::2]), 1, places=3)
		validation.raise_for_invalid_microgrids(self.mgs, omd)

	def test_transformer_edits_follow_the_selected_winding(self):
		transformer = 'new transformer.sw phases=3 windings=2 buses=[a,unused] kvs=[12.47,12.47]'
		for edits in (
			'edit transformer.sw wdg=2 bus=mg.1.2.3.0',
			'edit transformer.sw wdg=2\nedit transformer.sw bus=mg.1.2.3.0',
			'edit transformer.sw wdg=1 bus=unused wdg=2 bus=mg.1.2.3.0 wdg=1 bus=a',
			'edit transformer.sw wdg=1\nedit transformer.sw kvs=[12.47,12.47]\nedit transformer.sw bus=mg.1.2.3.0',
			'edit transformer.sw buses=[a mg.1.2.3.0]',
		):
			with self.subTest(edits=edits):
				omd = self.feeder(edits, transformer)
				self.assertAlmostEqual(sum(self.engine.CktElement.Powers()[::2]), 1, places=3)
				validation.raise_for_invalid_microgrids(self.mgs, omd)
				self.assertEqual(validation._outage_branches(omd)['transformer', 'sw'], ('a', 'mg'))
				device = next(o for o in validation.connected_omd(omd).values() if o.get('name') == 'sw')
				self.assertEqual(device['!TOCODE'], '.1.2.3.0')
				self.assertEqual(next(o['to'] for o in omd.values() if o.get('name') == 'sw'), 'unused')

	def test_moving_transformer_primary_can_disconnect_a_load(self):
		transformer = 'new transformer.sw phases=3 buses=[a,mg] kvs=[12.47,12.47]'
		omd = self.feeder('edit transformer.sw wdg=1\nedit transformer.sw bus=detached', transformer)
		self.assertAlmostEqual(self.engine.CktElement.VoltagesMagAng()[0], 0)
		with self.assertRaisesRegex(ValueError, 'clinic.*substation'):
			validation.raise_for_invalid_microgrids(self.mgs, omd)

	def test_opposite_terminals_can_break_every_conducting_path(self):
		line = ('new line.sw bus1=a.1.3 bus2=mg.1.3 phases=2 '
			'r1=.1 r0=.1 x1=.1 x0=.1 c1=0 c0=0')
		omd = self.feeder('open line.sw 1 1\nopen line.sw 2 2', line)
		self.assertAlmostEqual(self.engine.CktElement.VoltagesMagAng()[0], 0)
		with self.assertRaisesRegex(ValueError, 'sw'):
			validation.raise_for_invalid_microgrids(self.mgs, omd)
		# Conductor 2 maps to node 3 at each end of this line.
		omd = self.feeder('open line.sw 1 1\nopen line.sw 2 1', line)
		self.assertAlmostEqual(sum(self.engine.CktElement.Powers()[::2]), 1, places=3)
		validation.raise_for_invalid_microgrids(self.mgs, omd)

	def test_individually_opened_transformer_poles_cut_off_the_load(self):
		xf = 'new transformer.sw phases=3 buses=[a,mg] kvs=[12.47,12.47]'
		omd = self.feeder('open transformer.sw 1 1\nopen transformer.sw 1 2\nopen transformer.sw 1 3', xf)
		self.assertAlmostEqual(self.engine.CktElement.VoltagesMagAng()[0], 0)
		with self.assertRaisesRegex(ValueError, 'sw'):
			validation.raise_for_invalid_microgrids(self.mgs, omd)

	def test_tertiary_remains_live_when_only_the_secondary_opens(self):
		xf = 'new transformer.sw phases=3 windings=3 buses=[a,aux,spare] kvs=[12.47,12.47,12.47]'
		for state in ('', 'open transformer.sw 2'):
			with self.subTest(state=state):
				omd = self.feeder('edit transformer.sw wdg=3 bus=mg.1.2.3.0\n' + state, xf)
				self.assertAlmostEqual(sum(self.engine.CktElement.Powers()[::2]), 1, places=3)
				validation.raise_for_invalid_microgrids(self.mgs, omd)
				validation.raise_for_invalid_microgrids(self.mgs, validation.connected_omd(omd))
				self.engine.Text.Commands('open transformer.sw 1\nsolve')
				self.engine.Circuit.SetActiveElement('load.clinic')
				self.assertAlmostEqual(self.engine.CktElement.VoltagesMagAng()[0], 0)
		omd = self.feeder('edit transformer.sw wdg=3 bus=mg\nopen transformer.sw 3', xf)
		self.assertAlmostEqual(self.engine.CktElement.VoltagesMagAng()[0], 0)
		with self.assertRaisesRegex(ValueError, 'clinic.*substation'):
			validation.raise_for_invalid_microgrids(self.mgs, omd)

	def test_open_primary_leaves_other_windings_connected_to_each_other(self):
		xf = 'new transformer.xf phases=3 windings=3 buses=[unused,a,mg] kvs=[12.47,12.47,12.47]'
		omd = self.feeder('open transformer.xf 1', xf)
		self.assertAlmostEqual(sum(self.engine.CktElement.Powers()[::2]), 1, places=3)
		mgs = {'medical': dict(self.mgs['medical'], switch='in')}
		validation.raise_for_invalid_microgrids(mgs, omd)
		self.assertNotIn('xf', validation._circuit_graph(omd)[1])
		self.assertEqual(validation._outage_branches(omd)['transformer', 'xf'], ('a', 'mg'))

	def test_manual_partition_selects_the_transformer_feeding_a_tertiary(self):
		from microgridup_gen_mgs import get_edge_name

		xf = 'new transformer.sw phases=3 windings=3 buses=[a,aux,mg] kvs=[12.47,12.47,12.47]'
		omd = self.feeder(boundary=xf)
		self.assertEqual(get_edge_name('a', 'mg', omd.values()), 'sw')
		self.assertEqual(get_edge_name('mg', 'clinic', omd.values()), 'sw')


class SwitchingTests(unittest.TestCase):
	def test_control_restores_only_initially_closed_conductors(self):
		import logging
		import os
		from pathlib import Path
		from tempfile import TemporaryDirectory
		from unittest.mock import patch
		import microgridup
		import microgridup_control as control

		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		os.chdir(tmp.name)
		text = ('clear\nnew circuit.test bus1=src basekv=12.47\n'
			'new line.in phases=2 bus1=src.1.3 bus2=a.1.3 r1=.1 r0=.1 x1=.1 x0=.1 c1=0 c0=0\n'
			'new transformer.sw phases=3 windings=2 buses=[a,mg] kvs=[12.47,12.47]\n'
			'open line.in 1\nclose line.in 1 2\n'
			'open transformer.sw 1 1\nopen transformer.sw 1 2\nclose transformer.sw 1 1\n'
			'new loadshape.profile npts=49 interval=1 useactual=yes mult=[' + ','.join(['1'] * 49) + ']\n'
			'new load.clinic bus1=mg.3 phases=1 kv=7.2 kw=1 pf=1 yearly=profile\n'
			'makebuslist\nset voltagebases=[12.47]\ncalcvoltagebases\n')
		Path('circuit_plus_mgAll.dss').write_text(text)
		data = microgridup.get_immutable_dict({
			'MODEL_DIR': Path.cwd().name, 'FAULTED_LINES': ['IN'], 'REOPT_INPUTS': {'year': 2017},
			'CRITICAL_LOADS': ['clinic'], 'MICROGRIDS': {'mg': {'switch': 'sw', 'gen_bus': 'mg',
				'loads': ['clinic'], 'gen_obs_existing': []}}})
		with patch.object(microgridup, 'PROJ_DIR', str(Path.cwd().parent)), patch.object(control.offline, 'plot'):
			control.play(data, 24, 1, logging.getLogger(__name__))
		# Replay the exact actions from the generated control script.
		engine = dss.NewContext()
		engine.Text.Command(f'redirect "{Path("dss_run_file.dss").resolve()}"')
		for element, states in [('line.in', [True, False]), ('transformer.sw', [False, True, False])]:
			with self.subTest(element=element):
				engine.Circuit.SetActiveElement(element)
				actual = [engine.CktElement.IsOpen(1, pole) for pole in range(1, len(states) + 1)]
				self.assertEqual(actual, states)

	def test_switch_name_shared_with_a_load_operates_the_branch(self):
		from microgridup_control import _switch_actions

		text = ('new circuit.test bus1=src basekv=12.47\n'
			'new line.clinic bus1=src bus2=mg phases=3\n'
			'new load.clinic bus1=mg.3 phases=1 kv=7.2 kw=1 pf=1')
		tree = dssConvert.dssToTree(text, is_path=False)
		mgs = {'medical': {'switch': 'clinic', 'gen_bus': 'mg', 'loads': ['clinic']}}
		opening, closing = _switch_actions(tree, ['CLINIC'], mgs)
		self.assertEqual(len(opening.splitlines()), 1)
		engine = dss.NewContext()
		engine.Text.Commands(text + '\n' + opening + 'solve')
		engine.Circuit.SetActiveElement('line.clinic')
		self.assertTrue(engine.CktElement.IsOpen(1, 3))
		engine.Text.Commands(closing + 'solve')
		engine.Circuit.SetActiveElement('line.clinic')
		self.assertFalse(engine.CktElement.IsOpen(1, 3))

	def test_restoration_matches_opendss_conductor_numbering(self):
		from microgridup_control import _switch_actions

		for block in (
			'new line.x phases=4 bus1=src.1.2.3.0 bus2=mg.1.2.3.0\nopen line.x 1 2',
			'new linecode.zz nphases=3\nedit linecode.zz nphases=2\n'
			'new line.x bus1=src.1.3 bus2=mg.1.3 linecode=zz\nopen line.x 1 1',
			'new linecode.01 nphases=2\nnew line.x bus1=src.1.3 bus2=mg.1.3 linecode="01"\nopen line.x 1 1',
			'new linecode.zz nphases="2"\nnew line.x bus1=src.1.3 bus2=mg.1.3 linecode=zz\nopen line.x 1 1',
			'new line.x phases=3 bus1=src bus2=mg\nopen line.x 01 02',
		):
			with self.subTest(block=block):
				text = 'new circuit.test bus1=src\n' + block
				engine = dss.NewContext()
				engine.Text.Commands(text)
				engine.Circuit.SetActiveElement('line.x')
				poles = range(1, engine.CktElement.NumPhases() + 1)
				before = [engine.CktElement.IsOpen(1, i) for i in poles]
				opening, closing = _switch_actions(dssConvert.dssToTree(text, is_path=False), ['x'], {})
				self.assertEqual(len(closing.splitlines()), before.count(False))
				engine.Text.Commands(opening + closing)
				self.assertEqual([engine.CktElement.IsOpen(1, i) for i in poles], before)
