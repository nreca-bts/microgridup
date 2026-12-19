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
        checkbox.checked = selected.has(load);
        const label = document.createElement('label');
        label.style.display = 'inline-block';
        label.style.paddingRight = '5px';
        label.append(checkbox, load);
        form.append(label);
    }
    const instruction = document.createElement('p');
    instruction.textContent = data.loads.length ? 'Select all critical loads.' : 'No loads to select from.';
    document.getElementById('critLoads').replaceChildren(instruction, window.createSelectAllCriticalLoadsButton(form), form);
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

// Open a closed "Advanced inputs" group before moving keyboard focus.
// Keep the message out of meter labels, whose text is part of the submitted data.
export function showProblem(message, target) {
    clearProblem();
    let field = typeof target === 'string' ? document.querySelector(target) : target;
    field ??= document.getElementById('submitEverything');
    for (let node = field.parentElement; node; node = node.parentElement) {
        const toggle = node.previousElementSibling;
        if (toggle?.matches('a.toggle.show')) toggle.click();
    }
    if (!field.getClientRects().length) {
        // A disabled technology can still have a bad price from a previous edit.
        const group = field.closest('#techParamForm > div, #circuitCreator, #circuitUpload');
        if (group?.id.endsWith('Div')) group.style.display = 'block';
        if (['energyCost', 'demandCost'].includes(field.id)) {
            field.closest('.chunk').style.display = '';
        }
        if (!field.getClientRects().length) field = group?.id.startsWith('circuit')
            ? document.querySelector('input[name=circuit]:checked') ?? document.getElementById('wizard')
            : document.getElementById('submitEverything');
    }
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
        const anchor = field.closest('tr')?.closest('table') ?? field.closest('.chunk') ?? field;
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

export function hasInvalidInput() {
    const caution = document.querySelector('.caution');
    if (!caution) return false;
    const row = caution.closest('tr, .div--modal');
    const field = row?.querySelector('input:not([type=hidden]), textarea') ?? row?.querySelector('select');
    showProblem(caution, field ?? caution);
    return true;
}

const projectNamePattern = /^[a-z0-9-]+$/;

export function validProjectName(renaming = false) {
    const field = document.getElementById('MODEL_DIR');
    if (!projectNamePattern.test(field.value)) {
        showProblem('Enter a project name using lowercase letters, digits and hyphens.', field);
        return false;
    }
    if (!renaming && field.dataset.savedName && field.value !== field.dataset.savedName) {
        showProblem('Click Rename to apply this name or restore “' + field.dataset.savedName + '” before continuing.', field);
        return false;
    }
    return true;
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

export function validateProject(parser) {
    clearProblem();
    if (!validProjectName() || hasInvalidInput()) return false;
    const file = document.querySelector('[name=LOAD_CSV], [name=LOAD_CSV_NAME]');
    if (!file?.value) {
        showProblem('Choose a CSV with 8,760 hours of load data.', '[name=LOAD_CSV]');
        return false;
    }
    if (file.type === 'file' && !parser.getLoads()) {
        showProblem('Wait for the load profile to finish loading or choose the file again.', file);
        return false;
    }
    if (document.getElementById('urdbResponseSwitch').value === 'true' && !document.getElementById('urdbResponse').value.trim()) {
        showProblem('Paste the custom URDB rate or select No to use energy and demand charges.', '#urdbResponse');
        return false;
    }
    const growth = document.getElementById('LOAD_GROWTH_SPECIFIC');
    if (growth?.value.trim()) {
        let rates;
        try {
            rates = JSON.parse(growth.value);
            if (!rates || Array.isArray(rates) || typeof rates !== 'object') throw Error();
        } catch {
            showProblem('Enter a JSON object for specific load growth.', growth);
            return false;
        }
        if (!parser.getLoads()) {
            showProblem('Wait for the load profile to finish loading or choose the file again.', '[name=LOAD_CSV], [name=LOAD_CSV_NAME]');
            return false;
        }
        const meters = new Set(parser.getLoads().map(load => load.getProperty('name')));
        const missing = Object.keys(rates).find(meter => !meters.has(meter));
        if (missing !== undefined) {
            showProblem('No meter named "' + missing + '" in the load profile. Check specific load growth.', growth);
            return false;
        }
    }
    return true;
}

// Keep the step summaries out of the read-only Inputs report. Use the actual
// preview and validation state so a changed circuit also clears its ready flag.
export function watchSteps() {
    const notes = [...document.querySelectorAll('main h3')].map(heading => {
        const note = document.createElement('small');
        note.className = 'step-status';
        note.style.fontWeight = 'normal';
        note.style.marginLeft = '0.8em';
        heading.append(' ', note);
        return note;
    });
    function update() {
        const loadFile = document.querySelector('[name=LOAD_CSV], [name=LOAD_CSV_NAME]');
        const hasLoad = loadFile?.value && (loadFile.type !== 'file' || window.csvLoadParser.getLoads());
        const circuit = !!window.circuitVersion;
        const counts = document.querySelectorAll('#criticalLoadsSelect input:checked').length;
        const preview = document.getElementById('oldPartitionDiv')?.offsetParent || window.previewedMicrogrids;
        const manual = document.getElementById('manualPartitioningContainer');
        const assigned = manual.offsetParent && Number(manual.dataset.quantity) === Number(document.getElementById('mgQuantity').value)
            && new Set(Object.values(window.loadAssignmentState).filter(Boolean)).size === Number(manual.dataset.quantity);
        const labels = [
            document.querySelector('#modelInfoForm .caution') ? 'Check inputs' : hasLoad && projectNamePattern.test(document.getElementById('MODEL_DIR').value) ? 'Ready' : '',
            circuit ? (counts ? 'Ready' : 'Choose critical loads') : '',
            circuit && counts && (preview || assigned) ? 'Ready' : '',
            document.querySelector('#techParamForm > div:not(#reoptParametersMVC) .caution') ? 'Check inputs' : 'Ready',
            document.querySelector('#reoptParametersMVC .caution') ? 'Check inputs' : ''
        ];
        notes.forEach((note, index) => {
            const value = labels[index];
            if (note.textContent !== value) {
                note.style.color = value === 'Ready' ? 'seagreen' : '#8a4500';
                note.textContent = value;
            }
        });
    }
    // Select All can dispatch hundreds of changes. Read layout once per frame.
    let frame;
    const refresh = () => {
        if (!frame) frame = requestAnimationFrame(() => { frame = null; update(); });
    };
    document.addEventListener('input', refresh);
    document.addEventListener('change', refresh);
    document.addEventListener('input', clearProblem);
    document.addEventListener('click', event => {
        if (event.target.closest('button')) clearProblem();
        refresh();
    }, true);
    const observer = new MutationObserver(refresh);
    for (const id of ['critLoads', 'partitionPreviewerContainer', 'modelInfoForm', 'techParamForm']) {
        observer.observe(document.getElementById(id), {subtree: true, childList: true, attributes: true, attributeFilter: ['class']});
    }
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
