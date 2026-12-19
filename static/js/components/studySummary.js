import { drawDuration, watchAdditional } from './loadPreview.js';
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

// Use only the requested meters. Exports offset imports in the same hour,
// but an export-only meter contributes zero to the sum of demand peaks.
export function meterDemand(loads, selected, growth = 0, specific = {}, additional) {
    if (!selected.length) return null;
    const validRate = rate => Number.isFinite(rate) && rate >= -100;
    if (!validRate(growth) || !specific || typeof specific !== 'object' || Array.isArray(specific)) return null;
    const hours = new Float64Array(8760);
    const original = growth || Object.keys(specific).length || additional ? new Float64Array(hours.length) : null;
    let sumKw = 0;
    const wanted = new Set(selected.map(meterKey));
    // The solver keys growth by the exact CSV heading, even with aliases.
    const headings = new Set(loads.map(load => load.getProperty('name')));
    if (Object.entries(specific).some(([name, rate]) => !headings.has(name) || !validRate(rate))) return null;
    if (additional && (!headings.has(additional.meter) || additional.values?.length !== hours.length)) return null;
    for (const load of loads) {
        const name = load.getProperty('name');
        if (!wanted.delete(meterKey(name))) continue;
        const profile = load.getProperty('loadProfile');
        const rate = Object.hasOwn(specific, name) ? specific[name] : 0;
        const extra = additional?.meter === name ? additional.values : null;
        let meterPeak = 0;
        for (let i = 0; i < hours.length; i++) {
            if (original) original[i] += profile[i];
            // Match apply_load_growth: neither growth rate scales the additional profile.
            const kw = profile[i] * (1 + growth / 100) * (1 + rate / 100) + (extra ? extra[i] : 0);
            hours[i] += kw;
            if (kw > meterPeak) meterPeak = kw;
        }
        sumKw += meterPeak;
    }
    if (wanted.size || !Number.isFinite(sumKw)) return null;
    let peak = 0;
    let originalPeakKw = 0;
    for (let i = 0; i < hours.length; i++) {
        if (!Number.isFinite(hours[i])) return null;
        hours[i] = Math.max(hours[i], 0);
        if (hours[i] > hours[peak]) peak = i;
        if (original) originalPeakKw = Math.max(originalPeakKw, original[i]);
    }
    return {hours, peak, peakKw: hours[peak], sumKw, originalPeakKw: original ? originalPeakKw : null};
}

// First coincident peak and a complete window, including at year boundaries.
// REopt applies this rule independently to each island's critical load.
function sizingEnergy({hours, peak}, duration) {
    const start = Math.min(hours.length - duration, Math.max(0, peak - Math.floor(duration / 2)));
    return hours.subarray(start, start + duration).reduce((a, b) => a + b, 0);
}

export function criticalWindow(loads, selected, duration, growth = 0, specific = {}, additional) {
    if (!Number.isInteger(duration) || duration < 1 || duration > 8760) return null;
    const data = meterDemand(loads, selected, growth, specific, additional);
    return data && {peakKw: data.peakKw, kwh: sizingEnergy(data, duration)};
}

