import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { REoptParametersModel, REoptParameters, REoptParameter, REoptIntParameter, REoptFloatParameter, REoptStringParameter, REoptBooleanParameter } from '../../static/js/components/reoptParameters/model.js';

function makeREoptParametersModel() {
    return new REoptParametersModel();
}

function makeREoptParameters() {
    return new REoptParameters();
}

function makeREoptIntParameter() {
    return new REoptIntParameter('any displayName', 'namespace:name', 'any alias', '', 0, 0);
}

function makeREoptFloatParameter() {
    return new REoptFloatParameter('any displayName', 'namespace:name', 'any alias', '', 0, 0);
}

function makeREoptStringParameter() {
    return new REoptStringParameter('any displayName', 'namespace:name', 'any alias', '', /^[a-z]+$/);
}

function makeREoptBooleanParameter() {
    return new REoptBooleanParameter('any displayName', 'namespace:name', 'any alias', '');
}

describe('REoptParametersModel', () => {

    describe('getExportData', () => {
        it('keeps both sets of overrides when microgrid names match or swap the default IDs', () => {
            const model = makeREoptParametersModel();
            model.addReoptParametersInstance('mg0');
            model.addReoptParametersInstance('mg1');
            model.getReoptParametersInstance('mg0').getReoptParameter('PV:mgu_enabled').value = false;
            model.getReoptParametersInstance('mg1').getReoptParameter('MicrogridUp:singlePhaseRelayCost').value = 0;
            const mg0 = { reopt_inputs: { solar: false } };
            const mg1 = { reopt_inputs: {}, singlePhaseRelayCost: 0 };
            assert.deepEqual(model.getExportData({ mg0: 'mg1', mg1: 'mg0' }), { mg0: mg1, mg1: mg0 });
            assert.deepEqual(model.getExportData({ mg0: 'mg0', mg1: '' }), { mg0, mg1 });
            assert.deepEqual(model.getExportData(), { mg0, mg1 });
            assert.throws(() => model.getExportData({ mg0: 'mg1', mg1: '' }), /Duplicate microgrid name/);
        });
    });

    describe('addReoptParametersInstance', () => {

        describe('given an existing name', () => {

            it('throws an error', () => {
                const model = makeREoptParametersModel();
                const name = 'microgridName';
                model.addReoptParametersInstance(name);

                assert.throws(() => model.addReoptParametersInstance(name), /already exists/);
            });
        });

        describe('given a non-existent name', () => {

            it('adds a REoptParameters instance', () => {
                const model = makeREoptParametersModel();
                const name = 'microgridName';
                model.addReoptParametersInstance(name);
                assert.ok(model.getReoptParametersInstance(name) instanceof REoptParameters);
            });
        });

        describe('given a non-string primitive or object', () => {

            for (const name of [1, true, null, undefined, {}]) {
                it("throws an error given " + JSON.stringify(name), () => {
                    const model = makeREoptParametersModel();
                    assert.throws(() => model.addReoptParametersInstance(name), /argument must be typeof "string"/);
                });
            }
        });
    });

    describe('getReoptParametersInstance', () => {

        describe('given an existing name', () => {

            it('returns the matching REoptParameters instance', () => {
                const model = makeREoptParametersModel();
                const name = 'microgridName';
                model.addReoptParametersInstance(name);
                assert.ok(model.getReoptParametersInstance(name) instanceof REoptParameters);
            });
        });

        describe('given a non-existent name', () => {

            it('throws an error', () => {
                const model = makeREoptParametersModel();
                const name = 'microgridName';
                assert.throws(() => model.getReoptParametersInstance(name), /does not exist/);
            });
        });

        describe('given a non-string primitive or object', () => {

            for (const name of [1, true, null, undefined, {}]) {
                it("throws an error given " + JSON.stringify(name), () => {
                    const model = makeREoptParametersModel();
                    assert.throws(() => model.getReoptParametersInstance(name), /argument must be typeof "string"/);
                });
            }
        });
    });

    describe('get reoptParametersInstances', () => {

        it('returns an object that is not an array', () => {
            const model = makeREoptParametersModel();
            assert.ok(model.reoptParametersInstances instanceof Object);
            assert.ok(!(model.reoptParametersInstances instanceof Array));
        });
    });
});

describe('REoptParameters', () => {

    describe('getReoptParameter', () => {

        describe('given a non-string primitive or object', () => {

            for (const value of [true, 1, null, undefined, {}]) {
                it("throws an error given " + JSON.stringify(value), () => {
                    const parameters = makeREoptParameters();
                    assert.throws(() => parameters.getReoptParameter(value), /argument must be typeof "string"/);
                });
            }
        });

        describe('given a parameter name that doesn\'t exist', () => {

            it('throws an error', () => {
                const parameters = makeREoptParameters();
                assert.throws(() => parameters.getReoptParameter('foobar'), /does not exist/);
            });
        });

        describe('given a parameter name that exists', () => {

            it('returns the REoptParameter instance', () => {
                const parameters = makeREoptParameters();
                assert.ok(parameters.getReoptParameter('PV:can_export_beyond_nem_limit') instanceof REoptParameter);
            });
        });
    });

    describe('get reoptParameters', () => {

        describe('reoptParameters', () => {

            it('returns an array', () => {
                const parameters = makeREoptParameters();
                assert.ok(parameters.reoptParameters instanceof Array);
            });

            it('includes the complete parameter set with unique names', () => {
                const parameters = makeREoptParameters();
                const names = parameters.reoptParameters.map(parameter => parameter.parameterName);
                assert.equal(names.length, 51);
                assert.equal(new Set(names).size, names.length);
            });

            it('returns an array of REoptParameter instances', () => {
                const parameters = makeREoptParameters();
                assert.ok(parameters.reoptParameters[0] instanceof REoptParameter);
            });
        });
    });
});

