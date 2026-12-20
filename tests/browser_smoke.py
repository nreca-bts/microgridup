"""Drive ordinary GUI tasks through Chrome against an isolated local Flask app."""
from contextlib import contextmanager
import json
import multiprocessing
import os
import re
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import expect, sync_playwright

from tests.browser_drafts import saved_drafts
from tests.browser_help import help_page
from tests.browser_upload import upload_circuit
from tests.editor_check import editor_check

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


def editor_startup(page):
	# A browser with a pre-deployment module cached at its original URL
	# cannot import fetchProject, including through the wizard's relative import.
	page.route('**/static/js/components/projectForm.js', lambda route: route.fulfill(
		content_type='text/javascript', body='export const stale = true;'))
	# One failed request should offer a recovery action before data entry.
	page.route('**/static/js/components/projectForm.js?*', lambda route: route.abort(), times=1)
	page.goto('/new')
	expect(page.locator('#submitEverything')).to_be_disabled()
	expect(page.locator('#project-starting')).to_contain_text('Project controls failed to load')
	page.get_by_role('button', name='Reload controls').click()
	expect(page.locator('#submitEverything')).to_be_enabled()
	expect(page.locator('#project-starting')).to_have_count(0)
	# Recovery is optional. A partial saved wizard must not break a fresh run.
	page.evaluate("""() => window.addEventListener('pagehide', () => {
		sessionStorage.setItem('microgridup:draft:/new', JSON.stringify({
			settings: {}, percentFields: true, wizard: [{type:'load', name:'clinic', namespace:'element', parent:'element.missing'}]
		}));
	})""")
	page.reload()
	expect(page.get_by_role('alert')).to_contain_text('Could not restore')
	expect(page.locator('#project-starting')).to_have_count(0)
	expect(page.locator('#submitEverything')).to_be_enabled()
	page.locator('#submitEverything').click()
	expect(page.locator('#project-error')).to_contain_text('project name')
	expect(page.locator('#MODEL_DIR')).to_be_focused()
	page.locator('#MODEL_DIR').fill('valid-name')
	page.locator('#submitEverything').click()
	expect(page.locator('#project-error')).to_contain_text('8,760 hourly kW readings per meter')
	# If the sample download fails, the error belongs in the page, outside the fixed header.
	page.route('**/test-files/lehigh_load.csv', lambda route: route.abort(), times=1)
	page.locator('#load-test-files').click()
	expect(page.locator('main #project-error')).to_be_visible()
	expect(page.locator('#load-test-files')).to_be_enabled()


def project_controls(page):
	for width in (320, 768, 1280):
		page.set_viewport_size({'width': width, 'height': 800})
		page.goto('/')
		search, sort = (page.locator(selector).bounding_box() for selector in ('#project-search', '#sort-by'))
		assert search['height'] == sort['height'], (search, sort)
		page.goto('/new')
		expect(page.locator('#save-draft')).to_be_enabled()
		expect(page.locator('#draft-controls')).to_be_hidden()
		assert 'Use lowercase letters' not in page.locator('main').inner_text()
		previous = page.locator('header .span--sectionTitle').bounding_box()
		for name in ('Load Lehigh test files', 'Save draft', 'Run Project', 'Help'):
			action = page.locator('header').get_by_label(name, exact=True)
			expect(action.locator('svg')).to_be_visible()
			box = action.bounding_box()
			assert box['x'] >= previous['x'] + previous['width'] and box['x'] + box['width'] <= width
			previous = box
			action.hover()
			tip = action.get_by_role('tooltip')
			expect(tip).to_contain_text(name)
			bounds = tip.bounding_box()
			assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width
		run = page.locator('#submitEverything')
		page.mouse.move(0, 0)
		page.locator('header a[aria-label=Help]').focus()
		page.keyboard.press('Shift+Tab')
		expect(run.get_by_role('tooltip')).to_be_visible()
		page.keyboard.press('Escape')
		expect(run.get_by_role('tooltip')).to_be_hidden()
		for field in ('MODEL_DIR', 'LOAD_CSV', 'year', 'battery'):
			label = page.locator(f'label[for="{field}"]')
			label.hover()
			tip = label.locator('.classic')
			expect(tip).to_be_visible()
			bounds = tip.bounding_box()
			assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width


