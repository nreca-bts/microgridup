"""Check the playbook at desktop and phone widths using local files."""
from playwright.sync_api import expect


def help_page(page):
	page.goto('/doc#overview_1')
	contents = page.get_by_role('navigation', name='Help sections')
	toggle = contents.locator('summary')
	article = page.locator('article')
	expect(page.get_by_role('link', name='MicrogridUP » Help')).to_have_attribute('href', '/')
	assert page.locator('article img').evaluate_all('images => images.length && images.every(img => img.naturalWidth > 0)')
	expect(contents.locator('[aria-current]')).to_have_attribute('href', '#overview_1')
	expect(contents.locator('[aria-current]')).to_be_in_viewport()
	expect(article.locator('#overview_1')).to_be_in_viewport()
	assert contents.bounding_box()['x'] < article.bounding_box()['x']
	contents.get_by_role('link', name='Codes and Standards').click()
	expect(article.locator('#codes-and-standards')).to_be_in_viewport()
	assert contents.bounding_box()['y'] == page.locator('header').bounding_box()['height']
	assert contents.locator('.toc').evaluate('list => list.scrollTop > 0')
	page.go_back()
	expect(contents.locator('[aria-current]')).to_have_attribute('href', '#overview_1')
	expect(contents.locator('[aria-current]')).to_be_in_viewport()

	page.set_viewport_size({'width': 320, 'height': 720})
	steps = contents.get_by_role('link', name='Step 1. Site and data')
	expect(steps).to_be_hidden()
	toggle.press('Enter')
	expect(steps).to_be_visible()
	steps.press('Escape')
	expect(toggle).to_be_focused()
	toggle.press('Enter')
	steps.press('Enter')
	expect(steps).to_be_hidden()
	target = article.locator('#step-1-site-and-data')
	expect(target).to_be_focused()
	assert target.bounding_box()['y'] >= contents.bounding_box()['y'] + contents.bounding_box()['height']
	assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
	print('Help links, illustrations, keyboard navigation and mobile contents passed.')
