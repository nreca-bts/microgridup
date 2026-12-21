import calendar
import csv
import json, multiprocessing, os, platform, shutil, datetime, time, markdown, re, traceback
import math
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from subprocess import Popen
from urllib.parse import urlsplit
from matplotlib import pyplot as plt
import networkx as nx
from flask_httpauth import HTTPBasicAuth
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from flask import Flask, Request, g, request, redirect, render_template, jsonify, url_for, send_from_directory, Blueprint
from omf import geo
from omf.solvers.opendss import dssConvert
from microgridup_gen_mgs import partition_omd, form_microgrids, form_mg_groups, move_switches_off_sets, get_count_partitions, get_bottom_up_missing_counts, SwitchNotFoundError, CycleDetectedError, InsufficientBranchPointsError
# from microgridup_gen_mgs import new_nx_group_branch # Add to above imports when transitioning to new_nx_group_branch().
import microgridup_validation
import microgridup_progress as progress
from microgridup_study import build_info
import microgridup
from microgridup_hosting_cap import editor_snapshot, service_requirements

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16 MB
app.config['MAX_FORM_MEMORY_SIZE'] = 16 * 1024 * 1024  # 16 MB

def _editor_imports():
	# A deployment can change the exports used by an already cached module.
	# Cover relative imports as well as the modules imported by the page.
	root = Path(app.static_folder)
	imports = {}
	for path in sorted((root / 'js/components').rglob('*.js')):
		url = '/static/' + path.relative_to(root).as_posix()
		imports[url] = url + '?v=' + sha256(path.read_bytes()).hexdigest()[:16]
	return imports


app.jinja_env.globals['editor_imports'] = _editor_imports()


'''Set error handlers.'''
@app.errorhandler(ValueError) # Helpful for unexpected Python function errors.
def handle_value_error(error):
	response = jsonify(message=str(error), error=error.__class__.__name__)
	response.status = 400
	return response

@app.errorhandler(InsufficientBranchPointsError)
def handle_insufficient_branch_points_error(error):
	response = jsonify(message=str(error), error=error.__class__.__name__)
	response.status_code = 422
	return response

@app.errorhandler(SwitchNotFoundError)
def handle_switch_not_found_error(error):
	response = jsonify(message=str(error), error=error.__class__.__name__)
	response.status_code = 422
	return response

@app.errorhandler(CycleDetectedError)
def handle_cycle_detected_error(error):
	response = jsonify(message=str(error), error=error.__class__.__name__)
	response.status_code = 422
	return response

@app.errorhandler(400)
@app.errorhandler(405) # A route asked with a method it doesn't take, such as a GET of /delete/<project>, which takes only a POST.
@app.errorhandler(413)
def bad_request(error):
	response = jsonify(message=str(error), error=error.__class__.__name__)
	response.status_code = error.code
	return response

@app.errorhandler(404)
def not_found(error):
    response = jsonify(message=str(error), error=error.__class__.__name__)
    response.status_code = 404
    return response

@app.errorhandler(500)
def internal_server_error(error):
	response = jsonify(message=str(error), error=error.__class__.__name__)
	response.status_code = 500
	return response

@app.errorhandler(Exception) # Should catch any unexpected errors.
def handle_unexpected_error(error):
	traceback.print_exc()
	response = jsonify(message=f'Unexpected server error of type {error.__class__.__name__}')
	response.status_code = 500
	return response

# - Use blueprints to add additional static directories
# - data_dir_blueprint serves the model results of data/projects/ at /data/projects/. It serves nothing else of data/, so the users file at
#   data/static/users.json can't be read through it
data_dir_blueprint = Blueprint('data_dir_blueprint', __name__, static_folder='data/projects', static_url_path='/data/projects')
app.register_blueprint(data_dir_blueprint)

# The playbook's relative image links resolve to /media/ beside /doc.
doc_blueprint = Blueprint('doc_blueprint', __name__, static_folder='docs/microgridup-playbook/media')
@doc_blueprint.route('/doc', methods=['GET'])
def doc():
	readme = (Path(doc_blueprint.static_folder).parent / 'README.md').read_text(encoding='utf-8')
	# The README has a hand-written contents list for GitHub. Let Markdown build
	# the sidebar and article together so repeated headings get matching IDs.
	readme = re.sub(r'^## Table of Contents\n.*?(?=^## )', '', readme, count=1, flags=re.M | re.S)
	md = markdown.Markdown(extensions=['toc', 'sane_lists'], extension_configs={'toc': {'toc_depth': '2-4'}})
	article = md.convert(readme)
	return render_template('template_help.html', article=article, contents=md.toc)
app.register_blueprint(doc_blueprint)

users = {} # if blank then no authentication.
users_path = f'{microgridup.MGU_DIR}/data/static/users.json'
if os.path.exists(users_path):
	user_json = json.load(open(users_path))
	users = {k:generate_password_hash(user_json[k]) for k in user_json}

auth = HTTPBasicAuth()

# authenticate every request if user json available.
@app.before_request
@auth.login_required
def before_request_func():
	pass #print("Performing Authentication")

@auth.verify_password
def verify_password(username, password):
	if users != {}:
		if username in users and check_password_hash(users.get(username), password):
			return username
	else:
		return username
	
def _pending(project):
	"""A replacement report lives on the same filesystem as the published one."""
	return project.parent / '.runs' / project.name


def _attempt(project):
	pending = _pending(project)
	return pending if pending.is_dir() else project


def _prepare_original(project, directory, data):
	"""Only a launched worker can replace the upload and its import notes."""
	staged = f'{microgridup.MGU_DIR}/uploads/BASE_DSS_{project.name}'
	if data['BASE_DSS'] == staged:
		_copy_upload_files(directory, staged)
	elif project != directory:
		for name in ('circuit_original.dss', 'circuit_original.zip', microgridup.IMPORT_WARNING_FILE):
			if (project / name).is_file():
				shutil.copyfile(project / name, directory / name)


def _run_in_staging(data, *, project, directory, retry_source=None, retry_limits=None):
	# Only the isolated solver and its children use this root. File inputs point
	# at the version selected in the editor or at newly staged uploads.
	# A stopped copy can leave the previous meters beside a new circuit.
	# main clears this only after installing every selected source file.
	(directory / microgridup.INPUTS_PENDING).touch()
	_prepare_original(retry_source or project, directory, data)
	microgridup.PROJ_DIR = str(directory.parent)
	if retry_source == directory:
		import microgridup_resume
		with microgridup_resume.stage(directory, retry_limits):
			microgridup.main(data)
		return
	microgridup.main(data)


def _previous(project):
	return project.parent / '.previous' / project.name


def _restore_interrupted_publish(project):
	"""Under the project lock, recover an interrupted pair of directory renames."""
	previous = _previous(project)
	if previous.is_dir():
		if project.exists():
			shutil.rmtree(previous)
		else:
			previous.rename(project)


def _recover_report(project):
	"""Recover on first access after a server restart, never during a live swap."""
	if project.exists() or not _previous(project).is_dir():
		return
	import fcntl
	uploads = Path(microgridup.MGU_DIR) / 'uploads'
	uploads.mkdir(exist_ok=True)
	with (uploads / f'.project-{project.name}').open('ab') as lock:
		try:
			fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError:
			return
		_restore_interrupted_publish(project)


def _publish_report(project, directory):
	"""Swap complete reports under the project lock. Roll back even on I/O errors."""
	saved = directory / 'allInputData.json'
	inputs = json.loads(saved.read_text())
	for key in ('BASE_DSS', 'LOAD_CSV', 'OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV'):
		if inputs.get(key):
			inputs[key] = str(project / Path(inputs[key]).name)
	saved.write_text(json.dumps(inputs, indent=4))
	(directory / 'view_inputs.html').write_text(microgridup._render_input_report(inputs, directory))
	_swap_report(project, directory)


def _swap_report(project, directory):
	"""Publish a staged report under the project lock, preserving the last good copy."""
	previous = _previous(project)
	previous.parent.mkdir(exist_ok=True)
	project.rename(previous)
	try:
		directory.rename(project)
	except BaseException:
		previous.rename(project)
		raise
	# An interrupted cleanup can be retried on the next write.
	shutil.rmtree(previous, ignore_errors=True)


def _run_project(data, retry_source=None, retry_limits=None):
	from functools import partial
	project = Path(microgridup.PROJ_DIR, data['MODEL_DIR'])
	_restore_interrupted_publish(project)
	pending = _pending(project)
	if pending.is_dir() and pending != retry_source:
		shutil.rmtree(pending)
	# A failed first run still needs editable inputs. With a completed report,
	# keep the entire prior study available until its replacement succeeds.
	directory = pending if (project / 'output_final.html').is_file() else project
	directory.mkdir(parents=True, exist_ok=True)
	# A failure during publication can leave an unpublished final page behind.
	# Such a page cannot be evidence of a successful retry.
	if directory == retry_source:
		(directory / 'output_final.html').unlink(missing_ok=True)
	progress.clear_markers(directory)
	solver = partial(_run_in_staging, project=project, directory=directory, retry_source=retry_source, retry_limits=retry_limits)
	try:
		result = progress.supervise(directory, solver, data)
		if result == 'complete' and directory != project:
			_publish_report(project, directory)
	except Exception:
		(directory / '0crashed.txt').touch()
		with (directory / 'logs.log').open('a') as log:
			traceback.print_exc(file=log)
		raise


class _ProjectRun:
	"""Keep the same project lock across Process.start(), including on macOS spawn."""
	def __init__(self, lock):
		self.lock = lock

	def __getstate__(self):
		return multiprocessing.reduction.DupFd(self.lock.fileno())

	def __setstate__(self, fd):
		self.lock = os.fdopen(fd.detach(), 'ab')

	def __call__(self, data, retry_source=None, retry_limits=None):
		with self.lock:
			try:
				_run_project(data, retry_source, retry_limits)
			finally:
				self.lock.truncate(0)


@app.before_request
def _reserve_projects():
	"""Exclude concurrent writes before a request can replace staged files."""
	if request.method == 'OPTIONS':
		return
	if request.endpoint in ('run', 'uploadDss', 'wizard_to_dss'):
		names = [request.form['MODEL_DIR']]
	elif request.endpoint in ('delete', 'refresh_report'):
		names = [request.view_args['project']]
	elif request.endpoint in ('duplicate', 'rename'):
		names = [request.json.get('project'), request.json.get('new_name')]
	else:
		return

	# The server runs on Unix, including in Docker on Windows. Leave lock files
	# in place so every Gunicorn worker locks the same inode. A crashed worker
	# releases its descriptor even if it never removed 0running.txt.
	import fcntl
	uploads = Path(f'{microgridup.MGU_DIR}/uploads')
	uploads.mkdir(exist_ok=True)
	g.project_locks = {}
	for name in names:
		if not isinstance(name, str) or not name or name.startswith('.') or Path(name).name != name:
			raise ValueError('Invalid project name.')
		if name in g.project_locks:
			continue
		lock = (uploads / f'.project-{name}').open('ab')
		g.project_locks[name] = lock
		try:
			fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
			lock.truncate(0)  # Discard any launch flag left by a killed worker.
			_restore_interrupted_publish(Path(microgridup.PROJ_DIR, name))
		except BlockingIOError:
			return jsonify(message=f'Project "{name}" is busy. Wait until it finishes before changing it.'), 409


@app.teardown_request
def _release_projects(error):
	# Only close our copy. Explicitly unlocking it would release the worker's lock.
	for lock in g.pop('project_locks', {}).values():
		lock.close()


@app.route('/get_logs/<model_name>')
def get_logs(model_name):
	project = Path(microgridup.PROJ_DIR, model_name)
	directory = _attempt(project)
	if _project_status(project) == 'starting':
		return jsonify(logs=[], offset=0, file_id='', reset=True) if 'offset' in request.args else jsonify(logs=[])
	if 'offset' in request.args:
		return jsonify(progress.log_page(directory, request.args))
	try:
		with (directory / 'logs.log').open(errors='replace') as log:
			return jsonify(logs=[progress.log_line(line) for line in log])
	except FileNotFoundError:
		return jsonify(logs=[])


@app.route('/cancel/<project>', methods=['POST'])
def cancel_project(project):
	if not re.fullmatch('[a-z0-9-]+', project):
		raise ValueError('Invalid project name.')
	return progress.cancel(_attempt(Path(microgridup.PROJ_DIR, project)), (request.get_json(silent=True) or {}).get('run_id'))


def _inputs_ready(directory):
	return (directory / 'allInputData.json').is_file() and not (directory / microgridup.INPUTS_PENDING).exists()


def _saved_inputs(directory):
	"""The project list and run log remain useful even after a failed save."""
	if not _inputs_ready(directory):
		return {}
	try:
		data = json.loads((directory / 'allInputData.json').read_text())
	except (ValueError, OSError):
		return {}
	return data if isinstance(data, dict) else {}


def _saved_form(directory, target=None):
	"""Read both the stored JSON and its form representation for edit or copy.

	A partially saved object can still describe a project on the home page,
	but the editor needs the partitions and usable input paths.
	"""
	inputs = _saved_inputs(directory)
	if not isinstance(inputs.get('MICROGRIDS'), dict):
		return {}, {}
	lines = inputs.get('FAULTED_LINES', [])
	if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
		return {}, {}
	for field in ('BASE_DSS', 'LOAD_CSV', 'OUTAGE_CSV', 'ADDITIONAL_LOADSHAPE_CSV'):
		if inputs.get(field) is not None and not isinstance(inputs[field], str):
			return {}, {}
		if target is not None and inputs.get(field):
			inputs[field] = str(target / Path(inputs[field]).name)
	if target is not None:
		inputs['MODEL_DIR'] = target.name
	try:
		form = microgridup._form_inputs(inputs, directory)
	except (AttributeError, TypeError, ValueError):
		# An incomplete nested island, REopt settings or encoded wizard
		# cannot be decoded. Do not write the editor defaults to the copy.
		return {}, {}
	return inputs, form


