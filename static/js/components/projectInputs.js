import { initializeMeterGrowth } from './meterGrowth.js';
import { REoptParametersModel, REoptIntParameter, REoptFloatParameter, REoptStringParameter, REoptJsonObjectParameter } from './reoptParameters/model.js';
import { REoptParametersController } from './reoptParameters/controller.js';
import { REoptParametersView, REoptInputView, convertPercentInputs } from './reoptParameters/view.js';
import { slideUp, slideDown, slideLeft, slideRight, toggleDivVisibility } from './fieldTransitions.js';

// A saved file starts as a read-only filename. Removing it restores the same
// picker used for a new project, including the CSV parser and its observers.
export function toggleRemoveButton(chunk) {
    const file = chunk.querySelector('input.file-input');
    if (!file) return;
    const button = chunk.querySelector('button.remove-btn');
    button.style.display = file.value ? 'inline-block' : 'none';
    if (file.value || file.type !== 'text') return;

    if (file.name === 'LOAD_CSV_NAME') {
        chunk.replaceChildren(window.csvLoadParser.modal.divElement);
        chunk.querySelector('button.remove-btn').style.display = 'none';
        return;
    }
    const picker = document.createElement('input');
    picker.type = 'file';
    picker.classList.add('file-input');
    picker.name = file.name;
    picker.id = file.name;
    const label = chunk.querySelector('label');
    if (label) label.htmlFor = picker.id;
    picker.accept = file.name === 'BASE_DSS_NAME' ? '.dss,.zip' : '.csv';
    file.replaceWith(picker);
    if (file.name === 'BASE_DSS_NAME') document.getElementById('upload-file-btn').hidden = false;
}

/** Limit description text. */
function limitTextareaCharacters() {
    const textarea = document.getElementById('DESCRIPTION');
    const characterCount = document.getElementById('characterCount');
    let text = textarea.value;
    // Trim the text if it exceeds the character limit.
    if (text.length > 140) {
        textarea.value = text.substr(0, 140);
        text = textarea.value;
    }
    characterCount.textContent = text.length + " / 140";
}

// All modes render the same validated fields, including the saved Inputs report.
export function initializeProjectInputs(in_data) {
    initializeOverrides();
    initializeValidation(in_data);
    initializeMeterGrowth();
    document.getElementById('techParamForm').addEventListener('formdata', event => convertPercentInputs(event.formData));
    initializeRateSwitch();
    document.getElementById('characterCount').textContent = document.getElementById('DESCRIPTION').value.length + ' / 140';
    document.getElementById('DESCRIPTION').addEventListener('input', limitTextareaCharacters);
    // Enable technology toggling.
    for (const id of ['solar', 'battery', 'fossil', 'wind']) {
        const toggle = () => toggleDivVisibility(id, id + 'Div');
        toggle();
        document.getElementById(id).addEventListener('change', toggle);
    }

    // Show/hide optional inputs, including during inline validation.
    for (const toggle of document.querySelectorAll('a.toggle')) {
        toggle.setAttribute('aria-expanded', 'false');
        toggle.addEventListener('click', event => {
            event.preventDefault();
            const open = toggle.classList.contains('show');
            toggle.textContent = open ? 'Show fewer inputs' : 'Advanced inputs';
            toggle.setAttribute('aria-expanded', String(open));
            toggle.classList.toggle('show', !open);
            toggle.classList.toggle('hide', open);
            const icon = toggle.previousElementSibling;
            icon.classList.toggle('fa-plus-square', !open);
            icon.classList.toggle('fa-minus-square', open);
            if (open) slideDown(toggle.nextElementSibling);
            else slideUp(toggle.nextElementSibling);
        });
    }
}

// An imported study can have an island-specific target. Keep it when editing
// that study while leaving the ordinary override picker unchanged.
function addOutageDuration(parameters) {
    parameters.addReoptParameter(
        'MicrogridUp:outageDuration',
        new REoptIntParameter(
            'Outage Duration (hours)',
            'MicrogridUp:outageDuration',
            'outageDuration',
            'Please enter a number 1-8760 to specify the duration of the added major outage in hours.',
            8760,
            1));
}

