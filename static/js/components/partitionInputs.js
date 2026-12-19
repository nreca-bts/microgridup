import { showProblem } from './projectForm.js';
import { getTickedCriticalLoads, manualCoverage } from './partitionChecks.js';
export { getTickedCriticalLoads };

// - The methods whose microgrids come from a count of microgrids that the circuit offers, and the methods to which the user assigns loads
export const METHODS_WITH_COUNTS = ['branch', 'bottomUp', 'criticalLoads'];
export const METHODS_THAT_ASSIGN_LOADS = ['loadGrouping', 'manual'];

/** Join items with commas and an "and" before the last one. Past the limit, the first items are followed by "and N more".
 *
 *  @param {Array<string|number>} items - the items to join
 *  @param {number} [limit=8] - how many items are named at most
 *  @returns {string} e.g. "4 and 5", or "1, 2, 3, 4, 5, 6, 7, 8 and 2 more" */
function listWithAnd(items, limit = 8) {
    if (items.length > limit) {
        return `${items.slice(0, limit).join(', ')} and ${items.length - limit} more`;
    }
    return items.length > 1 ? `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}` : items.join('');
}

/** Return the sentences that say which counts Bottom-Up gives but doesn't offer, and which critical loads each would leave in no microgrid.
 *  Counts that leave the same critical loads out share a sentence.
 *
 *  @param {Array<{count: number, criticalLoads: Array<string>}>} missing - the "missing" list of /getPartitionCounts
 *  @returns {string} e.g. 'The counts 4 and 5 are not offered, because the critical load "670a_residential2" would be in no microgrid.', or ''
 *      when every count is offered */
export function describeMissingCounts(missing) {
    const countsByLoads = new Map();
    for (const {count, criticalLoads} of missing) {
        const key = JSON.stringify(criticalLoads);
        countsByLoads.set(key, [...(countsByLoads.get(key) ?? []), count]);
    }
    const sentences = [];
    for (const [key, counts] of countsByLoads) {
        const criticalLoads = JSON.parse(key);
        const subject = counts.length === 1 ? `The count ${counts[0]} is` : `The counts ${listWithAnd(counts)} are`;
        const loads = `${criticalLoads.length === 1 ? 'the critical load' : 'the critical loads'} ${listWithAnd(criticalLoads.map(load => `"${load}"`))}`;
        sentences.push(`${subject} not offered, because ${loads} would be in no microgrid.`);
    }
    return sentences.join(' ');
}

// - The most errors that the line under the dropdown quotes. The counts of further errors are only named, so that a circuit whose previews stop
//   in many different ways, such as IEEE 8500 with a generation bus without valid coordinates in each count, doesn't fill the page
const DROPPED_COUNT_ERRORS_SHOWN = 3;

/** Return the sentences that say which counts the method makes but doesn't offer, because their preview would stop with an error, and quote
 *  that error. Counts with the same error share a sentence. Past DROPPED_COUNT_ERRORS_SHOWN errors, the other counts are named in one sentence.
 *
 *  @param {Array<{count: number, error: string}>} dropped - the "dropped" list of /getPartitionCounts
 *  @returns {string} e.g. 'The count 1 is not offered, because its preview stops with this error. The microgrids can't be run as defined ...',
 *      or '' when no count is dropped */
export function describeDroppedCounts(dropped) {
    const countsByError = new Map();
    for (const {count, error} of dropped) {
        countsByError.set(error, [...(countsByError.get(error) ?? []), count]);
    }
    const sentences = [];
    const otherCounts = [];
    for (const [error, counts] of countsByError) {
        if (sentences.length === DROPPED_COUNT_ERRORS_SHOWN) {
            otherCounts.push(...counts);
            continue;
        }
        const subject = counts.length === 1 ? `The count ${counts[0]} is not offered, because its preview stops` : `The counts ${listWithAnd(counts)} are not offered, because their previews stop`;
        sentences.push(`${subject} with this error. ${error}`);
    }
    if (otherCounts.length > 0) {
        const subject = otherCounts.length === 1 ? `The count ${otherCounts[0]} is` : `The counts ${listWithAnd(otherCounts.sort((a, b) => a - b))} are`;
        sentences.push(`${subject} not offered either, because their previews stop with other errors.`);
    }
    return sentences.join(' ');
}

/** Return the list of warnings that goes under a partition map, or null when there are no warnings. The map of a new preview and the map of the
 *  saved partition of an edited project both get their list here, so the two look the same.
 *
 *  @param {Array<string>} warnings - the warnings that /previewPartitions or /previewOldPartitions returned, possibly undefined or empty
 *  @returns {HTMLDivElement|null} a div of the class "partitionWarnings" with a heading and one item per warning, or null */
