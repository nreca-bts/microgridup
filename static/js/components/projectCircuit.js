import { CircuitElement, CircuitModel, CircuitController, CircuitTableView, CircuitUserControlsView, CsvLoadParser, OutageLocationInputView, starterEquipment, meterSummary } from './circuitBuilder/circuitBuilder.js';

export function initializeCircuit(in_data, forgetSubmittedCircuit) {
    window.CircuitElement = CircuitElement;
    const circuitModel = new CircuitModel();
    window.circuitModel = circuitModel;
    const circuitController = new CircuitController(circuitModel);
    const outageLocationInputView = new OutageLocationInputView();
    window.outageLocationInputView = outageLocationInputView;
    const view = new CircuitTableView(circuitController);
    circuitModel.addObserver(view);
    const csvLoadParser = new CsvLoadParser();
    const controls = new CircuitUserControlsView(circuitController, csvLoadParser);
    csvLoadParser.addObserver(controls);
    circuitModel.addObserver(controls);
    // - The modal div elements must be appended to the DOM before elements are added to the model in order for the modals to update properly
    document.getElementById('outageLocationInputInsert').append(outageLocationInputView.modal.divElement);
    document.getElementById('circuitCreator').append(view.modal.divElement);
    document.getElementById('circuitCreator').append(controls.modal.divElement);
    // - A change to the circuit builder after "Submit circuit" leaves the submitted circuit out of date, so the page forgets it and asks for the
    //   circuit to be submitted again. The observer watches every element of the builder, the way the CircuitTableView does
    class SubmittedCircuitObserver {
        handleNewElement(element, refresh = true) {
            circuitModel.addObserver(this, element.fullName);
            if (refresh) forgetSubmittedCircuit();
        }
        handleRemovedElement(element) {
            circuitModel.removeObserver(this, element.fullName);
            forgetSubmittedCircuit();
        }
        handleChangedProperty(element, property, oldPropertyVal, namespace) {
            forgetSubmittedCircuit();
        }
    }
    circuitModel.addObserver(new SubmittedCircuitObserver());
    // - "Submit circuit" places the circuit at the latitude and longitude, so a change to either one also leaves the submitted circuit out of date
    document.getElementById('circuitCreator').addEventListener('change', function(event) {
        if (['latitude', 'longitude'].includes(event.target.getAttribute('name'))) {
            forgetSubmittedCircuit();
        }
    });
    // - Other scripts on this page reach the parser through window, e.g. to list the load names after a load CSV is parsed
    window.csvLoadParser = csvLoadParser;
    const csvLoadParserInsert = document.getElementById('csvLoadParserInsert');
    if (csvLoadParserInsert !== null) {
        csvLoadParserInsert.replaceWith(csvLoadParser.modal.divElement);
    }

    // Keep meter IDs as text, including leading zeros, when replacing a CSV.
    let selected = in_data.ADDITIONAL_LOADSHAPE_METER;
    csvLoadParser.addObserver({
        handleParsedCsv() {
            const loads = csvLoadParser.getLoads();
            const select = document.getElementById('additionalLoadshapeMeterSelect');
            if (select.options.length > 1) selected = select.value;
            select.options.length = 1;
            if (!loads) return;
            if (refreshWizardLoads(circuitModel.getElements())) forgetSubmittedCircuit();
            for (const load of loads) {
                const name = load.getProperty('name');
                select.add(new Option(name, name, false, name === selected));
            }
        }
    });
}

