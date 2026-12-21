"""A project is deleted only by a POST that a page of the app sends, never by a GET or by a request from another site."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


class ProjectDeleteTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / 'projects' / 'east'
		self.project.mkdir(parents=True)
		(self.project / 'allInputData.json').write_text('{}')
		# - The folder of a failed rerun, which goes with the project
		self.attempt = gui._pending(self.project)
		self.attempt.mkdir(parents=True)
		for change in (patch.object(mgu, 'MGU_DIR', str(self.root)), patch.object(mgu, 'PROJ_DIR', str(self.project.parent))):
			change.start()
			self.addCleanup(change.stop)
		self.client = gui.app.test_client()

	def test_a_get_or_a_request_of_another_site_deletes_nothing(self):
		# - What an <img src="http://localhost:5000/delete/east"> or a form of another site sends
		response = self.client.get('/delete/east', headers={'Origin': 'https://example.org', 'Sec-Fetch-Site': 'cross-site'})
		self.assertEqual(response.status_code, 405)
		# - The last one is a current browser on another site, which cannot change its Sec-Fetch-Site, whatever Origin it is given
		for headers in ({'Origin': 'https://example.org'}, {'Origin': 'http://localhost.example.org'}, {'Origin': 'null'}, {},
				{'Origin': 'http://localhost', 'Sec-Fetch-Site': 'cross-site'}, {'Origin': 'http://localhost', 'Sec-Fetch-Site': 'same-site'}):
			with self.subTest(headers=headers):
				response = self.client.post('/delete/east', headers=headers)
				self.assertEqual(response.status_code, 403)
				self.assertEqual(response.get_json()['message'], 'The project "east" was not deleted. Delete it from the Home page of MicrogridUP.')
		self.assertTrue(self.project.is_dir())
		self.assertTrue(self.attempt.is_dir())

	def test_the_home_page_deletes_with_a_post(self):
		self.assertIn("fetch('/delete/' + encodeURIComponent(project), {method: 'POST'})", self.client.get('/').get_data(as_text=True))
		response = self.client.post('/delete/east', headers={'Origin': 'http://localhost'})
		self.assertEqual((response.status_code, response.location), (302, '/'))
		self.assertFalse(self.project.exists())
		self.assertFalse(self.attempt.exists())

	def test_a_page_of_the_app_deletes_behind_a_proxy_that_changes_the_host(self):
		# - The browser's Origin is the public address and the request's Host is the address the proxy forwards to
		response = self.client.post('/delete/east', headers={'Origin': 'https://microgridup.example.org', 'Sec-Fetch-Site': 'same-origin'})
		self.assertEqual((response.status_code, response.location), (302, '/'))
		self.assertFalse(self.project.exists())


if __name__ == '__main__':
	unittest.main()