def _saved_load_name(directory):
	"""Edit and Run must use the same pre-growth meters, including for legacy studies."""
	return 'loads_original.csv' if (directory / 'loads_original.csv').is_file() else 'loads.csv'


def _input_revision(directory):
	"""Identify the saved attempt even if two runs have the same CREATION_DATE."""
	if not _inputs_ready(directory):
		return None
	# main replaces allInputData.json atomically. Also notice file replacements
	# without hashing a full year of every meter on each editor request.
	files = []
	for name in ('allInputData.json', 'circuit.dss', _saved_load_name(directory), 'outages.csv', 'additional_loadshape.csv'):
		try:
			stat = (directory / name).stat()
		except FileNotFoundError:
			continue
		files.append((name, stat.st_ino, stat.st_mtime_ns, stat.st_size))
	return sha256(str((directory, files)).encode()).hexdigest()


def _retry_form(directory, status):
	"""Offer a retry only for a stopped attempt with its own saved inputs."""
	if status not in ('crashed', 'cancelled', 'interrupted'):
		return {}
	revision = _input_revision(directory)
	_, form = _saved_form(directory)
	if form.get('MODEL_DIR') != directory.name or not form.get('MICROGRIDS'):
		return {}
	for key, name in [('BASE_DSS', 'circuit.dss'), ('LOAD_CSV', 'loads_original.csv'),
			('OUTAGE_CSV', 'outages.csv'), ('ADDITIONAL_LOADSHAPE_CSV', 'additional_loadshape.csv')]:
		if key in ('BASE_DSS', 'LOAD_CSV') or form.get(key):
			if not (directory / name).is_file():
				return {}
			form[key] = str(directory / name)
	form['retry_revision'] = revision
	return form


@app.before_request
def _select_editor_version():
	"""Pin all editor requests to one version. Writers already hold the project lock."""
	revision = request.args.get('retry', request.args.get('edit'))
	if revision is None:
		return
	if request.endpoint == 'rename':
		name = request.json['project']
	elif request.endpoint == 'rfile':
		name = request.view_args['project']
	elif request.endpoint in ('run', 'uploadDss', 'wizard_to_dss'):
		name = request.form['MODEL_DIR']
	elif request.endpoint in ('getLoadsFromExistingFile', 'previewOldPartitions', 'has_cycles'):
		name = request.json['MODEL_DIR']
	elif request.endpoint in ('getPartitionCounts', 'previewPartitions'):
		name = request.json['modelDir']
	else:
		return
	if not isinstance(name, str) or not re.fullmatch('[a-z0-9-]+', name):
		raise ValueError('Invalid project name.')
	project = Path(microgridup.PROJ_DIR, name)
	if 'retry' not in request.args:
		if revision != _input_revision(project):
			return jsonify(message='Saved inputs changed since you opened this project. Your edits are still here. '
				'Open the latest project in another tab to compare before running.'), 409
		return
	status = _project_status(project)
	source = _attempt(project)
	if status not in ('crashed', 'cancelled', 'interrupted') or revision != _input_revision(source):
		return jsonify(message='This attempt has changed. Reopen the project to review its latest settings and files.'), 409
	g.retry_source = source


def _editor_directory(name):
	return g.get('retry_source') or Path(microgridup.PROJ_DIR, name)


def list_projects():
	root = Path(microgridup.PROJ_DIR)
	for previous in (root / '.previous').glob('*'):
		if previous.is_dir():
			_recover_report(root / previous.name)
	projects, project_timestamps, project_descriptions = [], {}, {}
	for folder in Path(microgridup.PROJ_DIR).iterdir():
		if folder.name.startswith('.') or not folder.is_dir():
			continue
		projects.append(folder.name)
		data = _saved_inputs(folder)
		if data.get('DESCRIPTION'):
			project_descriptions[folder.name] = data['DESCRIPTION']
		if data.get('CREATION_DATE'):
			try:
				project_timestamps[folder.name] = datetime.datetime.strptime(data['CREATION_DATE'], '%Y-%m-%d %H:%M:%S')
			except (TypeError, ValueError):
				continue
	return projects, project_timestamps, project_descriptions


@app.route('/project_statuses')
def project_statuses():
	'''Read all project markers without loading the project data again.'''
	# A finished report stays comparable and refreshable while a later attempt of the project fails, is cancelled or runs
	return jsonify({folder.name: {'status': _project_status(folder), 'finished': _published(folder)}
		for folder in Path(microgridup.PROJ_DIR).iterdir() if not folder.name.startswith('.') and folder.is_dir()})


@app.route('/')
def home():
	projects, project_timestamps, project_descriptions = list_projects()
	return render_template('template_home.html', version=build_info()['version'], projects=projects, project_timestamps=project_timestamps, project_descriptions=project_descriptions)

@app.get('/compare')
def compare_projects():
	from microgridup_compare import compare, comparison_csv
	names = [request.args.get(key, '') for key in ('baseline', 'alternative')]

	def problem(message, status=409):
		return render_template('template_compare.html', problem=message), status

	if names[0] == names[1] or any(not re.fullmatch('[a-z0-9-]+', name) for name in names):
		return problem('Choose two different finished projects.', 400)
	paths = [Path(microgridup.PROJ_DIR, name) for name in names]
	# A later attempt of a study runs in .runs and does not change its finished report until it succeeds
	if any(path.is_symlink() or not _published(path) for path in paths):
		return problem('Both projects must have finished. Check the latest status on Home.')
	revisions = [_input_revision(path) for path in paths]
	try:
		results = compare(paths, [_saved_inputs(path) for path in paths])
	except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError, csv.Error):
		# A rerun that succeeds, or a report refresh, replaces the project folder with two renames, so a file can be missing for a
		# moment. A changed revision of the saved inputs says so
		if any(_input_revision(path) != version for path, version in zip(paths, revisions)):
			return problem('A project changed while the comparison loaded. Choose the projects again.')
		return problem('A saved study has incomplete or inconsistent results. Open each report to review the saved files.')
	if any(not version or _input_revision(path) != version or not _published(path)
			for path, version in zip(paths, revisions)):
		return problem('A project changed while the comparison loaded. Choose the projects again.')
	revision = sha256(''.join(revisions).encode()).hexdigest()
	download = request.args.get('download')
	if download in ('comparison', 'changed-starts'):
		if request.args.get('revision', revision) != revision:
			return problem('A saved study changed. Reload the comparison before downloading.')
		if download == 'changed-starts' and 'reason' in results['starts']:
			return problem(results['starts']['reason'])
		return app.response_class(comparison_csv(results, download), mimetype='text/csv',
			headers={'Content-Disposition': f'attachment; filename="{download}.csv"'})
	return render_template('template_compare.html', revision=revision, **results)


@app.route('/healthcheck')
def healthcheck():
	from microgridup_readiness import check_image, NotReady
	try:
		check_image(app)
	except NotReady as error:
		return jsonify(status='unavailable', failed_check=str(error), **build_info()), 503
	return jsonify(status="running", **build_info())

@app.route('/rfile/<project>/<filename>')
def rfile(project, filename):
	# - A file of a project comes only from that project's folder. A project name like ".." would name a folder outside the projects folder, so it
	#   is refused before the folder is built from it
	microgridup_validation.raise_for_invalid_project_name(project)
	return send_from_directory(_editor_directory(project), filename)
	
@app.route('/rfile/<project>/<subfolder>/<filename>')
def rnested_file(project, subfolder, filename):
	# - The subfolder and the file name are joined as one path below the project's folder, so that send_from_directory() refuses a subfolder like
	#   ".." that leaves the project's folder, as it refuses such a file name
	microgridup_validation.raise_for_invalid_project_name(project)
	return send_from_directory(os.path.join(microgridup.PROJ_DIR, project), f'{subfolder}/{filename}')

def _starting_run(directory):
	"""The GUI handed off this project, but main has not published its run marker."""
	try:
		with (Path(microgridup.MGU_DIR) / 'uploads' / f'.project-{directory.name}').open('rb') as lock:
			if lock.read() != b'run':
				return False
			# An upload or duplicate holds an unmarked lock. A failed launch
			# can leave a flag behind but cannot keep its lock after exit.
			import fcntl
			try:
				fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
			except BlockingIOError:
				return True
	except FileNotFoundError:
		pass
	return False


def _project_status(directory):
	_recover_report(directory)
	attempt = _attempt(directory)
	state = progress.status(attempt)
	if state in ('in_progress', 'cancelling'):
		return state
	if _starting_run(directory):
		return 'starting'
	if state:
		return state
	if attempt != directory:
		# The supervisor disappeared before publishing a complete report.
		return 'interrupted'
	if not directory.is_dir():
		return None
	if (directory / '0running.txt').is_file():
		return 'in_progress'
	if (directory / 'output_final.html').is_file():
		return 'complete'
	return 'incomplete'


def _published(directory):
	"""Tell whether the project folder holds a finished report, whatever a later attempt is doing.

	A rerun works in .runs and replaces the project folder only after it succeeds, so a failed, cancelled or running rerun leaves the
	finished report in place. The folder's own markers decide, the way _project_status judges a project without such an attempt.
	"""
	_recover_report(directory)
	if progress.status(directory) or (directory / '0running.txt').is_file():
		return False
	return (directory / 'output_final.html').is_file()


@app.route('/load/<project>')
def load(project):
	directory = Path(microgridup.PROJ_DIR, project)
	status = _project_status(directory)
	if status is None:
		return 'Project not found.', 404
	if status == 'complete':
		return redirect(f'/data/projects/{project}/output_final.html')
	attempt = _attempt(directory)
	inputs = {} if status == 'starting' else _saved_inputs(attempt)
	page = render_template('template_in_progress.html', model_name=project, in_data=inputs,
		hints=progress.failure_hints(attempt, inputs) if status == 'crashed' else [],
		can_retry=bool(_retry_form(attempt, status)),
		status=status, crashed=status == 'crashed', has_previous=(directory / 'output_final.html').is_file() and (status == 'starting' or _pending(directory).is_dir()))
	return (page, 409) if status == 'incomplete' else page


@app.route('/check_status/<project>')
def check_status(project):
	status = _project_status(Path(microgridup.PROJ_DIR, project))
	if status is None:
		return jsonify(message='Project not found.'), 404
	if status == 'complete':
		return jsonify(status=status, url=f'/data/projects/{project}/output_final.html')
	payload = {'status': 'in_progress' if status == 'starting' else status}
	if status in ('in_progress', 'cancelling'):
		attempt = _attempt(Path(microgridup.PROJ_DIR, project))
		run_id = progress.run_id(attempt)
		if run_id:
			payload.update(run_id=run_id, inputs_ready=_inputs_ready(attempt), **progress.activity(attempt))
	elif status in ('crashed', 'cancelled', 'interrupted'):
		islands = progress.stopped_islands(_attempt(Path(microgridup.PROJ_DIR, project)))
		if islands:
			payload['islands'] = islands
	return jsonify(payload)


@app.route('/retry/<project>')
def retry(project):
	directory = Path(microgridup.PROJ_DIR, project)
	status = _project_status(directory)
	attempt = _attempt(directory)
	form = _retry_form(attempt, status)
	if not form:
		return 'This attempt is no longer available. Reopen the project to check its status.', 409
	limits = progress.retry_limits(attempt, form) if status == 'crashed' else {}
	return render_template('template_new.html', in_data=form, iframe_mode=False, editing=True, retry_limits=limits)


@app.route('/edit/<project>')
def edit(project):
	project_dir = Path(microgridup.PROJ_DIR, project)
	if not (project_dir / 'allInputData.json').is_file():
		return 'No saved project inputs were found.', 404
	revision = _input_revision(project_dir)
	_, in_data = _saved_form(project_dir)
	if not revision or not in_data:
		return 'The saved project inputs are incomplete or unreadable.', 409
	in_data['edit_revision'] = revision
	load_file = _saved_load_name(project_dir)
	in_data['LOAD_CSV'] = load_file if (project_dir / load_file).is_file() else None
	if load_file == 'loads.csv' and (
		in_data.get('LOAD_GROWTH_PERCENT') or in_data.get('LOAD_GROWTH_SPECIFIC') or in_data.get('ADDITIONAL_LOADSHAPE_CSV')
	):
		# Legacy projects saved only the adjusted profile. It cannot be reliably inverted.
		in_data['legacy_adjusted_loads'] = True
		in_data['LOAD_GROWTH_PERCENT'] = 0
		in_data['LOAD_GROWTH_SPECIFIC'] = {}
	return render_template('template_new.html', in_data=in_data, iframe_mode=False, editing=True)


@app.post('/delete/<project>')
def delete(project):
	# - Only a page of this app may delete a project. A browser says where a request comes from in two headers that a page cannot set. On a
	#   secure address it sends Sec-Fetch-Site, which is "same-origin" only for a request from a page of this app, also behind a proxy that
	#   changes the Host header. Without it the browser's Origin header, the site of the page that sent the POST, must name the host the
	#   request went to. A request with neither header is refused too, before anything is deleted
	site = request.headers.get('Sec-Fetch-Site')
	from_this_app = site == 'same-origin' if site else urlsplit(request.headers.get('Origin', '')).netloc == request.host
	if not from_this_app:
		return jsonify(message=f'The project "{project}" was not deleted. Delete it from the Home page of MicrogridUP.'), 403
	full_path = f'{microgridup.PROJ_DIR}/{project}'
	if os.path.exists(full_path) and os.path.isdir(full_path):
		shutil.rmtree(full_path)
		pending = _pending(Path(full_path))
		if pending.is_dir():
			shutil.rmtree(pending)
	else:
		return 'Directory does not exist or is not a directory.'
	return redirect(url_for('home'))

