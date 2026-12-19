import { getTickedCriticalLoads } from './partitionChecks.js';

// Match Python's casefold equivalences (e.g. Straße and STRASSE). Unicode
// uppercasing expands ß but must leave the distinct dotless i alone.
function meterKey(name) {
    return name.toLowerCase().replace(/[^\u0131]+/g, part => part.toUpperCase());
}

export function meterMatches(loads, circuitNames) {
    const meters = loads.map(load => load.getProperty('name'));
    const headings = new Set(meters.map(meterKey));
    const circuit = new Set(circuitNames.map(meterKey));
    return {
        missing: circuitNames.filter(name => !headings.has(meterKey(name))),
        extra: meters.filter(name => !circuit.has(meterKey(name)))
    };
}

// First coincident peak and a complete window, including at year boundaries.
// REopt applies this rule independently to each island's critical load.
export function criticalWindow(loads, selected, duration, growth = 0, specific = {}) {
    if (!Number.isInteger(duration) || duration < 1 || duration > 8760 || !selected.length) return null;
    const validRate = rate => Number.isFinite(rate) && rate >= -100;
    if (!validRate(growth) || !specific || typeof specific !== 'object' || Array.isArray(specific)) return null;
    const hours = new Float64Array(8760);
    const wanted = new Set(selected.map(meterKey));
    // The solver keys growth by the exact CSV heading, even with aliases.
    const headings = new Set(loads.map(load => load.getProperty('name')));
    if (Object.entries(specific).some(([name, rate]) => !headings.has(name) || !validRate(rate))) return null;
    for (const load of loads) {
        const name = load.getProperty('name');
        if (!wanted.delete(meterKey(name))) continue;
        const profile = load.getProperty('loadProfile');
        const rate = Object.hasOwn(specific, name) ? specific[name] : 0;
        const scale = (1 + growth / 100) * (1 + rate / 100);
        for (let i = 0; i < hours.length; i++) hours[i] += profile[i] * scale;
    }
    if (wanted.size) return null;
    let peak = 0;
    for (let i = 0; i < hours.length; i++) {
        if (!Number.isFinite(hours[i])) return null;
        hours[i] = Math.max(hours[i], 0);
        if (hours[i] > hours[peak]) peak = i;
    }
    const start = Math.min(hours.length - duration, Math.max(0, peak - Math.floor(duration / 2)));
    return {peakKw: hours[peak], kwh: hours.subarray(start, start + duration).reduce((a, b) => a + b, 0)};
}

// Include all loads inside each boundary, even those shed during the outage.
// The server supplies the report's service counts and fixed cost assumptions.
export function upgradeEstimate(islands, services, prices, overrides = {}) {
    const count = Object.keys(islands).length;
    const fixed = count * (services.design + services.controls + services.switch);
    let equipment = 0;
    let meters = 0;
    let relays = 0;
    for (const [id, island] of Object.entries(islands)) {
        const settings = overrides[id] ?? {};
        const ami = Number(settings.singlePhaseRelayCost ?? prices.singlePhaseRelayCost);
        const relay = Number(settings.threePhaseRelayCost ?? prices.threePhaseRelayCost);
        if (![ami, relay].every(price => Number.isFinite(price) && price >= 0)) return null;
        for (const name of island.loads) {
            const counts = services.counts[name.toLowerCase()];
            if (!Array.isArray(counts) || counts.length !== 2 || !counts.every(n => Number.isInteger(n) && n >= 0)) return null;
            meters += counts[0];
            relays += counts[1];
            equipment += Math.round(counts[0] * ami * 100) + Math.round(counts[1] * relay * 100);
        }
    }
    return {count, fixed, meters, relays, equipment: equipment / 100};
}

const format = new Intl.NumberFormat('en-US', {maximumFractionDigits: 1});
const dollars = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', maximumFractionDigits: 0});
const byId = id => document.getElementById(id);
function show(id, text, warning = false) {
    const output = byId(id);
    if (!output) return;
    if (output.textContent !== text) output.textContent = text;
    output.classList.toggle('summary-warning', warning);
}

