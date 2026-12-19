export { CircuitElement, CircuitModel, CircuitController, CircuitTableView, CircuitUserControlsView, CsvLoadParser, OutageLocationInputView };
import { Modal, getTrashCanSvg } from '../modal.js';
import { acceptCircuit, fetchProject, hasInvalidInput, showProblem, validProjectName, validateWizardLocation } from '../projectForm.js';

// Use the same initial ratings for the starter feeder and for equipment added by hand.
// These are existing assets in the model, independent of the choices for new construction.
export const starterEquipment = {
    solar: {kw: 10},
    wind: {kw: 5},
    fossil: {kw: 10},
    battery: {kw: 5, kwh: 20}
};

export function meterSummary(profile) {
    if (!profile?.length) return '';
    const energy = profile.reduce((sum, kw) => sum + kw, 0);
    return `${profile.length.toLocaleString('en-US')} h · ${energy.toLocaleString('en-US', {maximumFractionDigits: 1})} kWh`;
}

class CircuitElement {
    static defaultPowerFactor = 0.95;

    static fromSaved(props) {
        // Older projects did not record the wizard's fixed rating in the editor.
        if (props.type === 'load' && !('pf' in props) && !('kvar' in props)) {
            return new CircuitElement({...props, kvar: 660}, {legacyKvar: true});
        }
        // Run can reuse the saved circuit while the editor attaches hourly profiles.
        return new CircuitElement({...props});
    }

    static equivalentPower(kw, unit, value) {
        // OpenDSS uses a negative sign for a leading load in either unit.
        if (unit === 'pf') return kw * Math.sqrt(1 - value * value) / value;
        return kw && value ? Math.sign(value) * kw / Math.hypot(kw, value) : 1;
    }
    
    // - Namespaces used to match OpenDSS, but David wants a global uniqueness constraint, so now there's only one namespace
    //static namespaces = ['substation', 'feeder', 'load', 'generator', 'storage'];
    static namespaces = ['element'];
    static types = ['substation', 'feeder', 'load', 'solar', 'wind', 'fossil', 'battery'];
    #meta;
    #props;

    /**
     * - The "meta" namespace is for properties that aren't inherent to the CircuitElement itself
     * - The "props" namespace is for properties that are part of the CircuitElement
     * - TODO: add coordinates
     */
    constructor(props, meta=null) {
        if (typeof props !== 'object') {
            throw Error('The "props" argument must be typeof "object".');
        }
        if (!props.hasOwnProperty('name')) {
            throw Error('The "props" argument is missing required property "name".');
        }
        if (!props.hasOwnProperty('namespace')) {
            throw Error('The "props" argument is missing required property "namespace".');
        }
        if (!props.hasOwnProperty('type')) {
            throw Error('The "props" argument is missing required property "type".');
        }
        if (props.type === 'load' && !('pf' in props) && !('kvar' in props)) {
            props = {...props, pf: CircuitElement.defaultPowerFactor};
        }
        if (props.type === 'feeder') {
            // Match the length and OpenDSS normal rating in older wizard circuits.
            props = {lengthFt: 1333, normalAmps: 400, ...props};
        }
        for (const [key, val] of Object.entries(props)) {
            CircuitElement.validateProperty(key, val, 'props');
        }
        this.#props = props;
        if (meta !== null) {
            if (typeof meta !== 'object') {
                throw TypeError('The "meta" argument must be null or typeof "object".');
            }
            for (const [key, val] of Object.entries(meta)) {
                CircuitElement.validateProperty(key, val, 'meta');
            }
            this.#meta = meta;
        } else {
            this.#meta = {};
        }
    }

    getProperty(property, namespace='props') {
        if (typeof property !== 'string') {
            throw TypeError('The "property" argument must be typeof "string".');
        }
        if (!['meta', 'props'].includes(namespace)) {
            throw Error('The "namespace" argument must be one of "meta" or "props".');
        }
        if (namespace === 'meta') {
            if (this.#meta.hasOwnProperty(property)) {
                return this.#meta[property];
            } else {
                throw Error(`The property "this.#meta.${property}" does not exist.`);
            }
        } else if (namespace === 'props') {
            if (this.#props.hasOwnProperty(property)) {
                return this.#props[property];
            } else {
                throw Error(`The property "this.#props.${property}" does not exist.`);
            }
        }
        throw Error();
    }

    getProperties(namespace='props') {
        if (!['meta', 'props'].includes(namespace)) {
            throw Error('The "namespace" argument must be one of "meta" or "props".');
        }
        if (namespace === 'meta') { 
            return this.#meta;
        } else if (namespace === 'props') {
            return this.#props;
        }
        throw Error();
    }

    hasProperty(property, namespace='props') {
        if (typeof property !== 'string') {
            throw TypeError('The "property" argument must be typeof "string".');
        }
        if (!['meta', 'props'].includes(namespace)) {
            throw Error('The "namespace" argument must be one of "meta" or "props".');
        }
        if (namespace === 'meta') {
            return this.#meta.hasOwnProperty(property);
        } else if (namespace === 'props') {
            return this.#props.hasOwnProperty(property);
        }
        throw Error();
    }

    setProperty(property, propertyVal, namespace='props') {
        if (typeof property !== 'string') {
            throw TypeError('The "property" argument must be typeof "string".');
        }
        if (!['meta', 'props'].includes(namespace)) {
            throw Error('The "namespace" argument must be one of "meta" or "props".');
        }
        if (propertyVal === undefined) {
            if (namespace === 'meta') {
                delete this.#meta[property];
            } else {
                delete this.#props[property];
            }
        } else {
            CircuitElement.validateProperty(property, propertyVal, namespace);
            if (namespace === 'meta') {
                this.#meta[property] = propertyVal;
            } else {
                // Save just the quantity the user entered. The other depends on the CSV peak.
                if (property === 'pf' || property === 'kvar') {
                    delete this.#props[property === 'pf' ? 'kvar' : 'pf'];
                    delete this.#meta.legacyKvar;
                }
                this.#props[property] = propertyVal;
            }
        }
    }

    get fullName() {
        return `${this.getProperty('namespace')}.${this.getProperty('name')}`;
    }

    set fullName(val) {
        throw Error('The "fullName" property is read-only because it is a derived property composed of the "namespace" and "name" of an element. It cannot be directly set.');
    }