@app.route('/new')
def new_gui():
	root = Path(app.static_folder)
	default_in = json.loads((root / 'project_defaults.json').read_text())
	# Our load files have exactly 8,760 hours. The user can supply the actual study year.
	year = datetime.date.today().year - 1
	default_in['REOPT_INPUTS']['year'] = year - int(calendar.isleap(year))
	default_in['TEST_CRITICAL_LOADS'] = json.loads((root / 'lehigh_3mg_inputs.json').read_text())['CRITICAL_LOADS']
	return render_template('template_new.html', in_data=default_in, iframe_mode=False, editing=False)

@app.get('/test-files/<filename>')
def test_file(filename):
	# The production projects directory is a volume and may have no examples.
	if filename not in ('lehigh_load.csv', 'lehigh_base_phased.dss'):
		return jsonify(message='Unknown test file.'), 404
	return send_from_directory(Path(app.root_path) / 'tests' / 'fixtures', filename, as_attachment=True)


def _running(directory):
	"""Tell whether a run is writing to this folder, judged the way _project_status judges it.

	A GUI run holds the lock of .mgu-run. A run of microgridup.main() from Python marks the folder only with 0running.txt. A GUI run
	that was killed leaves .mgu-run and 0running.txt behind, and progress.status calls it interrupted, so those stale markers are not a run.
	"""
	state = progress.status(directory)
	return state in ('in_progress', 'cancelling') or (not state and (directory / '0running.txt').is_file())


def _stage_named_project(source, staged, target, rename):
	"""Build the new project and links without writing to the original report."""
	from microgridup_reports import _stage_file
	model_name, new_name = source.name, target.name
	# Link large, unchanged results during a rename. Write the three documents
	# containing the project name separately, so a failed edit is harmless.
	def skip_metadata(folder, files):
		return {'allInputData.json', 'output_final.html', 'view_inputs.html'} if Path(folder) == source else set()

	inputs, form = _saved_form(source, target)
	if not inputs:
		return jsonify(message='The saved project inputs are incomplete or unreadable.'), 409
	if rename:
		shutil.copytree(source, staged, ignore=skip_metadata, copy_function=_stage_file, symlinks=True)
	else:
		shutil.copytree(source, staged)
	# A run of microgridup.main() from Python takes no project lock and can start during the copy. The markers of a killed run are no run
	if _running(staged) or _running(source):
		return jsonify(message='The project started running. Try again later.'), 409
	(staged / 'allInputData.json').write_text(json.dumps(inputs, indent=4))
	# A failed run may have saved inputs but no reports yet.
	report = staged / 'output_final.html'
	if (source / 'output_final.html').is_file():
		html = (source / 'output_final.html').read_text(encoding='utf-8')
		for template in ('<title>MicrogridUP &raquo; {}</title>',
			'<span class="span--sectionTitle">MicrogridUp &raquo; {} &raquo;</span>',
			'<span class="span--sectionTitle">MicrogridUP &raquo; {} &raquo;</span>',
			'href="/edit/{}"', '/rfile/{}/'):
			html = html.replace(template.format(model_name), template.format(new_name))
		report.write_text(html, encoding='utf-8')
		# The project name may also be a meter, a technology or an island.
		# Re-render the inputs instead of renaming every matching string.
		view = render_template('template_new.html', in_data=form, iframe_mode=True)
		(staged / 'view_inputs.html').write_text(view, encoding='utf-8')


@app.post('/rename')
def rename():
	return _name_project(rename=True)


@app.post('/duplicate')
def duplicate():
	return _name_project(rename=False)


def _name_project(*, rename):
	model_name = request.json.get('project')
	new_name = request.json.get('new_name')
	root = Path(microgridup.PROJ_DIR)
	if not isinstance(new_name, str) or not re.fullmatch('[a-z0-9-]+', new_name):
		raise ValueError('Project names can only contain lowercase letters, digits and hyphens.')
	source, target = root / model_name, root / new_name
	if not (source / 'allInputData.json').is_file():
		return jsonify(message='No saved project inputs were found.'), 404
	if rename and (not request.args.get('edit') or 'retry' in request.args):
		return jsonify(message='Reopen Edit before renaming this project.'), 409
	if os.path.lexists(target) or os.path.lexists(_pending(target)):
		return jsonify(message=f'A project named "{new_name}" already exists.'), 409
	# A killed run leaves its markers behind, and /check_status calls that attempt interrupted, not running
	if _running(source) or (rename and _running(_pending(source))):
		return jsonify(message='Wait until the project finishes before changing its name or duplicating it.'), 409
	if not rename and not any((source / f).is_file() for f in ('output_final.html', '0crashed.txt')):
		return jsonify(message='The project has no completed run to duplicate.'), 409
	with TemporaryDirectory(dir=root, prefix='.copy-') as temp:
		staged = Path(temp, new_name)
		error = _stage_named_project(source, staged, target, rename)
		if error:
			return error
		# A previous failed replacement has its own files and retry inputs.
		attempt = _pending(source)
		moves = []
		if rename and attempt.is_dir():
			retry = Path(temp, '.attempt')
			if _inputs_ready(attempt):
				error = _stage_named_project(attempt, retry, _pending(target), True)
				if error:
					return error
			else:
				# An attempt that stopped before its inputs were saved cannot be retried, and nothing reads its inputs. It keeps its
				# log and its status under the new name, as a linked copy like the rest of a rename
				from microgridup_reports import _stage_file
				shutil.copytree(attempt, retry, copy_function=_stage_file, symlinks=True)
			moves.append((retry, _pending(target)))
		moves.append((staged, target))
		if rename:
			if attempt.is_dir():
				moves.append((attempt, Path(temp, '.old-attempt')))
			moves.append((source, Path(temp, '.old')))
		# Both project locks are held until all moves succeed or roll back.
		done = []
		try:
			for old, new in moves:
				old.rename(new)
				done.append((old, new))
		except BaseException:
			for old, new in reversed(done):
				new.rename(old)
			raise
	if rename:
		return jsonify(project=new_name, edit_revision=_input_revision(target), url=url_for('edit', project=new_name))
	return jsonify(f'Successfully duplicated {model_name} as {new_name}.')


def _validate_location(lat, lon):
	if not (-90 <= lat <= 90 and -180 <= lon <= 180):
		raise ValueError('Latitude must be between -90 and 90 and longitude between -180 and 180.')


def _wizard_feeder_properties(feeder):
	"""Keep OpenDSS's per-kft impedance and 400/600 A normal/emergency ratio."""
	length_kft = microgridup_validation._input_number(feeder.get('lengthFt', 1333)) / 1000
	amps = microgridup_validation._input_number(feeder.get('normalAmps', 400))
	if not 0 < length_kft < math.inf:
		raise ValueError(f'Feeder "{feeder["name"]}" needs a positive length in feet.')
	if not 0 < amps * 1.5 < math.inf:
		raise ValueError(f'Feeder "{feeder["name"]}" needs a positive normal ampacity in amps.')
	# Leave the original line definition unchanged for the default rating.
	rating = '' if amps == 400 else f' normamps={amps} emergamps={amps * 1.5}'
	return f'length={length_kft} units=kft{rating}'


def _wizard_load_power(load):
	"""Write the peak kW first so OpenDSS applies the chosen PF or kvar to that rating."""
	name = load['name']

	def number(key, default=None):
		try:
			value = float(str(load.get(key, default)))
		except ValueError:
			value = math.nan
		if not math.isfinite(value):
			raise ValueError(f'Load "{name}" must have a finite numeric {key} value.')
		return int(value) if value.is_integer() else value

	kw = number('kw')
	if kw < 0:
		raise ValueError(f'Load "{name}" must have a nonnegative peak kW.')
	if 'kvar' in load:
		if 'pf' in load:
			raise ValueError(f'Load "{name}" must specify either power factor or kvar, not both.')
		kvar = number('kvar')
		# Hourly meter profiles scale reactive demand by the ratio of kvar to kW.
		if kw == 0 and kvar != 0:
			raise ValueError(f'Load "{name}" cannot have nonzero kvar at zero peak kW.')
		return f'kw={kw} kvar={kvar}'
	pf = number('pf', 0.95)
	if not 0 < abs(pf) <= 1:
		raise ValueError(f'Load "{name}" needs a nonzero power factor between -1 and 1.')
	return f'kw={kw} pf={pf}'


def _wizard_rating(ob, key):
	'''
	Return the kW or kWh rating of a generator or battery of the circuit builder as a number for its OpenDSS line. The page accepts zero or a
	positive number for both, so any other value, such as "abc", "" or -50, is refused with the element and the value

	:param ob: the element as the page posts it, with "type", "name" and the rating
	:type ob: dict
	:param key: "kw" or "kwh"
	:type key: str
	:return: the rating, an int when it is a whole number
	:rtype: int or float
	'''
	value = microgridup_validation._input_number(ob.get(key))
	if not 0 <= value < math.inf:
		raise ValueError(f'The {ob["type"]} "{ob["name"]}" needs zero or a positive number for {key}, not "{ob.get(key)}".')
	return int(value) if value.is_integer() else value


@app.route('/wizard_to_dss', methods=['GET','POST'])
def wizard_to_dss(model_dir=None, lat=None, lon=None, elements=None, test_run=False, on_edit_flow=None):
	if not model_dir:
		model_dir = request.form['MODEL_DIR']
	if lat is None:
		lat = float(request.form['latitude'])
	if lon is None:
		lon = float(request.form['longitude'])
	_validate_location(lat, lon)
	if not elements:
		elements = json.loads(request.form['json'])
	if not on_edit_flow:
		on_edit_flow = request.form['onEditFlow']
	if on_edit_flow == 'false':
		if os.path.isdir(f'{microgridup.PROJ_DIR}/{model_dir}'):
			print('Invalid Model Name.')
			return jsonify(error=f'A project named "{model_dir}" already exists. Please choose a different project name.'), 400 # Name was already taken.
	# - Check the circuit before its file is written, so that a rejected circuit doesn't replace the project's current circuit file
	microgridup_validation.raise_for_circuit_without_loads([ob['name'] for ob in elements if ob['type'] == 'load'])
	stations, feeders = _wizard_voltages(elements)
	# DSS ignores case. In addition, "roof" and "solar_roof_existing" can
	# identify exactly the same generator after adding the wizard affixes.
	equipment_names = set()
	# Convert to DSS and return loads.
	dssString = f'clear \nset defaultbasefrequency=60 \nnew object=circuit.{model_dir} \n'
	busList = []
	# Name substation bus after substation itself. Name gen bus after the feeder.
	for ob in elements:
		obType = ob['type']
		obName = ob['name']
		if obType in ('load', 'solar', 'wind', 'battery', 'fossil'):
			kv = feeders.get(str(ob.get('parent', '')).lower())
			if kv is None:
				raise ValueError(f'Element "{obName}" must connect to a feeder in this circuit.')
			if obType != 'load':
				if not obName.lower().startswith(f'{obType}_'):
					obName = f'{obType}_{obName}'
				if not obName.lower().endswith('_existing'):
					obName += '_existing'
			if obName.lower() in equipment_names:
				raise ValueError(f'The circuit contains a duplicate load or generation name "{obName}" after conversion to OpenDSS.')
			equipment_names.add(obName.lower())
		if obType == 'substation':
			# Creating a DSS circuit also creates Vsource.source.
			command = 'edit' if obName.lower() == 'source' else 'new'
			dssString += f'{command} object=vsource.{obName} basekv={stations[obName.lower()]} bus1={obName}_bus.1.2.3 pu=1.00 r1=0 x1=0.0001 r0=0 x0=0.0001 \n'
			busList.append(f'{obName}_bus')
		elif obType == 'feeder':
			dssString += f'new object=line.{obName} phases=3 bus1={ob["parent"]}_bus.1.2.3 bus2={obName}_end.1.2.3 {_wizard_feeder_properties(ob)}\n'
			busList.append(f'{obName}_end')
		elif obType == 'load':
			dssString += f'new object=load.{obName} bus1={ob["parent"]}_end.1.2.3 phases=3 conn=wye model=1 kv={kv} {_wizard_load_power(ob)}\n'
		# - The ratings of generators and batteries are checked as numbers before they are written, by _wizard_rating()
		elif obType in ('solar', 'wind'):
			dssString += f'new object=generator.{obName} bus1={ob["parent"]}_end.1.2.3 phases=3 kv={kv} kw={_wizard_rating(ob, "kw")} pf=1 \n'
		elif obType == 'battery':
			kwh = _wizard_rating(ob, 'kwh')
			dssString += f'new object=storage.{obName} bus1={ob["parent"]}_end.1.2.3 phases=3 kv={kv} kwrated={_wizard_rating(ob, "kw")} kwhstored={kwh} kwhrated={kwh} dispmode=follow %charge=100 %discharge=100 %effcharge=96 %effdischarge=96 \n'
		elif obType == 'fossil':
			dssString += f'new object=generator.{obName} bus1={ob["parent"]}_end.1.2.3 phases=3 kw={_wizard_rating(ob, "kw")} pf=1 kv={kv} xdp=0.27 xdpp=0.2 h=2 \n'
		else:
			raise Exception(f'Unknown object type "{obType}"')
	# Convert dssString to a networkx graph.
	tree = dssConvert.dssToTree(dssString, is_path=False)
	G = dssConvert.dss_to_networkx('', tree=tree)
	# Set twopi layout to custom coordinates.
	pos = nice_pos(G)
	# Define the scale
	scale_factor = 0.00005
	# Calculate the translation coordinates
	x_offset = lon - (scale_factor * (max(pos.values(), key=lambda x: x[0])[0] - min(pos.values(), key=lambda x: x[0])[0])) / 2
	y_offset = lat - (scale_factor * (max(pos.values(), key=lambda x: x[1])[1] - min(pos.values(), key=lambda x: x[1])[1])) / 2
	# Apply the translation and scaling to the layout
	new_pos = {node: (scale_factor * (x - min(pos.values(), key=lambda x: x[0])[0]) + x_offset, scale_factor * (y - min(pos.values(), key=lambda x: x[1])[1]) + y_offset) for node, (x, y) in pos.items()}
	dssString += 'makebuslist \n'
	for bus in busList:
		new_pos_bus = bus.lower()
		dssString += f'setbusxy bus={bus} y={new_pos[new_pos_bus][1]} x={new_pos[new_pos_bus][0]} \n'
	# The implicit OpenDSS circuit source is 115 kV. Add each actual substation base.
	bases = ','.join(str(v) for v in sorted({115, *stations.values()}, reverse=True))
	dssString += f'set voltagebases=[{bases}]\ncalcvoltagebases'
	if not os.path.isdir(f'{microgridup.MGU_DIR}/uploads'):
		os.mkdir(f'{microgridup.MGU_DIR}/uploads')
	dssFilePath = f'{microgridup.MGU_DIR}/uploads/BASE_DSS_{model_dir}'
	# - A circuit built on the page has no original upload and no importWarning.txt, so those of an earlier upload of the project go with it
	_remove_upload_files(dssFilePath)
	with open(dssFilePath, "w") as outFile:
		outFile.writelines(dssString)
	loads, inventory = _circuit_inventory(dssFilePath, screen=not test_run)
	if not test_run:
		return jsonify(loads=loads, inventory=inventory, outage_locations=microgridup_validation.get_suggested_outage_locations(dssFilePath),
			filename=dssFilePath, circuit_version=_circuit_version(dssFilePath), services=service_requirements(dssFilePath, elements))
	else:
		print(f'Test run of wizard_to_dss() for {model_dir} complete.')
		return dssFilePath