function describeMeters(loads, names) {
    if (!loads) return show('load-summary', '');
    const info = [`${loads.length} CSV ${loads.length === 1 ? 'meter' : 'meters'} · 8,760 hours`];
    if (!names) return show('load-summary', info[0]);
    const {missing, extra} = meterMatches(loads, names);
    info.push(`${names.length - missing.length} of ${names.length} circuit loads matched`);
    if (missing.length) {
        const rest = missing.length > 5 ? ` and ${missing.length - 5} more` : '';
        info.push(`Missing profiles for ${missing.slice(0, 5).join(', ')}${rest}`);
    }
    if (extra.length) info.push(`${extra.length} unused CSV ${extra.length === 1 ? 'column' : 'columns'}`);
    show('load-summary', info.join(' · '), missing.length > 0);
}

function describeDemand(loads, names) {
    if (!names) return show('critical-summary', '');
    const selected = getTickedCriticalLoads();
    const count = `${selected.length} of ${names.length} critical`;
    if (!selected.length || !loads) return show('critical-summary', count);
    let specific;
    try {
        specific = JSON.parse(byId('LOAD_GROWTH_SPECIFIC').value.trim() || '{}');
    } catch {
        return show('critical-summary', count + ' · Check meter growth settings.', true);
    }
    const duration = Number(byId('outageDuration').value);
    const growth = Number(byId('LOAD_GROWTH_PERCENT').value);
    const data = criticalWindow(loads, selected, duration, growth, specific);
    if (!data) return show('critical-summary', count + ' · Check meter profiles, growth and outage duration.', true);
    const energy = data.kwh >= 1000 ? format.format(data.kwh / 1000) + ' MWh' : format.format(data.kwh) + ' kWh';
    const extra = document.querySelector('[name=ADDITIONAL_LOADSHAPE]')?.files?.length
        || document.querySelector('[name=ADDITIONAL_LOADSHAPE_NAME]:checked');
    const adjusted = growth || Object.keys(specific).length ? ' Includes load growth.' : '';
    show('critical-summary', `${count} · ${format.format(data.peakKw)} kW coincident peak · ${energy} in the ${duration}-hour window around that peak.`
        + adjusted + (extra ? ' Excludes the additional loadshape.' : ''));
}

function describeUpgrades(saved) {
    const old = byId('oldPartitionDiv');
    const islands = old && old.style.display !== 'none' ? saved : window.previewedMicrogrids;
    if (!islands || !window.circuitVersion || !window.circuitServices) return show('cost-summary', '');
    const prices = {
        singlePhaseRelayCost: byId('singlePhaseRelayCost').value || NaN,
        threePhaseRelayCost: byId('threePhaseRelayCost').value || NaN
    };
    const costs = upgradeEstimate(islands, window.circuitServices, prices, window.reoptParametersModel.getExportData());
    if (!costs || document.querySelector('#reoptParametersMVC .caution')) {
        return show('cost-summary', 'Check service counts, relay prices and overrides to estimate upgrade costs.', true);
    }
    const {count, fixed, equipment, meters, relays} = costs;
    show('cost-summary', `${count} ${count === 1 ? 'island' : 'islands'} · ${dollars.format(fixed)} design, controls and switches + `
        + `${dollars.format(equipment)} for ${meters} AMI ${meters === 1 ? 'meter' : 'meters'} and ${relays} ${relays === 1 ? 'relay' : 'relays'} `
        + `= ${dollars.format(fixed + equipment)} before generation and storage.`);
}

