"""Verify the final meter profiles with OpenDSS, including on repeated circuit builds."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest

import opendssdirect as dss
from omf.solvers.opendss import dssConvert

from microgridup_hosting_cap import _make_full_dss


class MeterProfileTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(temp.name)
		Path('loads.csv').write_text('clinic\n40\n80\n20\n')
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')

	def build(self, edit='', existing=''):
		Path('base.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 bus1=mg\n' + existing +
			'new load.clinic bus1=mg phases=3 kv=4.16 kw=100 kvar=75\n' + edit +
			'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')
		mg = MappingProxyType({'gen_obs_existing': []})
		_make_full_dss(mg, [], 'base.dss', 'first.dss')
		_make_full_dss(mg, [], 'first.dss', 'second.dss')
		def shapes(path):
			return [row for row in dssConvert.dssToTree(path) if row.get('object', '').startswith('loadshape.')]
		self.assertEqual(shapes('first.dss'), shapes('second.dss'))
		dss.Text.Command(f'redirect "{Path("second.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')

	def check_power(self, ratio):
		for kw in (40, 80, 20):
			dss.Solution.Solve()
			self.assertTrue(dss.Solution.Converged())
			dss.Loads.Name('clinic')
			self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), kw, delta=.01)
			self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), ratio * kw, delta=.01)

	def test_uploaded_multiplier_with_generated_name_is_not_meter_data(self):
		self.build(existing='new loadshape.clinic_shape npts=2 interval=1 mult=[0.5,0.25]\n')
		self.check_power(.75)
		dss.LoadShape.Name('clinic_shape')
		self.assertEqual(dss.LoadShape.PMult(), [.5, .25])

	def test_static_load_edits_use_final_kw_and_kvar(self):
		self.build(edit='edit load.clinic kw=50 kvar=10\n')
		self.check_power(.2)

	def test_editing_kw_alone_retains_power_factor(self):
		self.build(edit='edit load.clinic kw=50\n')
		self.check_power(.75)