def _wizard_voltages(elements):
	"""Resolve three-phase line-to-line ratings without relying on insertion order."""
	stations = {}
	for ob in elements:
		if ob['type'] == 'substation':
			try:
				kv = float(str(ob.get('basekv')))
			except ValueError:
				kv = None
			if kv is None or not 0 < kv < float('inf'):
				raise ValueError(f'Substation "{ob["name"]}" must have a finite, positive base voltage in kV.')
			if ob['name'].lower() in stations:
				raise ValueError(f'The circuit contains a duplicate substation name "{ob["name"]}". OpenDSS ignores case.')
			stations[ob['name'].lower()] = kv

	feeders = {}
	for ob in elements:
		if ob['type'] == 'feeder':
			parent = str(ob.get('parent', '')).lower()
			if parent not in stations:
				raise ValueError(f'Feeder "{ob["name"]}" must connect to a substation in this circuit.')
			if ob['name'].lower() in feeders:
				raise ValueError(f'The circuit contains a duplicate feeder name "{ob["name"]}". OpenDSS ignores case.')
			feeders[ob['name'].lower()] = stations[parent]
	return stations, feeders


@app.route('/uploadDss', methods = ['POST'])
def uploadDss():
	'''
	Upload a circuit file. The upload goes through omf's import, which lets OpenDSS read it and writes a clean copy with importWarning.txt beside it,
	and then through MicrogridUP's conventions, which change the clean copy where they can and add a sentence for each change to importWarning.txt.
	Last come the checks of the circuit that every partition method needs. The clean copy becomes the project's staged circuit, with the original
	upload, importWarning.txt and the latitude and longitude of the form beside it (_staged_upload_files()). A refused upload raises a ValueError
	with its text and leaves the project's staged circuit as it was

	:return: the circuit's loads, its suggested outage locations, the path and the version of the staged circuit, and the lines of
		importWarning.txt for the page (microgridup.read_import_notes())
	:rtype: flask.Response
	'''
	model_dir = request.form['MODEL_DIR']
	# Check to see if user is on edit flow. If user is not on edit flow, ensure that model_dir is not already in data/projects.
	on_edit_flow = request.form['onEditFlow']
	if on_edit_flow == 'false':
		if os.path.isdir(f'{microgridup.PROJ_DIR}/{model_dir}'):
			raise ValueError(f'A model named "{model_dir}" already exists. Please choose a different Model Name.')
	# Check if the post request has the file part.
	if 'BASE_DSS_NAME' not in request.files:
		raise ValueError('No file part.')
	file = request.files['BASE_DSS_NAME']
	# If the user does not select a file, the browser submits an empty file without a filename.
	if file.filename == '':
		raise ValueError('No selected file.')
	if not allowed_file(file.filename):
		raise ValueError('The circuit file must be a .dss file, or a .zip file that holds the circuit\'s files. Choose such a file and upload it again.')
	center = _upload_center(request.form)
	dss_path = f'{microgridup.MGU_DIR}/uploads/BASE_DSS_{model_dir}'
	# - The upload is imported and checked in a folder of its own inside uploads/, so that a refused upload leaves the project's staged circuit in
	#   place, and the files can be moved into place on the same file system. The folder goes when the request ends
	with TemporaryDirectory(dir=f'{microgridup.MGU_DIR}/uploads', prefix=f'.import-{model_dir}-') as folder:
		extension = file.filename.rsplit('.', 1)[1].lower()
		# - The upload keeps its own name, so that the sentences of OpenDSS and of the import name the file as the user knows it. A name that
		#   secure_filename() empties or strips of its extension becomes circuit.dss or circuit.zip
		name = secure_filename(file.filename)
		upload_path = Path(folder, name if name.lower().endswith(f'.{extension}') else f'circuit.{extension}')
		file.save(upload_path)
		clean_path = Path(folder, 'clean', 'circuit.dss')
		clean_path.parent.mkdir()
		log_path = _import_upload(upload_path, clean_path, center, folder)
		loads, inventory = _circuit_inventory(str(clean_path), screen=True)
		microgridup_validation.raise_for_circuit_without_loads(loads)
		# - The sources are checked on the circuit as every partition method sees it, so that the user learns of a load without a source, or of two
		#   sources that feed the same loads, before Step 3. Whether sources that each feed loads of their own can be partitioned depends on the
		#   method, which is not chosen yet
		circuit = _prepare_circuit(str(clean_path))[0]
		microgridup_validation.raise_for_loads_without_source(circuit)
		microgridup_validation.raise_for_more_than_one_source_feeding_loads(circuit, '')
		outage_locations = microgridup_validation.get_suggested_outage_locations(str(clean_path))
		services = service_requirements(str(clean_path))
		notes = microgridup.read_import_notes(log_path)
		# - Every check passed. The original upload, importWarning.txt and the latitude and longitude of the form go beside the staged circuit,
		#   where they replace those of an earlier upload, and the clean copy goes last
		original, log, location = _staged_upload_files(dss_path)
		_remove_upload_files(dss_path)
		os.replace(upload_path, original[extension])
		if log_path.is_file():
			os.replace(log_path, log)
		if center is not None:
			Path(location).write_text(json.dumps({'latitude': center[0], 'longitude': center[1]}))
		os.replace(clean_path, dss_path)
	return jsonify(loads=loads, inventory=inventory, outage_locations=outage_locations, filename=dss_path, circuit_version=_circuit_version(dss_path),
		import_notes=notes, services=services)


# - The file types that the upload accepts, a circuit file or a zip of a circuit's files with its master file
UPLOAD_EXTENSIONS = ('dss', 'zip')

# - The import's sentence for a circuit without a real place when it gets no center. The upload asks for the latitude and longitude in place of this
#   sentence, which speaks of a center that the form doesn't name
IMPORT_NO_PLACE_TEXT = 'The circuit has no coordinates in a real place, and no center was given.'


def _upload_center(form):
	'''
	Read the latitude and longitude of the upload form. The import places a circuit around them when the file has no coordinates in a real place,
	and ignores them otherwise

	:param form: the posted form of the upload, with uploadLatitude and uploadLongitude
	:type form: werkzeug.datastructures.MultiDict
	:return: (latitude, longitude) in degrees, or None when both inputs are empty
	:rtype: tuple or None
	'''
	latitude = form.get('uploadLatitude', '').strip()
	longitude = form.get('uploadLongitude', '').strip()
	if latitude == '' and longitude == '':
		return None
	if latitude == '' or longitude == '':
		raise ValueError('Enter both the latitude and the longitude of the circuit, or leave both empty, and upload the circuit again.')
	try:
		center = (float(latitude), float(longitude))
	except ValueError:
		raise ValueError('The latitude and the longitude of the circuit must be numbers in degrees, such as 32.4 and -106.1. Correct them and upload the '
			'circuit again.')
	_validate_location(*center)
	return center


def _import_upload(upload_path, clean_path, center, work_dir):
	'''
	Import an uploaded circuit with omf's import and apply MicrogridUP's conventions to the clean file. The import refuses the kinds of issue of
	microgridup_validation.IMPORT_STRICT_KINDS and fills in the coordinates of every bus that lacks them, around the center for a circuit without a
	real place. Its error becomes a ValueError that says what to do, and a circuit without a real place and without a center gets a request for its
	latitude and longitude. microgridup_validation.apply_circuit_conventions() then changes the clean file and adds its sentences to
	importWarning.txt beside it, or raises the problems that no change can meet

	:param upload_path: the uploaded .dss file, or a .zip file of a circuit's files with master.dss or one .dss file
	:type upload_path: pathlib.Path
	:param clean_path: where the clean file goes. importWarning.txt goes beside it
	:type clean_path: pathlib.Path
	:param center: (latitude, longitude) in degrees from the upload form, or None
	:type center: tuple or None
	:param work_dir: the folder for the import's temporary files
	:type work_dir: str
	:return: the path of importWarning.txt beside the clean file, which exists only when the import or the conventions wrote a sentence
	:rtype: pathlib.Path
	'''
	try:
		dssConvert.import_circuit(str(upload_path), str(clean_path), strict=list(microgridup_validation.IMPORT_STRICT_KINDS), work_dir=work_dir,
			fill_coordinates=True, center=center)
	except dssConvert.DssImportError as error:
		if center is None and str(error) == IMPORT_NO_PLACE_TEXT:
			raise ValueError('The circuit file gives no coordinates on a real map, so MicrogridUP can\'t tell where the circuit is. Enter its Latitude '
				'and Longitude in the upload form and upload it again.') from error
		raise ValueError(f'{error} Correct the circuit file, or put it in a .zip with every file that it reads, and upload it again.') from error
	# - The file of the import's sentences, named by omf. This is the one place that reads omf's name, and MicrogridUP's own copies of the file
	#   take microgridup.IMPORT_WARNING_FILE
	log_path = clean_path.parent / dssConvert.IMPORT_WARNING_FILE
	microgridup_validation.apply_circuit_conventions(clean_path, log_path)
	return log_path


def _staged_upload_files(dss_path):
	'''
	:param dss_path: the staged circuit of a project, uploads/BASE_DSS_<project>
	:type dss_path: str
	:return: the paths of the original upload beside it, one for each extension of UPLOAD_EXTENSIONS, the path of its importWarning.txt, and the
		path of the JSON file with the latitude and longitude that the upload form gave
	:rtype: tuple
	'''
	return ({extension: f'{dss_path}_original.{extension}' for extension in UPLOAD_EXTENSIONS}, f'{dss_path}_{microgridup.IMPORT_WARNING_FILE}',
		f'{dss_path}_location.json')


def _remove_upload_files(dss_path):
	'''
	Remove the original upload, importWarning.txt and the latitude and longitude that sit beside a staged circuit, so that they never describe
	another circuit

	:param dss_path: the staged circuit of a project, uploads/BASE_DSS_<project>
	:type dss_path: str
	:rtype: None
	'''
	original, log, location = _staged_upload_files(dss_path)
	for path in [*original.values(), log, location]:
		Path(path).unlink(missing_ok=True)


def _upload_location(directory, dss_path, staged_circuit):
	'''
	Find the latitude and longitude that the upload form gave for the circuit of a run, so that the run saves them as UPLOAD_LOCATION and the Edit
	page fills them in again. A new upload has them beside the staged circuit. A run that reuses the project's circuit.dss keeps the project's
	saved ones. A circuit built on the page has none

	:param directory: the project folder
	:type directory: str
	:param dss_path: the circuit of the run
	:type dss_path: str
	:param staged_circuit: the staged circuit of the project, uploads/BASE_DSS_<project>
	:type staged_circuit: str
	:return: {"latitude": ..., "longitude": ...} in degrees, or None
	:rtype: dict or None
	'''
	if dss_path == staged_circuit:
		location = Path(_staged_upload_files(staged_circuit)[2])
		return json.loads(location.read_text()) if location.is_file() else None
	if dss_path == f'{directory}/circuit.dss':
		return _saved_inputs(Path(directory)).get('UPLOAD_LOCATION')
	return None


def _copy_upload_files(directory, dss_path):
	'''
	Put the original upload and importWarning.txt of a staged circuit into the project folder, as circuit_original.dss or circuit_original.zip and
	importWarning.txt, beside the circuit.dss that microgridup.main() copies there. The project's older ones are removed first, so that they never
	describe another circuit. A circuit built on the page has neither file, so only the older ones go

	:param directory: the project folder
	:type directory: str
	:param dss_path: the staged circuit of the project, uploads/BASE_DSS_<project>
	:type dss_path: str
	:rtype: None
	'''
	original, log, _ = _staged_upload_files(dss_path)
	os.makedirs(directory, exist_ok=True)
	for extension, source in original.items():
		target = Path(directory, f'circuit_original.{extension}')
		target.unlink(missing_ok=True)
		if Path(source).is_file():
			shutil.copyfile(source, target)
	target = Path(directory, microgridup.IMPORT_WARNING_FILE)
	target.unlink(missing_ok=True)
	if Path(log).is_file():
		shutil.copyfile(log, target)