def load_lehigh(page):
	with page.expect_response('**/previewPartitions', timeout=30000) as preview:
		page.get_by_role('button', name='Load Lehigh test files').click()
	assert set(preview.value.json()['MICROGRIDS']) == {'mg0'}
	expect(page.locator('#previewIframe')).to_be_visible()
	name = page.locator('#MODEL_DIR').input_value()
	assert re.fullmatch(r'lehigh-test-[a-z0-9]+', name), name
	for field, filename in [('LOAD_CSV', 'lehigh_load.csv'), ('BASE_DSS_NAME', 'lehigh_base_phased.dss')]:
		assert page.locator(f'[name={field}]').evaluate('input => input.files[0].name') == filename
	expect(page.locator('#criticalLoadsSelect input:checked')).to_have_count(8)
	expect(page.locator('#partitionCount')).to_have_value('1')
	expect(page.locator('#year')).to_have_value('2017')
	expect(page.locator('#load-summary')).to_contain_text('15 of 15')
	expect(page.locator('#project-next')).to_have_text('Ready to run')
	return name


def test_files(page):
	from tests.browser_ami import interval_import
	interval_import(page)
	from tests.browser_estimator import building_estimates
	building_estimates(page)
	page.goto('/new')
	expect(page.locator('#MODEL_DIR')).to_have_value('')
	expect(page.locator('#fuelScope')).to_have_value('site')
	expect(page.locator('#fuelAvailable')).to_have_value('12000')
	expect(page.locator('#dieselFuelCostGal')).to_have_value('3')
	expect(page.locator('#discountRate')).to_have_value('8.3')
	expect(page.locator('#solarCanExport')).to_have_value('false')
	expect(page.locator('#wholesaleCost')).to_be_hidden()
	page.locator('#solarCanExport').select_option('true')
	expect(page.locator('#wholesaleCost')).to_be_visible()
	load_lehigh(page)
	diagram = page.frame_locator('#previewIframe').locator('#circuit-schematic')
	expect(diagram.locator('.map-title strong')).to_have_text('1 microgrid')
	expect(diagram.locator('.map-group')).to_have_text('mg0 · 15 loads')
	expect(diagram.locator('[data-switch="sub"]')).to_be_visible()
	expect(page.locator('#load-summary')).to_contain_text('2,713.1 kW coincident peak')
	expect(page.locator('#load-summary')).to_contain_text('2,837 kW sum of meter peaks')
	expect(page.locator('#electrical-check')).to_contain_text('OpenDSS snapshot at circuit settings')
	expect(page.locator('#fuel-summary')).to_contain_text('13.1 kWh/gal')
	expect(page.locator('#circuit-summary')).to_contain_text('solar_634_existing')
	expect(page.locator('#run-summary')).to_contain_text('41.4 MWh')
	expect(page.locator('#run-summary')).to_contain_text('$333,300')
	expect(page.locator('#island-summary')).to_contain_text('8 critical of 15')
	page.locator('#outageDuration').fill('24')
	expect(page.locator('#critical-summary')).to_contain_text('22.2 MWh')
	page.locator('#meter-filter').fill('634')
	expect(page.locator('#criticalLoadsSelect label:visible')).to_have_count(3)
	expect(page.locator('#criticalLoadsSelect input:checked')).to_have_count(8)
	expect(page.locator('#submitEverything')).to_be_enabled()
	page.once('dialog', lambda dialog: dialog.dismiss())
	page.locator('#load-test-files').click()
	expect(page.locator('#previewIframe')).to_be_visible()
	assert page.url.endswith('/new')


