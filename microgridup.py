import csv, io
import time
from html import escape
import gc, os, json, datetime, traceback, re, logging, shutil, copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
import pandas as pd
import numpy as np
import plotly.graph_objects as go
from microgridup_plot import equipment_colors, style_chart
from microgridup_assets import project_plotlyjs
import jinja2 as j2
from omf.solvers.opendss import dssConvert
from omf import distNetViz, geo
import microgridup_control
from microgridup_progress import record_stage
import microgridup_design
import microgridup_hosting_cap
import microgridup_resilience
import microgridup_validation
import microgridup_study
from microgridup_map import add_schematic


# - All path referencing should be done though these constants in this module
MGU_DIR = os.path.abspath(os.path.dirname(__file__))
if MGU_DIR == '/':
	# - Workaround for docker root installs
	MGU_DIR = ''
PROJ_DIR = f'{MGU_DIR}/data/projects'
INPUTS_PENDING = '.inputs-pending'


def main(data, invalidate_cache=True, open_results=False):
	'''
	Generate a full microgrid plan from the given inputs. Relative input files
	in the caller's directory take precedence over files in a saved project.

	:param data: a dictionary that is essentially a copy of the POST-ed user-submitted data for running a model (i.e. request.form)
	:type data: dict
	:param invalidate_cache: whether to erase existing REopt results if they exist
	:type invalidate_cache: bool
	:param open_results: whether to open the results in the browser
	:type open_results: bool
	:rtype: None
	'''
	started = time.monotonic()
	# - Assert the data has the expected schema
	assert isinstance(data, dict)
	assert 'MODEL_DIR' in data
	# - MODEL_DIR must be a name, not a directory
	assert data['MODEL_DIR'].find('/') == -1
	assert 'BASE_DSS' in data
	assert 'LOAD_CSV' in data
	assert 'QSTS_STEPS' in data
	assert 'FAULTED_LINES' in data
	assert isinstance(data['FAULTED_LINES'], list)
	assert 'OUTAGE_CSV' in data
	assert 'CRITICAL_LOADS' in data
	assert isinstance(data['CRITICAL_LOADS'], list)
	assert 'DESCRIPTION' in data
	assert 'MICROGRIDS' in data
	assert isinstance(data['MICROGRIDS'], dict)
	assert 'singlePhaseRelayCost' in data
	assert 'threePhaseRelayCost' in data
	assert 'REOPT_INPUTS' in data
	assert isinstance(data['REOPT_INPUTS'], dict)
	assert 'LOAD_GROWTH_PERCENT' in data and isinstance(data['LOAD_GROWTH_PERCENT'], (int, float))
	assert 'LOAD_GROWTH_SPECIFIC' in data and isinstance(data['LOAD_GROWTH_SPECIFIC'], dict)
	assert 'ADDITIONAL_LOADSHAPE_CSV' in data
	assert 'ADDITIONAL_LOADSHAPE_METER' in data and isinstance(data['ADDITIONAL_LOADSHAPE_METER'], str)
	# Wizard projects may also specify the center used to lay out the circuit. An uploaded circuit may have the latitude and longitude that the
	# upload form gave for it
	assert len(data.keys() - {'jsCircuitModel', 'WIZARD_LOCATION', 'UPLOAD_LOCATION', 'SITE_FUEL_GAL', 'BUILDING_ESTIMATES'}) == 16
	assert 'WIZARD_LOCATION' not in data or 'jsCircuitModel' in data
	assert 'UPLOAD_LOCATION' not in data or ('jsCircuitModel' not in data and set(data['UPLOAD_LOCATION']) == {'latitude', 'longitude'})
	assert isinstance(invalidate_cache, bool)
	assert isinstance(open_results, bool)
	# Quick check to ensure MODEL_DIR contains only lowercase alphanumeric and dashes. No spaces or underscores.
	pattern = re.compile(r'^[a-z0-9-]+$')
	assert bool(pattern.match(data['MODEL_DIR'])), f'MODEL_DIR may only contain lowercase alphanumeric characters and dashes. Received MODEL_DIR: {data["MODEL_DIR"]}'
	# - Format a copy so failed input conversion cannot partially update a caller's project.
	data = data.copy()
	if 'SITE_FUEL_GAL' in data:
		# Recompute from the committed layout, including on Python reruns.
		data['REOPT_INPUTS'] = {**data['REOPT_INPUTS'], 'fuelAvailable': microgridup_validation.site_fuel_share(data)}
	#   - TODO: move maxRuntimeSeconds out of REOPT_INPUTS
	data['QSTS_STEPS'] = microgridup_validation.interconnection_steps(data['QSTS_STEPS'])
	for key in ('singlePhaseRelayCost', 'threePhaseRelayCost'):
		data[key] = microgridup_validation.relay_cost(data[key], key)
	absolute_model_directory = f'{PROJ_DIR}/{data["MODEL_DIR"]}'
	inputs = {
		'MODEL_DIR': data['MODEL_DIR'],
		'BASE_DSS': f'{absolute_model_directory}/circuit.dss', # Is this key needed?
		'LOAD_CSV': f'{absolute_model_directory}/loads_original.csv',
		'ADDITIONAL_LOADSHAPE_CSV': f'{absolute_model_directory}/additional_loadshape.csv' if data['ADDITIONAL_LOADSHAPE_CSV'] else None,
		'ADDITIONAL_LOADSHAPE_METER': data['ADDITIONAL_LOADSHAPE_METER'] if data['ADDITIONAL_LOADSHAPE_CSV'] else '',
		'QSTS_STEPS': data['QSTS_STEPS'],
		'REOPT_INPUTS': data['REOPT_INPUTS'],
		'MICROGRIDS': data['MICROGRIDS'],
		'FAULTED_LINES': data['FAULTED_LINES'],
		'OUTAGE_CSV': f'{absolute_model_directory}/outages.csv' if data['OUTAGE_CSV'] else None,
		'CRITICAL_LOADS': data['CRITICAL_LOADS'],
		'CREATION_DATE': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
		'DESCRIPTION': data['DESCRIPTION'],
		'singlePhaseRelayCost': data['singlePhaseRelayCost'],
		'threePhaseRelayCost': data['threePhaseRelayCost'],
		'LOAD_GROWTH_PERCENT': data['LOAD_GROWTH_PERCENT'],
		'LOAD_GROWTH_SPECIFIC': data['LOAD_GROWTH_SPECIFIC']
	}
	if 'BUILDING_ESTIMATES' in data:
		inputs['BUILDING_ESTIMATES'] = data['BUILDING_ESTIMATES']
	if 'SITE_FUEL_GAL' in data:
		inputs['SITE_FUEL_GAL'] = data['SITE_FUEL_GAL']
	if 'jsCircuitModel' in data:
		inputs['jsCircuitModel'] = data['jsCircuitModel']
		if 'WIZARD_LOCATION' in data:
			inputs['WIZARD_LOCATION'] = data['WIZARD_LOCATION']
	elif 'UPLOAD_LOCATION' in data:
		# - The Edit page shows them again in the Latitude and Longitude of the upload form, so that an upload of the circuit again uses them
		inputs['UPLOAD_LOCATION'] = data['UPLOAD_LOCATION']
	inputs['circuitSource'] = 'wizard' if 'jsCircuitModel' in data else 'uploaded'
	# - Set up the model directory and environment
	# Create initial files.
	if not os.path.isdir(absolute_model_directory):
		os.mkdir(absolute_model_directory)
	# Other requests can read this file while a run starts. Publish a
	# complete replacement on the same filesystem before changing directory.
	with TemporaryDirectory(dir=absolute_model_directory) as staging:
		saved = Path(staging, 'allInputData.json')
		with saved.open('w') as inputs_file:
			json.dump(inputs, inputs_file, indent=4)
		saved.replace(Path(absolute_model_directory, saved.name))
	# Resolve caller files before entering the project. A same-named file from
	# an earlier run must not replace a new upload. Keep project-relative
	# reuse for old clients without a corresponding file in the caller's folder.
	for key in ('BASE_DSS', 'LOAD_CSV', 'OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV'):
		if data[key] and os.path.isfile(data[key]):
			data[key] = os.path.abspath(data[key])
	immutable_data = get_immutable_dict(data)
	# HACK: work in directory because we're very picky about the current dir.
	curr_dir = os.getcwd()
	if curr_dir != absolute_model_directory:
		os.chdir(absolute_model_directory)
	if os.path.exists("user_warnings.txt"):
		os.remove("user_warnings.txt")
	# Setup logging.
	log_file = f'{absolute_model_directory}/logs.log'
	if os.path.exists(log_file):
		open(log_file, 'w').close()
	logger = setup_logging(log_file)
	logger.warning(f'Logging status updates for {absolute_model_directory}.')
	# Track file preparation too. A missing upload must not leave an old run marked complete.
	try:
		record_stage('inputs')
		Path('0running.txt').touch()
		for marker in ('0crashed.txt', '0interrupted.txt', '0cancelled.txt'):
			Path(marker).unlink(missing_ok=True)
		_copy_files_from_uploads_into_model_dir(immutable_data['BASE_DSS'], inputs['BASE_DSS'], logger)
		_prepare_load_files(immutable_data['LOAD_CSV'], absolute_model_directory, logger)
		for key in ('OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV'):
			if inputs[key]:
				_copy_files_from_uploads_into_model_dir(immutable_data[key], inputs[key], logger)
		# The GUI can now offer these inputs for retry even if validation fails.
		Path(INPUTS_PENDING).unlink(missing_ok=True)
		# - Check the inputs before anything runs. An error crashes the run, warnings are passed on to the user
		for warning in microgridup_validation.raise_for_invalid_inputs(immutable_data, include_warnings=True):
			_warn_user(warning, logger)
		# Apply load growth to the loads.csv file
		microgridup_design.apply_load_growth(immutable_data, logger)
		# - Calculate hosting capacity for the initial circuit uploaded by the user or created via the GUI
		record_stage('hosting')
		microgridup_hosting_cap.run_hosting_capacity()
		# - For each microgrid, use REOPT to calculate the optimal amount of new generation assets and to calculate generation power output
		microgridup_design.run_reopt(data, logger, invalidate_cache)
		# - Go through the REOPT results and iteratively add each microgrid's new generation to the original circuit until all of the new generation
		#   has been added
		record_stage('circuit')
		mg_names_sorted = sorted(immutable_data['MICROGRIDS'].keys())
		input_dss_filename = 'circuit.dss'
		for mg_name, output_dss_filename in _island_circuits(mg_names_sorted):
			microgridup_hosting_cap.run(immutable_data, mg_name, input_dss_filename, output_dss_filename, logger)
			input_dss_filename = output_dss_filename
		# Make OMD of fully detailed system.
		dssConvert.dssToOmd('circuit_plus_mgAll.dss', 'circuit.dss.omd', RADIUS=0.0002)
		# Draw the circuit oneline.
		distNetViz.viz('circuit.dss.omd', forceLayout=False, outputPath='.', outputName='circuit_oneline.html', open_file=False)
		# Powerflow outputs.
		record_stage('powerflow')
		microgridup_hosting_cap.gen_powerflow_results(immutable_data['REOPT_INPUTS']['year'], immutable_data['QSTS_STEPS'], logger)
		# Draw the map.
		record_stage('map')
		out = colorby_mgs('circuit.dss.omd', immutable_data['MICROGRIDS'], immutable_data['CRITICAL_LOADS'])
		new_path = './color_test.omd'
		omd = json.load(open('circuit.dss.omd'))
		omd['attachments'] = out
		with open('hosting_capacity/colorByModelBased.csv') as f:
			omd['attachments']['coloringFiles']['colorByModelBased.csv'] = {
				'csv': f.read()
			}
		with open(new_path, 'w+') as out_file:
			json.dump(omd, out_file, indent=4)
		geo.map_omd(new_path, 'circuit_map', open_browser=False)
		add_schematic('circuit_map')
		# - Perform a control sim on circuit_plug_mgAll.dss. An empty list of outage locations means that the user chose "None (no outage simulation)",
		#   so the sim is skipped and the Control tab says so
		control_completed = False
		if len(immutable_data['FAULTED_LINES']) == 0:
			skipped_message = 'The control simulation was skipped because no outage location was chosen.'
			print(skipped_message)
			logger.warning(skipped_message)
			with open('output_control.html', 'w') as file:
				file.write(f"<html><body><h1>Control simulation skipped</h1><p>{skipped_message}</p></body></html>")
		else:
			try:
				record_stage('control')
				outage_start, outage_length = _control_window(mg_names_sorted)
				microgridup_control.play(immutable_data, outage_start, outage_length, logger)
				control_completed = True
			except ValueError as e:
				error_message = f'Control simulation failed. Electrical performance is unverified. {e}'
				_warn_user(error_message, logger)
				with open('output_control.html', 'w') as file:
					file.write(f"<html><body><h1>Error</h1><p>{escape(error_message)}</p></body></html>")
		# Resilience simulation with outages. Optional. Skipped if no OUTAGE_CSV
		if immutable_data['OUTAGE_CSV']:
			record_stage('outages')
			_replay_outages(immutable_data, logger)
		# Build Final report
		stats, add_cost_rows = _project_summary(mg_names_sorted)
		record_stage('comparisons')
		names_and_folders, central_available, economic_available = _comparison_folders(immutable_data, logger, invalidate_cache)
		record_stage('report')
		microgridup_study.record_run(time.monotonic() - started)
		_write_reports(inputs, stats, add_cost_rows, names_and_folders, central_available, economic_available, control_completed, logger)
		if open_results:
			os.system(f'open output_final.html')
	except Exception as e:
		print(traceback.format_exc())
		logger.warning(traceback.format_exc())
		Path(absolute_model_directory, '0crashed.txt').touch()
		check_each_mg_for_reopt_error(immutable_data['MICROGRIDS'], logger)
	finally:
		_close_project_log()
		os.chdir(curr_dir)
		Path(absolute_model_directory, '0running.txt').unlink(missing_ok=True)


