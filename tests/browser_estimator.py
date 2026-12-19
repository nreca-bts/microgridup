"""Drive the building picker through the normal meter parser and wizard."""
import csv
import re
from playwright.sync_api import expect


def building_estimates(page):
	page.goto('/new')
	page.locator('#MODEL_DIR').fill('estimated')
	page.locator('#year').fill('2017')
	panel = page.locator('#building-estimator')
	panel.locator('summary').click()
	city = panel.get_by_label('Reference climate')
	row = panel.locator('.building').first
	use = panel.get_by_role('button', name='Use these loads')
	expect(use).to_be_enabled()
	expect(row).to_contain_text('86,224 kWh/yr')
	city.select_option('Seattle')
	expect(use).to_be_enabled()
	city.select_option('Chicago')
	expect(row).to_contain_text('86,224 kWh/yr')
	row.get_by_label('Building type').select_option('Outpatient')
	expect(row.get_by_label('Value')).to_have_value('40946')
	row.get_by_label('Meter name').fill('clinic')
	row.get_by_label('Scale by').select_option('peak')
	row.get_by_label('Value').fill('150')
	panel.get_by_role('button', name='Add building').click()
	second = panel.locator('.building').last
	second.get_by_label('Meter name').fill('CLINIC')
	expect(use).to_be_disabled()
	expect(panel.get_by_role('status')).to_contain_text('unique')
	second.get_by_label('Meter name').fill('admin')
	second.get_by_label('Scale by').select_option('energy')
	second.get_by_label('Value').fill('125000')
	expect(use).to_be_enabled()
	expect(panel.locator('polyline').first).to_be_visible()
	with page.expect_download() as download:
		panel.get_by_role('button', name='Download CSV').click()
	with download.value.path().open() as f:
		reader = csv.DictReader(f)
		assert reader.fieldnames == ['hour', 'clinic', 'admin']
		records = list(reader)
		assert len(records) == 8760 and records[-1]['hour'] == '8760'
		assert max(float(r['clinic']) for r in records) == 150
		assert abs(sum(float(r['admin']) for r in records) - 125000) < 0.01
	for width in (320, 1280):
		page.set_viewport_size({'width': width, 'height': 850})
		assert panel.evaluate('p => p.scrollWidth <= p.clientWidth + 1')
	use.click()
	expect(page.locator('#additionalLoadshapeMeterSelect option')).to_have_count(3)
	page.locator('#wizard').check()
	page.locator('#latitude').fill('41.9')
	page.locator('#longitude').fill('-87.6')
	for meter in ('clinic', 'admin'):
		page.get_by_label('Meter', exact=True).select_option(meter)
		page.get_by_role('button', name='Add Element').click()
	expect(page.locator('[data-meter="element.clinic"][data-property="kw"]')).to_have_value('150')
	page.get_by_role('button', name='Submit circuit').click()
	expect(page.locator('#criticalLoadsSelect')).to_contain_text('clinic')
	expect(page.locator('#criticalLoadsSelect')).to_contain_text('admin')
	expect(page.locator('#load-summary')).to_contain_text('2 of 2')
	page.once('dialog', lambda d: d.dismiss())
	row.get_by_label('Value').fill('200')
	use.click()
	expect(page.locator('[data-meter="element.clinic"][data-property="kw"]')).to_have_value('150')
	page.once('dialog', lambda d: d.accept())
	use.click()
	expect(page.locator('[data-meter="element.clinic"][data-property="kw"]')).to_have_value('200')
	expect(page.locator('#criticalLoadsSelect')).to_have_count(0)
	# The existing editor has a saved filename instead of an upload picker.
	page.goto('/edit/lehigh1mg')
	panel.locator('summary').click()
	expect(use).to_be_enabled()
	reuse = panel.get_by_role('button', name='Use circuit meter names')
	expect(reuse).to_be_visible()
	page.once('dialog', lambda d: d.accept())
	reuse.click()
	expect(panel.locator('.building')).to_have_count(15)
	page.once('dialog', lambda d: d.accept())
	use.click()
	expect(page.locator('#LOAD_CSV_NAME')).to_have_count(0)
	expect(page.locator('#LOAD_CSV')).to_have_value(re.compile(r'estimated-.*[.]csv$'))
	expect(page.locator('#load-summary')).to_contain_text('15 of 15')
	expect(page.locator('#additionalLoadshapeMeterSelect option')).to_have_count(16)
	print('Estimated a clinic and office, downloaded 8,760 hours, checked the wizard and reused 15 circuit meter names.')