@app.route('/getLoadsFromExistingFile', methods=['POST'])
def getLoadsFromExistingFile():
	request_json = request.get_json()
	# - The project name is checked before the path of its folder is built from it
	microgridup_validation.raise_for_invalid_project_name(request_json['MODEL_DIR'])
	project = _editor_directory(request_json['MODEL_DIR'])
	path = str(project / 'circuit.dss')
	loads, inventory = _circuit_inventory(path, screen=True)
	critical = {name.casefold() for name in request_json.get('CRITICAL_LOADS', [])}
	services = service_requirements(path, _saved_inputs(project).get('jsCircuitModel', ()))
	return jsonify(loads=loads, inventory=inventory, services=services, outage_locations=microgridup_validation.get_suggested_outage_locations(path),
		critical_loads=[load for load in loads if load.casefold() in critical], circuit_version=_circuit_version(path))


def _circuit_version(path):
	"""A second tab can replace the staged circuit between Upload and Run."""
	return sha256(Path(path).read_bytes()).hexdigest()


def _stale_circuit(path, version):
	# Older clients do not include a version. The retry editor always must.
	if (version is not None or 'retry_source' in g) and (not Path(path).is_file() or _circuit_version(path) != version):
		return jsonify(message='The circuit changed after it was selected. Upload or submit the intended circuit again before running.'), 409


def _preview_directory(name):
	# Opening the last successful study in another tab must not overwrite the
	# retry editor's map between creating the preview and loading the iframe.
	root = Path('static', 'preview_partition_maps', name)
	return str(root / 'retry' if 'retry_source' in g else root)


def _preview_map(omd_path, output_dir, microgrids):
	geo.map_omd(omd_path, output_dir, open_browser=False, showAddNewObjectsButton=False, showAttachmentsButton=False, showAddGeojsonButton=False)
	switches = {group: microgridup_validation._microgrid_switch(mg) for group, mg in microgrids.items()}
	microgridup.add_schematic(output_dir, switches=switches)
	return url_for('static', filename=Path(output_dir, 'geoJson_offline.html').relative_to('static').as_posix())


@app.route('/previewOldPartitions', methods=['POST'])
def previewOldPartitions():
	request_json = request.get_json()
	model_dir = request_json['MODEL_DIR']
	# - The project name is checked before the paths of the circuit and of the map folder are built from it
	microgridup_validation.raise_for_invalid_project_name(model_dir)
	filename = str(_editor_directory(model_dir) / 'circuit.dss')
	MICROGRIDS = request_json['MICROGRIDS']
	CRITICAL_LOADS = request_json['CRITICAL_LOADS']
	# Convert to omd to give coordinates to important grid items. Save in static directory.
	output_dir = _preview_directory(model_dir)
	os.makedirs(output_dir, exist_ok=True)
	omd_path = os.path.join(output_dir, 'preview_old_partitions_omd.omd')
	# - The saved microgrids get the checks and the warnings of a new preview, on the circuit prepared the same way. A saved circuit never passed
	#   the checks of an upload, so its sources are checked here. No method made these microgrids, so sources that each feed loads of their own
	#   are allowed, as for Load Grouping and Manual
	circuit = _prepare_circuit(filename, omd_path)[0]
	microgridup_validation.raise_for_more_than_one_source_feeding_loads(circuit, '')
	microgridup_validation.raise_for_invalid_microgrids(MICROGRIDS, circuit)
	# - The warnings are shown under the map
	warnings = (microgridup_validation.get_outside_load_warnings(MICROGRIDS, circuit)
		+ microgridup_validation.get_no_critical_load_warnings(MICROGRIDS, CRITICAL_LOADS)
		+ microgridup_validation.get_buses_without_coordinates_warnings(circuit))
	# Embed the map. 
	microgrids_as_mapping_proxy_type = microgridup.get_immutable_dict(MICROGRIDS)
	critical_loads_as_tuple = tuple(CRITICAL_LOADS)
	out = microgridup.colorby_mgs(omd_path, microgrids_as_mapping_proxy_type, critical_loads_as_tuple)
	# Need to reopen omd from file since saved file is different from return variable.
	omd_from_file = json.loads(Path(omd_path).read_text())
	omd_from_file['attachments'] = out
	with open(omd_path, 'w+') as out_file:
		json.dump(omd_from_file, out_file, indent=4)
	map_url = _preview_map(omd_path, output_dir, MICROGRIDS)
	return jsonify({'map_url': map_url, 'MICROGRIDS': MICROGRIDS, 'warnings': warnings})

# - The seconds that a partition method may run, as a guard against a method that never returns on some circuit. gunicorn ends a request after 100
#   seconds, so the limit stays well below that
PARTITION_METHOD_TIME_LIMIT_S = 60
# - The seconds that the count list may spend checking its counts one by one. A count that starts after them is not checked, and the list then
#   offers its counts unchecked, so that the dropdown fills on a large circuit too. Bottom-Up on IEEE 8500 has 148 counts, whose checks take minutes
PARTITION_COUNT_TIME_LIMIT_S = 5

def _send_method_result(connection, function, args):
	'''
	Run a function of a partition method and send what it returns, or the error that it raises, through the connection. _run_partition_method() runs
	this function in a process of its own

	:param connection: the sending end of a pipe
	:type connection: multiprocessing.connection.Connection
	:param function: the function of the method, form_mg_groups() for a preview or a run and _count_partitions() for the count list
	:type function: callable
	:param args: the arguments of the function
	:type args: tuple
	:rtype: None
	'''
	try:
		connection.send(function(*args))
	except Exception as error:
		# - The traceback goes to the log of the server. The error goes to _run_partition_method(), which words the message for the user
		traceback.print_exc()
		connection.send(error)

def _run_partition_method(partition_method, function, args):
	'''
	Return what a function of a partition method returns, run in a process of its own. A preview, a run and the count list all run their method
	here, so a method gets the same time limit and the same named errors wherever it runs.

	The process is stopped when the function takes longer than PARTITION_METHOD_TIME_LIMIT_S. A method that MicrogridUP doesn't have gets the error
	of raise_for_unknown_partition_method(). A function that fails with a Python error, stops without a result or doesn't finish raises a ValueError
	that names the method and the cause, in place of a general alert that names neither. An error that already has a message for the user (a
	ValueError or an error of microgridup_gen_mgs.py) is passed on as it is

	:param partition_method: the key of the partition method, like "bottomUp"
	:type partition_method: str
	:param function: the function of the method to run, which must be a function of a module so that a process started by forkserver can read it
	:type function: callable
	:param args: the arguments of the function
	:type args: tuple
	:return: what the function returns
	:rtype: object
	'''
	microgridup_validation.raise_for_unknown_partition_method(partition_method)
	method_name = microgridup_validation.PARTITION_METHOD_NAMES[partition_method]
	# - The process gets the function and its arguments as it starts, and it sends the result or the error back through a one-way pipe
	receiving_end, sending_end = multiprocessing.Pipe(duplex=False)
	process = multiprocessing.Process(target=_send_method_result, args=(sending_end, function, args))
	process.start()
	# - Only the process holds the sending end now, so the receiving end sees the end of the pipe when the process ends without an answer
	sending_end.close()
	try:
		if not receiving_end.poll(PARTITION_METHOD_TIME_LIMIT_S):
			raise ValueError(f'{method_name} did not finish within {PARTITION_METHOD_TIME_LIMIT_S} seconds on this circuit. Please choose a different '
				'partitioning method.')
		try:
			result = receiving_end.recv()
		except EOFError:
			raise ValueError(f'{method_name} stopped without a result on this circuit. Please choose a different partitioning method.')
	finally:
		# - The process is stopped in every case, also when it is still working after the time limit
		process.kill()
		process.join()
		receiving_end.close()
	if isinstance(result, (ValueError, CycleDetectedError, InsufficientBranchPointsError, SwitchNotFoundError)):
		raise result
	if isinstance(result, Exception):
		raise ValueError(f'{method_name} failed on this circuit with the Python error "{type(result).__name__}" ({result}). Please choose a '
			'different partitioning method.')
	return result

def get_method_mg_groups(G, critical_loads, partition_method, algo_params):
	'''
	Return the microgrid groups that a partition method makes. Preview and Run both get their groups here, so the methods are called in one place.
	The method runs in a process of its own, with the time limit and the named errors of _run_partition_method()

	:param G: the circuit graph, as _prepare_circuit() makes it
	:type G: networkx.DiGraph
	:param critical_loads: the names of the critical loads
	:type critical_loads: list
	:param partition_method: the key of the partition method, like "bottomUp"
	:type partition_method: str
	:param algo_params: the parameters of the method, as form_mg_groups() takes them
	:type algo_params: dict
	:return: the names of the nodes in each microgrid
	:rtype: list
	'''
	return _run_partition_method(partition_method, form_mg_groups, (G, critical_loads, partition_method, algo_params))

def _count_partitions(G, critical_loads, partition_method, omd):
	'''
	Return the groups of every count of microgrids that the method makes and the counts that Bottom-Up refuses. get_partition_counts() runs this
	function through _run_partition_method(), so the method part of the count list gets the time limit and the named errors of a preview

	:param G: the partition graph, as _prepare_circuit() makes it
	:type G: networkx.DiGraph
	:param critical_loads: the names of the critical loads
	:type critical_loads: list
	:param partition_method: "branch", "bottomUp" or "criticalLoads"
	:type partition_method: str
	:param omd: the circuit with the bus aliases of partition_omd(), as _prepare_circuit() makes it
	:type omd: dict
	:return: the dict of get_count_partitions(), and the dict of get_bottom_up_missing_counts() for Bottom-Up or {} for the other methods
	:rtype: tuple
	'''
	partitions = get_count_partitions(G, critical_loads, partition_method, omd)
	missing = get_bottom_up_missing_counts(G, critical_loads, omd) if partition_method == 'bottomUp' else {}
	return partitions, missing

def _prepare_circuit(dss_path, omd_path=''):
	'''
	Read the circuit and prepare the page's own copy of it, which Preview, Run, the map of saved partitions, the Go button and the upload all use.
	connected_omd() leaves out what the file disables or opens, remove_lines_on_one_bus() the lines and transformers with every end on one bus, and
	orient_lines_from_source() turns the lines and transformers that are written toward the source. partition_omd() then gives the buses that share
	a name with a device the aliases of the partition graph, and the graph keeps only its parts that a source feeds. The file itself is not changed,
	and the omd file of a map keeps the circuit as the file writes it

	:param dss_path: the path to the circuit file
	:type dss_path: str
	:param omd_path: the path of the omd file of a map, or '' when no map is drawn
	:type omd_path: str
	:return: the prepared circuit for the checks, the same circuit with the bus aliases of partition_omd() for the methods and form_microgrids(),
		and the partition graph of the parts that a source feeds
	:rtype: tuple
	'''
	omd = dssConvert.dssToOmd(dss_path, omd_path, RADIUS=0.0004, write_out=omd_path != '')
	circuit = microgridup_validation.connected_omd(omd)
	circuit = microgridup_validation.remove_lines_on_one_bus(circuit)
	circuit = microgridup_validation.orient_lines_from_source(circuit)
	partition_circuit = partition_omd(circuit)
	G = dssConvert.dss_to_networkx(dss_path, omd=partition_circuit)
	G = microgridup_validation.remove_nodes_without_source(G, partition_circuit)
	return circuit, partition_circuit, G

def _check_prepared_circuit(circuit, partition_method):
	'''
	Run the checks of the circuit that every partition method gets, before the method partitions it

	:param circuit: the prepared circuit, as _prepare_circuit() makes it
	:type circuit: dict
	:param partition_method: the key of the partition method, like "bottomUp"
	:type partition_method: str
	:rtype: None
	'''
	microgridup_validation.raise_for_loads_without_source(circuit)
	microgridup_validation.raise_for_more_than_one_source_feeding_loads(circuit, partition_method)
	# - Manual works on a circuit with a closed loop, because the checks of the microgrids open each switch that the user typed
	if partition_method != 'manual':
		microgridup_validation.raise_for_circuit_with_loop(circuit)