def _replay_outages(data, logger):
	'''
	Run the resilience step. omf's outageResilience refuses some circuits, such as one with a closed loop, and that must not stop the run. The
	Resilience tab then shows why

	:param data: the data
	:type data: MappingProxyType (an immutable dict)
	:param logger: a logger
	:type logger: Logger
	:rtype: None
	'''
	try:
		microgridup_resilience.main('outages.csv', data, 'circuit_plus_mgAll.dss', 'output_resilience.html')
	except Exception as e:
		logger.warning(traceback.format_exc())
		# - The model's message can have several lines, and each line of user_warnings.txt is one warning
		error_message = f'Historical outage replay failed. The Resilience tab has no results. {" ".join(str(e).split())}'
		_warn_user(error_message, logger)
		with open('output_resilience.html', 'w', encoding='utf-8') as file:
			file.write(f'<html><head><meta charset="utf-8"></head><body><h1>Error</h1><p>{escape(error_message)}</p></body></html>')


def _write_reports(inputs, stats, add_cost_rows, names_and_folders, central_available, economic_available,
		control_completed, logger, *, refreshed=False):
	"""Build presentation pages from saved data, without invoking a solver."""
	mg_names_sorted = sorted(inputs['MICROGRIDS'])
	service = _service_screen(mg_names_sorted, central_available, logger)
	current_time = datetime.datetime.now()
	warnings = "None"
	if os.path.exists("user_warnings.txt"):
		with open("user_warnings.txt") as myfile:
			warnings = myfile.read()
	# generate a decent chart of additional generation.
	chart_html = summary_charts(stats)
	# Write out overview iframe
	with open(f'{MGU_DIR}/templates/template_overview.html') as file:
		over_template = j2.Template(file.read())
	over = over_template.render(
		chart_html=chart_html,
		headline=microgridup_study.headline(inputs, stats, service),
		explanations=microgridup_study.explain_results(inputs, stats, service, add_cost_rows),
		study=microgridup_study.details(inputs, names_and_folders),
		warnings=microgridup_study.warnings_by_priority(warnings),
		service=service,
		procurement=microgridup_study.procurement(stats, service),
		control_completed=control_completed,
		summary=stats,
		central_available=central_available,
		economic_available=economic_available,
		comparison=_central_comparison(mg_names_sorted) if central_available else None,
		economic=_economic_comparison() if economic_available else None,
		add_cost_rows = add_cost_rows,
		now=current_time,
		inputs=inputs, refreshed=refreshed)
	with open('overview.html', 'w') as overfile:
		overfile.write(over)
	with open('view_inputs.html', 'w') as f:
		f.write(_render_input_report(inputs, Path.cwd()))
	# Write full output
	with open(f'{MGU_DIR}/templates/template_output.html') as file:
		template = j2.Template(file.read())
	out = template.render(
		raw_files = _report_files(inputs, names_and_folders, control_completed),
		model_name = inputs['MODEL_DIR'],
		mg_names_and_reopt_folders = names_and_folders,
		central_available=central_available,
		economic_available=economic_available,
		resilience_show = bool(inputs['OUTAGE_CSV']),
		timeseries_gen_csv_plot_html_show = os.path.isfile('timeseries_gen.csv.plot.html'),
		timeseries_control_csv_plot_html_show = os.path.isfile('timeseries_control.csv.plot.html'))
	with open('output_final.html','w') as outFile:
		outFile.write(out)