def wizard(page):
	new_project(page, 'wizard')
	page.locator('#wizard').check()
	page.locator('#latitude').fill('39.78')
	page.locator('#longitude').fill('-89.65')
	selects = page.locator('#circuitUserControlsView select')
	selects.first.select_option('load')
	selects.nth(1).select_option('634a_data_center')
	selects.last.select_option('element.feeder_1')
	page.get_by_role('button', name='Add Element').click()
	pf = page.get_by_label('634a_data_center Power factor', exact=True)
	expect(pf).to_have_value('0.95')
	pf.fill('0')
	page.get_by_role('button', name='Submit circuit').click()
	expect(page.locator('#project-error')).to_contain_text('nonzero power factor')
	expect(pf).to_be_focused()
	pf.fill('-0.8')
	page.get_by_role('button', name='Submit circuit').click()
	expect(page.locator('#criticalLoadsSelect')).to_contain_text('634a_data_center')
	# A replacement meter file can change a wizard load's read-only peak
	# and invalidate the old DSS. The new model must survive a source toggle.
	file = page.locator('[name=LOAD_CSV]')
	file.set_input_files(dict(name='wrong.csv', mimeType='text/csv', buffer=b'spare\n' + 8760 * b'10\n'))
	expect(page.locator('#criticalLoadsSelect')).to_have_count(0)
	page.get_by_role('button', name='Submit circuit').click()
	expect(page.locator('#project-error')).to_contain_text('634a_data_center')
	file.set_input_files(dict(name='meter.csv', mimeType='text/csv', buffer=b'634A_data_center\n' + 8760 * b'145\n'))
	peak = page.locator('#circuitTableView [data-meter="element.634a_data_center"][data-property="kw"]')
	expect(peak).to_have_value('145')
	expect(page.locator('#circuitTableView')).to_contain_text('-108.75 kvar at peak')
	expect(page.locator('#criticalLoadsSelect')).to_have_count(0)
	expect(selects.nth(1)).to_contain_text('No unused meters')
	page.get_by_role('button', name='Add Element').click()
	expect(page.locator('#circuitUserControlsView .caution')).to_be_visible()
	page.locator('#upload').check()
	expect(page.locator('#circuitUserControlsView .caution')).to_have_count(0)
	expect(page.locator('#circuitTableView [data-meter]')).to_have_count(0)
	page.locator('#wizard').check()
	expect(peak).to_have_value('145')
	expect(page.locator('#electrical-check')).to_be_empty()
	expect(pf).to_have_value('-0.8')
	page.get_by_role('button', name='Submit circuit').click()
	expect(page.locator('#criticalLoadsSelect')).to_contain_text('634a_data_center')
	pf.fill('1')
	pf.press('Tab')
	expect(page.locator('#criticalLoadsSelect')).to_have_count(0)
	expect(page.locator('#circuitTableView')).to_contain_text('0.00 kvar at peak')
	print('Wizard kept its meter and refreshed the peak after CSV replacement.')
	from tests.browser_demand import demand_preview
	demand_preview(page)


def manual_project(page):
	# Start without any Lehigh inputs or the default circuit. Add the
	# source, feeder and three meters using the same controls as the user.
	page.goto('/new')
	page.locator('[name=MODEL_DIR]').fill('campus')
	profile = 'hour,clinic,waterpump,library\n' + ''.join(
		f'{h + 1},{35 + 22 * (7 <= h % 24 < 20)},37,35\n' for h in range(8760))
	page.locator('[name=LOAD_CSV]').set_input_files(dict(name='campus.csv', mimeType='text/csv', buffer=profile.encode()))
	expect(page.locator('#additionalLoadshapeMeterSelect option')).to_have_count(4)
	page.locator('#wizard').check()
	page.locator('#latitude').fill('39.78')
	page.locator('#longitude').fill('-89.65')
	delete = page.get_by_role('button', name='Remove substation substation_1')
	page.once('dialog', lambda dialog: dialog.dismiss())
	delete.click()
	expect(page.locator('#circuitTableView button.delete')).to_have_count(6)
	page.once('dialog', lambda dialog: dialog.accept())
	delete.click()
	expect(page.locator('#circuitTableView button.delete')).to_have_count(0)
	controls = page.locator('#circuitUserControlsView')
	selects = controls.locator('select')
	for kind, name, parent in [('substation', 'campus', None), ('feeder', 'main', 'campus'),
			('load', 'clinic', 'main'), ('load', 'waterpump', 'main'), ('load', 'library', 'main')]:
		selects.first.select_option(kind)
		if kind == 'load':
			selects.nth(1).select_option(name)
		else:
			controls.locator('input').last.fill(name)
		if parent:
			expect(selects.last).to_have_value('element.' + parent)
		page.get_by_role('button', name='Add Element').click()
	table = page.locator('#circuitTableView')
	expect(table).to_contain_text('11.50 kvar at peak')
	expect(page.get_by_label('library Single-phase services')).to_have_value('0')
	expect(page.get_by_label('library Three-phase services')).to_have_value('1')
	page.get_by_label('library reactive power input').select_option('kvar')
	page.get_by_label('library kvar at peak', exact=True).fill('12')
	expect(table).to_contain_text('0.9459 power factor')
	table.locator('details.feeder-settings summary').click()
	page.get_by_label('main Length (ft)').fill('2000')
	page.get_by_label('main Normal ampacity (A)').fill('25')
	page.get_by_role('button', name='Submit circuit').click()
	expect(page.locator('#electrical-check')).to_contain_text('overloaded (Line.main')
	page.locator('#backupForm summary').click()
	page.locator('#outageLocationSelect').select_option('main')
	for meter in ('clinic', 'waterpump'):
		page.locator('#criticalLoadsSelect label').filter(has_text=meter).locator('input').check()
	page.locator('#partitionMethod').select_option('bottomUp')
	page.locator('#partitionCount').select_option('1')
	with page.expect_response('**/previewPartitions') as response:
		page.locator('#previewPartitionsButton').click()
	island = response.value.json()['MICROGRIDS']['mg0']
	assert set(island['loads']) == {'clinic', 'waterpump', 'library'}
	assert island['switch'] == 'main'
	start_and_cancel(page, 'campus')
	print('Built and started a wizard project from a new 8,760-hour CSV.')


