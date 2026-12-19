// Keep unsaved form settings in this tab only. Never serialize source files,
// meter histories, server paths, partition previews or submission credentials.
export function fields() {
    return [...document.querySelectorAll('#modelInfoForm [id], #backupForm [id], #techParamForm [id], #latitude, #longitude, .uploadLocation')]
        .filter(field => field.matches('input, select, textarea') && !field.readOnly && field.type !== 'file'
            && !field.closest('#reoptParametersMVC, #tank-fields') && !['FAULTED_LINES', 'outageLocationSelect', 'additionalLoadshapeMeterSelect'].includes(field.id));
}

export function captureSettings(controls) {
    const settings = {};
    for (const field of controls) {
        if (field.type !== 'file' && !field.readOnly && field.id) {
            settings[field.id] = field.type === 'checkbox' ? field.checked : field.value;
        }
    }
    return settings;
}

export function restoreSettings(controls, settings) {
    for (const field of controls) {
        if (!Object.hasOwn(settings, field.id) || field.type === 'file' || field.readOnly) continue;
        const value = settings[field.id];
        if (field.type === 'checkbox') {
            if (typeof value !== 'boolean' || field.checked === value) continue;
            field.checked = value;
        } else {
            if (typeof value !== 'string' || field.value === value) continue;
            if (field.options && ![...field.options].some(option => option.value === value)) continue;
            field.value = value;
        }
        // Use the normal validators, hidden checkbox fields and technology sections.
        for (const type of ['input', 'change']) field.dispatchEvent(new Event(type, {bubbles: true}));
    }
}

export function wizardProperties(elements) {
    return elements.map(element => {
        const {loadProfile, ...properties} = element.getProperties();
        return properties;
    });
}

// The edit/retry revision covers both allInputData.json (including all boundaries)
// and circuit.dss. Only the original saved layout is eligible. A new preview
// may reuse the same island names for entirely different equipment.
export function overrideDraft(initial, current, savedLayout, needsReview) {
    if (savedLayout) {
        return {
            islandEdits: JSON.stringify(initial) !== JSON.stringify(current) ? current : undefined,
            reviewOverrides: needsReview
        };
    }
    const active = Object.values(current).some(({reopt_inputs, ...costs}) =>
        Object.keys(reopt_inputs).length || Object.keys(costs).length);
    return {reviewOverrides: needsReview || active};
}

export function restoreOverrides(draft, revision, savedLayout, initial, apply) {
    const values = draft.islandEdits;
    if (!values || !revision || draft.revision !== revision || !savedLayout) return false;
    const names = Object.keys(initial);
    if (!names.length || names.length !== Object.keys(values).length ||
        names.some(name => !Object.hasOwn(values, name) || !values[name]?.reopt_inputs)) return false;
    const islands = data => Object.fromEntries(names.map(name => [name, {parameter_overrides: data[name]}]));
    try {
        // Use the normal override model's validators. Empty reopt_inputs can
        // represent an intentional deletion of a previously saved tank limit.
        apply(islands(values));
        return true;
    } catch {
        // A damaged session must not leave a partially reset override model.
        apply(islands(initial));
        return false;
    }
}

export function restoreWizard(wizard) {
    // A partial draft can have a missing parent or an obsolete type.
    // Validate it before replacing any of the current wizard rows.
    const model = window.circuitModel;
    const pending = new model.constructor();
    const elements = wizard.map(properties => new window.CircuitElement(properties));
    for (const element of elements) pending.addElement(element);
    document.getElementById('wizard').click();
    for (const station of model.getElements(element => element.getProperty('type') === 'substation')) {
        model.removeElement(station.fullName);
    }
    for (const element of elements) model.addElement(element);
}

export function restoreSelections(draft, onChecked) {
    const target = document.getElementById('critLoads');
    const observer = new MutationObserver(() => {
        if (!window.circuitVersion) return;
        observer.disconnect();
        if (draft.circuit !== window.circuitVersion) return onChecked?.(false);
        const selected = new Set(draft.selected);
        for (const box of target.querySelectorAll('input[type=checkbox]')) {
            box.checked = selected.has(box.closest('label').textContent);
        }
        window.outageLocationInputView.setValue(draft.lines);
        target.dispatchEvent(new Event('change', {bubbles: true}));
        onChecked?.(true);
    });
    observer.observe(target, {childList: true});
}