# - The name of MicrogridUP's copy of an upload's notes in a project folder, and after the project's name beside the staged circuit in uploads/.
#   The name is MicrogridUP's own. It equals the name of the file that omf's import writes beside its clean file, which only the upload reads, so
#   a run, the Edit page, the read-only page, a copy and a circuit built on the page work with an omf that has no import
IMPORT_WARNING_FILE = 'importWarning.txt'


def read_import_notes(log_path):
	'''
	Read importWarning.txt of an uploaded circuit for the page. A sentence of the import that says it placed buses gets the mark of an estimate,
	since those places are the import's guesses. The import writes "the import placed" in both of its sentences on filled coordinates, and in no
	other sentence

	:param log_path: importWarning.txt of an upload or of a project, which may not exist
	:type log_path: pathlib.Path
	:return: each line, as {"text": the sentence, "estimate": whether it names buses that the import placed}
	:rtype: list
	'''
	if not log_path.is_file():
		return []
	return [{'text': line, 'estimate': 'the import placed' in line.lower()} for line in log_path.read_text().splitlines() if line.strip()]


def _form_inputs(in_data, project_dir):
	'''
	Decode the wizard and supply form defaults without changing stored inputs. The lines of the project's importWarning.txt go in as import_notes,
	for the box under the upload form of the Edit page and the read-only page

	:param in_data: the saved inputs of a project, as allInputData.json holds them
	:type in_data: dict
	:param project_dir: the project folder
	:type project_dir: pathlib.Path
	:return: the inputs for template_new.html
	:rtype: dict
	'''
	in_data = copy.deepcopy(dict(in_data))
	in_data['import_notes'] = read_import_notes(Path(project_dir, IMPORT_WARNING_FILE))
	if 'jsCircuitModel' in in_data:
		in_data['jsCircuitModel'] = [json.loads(s) for s in json.loads(in_data['jsCircuitModel'])]
		# Older wizards saved only the placed buses. Use their first coordinate
		# as an explicitly approximate site instead of moving edits to Illinois.
		circuit = project_dir / 'circuit.dss'
		if 'WIZARD_LOCATION' not in in_data and circuit.is_file():
			for ob in dssConvert.dssToTree(str(circuit)):
				if ob.get('!CMD') == 'setbusxy' and 'y' in ob and 'x' in ob:
					in_data['WIZARD_LOCATION'] = {'latitude': float(ob['y']), 'longitude': float(ob['x'])}
					in_data['estimated_wizard_location'] = True
					break
	reopt = in_data.setdefault('REOPT_INPUTS', {})
	reopt.setdefault('batterySocMinFraction', 0.2)
	# Both rate editors take JSON text even for a project created in Python.
	reopt['urdbResponse'] = microgridup_validation._custom_rate_text(reopt)
	for island in in_data.get('MICROGRIDS', {}).values():
		overrides = island.get('parameter_overrides', {}).get('reopt_inputs', {})
		if 'urdbResponse' in overrides:
			overrides['urdbResponse'] = microgridup_validation._custom_rate_text(overrides)
	return in_data


def _render_input_report(inputs, project_dir):
	template = j2.Template(Path(f'{MGU_DIR}/templates/template_new.html').read_text())
	return template.render(in_data=_form_inputs(inputs, project_dir), iframe_mode=True)


def _comparison_folders(data, logger, invalidate_cache):
	'''Only list successful comparisons and this run's islands, even when reusing a project.'''
	folders = {name: f'reopt_{name}' for name in sorted(data['MICROGRIDS'])}
	central = microgridup_design.create_central_microgrid(data, logger, invalidate_cache)
	if central:
		folders['mgCentral'] = 'reopt_mgCentral'
	economic = False
	if any(name.lower() == 'mgeconomic' for name in folders):
		_warn_user('Skipping the economic comparison because an island already uses the name mgEconomic.', logger)
	else:
		try:
			microgridup_design.create_economic_microgrid(data, logger, invalidate_cache)
		except microgridup_design.ReoptRunError as error:
			logger.warning('Economic comparison failed: %s', error)
			_warn_user('REopt could not solve the economic comparison. See logs.log for details. The island results are still available.', logger)
		else:
			folders['mgEconomic'] = 'reopt_mgEconomic'
			economic = True
	return folders, central, economic


def _warn_user(warning, logger):
	'''
	Print the warning, log it to logs.log, and add it to user_warnings.txt, which the overview shows under "User Warnings"

	:param warning: the warning message
	:type warning: str
	:param logger: a logger
	:type logger: Logger
	:rtype: None
	'''
	print(warning)
	logger.warning(warning)
	with open('user_warnings.txt', 'a') as myfile:
		myfile.write(f'{warning}\n')


def _close_project_log():
	root = logging.getLogger()
	for handler in root.handlers.copy():
		if handler.name == 'microgridup-project':
			root.removeHandler(handler)
			handler.close()


def setup_logging(log_file, mg_name=None):
	# A worker can inherit the parent handler or handle multiple islands.
	# Child loggers propagate to the root, so install one project file there.
	_close_project_log()
	logger = logging.getLogger(f'reopt_{mg_name}') if mg_name else logging.getLogger()
	logger.setLevel(logging.WARNING)
	file_handler = logging.FileHandler(log_file)
	file_handler.name = 'microgridup-project'
	file_handler.setLevel(logging.WARNING)
	file_handler.setFormatter(logging.Formatter('%(asctime)s %(processName)-10s %(name)s %(message)s'))
	logging.getLogger().addHandler(file_handler)
	return logger


def _island_circuits(names):
	"""Reserve the final circuit filename even if a real island is called mgAll."""
	used = {name.lower() for name in names}
	for i, name in enumerate(names):
		tag = name
		if i == len(names) - 1:
			tag = 'mgAll'
		elif name.lower() == 'mgall':
			tag = name + '_island'
			while tag.lower() in used:
				tag += '_'
			used.add(tag.lower())
		yield name, f'circuit_plus_{tag}.dss'


