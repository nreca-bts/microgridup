import { getTickedCriticalLoads, manualCoverage } from './partitionChecks.js';
import { meterMatches } from './studySummary.js';

// Keep the meter file, previews, uploads and run on the version the user opened.
// Retry reads a separate attempt. Edit always reads the published study.
export function fetchProject(path, options) {
    const retry = document.getElementById('retry-note')?.dataset.revision;
    if (retry) return fetch(path + '?retry=' + encodeURIComponent(retry), options);
    const edit = document.getElementById('modelInfoForm')?.dataset.editRevision;
    return fetch(edit ? path + '?edit=' + encodeURIComponent(edit) : path, options);
}

// Shared by the wizard, circuit uploader, and editor. A selection is only as
// current as the submitted circuit, including its version and meter list.
export function acceptCircuit(data, saved = false) {
    window.circuitVersion = data.circuit_version;
    window.circuitIsSpecified = true;
    window.loadsList = data.loads;
    window.circuitServices = data.services;
    window.circuitInventory = data.inventory;
    window.outageLocationInputView.setOptions(data.outage_locations);
    document.getElementById('MODEL_DIR').readOnly = !document.getElementById('modelInfoForm').dataset.editRevision;

    const manual = document.getElementById('manualPartitioningContainer');
    manual.style.display = 'none';
    const assignments = document.createElement('div');
    assignments.id = 'loadAssignmentContainer';
    manual.replaceChildren(assignments);

    const form = document.createElement('form');
    form.id = 'criticalLoadsSelect';
    form.className = 'chunk';
    const selected = new Set(data.critical_loads);
    for (const load of data.loads) {
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.dataset.loadId = load;
        checkbox.checked = selected.has(load);
        const label = document.createElement('label');
        label.style.display = 'inline-block';
        label.style.paddingRight = '5px';
        label.append(checkbox, load);
        form.append(label);
    }
    const controls = document.getElementById('critLoads');
    if (data.loads.length) controls.replaceChildren(window.createSelectAllCriticalLoadsButton(form), form);
    else controls.replaceChildren('No loads to select from.', form);
    if (!saved) {
        window.filename = data.filename;
        document.getElementById('previewPartitionsButton').disabled = false;
        const method = document.getElementById('partitionMethod');
        method.disabled = false;
        method.dispatchEvent(new Event('change'));
    }
    window.disableInputs?.();
}

export function clearProblem() {
    const error = document.getElementById('project-error');
    if (!error) return;
    if (!error.hasAttribute('data-generated')) {
        error.removeAttribute('id');
        error.removeAttribute('role');
    } else {
        error.remove();
    }
    for (const field of document.querySelectorAll('[aria-errormessage="project-error"]')) {
        field.removeAttribute('aria-errormessage');
        field.removeAttribute('aria-invalid');
    }
}

// Both the next-action link and Run must reach fields inside collapsed sections.
function reveal(target) {
    let field = typeof target === 'string' ? document.querySelector(target) : target;
    field ??= document.getElementById('submitEverything');
    if (field.closest('#criticalLoadsSelect') && !field.getClientRects().length) {
        const filter = document.getElementById('meter-filter');
        if (filter?.value) {
            filter.value = '';
            filter.dispatchEvent(new Event('input', {bubbles: true}));
        }
    }
    for (let node = field.parentElement; node; node = node.parentElement) {
        if (node.matches('details')) node.open = true;
        const toggle = node.previousElementSibling;
        if (toggle?.matches('a.toggle.show')) toggle.click();
    }
    if (!field.getClientRects().length) {
        // A disabled technology can still have a bad price from a previous edit.
        const group = field.closest('#solarDiv, #batteryDiv, #fossilDiv, #windDiv, #circuitCreator, #circuitUpload');
        if (group?.id.endsWith('Div')) group.style.display = 'block';
        if (['energyCost', 'demandCost'].includes(field.id)) {
            field.closest('.chunk').style.display = '';
        }
        if (!field.getClientRects().length) field = group?.id.startsWith('circuit')
            ? document.querySelector('input[name=circuit]:checked') ?? document.getElementById('wizard')
            : document.getElementById('submitEverything');
    }
    return field;
}

// Keep the message out of meter labels, whose text is part of the submitted data.
export function showProblem(message, target) {
    clearProblem();
    const field = reveal(target);
    // The widgets already show their own validation messages. Keep those in
    // place so focusing the invalid field doesn't add a second copy.
    const error = message instanceof Element ? message : document.createElement('p');
    error.id = 'project-error';
    error.setAttribute('role', 'alert');
    if (error !== message) {
        error.setAttribute('data-generated', '');
        error.style.color = '#a32216';
        error.style.overflowWrap = 'anywhere';
        error.textContent = message.message || message;
        // Keep request errors in the form, even when a header action failed.
        const anchor = field.closest('header') ? document.getElementById('step1-heading')
            : field.closest('tr')?.closest('table') ?? field.closest('.chunk') ?? field;
        anchor.before(error);
    }
    field.setAttribute('aria-errormessage', error.id);
    field.setAttribute('aria-invalid', 'true');
    if (field.tabIndex < 0 || field.disabled) {
        error.tabIndex = -1;
        error.focus({preventScroll: true});
    } else {
        field.focus({preventScroll: true});
    }
    error.scrollIntoView({block: 'center'});
}

