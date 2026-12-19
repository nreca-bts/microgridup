import { strict as assert } from 'node:assert';
import { describe, it } from 'node:test';
import { convertPercentInputs, displayPercent } from '../../static/js/components/reoptParameters/view.js';
import { REoptParametersModel } from '../../static/js/components/reoptParameters/model.js';

describe('Percentage inputs', () => {
    it('converts only the seven REopt fractions and leaves load growth in percent', () => {
        const expected = {
            discountRate: .083, omCostEscalator: .025, solarItcPercent: .26, windItcPercent: .29,
            batteryItcPercent: 0, minGenLoading: .3175, batterySocMinFraction: .2
        };
        const form = new FormData();
        for (const [alias, value] of Object.entries(expected)) form.set(alias, displayPercent(value));
        assert.equal(form.get('discountRate'), '8.3');
        assert.equal(form.get('windItcPercent'), '29');
        assert.equal(form.get('batterySocMinFraction'), '20');
        form.set('LOAD_GROWTH_PERCENT', '8.3');
        form.set('energyCost', '.27');
        convertPercentInputs(form);
        for (const [alias, value] of Object.entries(expected)) assert.equal(form.get(alias), String(value));
        assert.equal(form.get('LOAD_GROWTH_PERCENT'), '8.3');
        assert.equal(form.get('energyCost'), '.27');
    });

    it('preserves old values on edit, including sub-percent rates and both endpoints', () => {
        for (const fraction of [0, .001, .29000000000000004, .12345678901234567, 1e-9, 1]) {
            const form = new FormData();
            form.set('discountRate', displayPercent(fraction));
            convertPercentInputs(form);
            assert.deepEqual([...form], [['discountRate', String(fraction)]]);
        }
        assert.equal(displayPercent(null), '');
    });

    it('does not silently turn a missing or invalid percentage into zero', () => {
        for (const invalid of ['', '   ', '101', '-1', '0x1', '8.3%', 'NaN']) {
            const form = new FormData();
            form.set('batterySocMinFraction', invalid);
            convertPercentInputs(form);
            assert.equal(form.get('batterySocMinFraction'), '');
        }
    });

    it('keeps island overrides in solver units when the project form is converted', () => {
        const model = new REoptParametersModel();
        model.addReoptParametersInstance('mg0');
        const settings = model.getReoptParametersInstance('mg0');
        settings.getReoptParameter('Financial:offtaker_discount_pct').value = .085;
        const form = new FormData();
        form.set('discountRate', '9');
        form.set('mgParameterOverrides', JSON.stringify(model.getExportData()));
        convertPercentInputs(form);
        assert.equal(form.get('discountRate'), '0.09');
        assert.equal(JSON.parse(form.get('mgParameterOverrides')).mg0.reopt_inputs.discountRate, .085);
    });
});
