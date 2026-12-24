"""Seeded checks on small in-memory cases. No solver, file or network access."""
import logging
import unittest

import numpy as np

import microgridup_control as control


class SmallScenarioTests(unittest.TestCase):
	def test_short_profiles_conserve_energy_and_respect_each_inverter(self):
		rng = np.random.default_rng(752)
		mg = {'gen_bus': 'site', 'loads': ['clinic']}
		for hours in (1, 5, 12):
			for count in (0, 1, 2):
				demand = rng.integers(0, 10, size=hours)
				solar = rng.integers(0, 12, size=hours)
				tree = [
					{'object': 'load.clinic', 'yearly': 'demand'},
					{'object': 'loadshape.demand', 'mult': demand.tolist()},
					{'object': 'generator.solar_a', 'bus1': 'site.2', 'yearly': 'sun'},
					{'object': 'loadshape.sun', 'mult': solar.tolist()},
					{'object': 'generator.solar_spare', 'bus1': 'site', 'yearly': 'sun', 'enabled': 'no'}]
				for k in range(count):
					tree.extend([
						{'object': f'storage.battery_{k}', 'bus1': 'site', 'yearly': f'store{k}',
							'kwrated': k + 1, 'kwhrated': 8, '%stored': 50, '%reserve': 25,
							'%effcharge': 100, '%effdischarge': 100},
						{'object': f'loadshape.store{k}', 'mult': [0] * hours}])
				with self.subTest(hours=hours, count=count):
					result = control.compute_manual_balance(0, hours, mg, tree, logging.getLogger(__name__))
					gap = demand - solar
					for k in range(count):
						kw = np.array(result['storage_kw'][f'battery_{k}'])
						self.assertTrue((np.abs(kw) <= k + 1).all())
						energy = 4 - kw.cumsum()
						self.assertTrue(((energy >= 2) & (energy <= 8)).all())
						gap = gap - kw
					used = result['renewable_kw']['solar_a']
					np.testing.assert_allclose(used + np.array(result['total_surplus']), solar)
					np.testing.assert_allclose(result['total_surplus'], np.maximum(0, -gap))
					self.assertEqual(control._outage_balance_summary(result), (demand.max(), (gap > 0).sum()))