// A sustained load can consume more fuel than the window around peak kW.
// Test every start, wrapping at New Year as in the hourly outage replay.
function energyWindows(data, duration) {
    if (!data || !Number.isInteger(duration) || duration < 1 || duration > data.hours.length) return null;
    const {hours} = data;
    const sizingKwh = sizingEnergy(data, duration);
    let sum = hours.subarray(0, duration).reduce((a, b) => a + b, 0);
    let highestKwh = Math.max(sum, sizingKwh);
    for (let start = 1; start < hours.length; start++) {
        sum += hours[(start + duration - 1) % hours.length] - hours[start - 1];
        highestKwh = Math.max(highestKwh, sum);
    }
    return Number.isFinite(highestKwh) ? {duration, sizingKwh, highestKwh} : null;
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

// A large installed unit can be intentional. Ask for a units check without
// constraining equipment sizing or mistaking the limit on new builds for a rating.
export function equipmentChecks(ratings, peakKw) {
    if (!(peakKw > 0)) return [];
    const checks = [];
    for (const {name, type, kw, kwh} of ratings) {
        if (!Number.isFinite(kw)) continue;
        if (type === 'storage' && Number.isFinite(kwh) && ((kw === 0) !== (kwh === 0))) {
            checks.push(`${name} has ${format.format(kw)} kW and ${format.format(kwh)} kWh`);
        } else if (kw >= 10 * peakKw) {
            checks.push(`${name} is rated ${format.format(kw)} kW (${format.format(kw / peakKw)}× site peak)`);
        }
    }
    return checks;
}

function describeMeters(loads, names, site, problem, additional) {
    if (!loads) return show('load-summary', '');
    const info = [`${loads.length} CSV ${loads.length === 1 ? 'meter' : 'meters'} · 8,760 hours`];
    const {missing, extra} = names ? meterMatches(loads, names) : {missing: [], extra: []};
    if (names) info.push(`${names.length - missing.length} of ${names.length} circuit loads matched`);
    if (missing.length) {
        const rest = missing.length > 5 ? ` and ${missing.length - 5} more` : '';
        info.push(`Missing profiles for ${missing.slice(0, 5).join(', ')}${rest}`);
    }
    if (extra.length) info.push(`${extra.length} unused CSV ${extra.length === 1 ? 'column' : 'columns'}`);
    if (problem) info.push(problem);
    if (!problem && !site && !missing.length) info.push('Check meter profiles and load growth settings.');
    const checks = site && names ? equipmentChecks(window.circuitInventory?.ratings ?? [], site.peakKw) : [];
    if (site) {
        if (!names) info.push('All CSV meters');
        info.push(format.format(site.peakKw) + ' kW coincident peak vs ' + format.format(site.sumKw) + ' kW sum of meter peaks');
        if (site.originalPeakKw !== null) info.push(format.format(site.originalPeakKw) + ' kW peak before adjustments');
        if (additional) info.push(extra.includes(additional.meter)
            ? 'Additional loadshape is on an unused meter'
            : 'Includes additional loadshape on ' + additional.meter);
        if (checks.length) info.push('Check equipment units. ' + checks.slice(0, 3).join(' · ')
            + (checks.length > 3 ? ` and ${checks.length - 3} more` : ''));
    }
    show('load-summary', info.join(' · '), !site || checks.length > 0 || extra.includes(additional?.meter));
}

function describeDemand(loads, names, selected, growth, specific, problem, additional) {
    if (!names) return show('critical-summary', '');
    const count = `${selected.length} of ${names.length} critical`;
    if (!selected.length || !loads) return show('critical-summary', count);
    if (problem) return show('critical-summary', count + ' · ' + problem, true);
    if (!specific || !Number.isFinite(growth)) return show('critical-summary', count + ' · Check meter growth settings.', true);
    const duration = Number(byId('outageDuration').value);
    const data = criticalWindow(loads, selected, duration, growth, specific, additional);
    const adjustments = [];
    if (growth || Object.keys(specific).length) adjustments.push('load growth');
    if (additional && selected.some(name => meterKey(name) === meterKey(additional.meter))) {
        adjustments.push('the additional loadshape');
    }
    if (!data) return show('critical-summary', count + ' · Check meter profiles, growth and outage duration.', true);
    const energy = data.kwh >= 1000 ? format.format(data.kwh / 1000) + ' MWh' : format.format(data.kwh) + ' kWh';
    show('critical-summary', `${count} · ${format.format(data.peakKw)} kW coincident peak · ${energy} in the ${duration}-hour window around that peak.`
        + (adjustments.length ? ' Includes ' + adjustments.join(' and ') + '.' : ''));
}

function activeLayout(saved) {
    const old = byId('oldPartitionDiv');
    return old && old.style.display !== 'none' ? saved : window.previewedMicrogrids;
}

export function islandDemand(islands, loads, selected, growth, specific, ratings, additional, targets) {
    const critical = new Set(selected.map(meterKey));
    const generators = new Set(ratings.filter(asset => asset.type === 'generator' && asset.kw > 0)
        .map(asset => meterKey(asset.name)));
    return Object.entries(islands).map(([name, island]) => {
        const members = island.loads.filter(load => critical.has(meterKey(load)));
        const demand = meterDemand(loads, members, growth, specific, additional);
        const existing = island.gen_obs_existing?.some(id => generators.has(meterKey(id))) ?? false;
        const duration = targets?.overrides?.[name]?.reopt_inputs?.outageDuration ?? targets?.duration;
        return {name, peakKw: demand?.peakKw, existing, ...energyWindows(demand, duration)};
    });
}

function describeUpgrades(saved) {
    const islands = activeLayout(saved);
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

export function initializeStudySummary(inData, fetchProject = fetch) {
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
    const profile = watchAdditional(() => fetchProject('/rfile/' + encodeURIComponent(inData.MODEL_DIR)
        + '/additional_loadshape.csv'), refreshDemand);
    byId('load-duration')?.addEventListener('toggle', refreshDemand);
    function refreshDemand() {
        if (pending) return;
        pending = true;
        requestAnimationFrame(() => {
            pending = false;
            const loads = window.csvLoadParser.getLoads();
            const names = window.circuitVersion ? window.loadsList : null;
            filter.hidden = filter.disabled || !names || names.length < 2;
            const growth = Number(byId('LOAD_GROWTH_PERCENT').value.trim() || NaN);
            let specific;
            try {
                specific = JSON.parse(byId('LOAD_GROWTH_SPECIFIC').value.trim() || '{}');
            } catch {
                specific = null;
            }
            const {problem, additional} = profile();
            const selected = getTickedCriticalLoads();
            const meters = names ?? loads?.map(load => load.getProperty('name'));
            const site = loads && !problem && meterDemand(loads, meters, growth, specific, additional);
            describeMeters(loads, names, site, problem, additional);
            drawDuration(site);
            describeDemand(loads, names, selected, growth, specific, problem, additional);
            // Recalculate windows on changes to layout, demand or targets. Tank edits reuse them.
            const layout = activeLayout(inData.MICROGRIDS);
            const detail = site && names && layout
                ? islandDemand(layout, loads, selected, growth, specific, window.circuitInventory?.ratings ?? [], additional, {
                    duration: Number(byId('outageDuration').value),
                    overrides: window.reoptParametersModel.getExportData()
                }) : [];
            document.dispatchEvent(new CustomEvent('islanddemand', {detail}));
        });
    }
    function describeCircuit() {
        const inventory = window.circuitVersion && window.circuitInventory;
        show('electrical-check', inventory?.snapshot?.text || '', !!inventory?.snapshot?.warning);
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
        const islands = activeLayout(inData.MICROGRIDS);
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
    document.addEventListener('partitionschanged', refreshDemand);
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
    for (const field of document.querySelectorAll('#outageDuration, #LOAD_GROWTH_PERCENT, #LOAD_GROWTH_SPECIFIC')) {
        field.addEventListener('input', refreshDemand);
        field.addEventListener('change', refreshDemand);
    }
    document.addEventListener('partitionschanged', refreshCosts);
    for (const id of ['singlePhaseRelayCost', 'threePhaseRelayCost', 'reoptParametersMVC']) {
        byId(id).addEventListener('input', refreshCosts);
        byId(id).addEventListener('change', refreshCosts);
    }
    const overrides = byId('reoptParametersMVC');
    overrides.addEventListener('change', refreshDemand);
    new MutationObserver(() => {
        refreshCosts();
        refreshDemand();
    }).observe(overrides, {childList: true, subtree: true});
    refreshDemand();
    refreshCosts();
}