// Each check supplies a short step hint, a focus target and an explanation for Run.
// Inactive wizard fields are outside the project forms and are never posted for an upload.
function issue(label, target, message = label + '.') {
    return {label, target, message};
}

function inputProblem(root) {
    const caution = [...root.querySelectorAll('.caution')].find(node =>
        !node.closest('#circuitCreator') || document.getElementById('wizard').checked);
    if (!caution) return;
    const row = caution.closest('tr, .div--modal');
    const field = row?.querySelector('input:not([type=hidden]), textarea') ?? row?.querySelector('select');
    const label = field?.labels?.[0]?.firstChild?.textContent.trim();
    return issue(label ? 'Check ' + label : 'Check inputs', field ?? caution, caution);
}

function report(problem) {
    if (problem) showProblem(problem.message, problem.target);
    return !problem;
}

export function hasInvalidInput(root = document) {
    return !report(inputProblem(root));
}

function nameProblem(renaming = false) {
    const name = document.getElementById('MODEL_DIR');
    if (!/^[a-z0-9-]+$/.test(name.value)) {
        return issue('Enter a project name', name, 'Enter a project name using lowercase letters, digits and hyphens.');
    }
    if (!renaming && name.dataset?.savedName && name.value !== name.dataset.savedName) {
        return issue('Apply the project name', name,
            'Click Rename to apply this name or restore “' + name.dataset.savedName + '” before continuing.');
    }
}

export function validProjectName(renaming = false) {
    return report(nameProblem(renaming));
}

// Keep preview requests on the saved project while its proposed name is being typed.
export function projectName() {
    const field = document.getElementById('MODEL_DIR');
    return field.dataset.savedName ?? field.value;
}

export function enableRename(inputs, forgetSubmittedCircuit) {
    const form = document.getElementById('modelInfoForm');
    if (!form.dataset.editRevision) return;
    const field = document.getElementById('MODEL_DIR');
    field.dataset.savedName = inputs.MODEL_DIR;
    field.readOnly = false;
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = 'Rename';
    button.disabled = true;
    const note = document.createElement('small');
    note.setAttribute('role', 'status');
    field.after(button, note);
    field.addEventListener('input', () => {
        button.disabled = field.value === field.dataset.savedName;
        note.textContent = button.disabled ? '' : 'Rename saves only the name. Other edits stay in this tab.';
    });
    button.addEventListener('click', async () => {
        if (!validProjectName(true)) return;
        button.disabled = field.readOnly = true;
        try {
            const response = await fetchProject('/rename', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({project: field.dataset.savedName, new_name: field.value})
            });
            const result = await response.json();
            if (!response.ok) throw Error(result.message);
            inputs.MODEL_DIR = field.dataset.savedName = result.project;
            inputs.edit_revision = form.dataset.editRevision = result.edit_revision;
            history.replaceState(null, '', result.url);
            note.textContent = 'Renamed to ' + result.project + '.';
            // A staged upload belongs to the old project name. Keep its form
            // fields and selected file, but never reuse another tab's upload.
            if (window.filename && window.filename !== document.getElementById('circuitPostCreation')?.value) {
                forgetSubmittedCircuit();
                note.textContent += ' Submit or upload the edited circuit again before running.';
            }
        } catch (error) {
            note.textContent = '';
            showProblem(error, field);
        } finally {
            field.readOnly = false;
            button.disabled = field.value === field.dataset.savedName;
        }
    });
}

function locationProblem() {
    for (const [id, limit] of [['latitude', 90], ['longitude', 180]]) {
        const field = document.getElementById(id);
        const value = field.value.trim();
        if (!value || !Number.isFinite(Number(value)) || Math.abs(Number(value)) > limit) {
            return issue('Enter site ' + id, field, 'Enter a ' + id + ' between -' + limit + ' and ' + limit + ' degrees.');
        }
    }
}

export function validateWizardLocation() {
    return report(locationProblem());
}

