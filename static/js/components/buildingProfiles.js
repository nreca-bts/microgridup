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

// Only columns associated with the previously applied recipe are replaceable.
// Treat uploads as measured even if their filenames look like our downloads.
export function measuredMeters(loads, recipe) {
    const estimated = new Set(recipe?.buildings.map(b => b.name.toLowerCase()));
    return loads.filter(load => !estimated.has(load.getProperty('name').toLowerCase()));
}

export function buildingCsv(buildings, measured = [], source = []) {
    const existing = measured.map(load => load.getProperty('name'));
    const names = [...existing, ...buildings.map(b => b.name)];
    validateMeters(names);
    const columns = existing.map(name => source[0]?.indexOf(name));
    const message = 'Could not preserve the selected readings. Check the load CSV.';
    if (existing.length && (source.length !== hours + 1 || columns.some(index => !(index >= 0)))) throw Error(message);
    const profiles = measured.map(load => load.getProperty('loadProfile'));
    const lines = [['hour', ...names].join(',')];
    for (let i = 0; i < hours; i++) {
        // Keep the original numeric text, including all significant digits.
        const readings = columns.map((col, j) => {
            const cell = source[i + 1][col];
            if (!cell?.trim() || /[\r\n]/.test(cell) || Number(cell) !== profiles[j][i]) throw Error(message);
            return cell;
        });
        lines.push([i + 1, ...readings, ...buildings.map(b => Number(b.kw[i].toPrecision(9)))].join(','));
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
    const max = Math.max(...days[0], ...days[1]) || 1;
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
    const applied = document.getElementById('BUILDING_ESTIMATES');
    const keep = panel.querySelector('.keep-meters');
    const parser = window.csvLoadParser;
    const previous = () => applied.value ? JSON.parse(applied.value) : null;
    const initial = panel.pendingEstimates ?? previous();
    let bytes, estimates, measured = [], revision = 0;
    for (const [id, {zone}] of Object.entries(catalog.cities)) {
        city.add(new Option(id.replace(/([a-z])([A-Z])/g, '$1 $2') + ' · ' + zone, id));
    }
    city.value = initial?.city ?? 'Chicago';
    keep.checked = initial?.keep ?? true;
    function addRow(name, saved) {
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
        if (saved) {
            kind.value = saved.kind;
            unit.value = saved.unit;
            size.value = saved.size;
            size.dataset.edited = 'yes';
        }
    }

    function definition(row) {
        return {name: row.querySelector('.meter').value.trim(), kind: row.querySelector('.kind').value,
            unit: row.querySelector('.unit').value, size: row.querySelector('.size').value};
    }
    panel.captureDraft = () => ({city: city.value, keep: keep.checked, buildings: Array.from(rows.children, definition)});
    function settings() {
        return {city: city.value, year: Number(year.value), buildings: Array.from(rows.children, row => {
            const item = definition(row);
            return {...item, size: Number(item.size)};
        })};
    }
    function preserving() {
        return keep.checked ? measured : [];
    }
    function update() {
        apply.disabled = download.disabled = true;
        estimates = null;
        totals.parentElement.hidden = true;
        const saved = previous();
        const next = settings();
        const changed = saved && (saved.year !== next.year || saved.city !== next.city ||
            saved.buildings.length !== next.buildings.length || next.buildings.some((item, i) =>
                Object.keys(item).some(key => item[key] !== saved.buildings[i][key])) || (measured.length && !keep.checked));
        notice.textContent = changed ? 'The selected CSV still uses the previous estimates. Choose Use these loads to apply changes.' : '';
        if (!bytes) return;
        status.textContent = '';
        const buildings = [];
        const sum = new Float64Array(hours);
        let energy = 0;
        try {
            const selected = document.querySelector('#LOAD_CSV, #LOAD_CSV_NAME')?.value;
            if (selected && !parser.getLoads()) throw Error('Waiting for valid hourly readings. Check the load CSV or remove it.');
            const existing = preserving();
            for (const load of existing) {
                const kw = load.getProperty('loadProfile');
                for (let i = 0; i < hours; i++) sum[i] += kw[i];
            }
            for (const [index, item] of next.buildings.entries()) {
                const row = rows.children[index];
                row.querySelector('button').disabled = rows.children.length === 1;
                row.querySelector('small').textContent = '';
                const profile = estimateBuilding(bytes, catalog, next.city, next.year, item);
                row.estimate = profile;
                row.querySelector('small').textContent = format(profile.peak) + ' kW peak · ' + format(profile.energy) + ' kWh/yr';
                buildings.push({name: item.name, kw: profile.kw});
                for (let i = 0; i < hours; i++) sum[i] += profile.kw[i];
            }
            validateMeters(buildings.map(b => b.name));
            const kept = new Set(existing.map(load => load.getProperty('name').toLowerCase()));
            const conflict = buildings.find(b => kept.has(b.name.toLowerCase()));
            if (conflict) throw Error('“' + conflict.name + '” is already in the CSV. Choose a different meter to keep the existing readings.');
            for (let i = 0; i < hours; i++) {
                sum[i] = Math.max(sum[i], 0);
                energy += sum[i];
            }
            const peak = Math.max(...sum);
            if (!Number.isFinite(energy)) throw Error('Check the building sizes.');
            totals.textContent = (existing.length ? existing.length + ' kept + ' + buildings.length + ' estimated · ' : '')
                + format(peak) + ' kW coincident peak · ' + format(energy) + ' kWh in ' + year.value + ' before growth';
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

    async function file() {
        const snapshot = estimates;
        const existing = preserving();
        let source;
        if (existing.length) {
            const text = await parser.sourceFile.text();
            if (snapshot !== estimates) throw Error('The selected loads changed. Try again.');
            const parsed = Papa.parse(text.trimEnd(), {delimiter: ','});
            if (parsed.errors.length) throw Error('Could not read the original CSV. Check the selected readings.');
            source = parsed.data;
        }
        const csv = new File([buildingCsv(snapshot, existing, source)], 'estimated-' + city.value + '-' + year.value + '.csv', {type: 'text/csv'});
        if (csv.size > 16 * 1024 * 1024) throw Error('The estimated CSV exceeds the 16 MB upload limit. Use fewer meters.');
        return csv;
    }
    apply.onclick = async () => {
        try {
            const saved = document.getElementById('LOAD_CSV_NAME');
            const selected = saved || document.getElementById('LOAD_CSV');
            const message = preserving().length ? 'Keep the existing CSV meters and apply these estimates?'
                : 'Replace the entire current load file with these estimates?';
            if (selected.value && !confirm(message + ' Check the circuit and critical loads afterward.')) return;
            const recipe = JSON.stringify(settings());
            const transfer = new DataTransfer();
            transfer.items.add(await file());
            if (saved) saved.closest('.chunk').querySelector('button.remove-btn').click();
            const picker = document.getElementById('LOAD_CSV');
            picker.files = transfer.files;
            picker.dispatchEvent(new Event('change', {bubbles: true}));
            applied.value = recipe;
            applied.dispatchEvent(new Event('change'));
            notice.textContent = '';
        } catch (error) {
            status.textContent = error.message;
        }
    };
    download.onclick = async () => {
        try {
            const csv = await file();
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
    year.addEventListener('input', update);
    year.addEventListener('change', update);
    panel.querySelector('.add-building').onclick = () => {
        addRow();
        update();
        rows.lastElementChild.querySelector('.meter').select();
    };
    function missing() {
        const names = new Set(preserving().map(load => load.getProperty('name').toLowerCase()));
        return window.loadsList.filter(name => !names.has(name.toLowerCase()));
    }
    function showCircuit() {
        circuit.hidden = !window.circuitVersion || !window.loadsList?.length;
        circuit.textContent = preserving().length && missing().length ? 'Estimate missing meters' : 'Use circuit meter names';
    }
    circuit.onclick = () => {
        if (!window.circuitVersion || !window.loadsList?.length) return;
        const unmatched = missing();
        const fill = preserving().length && unmatched.length;
        const names = fill ? unmatched : window.loadsList;
        const message = fill ? 'Keep existing readings and set up ' + names.length + (names.length === 1 ? ' estimate?' : ' estimates?')
            : 'Replace these estimator rows with all circuit meter names? Applying them will replace the entire CSV.';
        if (!confirm(message)) return;
        const current = new Map(Array.from(rows.children, definition).map(item => [item.name.toLowerCase(), item]));
        if (!fill) keep.checked = false;
        rows.replaceChildren();
        for (const name of names) addRow(name, current.get(name.toLowerCase()));
        update();
    };
    keep.onchange = () => { showCircuit(); update(); };
    function syncMeters() {
        // A new upload should keep its readings by default, even after the
        // user previously chose to replace all meters in a different CSV.
        if (!parser.getLoads()) keep.checked = true;
        measured = measuredMeters(parser.getLoads() ?? [], previous());
        keep.parentElement.hidden = !measured.length;
        keep.nextElementSibling.textContent = 'Keep ' + measured.length + ' existing CSV meter' + (measured.length === 1 ? '' : 's');
        showCircuit();
        update();
    }
    new MutationObserver(showCircuit).observe(document.getElementById('critLoads'), {childList: true});
    parser.addObserver({handleParsedCsv: syncMeters});
    panel.addEventListener('toggle', () => { if (panel.open && !bytes) loadClimate(); });
    panel.querySelector('.estimate-controls').hidden = false;
    if (initial?.buildings?.length) {
        for (const saved of initial.buildings) addRow(saved.name, saved);
    } else addRow();
    syncMeters();
    await loadClimate();
}
