import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { captureSettings, restoreSettings, wizardProperties } from '../../static/js/components/projectDraft.js';
import { fetchProject, runDestination } from '../../static/js/components/projectForm.js';

describe('Project draft', () => {
    it('round trips typed and unchecked values through validation without file fields', () => {
        const calls = [];
        const record = event => calls.push(event.type);
        const cost = {id: 'solarCost', value: '1100.23', dispatchEvent: record};
        const enabled = {id: 'wind', type: 'checkbox', checked: false, dispatchEvent: record};
        const profile = {id: 'load', type: 'file', value: 'loads.csv'};
        const previous = {id: 'saved', readOnly: true, value: 'circuit.dss'};
        const settings = captureSettings([cost, enabled, profile, previous]);
        assert.deepEqual(settings, {solarCost: '1100.23', wind: false});
        cost.value = '';
        enabled.checked = true;
        restoreSettings([cost, enabled, profile, previous], {...settings, load: 'other.csv', saved: 'other.dss'});
        assert.equal(cost.value, '1100.23');
        assert.equal(enabled.checked, false);
        assert.equal(profile.value, 'loads.csv');
        assert.equal(previous.value, 'circuit.dss');
        assert.deepEqual(calls, ['input', 'change', 'input', 'change']);
    });

    it('never changes an unavailable choice or a control absent from the saved page', () => {
        const rate = {id: 'rate', value: 'new', options: [{value: 'new'}]};
        const extra = {id: 'added', value: '42'};
        restoreSettings([rate, extra], {rate: 'retired'});
        assert.equal(rate.value, 'new');
        assert.equal(extra.value, '42');
    });

    it('retains circuit properties but excludes all meter readings without mutating the builder', () => {
        const props = {name: '004', type: 'load', parent: 'element.main', kw: 6, loadProfile: [2, 6]};
        assert.deepEqual(wizardProperties([{getProperties: () => props}]),
            [{name: '004', type: 'load', parent: 'element.main', kw: 6}]);
        assert.deepEqual(props.loadProfile, [2, 6]);
    });
});

describe('Run handoff', () => {
    it('pins saved files and runs to the selected edit or retry, leaving New unversioned', t => {
        const note = {dataset: {revision: 'abcd'}};
        const send = t.mock.method(globalThis, 'fetch', () => {});
        globalThis.document = {getElementById: id => id === 'retry-note' ? note : null};
        t.after(() => { delete globalThis.document; });
        const options = {method: 'POST'};
        fetchProject('/rfile/west/loads_original.csv');
        fetchProject('/run', options);
        const form = {dataset: {editRevision: 'ef12'}};
        globalThis.document.getElementById = id => id === 'modelInfoForm' ? form : null;
        fetchProject('/rfile/west/loads.csv');
        fetchProject('/run', options);
        delete form.dataset.editRevision;
        fetchProject('/run', options);
        assert.deepEqual(send.mock.calls.map(call => call.arguments), [
            ['/rfile/west/loads_original.csv?retry=abcd', undefined],
            ['/run?retry=abcd', options],
            ['/rfile/west/loads.csv?edit=ef12', undefined],
            ['/run?edit=ef12', options],
            ['/run', options],
        ]);
    });

    it('opens a valid result immediately and rejects a different project', async () => {
        assert.equal(await runDestination(Response.json({url: '/load/site'}), 'site'), '/load/site');
        await assert.rejects(runDestination(Response.json({url: '/load/other'}), 'site'), /could not open/i);
    });

    it('keeps meaningful errors on the form even if the server returned HTML', async () => {
        await assert.rejects(runDestination(Response.json({message: 'Missing switch'}, {status: 422}), 'site'), /Missing switch/);
        await assert.rejects(runDestination(new Response('<html>', {status: 503}), 'site'), /HTTP 503/);
        await assert.rejects(runDestination(new Response('<html>'), 'site'), /could not open/i);
    });
});