    static validateProperty(property, propertyVal, namespace) {
        //const onlyLetters = /^[A-Za-z\-_]+$/;
        const onlyNumbers = /^(?:0(?:\.\d+)?|[1-9]\d*(?:\.\d+)?)$/;
        const lettersOrNumbers = /^[\w\-]+$/;
        const onlyIntegers = /^\d+$/;
        if (namespace === 'props') {
            if (['name', 'namespace', 'type'].includes(property)) {
                if (typeof propertyVal !== 'string') {
                    throw TypeError(`The "${property}" property must be typeof "string".`);
                }
                if (!lettersOrNumbers.test(propertyVal)) {
                    // - CSVs heading load names may contain uppercase letters. I raise an error if two headings are the same in any case
                    throw Error(`Value can only include (1) alphanumeric characters, (2) "-", and (3) "_". Please change the value.`);
                }
                if (property === 'namespace') {
                    if (!CircuitElement.namespaces.includes(propertyVal)) {
                        throw Error('The "props.namespace" value must be one of the values in CircuitElement.namespaces. Please change the value.');
                    }
                }
                if (property === 'type') {
                    if (!CircuitElement.types.includes(propertyVal)) {
                        throw Error('The "props.type" value must be one of the values in CircuitElement.types. Please change the value');
                    }
                }
                if (property === 'name') {
                    if (propertyVal.includes('.')) {
                        throw Error('The "props.name" property must not contain the "." character. Please change the value.');
                    }
                }
            }
            if (property === 'parent') {
                const ary = propertyVal.split('.');
                if (ary.length !== 2) {
                    throw Error('Invalid value for the "parent" property.');
                }
                const [namespace, name] = ary;
                if (!lettersOrNumbers.test(namespace)) {
                    throw Error(`The namespace component of the "parent" property can only include (1) alphanumeric characters, (2) "-", and (3) "_". Please change the value.`);
                }
                if (!lettersOrNumbers.test(name)) {
                    throw Error(`The name component of the "parent" property can only include (1) alphanumeric characters, (2) "-", and (3) "_". Please change the value.`);
                }
            }
            if (property === 'pf' && !(Math.abs(propertyVal) > 0 && Math.abs(propertyVal) <= 1)) {
                throw Error('Enter a nonzero power factor between −1 and 1.');
            }
            if (property === 'kvar' && (!String(propertyVal).trim() || !Number.isFinite(Number(propertyVal)))) {
                throw Error('Enter a finite kvar value.');
            }
            if (property === 'lengthFt' || property === 'normalAmps') {
                const value = typeof propertyVal === 'string' ? Number(propertyVal) : propertyVal;
                const scaled = property === 'lengthFt' ? value / 1000 : value * 1.5;
                if (!Number.isFinite(value) || !Number.isFinite(scaled) || scaled <= 0) {
                    throw Error(property === 'lengthFt' ? 'Enter a positive length in feet.' : 'Enter a positive ampacity in amps.');
                }
            }
            if (['kw', 'kwh', 'basekv'].includes(property)
                && (!onlyNumbers.test(propertyVal) || !Number.isFinite(+propertyVal) || (property === 'basekv' && +propertyVal === 0))) {
                throw Error(property === 'basekv' ? 'Enter a base voltage greater than zero.' : 'Enter zero or a positive number.');
            }
            if (['singlePhaseLoadCount', 'threePhaseLoadCount'].includes(property) && !onlyIntegers.test(propertyVal)) {
                throw Error('Enter zero or a positive whole number.');
            }
            if (['loadProfile'].includes(property)) {
                if (!(propertyVal instanceof Array)) {
                    throw TypeError(`"${property}" must be instance of Array.`);
                }
            }
        } else if (namespace === 'meta') {

        } else {
            throw Error();
        }
    }
}

/**
 * - CSV formatting:
 *  - An optional first column may number the hours from 0 through 8759 or 1 through 8760.
 *  - CSVs are required to have a header row
 */
class CsvLoadParser {
    
    modal;
    #revision = 0;
    sourceFile = null;
    #csvLoadsElements;  // - Array of load CircuitElements that is created after a CSV is parsed. They can be added to the model later
    #observers;

    constructor() {
        this.modal = null;
        this.#csvLoadsElements = null;
        this.#observers = [];
        this.renderContent();
    }

    renderContent() {
        const modal = new Modal();
        modal.divElement.id = 'csvLoadParserView';
        const label = document.createElement('label');
        label.classList.add('tooltip');
        label.htmlFor = 'LOAD_CSV';
        label.textContent = 'Load Data (.csv) ';
        const span = document.createElement('span');
        span.classList.add('classic');
        span.textContent = 'Please upload a .csv file representing the hourly load shape. See https://github.com/nreca-bts/microgridup/blob/main/docs/input_formats.md for formatting details.';
        label.append(span);
        modal.divElement.append(label);
        const input = document.createElement('input');
        input.required = true;
        input.type = 'file';
        input.accept = '.csv';
        input.id = input.name = 'LOAD_CSV';
        input.classList.add('file-input');
        const that = this;
        input.addEventListener('change', async function() {
            try {
                if (this.files.length) await that.parseCsv(this.files[0]);
                else that.clear();
            } catch (e) {
                modal.setBanner(e.message, ['caution']);
            }
        });
        modal.divElement.append(input);
        const button = document.createElement('button');
        button.type = 'button';
        button.classList.add('remove-btn');
        button.textContent = 'Remove File';
        modal.divElement.append(button);
        if (this.modal === null) {
            this.modal = modal;
        }
        if (document.body.contains(this.modal.divElement)) {
            this.modal.divElement.replaceWith(modal.divElement);
            this.modal = modal;
        }
    }

    addObserver(observer) {
        if (this.#observers.includes(observer)) {
            throw Error('The observer is already in this.#observers.');
        } else {
            this.#observers.push(observer);
        }
    }