describe('REoptParameter', () => {

    describe('alias is not typeof "string"', () => {

        it('throws an error', () => {
            assert.throws(() => new REoptParameter('any displayName', 'namespace:name'), /"alias" argument must be typeof "string"/);
        });
    });

    describe('alias is typeof "string"', () => {

        it('sets the alias', () => {
            const parameter = new REoptParameter('any displayName', 'namespace:name', 'any alias', '');
            assert.deepEqual(parameter.alias, 'any alias');
        });
    });

    describe('displayName is not typeof "string"', () => {

        it('throws an error', () => {
            assert.throws(() => new REoptParameter(), /must be typeof "string"/);
        });
    });

    describe('displayName is typeof "string"', () => {

        it('sets the displayname', () => {
            const parameter = new REoptParameter('any displayName', 'namespace:name', 'any alias', '');
            assert.deepEqual(parameter.displayName, 'any displayName');
        });
    });

    describe('parameterName is not typeof "string"', () => {

        it('throws an error', () => {
            assert.throws(() => new REoptParameter('any displayName'), /must be typeof "string"/);
        });
    });

    describe('parameterName is typeof "string"', () => {

        describe('parameterName contains a colon', () => {

            it('sets the parameterName', () => {
                const namespace = 'load';
                const name = 'max_kw';
                const parameter = new REoptParameter('any displayName', `${namespace}:${name}`, 'any alias', '');
                assert.deepEqual(parameter.parameterName, 'load:max_kw');
            });
        });

        describe('parameterName contains more than one colon', () => {

            it('throws an error', () => {
                const namespace = 'load';
                const name = 'max_kw';
                assert.throws(() => new REoptParameter('any displayName', `${namespace}:${name}:foo`, 'any alias', ''), /must contain exactly one ":" character/);
            });
        });

        describe('parameterName does not contain a colon', () => {

            it('throws an error', () => {
                const parameterNameLackingColon = 'max_kw';
                assert.throws(() => new REoptParameter('any displayName', parameterNameLackingColon, 'any alias', ''), /must contain exactly one ":" character/);
            });
        });
    });

});

describe('REoptIntParameter', () => {

    describe('max argument is not typeof "number"', () => {

        it('throws an error', () => {
            assert.throws(function() {
                new REoptIntParameter('any displayName', 'namespace:name', 'any alias', '');
            }, /must be typeof "number"/);
        });
    });

    describe('min argument not typeof "number"', () => {

        it('throws an error', () => {
            assert.throws(() => {
                const max = 0;
                new REoptIntParameter('any displayName', 'namespace:name', 'any alias', '', max);
            }, /must be typeof "number"/);
        });
    });

    describe('max is less than min', () => {

        it('throws an error', () => {
            assert.throws(() => {
                const max = 1;
                const min = 2;
                new REoptIntParameter('any displayName', 'namespace:name', 'any alias', '', max, min)
            }, /"max" argument must be greater than the "min" argument/);
        });
    });

    describe('set value', () => {

        describe('given a non-number primitive or object', () => {

            for (const value of ['1', true, null, undefined, {}]) {
                it("throws an error given " + JSON.stringify(value), () => {
                    const parameter = makeREoptIntParameter();
                    assert.throws(() => parameter.value = value, /must be typeof "number"/);
                });
            }
        });

        describe('given NaN', () => {

            it('throws an error', () => {
                const parameter = makeREoptIntParameter();
                assert.throws(() => parameter.value = NaN, /must be an integer/);
            });
        });

        describe('given a float', () => {

            it('throws an error', () => {
                const parameter = makeREoptIntParameter();
                assert.throws(() => parameter.value = 0.1, /must be an integer/);
            });
        });

        describe('given an integer primitive', () => {

            it('sets the value', () => {
                const parameter = makeREoptIntParameter();
                parameter.value = 0;
                assert.deepEqual(parameter.value, 0);
            });
        });

        describe('given an integer greater than the max bound', () => {

            it('throws an error', () => {
                assert.throws(function() {
                    const parameter = new REoptIntParameter('any displayName', 'namespace:name', 'any alias', '', 1, 0);
                    parameter.value = 2;
                }, /must be <=/);
            });
        });

        describe('given an integer less than the min bound', () => {

            it('throws an error', () => {
                assert.throws(function() {
                    const parameter = new REoptIntParameter('any displayName', 'namespace:name', 'any alias', '', 1, 0);
                    parameter.value = -1;
                }, /must be >=/);
            });
        });
    });
});