export function createPartitionWarnings(warnings) {
    if (!warnings || warnings.length === 0) {
        return null;
    }
    const warningsDiv = document.createElement('div');
    warningsDiv.classList.add('partitionWarnings');
    const warningsHeading = document.createElement('strong');
    warningsHeading.textContent = 'Warnings';
    warningsDiv.appendChild(warningsHeading);
    const warningsList = document.createElement('ul');
    for (const warning of warnings) {
        const item = document.createElement('li');
        item.textContent = warning;
        warningsList.appendChild(item);
    }
    warningsDiv.appendChild(warningsList);
    return warningsDiv;
}

/** Re-derive checked/disabled state of every load-assignment checkbox, across every microgrid's
 *  multi-select widget, from window.loadAssignmentState (the canonical source of truth). A load
 *  assigned to one microgrid is shown checked there and disabled/grayed-out everywhere else,
 *  which is what enforces "a load belongs to at most one microgrid." */
function refreshLoadAssignmentDisabledStates() {
    document.querySelectorAll('#loadAssignmentContainer .multiSelectDropdown').forEach(dropdown => {
        const ownerMgId = dropdown.dataset.mgId;
        let selectedCount = 0;
        dropdown.querySelectorAll('input[type="checkbox"]').forEach(checkbox => {
            const loadId = checkbox.dataset.loadId;
            const assignedTo = window.loadAssignmentState[loadId];
            const isAssignedElsewhere = assignedTo !== null && assignedTo !== ownerMgId;
            checkbox.checked = (assignedTo === ownerMgId);
            checkbox.disabled = isAssignedElsewhere;
            checkbox.closest('label').classList.toggle('multiSelectOption--disabled', isAssignedElsewhere);
            if (checkbox.checked) {
                selectedCount++;
            }
        });
        const toggle = dropdown.querySelector('.multiSelectToggle');
        toggle.textContent = `${ownerMgId} (${selectedCount} selected) ▾`;
    });
}

function setAssignmentPanel(dropdown, open) {
    dropdown.querySelector('.multiSelectPanel').hidden = !open;
    dropdown.querySelector('.multiSelectToggle').setAttribute('aria-expanded', String(open));
}

/** Keep each assignment list open for multiple selections. Escape or clicking outside closes it. */
function createLoadMultiSelectDropdown(mgId, loads) {
    const dropdown = document.createElement('div');
    dropdown.classList.add('multiSelectDropdown');
    dropdown.dataset.mgId = mgId;

    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.classList.add('multiSelectToggle');
    toggle.setAttribute('aria-controls', mgId + '-assignments');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.textContent = `${mgId} (0 selected) ▾`;
    toggle.addEventListener('click', function(event) {
        event.stopPropagation(); // Prevent the document click-away handler from immediately closing the panel we're opening.
        const opening = panel.hidden;
        document.querySelectorAll('#loadAssignmentContainer .multiSelectDropdown').forEach(other => {
            setAssignmentPanel(other, other === dropdown && opening);
        });
    });
    dropdown.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !panel.hidden) {
            setAssignmentPanel(dropdown, false);
            toggle.focus();
        }
    });
    dropdown.appendChild(toggle);

    const panel = document.createElement('div');
    panel.classList.add('multiSelectPanel');
    panel.id = mgId + '-assignments';
    panel.hidden = true;
    for (let i = 0; i < loads.length; i++) {
        const label = document.createElement('label');
        label.classList.add('multiSelectOption');
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.dataset.loadId = loads[i];
        checkbox.dataset.mgId = mgId;
        checkbox.addEventListener('change', function() {
            window.loadAssignmentState[this.dataset.loadId] = this.checked ? mgId : null;
            refreshLoadAssignmentDisabledStates();
        });
        label.appendChild(checkbox);
        label.appendChild(document.createTextNode(loads[i]));
        panel.appendChild(label);
    }
    dropdown.appendChild(panel);

    // Attach the click-away-to-close handler exactly once for the page's lifetime; it re-queries
    // the live set of widgets each time it fires, so it works regardless of how many times the
    // widgets are rebuilt (e.g. the user changes the microgrid quantity and clicks "Go" again).
    if (!window.multiSelectOutsideClickAttached) {
        document.addEventListener('click', function(event) {
            document.querySelectorAll('#loadAssignmentContainer .multiSelectDropdown').forEach(otherDropdown => {
                if (!otherDropdown.contains(event.target)) {
                    setAssignmentPanel(otherDropdown, false);
                }
            });
        });
        window.multiSelectOutsideClickAttached = true;
    }

    return dropdown;
}

