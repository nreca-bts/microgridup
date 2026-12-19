import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { criticalWindow, equipmentChecks, islandDemand, meterDemand, meterMatches, upgradeEstimate } from '../../static/js/components/studySummary.js';

function meter(name, points = {}) {
    const loadProfile = new Float64Array(8760);
    for (const [hour, kw] of Object.entries(points)) loadProfile[hour] = kw;
    return {getProperty: key => ({name, loadProfile})[key]};
}

describe('Critical demand preview', () => {
    it('matches names without case, preserving leading zeros and reporting missing and spare columns', () => {
        assert.deepEqual(meterMatches([meter('004'), meter('Clinic')], ['clinic', '4']), {missing: ['4'], extra: ['004']});
        assert.deepEqual(meterMatches([meter('Straße'), meter('ı')], ['STRASSE', 'i']), {missing: ['i'], extra: ['ı']});
    });

    it('sums coincident readings, clips net exports, and centers the window on the first peak', () => {
        const meters = [
            meter('a', {4: 7, 5: 10, 6: -8, 7: 6}),
            meter('b', {4: -2, 5: 2, 6: 7, 7: 6}),
            meter('shed', {6: 100})
        ];
        assert.deepEqual(criticalWindow(meters, ['a', 'B'], 3), {peakKw: 12, kwh: 17});
    });

    it('separates site demand from individual peaks after growth and ignores spare CSV columns', () => {
        const loads = [meter('a', {1: 10}), meter('b', {2: 8}), meter('pv', {1: -2}), meter('spare', {3: 5000})];
        const {peakKw, sumKw} = meterDemand(loads, ['A', 'b', 'pv'], 25, {b: 50});
        assert.equal(peakKw, 15);
        assert.equal(sumKw, 27.5);
        assert.equal(meterDemand(loads, ['missing']), null);
    });

    it('uses only each island’s critical meters and attached generators for fuel checks', () => {
        const islands = {a: {loads: ['clinic', 'shed'], gen_obs_existing: ['gen']}, b: {loads: ['pump']}};
        const meters = [meter('Clinic', {0: 40}), meter('Pump', {1: 60}), meter('shed', {0: 120})];
        const ratings = [{type: 'generator', name: 'GEN', kw: 50}];
        assert.deepEqual(islandDemand(islands, meters, ['CLINIC', 'pump'], 0, {Pump: 25}, ratings), [
            {name: 'a', peakKw: 40, existing: true}, {name: 'b', peakKw: 75, existing: false}
        ]);
    });

    it('flags order-of-magnitude equipment mismatches and incomplete storage ratings', () => {
        const ratings = [{name: 'gen', type: 'generator', kw: 500}, {name: 'battery', type: 'storage', kw: 5, kwh: 0},
            {name: 'ok', type: 'storage', kw: 60, kwh: 240}, {name: 'unknown', type: 'generator'}];
        assert.deepEqual(equipmentChecks(ratings, 50), ['gen is rated 500 kW (10× site peak)', 'battery has 5 kW and 0 kWh']);
        assert.deepEqual(equipmentChecks(ratings, 0), []);
    });

    it('keeps the complete window at year boundaries and compounds both growth adjustments', () => {
        const first = meter('Clinic', {0: 100, 1: 10});
        assert.deepEqual(criticalWindow([first], ['clinic'], 2, 25, {Clinic: 20}), {peakKw: 150, kwh: 165});
        const last = meter('end', {8757: 5, 8758: 10, 8759: 100});
        assert.deepEqual(criticalWindow([last], ['end'], 3), {peakKw: 100, kwh: 115});
    });

    it('withholds values for missing critical meters, bad growth settings and incomplete durations', () => {
        const meters = [meter('004')];
        assert.equal(criticalWindow(meters, ['004', 'clinic'], 48), null);
        assert.equal(criticalWindow(meters, ['004'], 48, 0, {'4': 5}), null);
        assert.equal(criticalWindow(meters, ['004'], 48, -101), null);
        assert.equal(criticalWindow(meters, ['004'], 0), null);
    });
});

describe('Upgrade preview', () => {
    const islands = {west: {loads: ['Clinic', 'home']}, east: {loads: ['base']}};
    const services = {design: 100000, controls: 100000, switch: 50000, counts: {clinic: [0, 1], home: [1, 0], base: [12, 2]}};
    const prices = {singlePhaseRelayCost: 300, threePhaseRelayCost: 20000};

    it('includes both service types within each boundary and honors zero price overrides', () => {
        const overrides = {west: {singlePhaseRelayCost: 0}, east: {threePhaseRelayCost: 5000}};
        assert.deepEqual(upgradeEstimate(islands, services, prices, overrides),
            {count: 2, fixed: 500000, meters: 13, relays: 3, equipment: 33600});
    });

    it('withholds the total if a load or price cannot be accounted for', () => {
        assert.equal(upgradeEstimate({unknown: {loads: ['missing']}}, services, prices), null);
        assert.equal(upgradeEstimate(islands, services, {}), null);
    });
});