describe('REoptFloatParameter', () => {
    it('retains exactly the saved growth rate without widening the range for any new entry', () => {
        for (const saved of [-100, -5.5, 650]) {
            const rate = new REoptFloatParameter('Growth', 'MicrogridUp:LOAD_GROWTH_PERCENT', 'LOAD_GROWTH_PERCENT', '', 500, 0, saved);
            for (const valid of [saved, 0, 500, saved]) {
                rate.value = valid;
                assert.equal(rate.value, valid);
            }
            for (const invalid of [-5, -101, 501, 900]) {
                assert.throws(() => { rate.value = invalid; });
            }
        }
        for (const saved of [null, NaN, Infinity, -Infinity]) {
            const rate = new REoptFloatParameter('Growth', 'MicrogridUp:LOAD_GROWTH_PERCENT', 'LOAD_GROWTH_PERCENT', '', 500, 0, saved);
            assert.throws(() => { rate.value = saved; });
            assert.throws(() => { rate.value = -5; });
            assert.throws(() => { rate.value = 501; });
        }
    });


    describe('max argument is not typeof "number"', () => {

        it('throws an error', () => {
            assert.throws(function() {
                new REoptFloatParameter('any displayName', 'namespace:name', 'any alias', '');
            }, /must be typeof "number"/);
        });
    });

    describe('min argument is not typeof "number"', () => {

        it('throws an error', () => {
            assert.throws(function() {
                new REoptFloatParameter('any displayName', 'namespace:name', 'any alias', '', 0);
            }, /must be typeof "number"/);
        });
    });

    describe('max is less than min', () => {

        it('throws an error', () => {
            assert.throws(() => {
                const max = 1;
                const min = 2;
                new REoptFloatParameter('any displayName', 'namespace:name', 'any alias', '', max, min)
            }, /"max" argument must be greater than the "min" argument/);
        });
    });

    describe('set value', () => {

        describe('given non-float primitive or object', () => {

            for (const value of ['1', true, null, undefined, {}]) {
                it("throws an error given " + JSON.stringify(value), () => {
                    const parameter = makeREoptFloatParameter();
                    assert.throws(() => parameter.value = value, /must be typeof "number"/);
                });
            }

        });

        describe('given NaN', () => {

            it('throws an error', () => {
                const parameter = makeREoptFloatParameter();
                assert.throws(() => parameter.value = NaN, /must not be NaN/);
            });
        });

        describe('given a float primitive', () => {

            it('sets the value', () => {
                const parameter = new REoptFloatParameter('any displayName', 'namespace:name', 'any alias', '', 2.1, 0);
                parameter.value = 2.1;
                assert.deepEqual(parameter.value, 2.1);
            });
        });

        describe('given a float greater than the max bound', () => {

            it('throws an error', () => {
                assert.throws(function() {
                    const parameter = new REoptFloatParameter('any displayName', 'namespace:name', 'any alias', '', 1.1, 0);
                    parameter.value = 1.2;
                }, /must be <=/);
            });
        });

        describe('given a float less than the min bound', () => {

            it('throws an error', () => {
                assert.throws(function() {
                    const parameter = new REoptFloatParameter('any displayName', 'namespace:name', 'any alias', '', 1, 0);
                    parameter.value = -0.1;
                }, /must be >=/);
            });
        });
    });
});

describe('REoptStringParameter', () => {

    describe('set value', () => {

        describe('given a non-string primitive or object', () => {

            for (const value of [true, 1, null, undefined, {}]) {
                it("throws an error given " + JSON.stringify(value), () => {
                    const parameter = makeREoptStringParameter();
                    assert.throws(() => parameter.value = value, /argument must be typeof "string"/);
                });
            }
        });

        describe('given a string', () => {

            it('sets the value', () => {
                const parameter = new REoptStringParameter('any displayName', 'namespace:name', 'any alias', '', /^[a-z]+$/);
                parameter.value = 'foo';
                assert.deepEqual(parameter.value, 'foo');
            });

            it('rejects whitespace when the supplied pattern excludes it', () => {
                const parameter = new REoptStringParameter('any displayName', 'namespace:name', 'any alias', '', /^[a-z]+$/);
                assert.throws(() => { parameter.value = '  foo  '; }, /must match the format description/);
            });
        });
    });
});

describe('REoptBooleanParameter', () => {

    describe('set value', () => {

        describe('given a non-boolean primitive or object', () => {

            for (const value of ['1', 1, null, undefined, {}]) {
                it("throws an error given " + JSON.stringify(value), () => {
                    const parameter = makeREoptBooleanParameter();
                    assert.throws(() => parameter.value = value, /argument must be typeof "boolean"/);
                });
            }
        });

        describe('given a boolean', () => {

            it('sets the value', () => {
                const parameter = new REoptBooleanParameter('any displayName', 'namespace:name', 'any alias', '');
                parameter.value = true;
                assert.deepEqual(parameter.value, true);
            });
        });
    });
});