function makeMgNameInput(idx) {
    const mgNameLabel = document.createElement('label');
    mgNameLabel.setAttribute('for', `mg${idx}Name`);
    mgNameLabel.innerHTML = `Mg${idx} Name `;
    const mgNameInput = document.createElement('input');
    mgNameInput.id = `mg${idx}Name`;
    mgNameInput.type = 'text';
    mgNameInput.placeholder = 'Optional';
    mgNameInput.dataset.mgId = `mg${idx}`;
    mgNameInput.addEventListener('input', function() { // Real time input filtering.
        let value = mgNameInput.value;
        value = value.toLowerCase(); // Convert to lowercase.
        value = value.replace(/[^a-z0-9-]/g, ''); // Remove any character that is not alphanumeric or dash.
        value = value.replace(/\s/g, ''); // Remove spaces.
        mgNameInput.value = value;
    });
    document.getElementById('partitioningTextInput').append(mgNameLabel, mgNameInput);
}

function makeGenObsExistingInput(idx) {
    const partitioningTextInputContainer = document.getElementById('partitioningTextInput');
    const label = document.createElement('label');
    label.setAttribute('for', `mg${idx}GenObsExisting`);
    label.className = 'tooltip';
    label.innerHTML = ` Mg${idx} Existing Generation Objects <span class="classic">Input names of existing generation objects separated by commas.</span>`;
    const input = document.createElement('input');
    input.id = `mg${idx}GenObsExisting`;
    input.type = 'text';
    input.dataset.mgId = `mg${idx}`;
    partitioningTextInputContainer.append(label, input);
}

function makeBusAndSwitchInputs(idx) {
    const partitioningTextInputContainer = document.getElementById('partitioningTextInput');
    const genBusLabel = document.createElement('label');
    genBusLabel.setAttribute('for', `mg${idx}GenBus`);
    genBusLabel.innerHTML = ` Mg${idx} Gen Bus `;
    const genBusInput = document.createElement('input');
    genBusInput.id = `mg${idx}GenBus`;
    genBusInput.type = 'text';
    genBusInput.placeholder = 'Optional';
    genBusInput.dataset.mgId = `mg${idx}`;
    const switchLabel = document.createElement('label');
    switchLabel.setAttribute('for', `mg${idx}Switch`);
    switchLabel.innerHTML = ` Mg${idx} Switch `;
    const switchInput = document.createElement('input');
    switchInput.id = `mg${idx}Switch`;
    switchInput.type = 'text';
    switchInput.placeholder = 'Optional';
    switchInput.dataset.mgId = `mg${idx}`;
    partitioningTextInputContainer.append(genBusLabel, genBusInput, switchLabel, switchInput);
}