export function initializeStudySummary(inData) {
    const filter = byId('meter-filter');
    const region = byId('critLoads');
    function filterMeters() {
        const search = meterKey(filter.value.trim());
        let matches = 0;
        for (const label of region.querySelectorAll('#criticalLoadsSelect label')) {
            const visible = meterKey(label.textContent).includes(search);
            label.style.display = visible ? 'inline-block' : 'none';
            if (visible) matches++;
        }
        const button = region.querySelector('button');
        if (button) button.textContent = search ? `Select matching (${matches})` : 'Select All';
    }
    filter.addEventListener('input', filterMeters);
    // Select All may dispatch hundreds of changes in succession. Recompute
    // profiles once per frame and only for inputs affecting critical demand.
    let pending = false;
    function refreshDemand() {
        if (pending) return;
        pending = true;
        requestAnimationFrame(() => {
            pending = false;
            const loads = window.csvLoadParser.getLoads();
            const names = window.circuitVersion ? window.loadsList : null;
            filter.hidden = filter.disabled || !names || names.length < 2;
            describeMeters(loads, names);
            describeDemand(loads, names);
        });
    }
    function describeCircuit() {
        const inventory = window.circuitVersion && window.circuitInventory;
        if (!inventory) return show('circuit-summary', '');
        const {location, assets} = inventory;
        const place = location ? 'Bus ' + location.name + ' at ' + Number(location.latitude).toFixed(5)
            + ', ' + Number(location.longitude).toFixed(5) : 'Check bus locations';
        const names = assets.slice(0, 6).join(', ') || 'none';
        const more = assets.length > 6 ? ' and ' + (assets.length - 6) + ' more' : '';
        show('circuit-summary', place + ' · Existing equipment · ' + names + more);
    }
    const refreshCosts = () => describeUpgrades(inData.MICROGRIDS);
    function describeIslands() {
        const old = byId('oldPartitionDiv');
        const islands = old && old.style.display !== 'none' ? inData.MICROGRIDS : window.previewedMicrogrids;
        const summary = byId('island-summary');
        summary.replaceChildren();
        if (!islands) return;
        const critical = new Set(getTickedCriticalLoads().map(meterKey));
        for (const [name, island] of Object.entries(islands)) {
            const members = island.loads.filter(load => critical.has(meterKey(load)));
            const details = document.createElement('details');
            const title = document.createElement('summary');
            title.textContent = name + ' · ' + members.length + ' critical of ' + island.loads.length + ' loads · Switch '
                + [island.switch].flat().join(', ') + ' · Bus ' + island.gen_bus;
            const assets = document.createElement('p');
            assets.textContent = 'Existing equipment · ' + (island.gen_obs_existing?.join(', ') || 'none');
            const roster = document.createElement('p');
            roster.textContent = 'Critical loads · ' + (members.join(', ') || 'none');
            const other = document.createElement('p');
            other.textContent = 'Other loads · ' + (island.loads.filter(load => !critical.has(meterKey(load))).join(', ') || 'none');
            details.append(title, assets, roster, other);
            summary.append(details);
        }
    }
    document.addEventListener('partitionschanged', describeIslands);
    region.addEventListener('change', describeIslands);
    describeCircuit();
    describeIslands();
    new MutationObserver(() => {
        filter.value = '';
        describeCircuit();
        describeIslands();
        refreshDemand();
        refreshCosts();
    }).observe(region, {childList: true});
    window.csvLoadParser.addObserver({handleParsedCsv: refreshDemand});
    region.addEventListener('change', refreshDemand);
    for (const field of document.querySelectorAll('#outageDuration, #LOAD_GROWTH_PERCENT, #LOAD_GROWTH_SPECIFIC, [name=ADDITIONAL_LOADSHAPE], [name=ADDITIONAL_LOADSHAPE_NAME]')) {
        field.addEventListener('input', refreshDemand);
        field.addEventListener('change', refreshDemand);
    }
    document.addEventListener('partitionschanged', refreshCosts);
    for (const id of ['singlePhaseRelayCost', 'threePhaseRelayCost', 'reoptParametersMVC']) {
        byId(id).addEventListener('input', refreshCosts);
        byId(id).addEventListener('change', refreshCosts);
    }
    new MutationObserver(refreshCosts).observe(byId('reoptParametersMVC'), {childList: true, subtree: true});
    refreshDemand();
    refreshCosts();
}
