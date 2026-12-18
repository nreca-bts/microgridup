"""Verify the final meter profiles with OpenDSS, including on repeated circuit builds."""
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest

import opendssdirect as dss
from omf.solvers.opendss import dssConvert

from microgridup_control import _shed_loads, compute_manual_balance
from microgridup_hosting_cap import _dispatch_tree, _make_full_dss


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

	def test_edited_kw_after_kvar_retains_previous_power_factor(self):
		# In a load edit, kW after kvar restores the preceding power factor.
		self.build(edit='edit load.clinic kvar=10 kw=50\n')
		self.check_power(.75)

	def check_native_load_rating(self, settings):
		for terminal in ('phases=1 bus1=mg.2.0 kv=2.4', 'phases=3 bus1=mg kv=4.16'):
			with self.subTest(terminal=terminal, settings=settings):
				Path('base.dss').write_text(
					'clear\nnew circuit.test basekv=4.16 bus1=mg\n'
					f'new load.clinic {terminal} {settings}\n')
				dss.Text.Command(f'redirect "{Path("base.dss").resolve()}"')
				dss.Solution.Solve()
				self.assertTrue(dss.Solution.Converged())
				dss.Loads.Name('clinic')
				kw = dss.Loads.kW()
				ratio = dss.Loads.kvar() / kw
				mg = MappingProxyType({'gen_obs_existing': []})
				_make_full_dss(mg, [], 'base.dss', 'first.dss')
				_make_full_dss(mg, [], 'first.dss', 'second.dss')
				dss.Text.Command(f'redirect "{Path("second.dss").resolve()}"')
				dss.Text.Command('set mode=yearly stepsize=1h number=1')
				self.check_power(ratio)

	def test_implicit_power_factor_survives_meter_profiles(self):
		self.check_native_load_rating('')
		self.check_native_load_rating('kvar=5')
		self.check_native_load_rating('kvar=-5\nedit load.clinic kw=60')
		self.check_native_load_rating('kw=100')
		self.check_native_load_rating('kw=100\nedit load.clinic kw=60')

	def test_kva_and_edited_power_factor_survive_meter_profiles(self):
		self.check_native_load_rating('kva=110')
		self.check_native_load_rating('kva=110 pf=.8\nedit load.clinic kvar=50')
		self.check_native_load_rating('kw=100 kva=110\nedit load.clinic kvar=50')
		self.check_native_load_rating('kva=110 pf=.8\nedit load.clinic kvar=50\nedit load.clinic pf=.9')

	def test_power_factor_only_keeps_native_kw_for_fixed_reactive_models(self):
		Path('base.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 bus1=mg\n'
			'new load.clinic bus1=mg kv=4.16 pf=.8 model=6\n')
		dss.Text.Command(f'redirect "{Path("base.dss").resolve()}"')
		dss.Loads.Name('clinic')
		tree, _ = _dispatch_tree('base.dss')
		load = next(row for row in tree if row.get('object') == 'load.clinic')
		self.assertEqual(float(load['kw']), dss.Loads.kW())
		self.assertEqual(float(load['pf']), dss.Loads.PF())

	def test_invalid_kva_power_factor_does_not_generate_nan_reactive_demand(self):
		Path('base.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 bus1=mg\n'
			'new load.clinic bus1=mg kv=4.16 kva=100 pf=1.2\n')
		with self.assertRaisesRegex(ValueError, 'Invalid power factor'):
			_make_full_dss(MappingProxyType({'gen_obs_existing': []}), [], 'base.dss', 'built.dss')

	def test_quoted_meter_and_underscored_meter_get_distinct_profiles(self):
		Path('loads.csv').write_text('east wing,east_wing\n40,15\n80,25\n')
		Path('base.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 bus1=mg\n'
			'new "load.east wing" bus1=mg phases=3 kv=4.16 kw=100 pf=1\n'
			'new load.east_wing bus1=mg phases=3 kv=4.16 kw=100 pf=1\n'
			'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')
		_make_full_dss(MappingProxyType({'gen_obs_existing': []}), [], 'base.dss', 'built.dss')
		dss.Text.Command(f'redirect "{Path("built.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		for pair in ((40, 15), (80, 25)):
			dss.Solution.Solve()
			for meter, expected in zip(('east wing', 'east_wing'), pair):
				dss.Loads.Name(meter)
				self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), expected, delta=.01)

	def test_shedding_does_not_replace_a_critical_profile(self):
		for meter in ('clinic', 'clinic south'):
			with self.subTest(meter=meter):
				tree = dssConvert.dssToTree(
					'clear\nnew circuit.test basekv=4.16 bus1=mg\n'
					'new loadshape.clinic_shape npts=3 interval=1 useactual=yes mult=[40,80,20]\n'
					'new loadshape.shed_clinic_shape npts=3 interval=1 useactual=yes mult=[10,15,30]\n'
					f'new "load.{meter}" bus1=mg kv=4.16 kw=100 pf=1 yearly=clinic_shape\n'
					'new load.shed_clinic bus1=mg kv=4.16 kw=100 pf=1 yearly=shed_clinic_shape\n',
					is_path=False)
				_shed_loads(tree, [meter, 'shed_clinic'], ['shed_clinic'], 1, 2)
				dssConvert.treeToDss(tree, 'outage.dss')
				dss.Text.Command(f'redirect "{Path("outage.dss").resolve()}"')
				dss.Text.Command('set mode=yearly stepsize=1h number=1')
				for shed, critical in [(40, 10), (0, 15), (20, 30)]:
					dss.Solution.Solve()
					for name, kw in ((meter, shed), ('shed_clinic', critical)):
						dss.Loads.Name(name)
						self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), kw, delta=.01)

	def test_enable_command_is_not_a_meter_to_shed(self):
		self.build(edit='disable load.clinic\nenable load.clinic\n')
		tree = dssConvert.dssToTree('second.dss')
		_shed_loads(tree, ['clinic'], [], 1, 2)
		mg = {'loads': ['clinic'], 'gen_bus': 'mg'}
		balance = compute_manual_balance(1, 2, mg, tree, logging.getLogger(__name__))
		self.assertEqual(balance['all_loads_shapes_kw'].tolist(), [40, 0, 20])
		dssConvert.treeToDss(tree, 'outage.dss')
		dss.Text.Command(f'redirect "{Path("outage.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		for kw in (40, 0, 20):
			dss.Solution.Solve()
			dss.Loads.Name('clinic')
			self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), kw, delta=.01)

	def test_initial_kvar_before_kw_uses_native_load_power_factor(self):
		Path('base.dss').write_text(
			'clear\nnew circuit.test basekv=4.16 bus1=mg\n'
			'new load.clinic bus1=mg phases=3 kv=4.16 kvar=75 kw=100\n')
		dss.Text.Command(f'redirect "{Path("base.dss").resolve()}"')
		dss.Solution.Solve()
		dss.Loads.Name('clinic')
		ratio = dss.Loads.kvar() / dss.Loads.kW()
		_make_full_dss(MappingProxyType({'gen_obs_existing': []}), [], 'base.dss', 'built.dss')
		dss.Text.Command(f'redirect "{Path("built.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		self.check_power(ratio)

	def test_metered_fixed_load_uses_hourly_demand_and_sheds_only_during_outage(self):
		for status in ('status=fixed', 'st="fixed"', 's=f', 'status=fixed\nedit load.clinic stat=variable\nedit load.clinic status=fixed'):
			with self.subTest(status=status):
				self.build(edit=f'edit load.clinic {status}\n')
				self.assertIn(status, Path('base.dss').read_text())
				dss.Text.Command('set loadmult=2')
				self.check_power(.75)
				tree = dssConvert.dssToTree('second.dss')
				_shed_loads(tree, ['clinic'], [], 1, 2)
				dssConvert.treeToDss(tree, 'outage.dss')
				dss.Text.Command(f'redirect "{Path("outage.dss").resolve()}"')
				dss.Text.Command('set mode=yearly stepsize=1h number=1')
				for kw in (40, 0, 20):
					dss.Solution.Solve()
					self.assertTrue(dss.Solution.Converged())
					dss.Loads.Name('clinic')
					self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), kw, delta=.01)
					self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), kw * .75, delta=.01)

	def test_meter_profiles_keep_explicit_nonfixed_load_status(self):
		for status in ('variable', 'exempt'):
			with self.subTest(status=status):
				self.build(edit=f'edit load.clinic status=fixed\nedit load.clinic s=fixed\nedit load.clinic status={status}\n')
				self.check_power(.75)
				load = next(row for row in dssConvert.dssToTree('second.dss') if row.get('object') == 'load.clinic')
				self.assertEqual(load['status'], status)

	def test_fixed_reactive_models_keep_rated_kvar_across_meter_updates(self):
		for model in ('model=6', 'mod=7', 'model=6.0 pf=.8', 'model=6\nedit load.clinic mod=1\nedit load.clinic model=7'):
			with self.subTest(model=model):
				self.build(edit=f'edit load.clinic {model}\n')
				for kw in (40, 80, 20):
					dss.Solution.Solve()
					self.assertTrue(dss.Solution.Converged())
					dss.Loads.Name('clinic')
					self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), kw, delta=.01)
					self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), 75, delta=.02)

	def test_fixed_reactive_load_shedding_does_not_enable_inactive_meters(self):
		self.build(edit='edit load.clinic model=6\ndisable load.clinic\n')
		tree = dssConvert.dssToTree('second.dss')
		self.assertEqual(_shed_loads(tree, ['clinic'], [], 1, 2), [])

	def test_allocated_load_profiles_follow_native_power_factor(self):
		for settings in ('xfkva=120 allocationfactor=.5', 'kwh=14400 kwhdays=30',
				'xf=60 alloc=.8\nedit load.clinic alloc=.6',
				'kwh=3600 kwhd=30 cf=2\nedit load.clinic kwh=7200'):
			self.check_native_load_rating(settings)

	def test_allocated_loads_keep_fixed_kvar_after_meter_updates(self):
		for model in (6, 7):
			for settings in ('xfkva=120 allocationfactor=.5 pf=.8', 'kwh=14400 kwhdays=30 cfactor=2 pf=.8'):
				with self.subTest(model=model, settings=settings):
					Path('base.dss').write_text(
						'clear\nnew circuit.test basekv=4.16 bus1=mg\n'
						f'new load.clinic bus1=mg kv=4.16 model={model} {settings}\n')
					dss.Text.Command(f'redirect "{Path("base.dss").resolve()}"')
					dss.Loads.Name('clinic')
					rated_kvar = dss.Loads.kvar()
					mg = MappingProxyType({'gen_obs_existing': []})
					_make_full_dss(mg, [], 'base.dss', 'first.dss')
					_make_full_dss(mg, [], 'first.dss', 'second.dss')
					dss.Text.Command(f'redirect "{Path("second.dss").resolve()}"')
					dss.Text.Command('set mode=yearly stepsize=1h number=1')
					for kw in (40, 80, 20):
						dss.Solution.Solve()
						self.assertTrue(dss.Solution.Converged())
						dss.Loads.Name('clinic')
						self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), kw, delta=.01)
						self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), rated_kvar, delta=.02)

	def test_power_edits_follow_native_kw_and_pf_selection(self):
		for settings in (
				'kw=100 kvar=75\nedit load.clinic kw=50\nedit load.clinic pf=-.88',
				'kw=100 kvar=75\nedit load.clinic kw=0\nedit load.clinic kw=50',
				'kw=0 kvar=0\nedit load.clinic kw=100',
				'kw=100 kvar=0 pf=-.9'):
			self.check_native_load_rating(settings)

	def test_fixed_reactive_models_keep_the_sign_of_edited_pf(self):
		for model in (6, 7):
			with self.subTest(model=model):
				self.build(edit=f'edit load.clinic model={model} kw=50\nedit load.clinic pf=-.8\n')
				for kw in (40, 80, 20):
					dss.Solution.Solve()
					self.assertTrue(dss.Solution.Converged())
					dss.Loads.Name('clinic')
					self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), kw, delta=.01)
					self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), -37.5, delta=.02)

	def test_obsolete_kvar_does_not_mask_an_invalid_pf_edit(self):
		for pf in (0, 1.2, -1.2):
			with self.subTest(pf=pf), self.assertRaisesRegex(ValueError, 'Invalid power factor'):
				self.build(edit=f'edit load.clinic kw=50\nedit load.clinic pf={pf}\n')

	def test_abbreviated_disable_is_not_undone_when_the_feeder_returns(self):
		for edit in ('en=no', 'enabled=no\nedit load.clinic en=yes\nedit load.clinic enabled=no'):
			with self.subTest(edit=edit):
				self.build(edit=f'edit load.clinic model=6 {edit}\n')
				tree = dssConvert.dssToTree('second.dss')
				dss.Loads.Name('clinic')
				self.assertFalse(dss.CktElement.Enabled())
				self.assertEqual(_shed_loads(tree, ['clinic'], [], 1, 2), [])
