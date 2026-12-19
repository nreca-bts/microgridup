"""Seeded checks on small in-memory cases. No solver, file or network access."""
import logging
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import microgridup_control as control
import microgridup_resilience as replay
import microgridup_validation as validation


class SmallScenarioTests(unittest.TestCase):
	def test_replay_matches_minute_by_minute_service_loss(self):
		rng = np.random.default_rng(741)
		origin = pd.Timestamp('2020-12-31 23:45')
		profile = [0.25] * 8760  # Fifteen minutes per uninterrupted island outage.
		data = {'MICROGRIDS': {'mg': {}}}
		for case in range(6):
			# The first two outages touch. Add overlaps, gaps and duplicate reports.
			faults = [(0, 0, 15), (1, 15, 21)]
			for start in rng.integers(20, 60, size=7):
				faults.append((rng.integers(2), start, start + rng.integers(1, 12)))
			faults.append(faults[-1])
			rng.shuffle(faults)
			with self.subTest(case=case, faults=faults):
				unserved = np.zeros((2, 72), dtype=bool)
				for meter, start, end in faults:
					unserved[meter, start:end] = True
				remaining = 15
				for minute, interrupted in enumerate(unserved.any(axis=0)):
					if not interrupted:
						remaining = 15
					elif remaining:
						unserved[:, minute] = False
						remaining -= 1

				events = pd.DataFrame(faults, columns=['Meter', 'Start', 'Finish'])
				events['Duration_min'] = events['Finish'] - events['Start']
				for column in ('Start', 'Finish'):
					events[column] = origin + pd.to_timedelta(events[column], unit='min')
				events['Microgrid'], events['Component'] = 'mg', 'upstream'
				with patch.object(replay, '_critical_survival_profile', return_value=(profile, False)):
					residual, _, _ = replay._replay_critical(events, {'mg': set()}, data)
				losses = replay._interruptions(residual)
				totals = losses['Duration_min'].groupby(events['Meter']).sum().reindex([0, 1], fill_value=0)
				np.testing.assert_array_equal(totals, unserved.sum(axis=1))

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

	def test_island_boundary_is_independent_of_branch_orientation_and_order(self):
		rng = np.random.default_rng(763)
		mg = {'mg': {'switch': 'isolate', 'gen_bus': 'site'}}
		for case in range(8):
			rows = []
			expected = set()
			for name, a, b in [('trunk', 'source', 'grid'), ('isolate', 'grid', 'site'),
					('primary', 'site', 'clinic'), ('secondary', 'clinic', 'ward')]:
				kind = rng.choice(['line', 'transformer'])
				if rng.integers(2):
					a, b = b, a
				rows.append({'object': kind, 'name': name, 'from': a, 'to': b})
				if name in ('primary', 'secondary'):
					expected.update([name, (kind, name)])
			# An open tie and a load named after the grid bus cannot bridge the cut.
			rows.append({'object': 'line', 'name': 'tie', 'from': 'ward', 'to': 'grid', 'enabled': 'no'})
			rows.append({'object': 'load', 'name': 'grid', 'parent': 'clinic'})
			rng.shuffle(rows)
			with self.subTest(case=case, circuit=rows):
				omd = dict(enumerate(rows))
				branches = validation._outage_branches(omd)
				self.assertEqual(replay._internal_components(omd, mg, branches), {'mg': expected})
