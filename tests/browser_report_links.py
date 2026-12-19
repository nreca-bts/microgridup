"""Exercise report history in the browser, including deferred iframe requests."""
from playwright.sync_api import expect


def report_links(page):
	path = '/data/projects/lehigh1mg/output_final.html'
	report = page.locator('article section:not(.hidden)')
	active = page.locator('#reports [aria-current=page]')
	island = page.frame_locator('section[data-content=island-1] iframe')
	page.goto(path)
	page.get_by_role('button', name='Reports', exact=True).click()
	page.get_by_role('button', name='Microgrids').click()
	page.get_by_role('button', name='mg0', exact=True).click()
	expect(island.get_by_text('Generation and storage costs')).to_be_visible()
	assert page.url.endswith('#microgrid/mg0')
	# Clicking the active report again should not add a dummy Back step.
	page.get_by_role('button', name='mg0', exact=True).click()
	page.get_by_role('button', name='Files', exact=True).click()
	expect(report).to_have_attribute('data-content', 'Files')
	assert page.url.endswith('#files')
	page.go_back()
	expect(active).to_have_text('mg0')
	expect(island.get_by_text('Generation and storage costs')).to_be_visible()
	page.go_back()
	expect(report).to_have_attribute('data-content', 'Overview')
	page.go_forward()
	expect(report).to_have_attribute('data-content', 'island-1')
	page.reload()
	expect(island.get_by_text('Generation and storage costs')).to_be_visible()
	page.get_by_role('button', name='Reports', exact=True).click()
	expect(active).to_be_focused()

	# A saved link can outlive an island or an optional report.
	for missing in ('microgrid/gone', 'resilience', '%FF'):
		page.goto(path + '#' + missing)
		expect(active).to_have_text('Overview')
		expect(report).to_have_attribute('data-content', 'Overview')
	print('Opened and reloaded a linked microgrid report, followed Back and Forward and recovered from missing tabs.')