def _report_files(data, folders, control_completed):
	"""List this run's artifacts without deleting results from previous designs."""
	islands = sorted(data['MICROGRIDS'])
	circuits = {circuit for _, circuit in _island_circuits(islands)}
	current = circuits | {f'ultimate_rep_{circuit}.csv' for circuit in circuits}
	current.update(f'mg_add_cost_{name}.csv' for name in islands)
	if control_completed:
		current.update(f'{name}_gen_load_storage.plot.html' for name in islands)
	excluded = {'0running.txt', 'output_final.html', 'production_factor_series.sha256'}
	excluded_folders = set()
	if not data['OUTAGE_CSV']:
		excluded.update(('outages.csv', 'output_resilience.html', microgridup_resilience.WARNINGS_FILE, microgridup_resilience.WORKFLOW_FILE))
		excluded_folders = {microgridup_resilience.OUTAGE_MODEL_DIR}
	if not data['ADDITIONAL_LOADSHAPE_CSV']:
		excluded.add('additional_loadshape.csv')
	if not control_completed:
		excluded.add('circuit_control.dss')
	files = []
	for directory, subdirs, filenames in os.walk('.'):
		if directory == '.':
			# A skipped or failed comparison may still have an old results folder.
			subdirs[:] = [d for d in subdirs if d not in excluded_folders and (not d.startswith('reopt_') or d in folders.values())]
			for name in filenames:
				if name.startswith('.') or name in excluded or (not control_completed and name.startswith('timezcontrol_')):
					continue
				if name.startswith(('circuit_plus_', 'ultimate_rep_circuit_plus_', 'mg_add_cost_')) or name.endswith('_gen_load_storage.plot.html'):
					if name not in current:
						continue
				files.append(name)
		else:
			files.extend(str(Path(directory, name)) for name in filenames)
	return sorted(files)


def _project_summary(names, *, verify_names=False):
	"""Read just this run's reports, keeping DSS IDs and island names as text."""
	reports, upgrades = [], []
	for name, circuit in _island_circuits(names):
		reports.append(pd.read_csv(f'ultimate_rep_{circuit}.csv',
			converters={'Microgrid Name': str, 'Generation Bus': str}))
		costs = pd.read_csv(f'mg_add_cost_{name}.csv', converters={'Microgrid': str, 'Location': str})
		if verify_names and (reports[-1]['Microgrid Name'].tolist() != [name] or
				not costs['Microgrid'].eq(name).all()):
			raise ValueError(f'The saved design or costs do not match {name}.')
		upgrades.extend(costs.values.tolist())
	return summary_stats(pd.concat(reports).to_dict(orient='list')), upgrades


def _annual_results(name):
	"""Read the annual REopt site metrics and their electric load denominator."""
	path = Path(f'reopt_{name}', 'results.json')
	if not path.is_file():
		return {}, None
	with path.open() as file:
		result = json.load(file)
	return result.get('Site') or {}, result.get('ElectricLoad', {}).get('annual_electric_load_with_thermal_conversions_kwh')


def _portfolio_emissions(names, emissions, reductions, sites=None):
	"""Use the actual baseline even when one island eliminates all emissions."""
	if sites is None:
		sites = [_annual_results(name)[0] for name in names]
	total = baseline = 0
	known_baseline = True
	for site, tons, reduction in zip(sites, emissions, reductions):
		actual = site.get('annual_emissions_tonnes_CO2', tons)
		if pd.isna(actual):
			return None, None
		total += actual
		bau = site.get('annual_emissions_tonnes_CO2_bau')
		if pd.isna(bau):
			# Older saved runs may have only the rounded overview fields.
			if pd.isna(reduction) or reduction == 100:
				known_baseline = False
				continue
			bau = actual / (1 - reduction / 100)
		baseline += bau
	return round(total), round(100 * (1 - total / baseline)) if known_baseline and baseline else None


def _control_window(names):
	"""Test every island together around the coincident critical peak, independent of island order."""
	# Reuse the exact per-island input profiles, after growth and meter selection.
	# The UI has one duration. For API overrides exercise the longest requested outage.
	profiles = []
	durations = []
	for name in names:
		folder = Path(f'reopt_{name}')
		inputs = json.loads((folder / 'allInputData.json').read_text())
		durations.append(int(inputs['outageDuration']))
		profiles.append(pd.read_csv(folder / 'criticalLoadShape.csv', header=None)[0])
	duration = max(durations)
	return microgridup_design._peak_outage_start(sum(profiles), duration), duration


def _dispatch_screen(results, start, duration):
	"""Screen real-power adequacy independently of the REopt sizing window."""
	# Follow REopt's outage simulator: unused and exported renewables are
	# available to the island. Even fully charged storage cannot exceed its kW.
	net = np.array(results['ElectricLoad']['critical_load_series_kw'], dtype=float)
	for technology in ('PV', 'Wind'):
		for channel in ('to_load', 'to_storage', 'to_grid', 'curtailed'):
			net -= results.get(technology, {}).get(f'electric_{channel}_series_kw', 0)
	generator = results.get('Generator', {})
	firm_kw = generator.get('size_kw', 0) + results.get('ElectricStorage', {}).get('size_kw', 0)
	# Avoid treating grid-connected generator operation as backup duty.
	output = np.zeros(len(net))
	for sink in ('load', 'storage', 'grid'):
		output += generator.get(f'electric_to_{sink}_series_kw', 0)
	output[start:start + duration] = 0
	return dict(gap=max(0., float(net.max()) - firm_kw), grid_hours=int((output > .001).sum()),
		gallons=generator.get('annual_fuel_consumption_gal', 0))


def _save_missed_starts(profiles):
	"""Export each design's actual misses. A refreshed report can share files with the live study."""
	path = Path('missed_starts.csv')
	if not profiles:
		path.unlink(missing_ok=True)
		return
	# Replace rather than truncate a hard-linked copy during report refresh.
	with TemporaryDirectory(dir='.') as temp:
		staged = Path(temp, path.name)
		with staged.open('w', newline='', encoding='utf-8') as file:
			writer = csv.writer(file)
			writer.writerow(['Design', 'Start hour (1-8760)', 'Modeled start', 'Target (h)', 'Service (h)'])
			for row, year, values in profiles:
				name = row['name']
				if name.lstrip().startswith(('=', '+', '-', '@')):
					name = "'" + name
				origin = datetime.datetime(int(year), 1, 1) if year.is_integer() and 1 <= year <= 9999 else None
				for i, hours in enumerate(values):
					if hours >= row['target']:
						continue
					date = (origin + datetime.timedelta(hours=i)).isoformat(' ', 'minutes') if origin else ''
					writer.writerow([name, i + 1, date, row['target'], hours])
					if hours == row['minimum'] and 'worst' not in row:
						row['worst'] = f'{date} (hour {i+1:,})' if date else f'hour {i+1:,}'
		staged.replace(path)


def _fuel_allowance(folder, inputs, kw):
	"""Compare the allowance with running the selected generator at full power for the entire year."""
	gallons = microgridup_validation._input_number(inputs.get('fuelAvailable'))
	try:
		raw = (folder / 'REoptInputs.json').read_text()
		# The report worker needs just the generator. Decoding the 50,000+
		# temporary, acyclic hourly lists otherwise triggers repeated heap scans.
		collecting = gc.isenabled()
		try:
			if collecting:
				gc.disable()
			gen = json.loads(raw)['s']['generator']
		finally:
			if collecting:
				gc.enable()
		gallons = float(gen['fuel_avail_gal'])
		yield_kwh = float(gen['electric_efficiency_full_load']) * float(gen['fuel_higher_heating_value_kwh_per_gal'])
	except (OSError, KeyError, ValueError, TypeError):
		# A legacy study may have the input but no efficiency or saved REopt request.
		yield_kwh = 0
	if np.isfinite(gallons) and gallons >= 0:
		return _report_power(gallons), gallons * yield_kwh > 8760 * kw
	return None, False