function initializeOverrides() {
    // - Create microgrid-specific REopt parameters widget
    const reoptParametersModel = new REoptParametersModel();
    const reoptParametersController = new REoptParametersController(reoptParametersModel);
    const reoptParametersView = new REoptParametersView(reoptParametersController);
    window.reoptParametersModel = reoptParametersModel;
    window.reoptParametersView = reoptParametersView;
    document.getElementById('reoptParametersMVC').replaceChildren(reoptParametersView.modal.divElement);

    window.createReoptParametersMVC = function(microgrids) {
        reoptParametersModel.reset();
        for (const [name, microgrid] of Object.entries(microgrids)) {
            reoptParametersModel.addReoptParametersInstance(name);
            // Relay costs live next to reopt_inputs. Both use the model's aliases.
            const {reopt_inputs, ...relayCosts} = microgrid.parameter_overrides ?? {};
            const instance = reoptParametersModel.getReoptParametersInstance(name);
            if (reopt_inputs?.outageDuration !== undefined) addOutageDuration(instance);
            const parameters = instance.reoptParameters;
            for (const [alias, value] of Object.entries({...relayCosts, ...reopt_inputs})) {
                parameters.find(parameter => parameter.alias === alias).value = value;
            }
        }
        reoptParametersView.renderContent();
    };
}

function initializeValidation(in_data) {
    const reoptValidationModel = new REoptParametersModel();
    reoptValidationModel.addReoptParametersInstance('validationMg');
    const validationMg = reoptValidationModel.getReoptParametersInstance('validationMg');
    addOutageDuration(validationMg);
    // Remaining parameters are site-wide.
    validationMg.addReoptParameter(
        'MicrogridUp:maxRuntimeSeconds',
        // - This is a Microgridup-specific variable that is added to the actual ElectricUtility:outage_start_time_step parameter to set the
        //   ElectricUtility:outage_end_time_step parameter in our back-end
        new REoptIntParameter(
            'Maximum REopt Run-time (seconds)',
            'MicrogridUp:maxRuntimeSeconds',
            'maxRuntimeSeconds',
            'Please enter a number 30-86400. A greater maximum REopt run-time could result in more precise REopt results. A maximum REopt run-time that is too short could result in an error.',
            86400,
            30));
    validationMg.addReoptParameter(
        'MicrogridUp:QSTS_STEPS',
        new REoptIntParameter(
            'Interconn. Time Steps (hours)',
            'MicrogridUp:QSTS_STEPS',
            'QSTS_STEPS',
            'Enter 1 to 480 hourly time steps for the interconnection analysis.',
            480,
            1));
    validationMg.addReoptParameter(
        'MicrogridUp:latitude',
        // - REopt does have a Site:latitude property, but we treat latitude as separate from other REopt inputs from a input perspective
        new REoptFloatParameter(
            'Latitude',
            'MicrogridUp:latitude',
            'latitude',
            'Specify the latitude of the load/grid as a decimal.',
            90,
            -90));
    validationMg.addReoptParameter(
        'MicrogridUp:longitude',
        // - REopt does have a Site:longitude property, but we treat latitude as separate from other REopt inputs from a input perspective
        new REoptFloatParameter(
            'Longitude',
            'MicrogridUp:longitude',
            'longitude',
            'Specify the longitude of the load/grid as a decimal.',
            180,
            -180));
    validationMg.addReoptParameter(
        'MicrogridUp:MODEL_DIR',
        new REoptStringParameter(
            'Project Name',
            'MicrogridUp:MODEL_DIR',
            'MODEL_DIR',
            'A project name must be unique and can only include (1) lowercase letters (a-z), (2) digits (0-9), and (3) hyphens ("-"). Underscores and spaces are not allowed.',
            /^[a-z0-9\-]+$/));
    validationMg.addReoptParameter(
        'MicrogridUp:LOAD_GROWTH_PERCENT',
        new REoptFloatParameter(
            'Global Load Growth (%)',
            'MicrogridUp:LOAD_GROWTH_PERCENT',
            'LOAD_GROWTH_PERCENT',
            'Enter 0–500% growth for all meters. You can also retain the saved growth rate from a Python project.',
            500,
            0,
            in_data.LOAD_GROWTH_PERCENT >= -100 ? in_data.LOAD_GROWTH_PERCENT : null));
    validationMg.addReoptParameter(
        'MicrogridUp:LOAD_GROWTH_SPECIFIC',
        new REoptJsonObjectParameter(
            'Specific Load Growth (JSON format)',
            'MicrogridUp:LOAD_GROWTH_SPECIFIC',
            'LOAD_GROWTH_SPECIFIC',
            'Use the exact CSV heading and a percentage of −100 or more for each meter. Example: {"meter1": 10, "meter2": -5.5}.',
            [],
            '{"meter1": 10, "meter2": 5}'));
    const reoptValidationController = new REoptParametersController(reoptValidationModel);
    // - Get the actual parameter values from allInputData.json and use them to set the values of the dynamic inputs
    const parameters = Object.entries(in_data.REOPT_INPUTS);
    parameters.push(
        ['singlePhaseRelayCost', in_data.singlePhaseRelayCost],
        ['threePhaseRelayCost', in_data.threePhaseRelayCost],
        ['QSTS_STEPS', in_data.QSTS_STEPS],
        ['latitude', in_data.WIZARD_LOCATION?.latitude ?? null],
        ['longitude', in_data.WIZARD_LOCATION?.longitude ?? null],
        ['MODEL_DIR', in_data.MODEL_DIR || null],
        // - Projects saved before load growth was persisted in allInputData.json lack these two keys, so I need default values
        ['LOAD_GROWTH_PERCENT', in_data.LOAD_GROWTH_PERCENT ?? 0],
        ['LOAD_GROWTH_SPECIFIC', Object.keys(in_data.LOAD_GROWTH_SPECIFIC ?? {}).length === 0 ? '' : JSON.stringify(in_data.LOAD_GROWTH_SPECIFIC)])
    for (const [key, value] of parameters) {
        const reoptParameter = validationMg.reoptParameters.find(parameter => parameter.alias === key);
        if (value !== null) {
            reoptParameter.value = key === 'fuelAvailable' ? in_data.SITE_FUEL_GAL ?? value : value;
        }
        const reoptInputView = new REoptInputView(reoptValidationController, `validationMg:${reoptParameter.parameterName}`);
        const replacementDiv = document.getElementById(reoptParameter.alias);
        replacementDiv.replaceWith(reoptInputView.modal.divElement);
    }
}

