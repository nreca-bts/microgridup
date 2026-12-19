"""Exercise the comparison export using the duplicate created in browser_smoke."""
import csv

from playwright.sync_api import expect


def comparison_downloads(page):
	# A byte-for-byte duplicate has no starts for which only one study succeeds.
	expect(page.get_by_text('hourly readings for each assigned critical meter')).to_be_visible()
	expect(page.locator('.starts dd').nth(1)).to_have_text('0')
	expect(page.locator('.starts dd').nth(2)).to_have_text('0')
	expect(page.get_by_role('link', name='Download changed starts (CSV)')).to_have_count(0)
	with page.expect_download() as download:
		page.get_by_role('link', name='Download comparison (CSV)').click()
	assert download.value.suggested_filename == 'comparison.csv'
	with download.value.path().open(encoding='utf-8-sig', newline='') as file:
		rows = list(csv.reader(file))
	assert any(row[1] == 'Starts meeting target (of 8,760)' and row[4] == '0' for row in rows)
	assert any(row[1] == 'Baseline only' and row[5] == '0' for row in rows)
