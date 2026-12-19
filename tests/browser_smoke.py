"""Drive ordinary GUI tasks through Chrome against an isolated local Flask app."""
from contextlib import contextmanager
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import expect, sync_playwright

FIXTURES = Path(__file__).resolve().parent / 'fixtures'


@contextmanager
def local_server():
	from tests.browser_server import serve

	with TemporaryDirectory() as directory:
		reader, writer = multiprocessing.Pipe(duplex=False)
		process = multiprocessing.get_context('fork').Process(target=serve, args=(Path(directory), writer))
		process.start()
		writer.close()
		try:
			with reader:
				if not reader.poll(20):
					raise TimeoutError('Flask did not start')
				yield f'http://127.0.0.1:{reader.recv()}'
		finally:
			process.terminate()
			process.join()


def new_project(page, name):
	page.goto('/new')
	project = page.locator('[name=MODEL_DIR]')
	project.fill(name)
	project.press('Tab')
	page.locator('input[name=LOAD_CSV]').set_input_files(FIXTURES / 'lehigh_load.csv')


def wizard(page):
	new_project(page, 'wizard')
	page.locator('#wizard').check()
	selects = page.locator('#circuitUserControlsView select')
	selects.first.select_option('load')
	selects.nth(1).select_option('634a_data_center')
	selects.last.select_option('element.feeder_1')
	page.get_by_role('button', name='Add Element').click()
	page.get_by_role('button', name='Submit circuit').click()
	expect(page.locator('#criticalLoadsSelect')).to_contain_text('634a_data_center')
	print('Wizard submitted a CSV meter on the sample feeder.')


def upload_partition_cancel(page):
	new_project(page, 'uploaded')
	page.locator('#upload').check()
	page.locator('[name=BASE_DSS_NAME]').set_input_files(FIXTURES / 'lehigh_base_phased.dss')
	page.locator('#upload-file-btn').click()
	page.locator('#outageLocationSelect').select_option(label='650632')
	params = json.loads((FIXTURES / 'test_params.json').read_text())
	for meter in params['crit_loads']:
		page.locator('#criticalLoadsSelect label').filter(has_text=meter).locator('input').check()
	page.locator('#partitionMethod').select_option('branch')
	page.locator('#partitionCount').select_option('3')
	with page.expect_response('**/previewPartitions') as response, \
			page.expect_response('**/preview_partition_maps/uploaded/geoJson_offline.html') as preview:
		page.locator('#previewPartitionsButton').click()
	islands = response.value.json()['MICROGRIDS']
	expected = params['MICROGRIDS']['3mgs-lehigh-branch'][0]
	assert set(islands) == set(expected)
	for name, island in expected.items():
		assert set(islands[name]['loads']) == set(island['loads']), name
	assert '634a_data_center' in preview.value.text()
	expect(page.locator('#previewIframe')).to_be_visible()
	print('DSS upload and three-island preview succeeded.')
	with page.expect_response('**/run') as response:
		page.locator('#submitEverything').click()
	assert response.value.status == 202
	page.wait_for_url('**/load/uploaded')
	page.once('dialog', lambda dialog: dialog.accept())
	with page.expect_response('**/cancel/uploaded') as response:
		page.locator('#cancel-run').click()
	assert response.value.status == 202
	expect(page.locator('#header-text')).to_contain_text('was cancelled', timeout=12000)
	print('Cancelled the active run.')


def duplicate_edit_results(page):
	page.goto('/')
	expect(page.locator('[data-project=lehigh1mg] .status')).to_contain_text('Finished')
	page.once('dialog', lambda dialog: dialog.accept('copy'))
	page.get_by_role('button', name='Duplicate lehigh1mg').click()
	page.get_by_role('link', name='copy', exact=True).click()
	page.wait_for_url('**/projects/copy/output_final.html')
	frame = page.frame_locator('section[data-content=Overview] iframe')
	expect(frame.get_by_text('Overview of Microgrid Results')).to_be_visible()
	expect(frame.locator('.plotly-graph-div .main-svg').first).to_be_visible()
	page.get_by_role('button', name='Reports').click()
	page.get_by_role('button', name='Inputs').click()
	expect(page.frame_locator('section[data-content=Inputs] iframe').locator('[name=MODEL_DIR]')).to_have_value('copy')
	page.get_by_role('link', name='Edit').click()
	page.wait_for_url('**/edit/copy')
	expect(page.locator('[name=MODEL_DIR]')).to_have_value('copy')
	expect(page.locator('#criticalLoadsSelect input:checked').first).to_be_visible()
	expect(page.locator('#oldPartitionPreview')).to_be_visible()
	page.locator('#DESCRIPTION').fill('Updated study')
	page.reload()
	expect(page.locator('#DESCRIPTION')).to_have_value('Updated study')
	print('Duplicated, opened and edited the saved Lehigh report.')


def smoke(base):
	chrome = os.environ.get('CHROME_BIN') or shutil.which('google-chrome') or shutil.which('chromium')
	if not chrome:
		raise RuntimeError('Install Chrome or set CHROME_BIN.')
	with sync_playwright() as playwright:
		browser = playwright.chromium.launch(executable_path=chrome, args=['--disable-gpu'])
		for check in (duplicate_edit_results, wizard, upload_partition_cancel):
			page = browser.new_page(base_url=base)
			page.set_default_timeout(12000)
			page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
			errors = []
			page.on('pageerror', lambda err: errors.append(str(err)))
			page.on('response', lambda r: errors.append(f'{r.status} {r.url}') if r.status >= 400 else None)
			try:
				check(page)
				assert not errors, errors
			except Exception:
				print(f'{check.__name__} failed at {page.url}. Browser errors: {errors}', flush=True)
				raise
			page.close()
		browser.close()


if __name__ == '__main__':
	start = time.monotonic()
	if '--docker' in sys.argv:
		smoke('http://127.0.0.1:5001')
	else:
		with local_server() as base:
			smoke(base)
	print(f'Browser smoke passed in {time.monotonic() - start:.1f} s.')
