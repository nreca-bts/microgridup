// Only an explicit Save draft stores files. Keep the draft off the server,
// separate from session recovery, and never replay an upload or a run.
import {captureSettings, fields, restoreSelections, restoreSettings, restoreWizard, wizardProperties} from './projectDraft.js';
import {PartitionOverrides} from './partitionOverrides.js';

const byId = id => document.getElementById(id);
const fileIds = ['LOAD_CSV', 'BASE_DSS_NAME', 'ADDITIONAL_LOADSHAPE', 'HISTORICAL_OUTAGES'];

// Read and compare the current revision in the same write transaction.
// Two tabs must not be able to replace or delete one another's newer work.
function storedDraft(change) {
    return new Promise((resolve, reject) => {
        const open = indexedDB.open('microgridup-drafts', 1);
        open.onupgradeneeded = () => open.result.createObjectStore('studies');
        open.onblocked = () => {
            // A delayed open must not perform a write after reporting failure.
            open.onsuccess = () => open.result.close();
            reject(Error('Storage blocked'));
        };
        open.onerror = () => reject(open.error);
        open.onsuccess = () => {
            const db = open.result;
            const tx = db.transaction('studies', change ? 'readwrite' : 'readonly');
            db.close();
            const store = tx.objectStore('studies');
            const read = store.get('new');
            let draft;
            read.onsuccess = () => {
                draft = read.result;
                if (!change || draft?.revision !== change.expected) return;
                draft = change.next;
                if (draft) store.put(draft, 'new');
                else store.delete('new');
            };
            tx.onabort = () => reject(tx.error);
            tx.oncomplete = () => resolve(draft);
        };
    });
}

function captureLayout() {
    if (!window.circuitVersion) return null;
    const layout = {
        circuit: window.circuitVersion,
        selected: [...document.querySelectorAll('#criticalLoadsSelect input:checked')].map(box => box.dataset.loadId),
        lines: byId('FAULTED_LINES').value,
        method: byId('partitionMethod').value,
        count: byId('partitionCount').value,
        quantity: byId('mgQuantity').value
    };
    const groups = byId('manualPartitioningContainer');
    if (groups.offsetParent && groups.dataset.quantity === layout.quantity) {
        layout.names = captureSettings(groups.querySelectorAll('input[id]'));
        layout.assignments = {...window.loadAssignmentState};
    }
    return layout;
}

function restoreLayout(layout) {
    // Only after a user resubmits the identical circuit can we restore critical
    // loads, check available counts and populate the manual assignment editor.
    const method = byId('partitionMethod');
    window.savedMicrogridCount = layout.count || null;
    method.value = layout.method;
    method.dispatchEvent(new Event('change', {bubbles: true}));
    byId('mgQuantity').value = layout.quantity;
    if (!layout.assignments) return;
    const groups = byId('manualPartitioningContainer');
    document.addEventListener('partitionschanged', () => {
        if (layout.circuit !== window.circuitVersion || method.value !== layout.method ||
            !groups.offsetParent || groups.dataset.quantity !== layout.quantity) return;
        restoreSettings(groups.querySelectorAll('input[id]'), layout.names);
        for (const box of groups.querySelectorAll('input[data-load-id]')) {
            if (layout.assignments[box.dataset.loadId] === box.dataset.mgId) box.click();
        }
    }, {once: true});
    byId('makeManuallyPartitioningContainerButton').click();
}

async function captureDraft(overrides, waiting) {
    const held = new PartitionOverrides();
    if (window.previewedMicrogrids) {
        held.hold(window.circuitVersion, window.previewedMicrogrids, window.reoptParametersModel.getExportData());
    }
    const estimator = byId('building-estimator');
    const draft = {
        revision: crypto.getRandomValues(new Uint32Array(4)).join('-'),
        saved: Date.now(),
        settings: {...captureSettings(fields()), MODEL_DIR: byId('MODEL_DIR').value},
        source: document.querySelector('input[name=circuit]:checked')?.id,
        wizard: byId('wizard').checked ? wizardProperties(window.circuitModel.getElements()) : null,
        meter: byId('additionalLoadshapeMeterSelect').value,
        // Applied assumptions belong to the attached CSV. Keep unfinished
        // rows separate so restoring a draft never silently regenerates data.
        appliedEstimates: byId('BUILDING_ESTIMATES')?.value,
        pendingEstimates: estimator?.captureDraft?.() ?? estimator?.pendingEstimates,
        layout: captureLayout() ?? waiting,
        pending: [...overrides.pending, ...held.pending],
        files: {}
    };
    // A File selected from disk may change or disappear after this page closes.
    // Snapshot the bytes before starting the transaction, so a failed read
    // cannot replace the previous draft with an unusable file reference.
    const files = fileIds.map(id => [id, byId(id).files[0]]);
    for (const [id, file] of files) {
        if (!file || (id === 'BASE_DSS_NAME' && draft.source !== 'upload')) continue;
        draft.files[id] = new File([await file.arrayBuffer()], file.name, {type: file.type, lastModified: file.lastModified});
    }
    return draft;
}

