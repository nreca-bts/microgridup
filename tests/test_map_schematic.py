"""Check the saved map fallback without solving a study or downloading map assets."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from microgridup_map import _with_schematic, add_schematic


class SchematicTests(unittest.TestCase):
	def test_saved_study_keeps_editor_and_previews_without_parser_blocking_scripts(self):
		source = Path(__file__).resolve().parents[1] / 'data/projects/lehigh4mgs/circuit_map/geoJson_offline.html'
		with TemporaryDirectory() as directory:
			# Report refresh stages a hard link. Never edit the original in place.
			original = Path(directory, 'original.html')
			content = source.read_bytes()
			original.write_bytes(content)
			page = Path(directory, source.name)
			os.link(original, page)
			add_schematic(directory)
			self.assertTrue(original.read_bytes() == content)
			html = page.read_text()
			head, rest = html.split('<template id="map-assets">')
			self.assertNotIn('<script src=', head)
			self.assertNotIn('<link rel="stylesheet"', head)
			self.assertIn('const gFeatureCollection = ', head)
			self.assertIn('leaflet.js', rest)
			self.assertIn('function setupMap(', rest)
			drawing = html.split('id="circuit-schematic"')[1]
			self.assertIn('<line ', drawing)
			self.assertIn('<circle ', drawing)
			for group in ('mg0', 'mg1', 'mg2', 'mg3'):
				self.assertIn(f'>{group}</div>', drawing)
			self.assertIn('◎ 634a_data_center</button>', drawing)
			add_schematic(directory)
			self.assertTrue(page.read_text() == html)

	def test_meter_names_are_text_and_unassigned_loads_keep_a_distinct_group(self):
		coloring = 'bus,mg_color,crit_color\n"clinic, <a>",0,1\nradio,Outside microgrids,0\n'
		features = [{
			'geometry': {'type': 'Point', 'coordinates': [None, None]},
			'properties': {'attachments': {'coloringFiles': {'microgridColoring.csv': {'csv': coloring}}}}
		}]
		for name in ('Clinic, <a>', 'radio'):
			features.append({
				'geometry': {'type': 'Point', 'coordinates': [0, 0]},
				'properties': {'treeProps': {'object': 'load', 'name': name}}
			})
		html = ('<html><head></head><body><main></main><script>const gFeatureCollection = ' +
			json.dumps({'features': features}) + ';</script><script>main()</script></body></html>')
		drawing = _with_schematic(html).split('id="circuit-schematic"')[1]
		self.assertIn('>0</div>', drawing)
		self.assertIn('◎ Clinic, &lt;a&gt;</button>', drawing)
		self.assertIn('>Outside microgrids</div>', drawing)
		self.assertIn('>radio</button>', drawing)

	def test_unrecognized_map_is_left_alone(self):
		page = '<html><head></head><body>Another map format</body></html>'
		self.assertEqual(_with_schematic(page), page)