    clear() {
        this.#revision++;
        this.sourceFile = null;
        this.modal.setBanner('', ['hidden']);
        this.#csvLoadsElements = null;
        for (const observer of this.#observers) observer.handleParsedCsv();
    }

    /**
     * - Create an array of load objects as a result of parsing the CSV
     * @param {File} file
     * @returns {undefined}
     */
    async parseCsv(file) {
        if (!(file instanceof File)) {
            throw TypeError('"file" argument must be instanceof File.');
        }
        this.clear();
        const revision = this.#revision;
        const csvLoadsElements = [];
        const data = await new Promise((resolve, reject) => {
            Papa.parse(file, {
                complete: function(results, file) {
                    resolve(results);
                },
                // Meter IDs are text, even when they look like numbers (e.g. "004").
                dynamicTyping: false,
                error: error => revision === this.#revision ? reject(error) : resolve(),
                header: false,
                skipEmptyLines: true,
            });
        });
        // An older read may finish after the user removed or replaced its file.
        if (revision !== this.#revision) return;
        // - omf's microgridDesign model needs exactly one year of hourly data, so every REopt run fails for any other number of rows
        if (data.data.length - 1 !== 8760) {
            throw Error(`CSV parsing failed. The load profile CSV must have exactly 8760 rows of hourly data, not including the required heading row. This file has ${Math.max(data.data.length - 1, 0)}.`);
        }
        const lowercaseHeadings = data.data[0].map(heading => String(heading ?? '').trim().toLowerCase());
        if (new Set(lowercaseHeadings).size !== lowercaseHeadings.length) {
            throw Error('Please ensure that load profile CSV headings are case-insensitive unique.');
        }
        if (data.data.some(row => row.length !== lowercaseHeadings.length)) {
            throw Error('Every load profile CSV row must have the same number of fields as the heading row.');
        }
        for (let i = 0; i < data.data[0].length; i++) {
            const loadProfile = [];
            for (let j = 1; j < data.data.length; j++) {
                const kw = data.data[j][i];
                const numKw = +kw;
                if (!Number.isFinite(numKw) || kw.trim() === '') {
                    throw Error(`CSV parsing failed. Could not parse the value "${kw}" in row "${j}" of column named "${data.data[0][i]}" in file "${file.name}" into a number.`); 
                }
                loadProfile.push(numKw); 
            }
            const isHourIndex = i === 0 && lowercaseHeadings.length > 1 && [0, 1].includes(loadProfile[0])
                && loadProfile.every((value, hour) => value === hour + loadProfile[0]);
            if (!isHourIndex) {
                const element = new CircuitElement({
                    name: data.data[0][i].toString(),
                    namespace: 'element',
                    type: 'load'
                });
                element.setProperty('loadProfile', loadProfile);
                // An export-only meter has no positive demand. Retain its signed hourly data.
                element.setProperty('kw', Math.max(0, ...loadProfile));
                // The wizard models a balanced three-phase load. These service counts
                // govern the cost of disconnects, not the phases used in OpenDSS.
                element.setProperty('singlePhaseLoadCount', 0);
                element.setProperty('threePhaseLoadCount', 1);
                csvLoadsElements.push(element);
            }
        }
        this.sourceFile = file;
        this.#csvLoadsElements = csvLoadsElements;
        for (const ob of this.#observers) {
            ob.handleParsedCsv();
        }
    }

    /**
     * @returns {Array}
     */
    getLoads() {
        return this.#csvLoadsElements;
    }
}

class OutageLocationInputView {

    modal;
    #input;
    #inputIsShown;
    #select;

    // - The values of the options that aren't lines. Neither can be the name of a line, because an OpenDSS name can't be empty or hold a space
    static #none = '';
    static #otherLines = 'other lines';

    constructor() {
        this.modal = new Modal();
        this.renderContent();
    }

    /**
     * - Build the label, the dropdown and the text input. The dropdown is not posted with the form. The text input is posted as FAULTED_LINES and
     *   always holds the chosen lines as comma-separated text, which is an empty string when no outage is simulated
     * @returns {undefined}
     */
    renderContent() {
        const label = document.createElement('label');
        label.classList.add('tooltip');
        label.htmlFor = 'outageLocationSelect';
        label.textContent = 'Outage Location(s) ';
        const span = document.createElement('span');
        span.classList.add('classic');
        span.textContent = 'Line in the circuit where the outage is simulated. Once a circuit is submitted, the list holds the first line on each path out of the substation. Choose "Other lines..." to enter any lines by name. "None (no outage simulation)" skips the control simulation.';
        label.append(span);
        const select = document.createElement('select');
        this.#select = select;
        select.id = 'outageLocationSelect';
        select.addEventListener('change', () => {
            // - A listed line is posted by its name. The other options start the text input empty, and only "Other lines..." shows it for typing
            const otherLinesIsSelected = select.value === OutageLocationInputView.#otherLines;
            this.#input.value = otherLinesIsSelected ? '' : select.value;
            this.#showInput(otherLinesIsSelected, true);
        });
        const input = document.createElement('input');
        this.#input = input;
        input.id = 'FAULTED_LINES';
        input.name = 'FAULTED_LINES';
        input.placeholder = 'line_1,line_2, ...';
        input.style.display = 'none';
        this.#inputIsShown = false;
        // - The space keeps the text input apart from the dropdown, the same way the label's last character keeps the dropdown apart from the label
        this.modal.divElement.append(label, select, ' ', input);
        this.clearOptions();
    }

    /**
     * - Show that no circuit is submitted, so there is nothing to choose from. The dropdown holds a single entry that asks for a circuit, and the
     *   text input is hidden and empty
     * @returns {undefined}
     */
    clearOptions() {
        this.#select.replaceChildren(new Option('Please submit circuit', OutageLocationInputView.#none));
        this.#input.value = '';
        this.#showInput(false, false);
    }

    /**
     * - List the lines of the circuit that was just submitted, between "None (no outage simulation)" and "Other lines...", and select the first
     *   of these. A choice made for an earlier circuit is discarded
     * @param {Array} lineNames - the names of the lines to list
     * @returns {undefined}
     */
    setOptions(lineNames) {
        if (!Array.isArray(lineNames)) {
            throw TypeError('The "lineNames" argument must be an array.');
        }
        this.#select.replaceChildren(
            new Option('None (no outage simulation)', OutageLocationInputView.#none),
            ...lineNames.map(lineName => new Option(lineName, lineName)),
            new Option('Other lines...', OutageLocationInputView.#otherLines));
        this.setValue('');
    }

    /**
     * - Show a choice without animation, e.g. a saved project's. An empty string selects "None (no outage simulation)", the name of a listed line
     *   selects that line, and any other text selects "Other lines..." and goes into the text input. The options must have been set first
     * @param {string} value - the chosen lines as comma-separated text
     * @returns {undefined}
     */
    setValue(value) {
        if (typeof value !== 'string') {
            throw TypeError('The "value" argument must be typeof "string".');
        }
        const optionValues = [...this.#select.options].map(option => option.value);
        if (!optionValues.includes(OutageLocationInputView.#otherLines)) {
            throw Error('A choice can only be shown after setOptions() has listed a circuit\'s lines.');
        }
        this.#select.value = optionValues.includes(value) ? value : OutageLocationInputView.#otherLines;
        this.#input.value = value;
        this.#showInput(this.#select.value === OutageLocationInputView.#otherLines, false);
    }

    /**
     * - Show or hide the text input with the page's horizontal slides, slideRight() and slideLeft() in template_new.html, which also move the
     *   Custom URDB Rate text area. Without animation the slide lasts 0 ms. Both cases go through the slides so that a new change cancels a slide
     *   that is still running
     * @param {boolean} show - whether the text input should be visible
     * @param {boolean} animate - whether the change takes the 500 ms of the page's other slides
     * @returns {undefined}
     */
    #showInput(show, animate) {
        if (show === this.#inputIsShown) {
            return;
        }
        this.#inputIsShown = show;
        if (show) {
            window.slideRight(this.#input, animate ? 500 : 0);
        } else {
            window.slideLeft(this.#input, animate ? 500 : 0);
        }
    }
}

class CircuitModel {

    #graph;
    #nameToKey;
    #nextKey;
    #elementObservers;
    #graphObservers;
 
    constructor() {
        const options = {
            // - Do not allow self-loops. A node cannot have a parent-child relationship with itself
            allowSelfLoops: false,
            // - Do not allow multiple edges between nodes. I can't think of a reason to allow it if I don't have to. Although, allowing it would permit
            //   nodes to have multiple types of relationships between them
            multi: false,
            // - The graph must be undirected to accomodate different circuit representations
            type: 'undirected'
        };
        this.#graph = new graphology.Graph(options);
        this.#nameToKey = {};
        this.#nextKey = 0;
        this.#elementObservers = {};
        this.#graphObservers = [];
    }

    // Bulk additions attach observers to each meter but only redraw the table once.
    addElement(element, refresh = true) {
        if (!(element instanceof CircuitElement)) {
            throw TypeError('The "element" argument must be instance of CircuitElement.');
        }
        // Resolve parents before mutating the index. A rejected add must not leave a ghost node.
        const parent = element.hasProperty('parent') ? this.#getKey(element.getProperty('parent')) : null;
        this.#addToNameToKey(this.#nextKey.toString(), element.fullName);
        this.#graph.addNode(this.#nextKey.toString(), element);
        if (parent !== null) {
            // - Parent-child edges always go from parent to child
            this.#graph.addEdge(parent, this.#nextKey.toString());
        }
        this.#nextKey++;
        for (const ob of this.#graphObservers) {
            ob.handleNewElement(element, refresh);
        }
    }

    addObserver(observer, fullName=null) {
        if (fullName === null) {
            if (this.#graphObservers.includes(observer)) {
                throw Error('The observer is already in this.#graphObservers');
            } else {
                this.#graphObservers.push(observer);
            }
        } else {
            const key = this.#getKey(fullName);
            if (this.#elementObservers[key] instanceof Array) {
                if (this.#elementObservers[key].includes(observer)) {
                    throw Error(`The observer is already in this.#elementObservers[${key}]`);
                } else {
                    this.#elementObservers[key].push(observer);
                }
            } else {
                this.#elementObservers[key] = [observer];
            }
        }
    }

    getElement(fullName) {
        if (typeof fullName !== 'string') {
            throw TypeError('The "fullName" argument must be typeof "string".');
        }
        const key = this.#getKey(fullName);
        return this.#graph.getNodeAttributes(key);
    }

    /**
     * @param {function} func - a function that takes a CircuitElement as an argument and returns true or false
     * @returns {Array} an array of CircuitElements
     */
    getElements(func=null) {
        if (func !== null && typeof func !== 'function') {
            throw TypeError('The "func" argument must be typeof "function".');
        }
        if (func === null) {
            func = () => true;
        }
        return this.#graph.filterNodes((key, element) => {
            return func(element);
        }).map(key => this.#graph.getNodeAttributes(key));
    }

    /**
     * @returns {Array} the direct children of the element, not grandchildren
     */
    getChildElements(fullName) {
        if (typeof fullName !== 'string') {
            throw TypeError('The "fullName" argument must be typeof "string".');
        }
        const key = this.#getKey(fullName);
        const children = [];
        for (const {neighbor, attributes} of this.#graph.neighborEntries(key)) {
            if (attributes.hasProperty('parent') && attributes.getProperty('parent') === fullName) {
                children.push(attributes);
            }
        }
        return children;
    }

    /**
     * - Get all elements that are connected to this element, directly or indirectly
     *  - If other relationships beside parent-child are added later, then this method will need to be updated
     */
    getConnectedElements(fullName) {
        if (typeof fullName !== 'string') {
            throw TypeError('The "fullName" argument must be typeof "string".');
        }
        const visited = [];
        const stack = [this.#getKey(fullName)];
        while (stack.length > 0) {
            const stackKey = stack.pop();
            const element = this.#graph.getNodeAttributes(stackKey);
            if (!visited.includes(element)) {
                visited.push(element); 
                for (const {neighbor, attributes} of this.#graph.neighborEntries(stackKey)) {
                    if (attributes.hasProperty('parent') && attributes.getProperty('parent') === element.fullName) { 
                        stack.push(neighbor);
                    }
                }
            }
        }
        visited.splice(0, 1);
        return visited;
    }
        
    /**
     * @param {string} property - if the element no longer has the property, it means the property was deleted
     * @param {} oldPropertyVal - if this is undefined, it means a new property was just added
     */
    notifyObserversOfChangedProperty(element, property, oldPropertyVal, namespace) {
        const key = this.#getKey(element.fullName);
        if (this.#elementObservers[key] instanceof Array) {
            for (const ob of this.#elementObservers[key]) {
                ob.handleChangedProperty(element, property, oldPropertyVal, namespace);
            }
        }
    }

    /**
     * - Removing an element also removes all of its children (and grandchildren, etc.)
     */
    removeElement(fullName) {
        if (typeof fullName !== 'string') {
            throw TypeError('The "fullName" argument must be typeof "string".');
        }
        const key = this.#getKey(fullName);
        const originalElement = this.#graph.getNodeAttributes(key);
        const connectedElements = this.getConnectedElements(fullName);
        const allElements = [originalElement, ...connectedElements];
        for (const element of allElements) {
            const key = this.#getKey(element.fullName);
            // - Remove the element (and its children) from the graph before updating any displays
            this.#graph.dropNode(key);
            const copy = Array.from(this.#elementObservers[key] ?? []);
            for (const ob of copy) {
                // - Must notify each individual observer of an element about that element's removal. When an observer handles the removal, it also
                //   updates its display. Therefore, the model must be updated (i.e. the element must be removed from the model) BEFORE
                //   handleRemovedElement() is called in order for the display to remove the element. "Removed from the model" means removed from the
                //   graph, not removed from this.#nameToKey. removeObserver() requires that the key of the element that's being deleted still exists
                //   in this.#nameToKey, so don't call this.#removeFromNameToKey() until all of the observers have been removed
                ob.handleRemovedElement(element);
            }
            // - Now that the element and all of its children have been removed from the graph, and all the observers have been removed, I can remove
            //   the element's key from this.#nameToKey
            this.#removeFromNameToKey(element.fullName);
            delete this.#elementObservers[key];
        }
    }

    removeObserver(observer, fullName=null) {
        if (fullName === null) {
            const index = this.#graphObservers.indexOf(observer);
            if (index > -1) {
                this.#graphObservers.splice(index, 1);
            } else {
                throw Error(`The observer "${observer}" was not observing the graph.`);
            }
        } else {
            const key = this.#getKey(fullName);
            const index = this.#elementObservers[key].indexOf(observer);
            if (index > -1) {
                this.#elementObservers[key].splice(index, 1);
            } else {
                throw Error(`The observer "${observer}" was not observing the element "${fullName}".`);
            }
        }
    }

    /**
     * @param {string} fullName - the identifying name of the element that is being renamed
     * @param {string} newName - the new name for the element
     * @returns {undefined}
     */
    renameElement(fullName, newName) {
        if (typeof fullName !== 'string') {
            throw TypeError('The "fullName" argument must be typeof "string".');
        }
        if (typeof newName !== 'string') {
            throw TypeError('The "newName" argument must be typeof "string".');
        }
        const [namespace, oldName] = fullName.split('.');
        const newFullName = `${namespace}.${newName}`;
        if (this.#nameToKey.hasOwnProperty(newFullName.toLowerCase()) && oldName.toLowerCase() !== newName.toLowerCase()) {
            throw Error(`The name "${newName}" is already taken by another object.`);
        }
        for (const e of this.getChildElements(fullName)) {
            e.setProperty('parent', newFullName);
        }
        const key = this.#removeFromNameToKey(fullName);
        this.#addToNameToKey(key, newFullName);
        this.getElement(newFullName).setProperty('name', newName);
    }

    // *********************
    // ** Private methods ** 
    // *********************

    #addToNameToKey(key, fullName) {
        if (typeof key !== 'string') {
            throw TypeError('The "key" argument must be typeof "string".');
        }
        if (typeof fullName !== 'string') {
            throw TypeError('The "fullName" argument must be typeof "string".');
        }
        // OpenDSS ignores case. Keep the original spelling on each element.
        fullName = fullName.toLowerCase();
        if (!this.#nameToKey.hasOwnProperty(fullName)) {
            this.#nameToKey[fullName] = key;
        } else {
            throw Error(`The name "${fullName.split('.')[1]}" is already taken by another object.`);
        }
    }

    #getKey(fullName) {
        fullName = fullName.toLowerCase();
        if (this.#nameToKey.hasOwnProperty(fullName)) {
            return this.#nameToKey[fullName];
        } else {
            throw Error(`The name "${fullName.split('.')[1]}" was not found in this.#nameToKey.`);
        }
    }

    #removeFromNameToKey(fullName) {
        fullName = fullName.toLowerCase();
        if (this.#nameToKey.hasOwnProperty(fullName)) {
            const key = this.#nameToKey[fullName];
            delete this.#nameToKey[fullName];
            return key;
        }
        throw Error(`The name "${fullName.split('.')[1]}" was not found in this.#nameToKey.`);
    }
}

class CircuitController {

    model;

    constructor(model) {
        if (!(model instanceof CircuitModel)) {
            throw TypeError('The "model" argument must be instance of CircuitModel.');
        }
        this.model = model;
    }

    /**
     * - This should probably be called "setElementProperty"
     * @param {} propertyVal - if this is undefined, it means that the property should be deleted from the element
     */
    setProperty(fullName, property, propertyVal, namespace='props') {
        const element = this.model.getElement(fullName);
        let oldPropertyVal = undefined;
        if (element.hasProperty(property, namespace)) {
            oldPropertyVal = element.getProperty(property, namespace);
        }
        CircuitElement.validateProperty(property, propertyVal, namespace);
        if (namespace === 'props' && property === 'name') {
            this.model.renameElement(fullName, propertyVal);
        } else {
            element.setProperty(property, propertyVal, namespace);
        }
        this.model.notifyObserversOfChangedProperty(element, property, oldPropertyVal, namespace);
    }
}

class CircuitUserControlsView {

    modal;                              // - The outermost modal that wraps all of the inner modals
    #controller;                        // - A CircuitController instance
    #circuitElementSelect;              // - A <select> element for choosing the element type to add to the circuit
    #circuitElementNameElement;         // - A <select> or <input> element for choosing the name of the element to add to the circuit
    #circuitElementParentTypeSelect;    // - A <select> element for choosing the type of the parent element of an element to add to the circuit (if needed)
    #circuitElementParentNameSelect;    // - A <select> element for choosing the parent element of the element to add to the circuit (if needed)
    #csvLoadParser;
    #userInputDiv;                      // - A <div> that contains user controls

    constructor(circuitController, csvLoadParser) {
        if (!(circuitController instanceof CircuitController)) {
            throw TypeError('The "circuitController" argument must be instanceof CircuitController.');
        }
        if (!(csvLoadParser instanceof CsvLoadParser)) {
            throw TypeError('The "csvLoadParser" argument must be instanceof CsvLoadParser.');
        }
        this.modal = null;
        this.#controller = circuitController;
        this.#csvLoadParser = csvLoadParser;
        this.#circuitElementSelect = null;
        this.#circuitElementNameElement = null;
        this.#circuitElementParentTypeSelect = null;
        this.#circuitElementParentNameSelect = null;
        this.#userInputDiv = null;
        this.renderContent();
        this.controller = this.#controller;
    }

    /**
     * - Refresh the content without re-creating everything
     * @returns {undefined}
     */
    refreshContent() {
        if (this.#circuitElementParentTypeSelect !== null) {
            const oldVal = this.#circuitElementParentNameSelect.value
            const select = this.#getNewCircuitElementParentNameSelect(this.#circuitElementParentTypeSelect.value);
            for (const op of select.options) {
                if (op.value === oldVal && oldVal !== '<select name>') {
                    op.selected = true;
                }
            }
            this.#circuitElementParentNameSelect.replaceWith(select);
            this.#circuitElementParentNameSelect = select;
            this.#circuitElementParentNameSelect.addEventListener('focus', () => {
                this.modal.setBanner('', ['hidden']);
            });
        }
        if (this.#circuitElementSelect.value === 'load') {
            const oldVal = this.#circuitElementNameElement.value;
            const select = this.#getNewLoadNameSelect();
            for (const op of select.options) {
                if (op.value === oldVal && oldVal !== '<select name>') {
                    op.selected = true;
                }
            }
            this.#circuitElementNameElement.replaceWith(select);
            this.#circuitElementNameElement = select;
            this.#circuitElementNameElement.addEventListener('focus', () => {
                this.modal.setBanner('', ['hidden']);
            });
        }
    }

    /**
     * - Render the modal for the first time
     * @returns {undefined}
     */
    renderContent() {
        const modal = new Modal();
        modal.divElement.classList.add('outermostModal');
        modal.divElement.id = 'circuitUserControlsView';
        this.#createUserInputControls(modal);
        this.#createUserControlsDynamicDiv();
        this.#createAddElementButton(modal);
        this.#createSubmitButton(modal);
        if (this.modal === null) {
            this.modal = modal;
        }
        if (document.body.contains(this.modal.divElement)) {
            this.modal.divElement.replaceWith(modal.divElement);
            this.modal = modal;
        }
    }

    /**
     * - Instead of try-catching in handleNewElement(), I need a different event to listen for. handleNewElement assumes the element is already IN the
     *   model. That's how it works. If I break that assumption I need a new event type
     */
    handleParsedCsv() {
        this.modal.setBanner('', ['hidden']);
        this.refreshContent();
    }

    handleNewElement(element, refresh = true) {
        this.#controller.model.addObserver(this, element.fullName);
        if (refresh) this.refreshContent();
    }

    handleRemovedElement(element) {
        this.#controller.model.removeObserver(this, element.fullName);
        this.refreshContent();
    }

    handleChangedProperty(element, property, oldPropertyVal, namespace) {
        if (property !== 'name') return;
        const parent = this.#circuitElementParentNameSelect;
        if (parent?.value === 'element.' + oldPropertyVal) parent.selectedOptions[0].value = element.fullName;
        this.refreshContent();
    }

    // *********************
    // ** Private methods ** 
    // *********************

    /**
     * - Create user input controls for adding a new element
     * @param {Modal} modal
     * @returns {undefined}
     */
    #createUserInputControls(modal) {
        if (!(modal instanceof Modal)) {
            throw TypeError('The "modal "argument must be instanceof Modal');
        }
        this.#userInputDiv = document.createElement('div');
        this.#userInputDiv.classList.add('div--modalUserInputRow');
        modal.divElement.append(this.#userInputDiv);
        const staticDiv = document.createElement('div');
        this.#userInputDiv.append(staticDiv);
        const span = document.createElement('span');
        staticDiv.append(span);
        span.textContent = 'Add new';
        this.#circuitElementSelect = document.createElement('select');
        this.#circuitElementSelect.setAttribute('aria-label', 'Element type');
        staticDiv.append(this.#circuitElementSelect);
        const types = ['<select element>', ...CircuitElement.types];
        for (const t of types) {
            const option = document.createElement('option');
            option.label = t;
            option.value = t;
            this.#circuitElementSelect.add(option);
        }
        // Every new circuit needs at least one load from its CSV.
        this.#circuitElementSelect.value = 'load';
        const dynamicDiv = document.createElement('div');
        this.#userInputDiv.append(dynamicDiv);
        this.#circuitElementSelect.addEventListener('change', () => {
            this.#createUserControlsDynamicDiv();
        });
        // - Error message should disappear when the user clicks on the select
        this.#circuitElementSelect.addEventListener('focus', () => {
            modal.setBanner('', ['hidden']);
        });
    }

    #createUserControlsDynamicDiv() {
        const dynamicDiv = this.#userInputDiv.children[1];
        const circuitElement = this.#circuitElementSelect.value;
        let circuitElementNameElement = null;
        let circuitElementParentTypeSelect = null;
        let circuitElementParentNameSelect = null;
        if (circuitElement === '<select element>') {
            dynamicDiv.replaceChildren();
        } else if (circuitElement === 'substation') {
            const span = document.createElement('span');
            span.textContent = 'named';
            circuitElementNameElement = document.createElement('input');
            dynamicDiv.replaceChildren(span, circuitElementNameElement);
        } else if (circuitElement === 'feeder') {
            const span1 = document.createElement('span');
            span1.textContent = 'named';
            circuitElementNameElement = document.createElement('input');
            const span2 = document.createElement('span');
            span2.textContent = 'to';
            circuitElementParentTypeSelect = document.createElement('select');
            const option = document.createElement('option');
            option.label = 'substation';
            option.value = 'substation';
            circuitElementParentTypeSelect.add(option);
            const span3 = document.createElement('span');
            span3.textContent = 'named';
            circuitElementParentNameSelect = this.#getNewCircuitElementParentNameSelect('substation');
            dynamicDiv.replaceChildren(span1, circuitElementNameElement, span2, circuitElementParentTypeSelect, span3, circuitElementParentNameSelect);
        } else if (circuitElement === 'load') {
            const span1 = document.createElement('span');
            span1.textContent = 'named';
            circuitElementNameElement = this.#getNewLoadNameSelect();
            const span2 = document.createElement('span');
            span2.textContent = 'to';
            circuitElementParentTypeSelect = document.createElement('select');
            const option = document.createElement('option');
            option.label = 'feeder';
            option.value = 'feeder';
            circuitElementParentTypeSelect.add(option);
            const span3 = document.createElement('span');
            span3.textContent = 'named';
            circuitElementParentNameSelect = this.#getNewCircuitElementParentNameSelect('feeder');
            dynamicDiv.replaceChildren(span1, circuitElementNameElement, span2, circuitElementParentTypeSelect, span3, circuitElementParentNameSelect);
        } else {
            const span1 = document.createElement('span');
            span1.textContent = 'named'; 
            circuitElementNameElement = document.createElement('input');
            const span2 = document.createElement('span');
            span2.textContent = 'to';
            circuitElementParentTypeSelect = document.createElement('select');
            const option = document.createElement('option');
            option.label = 'feeder';
            option.value = 'feeder';
            circuitElementParentTypeSelect.add(option);
            const span3 = document.createElement('span');
            span3.textContent = 'named';
            circuitElementParentNameSelect = this.#getNewCircuitElementParentNameSelect('feeder');
            dynamicDiv.replaceChildren(span1, circuitElementNameElement, span2, circuitElementParentTypeSelect, span3, circuitElementParentNameSelect);
        }
        this.#circuitElementParentTypeSelect = circuitElementParentTypeSelect;
        this.#circuitElementParentNameSelect = circuitElementParentNameSelect;
        this.#circuitElementNameElement = circuitElementNameElement;
        if (circuitElementNameElement !== null) {
            circuitElementNameElement.setAttribute('aria-label', circuitElement === 'load' ? 'Meter' : 'Element name');
            this.#circuitElementNameElement.addEventListener('focus', () => {
                this.modal.setBanner('', ['hidden']);
            });
        }
        if (circuitElementParentTypeSelect !== null) {
            circuitElementParentTypeSelect.setAttribute('aria-label', 'Connect to');
            this.#circuitElementParentTypeSelect.addEventListener('focus', () => {
                this.modal.setBanner('', ['hidden']);
            });
        }
        if (circuitElementParentNameSelect !== null) {
            this.#circuitElementParentNameSelect.addEventListener('focus', () => {
                this.modal.setBanner('', ['hidden']);
            });
        }
    }

    /**
     * @param {Modal} modal
     * @returns {undefined}
     */
    #createAddElementButton(modal) {
        if (!(modal instanceof Modal)) {
            throw TypeError('The "modal "argument must be instanceof Modal.');
        }
        const div = document.createElement('div');
        div.classList.add('div--singleButtonDiv');
        const button = document.createElement('button');
        div.append(button);
        button.classList.add('button--modalButton');
        const span = document.createElement('span');
        button.append(span);
        span.textContent = 'Add Element';
        button.addEventListener('click', (e) => {
            // - Don't let form be submitted
            e.preventDefault();
            const circuitElement = this.#circuitElementSelect.value;
            if (document.querySelector('#circuitTableView .caution')) {
                hasInvalidInput(document.getElementById('circuitTableView'));
                return;
            }
            if (circuitElement === '<select element>') {
                // - TODO: setBanner()
                this.modal.setBanner('Please select a circuit element to add.', ['caution']);
                return;
            } else if (circuitElement === 'substation') {
                const substationName = this.#circuitElementNameElement.value.trim();
                try {
                    this.#controller.model.addElement(new CircuitElement({
                        name: substationName,
                        namespace: 'element',
                        type: 'substation',
                        basekv: 2.4
                    }));
                    this.modal.setBanner('', ['hidden']);
                } catch (e) {
                    this.modal.setBanner(e.message, ['caution']);
                    return;
                }
            } else if (circuitElement === 'feeder') {
                const substationName = this.#circuitElementParentNameSelect.value;
                if (substationName === '<select name>') {
                    this.modal.setBanner('Please select a substation name.', ['caution']);
                    return;
                }
                const feederName = this.#circuitElementNameElement.value.trim();
                try {
                    this.#controller.model.addElement(new CircuitElement({
                        name: feederName,
                        namespace: 'element',
                        type: 'feeder',
                        parent: substationName
                    }));
                    this.modal.setBanner('', ['hidden']);
                } catch (e) {
                    this.modal.setBanner(e.message, ['caution']);
                    return;
                }
            } else {
                const childName = this.#circuitElementNameElement.value.trim();
                if (childName === '<select name>') {
                    this.modal.setBanner(this.#csvLoadParser.getLoads() ? 'Choose an unused meter from the load CSV.' : 'Choose a load CSV in Step 1 first.', ['caution']);
                    return;
                }
                let parentType = this.#circuitElementParentTypeSelect.value; // - For now, this is always "feeder"
                if (parentType === '<select element>') {
                    this.modal.setBanner('Please select a circuit element', ['caution']);
                    return;
                }
                const parentName = this.#circuitElementParentNameSelect.value;
                if (parentName === '<select name>') {
                    this.modal.setBanner(`Please select a ${parentType} name`, ['caution']);
                    return
                }
                try {
                    if (circuitElement === 'load') {
                        const meters = this.#remainingMeters().filter(meter =>
                            childName === '*' || meter.getProperty('name') === childName);
                        if (!meters.length) throw Error('Choose a meter from the load CSV.');
                        meters.forEach((meter, i) => {
                            // The hourly profile is read-only. Copy the editable properties for this feeder.
                            const load = new CircuitElement({...meter.getProperties(), parent: parentName});
                            this.#controller.model.addElement(load, i === meters.length - 1);
                        });
                    } else {
                        this.#controller.model.addElement(new CircuitElement({
                            name: childName, namespace: 'element', type: circuitElement,
                            parent: parentName, ...starterEquipment[circuitElement]
                        }));
                    }
                    this.modal.setBanner('', ['hidden']);
                } catch (e) {
                    this.modal.setBanner(e.message, ['caution']);
                    return;
                }
            }
        });
        modal.divElement.append(div);
    }

    #createSubmitButton(modal) {
        if (!(modal instanceof Modal)) {
            throw TypeError('The "modal "argument must be instanceof Modal.');
        }
        const div = document.createElement('div');
        div.classList.add('div--singleButtonDiv');
        const button = document.createElement('button');
        div.append(button);
        button.classList.add('button--modalButton');
        const span = document.createElement('span');
        button.append(span);
        span.textContent = 'Submit circuit';
        button.id = 'submit-circuit';
        button.addEventListener('click', async (e) => {
            // - Don't let form be submitted
            e.preventDefault();
            if (!validProjectName() || hasInvalidInput(document.getElementById('circuitCreator')) || !validateWizardLocation()) return;
            const csv = document.querySelector('[name=LOAD_CSV]');
            if (csv && !this.#csvLoadParser.getLoads()) {
                showProblem(csv.files.length ? 'Wait for the load CSV to finish loading.' : 'Choose the load CSV in Step 1.', csv);
                return;
            }
            if (!this.#controller.model.getElements(element => element.getProperty('type') === 'load').length) {
                showProblem('Add at least one load from the hourly CSV before submitting the circuit.', this.#circuitElementSelect);
                return;
            }
            const formData = new FormData();
            const modelNameInput = document.querySelector('input[name="MODEL_DIR"]');
            formData.append('MODEL_DIR', modelNameInput.value.trim());
            const latitudeInput = document.querySelector('input[name="latitude"]');
            formData.append('latitude', latitudeInput.value.trim());
            const longitudeInput = document.querySelector('input[name="longitude"]');
            formData.append('longitude', longitudeInput.value.trim());
            const ary = [];
            for (const e of this.#controller.model.getElements(e => true)) {
                // The server needs the peak kW, not another 8,760 readings per meter.
                const {loadProfile, ...element} = e.getProperties();
                if (e.hasProperty('parent')) {
                    const parentName = e.getProperty('parent').split('.')[1];
                    element['parent'] = parentName;
                }
                ary.push(element);
            }
            formData.append('json', JSON.stringify(ary));
            // Recognize if we're on the edit flow. If we are not, backend should search data/projects for model_dir and return error if it already exists.
            formData.append('onEditFlow',window.onEditFlow);
            const revision = window.circuitRevision;
            try {
                const response = await fetchProject('/wizard_to_dss', {
                    method: 'POST',
                    body: formData
                });
                const responseJson = await response.json();
                if (revision !== window.circuitRevision || modelNameInput.value !== formData.get('MODEL_DIR')) {
                    return;
                }
                if (!response.ok) {
                    // - A ValueError raised on the server arrives as "message". The taken project name arrives as "error"
                    throw new Error(responseJson.message ?? responseJson.error);
                }
                acceptCircuit(responseJson);
                this.modal.setBanner('', ['hidden']);
            } catch (error) {
                if (revision === window.circuitRevision) showProblem(error, button);
            }
        });
        modal.divElement.append(div);
    }

    #getNewCircuitElementParentNameSelect(type) {
        if (typeof type !== 'string') {
            throw TypeError('The "type" argument must be typeof "string"');
        }
        const select = document.createElement('select');
        const option = document.createElement('option');
        option.label = '<select name>';
        option.value = '<select name>';
        select.add(option);
        const elements = this.#controller.model.getElements(e => e.getProperty('type') == type);
        for (const e of elements) {
            const option = document.createElement('option');
            option.label = `${e.getProperty('name')}`;
            option.value = e.fullName;
            select.add(option);
        }
        select.setAttribute('aria-label', type === 'feeder' ? 'Feeder' : 'Substation');
        if (elements.length === 1) select.value = elements[0].fullName;
        return select;
    }

    #remainingMeters() {
        const used = new Set(this.#controller.model.getElements().map(element => element.fullName.toLowerCase()));
        return (this.#csvLoadParser.getLoads() ?? []).filter(load => !used.has(load.fullName.toLowerCase()));
    }

    #getNewLoadNameSelect() {
        const select = document.createElement('select');
        select.setAttribute('aria-label', 'Meter');
        const loads = this.#remainingMeters();
        const prompt = !this.#csvLoadParser.getLoads() ? 'Choose a load CSV first'
            : loads.length ? 'Select meter' : 'No unused meters';
        select.add(new Option(prompt, '<select name>'));
        // An asterisk is not a legal meter ID, so this cannot shadow a real meter.
        if (loads.length > 1) select.add(new Option(`All remaining meters (${loads.length})`, '*'));
        for (const load of loads) {
            const name = load.getProperty('name');
            select.add(new Option(name, name));
        }
        if (loads.length === 1) select.value = loads[0].getProperty('name');
        return select;
    }
}