function initializeRateSwitch() {
    // - Add logic for the Custom URDB Rate switch
    const urdbResponseSwitch = document.getElementById('urdbResponseSwitch');
    const urdbResponseTextArea = document.getElementById('urdbResponse');
    const urdbResponseChunk = urdbResponseTextArea.closest('.chunk');
    const blendedRateChunks = ['energyCost', 'demandCost'].map(alias => document.getElementById(alias).closest('.chunk'));
    // - Make the Yes/No input match the text area during edit workflows
    urdbResponseSwitch.value = urdbResponseTextArea.value.trim() === '' ? 'false' : 'true';
    // - Use the "animate" argument to not show an animation on page load
    function applyUrdbResponseSwitch(animate) {
        const useCustomJson = urdbResponseSwitch.value === 'true';
        if (useCustomJson && document.getElementById('rate-options')) document.getElementById('rate-options').open = true;
        const shownChunks = useCustomJson ? [urdbResponseChunk] : blendedRateChunks;
        const hiddenChunks = useCustomJson ? blendedRateChunks : [urdbResponseChunk];
        for (const chunk of hiddenChunks) {
            if (animate) {
                slideLeft(chunk);
            } else {
                chunk.style.display = 'none';
            }
        }
        for (const chunk of shownChunks) {
            if (animate) {
                slideRight(chunk);
            } else {
                chunk.style.display = '';
            }
        }
    }
    applyUrdbResponseSwitch(false);
    urdbResponseSwitch.addEventListener('change', () => {
        // - Clear the text area if the user does not use the Custom URDB Rate
        if (urdbResponseSwitch.value === 'false') {
            urdbResponseTextArea.value = '';
            urdbResponseTextArea.dispatchEvent(new Event('change'));
        }
        applyUrdbResponseSwitch(true);
    });
}
