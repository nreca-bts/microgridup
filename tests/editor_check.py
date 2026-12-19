"""Exercise the same read-only check used by a signed-in deployment operator."""
import os
import shutil

from playwright.sync_api import expect, sync_playwright


def editor_check(page):
    requests = []
    page.on('request', lambda request: requests.append((request.method, request.url)))
    # An in-tab draft must survive loading and removing the probe frame.
    page.add_init_script("""if (window.self === window.top) {
        sessionStorage.setItem('microgridup:draft:/new', 'keep');
    }""")
    page.goto('/')
    footer = page.locator('.build-info')
    expect(footer.locator('a, button, [tabindex]')).to_have_count(0)
    label = footer.inner_text()
    if os.environ.get('EXPECTED_MGU_VERSION'):
        assert label == 'MicrogridUP ' + os.environ['EXPECTED_MGU_VERSION'], label
    # Operators and release checks access diagnostics directly.
    page.goto('/static/editor-check.html')
    expect(page.locator('#version')).to_have_text(label)
    page.locator('#diagnostics summary').click()
    expect(page.locator('#details')).to_contain_text('OMF commit')
    expect(page.locator('#result')).to_have_attribute('data-status', 'passed', timeout=22000)
    assert page.evaluate("sessionStorage.getItem('microgridup:draft:/new')") == 'keep'
    assert all(method == 'GET' for method, url in requests), requests
    assert any(url.endswith('/new') for method, url in requests)
    print('The deployed editor initialized and opened the circuit builder with read-only requests.')


def check_release():
    # Target the actual release image while it's still on the build runner.
    base = 'http://127.0.0.1:5000'
    chrome = os.environ.get('CHROME_BIN') or shutil.which('google-chrome') or shutil.which('chromium')
    if not chrome:
        raise RuntimeError('Install Chrome or set CHROME_BIN.')
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chrome, args=['--disable-gpu'])
        page = browser.new_page(base_url=base)
        page.route('**/*', lambda route: route.continue_() if route.request.method == 'GET'
                   and route.request.url.startswith(base + '/') else route.abort())
        editor_check(page)
        # A stale module may load with HTTP 200 but lack a required export.
        page.route('**/static/js/components/projectForm.js?*', lambda route:
                   route.fulfill(content_type='text/javascript', body='export const stale = true;'))
        page.reload()
        expect(page.locator('#result')).to_have_attribute('data-status', 'failed')
        expect(page.locator('#result')).to_contain_text('Run Project did not initialize')
        print('Detected a stale project module.')
        browser.close()


if __name__ == '__main__':
    check_release()
