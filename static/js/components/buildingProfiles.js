// DOE commercial reference buildings from REopt.jl. See static/load-profiles/README.md.
const hours = 8760;

export function estimateBuilding(bytes, catalog, city, year, {kind, unit, size}) {
    const index = catalog.types.findIndex(type => type.id === kind);
    const type = catalog.types[index];
    if (!type || !catalog.cities[city] || bytes.byteLength !== catalog.types.length * hours * 2)
        throw Error('Incomplete building library. Reopen the estimator to retry.');
    if (!Number.isInteger(year) || year < 1900 || year > 2100) throw Error('Check the Load year.');
    if (!Number.isFinite(size) || size <= 0) throw Error('Enter a positive building size.');
    const raw = new DataView(bytes, index * hours * 2, hours * 2);
    // The DOE year starts on Sunday. Match REopt's weekday alignment, wrapping
    // shifted days from Monday so the first and final days have the same weekday.
    const offset = new Date(Date.UTC(year, 0, 1)).getUTCDay() * 24;
    const kw = new Float64Array(hours);
    let sum = 0, max = 0;
    for (let i = 0; i < hours; i++) {
        const h = i + offset;
        const v = raw.getUint16(2 * (h < hours ? h : h - hours + 24), true);
        kw[i] = v;
        sum += v;
        max = Math.max(max, v);
    }
    if (!max) throw Error('Building profile has no usable readings.');
    const annual = catalog.cities[city].kwh[index];
    const scale = {area: (size / type.area) * annual / sum, energy: size / sum, peak: size / max}[unit];
    if (!(scale > 0) || !Number.isFinite(scale * sum)) throw Error('Check the selected size and units.');
    for (let i = 0; i < hours; i++) kw[i] *= scale;
    const peak = max * scale;
    if (peak < 0.000001 || peak >= 1e21) throw Error('Size is outside the supported range for a meter.');
    return {kw, peak, energy: sum * scale};
}

export function validateMeters(names) {
    const seen = new Set(['hour']);
    for (const name of names) {
        if (!/^[a-zA-Z0-9_][a-zA-Z0-9_-]*$/.test(name))
            throw Error('Use letters, digits, underscores or internal hyphens for each meter.');
        if (seen.has(name.toLowerCase())) throw Error('Choose unique meter names. “hour” is reserved.');
        seen.add(name.toLowerCase());
    }
}

export function buildingCsv(buildings) {
    validateMeters(buildings.map(b => b.name));
    const lines = [['hour', ...buildings.map(b => b.name)].join(',')];
    for (let i = 0; i < hours; i++) {
        lines.push([i + 1, ...buildings.map(b => Number(b.kw[i].toPrecision(9)))].join(','));
    }
    return lines.join('\n') + '\n';
}

export function meanDays(sum, year) {
    const first = new Date(Date.UTC(year, 0, 1)).getUTCDay();
    const days = [new Float64Array(24), new Float64Array(24)];
    const counts = [0, 0];
    for (let d = 0; d < 365; d++) {
        const group = [0, 6].includes((d + first) % 7) ? 1 : 0;
        counts[group]++;
        for (let h = 0; h < 24; h++) days[group][h] += sum[d * 24 + h];
    }
    return days.map((values, group) => values.map(v => v / counts[group]));
}

function showShape(svg, sum, year) {
    const days = meanDays(sum, year);
    const max = Math.max(...days[0], ...days[1]);
    svg.querySelector('text').textContent = new Intl.NumberFormat('en-US', {
        maximumSignificantDigits: 3, notation: 'compact'
    }).format(max);
    svg.querySelectorAll('polyline').forEach((line, i) => {
        line.setAttribute('points', Array.from(days[i], (v, h) => (44 + 220 * h / 23) + ',' + (49 - 43 * v / max)).join(' '));
    });
}

const format = n => n.toLocaleString('en-US', {maximumFractionDigits: 2});
const folder = '/static/load-profiles/';

