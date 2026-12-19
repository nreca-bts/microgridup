import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { describeDroppedCounts, describeMissingCounts } from '../../static/js/components/partitionInputs.js';
import { manualCoverage } from '../../static/js/components/partitionChecks.js';
import { PartitionOverrides } from '../../static/js/components/partitionOverrides.js';

describe('Partition count explanations', () => {
    it('omits warnings when the server offers every count', () => {
        assert.equal(describeMissingCounts([]), '');
        assert.equal(describeDroppedCounts([]), '');
    });

    it('groups counts that would strand the same critical loads and preserves meter IDs', () => {
        const text = describeMissingCounts([
            {count: 2, criticalLoads: ['004']},
            {count: 3, criticalLoads: ['sub', 'clinic']},
            {count: 4, criticalLoads: ['004']}
        ]);
        assert.equal(text, 'The counts 2 and 4 are not offered, because the critical load "004" would be in no microgrid. ' +
            'The count 3 is not offered, because the critical loads "sub" and "clinic" would be in no microgrid.');
    });

    it('quotes each error once and lists all remaining counts in numerical order', () => {
        const text = describeDroppedCounts([
            {count: 1, error: 'missing switch'}, {count: 2, error: 'loop'},
            {count: 3, error: 'missing switch'}, {count: 4, error: 'no feeder'},
            {count: 11, error: 'no data'}, {count: 6, error: 'missing bus'}
        ]);
        assert.equal(text.match(/missing switch/g).length, 1);
        assert.match(text, /^The counts 1 and 3 are /);
        assert.match(text, /The counts 6 and 11 are not offered either/);
        assert.doesNotMatch(text, /no data|missing bus/);
    });
});

describe('Manual coverage', () => {
    it('counts critical loads only and treats unassigned and missing names alike', () => {
        assert.deepEqual(manualCoverage(['004', 'ward', 'pump'], {house: 'mg0', '004': 'mg1', ward: null}), {
            total: 3, assigned: 1, missing: ['ward', 'pump']
        });
    });
});

describe('Island overrides across previews', () => {
    const island = {loads: ['ward', '004'], gen_bus: '675', switch: 's1', gen_obs_existing: ['pv', 'storage']};
    const saved = {reopt_inputs: {fuelAvailable: 3000, solar: false, windMin: 0}, threePhaseRelayCost: 0};

    it('follows the electrical island across label changes without changing the server result', () => {
        const changes = new PartitionOverrides();
        changes.hold('v1', {mg0: island}, {mg0: saved});
        const renamed = {hospital: {...island, loads: ['004', 'ward'], switch: ['s1'], gen_obs_existing: ['storage', 'pv']}};
        assert.deepEqual(changes.restore('v1', renamed).hospital.parameter_overrides, saved);
        assert.equal(changes.pending.length, 0);
        assert.equal(renamed.hospital.parameter_overrides, undefined);
        // Clearing an override must not make an earlier value reappear.
        changes.hold('v1', renamed, {hospital: {reopt_inputs: {}}});
        assert.equal(changes.restore('v1', renamed).hospital.parameter_overrides, undefined);
    });

    it('retains a review copy when the same ID points to a different island, then restores on an exact match', () => {
        const changes = new PartitionOverrides();
        changes.hold('v1', {mg0: island}, {mg0: saved});
        for (const delta of [{loads: ['004']}, {gen_bus: '676'}, {switch: 's2'}, {gen_obs_existing: []}]) {
            assert.equal(changes.restore('v1', {mg0: {...island, ...delta}}).mg0.parameter_overrides, undefined);
        }
        assert.equal(changes.restore('v2', {mg0: island}).mg0.parameter_overrides, undefined);
        assert.equal(changes.pending.length, 1);
        assert.deepEqual(changes.restore('v1', {mg0: island}).mg0.parameter_overrides, saved);
    });

    it('does not guess when a version or equipment list is missing or two islands match', () => {
        for (const [version, previous] of [[null, island], ['v1', {...island, gen_obs_existing: undefined}]]) {
            const changes = new PartitionOverrides();
            changes.hold(version, {mg0: previous}, {mg0: saved});
            assert.equal(changes.restore(version, {mg0: previous}).mg0.parameter_overrides, undefined);
            assert.equal(changes.pending.length, 1);
        }
        const changes = new PartitionOverrides();
        changes.hold('v1', {mg0: island}, {mg0: saved});
        const result = changes.restore('v1', {mg0: island, mg1: island});
        assert.equal(result.mg0.parameter_overrides, undefined);
        assert.equal(result.mg1.parameter_overrides, undefined);
        assert.equal(changes.pending.length, 1);
    });
});