def _make_microgrids(dss_path, partition_method, critical_loads, quantity, partition_params_json, is_wizard_circuit=False, omd_path=''):
	'''
	Make the microgrids of a partition method, with the checks of the page in one order for every method. previewPartitions() and _get_microgrids()
	both make their microgrids here, so a preview and a run make the same microgrids from the same inputs

	:param dss_path: the path to the circuit file
	:type dss_path: str
	:param partition_method: the key of the partition method, like "bottomUp"
	:type partition_method: str
	:param critical_loads: the names of the critical loads
	:type critical_loads: list
	:param quantity: the number of microgrids that the user asked for, which only Bottom-Up and Critical Loads read
	:type quantity: int
	:param partition_params_json: the PARTITION_PARAMS of Load Grouping and Manual, which the other methods don't read
	:type partition_params_json: str
	:param is_wizard_circuit: whether the circuit was built on the page, where every microgrid is one feeder
	:type is_wizard_circuit: bool
	:param omd_path: the path of the omd file of the preview map, or '' for a run
	:type omd_path: str
	:return: the microgrids keyed by name, the prepared circuit that they were checked on, and the warnings about what the method did, which are
		the switches that it moved and the loads that Load Grouping added
	:rtype: tuple
	'''
	# - An unknown method stops before the circuit is read
	microgridup_validation.raise_for_unknown_partition_method(partition_method)
	circuit, omd, G = _prepare_circuit(dss_path, omd_path)
	_check_prepared_circuit(circuit, partition_method)
	switch_moves = []
	if partition_method in ('loadGrouping', 'manual'):
		# - The user chose these groups, so check them before the microgrids are formed. Only a wizard circuit puts each microgrid on one feeder
		algo_params = json.loads(partition_params_json)
		names = [name or mg_id for mg_id, name in algo_params.get('mg_name', {}).items()]
		if len(set(names)) != len(names):
			raise ValueError('Microgrid names must be unique, including the default names of unnamed microgrids.')
		# - Manual lists only what the user typed, so a typed name that is no generator or battery would be dropped or taken for a load
		if partition_method == 'manual':
			microgridup_validation.raise_for_invalid_existing_generation(partition_params_json, circuit)
		mg_groups = get_method_mg_groups(G, critical_loads, partition_method, {**algo_params, 'omd': omd})
		# - A switch that Load Grouping found moves off several lines or transformers between the same two buses. A typed switch stays where it is,
		#   and raise_for_invalid_microgrids() stops it when it is one of several
		if partition_method == 'loadGrouping':
			mg_groups, switch_moves = move_switches_off_sets(omd, mg_groups, partition_method, algo_params.get('switch'))
		microgridup_validation.raise_for_empty_mg_groups(mg_groups, partition_params_json)
		microgridup_validation.raise_for_mg_group_nodes_not_in_circuit(mg_groups, G, partition_params_json)
		microgridup_validation.raise_for_mg_groups_not_in_one_tree(mg_groups, G, partition_params_json)
		if is_wizard_circuit:
			microgridup_validation.raise_for_mg_groups_not_on_one_feeder(mg_groups, omd, partition_params_json)
		microgrids = form_microgrids(G, mg_groups, omd, switch_dict=algo_params.get('switch', None), gen_bus_dict=algo_params.get('gen_bus', None), mg_name_dict=algo_params.get('mg_name', None))
	else:
		# - Branch, Bottom-Up and Critical Loads walk the tree of the omd. Only Bottom-Up and Critical Loads read the count of microgrids, which is
		#   exact. Every switch that they found moves off several lines or transformers between the same two buses
		algo_params = {'branch': {'omd': omd}, 'bottomUp': {'num_mgs': quantity, 'omd': omd}, 'criticalLoads': {'num_mgs': quantity, 'omd': omd}}[partition_method]
		mg_groups = get_method_mg_groups(G, critical_loads, partition_method, algo_params)
		mg_groups, switch_moves = move_switches_off_sets(omd, mg_groups, partition_method)
		microgrids = form_microgrids(G, mg_groups, omd)
	method_warnings = _check_microgrids(microgrids, switch_moves, circuit, partition_method, partition_params_json)
	return microgrids, circuit, method_warnings

def _check_microgrids(microgrids, switch_moves, circuit, partition_method, partition_params_json):
	'''
	Run the checks of the microgrids that a method made and return the warnings about what the method did. _make_microgrids() runs them for a
	preview and a run, and get_partition_counts() for every count it lists, so a count is offered only when its preview passes them

	:param microgrids: the microgrids keyed by name, as form_microgrids() makes them
	:type microgrids: dict
	:param switch_moves: the moves of move_switches_off_sets(), or [] when no switch moved
	:type switch_moves: list
	:param circuit: the prepared circuit, as _prepare_circuit() makes it
	:type circuit: dict
	:param partition_method: the key of the partition method, like "bottomUp"
	:type partition_method: str
	:param partition_params_json: the PARTITION_PARAMS of Load Grouping and Manual, or '{}' for the other methods
	:type partition_params_json: str
	:return: the warnings about the switches that the method moved and the loads that Load Grouping added
	:rtype: list
	'''
	microgridup_validation.raise_for_invalid_microgrids(microgrids, circuit, partition_method)
	# - Manual is exactly what the user typed, so a load, generator or battery in the island of a microgrid must be in its lists
	if partition_method == 'manual':
		microgridup_validation.raise_for_untyped_loads_and_generators(microgrids, circuit)
	# Validate that intended microgrids (from PARTITION_PARAMS.mg_name) actually exist in data['MICROGRIDS']
	microgridup_validation.raise_for_missing_intended_microgrids(microgrids, partition_params_json)
	# - A microgrid of Load Grouping is keyed by the name that the user typed, and a microgrid of the other methods by its id
	method_warnings = microgridup_validation.get_moved_switch_warnings(switch_moves, partition_params_json if partition_method == 'loadGrouping' else None)
	if partition_method == 'loadGrouping':
		method_warnings += microgridup_validation.get_unassigned_load_warnings(microgrids, partition_params_json)
	return method_warnings

def get_partition_counts(dss_path, partition_method, critical_loads):
	'''
	Return the counts of microgrids that Branch, Bottom-Up or Critical Loads offers on a circuit with the critical loads, for the dropdown of the
	page. When the checks finish within PARTITION_COUNT_TIME_LIMIT_S, a count is offered only when its preview would show a map, so the user can't
	pick a count that stops with an error

	- The circuit is prepared and checked once, as for a preview, so a circuit that the method can't partition raises the error of that check for
	  the whole list
	- get_count_partitions() gives the groups of every count that the method makes, with the switches moved as a preview moves them. The
	  microgrids of each count are then formed and checked with the functions that a preview runs, form_microgrids(), _check_microgrids() and
	  raise_for_unassigned_critical_loads(), on the circuit prepared once. A count whose preview would stop is dropped, with the first error that it
	  meets, which is the error that its preview shows
	- The counts are checked one after another, and the clock is read before each one. When PARTITION_COUNT_TIME_LIMIT_S have passed and counts
	  are left, the checks stop, and the list offers every count whose switches can move, unchecked, with nothing dropped. The answer can come
	  later than the limit by the time of one count's check
	- Bottom-Up also returns the counts that its rounds give but that would leave a critical load in no microgrid, which it refuses
	- As for a preview, the method runs in a process of its own through _run_partition_method(), so a method that fails or doesn't finish within
	  PARTITION_METHOD_TIME_LIMIT_S raises the ValueError that a preview of the method raises. The limit of the method comes before and apart
	  from the limit of the checks. The warnings of the method are not returned

	:param dss_path: the path to the circuit file
	:type dss_path: str
	:param partition_method: "branch", "bottomUp" or "criticalLoads"
	:type partition_method: str
	:param critical_loads: the names of the critical loads
	:type critical_loads: list
	:return: a dict with "counts", the offered counts in ascending order, "missing", a list of dicts with a "count" that Bottom-Up refuses and the
		"criticalLoads" that it would leave out, "dropped", a list of dicts with a "count" whose preview would stop and the "error" that it would
		show, both also in ascending order, "checked", whether every count was checked in time, and "checkLimitSeconds", the limit of the checks
	:rtype: dict
	'''
	if partition_method not in ('branch', 'bottomUp', 'criticalLoads'):
		microgridup_validation.raise_for_unknown_partition_method(partition_method)
		raise ValueError(f'{microgridup_validation.PARTITION_METHOD_NAMES[partition_method]} offers no counts of microgrids. Choose Branch, Bottom-Up or '
			'Critical Loads.')
	circuit, omd, G = _prepare_circuit(dss_path)
	_check_prepared_circuit(circuit, partition_method)
	partitions, missing = _run_partition_method(partition_method, _count_partitions, (G, critical_loads, partition_method, omd))
	partitions = sorted(partitions.items())
	counts, dropped = [], []
	checked = True
	start = time.monotonic()
	for count, partition in partitions:
		# - The clock is read before each count, so no count's check is cut off halfway. Past the limit the rest of the counts are not checked
		if time.monotonic() - start >= PARTITION_COUNT_TIME_LIMIT_S:
			checked = False
			break
		# - The steps of _make_microgrids() and previewPartitions() after the method, in their order. The first error is the one that the preview of
		#   the count shows
		try:
			if isinstance(partition, ValueError):
				raise partition
			mg_groups, switch_moves = partition
			microgrids = form_microgrids(G, mg_groups, omd)
			_check_microgrids(microgrids, switch_moves, circuit, partition_method, '{}')
			microgridup_validation.raise_for_unassigned_critical_loads(microgrids, critical_loads)
		except (ValueError, SwitchNotFoundError) as error:
			dropped.append({'count': count, 'error': str(error)})
			continue
		counts.append(count)
	if not checked:
		# - Not every count was checked in time. Every count whose switches can move is offered unchecked, and its preview checks it
		counts = [count for count, partition in partitions if not isinstance(partition, ValueError)]
		dropped = []
	return {'counts': counts, 'missing': [{'count': count, 'criticalLoads': loads} for count, loads in sorted(missing.items())], 'dropped': dropped,
		'checked': checked, 'checkLimitSeconds': PARTITION_COUNT_TIME_LIMIT_S}

def _posted_circuit_path(request_json):
	'''
	Return the path of the circuit that a request of Step 3 names. The page names one of two circuits of the project that "modelDir" names. That is
	its staged circuit in the uploads folder, by the path that the upload or the circuit builder returned, or the saved circuit of an edited project,
	by "circuit.dss" in its project folder. Any other "fileName" is refused, so no other file is read as a circuit

	:param request_json: the posted JSON, with "modelDir" and "fileName"
	:type request_json: dict
	:return: the path to the circuit file
	:rtype: str
	'''
	# - The project name is checked before a path is built from it
	microgridup_validation.raise_for_invalid_project_name(request_json['modelDir'])
	circuit_path = request_json['fileName']
	# - Only the two circuits that the page names are read. Any other path, absolute or relative, is refused before it is opened
	if circuit_path not in ('circuit.dss', f'{microgridup.MGU_DIR}/uploads/BASE_DSS_{request_json["modelDir"]}'):
		raise ValueError(f'"{circuit_path}" is not a circuit of the project "{request_json["modelDir"]}". Select the saved circuit or upload a new one '
			'before previewing.')
	if not circuit_path.startswith('/'):
		circuit_path = str(_editor_directory(request_json['modelDir']) / circuit_path)
	return circuit_path

@app.route('/getPartitionCounts', methods=['POST'])
def getPartitionCounts():
	'''
	Return the counts of microgrids that Branch, Bottom-Up or Critical Loads offers on the posted circuit with the posted critical loads, so that the
	dropdown of Step 3 lists them before the user picks one. The circuit must still be the one that the page was given, and at least one critical
	load must be ticked, as for a preview. A ValueError of a check reaches the page as a JSON 400 with its message, which the page shows under the
	dropdown

	:return: the JSON of the dict of get_partition_counts(), with "counts", the offered counts in ascending order, and "missing", the counts of
		Bottom-Up that would leave a critical load in no microgrid, each with those "criticalLoads"
	:rtype: flask.Response
	'''
	request_json = request.get_json()
	circuit_path = _posted_circuit_path(request_json)
	conflict = _stale_circuit(circuit_path, request_json.get('circuit_version'))
	if conflict:
		return conflict
	critical_loads = request_json['critLoads']
	# - The counts depend on the critical loads, and a preview is refused without one, so the list is refused too
	microgridup_validation.raise_for_no_critical_loads(critical_loads)
	return jsonify(get_partition_counts(circuit_path, request_json['method'], critical_loads))

@app.route('/previewPartitions', methods = ['GET','POST'])
@app.route('/edit/previewPartitions', methods = ['GET','POST'])
def previewPartitions():
	request_json = request.get_json()
	MODEL_DIR = request_json['modelDir']
	CIRC_FILE = _posted_circuit_path(request_json)
	conflict = _stale_circuit(CIRC_FILE, request_json.get('circuit_version'))
	if conflict:
		return conflict
	CRITICAL_LOADS = request_json['critLoads']
	METHOD = request_json['method']
	MGQUANT = int(request_json['mgQuantity'])
	# - Load Grouping and Manual post what the user assigned and typed, as Run Project posts it in PARTITION_PARAMS, and whether the circuit was
	#   built on the page. Branch, Bottom-Up and Critical Loads post the count of microgrids that the user picked and read no partitionParams
	PARTITION_PARAMS_JSON = json.dumps(request_json.get('partitionParams', {}))
	IS_WIZARD_CIRCUIT = request_json.get('isWizardCircuit') is True
	# - A project can't run without a critical load, so a preview is refused without one too
	microgridup_validation.raise_for_no_critical_loads(CRITICAL_LOADS)
	# Convert to omd to give coordinates to important grid items. Save in static directory.
	output_dir = _preview_directory(MODEL_DIR)
	os.makedirs(output_dir, exist_ok=True)
	omd_path = os.path.join(output_dir, 'preview_partitions_omd.omd')
	# - _get_microgrids() makes the microgrids of a run with the same function, so a preview and a run make the same microgrids
	MICROGRIDS, circuit, method_warnings = _make_microgrids(CIRC_FILE, METHOD, CRITICAL_LOADS, MGQUANT, PARTITION_PARAMS_JSON, IS_WIZARD_CIRCUIT,
		omd_path)
	microgridup_validation.raise_for_unassigned_critical_loads(MICROGRIDS, CRITICAL_LOADS)
	# - The warnings are shown under the map
	warnings = (method_warnings
		+ microgridup_validation.get_outside_load_warnings(MICROGRIDS, circuit)
		+ microgridup_validation.get_no_critical_load_warnings(MICROGRIDS, CRITICAL_LOADS)
		+ microgridup_validation.get_buses_without_coordinates_warnings(circuit))
	# Embed the map. 
	microgrids_as_mapping_proxy_type = microgridup.get_immutable_dict(MICROGRIDS)
	critical_loads_as_tuple = tuple(CRITICAL_LOADS)
	out = microgridup.colorby_mgs(omd_path, microgrids_as_mapping_proxy_type, critical_loads_as_tuple)
	# Need to reopen omd from file since saved file is different from return variable.
	omd_from_file = json.loads(Path(omd_path).read_text())
	omd_from_file['attachments'] = out
	with open(omd_path, 'w+') as out_file:
		json.dump(omd_from_file, out_file, indent=4)
	map_url = _preview_map(omd_path, output_dir, MICROGRIDS)
	return jsonify({'map_url': map_url, 'MICROGRIDS': MICROGRIDS, 'warnings': warnings})

