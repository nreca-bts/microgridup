"""Wait for the circuit snapshot before checking meters or restoring selections."""


def upload_circuit(page):
    with page.expect_response('**/uploadDss', timeout=30000) as response:
        page.locator('#upload-file-btn').click()
    assert response.value.ok, response.value.status