export async function initializeEstimator(panel) {
    const response = await fetch(folder + 'catalog.json');
    if (!response.ok) throw Error('Building catalog unavailable.');
    const catalog = await response.json();
    const city = panel.querySelector('.climate');
    const rows = panel.querySelector('.buildings');
    const apply = panel.querySelector('.apply-loads');
    const download = panel.querySelector('.download-loads');
    const status = panel.querySelector('[role=status]');
    const year = document.getElementById('year');
    const totals = panel.querySelector('.estimate-totals');
    const notice = document.createElement('p');
    notice.className = 'study-summary summary-warning';
    notice.setAttribute('role', 'status');
    panel.after(notice);
    const circuit = panel.querySelector('.circuit-meters');
    const source = panel.querySelector('template');
    let bytes, estimates, installed, revision = 0;
    for (const [id, {zone}] of Object.entries(catalog.cities)) {
        city.add(new Option(id.replace(/([a-z])([A-Z])/g, '$1 $2') + ' · ' + zone, id));
    }
    city.value = 'Chicago';
    function addRow(name) {
        const row = source.content.firstElementChild.cloneNode(true);
        const meter = row.querySelector('.meter');
        const kind = row.querySelector('.kind');
        const unit = row.querySelector('.unit');
        const size = row.querySelector('.size');
        for (const type of catalog.types) kind.add(new Option(type.label, type.id));
        // Keep user-entered names and sizes when switching building types.
        function setDefaults() {
            const type = catalog.types[kind.selectedIndex];
            if (!name && !meter.dataset.edited) {
                const other = new Set([...rows.querySelectorAll('.meter')].filter(m => m !== meter).map(m => m.value.toLowerCase()));
                const base = type.id.toLowerCase();
                meter.value = base;
                for (let i = 2; other.has(meter.value); i++) meter.value = base + '_' + i;
            }
            if (!size.dataset.edited && unit.value === 'area') size.value = type.area;
        }
        meter.value = name || '';
        meter.oninput = () => meter.dataset.edited = 'yes';
        size.oninput = () => size.dataset.edited = 'yes';
        kind.onchange = setDefaults;
        unit.onchange = () => {
            // Start in the new units at the same modeled size.
            if (row.estimate) {
                const type = catalog.types[kind.selectedIndex];
                const {peak, energy} = row.estimate;
                const area = energy / catalog.cities[city.value].kwh[kind.selectedIndex] * type.area;
                size.value = Number(({area, energy, peak})[unit.value].toPrecision(8));
            }
            size.dataset.edited = 'yes';
        };
        row.querySelector('button').onclick = () => {
            row.remove();
            update();
        };
        rows.append(row);
        setDefaults();
    }

    function update() {
        apply.disabled = download.disabled = true;
        estimates = null;
        totals.parentElement.hidden = true;
        notice.textContent = installed && document.getElementById('LOAD_CSV')?.files[0] === installed
            ? 'The selected CSV still uses the previous estimates. Choose Use these loads to apply changes.' : '';
        if (!bytes) return;
        status.textContent = '';
        const buildings = [];
        const sum = new Float64Array(hours);
        let energy = 0;
        try {
            for (const row of rows.children) {
                row.querySelector('button').disabled = rows.children.length === 1;
                row.querySelector('small').textContent = '';
                const name = row.querySelector('.meter').value.trim();
                const kind = row.querySelector('.kind').value;
                const unit = row.querySelector('.unit').value;
                const size = Number(row.querySelector('.size').value);
                const profile = estimateBuilding(bytes, catalog, city.value, Number(year.value), {kind, unit, size});
                row.estimate = profile;
                row.querySelector('small').textContent = format(profile.peak) + ' kW peak · ' + format(profile.energy) + ' kWh/yr';
                buildings.push({name, kw: profile.kw});
                energy += profile.energy;
                for (let i = 0; i < hours; i++) sum[i] += profile.kw[i];
            }
            validateMeters(buildings.map(b => b.name));
            const peak = Math.max(...sum);
            if (!Number.isFinite(energy)) throw Error('Check the building sizes.');
            totals.textContent = format(peak) + ' kW coincident peak · ' + format(energy) + ' kWh in ' + year.value + ' before growth';
            showShape(panel.querySelector('svg'), sum, Number(year.value));
            totals.parentElement.hidden = false;
            estimates = buildings;
            apply.disabled = download.disabled = false;
        } catch (error) {
            status.textContent = error.message;
        }
    }

    async function loadClimate() {
        const ticket = ++revision;
        bytes = null;
        update();
        for (const row of rows.children) {
            row.estimate = null;
            row.querySelector('small').textContent = '';
        }
        status.textContent = 'Loading local profiles…';
        try {
            const response = await fetch(folder + city.value + '.bin');
            if (!response.ok) throw Error();
            const data = await response.arrayBuffer();
            if (ticket !== revision) return;
            if (data.byteLength !== catalog.types.length * hours * 2) throw Error();
            bytes = data;
            update();
        } catch {
            if (ticket === revision) status.textContent = 'Could not load this climate. Reopen the estimator to retry or upload a CSV.';
        }
    }

    function file() {
        const csv = new File([buildingCsv(estimates)], 'estimated-' + city.value + '-' + year.value + '.csv', {type: 'text/csv'});
        if (csv.size > 16 * 1024 * 1024) throw Error('The estimated CSV exceeds the 16 MB upload limit. Use fewer meters.');
        return csv;
    }
    apply.onclick = () => {
        try {
            const saved = document.getElementById('LOAD_CSV_NAME');
            const previous = saved || document.getElementById('LOAD_CSV');
            if (previous.value && !confirm('Replace the current load file with these estimates? Check the circuit and critical loads afterward.')) return;
            const transfer = new DataTransfer();
            transfer.items.add(file());
            if (saved) saved.closest('.chunk').querySelector('button.remove-btn').click();
            const picker = document.getElementById('LOAD_CSV');
            picker.files = transfer.files;
            installed = picker.files[0];
            notice.textContent = '';
            picker.dispatchEvent(new Event('change', {bubbles: true}));
            status.textContent = 'Selected ' + installed.name + '. Match the meter names in the wizard or uploaded circuit.';
        } catch (error) {
            status.textContent = error.message;
        }
    };
    download.onclick = () => {
        try {
            const csv = file();
            const link = document.createElement('a');
            link.href = URL.createObjectURL(csv);
            link.download = csv.name;
            link.click();
            setTimeout(() => URL.revokeObjectURL(link.href), 30000);
        } catch (error) {
            status.textContent = error.message;
        }
    };
    rows.oninput = event => { if (event.target.tagName === 'INPUT') update(); };
    rows.onchange = update;
    city.onchange = loadClimate;
    const clearSelection = () => {
        installed = null;
        notice.textContent = status.textContent = '';
    };
    document.addEventListener('change', event => {
        if (event.target.id === 'LOAD_CSV' && event.target.files[0] !== installed) clearSelection();
    });
    document.addEventListener('click', event => {
        if (event.target.closest('#csvLoadParserView button.remove-btn')) clearSelection();
    });
    year.addEventListener('input', update);
    year.addEventListener('change', update);
    panel.querySelector('.add-building').onclick = () => {
        addRow();
        update();
        rows.lastElementChild.querySelector('.meter').select();
    };
    function showCircuit() {
        circuit.hidden = !window.circuitVersion || !window.loadsList?.length;
    }
    circuit.onclick = () => {
        if (!window.circuitVersion || !window.loadsList?.length) return;
        if (!confirm('Replace these estimator rows with the circuit meter names? Choose a type and size for each.')) return;
        rows.replaceChildren();
        for (const meter of window.loadsList) addRow(meter);
        update();
    };
    new MutationObserver(showCircuit).observe(document.getElementById('critLoads'), {childList: true});
    showCircuit();
    panel.addEventListener('toggle', () => { if (panel.open && !bytes) loadClimate(); });
    panel.querySelector('.estimate-controls').hidden = false;
    addRow();
    await loadClimate();
}