class CircuitTableView {
    #refreshMeter = new WeakMap();

    refreshMeter(element, resetRating = false) {
        this.#refreshMeter.get(element)?.(resetRating);
    }

    modal;          // - The outermost modal that wraps all of the inner modals
    #controller;    // - A CircuitController instance

    constructor(circuitController) {
        if (!(circuitController instanceof CircuitController)) {
            throw TypeError('The "circuitController" argument must be instanceof CircuitController.');
        }
        this.modal = null;
        this.#controller = circuitController;
        this.renderContent();
    }

    /**
     * - Render the modal for the first time
     * @returns {undefined}
     */
    renderContent() {
        const modal = new Modal();
        modal.divElement.id = 'circuitTableView';
        modal.setTitle('Circuit Builder');
        const loads = this.#controller.model.getElements(e => e.getProperty('type') === 'load');
        if (loads.length) {
            const note = document.createElement('p');
            note.textContent = 'Each meter is modeled as a balanced three-phase load. Enter power factor or kvar at peak kW. Use negative values for leading loads. Service counts determine disconnect costs.';
            modal.divElement.append(note);
        }
        const legacy = loads.filter(e => e.hasProperty('legacyKvar', 'meta'));
        if (legacy.length) {
            const notice = document.createElement('p');
            notice.textContent = 'This older circuit used 660 kvar per load. ';
            const reset = document.createElement('button');
            reset.type = 'button';
            reset.textContent = 'Use 0.95 PF for unchanged legacy loads';
            reset.addEventListener('click', () => {
                for (const load of legacy) {
                    if (load.hasProperty('legacyKvar', 'meta')) {
                        this.#controller.setProperty(load.fullName, 'pf', CircuitElement.defaultPowerFactor);
                        this.refreshMeter(load, true);
                    }
                }
                notice.remove();
            });
            notice.append(reset);
            modal.divElement.append(notice);
        }
        const substationElements = this.#controller.model.getElements(element => {
            return element.getProperty('type') === 'substation';
        });
        for (const substationElement of substationElements) {
            const substationModal = new Modal();
            substationModal.divElement.classList.add('indent-level-0');
            const row = this.#getElementRow(substationElement);
            substationModal.insertTBodyRow(row);
            modal.divElement.append(substationModal.divElement);
            this.#insertPropertiesModal(modal, substationElement, ['indent-level-3']);
            // - For now, only feeders should be children of substations
            for (const feederElement of this.#controller.model.getChildElements(substationElement.fullName)) {
                const feederModal = new Modal();
                feederModal.divElement.classList.add('indent-level-1');
                const row = this.#getElementRow(feederElement);
                feederModal.insertTBodyRow(row);
                modal.divElement.append(feederModal.divElement);
                feederModal.divElement.append(this.#feederSettings(feederElement, row[2]));
                // - For now, only feeders should have children (e.g. loads don't have children)
                for (const childElement of this.#controller.model.getChildElements(feederElement.fullName)) {
                    const childModal = new Modal();
                    childModal.divElement.classList.add('indent-level-2');
                    const row = this.#getElementRow(childElement);
                    childModal.insertTBodyRow(row);
                    modal.divElement.append(childModal.divElement);
                    this.#insertPropertiesModal(modal, childElement, ['indent-level-3']);
                }
            }
        }
        if (this.modal === null) {
            this.modal = modal;
        }
        if (document.body.contains(this.modal.divElement)) {
            this.modal.divElement.replaceWith(modal.divElement);
            this.modal = modal;
        }
    }

    handleNewElement(element, refresh = true) {
        this.#controller.model.addObserver(this, element.fullName);
        if (refresh) this.renderContent();
    }

    handleRemovedElement(element) {
        this.#controller.model.removeObserver(this, element.fullName);
        this.renderContent();
    }

    handleChangedProperty(element, property, oldPropertyVal, namespace) {
        // - Don't re-render the table because then all of the error messages will go away
        //this.renderContent();
    }

    // *********************
    // ** Private methods ** 
    // *********************

    #getElementRow(element) {
        if (!(element instanceof CircuitElement)) {
            throw TypeError('The "element" argument must be instanceof CircuitElement.');
        }
        const button = document.createElement('button');
        button.classList.add('delete');
        button.type = 'button';
        button.append(getTrashCanSvg());
        button.addEventListener('click', () => {
            const count = this.#controller.model.getConnectedElements(element.fullName).length;
            if (count && !confirm(`Delete ${element.getProperty('name')} and ${count} connected element${count === 1 ? '' : 's'}?`)) return;
            this.#controller.model.removeElement(element.fullName);
        });
        const circuitElementSpan = document.createElement('span');
        const type = element.getProperty('type');
        circuitElementSpan.textContent = type;
        const errorElement = document.createElement('div');
        const name = element.getProperty('name');
        button.setAttribute('aria-label', `Remove ${type} ${name}`);
        let circuitElementNameElement;
        if (type === 'load') {
            circuitElementNameElement = document.createElement('span');
            circuitElementNameElement.textContent = name;
        } else {
            circuitElementNameElement = document.createElement('input');
            circuitElementNameElement.setAttribute('aria-label', `${type} name`);
            const that = this;
            circuitElementNameElement.addEventListener('change', function() {
                const newName = this.value.trim();
                try {
                    that.#controller.setProperty(element.fullName, 'name', newName);
                    button.setAttribute('aria-label', `Remove ${type} ${newName}`);
                    errorElement.textContent = '';
                    errorElement.classList.remove('caution');
                    //that.modal.setBanner('', ['hidden']);
                } catch (e) {
                    errorElement.textContent = e.message;
                    errorElement.classList.add('caution');
                    //this.value = that.#controller.model.getElement(element.fullName).getProperty('name');
                    //that.modal.setBanner(e.message, ['caution']);
                }
            });
            circuitElementNameElement.value = name;
        }
        return [button, circuitElementSpan, circuitElementNameElement, errorElement];
    }

    #feederSettings(element, nameInput) {
        const details = document.createElement('details');
        details.className = 'feeder-settings';
        const summary = document.createElement('summary');
        const properties = new Modal();
        properties.divElement.classList.add('indent-level-3');
        const rows = this.#getElementPropertiesRows(element);
        for (const row of rows) properties.insertTBodyRow(row);
        const note = document.createElement('small');
        note.textContent = 'The wizard uses the default OpenDSS line impedance and an emergency rating of 1.5 times normal.';
        details.append(summary, properties.divElement, note);
        const refresh = () => {
            const {name, lengthFt, normalAmps} = element.getProperties();
            summary.textContent = details.querySelector('.caution') ? 'Advanced · Check feeder settings'
                : `Advanced · ${lengthFt} ft · ${normalAmps} A`;
            for (const [, label, field] of rows) field.setAttribute('aria-label', name + ' ' + label);
        };
        refresh();
        details.addEventListener('input', refresh);
        nameInput.addEventListener('change', refresh);
        return details;
    }

    #loadRows(element) {
        const name = element.getProperty('name');
        const peak = document.createElement('input');
        peak.readOnly = true;
        peak.dataset.meter = element.fullName;
        peak.dataset.property = 'kw';
        peak.setAttribute('aria-label', name + ' Peak load (kW)');
        const summary = document.createElement('div');
        summary.dataset.meter = element.fullName;
        summary.dataset.property = 'loadProfile';
        const unit = document.createElement('select');
        unit.setAttribute('aria-label', name + ' reactive power input');
        unit.add(new Option('Power factor', 'pf'));
        unit.add(new Option('kvar at peak', 'kvar'));
        const input = document.createElement('input');
        input.type = 'number';
        input.step = 'any';
        const detail = document.createElement('div');
        detail.setAttribute('aria-live', 'polite');

        // Only the selected input goes to OpenDSS. Recompute its equivalent
        // on a meter change without resetting other edits or validation errors.
        const update = (commit = false) => {
            const kw = Number(element.getProperty('kw'));
            const value = input.valueAsNumber;
            input.setAttribute('aria-label', name + ' ' + unit.selectedOptions[0].text);
            try {
                CircuitElement.validateProperty(unit.value, value, 'props');
                if (unit.value === 'kvar' && !kw && value !== 0) throw Error('Use zero kvar for a zero kW peak.');
                if (commit) this.#controller.setProperty(element.fullName, unit.value, value);
                detail.classList.remove('caution');
                const other = CircuitElement.equivalentPower(kw, unit.value, value);
                detail.textContent = element.hasProperty('missingMeter', 'meta') ? '' : unit.value === 'pf'
                    ? other.toFixed(2) + ' kvar at peak' : other.toFixed(4) + ' power factor';
            } catch (error) {
                detail.textContent = error.message;
                detail.classList.add('caution');
            }
        };
        const refresh = resetRating => {
            if (resetRating) {
                unit.value = element.hasProperty('pf') ? 'pf' : 'kvar';
                input.value = element.getProperty(unit.value);
            }
            const absent = element.hasProperty('missingMeter', 'meta');
            summary.textContent = absent ? `Meter "${name}" is missing. Restore it in the CSV or remove this load.`
                : meterSummary(element.getProperties().loadProfile);
            summary.classList.toggle('caution', absent);
            peak.value = absent ? '' : element.getProperty('kw');
            update();
        };
        this.#refreshMeter.set(element, refresh);
        refresh(true);
        // pagehide can save a draft before this field loses focus.
        input.addEventListener('input', () => update(true));
        unit.addEventListener('change', () => {
            if (element.hasProperty(unit.value)) return;
            const source = unit.value === 'pf' ? 'kvar' : 'pf';
            const other = CircuitElement.equivalentPower(Number(element.getProperty('kw')), source, Number(element.getProperty(source)));
            input.value = Number(other.toPrecision(8));
            update(true);
            input.focus();
            input.select();
        });
        return [[null, 'Peak load (kW)', peak, summary], [null, unit, input, detail]];
    }

    #getElementPropertiesRows(element) {
        const isLoad = element.getProperty('type') === 'load';
        const isFeeder = element.getProperty('type') === 'feeder';
        const rows = isLoad ? this.#loadRows(element) : [];
        const labels = {
            basekv: 'Line voltage (kV)', kw: 'Power (kW)', kwh: 'Energy (kWh)',
            lengthFt: 'Length (ft)', normalAmps: 'Normal ampacity (A)',
            singlePhaseLoadCount: 'Single-phase services', threePhaseLoadCount: 'Three-phase services'
        };
        for (const [key, val] of Object.entries(element.getProperties())) {
            if (!(key in labels) || (isLoad && key === 'kw')) continue;
            const errorElement = document.createElement('div');
            const valueInput = document.createElement('input');
            if (isFeeder) {
                valueInput.type = 'number';
                valueInput.step = 'any';
            }
            valueInput.value = val;
            valueInput.inputMode = key.endsWith('Count') ? 'numeric' : 'decimal';
            valueInput.setAttribute('aria-label', element.getProperty('name') + ' ' + labels[key]);
            valueInput.addEventListener(isFeeder ? 'input' : 'change', () => {
                try {
                    this.#controller.setProperty(element.fullName, key, isFeeder ? valueInput.valueAsNumber : valueInput.value.trim());
                    errorElement.textContent = '';
                    errorElement.classList.remove('caution');
                } catch (e) {
                    errorElement.textContent = e.message;
                    errorElement.classList.add('caution');
                }
            });
            rows.push([null, labels[key], valueInput, errorElement]);
        }
        return rows;
    }

    #insertPropertiesModal(modal, element, cssClasses) {
        const propertiesModal = new Modal();
        propertiesModal.divElement.classList.add(...cssClasses);
        for (const row of this.#getElementPropertiesRows(element)) {
            propertiesModal.insertTBodyRow(row);
        }
        modal.divElement.append(propertiesModal.divElement);
    }
}
