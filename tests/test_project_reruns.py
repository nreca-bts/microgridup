"""Run, edit, and duplicate projects without compounding growth."""
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from flask import request
import pandas as pd

import microgridup as mgu
import microgridup_design as design
import microgridup_gui as gui


EXAMPLE = Path(__file__).resolve().parents[1] / 'data' / 'projects' / 'lehigh4mgs'


class RerunTests(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		self.root = Path(temp.name)
		# A name appearing in filenames used to corrupt the copy's paths.
		self.folder = self.root / 'load'
		self.folder.mkdir()
		os.chdir(self.folder)
		for name in ('PROJ_DIR', 'MGU_DIR'):
			change = patch.object(mgu, name, str(self.root))
			change.start()
			self.addCleanup(change.stop)
		(self.root / 'uploads').mkdir()
		self.client = gui.app.test_client()
		self.logger = logging.getLogger(__name__)
		self.data = json.loads((EXAMPLE / 'allInputData.json').read_text())
		self.data.update(MODEL_DIR='load', LOAD_CSV=str(self.folder / 'loads_original.csv'),
			LOAD_GROWTH_PERCENT=10, LOAD_GROWTH_SPECIFIC={},
			ADDITIONAL_LOADSHAPE_CSV=str(self.folder / 'additional_loadshape.csv'),
			ADDITIONAL_LOADSHAPE_METER='634a_data_center')
		Path('allInputData.json').write_text(json.dumps(self.data))
		Path('additional_loadshape.csv').write_text('5\n' * 8760)

	def test_relative_uploads_override_stale_project_files_before_growth(self):
		# Exercise real copying, validation and growth, stopping before hosting and REopt.
		uploads = self.root / 'uploads'
		os.chdir(uploads)
		files = {
			'circuit.dss': ('clear\nnew circuit.test basekv=12.47 bus1=src\nnew line.f bus1=src bus2=site\n'
				'new load.school bus1=site kw=100 kv=12.47\nmakebuslist\nsetbusxy bus=src x=-71 y=42\n'
				'setbusxy bus=site x=-71.01 y=42\nset voltagebases=[12.47]\ncalcvoltagebases\n'),
			'loads.csv': 'school\n' + '100\n' * 8760,
			'outages.csv': 'ComponentAff,Start,Finish,Duration_min,Meters Affected\nf,2024-01-01,2024-01-02,1440,school\n',
			'additional_loadshape.csv': '5\n' * 8760
		}
		island = dict(gen_bus='site', loads=['school'], switch='f', gen_obs_existing=[], parameter_overrides={'reopt_inputs': {}})
		data = dict(MODEL_DIR='load', BASE_DSS='circuit.dss', LOAD_CSV='loads.csv', OUTAGE_CSV='outages.csv',
			ADDITIONAL_LOADSHAPE_CSV='additional_loadshape.csv', ADDITIONAL_LOADSHAPE_METER='school',
			QSTS_STEPS=24, FAULTED_LINES=[], CRITICAL_LOADS=['school'], DESCRIPTION='', MICROGRIDS={'mg': island},
			singlePhaseRelayCost=0, threePhaseRelayCost=0, REOPT_INPUTS={'energyCost': .12, 'demandCost': 0},
			LOAD_GROWTH_PERCENT=10, LOAD_GROWTH_SPECIFIC={})
		self.addCleanup(logging.getLogger().setLevel, logging.getLogger().level)
		settings = dict(city='Chicago', year=2017, buildings=[
			dict(name='school', kind='PrimarySchool', unit='peak', size=100)])
		data['BUILDING_ESTIMATES'] = settings
		for mode in ('fresh', 'replacement', 'reuse'):
			with self.subTest(mode=mode):
				for name, content in files.items():
					if mode == 'fresh':
						Path(name).write_text(content)
					elif mode == 'replacement':
						(self.folder / name).write_text('stale')
					else:
						Path(name).unlink()
				if mode == 'replacement':
					Path('loads.csv').write_text('school\n' + '200\n' * 8760)
				with patch.object(mgu.microgridup_hosting_cap, 'run_hosting_capacity', side_effect=SystemExit('validated')):
					with self.assertRaisesRegex(SystemExit, 'validated'):
						mgu.main(data)
				saved = json.loads((self.folder / 'allInputData.json').read_text())
				self.assertEqual(saved.get('BUILDING_ESTIMATES'), data.get('BUILDING_ESTIMATES'))
				data.pop('BUILDING_ESTIMATES', None)
				self.assertEqual(Path.cwd(), uploads)
				self.assertEqual(data['LOAD_CSV'], 'loads.csv')
				for name in ('circuit.dss', 'outages.csv', 'additional_loadshape.csv'):
					self.assertEqual((self.folder / name).read_text(), files[name])
				expected = 100 if mode == 'fresh' else 200
				self.assertEqual(pd.read_csv(self.folder / 'loads_original.csv').iloc[0, 0], expected)
				self.assertAlmostEqual(pd.read_csv(self.folder / 'loads.csv').iloc[0, 0], expected * 1.1 + 5)

	def test_upload_reuse_and_replacement(self):
		source = self.root / 'upload.csv'
		source.write_text('634a_data_center\n' + '100\n' * 8760)
		for path in (source, self.folder / 'loads_original.csv', self.folder / 'loads.csv'):
			mgu._prepare_load_files(str(path), str(self.folder), self.logger)
			design.apply_load_growth(self.data, self.logger)
			self.assertAlmostEqual(pd.read_csv('loads.csv').iloc[0, 0], 115)
			self.assertEqual(Path('loads_original.csv').read_bytes(), source.read_bytes())
		source.write_text('634a_data_center\n' + '200\n' * 8760)
		mgu._prepare_load_files(str(source), str(self.folder), self.logger)
		design.apply_load_growth(self.data, self.logger)
		self.assertAlmostEqual(pd.read_csv('loads.csv').iloc[0, 0], 225)

	def test_legacy_edit_does_not_silently_apply_growth_twice(self):
		self.data.update(LOAD_CSV=str(self.folder / 'loads.csv'), ADDITIONAL_LOADSHAPE_CSV=None)
		Path('allInputData.json').write_text(json.dumps(self.data))
		with patch.object(gui, 'render_template', return_value='ok') as render:
			self.assertEqual(self.client.get('/edit/load').status_code, 200)
			form = render.call_args.kwargs['in_data']
		self.assertTrue(form['legacy_adjusted_loads'])
		self.assertEqual(form['LOAD_GROWTH_PERCENT'], 0)
		self.assertEqual(form['LOAD_GROWTH_SPECIFIC'], {})
		self.assertEqual(json.loads(Path('allInputData.json').read_text())['LOAD_GROWTH_PERCENT'], 10)

	def test_additional_profile_defaults_to_reuse_only_with_original_readings(self):
		for original, growth in ((False, 0), (False, 10), (True, 0), (True, 10)):
			with self.subTest(original=original, growth=growth):
				Path('loads_original.csv').unlink(missing_ok=True)
				source = self.folder / ('loads_original.csv' if original else 'loads.csv')
				expected = 100 + growth + 5
				source.write_text('634a_data_center\n' + f'{100 if original else expected}\n' * 8760)
				self.data.update(LOAD_CSV=str(source), LOAD_GROWTH_PERCENT=growth)
				Path('allInputData.json').write_text(json.dumps(self.data))
				with patch.object(gui, 'render_template', wraps=gui.render_template) as render:
					page = self.client.get('/edit/load').get_data(as_text=True)
				form = render.call_args.kwargs['in_data']
				checkbox = re.search(r'<input[^>]+name="ADDITIONAL_LOADSHAPE_NAME"[^>]*>', page)
				self.assertIsNotNone(checkbox)
				checked = 'checked' in checkbox.group()
				post = {'ADDITIONAL_LOADSHAPE_NAME': 'additional_loadshape.csv'} if checked else {}
				with gui.app.test_request_context('/run', method='POST', data=post):
					profile = gui._additional_profile(str(self.folder), 'load', request)
				mgu._prepare_load_files(str(source), str(self.folder), self.logger)
				design.apply_load_growth(dict(form, ADDITIONAL_LOADSHAPE_CSV=profile), self.logger)
				self.assertAlmostEqual(pd.read_csv('loads.csv').iloc[0, 0], expected)
				self.assertEqual(checked, original)
				self.assertEqual(json.loads(Path('allInputData.json').read_text()), self.data)

	def test_optional_profile_reuse_clear_and_replace(self):
		def profile(data):
			with gui.app.test_request_context('/run', method='POST', data=data):
				return gui._additional_profile(str(self.folder), 'load', request)
		self.assertIsNone(profile({}))
		reuse = {'ADDITIONAL_LOADSHAPE_NAME': 'additional_loadshape.csv'}
		self.assertEqual(profile(reuse), self.data['ADDITIONAL_LOADSHAPE_CSV'])
		upload = (BytesIO(b'3\n'), 'new.csv')
		self.assertEqual(Path(profile({**reuse, 'ADDITIONAL_LOADSHAPE': upload})).read_bytes(), b'3\n')
		Path('additional_loadshape.csv').unlink()
		with self.assertRaisesRegex(ValueError, 'missing'):
			profile(reuse)

	def test_duplicate_has_independent_inputs(self):
		Path('loads_original.csv').write_text('meter\n100\n')
		for name in ('output_final.html', 'view_inputs.html'):
			Path(name).write_text('<html></html>')
		response = self.client.post('/duplicate', json={'project': 'load', 'new_name': 'copy'})
		self.assertEqual(response.status_code, 200)
		target = self.root / 'copy'
		new = json.loads((target / 'allInputData.json').read_text())
		for key in ('BASE_DSS', 'LOAD_CSV', 'OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV'):
			self.assertEqual(Path(new[key]), target / Path(self.data[key]).name)
		self.assertEqual((target / 'loads_original.csv').read_text(), 'meter\n100\n')
