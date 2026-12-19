export { REoptParametersModel, REoptParameters, REoptParameter, REoptIntParameter, REoptFloatParameter, REoptStringParameter, REoptJsonObjectParameter, REoptBooleanParameter };
import { Observable } from '../observable.js';

/**
 * - A model is useful because it can wrap multiple instances of the underlying model
 *  - E.g. if I didn't have this class, I would just put REoptParameter instances into an object, which is not good software design
 */
class REoptParametersModel {
    
    #reoptParametersInstances;

    constructor() {
        this.#reoptParametersInstances = {};
    }

    /**
     * @returns {Array}
     */
    get reoptParametersInstances() {
        return this.#reoptParametersInstances;
    }

    set reoptParametersInstances(reoptParametersInstances) {
        throw Error('read-only accessor descriptor');
    }

    /**
     * @param {string} reoptParametersInstanceName - The name of a microgrid
     * @returns {undefined}
     */
    addReoptParametersInstance(reoptParametersInstanceName) {
        if (typeof reoptParametersInstanceName !== 'string') {
            throw TypeError('The "reoptParametersInstanceName" argument must be typeof "string".');
        }
        if (Object.hasOwn(this.#reoptParametersInstances, reoptParametersInstanceName)) {
            throw Error('The "reoptParametersInstanceName" argument already exists.');
        }
        this.#reoptParametersInstances[reoptParametersInstanceName] = new REoptParameters();
    }

    /**
     * @param {string} reoptParametersInstanceName - The name of a microgrid
     * @returns {REoptParameters}
     */
    getReoptParametersInstance(reoptParametersInstanceName) {
        if (typeof reoptParametersInstanceName !== 'string') {
            throw TypeError('The "name" argument must be typeof "string".');
        }
        if (!Object.hasOwn(this.#reoptParametersInstances, reoptParametersInstanceName)) {
            throw Error(`The REoptParameters instance called "${reoptParametersInstanceName}" does not exist`);
        }
        return this.#reoptParametersInstances[reoptParametersInstanceName];
    }

    /**
     * Export each island under its final name without modifying the editor's original IDs.
     * @param {Object} names - Optional mapping from IDs to custom names.
     */
    getExportData(names = {}) {
        const parameter_overrides = {};
        for (const [id, reoptParameters] of Object.entries(this.#reoptParametersInstances)) {
            const microgridName = Object.hasOwn(names, id) && names[id] ? names[id] : id;
            if (Object.hasOwn(parameter_overrides, microgridName)) {
                throw Error(`Duplicate microgrid name: ${microgridName}.`);
            }
            parameter_overrides[microgridName] = {
                reopt_inputs: {}
            };
            for(const reoptParameter of reoptParameters.reoptParameters) {
                if (reoptParameter.isSet()) {
                    if (['MicrogridUp:singlePhaseRelayCost', 'MicrogridUp:threePhaseRelayCost'].includes(reoptParameter.parameterName)) {
                        parameter_overrides[microgridName][reoptParameter.alias] = reoptParameter.value
                    } else {
                        parameter_overrides[microgridName]['reopt_inputs'][reoptParameter.alias] = reoptParameter.value;
                    }
                }
            }
        }
        return parameter_overrides;
    }

    /**
     * @param {string} reoptParametersInstanceName - The name of a microgrid
     * @returns {undefined}
     */
    hasReoptParametersInstance(reoptParametersInstanceName) {
        if (typeof reoptParametersInstanceName !== 'string') {
            throw TypeError('The "reoptParametersInstanceName" argument must be typeof "string".');
        }
        if (Object.hasOwn(this.#reoptParametersInstances, reoptParametersInstanceName)) {
            return true;
        }
        return false;
    }

    /**
     * @param {string} reoptParametersInstanceName - The name of a microgrid
     * @returns {undefined}
     */
    removeReoptParametersInstance(reoptParametersInstanceName) {
        if (typeof reoptParametersInstanceName !== 'string') {
            throw TypeError('The "reoptParametersInstanceName" argument must be typeof "string".');
        }
        if (!Object.hasOwn(this.#reoptParametersInstances, reoptParametersInstanceName)) {
            throw Error('The "reoptParametersInstanceName" argument does not exist.');
        }
        delete this.#reoptParametersInstances[reoptParametersInstanceName];
    }

    /**
     * - Set the model back to it's initial state
     */
    reset() {
        for (const reoptParametersInstance of Object.values(this.#reoptParametersInstances)) {
            reoptParametersInstance.removeObservers();
            this.#reoptParametersInstances = {};
        }
    }
}

class REoptParameters extends Observable {
    #reoptParameters;

    constructor() {
        super();
        // - These parameters match the casing of REopt, which uses both PascalCase and snake_case
        this.#reoptParameters = {
            ElectricLoad: {
                year: new REoptIntParameter(
                    'Load year',
                    'ElectricLoad:year',
                    'year',
                    'Calendar year represented by the 8,760 hourly readings. Check it against the meter data.',
                    2100,
                    1900)
            },
            ElectricStorage: {
                battery_replacement_year:   new REoptIntParameter(
                                                'Cell replacement year',
                                                'ElectricStorage:battery_replacement_year',
                                                'batteryCapacityReplaceYear',
                                                'Year in the analysis when the battery cells are replaced.',
                                                100,
                                                0),
                installed_cost_per_kw:      new REoptFloatParameter(
                                                'Battery power cost ($/kW AC)',
                                                'ElectricStorage:installed_cost_per_kw',
                                                'batteryPowerCost',
                                                'Installed battery cost per kW of power, separate from the energy cost.',
                                                1.0e9,
                                                0),
                installed_cost_per_kwh:     new REoptFloatParameter(
                                                'Battery energy cost ($/kWh AC)',
                                                'ElectricStorage:installed_cost_per_kwh',
                                                'batteryCapacityCost',
                                                'Installed battery cost per kWh of energy storage, separate from the power cost.',
                                                1.0e9,
                                                0),
                inverter_replacement_year:  new REoptIntParameter(
                                                'Inverter replacement year',
                                                'ElectricStorage:inverter_replacement_year',
                                                'batteryPowerReplaceYear',
                                                'Year in the analysis when the inverter is replaced.',
                                                100,
                                                0),
                macrs_option_years:         new REoptIntParameter(
                                                'Battery MACRS (years)',
                                                'ElectricStorage:macrs_option_years',
                                                'batteryMacrsOptionYears',
                                                'Select a 5- or 7-year depreciation schedule, or 0 to omit accelerated depreciation.',
                                                100,
                                                0),
                max_kw:                     new REoptFloatParameter(
                                                'Battery power maximum (kW AC)',
                                                'ElectricStorage:max_kw',
                                                'batteryPowerMax',
                                                'Maximum total battery power per microgrid, including existing storage.',
                                                1.0e4,
                                                0),
                max_kwh:                    new REoptFloatParameter(
                                                'Battery energy maximum (kWh AC)',
                                                'ElectricStorage:max_kwh',
                                                'batteryCapacityMax',
                                                'Maximum total battery energy per microgrid, including existing storage.',
                                                1.0e6,
                                                0),
                soc_min_fraction:           new REoptFloatParameter(
                                                'Minimum state of charge (%)',
                                                'ElectricStorage:soc_min_fraction',
                                                'batterySocMinFraction',
                                                'Battery charge reserved during outages. Enter 20 to reserve 20% of rated energy.',
                                                1.0,
                                                0),
                mgu_enabled:                new REoptBooleanParameter(
                                                'Battery',
                                                'ElectricStorage:mgu_enabled',
                                                'battery',
                                                'Allow new storage. Existing batteries come from the circuit.'),
                min_kw:                     new REoptFloatParameter(
                                                'Battery power minimum (kW AC)',
                                                'ElectricStorage:min_kw',
                                                'batteryPowerMin',
                                                'Minimum total battery power per microgrid, including existing storage.',
                                                1.0e4,
                                                0),
                min_kwh:                    new REoptFloatParameter(
                                                'Battery energy minimum (kWh AC)',
                                                'ElectricStorage:min_kwh',
                                                'batteryCapacityMin',
                                                'Minimum total battery energy per microgrid, including existing storage.',
                                                1.0e6,
                                                0),
                total_itc_pct:              new REoptFloatParameter(
                                                'Battery tax credit (%)',
                                                'ElectricStorage:total_itc_pct',
                                                'batteryItcPercent',
                                                'Investment tax credit as a percentage of eligible costs. Enter 0 to assume no credit.',
                                                1,
                                                0),
                replace_cost_per_kw:        new REoptFloatParameter(
                                                'Inverter replacement ($/kW AC)',
                                                'ElectricStorage:replace_cost_per_kw',
                                                'batteryPowerCostReplace',
                                                'Replacement cost per kW of inverter capacity.',
                                                1.0e9,
                                                0),
                replace_cost_per_kwh:       new REoptFloatParameter(
                                                'Cell replacement ($/kWh AC)',
                                                'ElectricStorage:replace_cost_per_kwh',
                                                'batteryCapacityCostReplace',
                                                'Replacement cost per kWh of battery cells.',
                                                1.0e9,
                                                0)
            },
            ElectricTariff: {
                blended_annual_energy_rate: new REoptFloatParameter(
                                                'Energy price ($/kWh)',
                                                'ElectricTariff:blended_annual_energy_rate',
                                                'energyCost',
                                                'Blended price of energy purchased from the grid. A custom tariff replaces this price.',
                                                1.0e9,
                                                0),
                blended_annual_demand_rate: new REoptFloatParameter(
                                                'Demand charge ($/kW-month)',
                                                'ElectricTariff:blended_annual_demand_rate',
                                                'demandCost',
                                                'Price per kW of monthly peak demand. Use 0 for a tariff without a demand charge.',
                                                1.0e9,
                                                0),
                //urdb_label:                 new REoptStringParameter(
                //                                'URDB Label',
                //                                'ElectricTariff:urdb_label',
                //                                'urdbLabel',
                //                                'Input the string found at the end of the URDB Rate URL. For example, <a href="https://openei.org/apps/IURDB/rate/view/5b75cfe95457a3454faf0aea">this rate data entry</a> would be "5b75cfe95457a3454faf0aea"',
                //                                /.+/),
                //mgu_urdb_label_enabled:     new REoptBooleanParameter(
                //                                'Use URDB Rate?',
                //                                'ElectricTariff:mgu_urdb_label_enabled',
                //                                'urdbLabelSwitch',
                //                                'Utilizing a rate from the Utility Rate Database overrides Cost of Energy and Cost of Demand rates above. See <a href="https://openei.org/services/doc/rest/util_rates/">OpenEI</a> for more information.'),
                wholesale_rate:             new REoptFloatParameter(
                                                'Export credit ($/kWh)',
                                                'ElectricTariff:wholesale_rate',
                                                'wholesaleCost',
                                                'Payment for each kWh exported, including under a custom tariff. Enter 0 for unpaid exports or disable exports entirely.',
                                                1.0e9,
                                                0),
                urdb_response:              new REoptJsonObjectParameter(
                                                'Custom tariff (URDB JSON)',
                                                'ElectricTariff:urdb_response',
                                                'urdbResponse',
                                                'Optional. Paste a utility rate in the <a href="https://openei.org/services/doc/rest/util_rates/?version=7"><u>URDB JSON format</u></a> to model a rate that is not in the URDB. The custom tariff replaces the energy price and demand charge. The export credit applies separately. The easiest way to generate a custom rate is to go to the <a href="https://reopt.nlr.gov/tool/custom_tariffs"><u>REopt tariff builder</u></a>, build the rate, and download the JSON file. The keys energyratestructure, energyweekdayschedule, and energyweekendschedule are required. Demand charges, tiers, and fixed charges are optional. Rate periods are zero-indexed.',
                                                ['energyratestructure', 'energyweekdayschedule', 'energyweekendschedule'],
                                                '{"energyratestructure": [[{"rate": 0.06}], [{"rate": 0.15}]], "energyweekdayschedule": [[0, 0, ...]], "energyweekendschedule": [[0, 0, ...]]}'),
            },
            Financial: {
                analysis_years:             new REoptIntParameter(
                                                'Analysis period (years)',
                                                'Financial:analysis_years',
                                                'analysisYears',
                                                'Number of years of cash flows to include, from 2 to 75.',
                                                75,
                                                2),
                offtaker_discount_pct:      new REoptFloatParameter(
                                                'Discount rate (%/year)',
                                                'Financial:offtaker_discount_pct',
                                                'discountRate',
                                                'Annual rate for discounting future cash flows to present value. Enter 8.3 for 8.3%.',
                                                1,
                                                0),
                om_cost_escalation_pct:     new REoptFloatParameter(
                                                'O&M escalation (%/year)',
                                                'Financial:om_cost_escalation_pct',
                                                'omCostEscalator',
                                                'Annual increase in operating and maintenance costs. Enter 2.5 for 2.5%.',
                                                1,
                                                0),
                value_of_lost_load_per_kwh: new REoptFloatParameter(
                                                'Value of lost load ($/kWh)',
                                                'Financial:value_of_lost_load_per_kwh',
                                                'value_of_lost_load',
                                                'Assumed cost of each kWh of unserved load during an outage.',
                                                1.0e9,
                                                0),
            },
            Generator: {
                emissions_factor_lb_CO2_per_gal:    new REoptFloatParameter(
                                                        'Generator emissions (lb CO₂/gal)',
                                                        'Generator:emissions_factor_lb_CO2_per_gal',
                                                        'dieselCO2Factor',
                                                        'Pounds of carbon dioxide emitted per gallon of fuel. Check the factor for your fuel.',
                                                        1.0e9,
                                                        0),
                only_runs_during_grid_outage:       new REoptBooleanParameter(
                                                        'Run only during outages?',
                                                        'Generator:only_runs_during_grid_outage',
                                                        'dieselOnlyRunsDuringOutage',
                                                        'Choose No to allow generator operation while the grid is available.'),
                fuel_avail_gal:                     new REoptFloatParameter(
                                                        'Fuel limit (gal)',
                                                        'Generator:fuel_avail_gal',
                                                        'fuelAvailable',
                                                        'Fuel available for existing and new generators together. Check whether the limit covers the site or each microgrid.',
                                                        1.0e9,
                                                        0),
                fuel_cost_per_gallon:               new REoptFloatParameter(
                                                        'Fuel price ($/gal)',
                                                        'Generator:fuel_cost_per_gallon',
                                                        'dieselFuelCostGal',
                                                        'Cost per diesel-equivalent gallon of generator fuel.',
                                                        1.0e9,
                                                        0),
                installed_cost_per_kw:              new REoptFloatParameter(
                                                        'Generator cost ($/kW)',
                                                        'Generator:installed_cost_per_kw',
                                                        'dieselGenCost',
                                                        'Installed cost per kW of new generator capacity.',
                                                        1.0e9,
                                                        0),
                macrs_option_years:                 new REoptIntParameter(
                                                        'Generator MACRS (years)',
                                                        'Generator:macrs_option_years',
                                                        'dieselMacrsOptionYears',
                                                        'Select a 5- or 7-year depreciation schedule, or 0 to omit accelerated depreciation.',
                                                        100,
                                                        0),
                max_kw:                             new REoptFloatParameter(
                                                        'Generator maximum (kW)',
                                                        'Generator:max_kw',
                                                        'dieselMax',
                                                        'Largest amount of new generator capacity allowed per microgrid.',
                                                        1.0e6,
                                                        0),
                mgu_enabled:                        new REoptBooleanParameter(
                                                        'Generator',
                                                        'Generator:mgu_enabled',
                                                        'fossil',
                                                        'Allow new fuel-fired generators. Existing generators come from the circuit.'),
                min_kw:                             new REoptFloatParameter(
                                                        'Generator minimum (kW)',
                                                        'Generator:min_kw',
                                                        'dieselMin',
                                                        'Minimum amount of new generator capacity required per microgrid.',
                                                        1.0e6,
                                                        0),
                min_turn_down_pct:                  new REoptFloatParameter(
                                                        'Minimum generator loading (%)',
                                                        'Generator:min_turn_down_pct',
                                                        'minGenLoading',
                                                        'Minimum share of generator capacity while running on grid power. During outages, the report flags operation below this level.',
                                                        1,
                                                        0),
                om_cost_per_kw:                     new REoptFloatParameter(
                                                        'Fixed generator O&M ($/kW-year)',
                                                        'Generator:om_cost_per_kw',
                                                        'dieselOMCostKw',
                                                        'Annual operations and maintenance cost per kW of generator capacity.',
                                                        1.0e9,
                                                        0),
                om_cost_per_kwh:                    new REoptFloatParameter(
                                                        'Variable generator O&M ($/kWh)',
                                                        'Generator:om_cost_per_kwh',
                                                        'dieselOMCostKwh',
                                                        'Operations and maintenance cost per kWh generated, excluding fuel.',
                                                        1.0e9,
                                                        0),
            },
            PV: {
                can_curtail:                    new REoptBooleanParameter(
                                                    'Allow curtailment?',
                                                    'PV:can_curtail',
                                                    'solarCanCurtail',
                                                    'Allow solar and wind output to fall below available production.'),
                can_export_beyond_nem_limit:    new REoptBooleanParameter(
                                                    'Allow exports?',
                                                    'PV:can_export_beyond_nem_limit',
                                                    'solarCanExport',
                                                    'Allow excess solar and wind power to flow to the grid. The export credit applies only when exports are allowed.'),
                federal_itc_pct:                new REoptFloatParameter(
                                                    'Solar tax credit (%)',
                                                    'PV:federal_itc_pct',
                                                    'solarItcPercent',
                                                    'Investment tax credit as a percentage of eligible costs. Enter 0 to assume no credit.',
                                                    1,
                                                    0),
                installed_cost_per_kw:          new REoptFloatParameter(
                                                    'Solar cost ($/kW DC)',
                                                    'PV:installed_cost_per_kw',
                                                    'solarCost',
                                                    'Installed cost per kW DC of new solar capacity.',
                                                    1.0e9,
                                                    0),
                macrs_option_years:             new REoptIntParameter(
                                                    'Solar MACRS (years)',
                                                    'PV:macrs_option_years',
                                                    'solarMacrsOptionYears',
                                                    'Select a 5- or 7-year depreciation schedule, or 0 to omit accelerated depreciation.',
                                                    100,
                                                    0),
                max_kw:                         new REoptFloatParameter(
                                                    'Solar maximum (kW DC)',
                                                    'PV:max_kw',
                                                    'solarMax',
                                                    'Maximum new solar capacity per microgrid.',
                                                    1.0e9,
                                                    0),
                mgu_enabled:                    new REoptBooleanParameter(
                                                    'Solar',
                                                    'PV:mgu_enabled',
                                                    'solar',
                                                    'Allow new solar PV. Existing solar comes from the circuit.'),
                min_kw:                         new REoptFloatParameter(
                                                    'Solar minimum (kW DC)',
                                                    'PV:min_kw',
                                                    'solarMin',
                                                    'Minimum new solar capacity per microgrid.',
                                                    1.0e9,
                                                    0),
            },
            Wind: {
                federal_itc_pct:        new REoptFloatParameter(
                                            'Wind tax credit (%)',
                                            'Wind:federal_itc_pct',
                                            'windItcPercent',
                                            'Investment tax credit as a percentage of eligible costs. Enter 0 to assume no credit.',
                                            1,
                                            0),
                installed_cost_per_kw:  new REoptFloatParameter(
                                            'Wind cost ($/kW)',
                                            'Wind:installed_cost_per_kw',
                                            'windCost',
                                            'Installed cost per kW of new wind capacity.',
                                            1.0e9,
                                            0),
                macrs_option_years:     new REoptIntParameter(
                                            'Wind MACRS (years)',
                                            'Wind:macrs_option_years',
                                            'windMacrsOptionYears',
                                            'Select a 5- or 7-year depreciation schedule, or 0 to omit accelerated depreciation.',
                                            100,
                                            0),
                max_kw:                 new REoptFloatParameter(
                                            'Wind maximum (kW)',
                                            'Wind:max_kw',
                                            'windMax',
                                            'Maximum new wind capacity per microgrid.',
                                            1.0e9,
                                            0),
                mgu_enabled:            new REoptBooleanParameter(
                                            'Wind',
                                            'Wind:mgu_enabled',
                                            'wind',
                                            'Allow new wind turbines. Existing turbines come from the circuit.'),
                min_kw:                 new REoptFloatParameter(
                                            'Wind minimum (kW)',
                                            'Wind:min_kw',
                                            'windMin',
                                            'Minimum new wind capacity per microgrid.',
                                            1.0e9,
                                            0)
            },
            MicrogridUp: {
                singlePhaseRelayCost: new REoptFloatParameter(
                                        'Single-phase disconnect ($)',
                                        'MicrogridUp:singlePhaseRelayCost',
                                        'singlePhaseRelayCost',
                                        'Cost per single-phase AMI disconnect meter.',
                                        1.0e9,
                                        0),
                threePhaseRelayCost: new REoptFloatParameter(
                                        'Three-phase disconnect ($)',
                                        'MicrogridUp:threePhaseRelayCost',
                                        'threePhaseRelayCost',
                                        'Cost per three-phase disconnect relay.',
                                        1.0e9,
                                        0),
            }
        }
    }

    /**
     * - I need to be able to add parameters to the model so that they can't be overridden on a per-microgrid basis but they can be validated
     * @param {string} parameterName - a string of the form "<REopt parameter namespace>:<REopt parameter name>"
     * @param {REoptParameter} parameter - a REopt parameter
     */
    addReoptParameter(parameterName, parameter) {
        if (typeof parameterName !== 'string') {
            throw TypeError('The "parameter" argument must be typeof "string".');
        }
        if (!(parameter instanceof REoptParameter)) {
            throw TypeError('The "parameter" argument must be instanceof REoptParameter');
        }
        const [type, name] = parameterName.split(':');
        if (!Object.hasOwn(this.#reoptParameters, type)) {
            throw Error(`The parameter namespace "${type}" does not exist.`);
        }
        if (Object.hasOwn(this.#reoptParameters[type], name)) {
            throw Error(`The parameter "${name}" already exists.`);
        }
        this.#reoptParameters[type][name] = parameter;
    }

    /**
     * @param {string} parameterName - a string of the form "<REopt parameter namespace>:<REopt parameter name>"
     * @returns {REoptParameter}
     */
    getReoptParameter(parameterName) {
        if (typeof parameterName !== 'string') {
            throw TypeError('The "parameter" argument must be typeof "string".');
        }
        const [type, name] = parameterName.split(':');
        if (!Object.hasOwn(this.#reoptParameters, type) || !Object.hasOwn(this.#reoptParameters[type], name)) {
            throw Error(`The parameter "${parameterName}" does not exist.`);
        }
        return this.#reoptParameters[type][name];
    }

    /**
     * @returns {Array}
     */
    get reoptParameters() {
        const parameters = [];
        for (const namespace of Object.values(this.#reoptParameters)) {
            for (const parameter of Object.values(namespace)) {
                parameters.push(parameter);
            }
        }
        parameters.sort((a, b) => a.displayName.localeCompare(b.displayName, 'en'));
        return parameters;
    }

    set reoptParameters(reoptParameters) {
        throw Error('read-only accessor descriptor');
    }

    /**
     * @param {string} id - a string of the form "<microgrid name>:<REopt parameter namespace>:<REopt parameter name>"
     *  What changed? The value of a parameter. Which parameter changed? The one with the matching ID. What was the previous value of the parameter
     *  before the changed occurred? oldValue
     * @param {object} oldValue
     * @returns {undefined}
     */
    notifyObserversOfChangedProperty(id, oldValue) {
        for (const observer of this.observers) {
            observer.handleChangedProperty(this, id, oldValue);
        }
    }
}

/*
interface REoptParameter {
    +(get)displayName
    +(get)parameterName
    +(get)value
    +(set)value
}
*/
class REoptParameter {

    #alias;
    #displayName;
    #parameterName;
    #tooltip;
    #value;

    constructor(displayName, parameterName, alias, tooltip) {
        if (typeof displayName !== 'string') {
            throw TypeError('The "displayName" argument must be typeof "string".');
        }
        if (typeof parameterName !== 'string') {
            throw TypeError('The "parameterName" argument must be typeof "string".');
        }
        if (parameterName.split(':').length !== 2) {
            throw Error(`The "parameterName" argument "${parameterName}" must contain exactly one ":" character.`);
        }
        if (typeof alias !== 'string') {
            throw TypeError('The "alias" argument must be typeof "string".');
        }
        if (typeof tooltip !== 'string') {
            throw TypeError('The "tooltip" argument must be typeof "string".');
        }
        this.#displayName = displayName;
        this.#parameterName = parameterName;
        this.#alias = alias;
        this.#tooltip = tooltip;
        this.#value = null;
    }

    /**
     * @returns {string}
     */
    get alias() {
        return this.#alias;
    }

    set alias(alias) {
        throw Error('read-only accessor descriptor.');
    }

    /**
     * @returns {string}
     */
    get displayName() {
        return this.#displayName;
    }

    set displayName(displayName) {
        throw Error('read-only accessor descriptor.');
    }

    /**
     * @returns {string}
     */
    get parameterName() {
        return this.#parameterName;
    }

    set parameterName(parameterName) {
        throw Error('read-only accessor descriptor.');
    }

    /**
     * @returns {string}
     */
    get tooltip() {
        return this.#tooltip;
    }

    set tooltip(tooltip) {
        throw Error('read-only accessor descriptor.');
    }

    /**
     * @returns {object}
     */
    get value() {
        return this.#value;
    }

    /**
     * @param {object} value
     * @returns {undefined}
     */
    set value(value) {
        this.#value = value;
    }

    isSet() {
        return this.#value !== null;
    }

    unset() {
        this.#value = null;
    }
}

class REoptIntParameter extends REoptParameter {
    #max;
    #min;

    constructor(displayName, parameterName, alias, tooltip, max, min) {
        if (typeof max !== 'number') {
            throw TypeError('The "max" argument must be typeof "number".');
        }
        if (typeof min !== 'number') {
            throw TypeError('The "min" argument must be typeof "number".');
        }
        if (max < min) {
            throw Error('The "max" argument must be greater than the "min" argument.');
        }
        super(displayName, parameterName, alias, tooltip);
        this.#max = max;
        this.#min = min;
    }

    /**
     * @returns {number}
     */
    get value() {
        return super.value;
    }

    /**
     * @param {number} value
     * @returns {undefined}
     */
    set value(value) {
        if (typeof value !== 'number') {
            throw TypeError(`"${this.displayName}" must be typeof "number".`);
        }
        if (!Number.isInteger(value)) {
            throw TypeError(`"${this.displayName}" must be an integer.`);
        }
        if (value > this.#max) {
            throw Error(`"${this.displayName}" must be <= ${this.#max}.`)
        }
        if (value < this.#min) {
            throw Error(`"${this.displayName}" must be >= ${this.#min}.`)
        }
        super.value = value;
    }
}

class REoptFloatParameter extends REoptParameter {
    #max;
    #min;
    #savedValue;

    constructor(displayName, parameterName, alias, tooltip, max, min, savedValue = null) {
        if (typeof max !== 'number') {
            throw TypeError('The "max" argument must be typeof "number".');
        }
        if (typeof min !== 'number') {
            throw TypeError('The "min" argument must be typeof "number".');
        }
        if (max < min) {
            throw Error('The "max" argument must be greater than the "min" argument.');
        }
        super(displayName, parameterName, alias, tooltip);
        this.#max = max;
        this.#min = min;
        // A backend project can contain a valid value outside the editor's entry range.
        // Only that original value can be restored. All other edits use the normal limits.
        this.#savedValue = Number.isFinite(savedValue) ? savedValue : null;
    }

    /**
     * @returns {number}
     */
    get value() {
        return super.value;
    }

    /**
     * @param {number} value
     * @returns {number}
     */
    set value(value) {
        if (typeof value !== 'number') {
            throw TypeError(`"${this.displayName}" must be typeof "number".`);
        }
        if (isNaN(value)) {
            throw TypeError(`"${this.displayName}" must not be NaN.`);
        }
        if (value !== this.#savedValue && value > this.#max) {
            throw Error(`"${this.displayName}" must be <= ${this.#max}.`);
        }
        if (value !== this.#savedValue && value < this.#min) {
            throw Error(`"${this.displayName}" must be >= ${this.#min}.`);
        }
        super.value = value;
    }
}

class REoptStringParameter extends REoptParameter {

    #regex;

    constructor(displayName, parameterName, alias, tooltip, regex) {
        super(displayName, parameterName, alias, tooltip);
        if (!(regex instanceof RegExp)) {
            throw TypeError('The "regex" argument must be instance of RegExp.');
        }
        this.#regex = regex;
    }

    /**
     * @returns {string}
     */
    get value() {
        return super.value;
    }

    /**
     * @param {string} value
     * @returns {undefined}
     */
    set value(value) {
        if (typeof value !== 'string') {
            throw TypeError('The "value" argument must be typeof "string".');
        }
        if (!this.#regex.test(value)) {
            throw Error(`"${value}" must match the format description.`);
        }
        super.value = value;
    }
}

class REoptJsonObjectParameter extends REoptParameter {

    #requiredKeys;
    #placeholder;

    /**
     * @param {string} displayName
     * @param {string} parameterName
     * @param {string} alias
     * @param {string} tooltip
     * @param {Array} requiredKeys - keys the parsed object must have
     * @param {string} [placeholder=''] - example text shown in the empty textarea
     */
    constructor(displayName, parameterName, alias, tooltip, requiredKeys, placeholder='') {
        super(displayName, parameterName, alias, tooltip);
        if (!Array.isArray(requiredKeys) || requiredKeys.some(key => typeof key !== 'string')) {
            throw TypeError('The "requiredKeys" argument must be an array of strings.');
        }
        if (typeof placeholder !== 'string') {
            throw TypeError('The "placeholder" argument must be typeof "string".');
        }
        this.#requiredKeys = [...requiredKeys];
        this.#placeholder = placeholder;
    }

    /**
     * @returns {Array}
     */
    get requiredKeys() {
        return [...this.#requiredKeys];
    }

    /**
     * @returns {string}
     */
    get placeholder() {
        return this.#placeholder;
    }

    /**
     * @returns {string}
     */
    get value() {
        return super.value;
    }

    /**
     * @param {string} value - JSON text, or an empty string for "not provided"
     * @returns {undefined}
     */
    set value(value) {
        if (typeof value !== 'string') {
            throw TypeError('The "value" argument must be typeof "string".');
        }
        const text = value.trim();
        if (text !== '') {
            let object;
            try {
                object = JSON.parse(text);
            } catch (e) {
                throw Error(`"${this.displayName}" must be valid JSON (${e.message}).`);
            }
            if (typeof object !== 'object' || object === null || Array.isArray(object)) {
                throw Error(`"${this.displayName}" must be a JSON object.`);
            }
            const missingKeys = this.#requiredKeys.filter(key => !Object.hasOwn(object, key));
            if (missingKeys.length > 0) {
                const hint = Object.hasOwn(object, 'items') ? ' If you pasted an OpenEI API response, paste only the rate object inside "items".' : '';
                throw Error(`"${this.displayName}" is missing required keys: ${missingKeys.join(', ')}.${hint}`);
            }
        }
        super.value = text;
    }
}

class REoptBooleanParameter extends REoptParameter {

    constructor(displayName, parameterName, alias, tooltip) {
        super(displayName, parameterName, alias, tooltip);
    }

    /**
     * @returns {boolean}
     */
    get value() {
        return super.value;
    }

    /**
     * @param {boolean} value
     * @returns {undefined}
     */
    set value(value) {
        if (typeof value !== 'boolean') {
            throw TypeError('The "value" argument must be typeof "boolean".');
        }
        super.value = value;
    }
}