function attachManualPartitioningEventHandler(hasCycle, forgetPreviewedMicrogrids) {
    // Manual partitioning dynamic dropdown creation.
    document.getElementById('makeManuallyPartitioningContainerButton').addEventListener('click', async function() {
        if (window.circuitIsSpecified === false) {
            showProblem('Submit the circuit in Step 1 first.', 'input[name=circuit]:checked, #wizard:not(:disabled)');
            return;
        }
        const selectedPartitioningMethod = document.getElementById('partitionMethod').value;
        if (selectedPartitioningMethod === 'loadGrouping') {
            // - A closed loop comes back as an error that names the bus where the loop closes
            const revision = window.circuitRevision;
            const cycleDetected = await hasCycle();
            if (window.circuitRevision !== revision || document.getElementById('partitionMethod').value !== selectedPartitioningMethod) return;
            if (cycleDetected) {
                showProblem(cycleDetected, '#partitionMethod');
                return;
            }
        }
        // Manual grouping GUI includes inputs for gen_bus and switch.
        const numMgs = Number(document.getElementById('mgQuantity').value);
        if (!Number.isInteger(numMgs) || numMgs < 1 || numMgs > window.loadsList.length) {
            showProblem(`Choose a whole number of microgrids between 1 and ${window.loadsList.length}. Each needs at least one load.`, '#mgQuantity');
            return;
        }
        // - Go starts the assignments anew, so a preview of the old ones goes
        forgetPreviewedMicrogrids();
        const usedUpload = window.circuitModel.getElements().length == 0;
        const manualPartitioningContainer = document.getElementById('manualPartitioningContainer');
        document.getElementById('partitioningTextInput')?.remove();
        const partitioningTextInputContainer = document.createElement('div');
        partitioningTextInputContainer.id = 'partitioningTextInput';
        manualPartitioningContainer.prepend(partitioningTextInputContainer);
        for (let idx = 0; idx < numMgs; idx++) {
            makeMgNameInput(idx);
            // Load Grouping finds existing generators, and the wizard supplies
            // the generator bus and switch automatically for either method.
            if (selectedPartitioningMethod === 'manual') makeGenObsExistingInput(idx);
            if (usedUpload) makeBusAndSwitchInputs(idx);
            partitioningTextInputContainer.append(document.createElement('br'));
        }
        // Build one multi-select widget per microgrid, each listing every load as a checkbox.
        // Rebuilding from scratch resets prior assignments, which mirrors the old per-load
        // dropdown behavior (it also reset to 'None' on every rebuild) and avoids dangling
        // references to microgrids that no longer exist if the user lowers the quantity.
        const loadAssignmentContainer = document.getElementById('loadAssignmentContainer');
        if (window.loadsList.length > 0) {
            loadAssignmentContainer.innerHTML = '';
            window.loadAssignmentState = Object.create(null);
            window.loadsList.forEach(loadName => { window.loadAssignmentState[loadName] = null; });
            for (let idx = 0; idx < numMgs; idx++) {
                loadAssignmentContainer.appendChild(createLoadMultiSelectDropdown(`mg${idx}`, window.loadsList));
            }
            refreshLoadAssignmentDisabledStates();
        }
        manualPartitioningContainer.style.display = 'block';
        manualPartitioningContainer.dataset.quantity = numMgs;
        const coverage = document.createElement('p');
        coverage.id = 'manualCoverage';
        coverage.setAttribute('role', 'status');
        partitioningTextInputContainer.append(coverage);
        updateManualCoverage();
        document.dispatchEvent(new Event('partitionschanged'));
    });
    document.getElementById('mgQuantity').addEventListener('keydown', function(e) {
        if (e.key === 'Enter') {
            e.preventDefault();
            document.getElementById('makeManuallyPartitioningContainerButton').click();
        }
    });
}

function attachPartitioningSelectEventHandler(refreshPartitionCounts, forgetPreviewedMicrogrids) {
    // Hide/show manual partitioning div.
    document.getElementById('partitionMethod').addEventListener('change', function() {
        // - A preview shows the microgrids of one method, so it is forgotten when the method changes
        forgetPreviewedMicrogrids();
        if (!this.value && !window.onEditFlow && window.circuitIsSpecified) this.value = 'criticalLoads';
        const method = this.value;
        const assignsLoads = METHODS_THAT_ASSIGN_LOADS.includes(method);
        const wizard = assignsLoads && window.circuitModel.getElements().length > 0;
        const description = method + 'Description' + (wizard ? 'UsedWizard' : '');
        for (const element of document.querySelectorAll('.partitionDescription')) {
            element.classList.toggle('active', element.id === description);
        }
        document.getElementById('manualPartitioningContainer').style.display = 'none';
        document.getElementById('partitionManuallyForm').style.display = assignsLoads ? 'block' : 'none';
        if (assignsLoads) document.getElementById('makeManuallyPartitioningContainerButton').style.display = 'inline-block';
        document.getElementById('partitionCountForm').classList.toggle('partitionCountHidden', !METHODS_WITH_COUNTS.includes(method));
        refreshPartitionCounts();
    });
}

export function updateManualCoverage() {
    const note = document.getElementById('manualCoverage');
    if (!note) return;
    const method = document.getElementById('partitionMethod').value;
    const {total, assigned, missing} = manualCoverage(getTickedCriticalLoads(), window.loadAssignmentState);
    const message = method === 'manual'
        ? `${assigned} of ${total} critical loads assigned.` + (missing.length ? ' Still needed: ' + listWithAnd(missing) + '.' : '')
        : 'Load Grouping also includes loads behind each switch.';
    note.textContent = message + (window.previewedMicrogrids ? '' : ' Preview to check boundaries and enable overrides.');
}

/** Collect what the user assigned and typed for Load Grouping or Manual, as the PARTITION_PARAMS that Preview and Run Project post, so that a
 *  run gets the inputs of the preview before it. Show an inline error and return null when they can't be sent, which is when Go wasn't pressed, the count
 *  changed after Go, no load is in a microgrid, a name is invalid or given twice, or a microgrid has no loads.
 *
 *  @returns {Object|null} the PARTITION_PARAMS, with "pairings", "gen_obs_existing", "gen_bus", "switch" and "mg_name" keyed by microgrid id,
 *      or null */