export function watchDraft(revision) {
    // A successful rename updates both the edit URL and its revision in place.
    const key = () => 'microgridup:draft:' + location.pathname;
    const initial = JSON.stringify(captureSettings(fields()));
    const initialOverrides = window.reoptParametersModel.getExportData();
    const savedLayout = () => {
        const old = document.getElementById('oldPartitionDiv');
        return !!(window.onEditFlow && revision && old && old.style.display !== 'none' && !window.previewedMicrogrids);
    };
    let submitted = false;
    let selectionChanged = false;
    document.getElementById('critLoads').addEventListener('change', () => { selectionChanged = true; });
    for (const id of ['outageLocationSelect', 'FAULTED_LINES']) {
        document.getElementById(id).addEventListener('input', () => { selectionChanged = true; });
    }
    const discard = () => {
        try { sessionStorage.removeItem(key()); } catch { /* Private storage may be disabled. */ }
    };
    const save = () => {
        if (submitted) return;
        // A typed override normally commits on blur. Reload can precede it.
        const active = document.activeElement;
        if (active?.matches('#reoptParametersMVC input:not([type=checkbox]), #reoptParametersMVC textarea')) {
            active.dispatchEvent(new Event('change', {bubbles: true}));
        }
        const needsReview = !!document.querySelector('#partitionOverrideReview, #tank-fields .caution, #reoptParametersMVC .caution');
        const overrides = overrideDraft(initialOverrides, window.reoptParametersModel.getExportData(), savedLayout(), needsReview);
        const settings = captureSettings(fields());
        // Upload locks the name in New. It will be editable again after reload.
        if (!window.onEditFlow) settings.MODEL_DIR = document.getElementById('MODEL_DIR').value;
        const wizard = !window.onEditFlow && document.getElementById('wizard').checked
            ? wizardProperties(window.circuitModel.getElements()) : null;
        if (!wizard && !selectionChanged && !overrides.islandEdits && !overrides.reviewOverrides && JSON.stringify(settings) === initial) {
            discard();
            return;
        }
        const selected = [...document.querySelectorAll('#criticalLoadsSelect input:checked')].map(box => box.closest('label').textContent);
        const current = document.getElementById('modelInfoForm').dataset.editRevision ?? revision;
        const draft = {percentFields: true, revision: current, settings, wizard, selected, ...overrides,
            circuit: window.circuitVersion, lines: document.getElementById('FAULTED_LINES').value};
        try { sessionStorage.setItem(key(), JSON.stringify(draft)); } catch { discard(); }
    };
    // pagehide runs synchronously on a normal refresh, including before a text
    // field has lost focus. Ordinary navigation to New should still start fresh.
    window.addEventListener('pagehide', save);
    window.addEventListener('pageshow', event => { if (event.persisted) submitted = false; });
    let draft;
    try {
        if (performance.getEntriesByType('navigation')[0]?.type === 'reload') {
            draft = JSON.parse(sessionStorage.getItem(key()));
        }
    } catch { /* Storage unavailable or a stale draft. */ }
    discard();
    const sameRevision = draft?.settings && draft.percentFields && draft.revision === revision;
    const note = document.createElement('p');
    note.setAttribute('role', 'status');
    if (sameRevision) {
        restoreSettings(fields(), draft.settings);
        if (!window.onEditFlow && Array.isArray(draft.wizard)) {
            restoreWizard(draft.wizard);
        }
        // Restore meter selections only for the same circuit, once the server
        // has confirmed its version. Never restore a stale 'submitted' flag.
        if (draft.circuit && Array.isArray(draft.selected) && typeof draft.lines === 'string') {
            restoreSelections(draft);
        }
        note.textContent = 'Restored unsaved settings from this tab. Reselect new files and check the circuit and partitions before running.';
    }
    const restored = sameRevision && restoreOverrides(draft, revision, savedLayout(), initialOverrides, window.createReoptParametersMVC);
    if (restored) {
        document.dispatchEvent(new Event('partitionschanged'));
        note.append(' Restored per-microgrid overrides for the saved layout.');
    }
    if (draft?.reviewOverrides || (draft?.islandEdits && !restored)) {
        note.classList.add('summary-warning');
        note.append(' Some per-microgrid overrides could not be restored. Check the layout and re-enter missing overrides and tank limits before running.');
    }
    if (note.textContent) document.getElementById('introInfo').prepend(note);
    return () => {
        submitted = true;
        discard();
    };
}