def _service_screen(names, central_available, logger):
	"""Count synchronized starts meeting every island's own target. Keep the pooled estimate separate."""
	rows = []
	passes = []
	targets = []
	misses = []
	large_allowances = []
	designs = list(names)
	if central_available:
		designs.append('mgCentral')
	for name in designs:
		folder = Path(f'reopt_{name}')
		inputs = json.loads((folder / 'allInputData.json').read_text())
		duration = int(inputs['outageDuration'])
		start = int(inputs['outage_start_hour']) - 1
		report = folder / 'allOutputData.json'
		output = json.loads(report.read_text()) if report.is_file() else {}
		values = microgridup_resilience.hourly_survival(folder, output)
		hits = None if values is None else np.asarray(values) >= duration
		if name in names:
			targets.append(duration)
			if hits is not None:
				passes.append(hits)
		results = json.loads((folder / 'results.json').read_text())
		row = _dispatch_screen(results, start, duration)
		row.update(name=name, target=duration, count=None if hits is None else int(hits.sum()),
			minimum=None if values is None else min(values))
		# Reuse the saved sizes while the output is in memory. Replacement
		# batteries can take existing inverters and energy out of service.
		storage = [output.get(key) for key in ('powerBattery1', 'capacityBattery1', 'batteryKwExisting1', 'batteryKwhExisting1')]
		if all(isinstance(v, (int, float)) and 0 <= v < np.inf for v in storage):
			row['installed_storage'] = microgridup_hosting_cap._battery_installation(*storage)[2:]
		if values is not None and row['minimum'] == int(row['minimum']):
			row['minimum'] = int(row['minimum'])
		kw = results.get('Generator', {}).get('size_kw', 0)
		if kw > 0:
			allowance, oversized = _fuel_allowance(folder, inputs, kw)
			if allowance is not None:
				row['allowance'] = allowance
			if oversized:
				large_allowances.append(name)
		free = [label for label, (quantity, key) in _equipment_purchases(str(folder), output).items()
			if quantity > 0 and microgridup_validation._input_number(output.get(key + '1', inputs.get(key))) == 0]
		if free:
			_warn_user(f"Zero unit cost for new equipment in {name} ({', '.join(free)}). Confirm installed costs in Inputs.", logger)
		rows.append(row)
		if hits is None:
			_warn_user(f'{name} has no hourly survival results. Coverage of the {duration}-hour target is unknown.', logger)
		elif not hits.all():
			misses.append((row, microgridup_validation._input_number(inputs.get('year')), values))
			missed = int((~hits).sum())
			_warn_user(f"{name} falls short of {duration} hours for {missed:,} of 8,760 outage starts. "
				"Review the hourly replay before accepting this design.", logger)
	_save_missed_starts(misses)
	if large_allowances:
		_warn_user(f"Diesel allowance exceeds a year at rated output in {', '.join(large_allowances)}. "
			"Check fuel supply and deliveries in Inputs.", logger)
	on_grid = [row['name'] for row in rows if row['grid_hours']]
	if on_grid:
		_warn_user(f"Diesel runs while grid-connected in {', '.join(on_grid)}. Check modeled hours, fuel price, "
			"supply and operating limits or select outage-only operation.", logger)
	if len(names) > 1:
		count = int(np.logical_and.reduce(passes).sum()) if len(passes) == len(names) else None
		rows.insert(len(names), dict(name='All islands together', count=count,
			target=targets[0] if len(set(targets)) == 1 else 'Per island'))
	return rows


def _portfolio_survival(names):
	'''Mean hours before the first island fails, aligned by outage start hour.'''
	profiles = []
	for name in names:
		try:
			values = microgridup_resilience.hourly_survival(Path(f'reopt_{name}'))
		except (OSError, ValueError, TypeError, OverflowError):
			return None
		if values is None:
			return None
		profiles.append(values)
	return round(float(np.min(profiles, axis=0).mean()))


def _report_power(value):
	"""Preserve fractional kW and kWh through REopt's four-place PV precision."""
	value = round(float(value), 4)
	return int(value) if value.is_integer() else value


def summary_stats(reps):
	'''Helper function within full() to take in a dict of lists of the microgrid
	attributes and append a summary value for each attribute'''
	# Sum the hourly inputs before taking extrema. Island peaks need not coincide,
	# and unassigned meters are outside the scope of the portfolio.
	names = reps['Microgrid Name']
	for profile, label in [('loadShape', 'Load'), ('criticalLoadShape', 'Critical Load')]:
		profiles = [pd.read_csv(f'reopt_{name}/{profile}.csv', header=None)[0] for name in names]
		if profile == 'loadShape':
			normal_kwh = [p.sum() for p in profiles]
		series = sum(profiles)
		reps[f'Minimum 1 hr {label} (kW)'].append(_report_power(series.min()))
		reps[f'Average 1 hr {label} (kW)'].append(_report_power(series.mean()))
		reps[f'Average Daytime 1 hr {label} (kW)'].append(_report_power(series.to_numpy().reshape(-1, 24)[:, 9:17].mean()))
		reps[f'Maximum 1 hr {label} (kW)'].append(_report_power(series.max()))
	names.append('Portfolio Summary' if 'Summary' in names else 'Summary')
	reps['Generation Bus'].append('None')
	for key in ('Existing Fossil Generation (kW)', 'New Fossil Generation (kW)',
			'Existing Solar (kW)', 'New Solar (kW)', 'Existing Battery Power (kW)',
			'Existing Battery Energy Storage (kWh)', 'New Battery Power (kW)',
			'New Battery Energy Storage (kWh)', 'Existing Wind (kW)', 'New Wind (kW)',
			'Total Generation on Microgrid (kW)'):
		reps[key].append(_report_power(sum(reps[key])))
	# Use the same energy denominator as REopt, including load shedding
	# during the outage. For older runs, use each unrounded normal profile.
	sites, annual_kwh = zip(*(_annual_results(name) for name in names[:-1]))
	weights = [normal if kwh is None else kwh for kwh, normal in zip(annual_kwh, normal_kwh)]
	renewables = reps['Renewable Generation (% of Annual kWh)']
	renewables[:] = [value if pd.notna(value) else None for value in renewables]
	shares = []
	for site, value in zip(sites, renewables):
		fraction = site.get('onsite_and_grid_renewable_energy_fraction_of_total_load')
		shares.append(100 * fraction if pd.notna(fraction) else value)
	weighted = [(share, kwh) for share, kwh in zip(shares, weights) if kwh]
	if weighted and all(pd.notna(share) for share, _ in weighted):
		renewables.append(round(sum(share * kwh for share, kwh in weighted) / sum(weights)))
	else:
		renewables.append(None)
	emissions = reps['Emissions (Yr 1 Tons CO2)']
	reductions = reps['Emissions Reduction (Yr 1 % CO2)']
	total_emissions, reduction = _portfolio_emissions(names[:-1], emissions, reductions, sites)
	reductions[:] = [value if pd.notna(value) else None for value in reductions]
	reductions.append(reduction)
	emissions[:] = [value if pd.notna(value) else None for value in emissions]
	emissions.append(total_emissions)
	# A sum of separate demand-charge savings is not a simulation of one shared meter.
	npvs = reps['Net Present Value ($)']
	npvs.append(npvs[0] if len(npvs) == 1 else None)
	reps['CapEx ($)'].append(sum(reps['CapEx ($)']))
	reps['CapEx after Tax Incentives ($)'].append(sum(reps['CapEx after Tax Incentives ($)']))
	reps['O+M Costs (Yr 1 $ before tax)'].append(sum(reps['O+M Costs (Yr 1 $ before tax)']))
	survival = reps['Average Outage Survived (h)']
	survival[:] = [h if pd.notna(h) else None for h in survival]
	survival.append(survival[0] if len(survival) == 1 else _portfolio_survival(names[:-1]))
	return reps


def _upgrade_costs(mg_name):
	"""Keep design and controls separate from switches, meters and relays."""
	items = dict.fromkeys(('Microgrid Design', 'Microgrid Controls', 'Distribution Upgrades', 'Other project costs'), 0.0)
	try:
		rows = pd.read_csv(f'mg_add_cost_{mg_name}.csv')
		costs = rows['Cost Estimate ($)']
	except (FileNotFoundError, KeyError, pd.errors.EmptyDataError):
		return items
	if 'Recommended Upgrade' not in rows:
		items['Other project costs'] = costs.sum()
		return items
	for label in ('Microgrid Design', 'Microgrid Controls'):
		items[label] = costs[rows['Recommended Upgrade'] == label].sum()
	items['Distribution Upgrades'] = costs.sum() - sum(items.values())
	return items