// The wizard writes each meter's peak kW to OpenDSS. Replacing a CSV
// must update the read-only fields and the data sent by Submit circuit.
function refreshWizardLoads(elements) {
    const loads = window.csvLoadParser.getLoads();
    if (!elements.length || !loads) return false;
    // An edit can display annual energy from the saved CSV. Only a new upload
    // should change the existing circuit's peak ratings.
    const replacing = document.querySelector('[name=LOAD_CSV]')?.files.length;
    const meters = new Map(loads.map(load => [load.fullName.toLowerCase(), load]));
    let changed = false;
    for (const element of elements) {
        if (element.getProperty('type') !== 'load') continue;
        const meter = meters.get(element.fullName.toLowerCase());
        if (!meter) continue;
        if (replacing && Number(element.getProperty('kw')) !== meter.getProperty('kw')) {
            element.setProperty('kw', meter.getProperty('kw'));
            changed = true;
        }
        element.setProperty('loadProfile', meter.getProperty('loadProfile'));
    }
    // Preserve unsaved edits and validation messages on other circuit elements.
    for (const field of document.querySelectorAll('#circuitTableView [data-meter]')) {
        const meter = meters.get(field.dataset.meter.toLowerCase());
        if (field.dataset.property === 'loadProfile') {
            field.textContent = meter ? meterSummary(meter.getProperty('loadProfile')) : 'Missing from CSV';
        } else if (meter && replacing) {
            field.value = meter.getProperty('kw');
        }
    }
    return changed;
}

function defaultCircuit() {
    return [
        {name: 'substation_1', type: 'substation', basekv: 2.4},
        {name: 'feeder_1', type: 'feeder', parent: 'element.substation_1'},
        ...Object.entries(starterEquipment).map(([type, ratings]) => ({
            name: type + '_1', type, parent: 'element.feeder_1', ...ratings
        }))
    ].map(properties => new CircuitElement({namespace: 'element', ...properties}));
}

export function chooseCircuitSource(forgetSubmittedCircuit) {
    // Keep the draft in this page only. An upload must never submit wizard elements.
    let wizardDraft;
    const sections = document.querySelectorAll('div.desc');
    for (const section of sections) section.style.display = 'none';
    for (const input of document.querySelectorAll('input[name="circuit"]')) {
        input.checked = false;
        input.addEventListener('change', () => {
            for (const section of sections) {
                section.style.display = section.id === 'circuit' + input.value ? 'block' : 'none';
            }
            // Switching the source invalidates the last submission and its preview.
            forgetSubmittedCircuit();
            if (input.value === 'Creator') {
                if (wizardDraft) refreshWizardLoads(wizardDraft);
                for (const element of wizardDraft ?? defaultCircuit()) window.circuitModel.addElement(element);
                wizardDraft = undefined;
            } else {
                const elements = window.circuitModel.getElements();
                if (elements.length) wizardDraft = elements;
                for (const element of elements) {
                    if (element.getProperty('type') === 'substation') window.circuitModel.removeElement(element.fullName);
                }
            }
        });
    }
}

export function loadSavedCircuit(in_data) {
    if (Array.isArray(in_data.jsCircuitModel) && in_data.jsCircuitModel.length) {
        // Wizard circuit: pre-select the wizard radio and load the saved elements into
        // circuitModel. By the time DOMContentLoaded fires, the module script that
        // creates window.circuitModel has already run, so it's safe to use here.
        document.getElementById('wizard').checked = true;
        document.getElementById('circuitCreator').style.display = 'block';
        for (const props of in_data.jsCircuitModel) {
            window.circuitModel.addElement(new CircuitElement(props));
        }
    } else {
        // Uploaded circuit: existing behavior unchanged.
        document.getElementById('circuitUpload').style.display = 'block';
        document.getElementById('upload').checked = true;
        document.getElementById('wizard').disabled = true;
    }
    // - The project's saved circuit is the submitted circuit. This comes after the saved elements are loaded into the circuit builder,
    //   because every change to the builder makes the page forget the submitted circuit
    document.getElementById('MODEL_DIR').readOnly = true;
    window.filename = document.getElementById('circuitPostCreation').value;
}

/** Show the lines of importWarning.txt that an upload returned, one item for each, or hide the box when there are none. A line in which the
 *  import says that it placed buses starts with a label that calls those places estimates, since the file gave no coordinates for them */
export function showImportNotes(notes) {
    const list = document.getElementById('importNotesList');
    list.replaceChildren();
    for (const note of notes) {
        const item = document.createElement('li');
        if (note.estimate) {
            item.classList.add('importNoteEstimate');
            const label = document.createElement('strong');
            label.textContent = 'Estimated bus places. ';
            item.appendChild(label);
        }
        item.appendChild(document.createTextNode(note.text));
        list.appendChild(item);
    }
    document.getElementById('importNotes').classList.toggle('importNotesHidden', notes.length === 0);
}
