import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { CircuitElement } from '../../static/js/components/circuitBuilder/circuitBuilder.js';
import { wizardProperties } from '../../static/js/components/projectDraft.js';

const library = {name: 'library', namespace: 'element', type: 'load', kw: 35};

describe('Wizard feeders', () => {
    const main = {name: 'main', namespace: 'element', type: 'feeder', parent: 'element.campus'};
    it('uses the original ratings for old feeders and preserves custom ratings in drafts', () => {
        const feeder = CircuitElement.fromSaved(main);
        assert.equal(feeder.getProperty('lengthFt'), 1333);
        assert.equal(feeder.getProperty('normalAmps'), 400);
        feeder.setProperty('lengthFt', 2500.5);
        feeder.setProperty('normalAmps', 650);
        const [draft] = wizardProperties([feeder]);
        assert.deepEqual(draft, {...main, lengthFt: 2500.5, normalAmps: 650});
        assert.deepEqual(CircuitElement.fromSaved(draft).getProperties(), draft);
        assert.equal('lengthFt' in main || 'normalAmps' in main, false);
    });

    it('rejects invalid lengths and normal ratings', () => {
        const feeder = new CircuitElement(main);
        for (const key of ['lengthFt', 'normalAmps']) {
            for (const value of [null, true, NaN, Infinity, '', 'bad', 0, -1]) {
                assert.throws(() => feeder.setProperty(key, value), /positive/);
            }
        }
    });
});

describe('Wizard load ratings', () => {
    it('distinguishes a new meter from an older saved one without changing the saved inputs', () => {
        const fresh = new CircuitElement(library);
        assert.equal(fresh.getProperty('pf'), 0.95);
        const legacy = CircuitElement.fromSaved(library);
        assert.equal(legacy.getProperty('kvar'), 660);
        assert.equal(legacy.hasProperty('legacyKvar', 'meta'), true);
        legacy.setProperty('pf', 0.95);
        assert.equal(legacy.hasProperty('legacyKvar', 'meta'), false);
        assert.deepEqual(wizardProperties([legacy]), [{...library, pf: 0.95}]);
        assert.equal('kvar' in library || 'pf' in library, false);
    });

    it('keeps refreshed hourly data and edits out of the saved circuit reused by Run', () => {
        for (const rating of [{pf: 0.95}, {kvar: 12}]) {
            const saved = {...library, ...rating};
            const edited = CircuitElement.fromSaved(saved);
            edited.setProperty('loadProfile', [10, 35]);
            edited.setProperty('pf', 0.8);
            assert.deepEqual(saved, {...library, ...rating});
            assert.deepEqual(wizardProperties([edited]), [{...library, pf: 0.8}]);
        }
    });

    it('saves exactly one rating, including a measured zero, across edits and drafts', () => {
        const load = new CircuitElement(library);
        for (const [unit, value] of [['kvar', 12], ['pf', -0.8], ['kvar', 0], ['pf', 1]]) {
            load.setProperty(unit, value);
            const [draft] = wizardProperties([load]);
            assert.deepEqual(draft, {...library, [unit]: value});
            assert.deepEqual(CircuitElement.fromSaved(draft).getProperties(), draft);
        }
    });

    it('uses the CSV peak and preserves leading and lagging signs', () => {
        const equivalent = CircuitElement.equivalentPower;
        assert.equal(equivalent(35, 'pf', .95).toFixed(2), '11.50');
        assert.equal(equivalent(35, 'kvar', 12).toFixed(4), '0.9459');
        assert.equal(equivalent(0, 'pf', .95), 0);
        for (const pf of [-.8, .95, 1]) {
            const kvar = equivalent(35, 'pf', pf);
            assert.ok(Math.abs(equivalent(35, 'kvar', kvar) - pf) < 1e-12);
        }
    });

    it('keeps the previous rating when validation fails', () => {
        const load = new CircuitElement({...library, kvar: 12});
        for (const value of [0, 1.01, -1.01, NaN, Infinity, '']) {
            assert.throws(() => load.setProperty('pf', value), /power factor/);
        }
        assert.throws(() => load.setProperty('kvar', NaN), /kvar/);
        assert.equal(load.getProperty('kvar'), 12);
    });
});