export function collectPartitionParams() {
    // Do not proceed if no partitions are created.
    const manualPartitioningContainer = document.getElementById('manualPartitioningContainer');
    if (!manualPartitioningContainer || manualPartitioningContainer.offsetParent === null) {
        showProblem('Please enter a number of microgrids and press Go.', '#mgQuantity');
        return null;
    }
    if (Number(document.getElementById('mgQuantity').value) !== Number(manualPartitioningContainer.dataset.quantity)) {
        showProblem('The microgrid count changed. Press Go to rebuild the groups, or restore the previous count.', '#mgQuantity');
        return null;
    }
    const PARTITION_PARAMS = {
        pairings: {},
        gen_obs_existing: {},
        gen_bus: {},
        switch: {},
        mg_name: {}
    };
    // Add all load->microgrid assignments to PARTITION_PARAMS.pairings object.
    // window.loadAssignmentState (loadName -> mgId|null) is the canonical source of truth;
    // refreshLoadAssignmentDisabledStates keeps each checkbox's checked state in sync with it.
    Object.entries(window.loadAssignmentState).forEach(([loadId, assignedMgId]) => {
        const selectedMicrogridId = assignedMgId === null ? 'None' : assignedMgId;
        PARTITION_PARAMS.pairings[selectedMicrogridId] = PARTITION_PARAMS.pairings[selectedMicrogridId] || [];
        PARTITION_PARAMS.pairings[selectedMicrogridId].push(loadId);
    });
    // Do not proceed if no loads are in microgrids.
    if (Object.keys(PARTITION_PARAMS.pairings).length === 1 && PARTITION_PARAMS.pairings.None) {
        showProblem('At least one load should be placed in a microgrid. Please return to step 3.', '.multiSelectToggle');
        return null;
    }
    if (document.getElementById('partitionMethod').value === 'manual') {
        const {missing} = manualCoverage(getTickedCriticalLoads(), window.loadAssignmentState);
        if (missing.length) {
            showProblem('Assign all critical loads. Still needed: ' + listWithAnd(missing) + '.', '.multiSelectToggle');
            return null;
        }
    }
    // Add all text inputs to PARTITION_PARAMS object.
    const mgNames = new Set();
    const partitioningTextInputInputs = document.querySelectorAll('#partitioningTextInput input');
    for (const input of partitioningTextInputInputs) {
        const id = input.id;
        const val = input.value.trim();
        const mgId = input.dataset.mgId;
        if (id.includes('Name')) {
            const name = val || mgId;
            if (!/^[a-z0-9-]+$/.test(name)) {
                showProblem(`Invalid microgrid name: ${name}. Please use only lowercase alphanumeric characters or dashes.`, input);
                return null;
            }
            if (mgNames.has(name)) {
                showProblem(`Duplicate microgrid name: ${name}. Please provide unique names.`, input);
                return null;
            }
            mgNames.add(name);
            PARTITION_PARAMS.mg_name[mgId] = val;
        } else if (id.includes('GenObsExisting')) {
            PARTITION_PARAMS.gen_obs_existing[mgId] = val;
        } else if (id.includes('GenBus')) {
            PARTITION_PARAMS.gen_bus[mgId] = val;
        } else if (id.includes('Switch')) {
            PARTITION_PARAMS.switch[mgId] = val;
        }
    }
    // Do not proceed if user specifies multiple microgrids in manual/loadgrouping partitioning but doesn't assign loads to each microgrid.
    // Find mg ids that are intended (from the mg_name inputs) but have no loads assigned
    const emptyMgs = Object.keys(PARTITION_PARAMS.mg_name)
    .filter(id => id !== 'None')
    .filter(id => {
        const loads = PARTITION_PARAMS.pairings[id];
        // Treat undefined, null, or empty array as empty
        return !(Array.isArray(loads) && loads.length > 0);
    })
    .map(id => PARTITION_PARAMS.mg_name[id] || id);
    // If any, block the preview or the run with a clear message
    if (emptyMgs.length) {
        showProblem(`The following microgrids have no loads assigned: ${emptyMgs.join(', ')}. Please assign loads or remove them before running.`, '.multiSelectToggle');
        return null;
    }
    return PARTITION_PARAMS;
}


// Step 3 is rebuilt when an edited circuit is removed. Use fresh listeners
// for its new controls while keeping network and preview state on the page.
export function initializePartitionControls(hasCycle, refreshCounts, clearPreview) {
    attachPartitioningSelectEventHandler(refreshCounts, clearPreview);
    attachManualPartitioningEventHandler(hasCycle, clearPreview);
}
