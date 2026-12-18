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
				omd = self.feeder(state)
				self.assertAlmostEqual(self.engine.Circuit.TotalPower()[0], 0, places=4)
				with self.assertRaisesRegex(ValueError, 'clinic.*substation'):
					validation.raise_for_invalid_microgrids(self.mgs, omd)
				other = {'mg': dict(self.mgs['medical'], loads=['pumps'])}
				omd['pumps'] = {'object': 'load', 'name': 'pumps', 'parent': 'mg'}
				self.assertEqual(validation.get_outside_load_warnings(other, omd), [])

	def test_reenabled_meter_uses_final_open_state(self):
		omd = self.feeder('open load.clinic 1\ndisable load.clinic\nenable load.clinic\nclose load.clinic 1')
		self.assertAlmostEqual(sum(self.engine.CktElement.Powers()[::2]), 1, places=3)
		validation.raise_for_invalid_microgrids(self.mgs, omd)
