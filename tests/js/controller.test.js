import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { REoptParametersController } from '../../static/js/components/reoptParameters/controller.js';
import { REoptParametersModel } from '../../static/js/components/reoptParameters/model.js';

describe('REoptParametersController', () => {
    it('requires a REoptParametersModel', () => {
        assert.throws(() => new REoptParametersController({}), TypeError);
    });

    it('exports false, rejects invalid edits, and notifies observers of successful changes only', () => {
        const model = new REoptParametersModel();
        model.addReoptParametersInstance('mg0');
        const parameters = model.getReoptParametersInstance('mg0');
        const changes = [];
        parameters.registerObserver({ handleChangedProperty(...args) { changes.push(args); } });
        const controller = new REoptParametersController(model);
        const id = 'mg0:PV:mgu_enabled';

        controller.setParameterValue(id, false);
        assert.throws(() => controller.setParameterValue(id, 'true'), TypeError);
        assert.deepEqual(model.getExportData(), { mg0: { reopt_inputs: { solar: false } } });
        controller.unsetParameter(id);
        assert.deepEqual(model.getExportData(), { mg0: { reopt_inputs: {} } });
        assert.deepEqual(changes, [[parameters, id, null], [parameters, id, false]]);
    });
});
