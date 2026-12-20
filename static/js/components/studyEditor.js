import { displayPercent } from './reoptParameters/view.js';

// Fuel is an inventory limit, independent of whether new generators are allowed.
// The server applies the same rule to the final, resolved microgrid list.
export function fuelAllocation(scope, limit, count, overrides) {
    const tanks = Object.values(overrides).map(item => item.reopt_inputs?.fuelAvailable).filter(value => value !== undefined);
    const reserved = tanks.reduce((total, value) => total + value, 0);
    const remaining = count - tanks.length;
    const site = scope === 'site';
    const over = site && reserved > limit && reserved - limit > reserved * 1e-12;
    const share = site ? (remaining ? Math.max(0, limit - reserved) / remaining : 0) : limit;
    return {reserved, remaining, share, total: reserved + share * remaining, over};
}

const gallons = value => value.toLocaleString('en-US', {maximumFractionDigits: 3}) + ' gal';
const field = id => document.getElementById(id);
const value = id => field(id).value;
const label = id => field(id)?.labels?.[0]?.firstChild?.textContent.trim() || id;

function fuelText(scope, limit, count, allocation) {
    if (!Number.isFinite(limit) || limit < 0) return 'Enter a nonnegative fuel limit in gallons.';
    if (!count) return scope === 'site'
        ? gallons(limit) + ' for the site. Each microgrid gets an equal share after individual tank limits are reserved.'
        : gallons(limit) + ' per microgrid unless overridden. Preview a layout to see the total.';
    const {reserved, remaining, share, total, over} = allocation;
    if (over) return 'Tank limits total ' + gallons(reserved) + ', above the site limit of ' + gallons(limit) + '. Revise the limits or the site inventory.';
    const pieces = [];
    if (count > remaining) pieces.push(gallons(reserved) + ' in individual limits');
    if (remaining) pieces.push(remaining + ' × ' + gallons(share));
    if (scope === 'site' && total < limit - 1e-8) pieces.push(gallons(limit - total) + ' unallocated');
    return gallons(total) + ' allocated across ' + count + (count === 1 ? ' microgrid' : ' microgrids') + ' · ' + pieces.join(' · ');
}

// Same diesel energy yield as microgridup._get_outage_feasibility_diagnostics.
// This conversion says nothing about dispatch, installed capacity or survival.
const kwhPerGallon = 13.105;
export function fuelHours(demand, allocation, overrides, defaults) {
    if (allocation.over) return [];
    const estimates = [];
    for (const {name, peakKw, existing, duration, sizingKwh, highestKwh} of demand) {
        const settings = overrides[name]?.reopt_inputs;
        if (!settings || !Number.isFinite(peakKw) || peakKw <= 0) continue;
        const enabled = settings.fossil ?? defaults.fossil;
        const maximum = settings.dieselMax ?? defaults.dieselMax;
        if (!existing && !(enabled && maximum > 0)) continue;
        const gallons = settings.fuelAvailable ?? allocation.share;
        const hours = gallons * kwhPerGallon / peakKw;
        if (!Number.isFinite(hours) || hours < 0) continue;
        const estimate = {name, peakKw, hours};
        if (duration && Number.isFinite(highestKwh) && Number.isFinite(sizingKwh)) {
            const highest = highestKwh / kwhPerGallon;
            estimate.window = {duration, gallons, sizing: sizingKwh / kwhPerGallon, highest, margin: gallons - highest};
        }
        estimates.push(estimate);
    }
    return estimates;
}

const format = new Intl.NumberFormat('en-US', {maximumFractionDigits: 1});
const display = n => n > 0 && n < 0.1 ? '<0.1' : format.format(n);

function fuelAdvice(estimates) {
    if (!estimates.length) return '';
    const describe = item => `${item.name} ≈ ${display(item.hours)} h at ${display(item.peakKw)} kW`;
    // Keep large layouts compact but always identify the shortest and longest allowances.
    if (estimates.length > 3) estimates = estimates.slice().sort((a, b) => a.hours - b.hours);
    const values = estimates.length <= 3 ? estimates.map(describe).join(' · ')
        : [describe(estimates[0]), describe(estimates.at(-1))].join(' to ');
    return ' Diesel equivalent at constant critical peak (13.1 kWh/gal, assuming sufficient capacity) · ' + values + '.';
}

