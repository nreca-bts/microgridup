"""Convert actual timestamped input through the same CSV picker as a normal upload."""
from datetime import datetime, timedelta
from playwright.sync_api import expect


def interval_import(page):
    page.goto('/edit/lehigh1mg')
    panel = page.locator('#ami-import')
    panel.locator('summary').click()
    source = panel.get_by_label('Interval CSV')
    use = panel.get_by_role('button', name='Use hourly loads')
    status = panel.get_by_role('status')
    panel.get_by_role('combobox', name='Interval').select_option('30')
    panel.get_by_role('combobox', name='Readings').select_option('kWh')
    panel.get_by_role('combobox', name='Timestamp').select_option('end')
    expect(use).to_be_disabled()
    file = dict(name='ami.csv', mimeType='text/csv')
    source.set_input_files(dict(**file, buffer=b'Time,004\n2025-01-01 00:30,2\n2025-01-01 01:30,3'))
    expect(status).to_contain_text('Gap')
    expect(use).to_be_disabled()
    expect(page.locator('#LOAD_CSV_NAME')).to_have_count(1)
    start = datetime(2025, 1, 1)
    text = 'Time,004,export\n' + ''.join(
        f'{start + timedelta(minutes=30 * (i + 1))},{i % 2 + 2},-0.5\n' for i in range(17520))
    source.set_input_files(dict(**file, buffer=text.encode()))
    expect(status).to_contain_text('35,040 net kWh')
    expect(status).to_contain_text('2025')
    page.once('dialog', lambda dialog: dialog.dismiss())
    use.click()
    expect(page.locator('#LOAD_CSV_NAME')).to_have_count(1)
    expect(page.locator('#year')).to_have_value('2017')
    page.once('dialog', lambda dialog: dialog.accept())
    use.click()
    expect(page.locator('#year')).to_have_value('2025')
    expect(page.locator('#additionalLoadshapeMeterSelect option')).to_have_count(3)
    expect(page.locator('#additionalLoadshapeMeterSelect')).to_contain_text('004')
    assert page.locator('#LOAD_CSV').evaluate("el => el.files[0].text().then(s => s.split('\\n').slice(0, 2))") == [
        'hour,004,export', '1,5,-1']
    assert page.evaluate("window.csvLoadParser.getLoads().map(load => load.getProperty('kw'))") == [5, 0]
    print('Imported half-hour kWh from a timestamped CSV, rejected missing readings and kept signed exports.')