function profileProblem(parser) {
    const file = document.querySelector('[name=LOAD_CSV], [name=LOAD_CSV_NAME]');
    if (!file?.value) return issue('Choose the hourly load CSV', file, 'Choose a CSV with 8,760 hourly kW readings per meter.');
    const growth = document.getElementById('LOAD_GROWTH_SPECIFIC');
    const loads = parser.getLoads();
    if ((file.type === 'file' || growth?.value.trim()) && !loads) {
        return issue('Check the load CSV', file, 'Wait for the load profile to finish loading or choose the file again.');
    }
    if (window.circuitVersion && loads) {
        const {missing} = meterMatches(loads, window.loadsList);
        if (missing.length) {
            return issue('Match the load CSV to the circuit', file, 'Supply hourly readings for every circuit load, including ' + missing[0] + '.');
        }
    }
    const invalidRate = document.querySelector('#meter-growth input:invalid');
    if (invalidRate) return issue('Check meter growth', invalidRate, invalidRate.validationMessage);
    if (growth?.value.trim()) {
        let rates;
        try {
            rates = JSON.parse(growth.value);
            if (!rates || Array.isArray(rates) || typeof rates !== 'object') throw Error();
        } catch {
            return issue('Check load growth', growth, 'Enter a JSON object for specific load growth.');
        }
        const meters = new Set(loads.map(load => load.getProperty('name')));
        const missing = Object.keys(rates).find(meter => !meters.has(meter));
        if (missing !== undefined) {
            return issue('Check load growth', growth, 'No meter named "' + missing + '" in the load profile. Check specific load growth.');
        }
    }
    const extra = document.querySelector('[name=ADDITIONAL_LOADSHAPE]')?.value ||
        document.querySelector('[name=ADDITIONAL_LOADSHAPE_NAME]:checked');
    const profile = document.getElementById('ADDITIONAL_LOADSHAPE');
    if (extra && profile?.validity.customError) {
        return issue('Check the additional loadshape', profile, profile.validationMessage);
    }
    if (extra && !document.getElementById('additionalLoadshapeMeterSelect').value) {
        return issue('Select the additional profile’s meter', '#additionalLoadshapeMeterSelect');
    }
}

function circuitProblem() {
    if (window.circuitVersion && window.filename) return;
    if (document.getElementById('wizard').checked) {
        const location = locationProblem();
        if (location) return location;
        if (!window.circuitModel.getElements(element => element.getProperty('type') === 'load').length) {
            const meter = document.querySelector('#circuitUserControlsView select[aria-label=Meter]');
            return issue('Add loads to the circuit', meter ?? '#circuitUserControlsView select');
        }
        return issue('Submit the circuit', '#submit-circuit');
    }
    if (!document.getElementById('upload').checked) return issue('Choose a circuit source', '#wizard');
    if (!document.querySelector('[name=BASE_DSS_NAME]')?.value) {
        return issue('Choose a DSS or ZIP file', '[name=BASE_DSS_NAME]');
    }
    return issue('Upload the circuit', '#upload-file-btn');
}

function equipmentProblem() {
    const fuel = document.getElementById('fuelAvailable');
    if (fuel?.validity.customError) {
        return issue('Check the fuel limit', fuel, fuel.validationMessage);
    }
    if (document.getElementById('urdbResponseSwitch').value === 'true' && !document.getElementById('urdbResponse').value.trim()) {
        return issue('Enter the custom rate', '#urdbResponse', 'Paste the custom URDB rate or select No to use energy and demand charges.');
    }
}

function backupProblem(critical) {
    if (!window.circuitVersion) return issue('Needs a circuit', '#step1-heading');
    if (!critical.length) return issue('Choose critical loads', '#criticalLoadsSelect input', 'Select at least one critical load.');
    if (document.getElementById('outageLocationSelect').value === 'other lines' &&
        !document.getElementById('FAULTED_LINES').value.split(',').some(name => name.trim())) {
        return issue('Enter faulted lines', '#FAULTED_LINES', 'Enter a line name or choose None to skip the control test.');
    }
}

