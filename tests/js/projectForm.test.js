import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { captureSettings, overrideDraft, restoreOverrides, restoreSettings, wizardProperties } from '../../static/js/components/projectDraft.js';
import { fetchProject, projectChecks, runDestination } from '../../static/js/components/projectForm.js';

describe('Next step and run checks', () => {
    function study(t) {
        const fields = {
            MODEL_DIR: {value: 'hospital'},
            wizard: {checked: false},
            upload: {checked: true},
            partitionMethod: {value: 'branch'},
            partitionCount: {value: '1'},
            outageLocationSelect: {value: ''},
            urdbResponseSwitch: {value: 'false'},
            urdbResponse: {value: ''},
            mgQuantity: {value: '1'},
            manualPartitioningContainer: {style: {}, dataset: {quantity: '1'}}
        };
        const csv = {value: 'meters.csv', type: 'file'};
        const names = ['clinic', 'lab'];
        const selected = names.map(loadId => ({dataset: {loadId}}));
        const columns = ['CLINIC', 'lab', 'extra'];
        const parser = {getLoads: () => columns.map(name => ({getProperty: () => name}))};
        globalThis.document = {
            getElementById: id => fields[id] ?? null,
            querySelector: selector => selector.startsWith('[name=LOAD_CSV]') ? csv : null,
            querySelectorAll: selector => selector === '#criticalLoadsSelect input:checked' ? selected : []
        };
        globalThis.window = {
            filename: 'base.dss', circuitVersion: 'v1', loadsList: names, previewedMicrogrids: {mg0: {}},
            loadAssignmentState: {clinic: 'mg0', lab: null}
        };
        t.after(() => { delete globalThis.document; delete globalThis.window; });
        return {fields, csv, selected, columns, next: () => projectChecks(parser).find(Boolean)};
    }

    it('requires a project name and CSV before directing a new wizard user to site coordinates', t => {
        const {fields, csv, next} = study(t);
        window.circuitVersion = null;
        fields.MODEL_DIR.value = csv.value = '';
        fields.wizard.checked = true;
        fields.latitude = {value: ''};
        fields.longitude = {value: '181'};
        assert.equal(next().target, fields.MODEL_DIR);
        fields.MODEL_DIR.value = 'test';
        assert.equal(next().target, csv);
        csv.value = 'meters.csv';
        assert.equal(next().target, fields.latitude);
        fields.latitude.value = '0';
        assert.equal(next().target, fields.longitude);
        fields.longitude.value = '-180';
        window.circuitModel = {getElements: () => [{}]};
        assert.equal(next().target, '#submit-circuit');
    });

    it('allows extra CSV columns and case differences but flags missing circuit loads', t => {
        const {columns, csv, next} = study(t);
        assert.equal(next(), undefined);
        columns.splice(1, 1);
        assert.equal(next().target, csv);
        assert.match(next().message, /lab/);
    });

    it('requires all critical loads for Manual but allows downstream inference for Load Grouping', t => {
        const {fields, next} = study(t);
        window.previewedMicrogrids = null;
        fields.partitionMethod.value = 'manual';
        assert.equal(next().target, '.multiSelectToggle');
        assert.match(next().message, /lab/);
        fields.partitionMethod.value = 'loadGrouping';
        assert.equal(next().target, '#previewPartitionsButton');
        window.previewedMicrogrids = {mg0: {loads: ['clinic', 'lab']}};
        assert.equal(next(), undefined);
        window.previewedMicrogrids = null;
        fields.partitionMethod.value = 'manual';
        window.loadAssignmentState.lab = 'mg0';
        assert.equal(next(), undefined);
        fields.mgQuantity.value = '2';
        assert.equal(next().target, '#makeManuallyPartitioningContainerButton');
        fields.manualPartitioningContainer.dataset.quantity = '2';
        assert.equal(next().target, '.multiSelectToggle');
    });

    it('needs a current preview for automatic partitioning and identifies unapplied overrides', t => {
        const {fields, next} = study(t);
        window.previewedMicrogrids = null;
        assert.equal(next().target, '#previewPartitionsButton');
        fields.oldPartitionDiv = {offsetParent: {}};
        assert.equal(next(), undefined);
        fields.partitionOverrideReview = {};
        assert.equal(next().target, '#discardPartitionOverrides');
    });

    it('reports the fuel limit validation message and requires a custom rate only while enabled', t => {
        const {fields, next} = study(t);
        fields.fuelAvailable = {validity: {customError: true}, validationMessage: 'Fuel exceeds limit'};
        assert.equal(next().target, fields.fuelAvailable);
        assert.equal(next().message, 'Fuel exceeds limit');
        fields.fuelAvailable.validity.customError = false;
        fields.urdbResponseSwitch.value = 'true';
        assert.equal(next().target, '#urdbResponse');
        fields.urdbResponseSwitch.value = 'false';
        assert.equal(next(), undefined);
    });
});

describe('Project draft', () => {
    it('recovers a tank-only edit, false, zero and deliberate removals on the original saved layout', () => {
        const original = {mg0: {reopt_inputs: {}}, mg1: {reopt_inputs: {fuelAvailable: 1000}}};
        const changes = {
            mg0: {reopt_inputs: {fuelAvailable: 9000, solar: false}, singlePhaseRelayCost: 0},
            mg1: {reopt_inputs: {}}
        };
        const draft = {revision: 'saved', ...overrideDraft(original, changes, true, false)};
        let restored;
        assert.equal(restoreOverrides(draft, 'saved', true, original, islands => { restored = islands; }), true);
        assert.deepEqual(restored, {mg0: {parameter_overrides: changes.mg0}, mg1: {parameter_overrides: changes.mg1}});
        assert.equal(overrideDraft(original, original, true, false).islandEdits, undefined);
    });

    it('never reuses island IDs on a new layout, stale revision or changed roster', () => {
        const edits = {mg0: {reopt_inputs: {fuelAvailable: 9000}}};
        const draft = {revision: 'saved', islandEdits: edits};
        const apply = () => assert.fail('A stale draft must not modify overrides');
        assert.equal(restoreOverrides(draft, 'other', true, edits, apply), false);
        assert.equal(restoreOverrides(draft, 'saved', false, edits, apply), false);
        assert.equal(restoreOverrides(draft, 'saved', true, {mg1: edits.mg0}, apply), false);
        assert.deepEqual(overrideDraft({}, edits, false, false), {reviewOverrides: true});
        assert.deepEqual(overrideDraft({}, {}, false, true), {reviewOverrides: true});
        assert.deepEqual(overrideDraft({}, {mg0: {reopt_inputs: {}}}, false, false), {reviewOverrides: false});
    });

    it('rolls back invalid draft values before the editor becomes available', () => {
        const saved = {mg0: {reopt_inputs: {fuelAvailable: 1000}}};
        const draft = {revision: 'saved', islandEdits: {mg0: {reopt_inputs: {fuelAvailable: -1}}}};
        let limit;
        assert.equal(restoreOverrides(draft, 'saved', true, saved, islands => {
            limit = islands.mg0.parameter_overrides.reopt_inputs.fuelAvailable;
            if (limit < 0) throw Error('Invalid tank');
        }), false);
        assert.equal(limit, 1000);
    });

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