def _equipment_purchases(folder, output):
	"""Use the same new quantities and cost fields for the chart and the zero-cost warning."""
	sizes = microgridup_hosting_cap._get_gen_ob_from_reopt(folder, output)
	new_kw, new_kwh, _, _ = microgridup_hosting_cap._battery_installation(
		sizes['battery_pow_total'], sizes['battery_cap_total'],
		sizes['battery_pow_existing'], sizes['battery_cap_existing'])
	return {
		'Solar PV': (sizes['solar_size_new'], 'solarCost'),
		'Wind': (sizes['wind_size_new'], 'windCost'),
		'Battery Power': (new_kw, 'batteryPowerCost'),
		'Battery Energy': (new_kwh, 'batteryCapacityCost'),
		'Genset': (sizes['fossil_size_new'], 'dieselGenCost'),
	}


def _capital_breakdown(mg_name, reported_capital):
	"""Reconcile equipment costs at REopt precision to the gross project total."""
	folder = f'reopt_{mg_name}'
	with open(f'{folder}/allOutputData.json') as file:
		output = json.load(file)
	with open(f'{folder}/allInputData.json') as file:
		inputs = json.load(file)

	def rate(key):
		return float(output.get(f'{key}1', inputs.get(key, 0)))

	items = {label: amount * rate(key) for label, (amount, key) in _equipment_purchases(folder, output).items()}
	items.update(_upgrade_costs(mg_name))
	# REopt can include fixed costs such as storage installation. Unit
	# rates also cannot exactly recover the model's unrounded quantities.
	items['Other capital costs and rounding'] = reported_capital - sum(items.values())
	return items


def _equipment_estimate(name):
	"""Use the same credits for reused assets as the detailed REopt report."""
	folder = f'reopt_{name}'
	with open(f'{folder}/allOutputData.json') as file:
		output = json.load(file)
	sizes = microgridup_hosting_cap._get_gen_ob_from_reopt(folder, output)
	return microgridup_hosting_cap._generation_financials(folder, output, sizes), output.get('analysisYears1')


def _central_comparison(names):
	"""Compare capital on the same basis. There is no switching design for mgCentral."""
	central, _ = _equipment_estimate('mgCentral')
	islands = [_equipment_estimate(name)[0] for name in names]
	return [(metric, None if metric == 'Net Present Value ($)' else round(sum(item[metric] for item in islands)),
		round(value)) for metric, value in central.items()]


def _economic_comparison():
	"""Separate the full site's first-year bill savings from its equipment NPV."""
	with open('reopt_mgEconomic/results.json') as file:
		results = json.load(file)
	tariff, financial = results['ElectricTariff'], results['Financial']
	equipment, years = _equipment_estimate('mgEconomic')

	def amount(source, key):
		value = source.get(key)
		return value if type(value) in (int, float) and np.isfinite(value) else None

	def difference(before, after):
		return before - after if before is not None and after is not None else None

	# REopt reports exports as positive credits outside each gross electric
	# bill. Its total operating cost already nets these credits against costs.
	def bill(suffix):
		return difference(amount(tariff, 'year_one_bill_before_tax' + suffix),
			amount(tariff, 'year_one_export_benefit_before_tax' + suffix))

	def row(label, before, after):
		return label, before, after, difference(before, after)

	# Older REopt results report generator fuel only. Compare it on the
	# same basis on both sides and leave the reported operating totals intact.
	fuel = 'year_one_fuel_cost_before_tax'
	fuel_label, fuel_source = 'Fuel', financial
	if fuel not in financial and fuel + '_bau' not in financial and isinstance(results.get('Generator'), dict):
		fuel_label, fuel_source = 'Generator fuel', results['Generator']
	rows = [row('Electric bill after export credits', bill('_bau'), bill(''))]
	for label, source, key in [(fuel_label, fuel_source, fuel),
			('Operations and maintenance', financial, 'year_one_om_costs_before_tax'),
			('Total operating cost', financial, 'year_one_total_operating_cost_before_tax')]:
		rows.append(row(label, amount(source, key + '_bau'), amount(source, key)))
	return {
		'rows': rows, 'years': years, 'solver_notes': microgridup_study.solver_warnings('mgEconomic', results),
		'capital': equipment['CapEx ($)'], 'net_capital': equipment['CapEx after Tax Incentives ($)'],
		'npv': equipment['Net Present Value ($)'],
	}


def _build_cost_breakdown_chart(stats, legend_spec, chart_height):
	# summary_stats appends exactly one aggregate. The name 'Summary' can
	# belong to a real island, and dropping it shifts the other capital costs.
	mg_names = stats.get('Microgrid Name', [])[:-1]
	if not mg_names:
		return ''
	cost_series = {}
	for name, capital in zip(mg_names, stats['CapEx ($)']):
		for label, cost in _capital_breakdown(name, capital).items():
			cost_series.setdefault(label, []).append(cost)
	if not any(sum(values) > 0 for values in cost_series.values()):
		return ''
	labels = mg_names
	if len(mg_names) > 1:
		labels = mg_names + ['Portfolio Total (all islands)' if 'Portfolio Total' in mg_names else 'Portfolio Total']
		for values in cost_series.values():
			values.append(sum(values))
	cost_breakdown_fig = go.Figure()
	for series_name, values in cost_series.items():
		if any(abs(v) >= 0.005 for v in values):
			cost_breakdown_fig.add_trace(go.Bar(
				name=series_name,
				x=labels,
				y=values,
				hovertemplate='%{x}<br>%{fullData.name}: $%{y:,.0f}<extra></extra>'
			))
	cost_breakdown_fig.update_layout(
		title='Capital Costs Before Tax Incentives',
		legend=legend_spec,
		barmode='stack',
		yaxis={'tickprefix': "$"},
		xaxis={'type': 'category'},
		font=dict(
			family="sans-serif",
			color="black"
		)
	)
	cost_breakdown_fig.add_annotation(
		text='Other costs include fixed charges and rounding in REopt equipment sizes.',
		xref='paper',
		yref='paper',
		x=0,
		y=1.14,
		showarrow=False,
		xanchor='left',
		font={'size': 12}
	)
	equipment_colors(cost_breakdown_fig)
	style_chart(cost_breakdown_fig)
	return cost_breakdown_fig.to_html(full_html=False, include_plotlyjs=False, default_height=chart_height)


