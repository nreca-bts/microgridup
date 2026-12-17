"""Power-flow and control regressions. The circuit tests run locally with OpenDSS."""
import logging
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest

import numpy as np
import opendssdirect as dss
import pandas as pd
from omf.solvers.opendss import dssConvert

import microgridup_control as control
from microgridup_hosting_cap import _make_full_dss
from microgridup_qsts import load_kvar_profile, normalize_monitors


class ControlTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, os.getcwd())
		self.addCleanup(dss.Basic.DataPath, dss.Basic.DataPath())
		self.addCleanup(dss.Basic.ClearAll)
		os.chdir(temp.name)
		self.logger = logging.getLogger(__name__)

	def test_actual_profiles_preserve_kvar_and_only_shed_during_outage(self):
		Path('base.dss').write_text(
			'clear\nnew object=circuit.test basekv=4.16 phases=3 bus1=mg pu=1\n'
			'new object=load.critical bus1=mg.1.2.3 phases=3 kv=4.16 kw=100 kvar=75\n'
			'new object=load.shed bus1=mg.1.2.3 phases=3 kv=4.16 kw=100 pf=0.8\n'
			'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n'
		)
		Path('loads.csv').write_text('critical,shed\n40,40\n80,80\n20,20\n')
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')
		_make_full_dss(MappingProxyType({'gen_obs_existing': []}), [], 'base.dss', 'result.dss')
		tree = dssConvert.dssToTree('result.dss')
		control._shed_loads(tree, {'SHED', 'critical'}, ['CRITICAL'], 1, 2)
		dssConvert.treeToDss(tree, 'control.dss')
		dss.Text.Command(f'redirect "{Path("control.dss").resolve()}"')
		dss.Text.Command('set mode=yearly stepsize=1h number=1')
		for t, kw in enumerate([40, 80, 20]):
			dss.Solution.Solve()
			self.assertTrue(dss.Solution.Converged())
			for meter in ['critical', 'shed']:
				dss.Circuit.SetActiveElement('load.' + meter)
				expected = 0 if meter == 'shed' and t == 1 else kw
				self.assertAlmostEqual(sum(dss.CktElement.Powers()[::2]), expected, delta=.01)
				self.assertAlmostEqual(sum(dss.CktElement.Powers()[1::2]), .75 * expected, delta=.01)
		self.assertAlmostEqual(float(load_kvar_profile({'pf': '-0.8'}, [40])[1:-1]), -30)

	def test_source_real_power_and_phase_voltage(self):
		pd.DataFrame({'Name':['monload-abc','monload-single'], 'V1':[4160/math.sqrt(3), 120]}).to_csv('run_load.csv',index=False)
		pd.DataFrame({'V1':[1000]*3, 'I1':[50]*3, 'VAngle1':[0]*3, 'IAngle1':[180,90,0]}).to_csv('run_source.csv',index=False)
		tree = [{'object':'load.abc','phases':'3','kv':'4.16'}, {'object':'load.single','phases':'1','kv':'0.12'}]
		normalize_monitors('run',tree)
		np.testing.assert_allclose(pd.read_csv('run_load.csv')['V1(PU)'], [1,1])
		np.testing.assert_allclose(pd.read_csv('run_source.csv')['P1(kW)'], [50,0,-50], atol=1e-8)

	def test_one_fuel_curve_per_machine_and_hour(self):
		# A three-phase 100 kW machine delivers 75 kW, is off, then absorbs 30 kW.
		cols = ['P1(kW)','P2(kW)','P3(kW)']
		frame = pd.DataFrame({name:[0]*24+[25,0,-10]+[0]*24 for name in cols})
		frame['Name'] = 'monvsource-leadgen_671'
		frame.to_csv('run.csv', index=False)
		mgs = {'mg':{'gen_bus':'671', 'loads':[]}}
		kwh,diesel,gas,traces,_,_ = control.extract_charting_data(
			'run.csv',mgs,cols,500,3,{}, {'mg':{'leadgen_671':100}},2017,{},{},{},{},self.logger)
		self.assertEqual(kwh,75)
		self.assertAlmostEqual(diesel['mg'],control.estimate_diesel_consumption(100,.75))
		self.assertAlmostEqual(gas['mg'],control.estimate_natural_gas_consumption(100,.75))
		self.assertEqual(len(traces),1)
		np.testing.assert_allclose(traces[0].y[24:27], [75,0,-30])
		self.assertIn('Peak absorption was 30.0 kW', Path('user_warnings.txt').read_text())

	def test_outage_warning_uses_unrounded_machine_totals_and_ignores_noise(self):
		cols = ['P1(kW)', 'P2(kW)', 'P3(kW)']
		# Both violations round to 0.0 kW at one decimal place. Exclude
		# pre/post-outage samples, phase imbalances, and solver noise.
		frame = pd.DataFrame({cols[0]: [500]*24 + [40.03125, -15.03125, -5, 40.001] + [-500]*24,
			cols[1]: [10]*52, cols[2]: [5]*52, 'Name': 'monvsource-leadgen_671'})
		frame.to_csv('run.csv', index=False)
		mgs = {'mg': {'gen_bus': '671', 'loads': []}}
		for _ in range(2):
			control.extract_charting_data('run.csv', mgs, cols, 500, 4, {}, {'mg': {'leadgen_671': 55}},
				2017, {}, {}, {}, {}, self.logger)
		warnings = Path('user_warnings.txt').read_text().splitlines()
		self.assertEqual(len(warnings), 1)
		self.assertIn('mg generator leadgen_671', warnings[0])
		self.assertIn('55.03125 kW, an excess of 0.03125 kW', warnings[0])
		self.assertIn('Peak absorption was 0.03125 kW', warnings[0])
		self.assertEqual(warnings[0].count('1 outage hour'), 2)

	def test_manual_outage_traces_preserve_device_power_and_battery_sign(self):
		# In order, discharge, charge with curtailment, then a shortage.
		mgs = {'mg': {'gen_bus': '671', 'loads': ['critical'], 'gen_obs_existing': []}}
		manual = {'mg': {'All loads loadshapes during outage (kw)': [6, 6, 12],
			'All rengen loadshapes during outage (kw)': [0, 24, 3],
			'Cumulative battery loadshape during outage (kw)': [6, -6, 6],
			'Surplus rengen': [0, 12, 0]}}
		rating = {'mg': {'battery_671': 18}}
		pv = control.form_rengen_proportional_loadshapes(manual, {'mg': {'solar_671': 30}}, mgs)
		batt = control.form_storage_proportional_loadshapes(manual, rating, mgs)
		cols = ['P1(kW)', 'P2(kW)', 'P3(kW)']
		frame = pd.DataFrame({col: [0]*102 for col in cols})
		frame['Name'] = ['mongenerator-solar_671']*51 + ['mongenerator-battery_671']*51
		frame.to_csv('run.csv', index=False)
		*_, cycles, traces = control.extract_charting_data('run.csv', mgs, cols, 500, 3, {}, {},
			2017, manual, batt, rating, pv, self.logger)
		self.assertEqual(cycles, {'mongenerator-battery_671': 0.5})
		self.assertEqual(len(traces), 6)
		for device, expected in [('solar', [0, 12, 3]), ('battery', [6, -6, 6])]:
			net = np.sum([trace.y[24:27] for trace in traces if device in trace.name], axis=0)
			np.testing.assert_allclose(net, expected)
		pd.DataFrame({'V1(PU)': [1]*24 + [0]*3 + [1]*24, 'Name': 'monload-critical'}).to_csv('run_load.csv', index=False)
		*_, traces = control.extract_charting_data('run_load.csv', mgs, ['V1(PU)'], 500, 3, {}, {},
			2017, manual, batt, rating, pv, self.logger)
		np.testing.assert_allclose(traces[0].y[24:27], [1, 1, 0])
		self.assertIn('voltage unavailable', traces[0].legendgroup)
		self.assertNotIn('voltage_violation', traces[0].name)

	def test_balanced_existing_battery_schedule_is_not_deleted(self):
		Path('base.dss').write_text(
			'clear\nnew object=circuit.test basekv=4.16 phases=3 bus1=mg\n'
			'new object=storage.battery_mg_existing bus1=mg phases=3 kv=4.16 kwrated=10 kwhrated=50\n'
			'makebuslist\nset voltagebases=[4.16]\ncalcvoltagebases\n')
		Path('loads.csv').write_text('hour\n1\n2\n')
		Path('generation.csv').write_text('battery_mg_existing\n0.5\n-0.5\n')
		Path('production_factor_series.csv').write_text('pv_production_factor_series\n0\n')
		_make_full_dss(MappingProxyType({'gen_obs_existing':['battery_mg_existing']}), [], 'base.dss', 'result.dss')
		tree = {ob.get('object'):ob for ob in dssConvert.dssToTree('result.dss')}
		self.assertEqual(tree['storage.battery_mg_existing']['dispmode'], 'follow')
		self.assertEqual(tree['loadshape.battery_mg_existing_shape']['useactual'], 'no')

	def test_storage_replay_and_dispatch_respect_power_reserve_and_sign(self):
		mg = {'gen_bus':'a','loads':['critical'],'gen_obs_existing':['battery_b_existing']}
		tree = [
			{'object':'load.critical','yearly':'demand'},
			{'object':'loadshape.demand','mult':'[0,10,10,0]'},
			{'object':'generator.solar_a','bus1':'a.1','yearly':'solar'},
			{'object':'loadshape.solar','mult':'[0,0,0,20]'},
			{'object':'storage.battery_b_existing','bus1':'b.1','yearly':'batt','kwrated':'10','kwhrated':'20',
			 'kwhstored':'20','%reserve':'20','%effcharge':'100','%effdischarge':'100'},
			{'object':'loadshape.batt_old','mult':'[1,1,1,1]'},
			{'object':'loadshape.batt','mult':'[0.8,0,0,0]'},
		]
		result = control.compute_manual_balance(1,4,mg,tree,self.logger)
		out = control.apply_manual_balance_to_tree(result,tree,self.logger)
		np.testing.assert_allclose(control._parse_mult_field(out,'batt'), [.8,.8,0,-1])
		np.testing.assert_allclose(control._parse_mult_field(tree,'batt'), [.8,0,0,0])
		self.assertEqual(result['total_surplus'],[0,0,10])

	def test_land_units(self):
		land = control.estimate_generation_land_use({}, {'mg':{'leadgen':1000}}, {}, {'mg':{'bat':1000}})
		self.assertAlmostEqual(land['battery']['mg'], .3)
		self.assertAlmostEqual(land['natural_gas_generation']['mg'], .1164)

	def test_tank_footprints_are_acres_in_the_report(self):
		# One partially full 8,189 gal tank beats three 3,223 gal tanks.
		report = control.estimate_fuel_land_use({'mg': 7000}, {'mg': 20})
		self.assertAlmostEqual(report['diesel_storage']['mg'], 239 * 96 / 144 / 43560)
		self.assertAlmostEqual(report['natural_gas_storage']['mg'], 84 / 43560)

	def test_chart_preserves_real_overloads_and_reverse_flows(self):
		for unit, samples in [('kW', [-1900, 0, 3700]), ('percent', [0, 100, 120]), ('PU', [0, 1, 1.6])]:
			values, info = control.sanitize_series(samples, 'test', axis_hint=unit)
			self.assertEqual(values, samples)
			self.assertFalse(info['clipped'])