@app.route('/has_cycles', methods=['GET','POST'])
def has_cycles():
	model_dir = request.json['MODEL_DIR']
	# - The project name is checked before the path of its circuit is built from it
	microgridup_validation.raise_for_invalid_project_name(model_dir)
	dss_path_indicator = request.json['DSS_PATH_INDICATOR']
	if dss_path_indicator == 'DIRECT TO UPLOADS FOLDER':
		dss_path = f'{microgridup.MGU_DIR}/uploads/BASE_DSS_{model_dir}' # New circuit uploaded/created.
	elif dss_path_indicator == 'circuit.dss':
		dss_path = str(_editor_directory(model_dir) / 'circuit.dss')
	else:
		# - The page sends one of the two values above. Any other value names no circuit, so the request is refused with a 400
		raise ValueError(f'Unknown DSS_PATH_INDICATOR "{dss_path_indicator}". It must be "DIRECT TO UPLOADS FOLDER" or "circuit.dss".')
	# - The Go button of Load Grouping asks the loop check that its preview and its run make, on the circuit prepared the same way. A loop stops
	#   with a ValueError that names the bus where the loop closes
	microgridup_validation.raise_for_circuit_with_loop(_prepare_circuit(dss_path)[0])
	return jsonify(result=False)

def _posted_load_growth(value, directory):
	'''
	Return the Global Load Growth of a posted run as a number. The page takes 0 to 500 %, or the rate that the project in directory has saved,
	which a run of microgridup.main() from Python can set outside that range. Any other value is refused with the value

	:param value: the posted "LOAD_GROWTH_PERCENT", or None when the form has none, which means no growth
	:type value: str or None
	:param directory: the folder of the project, or of its failed attempt, that the page was opened on
	:type directory: str
	:return: the growth rate in percent
	:rtype: float
	'''
	growth = float(0.0 if value is None else value)
	if not 0 <= growth <= 500 and growth != _saved_inputs(Path(directory)).get('LOAD_GROWTH_PERCENT'):
		raise ValueError(f'Global Load Growth must be from 0 to 500 %, or the rate that the project has saved, not "{value}".')
	return growth


@app.route('/run', methods=["POST"])
def run():
	model_name = request.form['MODEL_DIR']
	absolute_model_directory = str(_editor_directory(model_name))
	print(f'-------------------------------Running {model_name}.-------------------------------')
	data = {**request.form}
	# Only the server can identify a timed-out island in this locked revision.
	# The allowance belongs to this attempt, not the project's economic inputs.
	limits = {}
	if data.pop('retryLonger', None):
		if 'retry_source' not in g or not (g.retry_source / '0crashed.txt').is_file():
			return jsonify(message='Reopen the failed attempt to retry it with more time.'), 409
		failed = _saved_inputs(g.retry_source)
		limits = progress.retry_limits(g.retry_source, failed)
		if not limits:
			return jsonify(message='The failed attempt changed. Reopen the study before retrying.'), 409
		# The retry can change the partition and so the names of its microgrids. Pass the loads of each microgrid that timed out, so
		# that run_reopt gives its extra seconds to the microgrid with the same loads
		limits = {name: dict(seconds=seconds, loads=failed['MICROGRIDS'][name]['loads']) for name, seconds in limits.items()}
	if data.pop('onEditFlow', None) == 'false' and Path(absolute_model_directory).exists():
		return jsonify(message=f'A project named "{model_name}" already exists. Reload before running.'), 409
	data['BASE_DSS'] = _get_uploaded_file_filepath(absolute_model_directory, 'circuit.dss', f'{microgridup.MGU_DIR}/uploads/BASE_DSS_{model_name}', request, None, 'DSS_PATH')
	conflict = _stale_circuit(data['BASE_DSS'], data.pop('circuit_version', None))
	if conflict:
		return conflict
	if 'jsCircuitModel' in data and ('latitude' in data or 'longitude' in data):
		lat = float(data.pop('latitude', ''))
		lon = float(data.pop('longitude', ''))
		_validate_location(lat, lon)
		data['WIZARD_LOCATION'] = {'latitude': lat, 'longitude': lon}
	elif 'jsCircuitModel' not in data:
		# - An uploaded circuit keeps the latitude and longitude that its upload form gave, so that the Edit page shows them again
		location = _upload_location(absolute_model_directory, data['BASE_DSS'], f'{microgridup.MGU_DIR}/uploads/BASE_DSS_{model_name}')
		if location is not None:
			data['UPLOAD_LOCATION'] = location
	# - Save uploaded files and get paths to files
	data['OUTAGE_CSV'] = _get_uploaded_file_filepath(absolute_model_directory, 'outages.csv', f'{microgridup.MGU_DIR}/uploads/HISTORICAL_OUTAGES_{model_name}', request, 'HISTORICAL_OUTAGES', 'OUTAGES_PATH')
	load_file = _saved_load_name(Path(absolute_model_directory))
	data['LOAD_CSV'] = _get_uploaded_file_filepath(absolute_model_directory, load_file, f'{microgridup.MGU_DIR}/uploads/LOAD_CSV_{model_name}', request, 'LOAD_CSV', 'LOAD_CSV_NAME')
	data['ADDITIONAL_LOADSHAPE_CSV'] = _additional_profile(absolute_model_directory, model_name, request)
	data['ADDITIONAL_LOADSHAPE_METER'] = request.form.get('ADDITIONAL_LOADSHAPE_METER', '') if data['ADDITIONAL_LOADSHAPE_CSV'] else ''
	data.pop('ADDITIONAL_LOADSHAPE_NAME', None)
	# - Delete form keys that are not currently used past this point
	del data['DSS_PATH']
	del data['OUTAGES_PATH']
	if 'LOAD_CSV_NAME' in data:
		del data['LOAD_CSV_NAME']
	if 'HISTORICAL_OUTAGES' in data:
		del data['HISTORICAL_OUTAGES']
	# - Format the REopt inputs into the schema we want. This formatting needs to be done here (and not in microgridup.main) because otherwise
	#   invocations of microgridup.main() would require REopt keys to be at the top level of the user's input dict, which would be really annoying
	data['REOPT_INPUTS'] = _get_reopt_inputs(data)
	data['LOAD_GROWTH_PERCENT'] = _posted_load_growth(request.form.get('LOAD_GROWTH_PERCENT'), absolute_model_directory)  # Default to 0% (no growth)
	data['LOAD_GROWTH_SPECIFIC'] = json.loads(request.form.get('LOAD_GROWTH_SPECIFIC') or '{}') # Default to empty dict
	estimates = data.pop('BUILDING_ESTIMATES', None)
	if estimates:
		data['BUILDING_ESTIMATES'] = json.loads(estimates)
	# - Format relevant properties for _get_microgrids()
	data['CRITICAL_LOADS'] = json.loads(data['CRITICAL_LOADS'])
	if len(data['CRITICAL_LOADS']) == 0:
		# - I'm assuming that if this is true, then the front-end allowed bad data to be sent, so we should inform the user
		return jsonify(message='No critical loads were specified. The model run was aborted.'), 400
	data['mgQuantity'] = int(data['mgQuantity'])
	# - Format faulted lines. "None (no outage simulation)" posts an empty string, which becomes an empty list
	data['FAULTED_LINES'] = [name.strip() for name in data['FAULTED_LINES'].split(',') if name.strip()]
	# - Create microgrids here and not in microgridup.main because it's easier to format the testing data
	data['MICROGRIDS'] = _get_microgrids(data['CRITICAL_LOADS'], data['MG_DEF_METHOD'], data['mgQuantity'], data['BASE_DSS'], data['PARTITION_PARAMS'], is_wizard_circuit='jsCircuitModel' in data)
	if len(list(data['MICROGRIDS'].keys())) == 0:
		# - I'm assuming that if this is true, then the front-end allowed bad data to be sent, so we should inform the user
		raise ValueError('No microgrids were defined. The model run was aborted.')
	# - Each microgrid needs to store knowledge of parameter overrides to support auto-filling the parameter override wigdet during an edit of a model
	data['mgParameterOverrides'] = json.loads(data['mgParameterOverrides'])
	for mg_name, mg_parameter_overrides in data['mgParameterOverrides'].items():
		if mg_name not in data['MICROGRIDS']:
			raise ValueError(f'Unknown microgrid "{mg_name}" in parameter overrides. Check the current partitions.')
		data['MICROGRIDS'][mg_name]['parameter_overrides'] = mg_parameter_overrides
	# - Check the rest of the inputs now, so a problem shows as an alert on the form instead of a crashed project
	# Older forms and saved studies specify gallons per microgrid.
	scope = data.pop('fuelScope', 'island')
	if scope == 'site':
		data['SITE_FUEL_GAL'] = data['REOPT_INPUTS']['fuelAvailable']
		data['REOPT_INPUTS']['fuelAvailable'] = microgridup_validation.site_fuel_share(data)
	elif scope != 'island':
		raise ValueError('Choose a whole-site or per-microgrid fuel limit.')
	# - A posted run also keeps the limits of the page, which a run of microgridup.main() from Python does not have
	microgridup_validation.raise_for_inputs_outside_page_limits(data)
	microgridup_validation.raise_for_invalid_run_inputs(data)
	# - Remove form keys that are not needed past this point
	del data['MG_DEF_METHOD']
	del data['mgQuantity']
	del data['mgParameterOverrides']
	del data['PARTITION_PARAMS']
	# Kickoff the run
	lock = g.project_locks[model_name]
	args = (data, g.retry_source) if 'retry_source' in g else (data,)
	if limits:
		args += (limits,)
	new_proc = multiprocessing.Process(target=_ProjectRun(lock), args=args)
	lock.write(b'run')
	lock.flush()
	try:
		new_proc.start()
	except Exception:
		lock.truncate(0)
		raise
	# The project lock covers startup, even before the worker writes its first file.
	# A fetch caller navigates once instead of loading the redirect target twice.
	location = url_for('load', project=model_name)
	if request.accept_mimetypes.best == 'application/json':
		return jsonify(url=location), 202
	return redirect(location)

def _additional_profile(directory, model_name, request):
	'''A new upload supersedes a saved profile. Only reuse it if the edit form requests it.'''
	upload = request.files.get('ADDITIONAL_LOADSHAPE')
	if upload and upload.filename:
		path = f'{microgridup.MGU_DIR}/uploads/ADDITIONAL_LOADSHAPE_{model_name}'
		upload.save(path)
		return path
	if request.form.get('ADDITIONAL_LOADSHAPE_NAME'):
		path = Path(directory, 'additional_loadshape.csv')
		if not path.is_file():
			raise ValueError('Saved additional load shape is missing. Upload it again or clear the reuse option.')
		return str(path)
	return None


def _get_uploaded_file_filepath(absolute_model_directory, filename, save_path, request, files_key, form_key):
	'''
    Save the uploaded file and get the path to the file. The file upload workflow should be the same for the load CSV, the outages CSV, and the DSS
	file, but the DSS workflow is actually different. FileStorage objects cannot be passed as arguments to a multiprocessing Process object because
	FileStorage objects cannot be copied. Therefore, all work with FileStorage objects must occur before the Process is created. This function is
	complicated because our front-end file-handling logic is also complicated

	:param absolute_model_directory: the directory of the model
	:type absolute_model_directory: str
	:param filename: the filename used for this file
		E.g. outage CSVs are always named "outages.csv"
	:type filename: str
	:param save_path: the path to save the uploaded file if there was one
	:type save_path: str
	:param request: the Flask request object
	:type request: Request
	:param files_key: the key to use to look up the uploaded file in request.files
	:type files_key: str
	:return: the path to the uploaded file, or the path to the previously existing file that the user wants to use, or None
	:rtype: str or None
	'''
	assert isinstance(absolute_model_directory, str)
	assert isinstance(filename, str)
	assert isinstance(save_path, str)
	assert isinstance(request, Request)
	assert isinstance(files_key, str) or files_key is None
	assert isinstance(form_key, str)
	if request.files.get(files_key) is not None:
		if request.files[files_key].filename == '':
			# - No file was uploaded at all AND either 1) there was no previously uploaded file or 2) the user does not want to use their previously
			#   uploaded file
			# - E.g. request.files['HISTORICAL_OUTAGES'] = <FileStorage>
			# - E.g. request.form['OUTAGES_PATH'] = 'Check files'
			print(f'No "{filename}" uploaded.')
			return None
		else:
			# - A new file was uploaded, so save it
			# - E.g. request.files['HISTORICAL_OUTAGES'] == <FileStorage>
			# - E.g. request.form['OUTAGES_PATH'] = 'Check files'
			request.files[files_key].save(save_path)
			print(f'New "{filename}" uploaded.')
			return save_path
	else:
		# - For some reason, DSS file uploads do not follow the same workflow as load CSVs or outage CSVs. If they did, then this entire inner
		#   if-statement could be deleted
		if form_key == 'DSS_PATH':
			if request.form[form_key] == 'Direct to uploads folder.':
				# - Either a circuit wizard circuit was already coverted into a DSS file and saved in /uploads or a DSS file was already saved to
				#   /uploads
				# - Note that DURING an EDIT run if the user "removes" their existing circuit.dss file by clicking "Remove File", this logic will just
				#   reuse the existing file that was presumably already uploaded to /uploads
				print(f'New "{filename}" uploaded.')
				return save_path
			else:
				print(f'Reusing "{filename}" in project directory.')
				return f'{absolute_model_directory}/{filename}'
		else:
			# - No file was uploaded at all and there WAS a previously uploaded file
			# - E.g. request.files['HISTORICAL_OUTAGES'] == Nothing
			# - E.g. request.form['OUTAGES_PATH'] = 'outages.csv'
			print(f'Reusing "{filename}" in project directory.')
			return f'{absolute_model_directory}/{filename}'