def summary_charts(stats):
	''' Generate HTML for summary overview charts. '''
	# Global chart material
	legend_spec = {'orientation':'h', 'xanchor':'left'}#, 'x':0, 'y':-0.2}
	chart_height = '400px'
	cost_breakdown_html = _build_cost_breakdown_chart(stats, legend_spec, chart_height)
	# summary_stats appends a final aggregate. For a single island keep it only in the table.
	if len(stats['Microgrid Name']) == 2:
		stats = {key: values[:-1] for key, values in stats.items()}
	column_labels = stats['Microgrid Name']
	# Load and Generation Chart
	gen_load_fig = go.Figure(
		data=[
			go.Bar(
				name = 'Peak Load',
				x=column_labels,
				y=stats['Maximum 1 hr Load (kW)'],
			), go.Bar(
				name='Peak Crit. Load',
				x=column_labels,
				y=stats['Maximum 1 hr Critical Load (kW)'],
			), go.Bar(
				name='Total Generation',
				x=column_labels,
				y=stats['Total Generation on Microgrid (kW)'],
			)
		]
	)
	gen_load_fig.update_layout(
		xaxis={'type': 'category'},
		title = 'Microgrid Load and Generation',
		legend = legend_spec,
		yaxis = {'ticksuffix': ' kW', 'exponentformat': 'none', 'separatethousands': True},
		font=dict(
			family="sans-serif",
			color="black"
		)
	)
	style_chart(gen_load_fig)
	gen_load_html = gen_load_fig.to_html(full_html=False, include_plotlyjs=False, default_height=chart_height)
	# Renewable versus fossil chart.
	gen_mix_fig = go.Figure(
		data=[
			go.Bar(
				name = 'Existing Solar',
				x=column_labels,
				y=stats['Existing Solar (kW)'],
				visible='legendonly'
			), go.Bar(
				name='New Solar',
				x=column_labels,
				y=stats['New Solar (kW)'],
			), go.Bar(
				name='Existing Wind',
				x=column_labels,
				y=stats['Existing Wind (kW)'],
				visible='legendonly'
			), go.Bar(
				name='New Wind',
				x=column_labels,
				y=stats['New Wind (kW)'],
			), go.Bar(
				name='Existing Fossil',
				x=column_labels,
				y=stats['Existing Fossil Generation (kW)'],
				visible='legendonly'
			), go.Bar(
				name='New Fossil',
				x=column_labels,
				y=stats['New Fossil Generation (kW)'],
			)
		]
	)
	gen_mix_fig.update_layout(
		xaxis={'type': 'category'},
		title = 'Generation by Technology',
		legend = legend_spec,
		yaxis = {'ticksuffix': ' kW', 'exponentformat': 'none', 'separatethousands': True},
		font = dict(
			family="sans-serif",
			color="black"
		)
	)
	equipment_colors(gen_mix_fig)
	style_chart(gen_mix_fig)
	gen_mix_html = gen_mix_fig.to_html(full_html=False, include_plotlyjs=False, default_height=chart_height)
	# Energy and power need independent scales.
	storage_fig = go.Figure(data=[
		go.Bar(
			name='Existing Storage (kWh)',
			x=column_labels,
			y=stats['Existing Battery Energy Storage (kWh)'],
			visible='legendonly'
		), go.Bar(
			name='New Storage (kWh)',
			x=column_labels,
			y=stats['New Battery Energy Storage (kWh)'],
		)
	])
	storage_fig.update_layout(
		xaxis={'type': 'category'},
		title='Battery Energy Capacity',
		legend=legend_spec,
		yaxis={'ticksuffix': ' kWh', 'exponentformat': 'none', 'separatethousands': True}
	)
	equipment_colors(storage_fig)
	style_chart(storage_fig)
	storage_html = storage_fig.to_html(full_html=False, include_plotlyjs=False, default_height=chart_height)
	# Financial Summary
	money_summary_fig = go.Figure(
		data=[
			go.Bar(
				name = 'Net Present Value',
				x=column_labels,
				y=stats['Net Present Value ($)'],
			), go.Bar(
				name='O+M Costs (Y1 before tax)',
				x=column_labels,
				y=stats['O+M Costs (Yr 1 $ before tax)'],
				visible='legendonly'
			), go.Bar(
				name='CapEx',
				x=column_labels,
				y=stats['CapEx ($)'],
				visible='legendonly'
			), go.Bar(
				name='CapEx After Tax Incentives',
				x=column_labels,
				y=stats['CapEx after Tax Incentives ($)'],
			)
		]
	)
	money_summary_fig.update_layout(
		xaxis={'type': 'category'},
		title = 'Financial Summary',
		legend = legend_spec,
		yaxis = {'tickprefix': "$", 'hoverformat': ',.2f'},
		font = dict(
			family="sans-serif",
			color="black"
		)
	)
	style_chart(money_summary_fig)
	money_summary_html = money_summary_fig.to_html(full_html=False, include_plotlyjs=project_plotlyjs('overview.html'), default_height=chart_height)
	all_html = money_summary_html + cost_breakdown_html + gen_load_html + gen_mix_html + storage_html
	return all_html


def colorby_mgs(omd_path, mg_group_dictionary, critical_loads):
	''' generate a colorby CSV/JSON that works with omf.geo map interface.
	To use, set omd['attachments'] = function JSON output'''
	assert isinstance(omd_path, str)
	assert isinstance(mg_group_dictionary, MappingProxyType)
	assert isinstance(critical_loads, tuple)
	attachments_keys = {
		"coloringFiles": {
			"microgridColoring.csv": {
				"csv": "<content>",
				"colorOnLoadColumnIndex": "1"
			}
		}
	}
	output_csv = io.StringIO()
	writer = csv.writer(output_csv, lineterminator='\n')
	writer.writerow(['bus', 'mg_color', 'crit_color'])
	all_mg_elements = microgridup_control.get_all_mg_elements(None, mg_group_dictionary, omdPath=omd_path)
	all_colorable_elements = get_all_colorable_elements(None, omd_path)
	critical = {name.casefold() for name in critical_loads}
	seen = set()
	for mg_key in mg_group_dictionary:
		all_items = list(all_mg_elements[mg_key])
		for item in all_items:
			critical_binary = 1 if item.casefold() in critical else 0
			writer.writerow([item, mg_key, critical_binary])
			seen.add(item.lower())
	# Reserve a distinct color for unassigned elements even for an island named 0.
	outside = 'Outside microgrids' if '0' in mg_group_dictionary else '0'
	for item in all_colorable_elements:
		name = item.get('bus') if item['!CMD'] == 'setbusxy' else item.get('object').partition('.')[2]
		if name.lower() not in seen:
			writer.writerow([name, outside, 0])
			seen.add(name.lower())
	attachments_keys['coloringFiles']['microgridColoring.csv']['csv'] = output_csv.getvalue()
	return attachments_keys


def get_all_colorable_elements(dss_path, omd_path=None):
	tree = dssConvert.dssToTree(dss_path) if dss_path else dssConvert.omdToTree(omd_path)
	# Exclude line and loadshape classes, not meters such as load.pipeline.
	return [ob for ob in tree if ob['!CMD'] in ('new', 'edit', 'setbusxy')
		and not ob.get('object', '').startswith(('line', 'loadshape.'))]


def _to_float(value, default=0.0):
	try:
		return float(value)
	except (TypeError, ValueError):
		return float(default)


def _to_bool(value):
	if isinstance(value, bool):
		return value
	if isinstance(value, str):
		return value.strip().lower() in ('1', 'true', 'yes', 'on')
	return bool(value)


def _get_outage_feasibility_diagnostics(reopt_folder, kwh_per_gallon=13.105):
	'''
	Return a dictionary of outage feasibility diagnostics if enough input data exists.
	Returns None when data is missing or no outage is configured.
	'''
	all_input_path = f'{reopt_folder}/allInputData.json'
	critical_shape_path = f'{reopt_folder}/criticalLoadShape.csv'
	if not os.path.isfile(all_input_path) or not os.path.isfile(critical_shape_path):
		return None
	with open(all_input_path) as f:
		all_input = json.load(f)
	outage_start_hour = int(_to_float(all_input.get('outage_start_hour', 0), 0))
	outage_duration = int(_to_float(all_input.get('outageDuration', 0), 0))
	if outage_start_hour < 1 or outage_duration <= 0:
		return None
	critical_load_series = pd.read_csv(critical_shape_path, header=None, dtype=float, skip_blank_lines=False)[0]
	outage_critical_load = critical_load_series.iloc[outage_start_hour - 1:outage_start_hour - 1 + outage_duration]
	if len(outage_critical_load) != outage_duration or not np.isfinite(outage_critical_load).all():
		return None
	outage_peak_kw = float(outage_critical_load.max())
	outage_energy_kwh = float(outage_critical_load.sum())
	diesel_max_kw = _to_float(all_input.get('dieselMax', 0.0), 0.0)
	gen_existing_kw = _to_float(all_input.get('genExisting', 0.0), 0.0)
	battery_power_max_kw = _to_float(all_input.get('batteryPowerMax', 0.0), 0.0)
	battery_energy_cap_kwh = _to_float(all_input.get('batteryCapacityMax', 0.0), 0.0)
	fuel_available_gal = _to_float(all_input.get('fuelAvailable', 0.0), 0.0)
	diesel_only_runs_during_outage = _to_bool(all_input.get('dieselOnlyRunsDuringOutage', False))
	# REopt uses total battery ratings and incremental generator ratings.
	firm_power_cap_kw = diesel_max_kw + gen_existing_kw + battery_power_max_kw
	remaining_energy_after_battery_kwh = max(0.0, outage_energy_kwh - battery_energy_cap_kwh)
	required_fuel_gal = 0.0 if kwh_per_gallon <= 0 else (remaining_energy_after_battery_kwh / kwh_per_gallon)
	power_bound_violated = outage_peak_kw > firm_power_cap_kw
	fuel_bound_violated = diesel_only_runs_during_outage and required_fuel_gal > fuel_available_gal
	return {
		'outage_peak_kw': outage_peak_kw,
		'outage_energy_kwh': outage_energy_kwh,
		'firm_power_cap_kw': firm_power_cap_kw,
		'battery_energy_cap_kwh': battery_energy_cap_kwh,
		'remaining_energy_after_battery_kwh': remaining_energy_after_battery_kwh,
		'required_fuel_gal': required_fuel_gal,
		'fuel_available_gal': fuel_available_gal,
		'power_bound_violated': power_bound_violated,
		'fuel_bound_violated': fuel_bound_violated,
		'kwh_per_gallon_assumed': kwh_per_gallon
	}


