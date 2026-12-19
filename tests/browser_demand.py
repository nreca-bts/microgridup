"""Preview demand changes on the saved Lehigh study without submitting it."""
from playwright.sync_api import expect


def demand_preview(page):
	page.goto('/edit/lehigh1mg')
	loads = page.locator('#load-summary')
	critical = page.locator('#critical-summary')
	fuel = page.locator('#fuel-summary')
	extra = page.locator('#ADDITIONAL_LOADSHAPE')
	meter = page.locator('#additionalLoadshapeMeterSelect')
	curve = page.locator('#load-duration')
	expect(loads).to_contain_text('15 of 15 circuit loads matched')
	expect(fuel).to_contain_text('69.5 h at 2,262.2 kW')
	windows = page.locator('#fuel-windows')
	windows.locator('summary').click()
	row = windows.locator('tbody tr')
	expect(row).to_contain_text('+6,011.9')
	curve.locator('summary').click()
	expect(curve.locator('polyline')).to_be_visible()
	expect(curve).to_contain_text('Average 1,492.9 kW · Minimum 789.4 kW · Load factor 55%')
	page.get_by_text('Load growth and additional profiles', exact=True).click()
	extra.set_input_files(dict(name='more.csv', mimeType='text/csv', buffer=b'100\n' * 8760))
	expect(loads).to_contain_text('Select a meter')
	expect(curve).to_be_hidden()
	meter.select_option('634a_data_center')
	expect(fuel).to_contain_text('66.6 h at 2,362.2 kW')
	page.locator('#LOAD_GROWTH_PERCENT').fill('10')
	page.locator('#meter-growth select').select_option('634a_data_center')
	page.get_by_label('634a_data_center growth (%)', exact=True).fill('5')
	expect(loads).to_contain_text('3,092.2 kW coincident peak')
	expect(loads).to_contain_text('2,713.1 kW peak before adjustments')
	expect(curve).to_contain_text('Peak 3,092.2 kW')
	expect(critical).to_contain_text('2,595.8 kW')
	meter.select_option('670b_residential2')  # Noncritical
	expect(critical).to_contain_text('2,495.8 kW')
	expect(fuel).to_contain_text('63 h at 2,495.8 kW')
	extra.set_input_files(dict(name='bad.csv', mimeType='text/csv', buffer=b'100\n\n'))
	expect(loads).to_contain_text('needs 8,760 hourly')
	expect(page.locator('#project-next')).to_contain_text('Check the additional loadshape')
	expect(fuel).not_to_contain_text('13.1 kWh/gal')
	expect(windows).to_be_hidden()
	extra.locator('..').get_by_role('button', name='Remove File').click()
	expect(loads).to_contain_text('2,992.2 kW coincident peak')
	expect(curve).to_be_visible()
	expect(windows).to_be_visible()
	page.goto('/edit/lehigh1mg')
	windows.locator('summary').click()
	page.locator('#outageDuration').fill('24')
	expect(row.locator('td')).to_have_text(['24', '69.5', '12,000', '3,005.9', '3,012.1', '+8,987.9'])
	# Imported Python projects can carry a local target, even when editing
	# the global duration. Load that record through the saved layout path.
	page.evaluate('''() => {
		window.createReoptParametersMVC({mg0: {parameter_overrides: {
			reopt_inputs: {outageDuration: 48, fuelAvailable: 3000}
		}}});
		document.dispatchEvent(new Event('partitionschanged'));
	}''')
	expect(row.locator('td')).to_have_text(['48', '17.4', '3,000', '5,988.1', '5,988.1', '−2,988.1'])
	page.locator('#outageDuration').fill('72')
	expect(row.locator('td').first).to_have_text('48')
	print('Demand, load duration and fuel previews followed growth, meter changes and local targets.')
