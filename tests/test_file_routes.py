"""The routes that serve files by a name from the request serve only files of the projects folder, and the files of a project only from its folder."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup as mgu
import microgridup_gui as gui


class FileRouteTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		projects = self.root / 'data' / 'projects'
		(projects / 'west' / 'reopt_mg0').mkdir(parents=True)
		(projects / 'west' / 'output_final.html').write_text('<p>west report</p>')
		(projects / 'west' / 'loads.csv').write_text('school\n100\n')
		(projects / 'west' / 'reopt_mg0' / 'results.json').write_text('{"mg0": 1}')
		# - A file directly in the projects folder, which belongs to no project
		(projects / 'notes.txt').write_text('not of a project')
		# - The users file with plain passwords, as microgridup_gui.py reads it at MGU_DIR/data/static/users.json, and a file of MGU_DIR
		(self.root / 'data' / 'static').mkdir()
		(self.root / 'data' / 'static' / 'users.json').write_text(json.dumps({'alice': 'secret-password'}))
		(self.root / 'microgridup_gui.py').write_text('secret source')
		# - The data blueprint serves its static folder below its root path, which is here the temporary MGU_DIR
		for change in (patch.object(mgu, 'MGU_DIR', str(self.root)), patch.object(mgu, 'PROJ_DIR', str(projects)),
				patch.object(gui.data_dir_blueprint, 'root_path', str(self.root))):
			change.start()
			self.addCleanup(change.stop)
		self.client = gui.app.test_client()

	def get(self, path):
		response = self.client.get(path)
		self.addCleanup(response.close)
		return response

	def test_no_route_serves_the_users_file(self):
		for path, status in (('/data/static/users.json', 404), ('/data/projects/../static/users.json', 404), ('/rfile/../static/users.json', 400),
				('/rfile/%2e%2e/static/users.json', 400)):
			with self.subTest(path=path):
				response = self.get(path)
				self.assertEqual(response.status_code, status)
				self.assertNotIn('secret-password', response.get_data(as_text=True))

	def test_the_project_file_routes_serve_only_files_of_the_project(self):
		# - The report, the files it links and the meters that the edit page loads are served
		for path, text in (('/data/projects/west/output_final.html', 'west report'), ('/rfile/west/loads.csv', 'school'),
				('/rfile/west/reopt_mg0/results.json', '"mg0"')):
			with self.subTest(path=path):
				response = self.get(path)
				self.assertEqual(response.status_code, 200)
				self.assertIn(text, response.get_data(as_text=True))
		for path, status in (('/rfile/%2e%2e/%2e%2e/microgridup_gui.py', 400), ('/rfile/west/%2e%2e/notes.txt', 404), ('/rfile/west/../notes.txt', 404)):
			with self.subTest(path=path):
				response = self.get(path)
				self.assertEqual(response.status_code, status)
				self.assertNotIn('secret source', response.get_data(as_text=True))
				self.assertNotIn('not of a project', response.get_data(as_text=True))
		response = self.get('/rfile/%2e%2e/static/users.json')
		self.assertEqual(response.get_json()['message'], 'Invalid project name "..". A project name has only lowercase letters, digits and hyphens.')


if __name__ == '__main__':
	unittest.main()