def check_each_mg_for_reopt_error(MICROGRIDS, logger):
	for mg in MICROGRIDS:
		path = f'reopt_{mg}/results.json'
		if os.path.isfile(path):
			try:
				with open(path) as file:
					results = json.load(file)
				messages = results.get('Messages', {})
				error_message_list = messages.get('errors', [])
				warning_message_list = messages.get('warnings', [])
				status = results.get('status')
			except (OSError, ValueError, AttributeError):
				logger.warning(f'Could not read REopt results in {path}.')
				continue
			# This runs on any project failure, including after other islands succeeded.
			# A time limit alone says nothing about feasibility. _check_solution
			# separately validates each incumbent before it can be used.
			if isinstance(status, str) and status in microgridup_design.SOLUTION_STOPS and not (error_message_list or warning_message_list):
				continue
			if status == 'error' and isinstance(error_message_list, list):
				error_message_list = [microgridup_design._reopt_baseline_error(f'reopt_{mg}', error) or error
					for error in error_message_list]
			if isinstance(status, str) and status and status not in microgridup_design.SOLUTION_STOPS:
				logger.warning(f'REopt status in folder reopt_{mg}: {status}')
				print(f'REopt status in folder reopt_{mg}: {status}')
				try:
					diagnostics = _get_outage_feasibility_diagnostics(f'reopt_{mg}')
				except (OSError, ValueError, TypeError, AttributeError, OverflowError):
					# An interrupted run can leave incomplete input files as well.
					diagnostics = None
				if diagnostics and (diagnostics['power_bound_violated'] or diagnostics['fuel_bound_violated']):
					diagnostic_lines = [
						f'Outage estimates for reopt_{mg} exclude solar and wind production. These estimates alone cannot establish infeasibility.'
					]
					if diagnostics['power_bound_violated']:
						diagnostic_lines.append(
							'Power bound exceeded: outage peak critical load '
							f'({diagnostics["outage_peak_kw"]:.2f} kW) > firm dispatchable cap '
							f'({diagnostics["firm_power_cap_kw"]:.2f} kW, calculated as dieselMax + genExisting + batteryPowerMax).'
						)
					if diagnostics['fuel_bound_violated']:
						diagnostic_lines.append(
							'Fuel bound exceeded: outage critical energy '
							f'({diagnostics["outage_energy_kwh"]:.2f} kWh) minus battery energy cap '
							f'({diagnostics["battery_energy_cap_kwh"]:.2f} kWh) leaves '
							f'{diagnostics["remaining_energy_after_battery_kwh"]:.2f} kWh for diesel, '
							f'requiring about {diagnostics["required_fuel_gal"]:.2f} gal '
							f'(assumed {diagnostics["kwh_per_gallon_assumed"]:.1f} kWh/gal) while fuelAvailable is '
							f'{diagnostics["fuel_available_gal"]:.2f} gal.'
						)
					diagnostic_msg = ' '.join(diagnostic_lines)
					print(diagnostic_msg)
					logger.warning(diagnostic_msg)
			if error_message_list:
				print(f'Error in REopt folder reopt_{mg}: {error_message_list}')
				logger.warning(f'Error in REopt folder reopt_{mg}: {error_message_list}')
			if warning_message_list:
				print(f'Warning in REopt folder reopt_{mg}: {warning_message_list}')
				logger.warning(f'Warning in REopt folder reopt_{mg}: {warning_message_list}')
			if not error_message_list and not warning_message_list:
				logger.warning(f'No error or warning messages returned in REopt folder reopt_{mg}.')
				print(f'No error or warning messages returned in REopt folder reopt_{mg}.')
		else:
			print(f'An Exception occured but results.json in REopt folder reopt_{mg} does not exist.')
			logger.warning(f'An Exception occured but results.json in REopt folder reopt_{mg} does not exist.')


def get_immutable_dict(data):
	'''
	Get an immutable copy of the data. Functions later in the call stack shouldn't need to modify the data. They should only need to read pieces of it
	to write some output. Working with an immutable dict is a way to maintain sanity as it gets passed around among all of our functions. This
	function is recommended, but is not required (i.e. it could be commented-out and ignored completely)

	:param data: all of the data we need to run our model
	:type data: dict
	:return: an immutable proxy to the data
	:rtype: MappingProxyType
	'''
	assert isinstance(data, dict)
	data_copy = copy.deepcopy(data)
	def dfs_helper(d):
		'''
		Use DFS to make all nested dicts and lists immutable
		'''
		stack = []
		stack.append((None, None, d))
		while len(stack) > 0:
			mutable_obj = stack[len(stack) - 1][2]
			if isinstance(mutable_obj, dict):
				for k, v in mutable_obj.items():
					if isinstance(v, dict) or isinstance(v, list):
						stack.append((mutable_obj, k, v))
			elif isinstance(mutable_obj, list):
				for idx in range(len(mutable_obj)):
					v = mutable_obj[idx]
					if isinstance(v, dict) or isinstance(v, list):
						stack.append((mutable_obj, idx, v))
			if mutable_obj == stack[len(stack) - 1][2]:
				parent, k, v = stack.pop()
				if parent is None:
					# - I assume that the outermost data structure will always be a dict, not a list
					return MappingProxyType(v)
				else:
					if isinstance(v, list):
						parent[k] = tuple(v)
					elif isinstance(v, dict):
						parent[k] = MappingProxyType(v)
	return dfs_helper(data_copy)


def _prepare_load_files(upload, directory, logger):
	'''Keep the uploaded meter readings intact and start every run with a fresh working copy.'''
	original = Path(directory, 'loads_original.csv')
	working = Path(directory, 'loads.csv')
	# Old clients can send the working filename when reusing an existing upload.
	if Path(upload).resolve() != working.resolve() or not original.is_file():
		_copy_files_from_uploads_into_model_dir(upload, str(original), logger)
	shutil.copyfile(original, working)


def _copy_files_from_uploads_into_model_dir(src_filepath, dst_filepath, logger):
	'''
	:param src_filepath: the filepath of the src file (i.e. a file in /uploads)
	:type src_filepath: str
	:param dst_path: the filepath of the dst file (i.e. a file in a model directory)
	:type dst_filepath: str
	:param logger: a logger
	:type logger: Logger
	:rtype: None
	'''
	assert isinstance(src_filepath, str)
	assert isinstance(dst_filepath, str)
	assert isinstance(logger, logging.Logger)
	try:
		shutil.copyfile(src_filepath, dst_filepath)
	except shutil.SameFileError:
		dst_filename = dst_filepath.split('/')[-1]
		print(f'Rerunning existing project. "{dst_filename}" not moved.')
		logger.warning(f'Rerunning existing project. "{dst_filename}" file not moved.')


def _tests():
	from tests.smoke_legacy import check_legacy
	return check_legacy()


if __name__ == '__main__':
	_tests()