"""Keep the circuit visible when the online map libraries or imagery are unavailable."""
import csv
import io
import json
import logging
import math
from pathlib import Path
import re

from jinja2 import Template

from microgridup_assets import _publish


def _drawing(features, switches=None):
	# Use OMF's projected coordinates, including any inferred or offset nodes.
	# The editor and the fallback must show the same topology and assignments.
	coloring = features[0]['properties']['attachments']['coloringFiles']['microgridColoring.csv']['csv']
	rows = list(csv.DictReader(io.StringIO(coloring)))
	outside = 'Outside microgrids' if any(row['mg_color'] == 'Outside microgrids' for row in rows) else '0'
	palette = ['#11664a', '#1669a7', '#ad4f09', '#8b4999', '#9b314c', '#047884', '#735800']
	colors = {key: palette[i % len(palette)] for i, key in enumerate(sorted({r['mg_color'] for r in rows} - {outside}))}
	colors[outside] = '#74818a'
	groups = {key: [] for key in colors}
	assigned = {r['bus'].casefold(): (r['mg_color'], r['crit_color'] == '1') for r in rows}
	# OMF's coloring CSV omits lines. Use the selected switches themselves,
	# including transformers and lines drawn toward the substation.
	boundaries = {name.casefold(): group for group, name in (switches or {}).items() if name}
	markers = {}
	points, edges, buses = [], [], {}
	for feature in features:
		props = feature['properties'].get('treeProps', {})
		name = props.get('name', '')
		kind = props.get('object')
		geometry = feature['geometry']
		coords = geometry['coordinates']
		if geometry['type'] == 'LineString':
			endpoint = assigned.get(props.get('to', '').casefold(), (outside, False))
			group = boundaries.get(name.casefold())
			if group is not None:
				markers[group] = dict(id=len(markers), xy=[(a+b)/2 for a, b in zip(coords[0], coords[-1])])
			else:
				group = assigned.get(name.casefold(), endpoint)[0]
			edges.append((coords[0], coords[-1], name, colors[group], False))
		elif kind and kind != 'circuit' and geometry['type'] == 'Point' and all(v is not None for v in coords):
			group, critical = assigned.get(name.casefold(), (outside, False))
			point = dict(xy=coords, name=name, kind=kind, parent=props.get('parent'), group=group, critical=critical, color=colors[group])
			points.append(point)
			if kind == 'bus':
				buses[name.casefold()] = coords
			elif kind == 'load':
				groups[group].append(point)
	if not points:
		return None
	for i, point in enumerate(points):
		point['id'] = i
		parent = buses.get((point['parent'] or '').casefold())
		if parent:
			edges.append((parent, point['xy'], point['name'], point['color'], True))
	x, y = zip(*(point['xy'] for point in points))
	cx, cy = (max(x) + min(x)) / 2, (max(y) + min(y)) / 2
	lon_scale = math.cos(math.radians(cy))
	scale = min(840 / max((max(x)-min(x))*lon_scale, 1e-10), 540 / max(max(y)-min(y), 1e-10))

	def project(xy):
		return round(450 + (xy[0]-cx)*lon_scale*scale, 1), round(300 - (xy[1]-cy)*scale, 1)

	for point in points:
		point['x'], point['y'] = project(point['xy'])
	for marker in markers.values():
		marker['x'], marker['y'] = project(marker['xy'])
	lines = [(*project(a), *project(b), name, color, child) for a, b, name, color, child in edges]
	return dict(points=points, lines=lines, colors=colors, groups=groups, outside=outside, switches=switches, markers=markers)


def _with_schematic(html, switches=None):
	# Defer the editor as a unit. Its scripts refer to Leaflet during class
	# definition, before any load handler could react to a missing dependency.
	if 'id="circuit-schematic"' in html:
		return html
	head, end, body = html.partition('</head>')
	data, _, editor = body.partition('</script>')
	scripts, close, tail = editor.rpartition('</body>')
	_, marker, raw = data.partition('const gFeatureCollection = ')
	if not (marker and end and close and '<main>' in data and '<script>' in scripts):
		return html
	features = json.JSONDecoder().raw_decode(raw)[0]['features']
	drawing = _drawing(features, switches)
	if drawing is None:
		return html
	external = re.compile(r'<script\b[^>]*\bsrc=[^>]*>.*?</script>|<link\b[^>]*rel="stylesheet"[^>]*>', re.S)
	assets = ''.join(external.findall(head))
	template = Path(__file__).with_name('templates') / 'map_schematic.html'
	schematic = Template(template.read_text(encoding='utf-8'), autoescape=True).render(**drawing)
	return (external.sub('', head) + end + data + '</script>'
		+ '<template id="map-assets">' + assets + '</template>'
		+ '<template id="map-editor">' + scripts + '</template>' + schematic + close + tail)


def add_schematic(directory, *, switches=None):
	"""Add the local map to a new preview, completed report or refreshed copy."""
	page = Path(directory, 'geoJson_offline.html')
	if not page.is_file():
		return
	try:
		html = page.read_text(encoding='utf-8')
		portable = _with_schematic(html, switches)
		if portable != html:
			# On refresh the staged pages can be hard links to the original study.
			_publish(page, portable.encode('utf-8'))
	except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError, csv.Error, OSError):
		# A change to OMF's map schema must not lose a completed solve.
		logging.getLogger(__name__).warning('Could not embed a local schematic in %s', page, exc_info=True)
