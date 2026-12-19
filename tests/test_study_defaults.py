"""Site-budget and new-project regression tests."""
import calendar
import datetime
import unittest
from unittest.mock import patch

import microgridup_gui as gui
from microgridup_validation import site_fuel_share


class ProjectDefaultsTests(unittest.TestCase):
	def test_site_settings_are_separate_from_lehigh(self):
		with patch.object(gui, 'render_template', return_value='ok') as render:
			self.assertEqual(gui.app.test_client().get('/new').status_code, 200)
		form = render.call_args.kwargs['in_data']
		self.assertEqual(form['MODEL_DIR'], '')
		self.assertEqual(form['MICROGRIDS'], {})
		self.assertEqual(form['CRITICAL_LOADS'], [])
		self.assertEqual(len(form['TEST_CRITICAL_LOADS']), 8)
		self.assertEqual(form['SITE_FUEL_GAL'], 12000)
		settings = form['REOPT_INPUTS']
		last_year = datetime.date.today().year - 1
		self.assertEqual(settings['year'], last_year - int(calendar.isleap(last_year)))
		self.assertFalse(settings['solarCanExport'])
		self.assertTrue(settings['solarCanCurtail'])
		for key in ('solarItcPercent', 'windItcPercent', 'batteryItcPercent'):
			self.assertEqual(settings[key], 0)
		self.assertEqual(settings['dieselFuelCostGal'], 3)

	def share(self, total, *limits):
		islands = {str(i): {'parameter_overrides': {'reopt_inputs': {} if tank is None else {'fuelAvailable': tank}}}
			for i, tank in enumerate(limits)}
		return site_fuel_share({'SITE_FUEL_GAL': total, 'MICROGRIDS': islands})

	def test_reserve_explicit_tanks_even_when_zero(self):
		self.assertEqual(self.share(12000, None), 12000)
		self.assertEqual(self.share(12000, None, None, None, None), 3000)
		self.assertEqual(self.share(12000, 1000, None, 0, None), 5500)
		self.assertEqual(self.share(12000, 5000, 5000), 0)
		self.assertEqual(self.share(0, None), 0)
		self.assertEqual(self.share(.3, .1, .2, None), 0)

	def test_out_of_budget_or_invalid_limits_fail(self):
		for limit in (-1, True, 'bad', float('nan'), float('inf')):
			with self.assertRaises(ValueError):
				self.share(12000, limit, None)
			with self.assertRaises(ValueError):
				self.share(limit, None)
		with self.assertRaisesRegex(ValueError, 'above the site limit'):
			self.share(12000, 4001, 8000, None)
