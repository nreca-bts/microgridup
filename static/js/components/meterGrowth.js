// Only the existing LOAD_GROWTH_SPECIFIC field is submitted or stored in a
// draft. The rows and optional bulk editor both edit that same meter map.
export function initializeMeterGrowth() {
    const editor = document.getElementById('meter-growth');
    if (!editor) return; // Older saved input reports have the JSON field only.
    const field = editor.querySelector('#LOAD_GROWTH_SPECIFIC');
    const picker = editor.querySelector('select');
    const rows = editor.querySelector('.growth-rates');
    const advanced = editor.querySelector('details');
    const parser = window.csvLoadParser;
    let rates;
    let headings;
    let circuit;
    let updating = false;

    function check(input) {
        const name = input.dataset.meter;
        const rate = rates.get(name);
        const error = headings && !headings.has(name) ? 'Missing from the CSV. Remove this row or restore the meter.'
            : !Number.isFinite(rate) || rate < -100 ? 'Enter a percentage of −100 or more.' : '';
        input.setCustomValidity(error);
        const message = input.parentElement.querySelector('small');
        message.textContent = error || (circuit && !circuit.has(name.toLowerCase()) ? 'Outside the submitted circuit.' : '');
        message.classList.toggle('summary-warning', !!error);
    }

    function refresh() {
        // Growth keys must match the original CSV heading exactly, even when
        // the DSS load uses different capitalization. Never transfer a rate
        // silently to a different meter on file replacement.
        const loads = parser.getLoads();
        headings = loads && new Set(loads.map(load => load.getProperty('name')));
        circuit = window.circuitVersion ? new Set(window.loadsList.map(name => name.toLowerCase())) : null;
        const available = [...(headings ?? [])].filter(name =>
            !rates?.has(name) && (!circuit || circuit.has(name.toLowerCase())));
        const prompt = !rates ? 'Check the JSON below' : !headings ? 'Choose a load CSV first'
            : available.length ? 'Add a meter…' : 'No more meters';
        picker.replaceChildren(new Option(prompt, ''));
        for (const name of available) picker.add(new Option(name, name));
        picker.disabled = !rates || !available.length;
        for (const input of rows.querySelectorAll('input')) check(input);
    }

    function write() {
        field.value = rates.size ? JSON.stringify(Object.fromEntries(rates)) : '';
        // Reuse the existing input validation and demand, fuel and step previews.
        updating = true;
        for (const type of ['input', 'change']) field.dispatchEvent(new Event(type, {bubbles: true}));
        updating = false;
    }

    function addRow(name, rate) {
        const row = editor.querySelector('template').content.firstElementChild.cloneNode(true);
        const input = row.querySelector('input');
        const remove = row.querySelector('button');
        row.querySelector('span').textContent = name;
        input.setAttribute('aria-label', name + ' growth (%)');
        input.dataset.meter = name;
        input.value = rate ?? '';
        remove.setAttribute('aria-label', 'Remove growth for ' + name);
        input.oninput = () => {
            const text = input.value.trim();
            const value = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(text) ? Number(text) : NaN;
            // Preserve incomplete edits in drafts and invalidate the preview.
            rates.set(name, Number.isFinite(value) ? value : text);
            check(input);
            write();
        };
        remove.onclick = () => {
            row.remove();
            rates.delete(name);
            refresh();
            write();
            picker.focus();
        };
        rows.append(row);
        return input;
    }

    function read() {
        if (updating) return;
        rows.replaceChildren();
        let values;
        try {
            values = JSON.parse(field.value.trim() || '{}');
        } catch {
            // Incomplete bulk edits must not be overwritten by the rows.
        }
        rates = values && typeof values === 'object' && !Array.isArray(values) ? new Map(Object.entries(values)) : null;
        if (rates) {
            for (const [name, rate] of rates) addRow(name, rate);
        } else {
            advanced.open = true;
        }
        refresh();
    }

    picker.onchange = () => {
        const name = picker.value;
        if (!name || !rates || rates.has(name)) return;
        rates.set(name, 0);
        const input = addRow(name, 0);
        refresh();
        write();
        input.select();
    };
    field.addEventListener('input', read);
    field.addEventListener('change', read);
    parser.addObserver({handleParsedCsv: refresh});
    new MutationObserver(refresh).observe(document.getElementById('critLoads'), {childList: true});
    read();
}
