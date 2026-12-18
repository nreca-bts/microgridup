"""The land use table keeps solar and wind apart."""
import unittest

import microgridup_control as control


class LandUseTests(unittest.TestCase):
	def test_wind_land_goes_to_the_wind_row(self):
		# One MW of solar takes 8.1 acres and half a MW of wind 30 acres, each in its own row of its own microgrid.
		land = control.estimate_generation_land_use({}, {}, {'mg0': {'solar_634': 1000, 'wind_634': 500}, 'mg1': {'wind_675': 1000}}, {})
		self.assertAlmostEqual(land['solar']['mg0'], 8.1)
		self.assertAlmostEqual(land['wind']['mg0'], 30)
		self.assertAlmostEqual(land['solar']['mg1'], 0)
		self.assertAlmostEqual(land['wind']['mg1'], 60)

	def test_unknown_renewable_kind_is_refused(self):
		# A renewable name that is neither solar nor wind stops the estimate.
		with self.assertRaises(ValueError):
			control.estimate_generation_land_use({}, {}, {'mg0': {'hydro_634': 100}}, {})


if __name__ == '__main__':
	unittest.main()
