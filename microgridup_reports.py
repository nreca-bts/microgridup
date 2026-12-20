"""Refresh an existing study's presentation without running any models."""
import json
import logging
import multiprocessing
import os
from pathlib import Path
import re
import shutil
import traceback


def _stage_file(source, destination):
	# Warnings are appended. Give them a private copy. Link read-only files
	# when possible so large studies don't need twice their disk space.
	if Path(source).name != 'user_warnings.txt':
		try:
			os.link(source, destination)
			return
		except OSError:
			pass  # Shared drives may not support hard links.
	shutil.copy2(source, destination)


def _render(source, target):
	import microgridup as mgu
	import microgridup_design as design

	inputs = json.loads((source / 'allInputData.json').read_text())
	names = sorted(inputs['MICROGRIDS'])
	if not names or any(not name or Path(name).name != name for name in names):
		raise ValueError('The study has no usable microgrid definitions.')
	inputs.setdefault('ADDITIONAL_LOADSHAPE_CSV', None)
	inputs.setdefault('OUTAGE_CSV', None)
	inputs['MODEL_DIR'] = source.name
	folders, central, economic = report_folders(source, names)
	control = source / 'output_control.html'
	completed = bool(inputs.get('FAULTED_LINES') and control.is_file() and
		'timezcontrol_inrush_plot.html' in control.read_text())

	shutil.copytree(source, target, copy_function=_stage_file)
	os.chdir(target)
	mgu.add_schematic('circuit_map')
	# Only detach the pages we will write. Other subdirectories may have
	# identically named pages that belong to a different part of the study.
	for page in ('overview.html', 'output_final.html', 'view_inputs.html'):
		Path(page).unlink(missing_ok=True)
	for folder in folders.values():
		Path(folder, 'cleanMicrogridDesign.html').unlink(missing_ok=True)
	stats, upgrades = mgu._project_summary(names, verify_names=True)
	logger = logging.getLogger('refresh')
	# Keep the original warnings intact and prevent duplicates on repeated refreshes.
	warnings = Path('user_warnings.txt')
	saved_warnings = warnings.read_bytes() if warnings.exists() else None
	for folder in folders.values():
		design._microgrid_design_output(folder, logger, strict=True)
	mgu._write_reports(inputs, stats, upgrades, folders, central, economic, completed, logger, refreshed=True)
	if saved_warnings is not None:
		warnings.write_bytes(saved_warnings)


def report_folders(source, names):
	"""Name the REopt folders whose design pages a published report shows, and whether it offers each comparison.

	These are the folders of the islands in names and of the central and economic comparisons that the report's navigation page embeds.
	Return the folders by name, then whether the central and the economic comparisons are offered.
	"""
	# A previous run may have left obsolete comparison folders. Only restore the
	# comparisons actually offered by the last published navigation page.
	report = (source / 'output_final.html').read_text()
	frames = re.findall(r'<iframe\b[^>]*?\b(?:data-)?src=["\']([^"\']+)["\']', report)
	folders = {name: f'reopt_{name}' for name in names}
	central, economic = [
		name not in names and f'reopt_{name}/cleanMicrogridDesign.html' in frames
		for name in ('mgCentral', 'mgEconomic')]
	if central:
		folders['mgCentral'] = 'reopt_mgCentral'
	if economic:
		folders['mgEconomic'] = 'reopt_mgEconomic'
	return folders, central, economic


def _worker(source, target, result):
	try:
		_render(source, target)
	except Exception as error:
		traceback.print_exc()
		detail = Path(error.filename).name if isinstance(error, OSError) and error.filename else str(error)
		result.send(f'Cannot refresh this study. Check the saved project files ({detail[:180]}).')
	else:
		result.send(None)
	finally:
		result.close()


def rebuild(source, target, timeout=75):
	"""Isolate cwd-dependent report code from Flask. Only the parent can publish."""
	receiver, sender = multiprocessing.Pipe(duplex=False)
	child = multiprocessing.Process(target=_worker, args=(source.resolve(), target.resolve(), sender))
	with receiver, sender:
		child.start()
		sender.close()
		try:
			if not receiver.poll(timeout):
				raise ValueError('Refreshing this report took too long. The original is unchanged.')
			message = receiver.recv()
		except EOFError:
			raise ValueError('The report worker stopped. The original is unchanged.') from None
		finally:
			child.join(1)
			if child.is_alive():
				child.kill()
				child.join()
		if message or child.exitcode != 0:
			raise ValueError(message or 'The report worker failed. The original is unchanged.')
