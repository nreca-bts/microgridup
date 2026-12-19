"""Save and reopen incomplete new studies locally, without starting a run."""
from pathlib import Path
from playwright.sync_api import expect

FIXTURES = Path(__file__).resolve().parent / 'fixtures'


def saved_drafts(page):
    posts = []
    page.on('request', lambda request: posts.append(request.url) if request.method == 'POST' else None)
    save = page.get_by_role('button', name='Save draft', exact=True)
    resume = page.get_by_role('button', name='Resume draft', exact=True)
    remove = page.get_by_role('button', name='Delete draft', exact=True)
    status = page.locator('#draft-status')

    def reopen():
        page.goto('/new')
        expect(page.locator('#MODEL_DIR')).to_have_value('')
        page.once('dialog', lambda dialog: dialog.accept())
        resume.click()
        expect(status).to_contain_text('Draft restored')
        expect(page.locator('#criticalLoadsSelect')).to_have_count(0)
        expect(page.locator('#previewIframe')).to_have_count(0)

    page.goto('/new')
    page.locator('#MODEL_DIR').fill('clinic')
    page.locator('#LOAD_CSV').set_input_files(dict(
        name='meters.csv', mimeType='text/csv', buffer=b'hour,clinic\n' +
        b''.join(f'{i},40\n'.encode() for i in range(8760))))
    page.locator('#wizard').check()
    page.locator('#latitude').fill('39.78')
    page.locator('#longitude').fill('-89.65')
    page.get_by_label('Meter', exact=True).select_option('clinic')
    page.get_by_role('button', name='Add Element').click()
    page.get_by_label('clinic reactive power input').select_option('kvar')
    kvar = page.get_by_label('clinic kvar at peak', exact=True)
    kvar.fill('14.5')
    page.locator('#outageDuration').fill('36')
    save.click()
    expect(status).to_contain_text('Saved draft · clinic')
    reopen()
    expect(kvar).to_have_value('14.5')
    expect(page.locator('#latitude')).to_have_value('39.78')
    expect(page.locator('#circuitTableView')).to_contain_text('350,400 kWh')
    expect(page.locator('#outageDuration')).to_have_value('36')
    assert not posts, posts

    # A failed replacement must leave the previous draft and editor usable.
    page.locator('#MODEL_DIR').fill('other')
    page.evaluate('''() => {
        File.prototype.arrayBuffer = async () => { throw new DOMException('Full', 'QuotaExceededError'); };
    }''')
    page.once('dialog', lambda dialog: dialog.accept())
    save.click()
    expect(status).to_contain_text('Free some browser storage')
    expect(page.locator('#submitEverything')).to_be_enabled()
    reopen()
    expect(page.locator('#MODEL_DIR')).to_have_value('clinic')

    # Keep the draft file independent of an uploaded file that has already
    # been submitted, and re-apply the roster only to the identical circuit.
    page.goto('/new')
    page.locator('#MODEL_DIR').fill('uploaded')
    page.locator('#LOAD_CSV').set_input_files(FIXTURES / 'lehigh_load.csv')
    page.locator('#upload').check()
    page.locator('#BASE_DSS_NAME').set_input_files(FIXTURES / 'lehigh_base_phased.dss')
    page.locator('#upload-file-btn').click()
    page.locator('#criticalLoadsSelect input').first.check()
    page.locator('#partitionMethod').select_option('branch')
    page.once('dialog', lambda dialog: dialog.dismiss())
    save.click()
    expect(status).to_contain_text('Saved draft · clinic')
    page.once('dialog', lambda dialog: dialog.accept())
    save.click()
    expect(status).to_contain_text('Saved draft · uploaded')
    posts.clear()
    reopen()
    expect(page.locator('#upload')).to_be_checked()
    expect(page.locator('#load-summary')).to_contain_text('15')
    assert page.locator('#BASE_DSS_NAME').evaluate('input => input.files[0].name') == 'lehigh_base_phased.dss'
    assert not posts, posts
    page.locator('#upload-file-btn').click()
    expect(page.locator('#criticalLoadsSelect input:checked')).to_have_count(1)
    expect(page.locator('#partitionMethod')).to_have_value('branch')
    page.once('dialog', lambda dialog: dialog.accept())
    remove.click()
    expect(resume).to_be_hidden()
    expect(page.locator('#MODEL_DIR')).to_have_value('uploaded')
    page.goto('/new')
    expect(save).to_be_enabled()
    expect(resume).to_be_hidden()
    page.add_init_script('''Object.defineProperty(window, "indexedDB", {
        get() { throw new DOMException('Storage blocked', 'SecurityError'); }
    });''')
    page.goto('/new')
    expect(status).to_contain_text('Draft storage unavailable')
    expect(save).to_be_disabled()
    expect(page.locator('#submitEverything')).to_be_enabled()
    print('Saved and resumed a wizard and a DSS upload without running a study.')
