"""The no-outage economic comparison covers the entire base circuit."""
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import microgridup
import microgridup_design as design
from tests.test_reopt_cache import write_solved_profiles


class EconomicAssetTests(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(temp.name)
		example = Path(microgridup.PROJ_DIR, 'lehigh4mgs')
		for filename in ('circuit.dss', 'loads.csv'):
			shutil.copy(example / filename, filename)
		data = json.loads((example / 'allInputData.json').read_text())
		# Leave only the first two islands, with no equipment assigned to the second.
		data['MICROGRIDS'] = {k: data['MICROGRIDS'][k] for k in ('mg0', 'mg1')}
		data['MICROGRIDS']['mg1']['gen_obs_existing'] = []
		self.data = microgridup.get_immutable_dict(data)
		self.logger = logging.getLogger(__name__)
		for mock in (patch.object(design, '_maybe_inject_wind_speed_fallback'),
				patch.object(design, '_microgrid_design_output'),
				patch.object(design.__neoMetaModel__, 'runForeground', side_effect=write_solved_profiles)):
			mock.start()
			self.addCleanup(mock.stop)

	def economic(self):
		design.create_economic_microgrid(self.data, self.logger, False)
		return json.loads(Path('reopt_mgEconomic/allInputData.json').read_text())

	def test_site_includes_unassigned_equipment_but_pooled_islands_do_not(self):
		self.assertTrue(design.create_central_microgrid(self.data, self.logger, False))
		central = json.loads(Path('reopt_mgCentral/allInputData.json').read_text())
		economic = self.economic()
		keys = ('solarExisting', 'genExisting', 'batteryKwExisting', 'batteryKwhExisting')
		self.assertEqual([central[k] for k in keys], [440, 0, 79, 307])
		self.assertEqual([economic[k] for k in keys], [1240, 81, 99, 407])
		self.assertEqual(economic['outageDuration'], 0)

	def test_unassigned_equipment_edits_invalidate_the_economic_cache(self):
		with open('circuit.dss', 'a') as file:
			file.write('\nnew generator.wind_spare_existing kw=50 enabled=no\n'
				'disable generator.solar_675_existing\n')
		first = self.economic()
		self.assertEqual(first['solarExisting'], 440)
		self.assertEqual(first['windExisting'], 0)
		with open('circuit.dss', 'a') as file:
			file.write('enable generator.solar_675_existing\n'
				'edit generator.solar_675_existing kw=600\n'
				'edit generator.solar_675_existing pf=1\n'
				'enable generator.wind_spare_existing\n')
		second = self.economic()
		self.assertEqual(second['solarExisting'], 1040)
		self.assertEqual(second['windExisting'], 50)
