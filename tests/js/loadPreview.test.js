import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { durationStats, parseAdditional, watchAdditional } from '../../static/js/components/loadPreview.js';
import { criticalWindow, islandDemand, meterDemand } from '../../static/js/components/studySummary.js';

describe('Additional load preview', () => {
    it('requires 8,760 finite readings without a heading and keeps hourly alignment', () => {
        const extra = parseAdditional('\ufeff"1.2e3"\r\n -4.5 \r\n' + '0\r\n'.repeat(8758) + '\r\n');
        assert.equal(extra.length, 8760);
        assert.equal(extra[0], 1200);
        assert.equal(extra[1], -4.5);
        assert.throws(() => parseAdditional('1\n'.repeat(8759)), /8,760/);
        for (const bad of ['kW', '1,2', '1e999', '', 'NaN', '0x1', '1\0', 'True']) {
            assert.throws(() => parseAdditional(bad + '\n' + '3\n'.repeat(8759)), /row 1/);
        }
    });

    it('adds the chosen profile after both growth factors and leaves other islands alone', () => {
        const meters = ['004', 'shed'].map(name => ({
            getProperty: key => key === 'name' ? name : new Float64Array(8760).fill(40)
        }));
        const values = new Float64Array(8760);
        values[50] = 12;
        values[51] = -70;
        const extra = {meter: '004', values};
        const settings = [25, {'004': 20}];
        const demand = meterDemand(meters, ['004', 'SHED'], ...settings, extra);
        assert.equal(demand.peakKw, 122);
        assert.equal(demand.originalPeakKw, 80);
        assert.equal(demand.hours[51], 40);
        assert.deepEqual(criticalWindow(meters, ['004'], 3, ...settings, extra), {peakKw: 72, kwh: 132});
        const groups = {first: {loads: ['004']}, second: {loads: ['shed']}};
        const rows = islandDemand(groups, meters, ['004', 'shed'], ...settings, [], extra);
        assert.deepEqual(rows.map(row => row.peakKw), [72, 50]);
        assert.equal(meterDemand(meters, ['004'], ...settings, {meter: '4', values}), null);
    });

    it('reuses the saved profile only when checked and ignores stale file reads', async () => {
        const file = Object.assign(new EventTarget(), {
            files: [], validity: {}, setCustomValidity(value) {
                this.validationMessage = value;
                this.validity.customError = !!value;
            }
        });
        const saved = Object.assign(new EventTarget(), {checked: true});
        const meter = Object.assign(new EventTarget(), {value: '004'});
        const previous = globalThis.document;
        globalThis.document = {
            getElementById: id => id === 'ADDITIONAL_LOADSHAPE' ? file : meter,
            querySelector: () => saved
        };
        const wait = () => new Promise(resolve => setImmediate(resolve));
        const upload = value => ({text: async () => (value + '\n').repeat(8760)});
        try {
            const read = watchAdditional(async () => ({ok: true, ...upload(12)}), () => {});
            await wait();
            assert.equal(read().additional.values[0], 12);
            let resolve;
            file.files = [{text: () => new Promise(callback => { resolve = callback; })}];
            file.dispatchEvent(new Event('change'));
            assert.match(read().problem, /Reading/);
            file.files = [upload(30)];
            file.dispatchEvent(new Event('change'));
            await wait();
            resolve('stale');
            await wait();
            assert.equal(read().additional.values[0], 30);
            file.files = [];
            file.dispatchEvent(new Event('change'));
            await wait();
            assert.equal(read().additional.values[0], 12);
            saved.checked = false;
            saved.dispatchEvent(new Event('change'));
            assert.deepEqual(read(), {});
        } finally {
            globalThis.document = previous;
        }
    });
});

describe('Load duration', () => {
    it('ranks hours numerically without modifying the source and handles a zero peak', () => {
        const hours = new Float64Array([2, 15, 1, 6]);
        const stats = durationStats(hours);
        assert.deepEqual([...stats.sorted], [15, 6, 2, 1]);
        assert.deepEqual([...hours], [2, 15, 1, 6]);
        assert.equal(stats.average, 6);
        assert.equal(stats.loadFactor, 0.4);
        assert.equal(durationStats(new Float64Array(8760)).loadFactor, null);
    });
});
