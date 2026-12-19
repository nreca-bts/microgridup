import assert from 'node:assert/strict';
import { it } from 'node:test';
import { differentSettings, fuelAllocation } from '../../static/js/components/studyEditor.js';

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
