"""Save and reopen incomplete new studies locally, without starting a run."""
from pathlib import Path
from playwright.sync_api import expect

from tests.browser_upload import upload_circuit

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
    growth = page.locator('#meter-growth')
    picker = growth.get_by_label('Meter growth (%)', exact=True)
    rate = growth.get_by_label('clinic growth (%)', exact=True)
    page.get_by_text('Load growth and additional profiles', exact=True).click()
    picker.select_option('clinic')
    expect(picker).to_be_disabled()
    rate.fill('-101')
    expect(page.locator('#project-next')).to_contain_text('Check meter growth')
    rate.fill('-12.5')
    expect(page.locator('#load-summary')).to_contain_text('35 kW coincident peak')
    page.locator('#wizard').check()
    page.locator('#latitude').fill('39.78')
    page.locator('#longitude').fill('-89.65')
    page.get_by_label('Meter', exact=True).select_option('clinic')
    page.get_by_role('button', name='Add Element').click()
    page.get_by_label('clinic reactive power input').select_option('kvar')
    kvar = page.get_by_label('clinic kvar at peak', exact=True)
    kvar.fill('14.5')
    page.locator('#outageDuration').fill('36')
    page.get_by_text('Simulation settings', exact=True).click()
    solve_mode = page.locator('#solverTolerance')
    expect(solve_mode).to_have_value('0.05')
    solve_mode.select_option('0.15')
    expect(page.locator('#run-summary')).to_contain_text('Quick solve')
    page.locator('#project-next').scroll_into_view_if_needed()
    save.click()
    expect(status).to_contain_text('Saved draft · clinic')
    expect(status).to_be_in_viewport()
    reopen()
    expect(kvar).to_have_value('14.5')
    expect(page.locator('#latitude')).to_have_value('39.78')
    expect(page.locator('#circuitTableView')).to_contain_text('350,400 kWh')
    expect(page.locator('#outageDuration')).to_have_value('36')
    expect(solve_mode).to_have_value('0.15')
    expect(page.locator('#run-summary')).to_contain_text('Quick solve')
    expect(rate).to_have_value('-12.5')
    expect(page.locator('#load-summary')).to_contain_text('35 kW coincident peak')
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

    # Keep adjustments visible for correction if the next CSV has different names.
    page.get_by_text('Load growth and additional profiles', exact=True).click()
    page.locator('#LOAD_CSV').set_input_files(dict(
        name='other.csv', mimeType='text/csv', buffer=b'004\n' + 8760 * b'10\n'))
    expect(growth).to_contain_text('Missing from the CSV')
    growth.get_by_role('button', name='Remove growth for clinic').click()
    picker.select_option('004')
    growth.get_by_label('004 growth (%)', exact=True).fill('10')
    expect(page.locator('#load-summary')).to_contain_text('11 kW coincident peak')
    assert page.locator('#modelInfoForm').evaluate(
        "form => new FormData(form).get('LOAD_GROWTH_SPECIFIC')") == '{"004":10}'
    growth.locator('summary').click()
    growth.locator('textarea').fill('{"004": 20}')
    expect(growth.get_by_label('004 growth (%)', exact=True)).to_have_value('20')

    # Keep the draft file independent of an uploaded file that has already
    # been submitted, and re-apply the roster only to the identical circuit.
    page.goto('/new')
    page.locator('#MODEL_DIR').fill('uploaded')
    page.locator('#LOAD_CSV').set_input_files(FIXTURES / 'lehigh_load.csv')
    page.locator('#upload').check()
    page.locator('#BASE_DSS_NAME').set_input_files(FIXTURES / 'lehigh_base_phased.dss')
    upload_circuit(page)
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
    upload_circuit(page)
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
