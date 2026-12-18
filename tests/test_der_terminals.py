"""Generator ratings follow OpenDSS load terminals, including implicit nodes."""
import logging
import math
import os
from pathlib import Path
import tempfile
import unittest

import opendssdirect as dss
import microgridup as mgu
from microgridup_hosting_cap import _mg_phase_and_kv


class DERTerminalTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(tmp.name)
		self.data = mgu.get_immutable_dict({'MICROGRIDS': {'mg': {'gen_bus': 'town', 'loads': ['clinic']}}})

	def check_rating(self, connection, expected_nodes, edits=''):
		kv = 12.47 if len(expected_nodes) > 1 else 12.47 / math.sqrt(3)
		Path('base.dss').write_text(
			'clear\nnew circuit.test basekv=12.47 bus1=source\n'
			'new line.feeder bus1=source bus2=town r1=.05 x1=.2\n'
			'new load.reference phases=1 bus1=town.1.0 kv=7.2 kw=4 pf=.95\n'
			f'new load.clinic {connection} kv={kv} kw=6 pf=.95\n{edits}\n'
			'new load.other phases=1 conn=delta bus1=town.1.3 kv=12.47 kw=4 pf=.95\n'
			'makebuslist\nset voltagebases=[12.47]\ncalcvoltagebases\n')
		rating = _mg_phase_and_kv(self.data, 'mg', 'base.dss', logging.getLogger(__name__))
		self.assertTrue(dss.Solution.Converged())
		dss.Loads.Name('clinic')
		self.assertEqual([n for n in dss.CktElement.NodeOrder() if n], expected_nodes)
		self.assertEqual(rating['phases'], list(map(str, expected_nodes)))
		self.assertAlmostEqual(rating['kv'], kv)

	def test_partial_node_lists_do_not_limit_the_default_three_phases(self):
		for suffix in ('.1', '.1.2'):
			with self.subTest(suffix=suffix):
				self.check_rating('bus1=town' + suffix, [1, 2, 3])

	def test_implicit_single_phase_bus_abbreviations_and_inheritance(self):
		for setting in ('ph=1', 'p=1', 'like=reference'):
			with self.subTest(setting=setting):
				self.check_rating(setting + ' bus1=town', [1])

	def test_partial_edits_do_not_erase_the_connection(self):
		self.check_rating('phases=1 bus1=town.2.0', [2], 'edit load.clinic kw=7')
		self.check_rating('phases=1 conn=delta bus1=town.1.3', [1, 3], 'edit load.clinic pf=.9')

	def test_meter_and_bus_names_are_case_insensitive(self):
		self.data = mgu.get_immutable_dict({'MICROGRIDS': {'mg': {'gen_bus': 'Town', 'loads': ['CLINIC']}}})
		self.check_rating('phases=1 bus1=town.2.0', [2])
