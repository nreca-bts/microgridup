"""Exercise report history in the browser, including deferred iframe requests."""
from playwright.sync_api import expect


def report_links(page):
	path = '/data/projects/lehigh1mg/output_final.html'
	report = page.locator('article section:not(.hidden)')
	active = page.locator('#reports [aria-current=page]')
	island = page.frame_locator('section[data-content=island-1] iframe')
	page.goto(path)
	menu = page.get_by_role('button', name='Reports', exact=True)
	drawer = page.locator('#reports')
	assert menu.bounding_box()['x'] > page.viewport_size['width'] / 2
	menu.press('Enter')
	expect(active).to_be_focused()
	expect(drawer).to_be_in_viewport(ratio=0.99)
	assert drawer.bounding_box()['x'] > page.viewport_size['width'] / 2
	page.get_by_role('button', name='Microgrids').click()
	page.get_by_role('button', name='mg0', exact=True).click()
	expect(island.get_by_text('Generation and storage costs')).to_be_visible()
	assert page.url.endswith('#microgrid/mg0')
	# Clicking the active report again should not add a dummy Back step.
	page.get_by_role('button', name='mg0', exact=True).click()
	page.get_by_role('button', name='Files', exact=True).click()
	expect(report).to_have_attribute('data-content', 'Files')
	assert page.url.endswith('#files')
	search = report.get_by_role('searchbox', name='Filter files')
	meters = report.get_by_role('link', name='loads.csv', exact=True)
	search.fill('no-such-file')
	expect(report.get_by_role('status')).to_have_text('No matching files')
	expect(meters).to_be_hidden()
	search.fill('LOADS.CSV')
	expect(meters).to_be_visible()
	expect(meters).to_have_attribute('href', '/rfile/lehigh1mg/loads.csv')
	assert page.request.head(meters.get_attribute('href')).ok
	search.fill('')
	page.go_back()
	expect(active).to_have_text('mg0')
	expect(island.get_by_text('Generation and storage costs')).to_be_visible()
	page.go_back()
	expect(report).to_have_attribute('data-content', 'Overview')
	page.go_forward()
	expect(report).to_have_attribute('data-content', 'island-1')
	page.reload()
	expect(island.get_by_text('Generation and storage costs')).to_be_visible()
	menu.click()
	expect(active).to_be_focused()
	page.keyboard.press('Escape')
	expect(menu).to_be_focused()
	expect(drawer).to_be_hidden()

	# At phone widths selecting a report closes the drawer and keeps the header in view.
	desktop = page.viewport_size
	page.set_viewport_size({'width': 320, 'height': 600})
	menu.click()
	page.get_by_role('button', name='Files', exact=True).click()
	expect(drawer).to_be_hidden()
	expect(meters).to_be_visible()
	expect(page.get_by_role('link', name='Help')).to_be_in_viewport(ratio=1)
	assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
	page.set_viewport_size(desktop)

	# A saved link can outlive an island or an optional report.
	for missing in ('microgrid/gone', 'resilience', '%FF'):
		page.goto(path + '#' + missing)
		expect(active).to_have_text('Overview')
		expect(report).to_have_attribute('data-content', 'Overview')
	print('Opened and reloaded a linked microgrid report, followed Back and Forward and recovered from missing tabs.')