def upload_partition_cancel(page):
	new_project(page, 'uploaded')
	page.locator('#upload').check()
	# Clearing an invalid replacement must also remove its validation banner.
	options = page.locator('#additionalLoadshapeMeterSelect option')
	expect(options).not_to_have_count(1)
	file = page.locator('[name=LOAD_CSV]')
	file.set_input_files(dict(name='short.csv', mimeType='text/csv', buffer=b'clinic\n1\n'))
	expect(page.locator('#csvLoadParserView .caution')).to_be_visible()
	expect(options).to_have_count(1)
	page.locator('#csvLoadParserView .remove-btn').click()
	expect(page.locator('#csvLoadParserView .caution')).to_have_count(0)
	file.set_input_files(FIXTURES / 'lehigh_load.csv')
	expect(options).not_to_have_count(1)
	page.locator('[name=BASE_DSS_NAME]').set_input_files(FIXTURES / 'lehigh_base_phased.dss')
	upload_circuit(page)
	page.locator('#backupForm summary').click()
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
	offline = page.frame_locator('#previewIframe').locator('#circuit-schematic')
	expect(offline).to_be_visible()
	expect(offline.locator('.map-title strong')).to_have_text('3 microgrids')
	for name, island in islands.items():
		expect(offline.locator('.map-group').filter(has_text=name)).to_contain_text(f"{len(island['loads'])} loads")
		expect(offline.locator(f'[data-switch="{island["switch"]}"]')).to_be_visible()
	offline.locator('.map-legend [data-node^="switch-"]').first.click()
	expect(offline.locator('[data-switch].selected')).to_have_count(1)
	expect(offline).to_contain_text('634a_data_center')
	expect(offline.locator('svg circle').first).to_be_visible()
	expect(page.locator('#previewIframe')).to_be_visible()
	expect(page.locator('#fuel-summary')).to_contain_text('3 × 4,000 gal')
	page.locator('#fuelScope').select_option('island')
	expect(page.locator('#fuelAvailable')).to_have_value('4000')
	page.locator('#fuelScope').select_option('site')
	expect(page.locator('#fuelAvailable')).to_have_value('12000')
	page.locator('#tank-limits summary').click()
	tank = page.get_by_label('mg0 tank limit (gal)')
	tank.fill('13000')
	expect(page.locator('#project-next')).to_contain_text('Check the fuel limit')
	page.locator('#submitEverything').click()
	expect(page.locator('#project-error')).to_contain_text('above the site limit')
	tank.fill('5000')
	expect(page.locator('#fuel-summary')).to_contain_text('2 × 3,500 gal')
	with page.expect_response('**/previewPartitions') as again:
		page.locator('#previewPartitionsButton').click()
	assert again.value.ok
	expect(page.locator('#previewIframe')).to_be_visible()
	expect(tank).to_have_value('5000')
	expect(page.locator('#project-next')).to_have_text('Ready to run')
	print('DSS upload, tank limits and three-island re-preview succeeded.')
	start_and_cancel(page, 'uploaded')
	page.goto('/edit/uploaded')
	expect(page.locator('#fuelAvailable')).to_have_value('12000')
	expect(page.locator('#fuel-summary')).to_contain_text('2 × 3,500 gal')
	expect(tank).to_have_value('5000')
	expect(page.locator('#discountRate')).to_have_value('8.3')


