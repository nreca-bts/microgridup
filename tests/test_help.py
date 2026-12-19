"""Keep the bundled playbook's table of contents and links in sync."""
import re
import unittest

import microgridup_gui as gui


class HelpTests(unittest.TestCase):
	def test_guide_links(self):
		response = gui.app.test_client().get('/doc')
		self.assertEqual(response.status_code, 200)
		html = response.get_data(as_text=True)
		sidebar, article = html.split('<article ', 1)
		self.assertEqual(html.count('class="toc"'), 1)
		self.assertNotIn('Table of Contents', article)
		sections = re.findall(r'<h[2-4] id="([^"]+)"', article)
		self.assertIn('overview', sections)
		self.assertIn('overview_1', sections)
		self.assertIn('step-1-site-and-data', sections)
		self.assertEqual(re.findall(r'href="#([^"]+)"', sidebar.split('<details', 1)[1]), sections)
		ids = re.findall(r' id="([^"]+)"', html)
		self.assertEqual(len(ids), len(set(ids)))
		self.assertFalse(set(re.findall(r'href="#([^"]+)"', html)).difference(ids))
