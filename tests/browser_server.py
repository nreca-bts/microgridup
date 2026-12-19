"""Isolated Flask GUI for the browser smoke. No optimization or live project writes."""
import json
import logging
import multiprocessing
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time

from jinja2 import Environment, FileSystemLoader
from werkzeug.serving import make_server

import microgridup as mgu
import microgridup_gui as gui
import microgridup_study as study

ROOT = Path(__file__).resolve().parents[1]


def _saved_report(projects):
	"""Render the current results templates with the saved single-island run."""
	sample = ROOT / 'data/projects/lehigh1mg'
	project = projects / sample.name
	project.mkdir()
	for filename in ('allInputData.json', 'circuit.dss', 'loads.csv', 'loads_original.csv', 'outages.csv'):
		shutil.copyfile(sample / filename, project / filename)
	inputs = json.loads((project / 'allInputData.json').read_text())
	templates = Environment(loader=FileSystemLoader(ROOT / 'templates'))
	for pattern in ('mg_add_cost_*.csv', 'ultimate_rep_*.csv', 'reopt_mg0/*.json', 'reopt_mg0/*.csv',
			'reopt_mg0/cleanMicrogridDesign.html',
			'timeseries_*.csv.plot.html', 'hosting_capacity/traditionalGraph*.html', 'plotly-*.min.js'):
		for source in sample.glob(pattern):
			target = project / source.relative_to(sample)
			target.parent.mkdir(exist_ok=True)
			shutil.copyfile(source, target)
	os.chdir(project)
	stats, upgrades = mgu._project_summary(sorted(inputs['MICROGRIDS']))
	overview = templates.get_template('template_overview.html').render(
		inputs=inputs, summary=stats, add_cost_rows=upgrades, chart_html=mgu.summary_charts(stats),
		warnings=study.warnings_by_priority(
			'Grid-connected load voltage outside limits.\n'
			'Before adding generation, the hosting capacity snapshot shows overloads.'))
	(project / 'overview.html').write_text(overview)
	report = templates.get_template('template_output.html').render(
		model_name=sample.name, mg_names_and_reopt_folders={'mg0': 'reopt_mg0'}, raw_files=['loads.csv'],
		timeseries_gen_csv_plot_html_show=True, timeseries_control_csv_plot_html_show=True)
	(project / 'output_final.html').write_text(report)


def _wait_for_cancel():
	# main() has validated the submitted files, written the inputs and applied
	# load growth. Stop at the first costly calculation, even if Cancel fails.
	time.sleep(25)
	raise RuntimeError('The browser did not cancel the run.')


def serve(root, ready=None):
	# The GUI launches child processes. Inherit the isolated paths and solver
	# replacement in those children, including on newer Python versions.
	multiprocessing.set_start_method('fork', force=True)
	mgu.microgridup_hosting_cap.run_hosting_capacity = _wait_for_cancel
	projects = root / 'data/projects'
	projects.mkdir(parents=True)
	_saved_report(projects)
	os.chdir(root)
	# Previews write to ./static/preview_partition_maps. Keep the app assets
	# available without putting a preview or an upload in the checkout.
	(root / 'static').mkdir()
	for path in (ROOT / 'static').iterdir():
		if path.name != 'preview_partition_maps':
			(root / 'static' / path.name).symlink_to(path)
	(root / 'templates').symlink_to(ROOT / 'templates')
	mgu.MGU_DIR, mgu.PROJ_DIR = str(root), str(projects)
	gui.app.static_folder = str(root / 'static')
	gui.data_dir_blueprint.static_folder = str(root / 'data')

	# OMF embeds the real partition data in the preview but pulls Leaflet
	# and tiles from a CDN. Allow the local schematic and block all remote assets.
	@gui.app.after_request
	def local_preview(response):
		if gui.request.path.endswith('/geoJson_offline.html'):
			response.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"
		return response

	logging.getLogger('werkzeug').setLevel(logging.WARNING)
	host = '0.0.0.0' if '--docker' in sys.argv else '127.0.0.1'
	port = 0 if ready else 5001
	with make_server(host, port, gui.app) as server:
		if ready:
			ready.send(server.server_port)
		server.serve_forever()


if __name__ == '__main__':
	# Docker publishes this port on loopback only.
	with TemporaryDirectory() as folder:
		serve(Path(folder))
