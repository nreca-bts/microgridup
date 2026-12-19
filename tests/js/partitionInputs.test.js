import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { describeDroppedCounts, describeMissingCounts } from '../../static/js/components/partitionInputs.js';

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
