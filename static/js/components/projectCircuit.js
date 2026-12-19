import { CircuitElement, CircuitModel, CircuitController, CircuitTableView, CircuitUserControlsView, CsvLoadParser, OutageLocationInputView } from './circuitBuilder/circuitBuilder.js';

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
        handleNewElement(element) {
            circuitModel.addObserver(this, element.fullName);
            forgetSubmittedCircuit();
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
    csvLoadParser.addObserver({
        handleParsedCsv() {
            const loads = csvLoadParser.getLoads();
            if (!loads) return;
            const select = document.getElementById('additionalLoadshapeMeterSelect');
            const selected = select.value || in_data.ADDITIONAL_LOADSHAPE_METER;
            select.options.length = 1;
            for (const load of loads) {
                const name = load.getProperty('name');
                select.add(new Option(name, name, false, name === selected));
            }
        }
    });
}

function defaultCircuit() {
    return [
        {name: 'substation_1', type: 'substation', basekv: 2.4},
        {name: 'feeder_1', type: 'feeder', parent: 'element.substation_1'},
        {name: 'solar_1', type: 'solar', parent: 'element.feeder_1', kw: 440},
        {name: 'wind_1', type: 'wind', parent: 'element.feeder_1', kw: 200},
        {name: 'fossil_1', type: 'fossil', parent: 'element.feeder_1', kw: 265},
        {name: 'battery_1', type: 'battery', parent: 'element.feeder_1', kwh: 307, kw: 79}
    ].map(properties => new CircuitElement({namespace: 'element', ...properties}));
}

export function chooseCircuitSource(forgetSubmittedCircuit) {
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
                for (const element of defaultCircuit()) window.circuitModel.addElement(element);
            } else {
                const stations = window.circuitModel.getElements(element => element.getProperty('type') === 'substation');
                for (const station of stations) window.circuitModel.removeElement(station.fullName);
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
