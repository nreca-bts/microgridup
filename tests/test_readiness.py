"""Check the live image readiness contract without a host, a project or a solver."""
import unittest
from unittest.mock import patch

from flask import request
from werkzeug.security import generate_password_hash

import microgridup_gui as gui
from microgridup_readiness import check_image


class ImageReadinessTests(unittest.TestCase):
	def setUp(self):
		check_image.cache_clear()
		self.addCleanup(check_image.cache_clear)
		self.client = gui.app.test_client()

	def test_authenticated_gets_only_and_cache_success(self):
		seen = []
		dispatch = gui.app.dispatch_request

		def record():
			if request.path != '/healthcheck':
				seen.append((request.method, request.path, request.authorization))
			return dispatch()

		with patch.dict(gui.users, {'operator': generate_password_hash('test')}), \
				patch.object(gui.app, 'dispatch_request', side_effect=record):
			self.assertEqual(self.client.get('/healthcheck').status_code, 401)
			self.assertFalse(seen)
			response = self.client.get('/healthcheck', auth=('operator', 'test'))
			self.assertEqual(response.status_code, 200)
			self.assertEqual(response.json, dict(status='running', **gui.build_info()))
			paths = {path for _, path, _ in seen}
			self.assertTrue({'/new', '/doc', '/test-files/lehigh_load.csv', '/test-files/lehigh_base_phased.dss',
				'/static/js/components/projectForm.js'}.issubset(paths))
			self.assertTrue(all(path in ('/new', '/doc') or path.startswith(('/static/', '/test-files/'))
				for path in paths))
			self.assertTrue(all(method == 'GET' and auth is None for method, _, auth in seen))
			seen.clear()
			self.assertEqual(self.client.get('/healthcheck', auth=('operator', 'test')).status_code, 200)
			self.assertFalse(seen)

	def test_failed_probe_is_private_and_retried(self):
		def broken():
			raise ValueError('private deployment details')

		with patch.dict(gui.app.view_functions, new_gui=broken):
			response = self.client.get('/healthcheck')
			self.assertEqual(response.status_code, 503)
			self.assertEqual(response.json, dict(status='unavailable', failed_check='/new', **gui.build_info()))
		self.assertEqual(self.client.get('/healthcheck').status_code, 200)

	def test_stale_import_map_and_incomplete_sample_fail_readiness(self):
		path = '/static/js/components/projectForm.js'
		with patch.dict(gui.app.jinja_env.globals['editor_imports'], {path: path + '?v=stale'}):
			response = self.client.get('/healthcheck')
			self.assertEqual(response.status_code, 503)
			self.assertEqual(response.json['failed_check'], path)
		with patch.dict(gui.app.view_functions, test_file=lambda filename: 'hour,meter\n1,100\n'):
			response = self.client.get('/healthcheck')
			self.assertEqual(response.status_code, 503)
			self.assertEqual(response.json['failed_check'], '/test-files/lehigh_load.csv')