function partitionProblem(critical) {
    if (!critical.length) return issue('Needs critical loads', '#step2-heading');
    if (document.getElementById('oldPartitionDiv')?.offsetParent) return;
    const method = document.getElementById('partitionMethod').value;
    if (!method) return issue('Choose a partitioning method', '#partitionMethod');
    if (method === 'manual' || method === 'loadGrouping') {
        const quantity = Number(document.getElementById('mgQuantity').value);
        const manual = document.getElementById('manualPartitioningContainer');
        if (!Number.isInteger(quantity) || quantity < 1 || quantity > window.loadsList.length) {
            return issue('Enter the number of microgrids', '#mgQuantity');
        }
        if (manual.style.display === 'none' || quantity !== Number(manual.dataset.quantity)) {
            return issue('Press Go to create groups', '#makeManuallyPartitioningContainerButton');
        }
        const assignments = window.loadAssignmentState;
        if (method === 'manual') {
            const coverage = manualCoverage(critical, assignments);
            if (coverage.missing.length) {
                return issue('Assign all critical loads', '.multiSelectToggle',
                    'Assign every critical load to a microgrid, including ' + coverage.missing[0] + '.');
            }
        }
        if (new Set(Object.values(assignments).filter(Boolean)).size !== quantity) {
            return issue('Assign loads to each microgrid', '.multiSelectToggle');
        }
        // Only Preview can confirm coverage when a switch adds unassigned downstream loads.
        if (method === 'loadGrouping' && !window.previewedMicrogrids && manualCoverage(critical, assignments).missing.length) {
            return issue('Preview to confirm coverage', '#previewPartitionsButton',
                'Preview the groups to check which critical loads are included behind each switch.');
        }
        const names = new Set();
        for (const input of document.querySelectorAll('#partitioningTextInput input[id$="Name"]')) {
            const name = input.value.trim() || input.dataset.mgId;
            if (names.has(name)) return issue('Use unique microgrid names', input, 'Another microgrid already uses the name ' + name + '.');
            names.add(name);
        }
        return;
    }
    if (!document.getElementById('partitionCount').value) {
        return issue('Choose a microgrid count', '#partitionCount');
    }
    if (!window.previewedMicrogrids) {
        return issue('Preview required', '#previewPartitionsButton', 'Preview the partitions before running.');
    }
}

export function projectChecks(parser) {
    const critical = getTickedCriticalLoads();
    const checks = [
        nameProblem() || profileProblem(parser) || circuitProblem(),
        backupProblem(critical),
        partitionProblem(critical) || (document.getElementById('partitionOverrideReview') && issue('Review unapplied overrides', '#discardPartitionOverrides')),
        equipmentProblem(),
        null
    ];
    // Never let a collapsed section hide a validation problem.
    for (const section of document.querySelectorAll('main [data-step]')) {
        const index = Number(section.dataset.step) - 1;
        checks[index] = inputProblem(section) || checks[index];
    }
    return checks;
}

export function validateProject(parser) {
    clearProblem();
    return report(projectChecks(parser).find(Boolean));
}

// Keep the same checks on the step headings, in Review and at submission time.
export function watchSteps() {
    const notes = [1, 2, 3, 4, 5].map(step => {
        const note = document.createElement('small');
        note.className = 'step-status';
        const heading = document.getElementById('step' + step + '-heading');
        heading.append(' ', note);
        return note;
    });
    const next = document.getElementById('project-next');
    const action = document.createElement('button');
    action.type = 'button';
    action.className = 'next-action';
    action.addEventListener('click', () => {
        const problem = projectChecks(window.csvLoadParser).find(Boolean);
        if (!problem) return;
        const field = reveal(problem.target);
        field.focus({preventScroll: true});
        field.scrollIntoView({block: 'center'});
    });
    function update() {
        const checks = projectChecks(window.csvLoadParser);
        const first = checks.findIndex(Boolean);
        notes.forEach((note, index) => {
            const value = checks[index]?.label ?? (index === 4 && first !== -1 ? 'Review inputs' : 'Ready');
            if (note.textContent !== value) {
                note.textContent = value;
                note.classList.toggle('ready', value === 'Ready');
            }
        });
        if (first === -1) {
            if (next.textContent !== 'Ready to run') next.textContent = 'Ready to run';
        } else {
            const label = 'Step ' + (first + 1) + ' · ' + checks[first].label;
            if (action.textContent !== label) action.textContent = label;
            if (!action.isConnected) next.replaceChildren(action);
        }
    }
    // Select All can dispatch hundreds of changes. Read layout once per frame.
    let frame;
    const refresh = () => {
        if (!frame) frame = requestAnimationFrame(() => { frame = null; update(); });
    };
    document.addEventListener('input', refresh);
    document.addEventListener('change', refresh);
    document.addEventListener('partitionschanged', refresh);
    document.addEventListener('input', clearProblem);
    document.addEventListener('click', event => {
        if (event.target.closest('button')) clearProblem();
        refresh();
    }, true);
    const observer = new MutationObserver(refresh);
    observer.observe(document.querySelector('main'), {subtree: true, childList: true, attributes: true, attributeFilter: ['class']});
    refresh();
}

export async function runDestination(response, modelName) {
    if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw Error(detail?.message || detail?.error || 'Run request failed (HTTP ' + response.status + '). Check the project status before retrying.');
    }
    const target = '/load/' + modelName;
    if (!response.redirected) {
        const data = await response.json().catch(() => ({}));
        if (data?.url === target) return target;
    } else {
        const url = new URL(response.url);
        if (url.origin === location.origin && (url.pathname === target || url.pathname === '/data/projects/' + modelName + '/output_final.html')) {
            return url.pathname;
        }
    }
    throw Error('Could not open the run. Check the project status on Home before retrying.');
}