function restoreFiles(files, meter) {
    for (const id of fileIds) {
        if (!files[id]) continue;
        const transfer = new DataTransfer();
        transfer.items.add(files[id]);
        const input = byId(id);
        input.files = transfer.files;
        if (id === 'LOAD_CSV' && meter) {
            const file = input.files[0];
            const select = byId('additionalLoadshapeMeterSelect');
            const observer = new MutationObserver(() => {
                if (select.options.length === 1 && file === input.files[0]) return;
                observer.disconnect();
                if (file === input.files[0]) restoreSettings([select], {[select.id]: meter});
            });
            observer.observe(select, {childList: true});
        }
        input.dispatchEvent(new Event('change', {bubbles: true}));
    }
}

export async function initializeLocalDraft(overrides, finishDraft) {
    const save = byId('save-draft');
    const resume = byId('resume-draft');
    const remove = byId('delete-draft');
    const status = byId('draft-status');
    const requested = history.state?.resumeDraft;
    const actions = document.querySelector('.project-actions');
    const main = document.querySelector('main');
    let current;
    let waiting;
    const label = () => (current.settings?.MODEL_DIR || 'Untitled') + ' · ' + new Date(current.saved).toLocaleString();
    function display(draft) {
        current = draft;
        resume.hidden = remove.hidden = !current;
        status.textContent = current ? 'Saved draft · ' + label() : '';
    }
    function busy(active) {
        save.disabled = resume.disabled = remove.disabled = active;
    }
    try {
        if (requested) {
            history.replaceState({...history.state, resumeDraft: null}, '');
            actions.inert = main.inert = true;
        }
        display(await storedDraft());
        if (requested && current?.revision === requested) {
            restoreSettings(fields(), current.settings);
            if (current.wizard) restoreWizard(current.wizard);
            else if (current.source === 'upload') byId('upload').click();
            restoreFiles(current.files, current.meter);
            // File changes clear stale assumptions, so restore these last.
            const applied = byId('BUILDING_ESTIMATES');
            if (current.files.LOAD_CSV && current.appliedEstimates && applied) {
                applied.value = current.appliedEstimates;
                applied.dispatchEvent(new Event('change'));
            }
            if (current.pendingEstimates && byId('building-estimator')) {
                byId('building-estimator').pendingEstimates = current.pendingEstimates;
            }
            overrides.pending = current.pending;
            overrides.showReview();
            status.textContent = 'Draft restored. Check the files and submit or upload the circuit before previewing.';
            const layout = current.layout;
            waiting = layout;
            if (layout) restoreSelections(layout, match => {
                waiting = null;
                if (match) {
                    restoreLayout(layout);
                    status.textContent = 'Circuit matched. Review critical loads and preview the layout again.';
                } else {
                    status.textContent = 'Circuit changed. Reselect critical loads, outage lines and partitions.';
                }
            });
        } else if (requested) {
            status.textContent = 'The draft changed in another tab. Check it before resuming.';
        }
    } catch {
        status.textContent = current ? 'Could not restore all inputs. Check the saved files and settings.' : 'Draft storage unavailable in this browser.';
        if (!current) return;
    } finally {
        if (requested) actions.inert = main.inert = false;
    }
    busy(false);
    resume.addEventListener('click', async () => {
        busy(true);
        try {
            const latest = await storedDraft();
            if (latest?.revision !== current.revision) {
                display(latest);
                status.textContent += ' Draft changed in another tab. Review before resuming.';
                return;
            }
        } catch {
            status.textContent = 'Could not read the draft. Check browser storage.';
            return;
        } finally {
            busy(false);
        }
        if (!confirm('Replace this form with the saved draft “' + label() + '”? Unsaved changes will be lost.')) return;
        // Start in a clean editor so a late response from the previous form
        // cannot assign a circuit or preview to this draft.
        history.replaceState({...history.state, resumeDraft: current.revision}, '');
        finishDraft();
        location.reload();
    });
    // Save is reachable from every step. Show its result without losing the scroll position.
    let noticeTimer;
    function showSaveStatus() {
        clearTimeout(noticeTimer);
        status.classList.remove('notice');
        if (status.getBoundingClientRect().top < actions.getBoundingClientRect().bottom) {
            status.classList.add('notice');
            noticeTimer = setTimeout(() => status.classList.remove('notice'), 4000);
        }
    }
    async function update(deleting) {
        if (!deleting && document.querySelector('#circuitTableView .caution, #tank-fields .caution, #reoptParametersMVC .caution')) {
            status.textContent = 'Correct the highlighted circuit or microgrid settings before saving the draft.';
            showSaveStatus();
            return;
        }
        if (current && !confirm((deleting ? 'Delete' : 'Replace') + ' the saved draft “' + label() + '” and its local file copies?')) return;
        busy(true);
        try {
            const next = deleting ? undefined : await captureDraft(overrides, waiting);
            const draft = await storedDraft({expected: current?.revision, next});
            display(draft);
            if (draft?.revision !== next?.revision) status.textContent += ' Draft changed in another tab. Review before trying again.';
            else if (deleting) status.textContent = 'Draft deleted. The current form is unchanged.';
        } catch (error) {
            status.textContent = error?.name === 'QuotaExceededError'
                ? 'Draft not saved. Free some browser storage and try again.'
                : 'Could not update the draft. Check file access and browser storage.';
        } finally {
            busy(false);
            if (!deleting) showSaveStatus();
        }
    }
    save.addEventListener('click', () => update(false));
    remove.addEventListener('click', () => update(true));
}