function renderFuelWindows(estimates) {
    const details = field('fuel-windows');
    if (!details) return; // Older saved Inputs pages have only the peak estimate.
    const rows = estimates.filter(item => item.window);
    details.hidden = !rows.length;
    if (!details.open) return;
    const body = details.querySelector('tbody');
    body.replaceChildren();
    for (const {name, hours, window: {duration, gallons, sizing, highest, margin}} of rows) {
        const tr = body.insertRow();
        const label = document.createElement('th');
        label.scope = 'row';
        label.textContent = name;
        tr.append(label);
        const balance = Math.abs(margin) < 1e-9 ? '0' : (margin < 0 ? '−' : '+') + display(Math.abs(margin));
        for (const text of [duration, display(hours), display(gallons), display(sizing), display(highest), balance]) {
            tr.insertCell().textContent = text;
        }
    }
}

function overrideLines(overrides) {
    const lines = [];
    for (const [name, {reopt_inputs, ...costs}] of Object.entries(overrides)) {
        const values = Object.entries({...reopt_inputs, ...costs}).map(([key, raw]) => {
            const title = label(key);
            const shown = key === 'urdbResponse' ? (raw ? 'custom' : 'blended')
                : title.includes('%') ? displayPercent(raw) + '%' : raw;
            return title + ' = ' + shown;
        });
        if (values.length) lines.push(name + ' · ' + values.join(' · '));
    }
    return lines;
}

// Compare only overridden REopt fields. Local disconnect prices and the split
// of a shared fuel inventory do not prevent the pooled comparison.
export function differentSettings(overrides, defaults, site) {
    const settings = Object.values(overrides).map(item => item.reopt_inputs);
    if (settings.length < 2) return false;
    const keys = new Set(settings.flatMap(item => Object.keys(item)));
    for (const key of keys) {
        if (site && key === 'fuelAvailable') continue;
        const values = settings.map(item => {
            const raw = item[key] ?? defaults.get(key);
            if (['energyCost', 'demandCost'].includes(key) && (item.urdbResponse ?? defaults.get('urdbResponse'))?.trim()) return '';
            if (key === 'urdbResponse') {
                try { return JSON.stringify(JSON.parse(raw)); } catch { return raw?.trim(); }
            }
            return String(raw);
        });
        if (new Set(values).size > 1) return true;
    }
    return false;
}

function review(fuel, overrides) {
    const additions = ['solar', 'battery', 'fossil', 'wind'].filter(id => field(id).checked)
        .map(id => id === 'fossil' ? 'generator' : id);
    const lines = value('FAULTED_LINES').trim();
    const rate = value('urdbResponseSwitch') === 'true' ? 'Custom tariff'
        : '$' + value('energyCost') + '/kWh · $' + value('demandCost') + '/kW-month';
    const entries = [
        field('critical-summary').textContent,
        value('outageDuration') + ' h sizing · ' + (lines ? 'Control test on ' + lines : 'No control test') +
            (value('HISTORICAL_OUTAGES') ? ' · Historical assessment' : ' · No historical assessment'),
        field('cost-summary').textContent,
        'Allowed additions · ' + (additions.join(', ') || 'none'),
        fuel + ' · $' + value('dieselFuelCostGal') + '/gal',
        rate + (value('solarCanExport') === 'true' ? ' · Export credit $' + value('wholesaleCost') + '/kWh' : ' · No exports') +
            (value('solarCanCurtail') === 'true' ? ' · Curtailment allowed' : ' · No curtailment'),
        value('analysisYears') + ' years · ' + value('discountRate') + '% discount · ' + value('omCostEscalator') + '% O&M escalation',
        value('QSTS_STEPS') + ' hourly interconnection steps · ' + value('maxRuntimeSeconds') + ' s REopt timeout' +
            (field('solverTolerance')?.value === '0.15' ? ' · Quick solve (15% gap target)' : ''),
        ...overrideLines(overrides)
    ].filter(Boolean);
    const different = Object.keys(overrides).length > 1 && differentSettings(overrides,
        new FormData(field('techParamForm')), value('fuelScope') === 'site');
    const warning = field('comparison-warning');
    const message = different
        ? 'Microgrids have different REopt settings. The pooled resilience comparison requires matching assumptions and may be skipped.' : '';
    if (warning.textContent !== message) warning.textContent = message;
    const output = field('run-summary');
    const text = entries.join('\n');
    if (output.textContent !== text) output.textContent = text;
}

