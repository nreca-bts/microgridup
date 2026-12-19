import assert from 'node:assert/strict';
import { it } from 'node:test';
import { differentSettings, fuelAllocation, fuelHours } from '../../static/js/components/studyEditor.js';

it('keeps the site inventory independent of layout and reserves explicit tanks first', () => {
    const tanks = {a: {reopt_inputs: {fuelAvailable: 0}}, b: {reopt_inputs: {fuelAvailable: 1000}}};
    assert.equal(fuelAllocation('site', 12000, 4, {}).share, 3000);
    assert.deepEqual(fuelAllocation('site', 12000, 4, tanks),
        {remaining: 2, share: 5500, reserved: 1000, total: 12000, over: false});
    assert.equal(fuelAllocation('site', 12000, 2, tanks).total, 1000);
    assert.equal(fuelAllocation('site', 900, 2, tanks).over, true);
    assert.equal(fuelAllocation('site', 0, 4, {}).share, 0);
    assert.equal(fuelAllocation('island', 3000, 4, tanks).total, 7000);
});

it('converts actual island allocations to energy hours at each critical peak', () => {
    const overrides = {west: {reopt_inputs: {fuelAvailable: 100}}, east: {reopt_inputs: {}}};
    const demand = [{name: 'west', peakKw: 50}, {name: 'east', peakKw: 100}];
    const estimate = (scope, limit) => fuelHours(demand, fuelAllocation(scope, limit, 2, overrides), overrides,
        {fossil: true, dieselMax: 200});
    assert.deepEqual(estimate('site', 300).map(item => item.hours), [26.21, 26.21]);
    assert.deepEqual(estimate('island', 300).map(item => item.hours), [26.21, 39.315]);
    assert.deepEqual(estimate('site', 50), []);
});

it('respects local technology choices, existing generators, empty tanks and unavailable peaks', () => {
    const overrides = {a: {reopt_inputs: {fossil: true, fuelAvailable: 0}}, b: {reopt_inputs: {fossil: false}},
        c: {reopt_inputs: {fossil: true, dieselMax: 0}}, d: {reopt_inputs: {}}, e: {reopt_inputs: {}}};
    const demand = [{name: 'a', peakKw: 10}, {name: 'b', peakKw: 10, existing: true}, {name: 'c', peakKw: 10},
        {name: 'd', peakKw: 0, existing: true}, {name: 'e', peakKw: 10}];
    const allocation = fuelAllocation('island', 150000, 5, overrides);
    const estimates = fuelHours(demand, allocation, overrides, {fossil: false, dieselMax: 500});
    assert.deepEqual(estimates.map(item => item.name), ['a', 'b']);
    assert.equal(estimates[0].hours, 0);
    assert.ok(estimates[1].hours > 8760);
});

it('warns for different effective island settings, except for a shared budget and local relay costs', () => {
    const defaults = new Map([['fuelAvailable', '3000'], ['discountRate', '0.083']]);
    const first = {discountRate: .083, fuelAvailable: 1000};
    const settings = {a: {reopt_inputs: first, singlePhaseRelayCost: 5}, b: {reopt_inputs: {}}};
    assert.equal(differentSettings(settings, defaults, true), false);
    assert.equal(differentSettings(settings, defaults, false), true);
    first.discountRate = .07;
    assert.equal(differentSettings(settings, defaults, true), true);
    settings.b.reopt_inputs.discountRate = .07;
    first.energyCost = .12;
    assert.equal(differentSettings(settings, defaults, true), true);
    defaults.set('urdbResponse', '{"name":"custom"}');
    assert.equal(differentSettings(settings, defaults, true), false);
});

it('compares actual tank allocations with each island’s highest hourly energy window', () => {
    const overrides = {a: {reopt_inputs: {fuelAvailable: 5}}, b: {reopt_inputs: {}}};
    const demand = ['a', 'b'].map(name => ({name, peakKw: 65, duration: 3, sizingKwh: 100, highestKwh: 150}));
    const estimates = fuelHours(demand, fuelAllocation('site', 20, 2, overrides), overrides, {fossil: true, dieselMax: 100});
    assert.deepEqual(estimates.map(e => e.window.margin), [5 - 150 / 13.105, 15 - 150 / 13.105]);
    assert.equal(estimates[0].window.sizing, 100 / 13.105);
    assert.equal(estimates[0].window.duration, 3);
});