def _get_reopt_inputs(data):
	'''
	- Move the key-value pairs from the data dict into a new dict and return the new dict. Also cast parameters to correct types for error checking. Also
	  delete the key-value pairs from the data dict. The net effect is that all of the key-value pairs are moved out of the top level of data and are moved
	  under the "REOPT_INPUTS" key in data

	:param data: the dict of data
	:type data: dict
	:rtype: dict
	'''
	assert isinstance(data, dict)
	reopt_inputs = {
		'energyCost':                   float(data['energyCost']),
		'wholesaleCost':                float(data['wholesaleCost']),
		'demandCost':                   float(data['demandCost']),
		'solarCanCurtail':              data['solarCanCurtail'] == 'true',
		'solarCanExport':               data['solarCanExport'] == 'true',
		# (removed) 'urdbLabelSwitch':              data['urdbLabelSwitch'] == 'true',
		# (removed) 'urdbLabel':                    data['urdbLabel'],
		'urdbResponse':                 data.get('urdbResponse', '').strip(),
		'year':                         int(data['year']),
		'analysisYears':                int(data['analysisYears']),
		'outageDuration':               int(data['outageDuration']),
		'value_of_lost_load':           float(data['value_of_lost_load']),
		'omCostEscalator':              float(data['omCostEscalator']),
		'discountRate':                 float(data['discountRate']),
		'solar':                        data['solar'] == 'true',
		'battery':                      data['battery'] == 'true',
		'fossil':                       data['fossil'] == 'true',
		'wind':                         data['wind'] == 'true',
		'solarCost':                    float(data['solarCost']),
		'solarMax':                     float(data['solarMax']),
		'solarMin':                     float(data['solarMin']),
		'solarMacrsOptionYears':        int(data['solarMacrsOptionYears']),
		'solarItcPercent':              float(data['solarItcPercent']),
		'batteryCapacityCost':          float(data['batteryCapacityCost']),
		'batteryCapacityMax':           float(data['batteryCapacityMax']),
		'batterySocMinFraction':        float(data.get('batterySocMinFraction', 0.2)),
		'batteryCapacityMin':           float(data['batteryCapacityMin']),
		'batteryPowerCost':             float(data['batteryPowerCost']),
		'batteryPowerMax':              float(data['batteryPowerMax']),
		'batteryPowerMin':              float(data['batteryPowerMin']),
		'batteryMacrsOptionYears':      int(data['batteryMacrsOptionYears']),
		'batteryItcPercent':            float(data['batteryItcPercent']),
		'batteryPowerCostReplace':      float(data['batteryPowerCostReplace']),
		'batteryCapacityCostReplace':   float(data['batteryCapacityCostReplace']),
		'batteryPowerReplaceYear':      int(data['batteryPowerReplaceYear']),
		'batteryCapacityReplaceYear':   int(data['batteryCapacityReplaceYear']),
		'dieselGenCost':                float(data['dieselGenCost']),
		'dieselMax':                    float(data['dieselMax']),
		'dieselMin':                    float(data['dieselMin']),
		'fuelAvailable':                float(data['fuelAvailable']),
		'minGenLoading':                float(data['minGenLoading']),
		'dieselFuelCostGal':            float(data['dieselFuelCostGal']),
		'dieselCO2Factor':              float(data['dieselCO2Factor']),
		'dieselOMCostKw':               float(data['dieselOMCostKw']),
		'dieselOMCostKwh':              float(data['dieselOMCostKwh']),
		'dieselOnlyRunsDuringOutage':   data['dieselOnlyRunsDuringOutage'] == 'true',
		'dieselMacrsOptionYears':       int(data['dieselMacrsOptionYears']),
		'windCost':                     float(data['windCost']),
		'windMax':                      float(data['windMax']),
		'windMin':                      float(data['windMin']),
		'windMacrsOptionYears':         int(data['windMacrsOptionYears']),
		'windItcPercent':               float(data['windItcPercent']),
		'maxRuntimeSeconds':            int(data['maxRuntimeSeconds'])}
	# Leave standard requests identical to older projects. OMF defaults to a 5% relative gap.
	tolerance = data.pop('solverTolerance', '0.05')
	if tolerance not in ('0.05', '0.15'):
		raise ValueError('Choose Standard or Quick solve under Simulation settings.')
	if tolerance == '0.15':
		reopt_inputs['solverTolerance'] = 0.15
	for k in reopt_inputs:
		data.pop(k, None)
	return reopt_inputs

def _get_microgrids(critical_loads, partition_method, quantity, dss_path, partition_params_json, is_wizard_circuit=False):
	'''
	:param critical_loads: a list of critical loads
	:type critical_loads: list
	:param partition_method: the partition method to use to create the microgrids
	:type partition_method: str
	:param quantity: the number of microgrids to create
	:type quantity: int
	:param dss_path: the path to the DSS file
	:type dss_path: str
	:param partition_params_json: a str of optional parameters. The PARTITION_PARAMS of Load Grouping and Manual, or the finished microgrids when
		the partition method is ''
	:type partition_params_json: str
	:param is_wizard_circuit: whether the circuit was built on the page
	:type is_wizard_circuit: bool
	:return: a dict of microgrids
	:rtype: dict
	'''
	assert isinstance(critical_loads, list)
	assert isinstance(partition_method, str)
	assert isinstance(quantity, int)
	assert isinstance(dss_path, str)
	assert isinstance(partition_params_json, str)
	if partition_method != '':
		# - previewPartitions() makes its microgrids with the same function, so a preview and a run make the same microgrids. The warnings of the
		#   preview are not repeated in a run
		return _make_microgrids(dss_path, partition_method, critical_loads, quantity, partition_params_json, is_wizard_circuit)[0]
	# - Finished microgrids, from a preview or from a saved project, are checked as they are on the prepared circuit. A saved circuit never passed
	#   the checks of an upload, so its sources are checked here. No method made these microgrids, so sources that each feed loads of their own are
	#   allowed, as for Load Grouping and Manual
	microgrids = json.loads(partition_params_json)
	circuit = _prepare_circuit(dss_path)[0]
	microgridup_validation.raise_for_more_than_one_source_feeding_loads(circuit, partition_method)
	microgridup_validation.raise_for_invalid_microgrids(microgrids, circuit, partition_method)
	# Validate that intended microgrids (from PARTITION_PARAMS.mg_name) actually exist in data['MICROGRIDS']
	microgridup_validation.raise_for_missing_intended_microgrids(microgrids, partition_params_json)
	return microgrids

def allowed_file(filename):
	return '.' in filename and filename.rsplit('.', 1)[1].lower() in UPLOAD_EXTENSIONS

def gen_col_map(item_ob, map_dict, default_col):
	'''generate a color map for nodes or edges'''
	return [map_dict.get(n, default_col) for n in item_ob]

def node_group_map(graph, parts, color_list=['red','orange','yellow','green','blue','indigo','violet']):
	''' color map for notes in a group of [parts]. '''
	color_map = {}
	for i, group in enumerate(parts):
		for item in group:
			color_map[item] = color_list[i % len(color_list)]
	n_color_map = gen_col_map(graph.nodes(), color_map, 'gray')
	return n_color_map

def nice_pos(G):
	''' return nice positions for charting G. '''
	# return nx.drawing.nx_agraph.graphviz_layout(G, prog="twopi")
	# return nx.spring_layout(G, iterations=500)
	return nx.kamada_kawai_layout(G)

def _screen_worker(connection, circuit):
	"""Never load a circuit into the web worker's process-wide OpenDSS engine."""
	try:
		os.chdir(Path(circuit).parent)
		connection.send(editor_snapshot(circuit))
	except Exception as exc:
		if 'did not converge' in str(exc).lower():
			connection.send(dict(warning=True, text='OpenDSS did not converge. Check voltage bases, connections and load ratings.'))
		else:
			connection.send(None)
	finally:
		connection.close()


def _screen_circuit(path, timeout=5):
	"""One bounded, advisory solve on a private copy of the normalized DSS."""
	unavailable = dict(warning=True, text='OpenDSS snapshot unavailable. Review the circuit before relying on its results.')
	try:
		text = Path(path).read_text()
		# Only standalone network descriptions are eligible for an automatic
		# check. Skip command scripts, external profiles and time series.
		for line in text.splitlines():
			line = line.strip().lower()
			if not line or line.startswith(('!', '//')):
				continue
			if (line.split()[0] not in ('clear', 'new', 'edit', 'enable', 'disable', 'open', 'close',
					'makebuslist', 'setbusxy', 'calcvoltagebases', '~')
					and not re.match(r'set\s+(defaultbasefreq(?:uency)?|earthmodel|voltagebases)\s*=', line)):
				return unavailable
			if re.search(r'\b(?:file|csvfile|sngfile|dblfile)\s*=', line):
				return unavailable
		with TemporaryDirectory() as folder:
			circuit = Path(folder, 'circuit.dss')
			circuit.write_text(text)
			receiver, sender = multiprocessing.Pipe(duplex=False)
			with receiver, sender:
				process = multiprocessing.Process(target=_screen_worker, args=(sender, str(circuit)))
				process.start()
				sender.close()
				try:
					if receiver.poll(timeout):
						return receiver.recv() or unavailable
				finally:
					if process.is_alive():
						process.kill()
					process.join()
	except (OSError, ValueError, EOFError, RuntimeError, AssertionError):
		app.logger.info('Could not complete circuit snapshot', exc_info=True)
	return unavailable


def _equipment_ratings(active):
	"""Only show known nameplate quantities from connected equipment."""
	ratings = []
	for ob in active:
		if ob.get('object') == 'storage':
			kind = 'storage'
		elif ob.get('object') == 'generator':
			kind = {'fossil': 'generator', 'solar': 'solar', 'wind': 'wind'}.get(ob['name'].lower().partition('_')[0])
			if not kind:
				continue
		else:
			continue
		try:
			kw = float(ob['kwrated' if kind == 'storage' else 'kw'])
			kwh = float(ob['kwhrated']) if kind == 'storage' else None
		except (KeyError, TypeError, ValueError):
			continue
		if not 0 <= kw < math.inf or (kwh is not None and not 0 <= kwh < math.inf):
			continue
		rating = dict(name=ob['name'], type=kind, kw=kw)
		if kwh is not None:
			rating['kwh'] = kwh
		ratings.append(rating)
	return ratings


def _circuit_inventory(path, *, screen=False):
	"""Show the same connected loads and equipment used by the partitioner."""
	omd = dssConvert.evilDssTreeToGldTree(dssConvert.dssToTree(path))
	active = microgridup_validation.connected_omd(omd).values()
	loads = [ob['name'] for ob in active if ob.get('object') == 'load']
	assets = [ob['name'] for ob in active if ob.get('object') in ('generator', 'storage')]
	# This bus locates the circuit on the map. Each solve uses its own generation bus.
	buses = {ob['name']: ob for ob in active if ob.get('object') == 'bus'}
	bus = next((ob for ob in buses.values() if microgridup_validation._valid_coordinates(ob)), None)
	location = {key: bus[key] for key in ('name', 'latitude', 'longitude')} if bus else None
	inventory = {'assets': assets, 'location': location, 'ratings': _equipment_ratings(active)}
	if screen:
		inventory['snapshot'] = _screen_circuit(path)
	return loads, inventory


def getLoads(path):
	return _circuit_inventory(path)[0]


def _tests():
	from tests.smoke_gui import check_gui
	return check_gui()


@app.post('/refresh_report/<project>')
def refresh_report(project):
	"""Rebuild a completed study without changing its source data or solver results."""
	from microgridup_reports import rebuild
	source = Path(microgridup.PROJ_DIR, project)
	# A failed or cancelled later attempt in .runs leaves the finished report in place. A running one holds the project lock, so
	# _reserve_projects has already answered that the project is busy
	if not _published(source):
		return jsonify(message='Only a completed study can be refreshed.'), 409
	with TemporaryDirectory(dir=source.parent, prefix='.refresh-') as staging:
		target = Path(staging, project)
		rebuild(source, target)
		_swap_report(source, target)
	return jsonify(url=url_for('load', project=project))


# Helper app to redirect http -> https
reApp = Flask("HTTPS_REDIRECT")

@reApp.route("/")
def index():
	return "NA"

@reApp.before_request
def before_request():
	# Handle ACME challenges for letsencrypt to keep SSL renewing.
	if '/.well-known/acme-challenge' in request.url:
		try:
			filename = request.url.split('/')[-1]
		except:
			filename = 'none'
		return send_from_directory(f'{microgridup.MGU_DIR}.well-known/acme-challenge', filename)
	# Redirect http -> https
	elif request.url.startswith("http://"):
		url = request.url.replace("http://", "https://", 1)
		return redirect(url, code=301)

if __name__ == "__main__":
	if platform.system() == "Darwin":  # MacOS
		os.environ['NO_PROXY'] = '*' # Workaround for macOS proxy behavior
		multiprocessing.set_start_method('forkserver') # Workaround for Catalina exec/fork behavior
	gunicorn_args = ['gunicorn', '-w', '5', '--reload', 'microgridup_gui:app','--worker-class=sync', '--timeout=100']
	mguPath = Path(microgridup.MGU_DIR)
	if (mguPath/'ssl').exists() and (mguPath/'logs').exists():
		# if production directories, run in prod mode with logging and ssl.
		gunicorn_args.extend(['--access-logfile', mguPath / 'logs/mgu.access.log', '--error-logfile', mguPath / 'logs/mgu.error.log', '--capture-output'])
		gunicorn_args.extend(['--certfile', mguPath / 'ssl/cert.pem', '--keyfile', mguPath / 'ssl/privkey.pem', '--ca-certs', mguPath/'ssl/fullchain.pem'])
		gunicorn_args.extend(['-b', '0.0.0.0:443'])
		redirProc = Popen(['gunicorn', '-w', '5', '-b', '0.0.0.0:80', 'microgridup_gui:reApp']) # don't need to wait, only wait on main proc.
		appProc = Popen(gunicorn_args)
	else:
		# no production directories, run in dev mode, i.e. no log files, no ssl.
		# app.run(debug=True, host="0.0.0.0") # old flask way, don't use.
		gunicorn_args.extend(['-b', '0.0.0.0:5000'])
		appProc = Popen(gunicorn_args)
	appProc.wait()