def start_project(page, name):
	expect(page.locator('#submitEverything')).to_be_enabled()
	with page.expect_response('**/run') as response:
		page.locator('#submitEverything').click()
	assert response.value.status == 202
	page.wait_for_url('**/load/' + name)


def start_and_cancel(page, name):
	start_project(page, name)
	page.once('dialog', lambda dialog: dialog.accept())
	with page.expect_response('**/cancel/' + name) as response:
		page.locator('#cancel-run').click()
	assert response.value.status == 202
	expect(page.locator('#header-text')).to_contain_text('was cancelled', timeout=12000)
	print('Cancelled the active run.')


def duplicate_edit_results(page):
	from tests.browser_report_links import report_links
	report_links(page)
	page.goto('/')
	expect(page.locator('[data-project=lehigh1mg] .status')).to_contain_text('Finished')
	page.once('dialog', lambda dialog: dialog.accept('copy'))
	page.get_by_role('button', name='Duplicate lehigh1mg').click()
	page.get_by_role('button', name='Compare projects').click()
	page.get_by_label('Baseline').select_option('lehigh1mg')
	alternative = page.get_by_label('Alternative')
	expect(alternative.locator('option[value=lehigh1mg]')).to_have_attribute('disabled', '')
	alternative.select_option('copy')
	page.get_by_role('button', name='Compare', exact=True).click()
	# A duplicate must meet the same outage target for the same number of starts.
	expect(page.get_by_role('row', name='Starts meeting target').get_by_role('cell').last).to_have_text('0')
	from tests.browser_compare import comparison_downloads
	comparison_downloads(page)
	page.get_by_role('link', name='copy', exact=True).click()
	page.wait_for_url('**/projects/copy/output_final.html')
	frame = page.frame_locator('section[data-content=Overview] iframe')
	expect(frame.get_by_text('Overview of Microgrid Results')).to_be_visible()
	expect(frame.locator('.plotly-graph-div .main-svg').first).to_be_visible()
	# A desktop-width SVG clips the rightmost islands on Letter/A4. Printing
	# should shrink it without permanently changing the interactive report.
	widths = frame.locator('.plotly-graph-div').first.evaluate("""chart => {
		const width = () => chart.querySelector('.main-svg').getBoundingClientRect().width;
		const screen = width();
		const closed = [...document.querySelectorAll("details:not([open])")];
		window.dispatchEvent(new Event('beforeprint'));
		const paper = width();
		const shown = closed.every(section => section.open);
		window.dispatchEvent(new Event('afterprint'));
		return [screen, paper, width(), shown, closed.every(section => !section.open)];
	}""")
	assert all(widths[3:]), widths
	assert 0 < widths[1] <= 688 < widths[0] == widths[2], widths
	# Interconnection is a stack of six frames. Test both the first visit
	# (deferred frames) and a return visit to a different chart.
	for target in ('timeseries_load.csv.plot.html', 'hosting_capacity/traditionalGraphTable.html'):
		frame.locator(f'a[href="{target}"]').click()
		chart = page.locator(f'section[data-content=Interconnection] iframe[src="{target}"]')
		expect(chart).to_be_focused()
		expect(chart).to_be_in_viewport(ratio=0.99)
		assert chart.bounding_box()['y'] >= page.locator('header').bounding_box()['height']
		if not page.get_by_role('button', name='Overview').is_visible():
			page.get_by_role('button', name='Reports').click()
		page.get_by_role('button', name='Overview').click()
	page.get_by_role('button', name='Inputs').click()
	expect(page.frame_locator('section[data-content=Inputs] iframe').locator('[name=MODEL_DIR]')).to_have_value('copy')
	page.get_by_role('link', name='Edit').click()
	page.wait_for_url('**/edit/copy')
	expect(page.locator('#load-test-files')).to_have_count(0)
	name = page.locator('[name=MODEL_DIR]')
	expect(name).to_have_value('copy')
	expect(name).to_be_editable()
	expect(page.locator('#criticalLoadsSelect input:checked').first).to_be_visible()
	expect(page.locator('#oldPartitionPreview')).to_be_visible()
	expect(page.locator('#fuelScope')).to_have_value('island')
	expect(page.locator('#critical-summary')).to_contain_text('78.5 MWh')
	page.locator('#tank-limits summary').click()
	tank = page.get_by_label('mg0 tank limit (gal)')
	tank.fill('9000')
	page.reload()
	expect(tank).to_have_value('9000')
	expect(page.locator('#run-summary')).to_contain_text('Historical assessment')
	page.locator('#backupForm .remove-btn').click()
	expect(page.locator('#run-summary')).to_contain_text('No historical assessment')
	if not page.locator('#DESCRIPTION').is_visible():
		page.get_by_text('Project description', exact=True).click()
	page.locator('#DESCRIPTION').fill('Updated study')
	rename = page.get_by_role('button', name='Rename', exact=True)
	expect(rename).to_be_disabled()
	name.fill('copy-2')
	page.locator('#submitEverything').click()
	expect(page.locator('#project-error')).to_contain_text('Click Rename')
	expect(name).to_be_focused()
	# At phone width Rename wraps below the field, where a tooltip used to block it.
	desktop = page.viewport_size
	page.set_viewport_size({'width': 320, 'height': 800})
	with page.expect_response('**/rename?edit=*') as renamed:
		rename.click()
	assert renamed.value.status == 200
	page.set_viewport_size(desktop)
	page.wait_for_url('**/edit/copy-2')
	expect(rename).to_be_disabled()
	expect(page.locator('#DESCRIPTION')).to_have_value('Updated study')
	expect(page.locator('#oldPartitionPreview')).to_be_visible()
	page.reload()
	expect(name).to_have_value('copy-2')
	expect(page.locator('#DESCRIPTION')).to_have_value('Updated study')
	expect(page.locator('#criticalLoadsSelect input:checked').first).to_be_visible()
	page.goto('/')
	expect(page.get_by_role('link', name='copy', exact=True)).to_have_count(0)
	page.get_by_role('link', name='copy-2', exact=True).click()
	page.wait_for_url('**/projects/copy-2/output_final.html')
	expect(page.get_by_role('link', name='Edit')).to_have_attribute('href', '/edit/copy-2')
	expect(page.locator('header')).to_contain_text('copy-2')
	print('Duplicated, renamed and reopened the saved Lehigh report without a new run.')


