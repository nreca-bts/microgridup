"""Offline project links and standalone exports share no global path or network."""
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup_assets as assets


class PlotlyAssetsTests(unittest.TestCase):
	def setUp(self):
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		self.root = Path.cwd()
		self.nested = self.root / 'reopt_mg0'
		self.nested.mkdir()
		self.runtime = b'/**\n* plotly.js v2.0.0\n* License\n*/ var Plotly={};'

	def test_standalone_and_project_exports(self):
		self.assertIs(assets.project_plotlyjs('chart.html'), True)
		Path('allInputData.json').write_text('{}')
		with patch.object(assets, '_installed_runtime', return_value=self.runtime):
			name = assets.project_plotlyjs('overview.html')
			self.assertEqual(Path(name).read_bytes(), self.runtime)
			self.assertEqual(assets.project_plotlyjs(self.nested / 'result.html'), '../' + name)
			self.assertIs(assets.project_plotlyjs(self.root.parent / 'standalone.html'), True)
			Path(name).write_bytes(b'x' * len(self.runtime))
			assets.project_plotlyjs('overview.html')
			self.assertEqual(Path(name).read_bytes(), self.runtime)

	def test_legacy_documents_keep_original_javascript_and_charts(self):
		one = b'<script type="text/javascript">' + self.runtime + b'</script>'
		two = one.replace(b'v2.0', b'v2.1')
		plot = b'<script>Plotly.newPlot("chart", []);</script>'
		(self.root / 'overview.html').write_bytes(one + plot + one + plot)
		(self.nested / 'detail.html').write_bytes(two + plot)
		assets.compact(self.root)
		self.assertEqual(len(list(self.root.glob('*.min.js'))), 2)
		for page, version, count in [('overview.html', 'v2.0', 2), ('reopt_mg0/detail.html', 'v2.1', 1)]:
			text = Path(page).read_text()
			link, = re.findall(r'src="([^"]+)"', text)
			self.assertIn(version, (Path(page).parent / link).read_text())
			self.assertEqual(text.count(plot.decode()), count)
			assets.compact(self.root)
			self.assertEqual(text, Path(page).read_text())

	def test_bundled_projects_have_local_runtimes(self):
		for name in ('lehigh1mg', 'lehigh4mgs'):
			folder = Path(__file__).resolve().parents[1] / 'data/projects' / name
			for page in ('overview.html', 'reopt_mg0/cleanMicrogridDesign.html', 'timeseries_load.csv.plot.html'):
				html = (folder / page).read_text()
				self.assertNotIn('* plotly.js v', html)
				url, = re.findall(r'src="([^"]*plotly-[a-f0-9]+\.min\.js)"', html)
				self.assertTrue(((folder / page).parent / url).is_file())