// Keep tank limits in the same override model as every other island setting.
// Inputs have no form names. Run exports their values exactly once, in mgParameterOverrides.
function renderTanks() {
    const grid = field('tank-fields');
    grid.replaceChildren();
    const overrides = window.reoptParametersModel.getExportData();
    field('tank-limits').hidden = !Object.keys(overrides).length;
    for (const name of Object.keys(overrides)) {
        const parameter = window.reoptParametersModel.getReoptParametersInstance(name).getReoptParameter('Generator:fuel_avail_gal');
        const row = document.createElement('div');
        row.className = 'chunk div--modal';
        const label = document.createElement('label');
        label.textContent = name + ' tank limit (gal)';
        const input = document.createElement('input');
        input.inputMode = 'decimal';
        input.id = label.htmlFor = 'tank-' + grid.childElementCount;
        input.value = parameter.value ?? '';
        const error = document.createElement('span');
        input.addEventListener('input', () => {
            try {
                if (input.value.trim() === '') parameter.unset();
                else parameter.value = Number(input.value);
                error.textContent = '';
                error.classList.remove('caution');
            } catch {
                error.textContent = 'Enter a nonnegative number of gallons up to 1 billion, or leave blank.';
                error.classList.add('caution');
            }
        });
        row.append(label, input, error);
        grid.append(row);
    }
}

export function initializeStudyEditor() {
    const scope = field('fuelScope');
    const limit = field('fuelAvailable');
    const output = field('fuel-summary');
    const overridePanel = field('reoptParametersMVC');
    const getCount = overrides => Object.keys(overrides).length ||
        (field('manualPartitioningContainer').offsetParent ? Number(field('manualPartitioningContainer').dataset.quantity) : 0);
    const getLimit = () => limit.value.trim() ? Number(limit.value) : NaN;
    // Preserve the physical inventory on a scope change when a layout is known.
    scope.addEventListener('change', () => {
        const overrides = window.reoptParametersModel.getExportData();
        const count = getCount(overrides);
        if (!count || !Number.isFinite(getLimit()) || getLimit() < 0) return;
        const toSite = scope.value === 'site';
        const allocation = fuelAllocation(toSite ? 'island' : 'site', getLimit(), count, overrides);
        if (allocation.over) return;
        limit.value = Number((toSite ? allocation.total : allocation.share).toPrecision(14));
        limit.dispatchEvent(new Event('change', {bubbles: true}));
    });
    renderTanks();
    let demand = [];
    document.addEventListener('partitionschanged', () => {
        demand = [];
        renderTanks();
    });
    document.addEventListener('islanddemand', event => {
        demand = event.detail;
        update();
    });
    function update() {
        const overrides = window.reoptParametersModel.getExportData();
        const count = getCount(overrides);
        const amount = getLimit();
        const allocation = fuelAllocation(scope.value, amount, count, overrides);
        const tankError = field('tank-fields').querySelector('.caution');
        const summary = tankError ? 'Check the individual tank limits.' : fuelText(scope.value, amount, count, allocation);
        const invalid = allocation.over || !Number.isFinite(amount) || amount < 0;
        limit.setCustomValidity(invalid ? summary : '');
        const estimates = invalid || tankError || overridePanel.querySelector('.caution') ? []
            : fuelHours(demand, allocation, overrides, {fossil: field('fossil').checked, dieselMax: Number(value('dieselMax'))});
        renderFuelWindows(estimates);
        const excessive = estimates.some(item => item.hours > 8760);
        const message = summary + fuelAdvice(estimates) + (excessive ? ' Check tank limits. Fuel exceeds a year at critical peak.' : '');
        if (output.textContent !== message) output.textContent = message;
        output.classList.toggle('summary-warning', invalid || excessive);
        for (const input of field('tank-fields').querySelectorAll('input')) {
            input.placeholder = invalid ? '' : 'Auto · ' + gallons(allocation.share);
        }
        const credit = field('wholesaleCost').closest('.chunk');
        credit.hidden = value('solarCanExport') !== 'true' && !credit.querySelector('.caution');
        review(message, overrides);
    }
    field('fuel-windows')?.addEventListener('toggle', update);
    // 'change' bubbles after the parameter editor has committed a new limit.
    document.addEventListener('change', update);
    document.addEventListener('partitionschanged', update);
    let frame;
    const schedule = () => {
        if (!frame) frame = requestAnimationFrame(() => { frame = null; update(); });
    };
    document.addEventListener('input', schedule);
    const observer = new MutationObserver(schedule);
    for (const element of [overridePanel, field('cost-summary'), field('critical-summary')]) {
        observer.observe(element, {childList: true, subtree: true});
    }
    update();
}