def lehigh_demo(page):
	"""Run the unmodified demo against a disposable release container with live solvers."""
	page.goto('/')
	page.get_by_role('link', name='New Project').click()
	name = load_lehigh(page)
	start_project(page, name)
	# Let the progress page do its own polling and redirect. A stopped worker
	# hides the spinner and must fail immediately, not after the solver timeout.
	page.locator('.spinner-container[hidden], section[data-content=Overview] iframe').wait_for(
		state='attached', timeout=20 * 60_000)
	if not page.url.endswith(f'/data/projects/{name}/output_final.html'):
		raise AssertionError(f'{name}: {page.title()}')
	overview = page.frame_locator('section[data-content=Overview] iframe')
	expect(overview.get_by_text('Overview of Microgrid Results')).to_be_visible(timeout=30000)
	expect(overview.locator('#coverage tbody tr')).to_contain_text(' / 8,760')
	print(name)  # The container checks the files for this exact project.


def smoke(base, *, demo=False):
	chrome = os.environ.get('CHROME_BIN') or shutil.which('google-chrome') or shutil.which('chromium')
	if not chrome:
		raise RuntimeError('Install Chrome or set CHROME_BIN.')
	with sync_playwright() as playwright:
		browser = playwright.chromium.launch(executable_path=chrome, args=['--disable-gpu'])
		checks = (lehigh_demo,) if demo else (editor_check, editor_startup, project_controls, help_page, saved_drafts,
			manual_project, test_files, duplicate_edit_results, wizard, upload_partition_cancel)
		for check in checks:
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
				print(f'{check.__name__} failed at {page.url}. Browser errors: {errors}', file=sys.stderr, flush=True)
				raise
			page.close()
		browser.close()


if __name__ == '__main__':
	if '--lehigh-demo' in sys.argv:
		smoke('http://127.0.0.1:5000', demo=True)
		sys.exit(0)
	start = time.monotonic()
	if '--docker' in sys.argv:
		smoke('http://127.0.0.1:5001')
	else:
		with local_server() as base:
			smoke(base)
	print(f'Browser smoke passed in {time.monotonic() - start:.1f} s.')
