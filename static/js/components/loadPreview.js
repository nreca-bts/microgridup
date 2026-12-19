// Additional profiles are one column, without a header. Match read_load_csv:
// trailing blank lines are fine, but an interior blank shifts every later hour.
export function parseAdditional(text) {
    const rows = text.replace(/^\ufeff/, '').trimEnd().split(/\r\n?|\n/);
    if (rows.length !== 8760) throw Error('The additional loadshape needs 8,760 hourly kW values with no header.');
    const values = new Float64Array(rows.length);
    for (let i = 0; i < rows.length; i++) {
        const cell = rows[i].replace(/^"([^"]*)"$/, '$1').trim();
        if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(cell) || !Number.isFinite(Number(cell))) {
            throw Error('Check row ' + (i + 1).toLocaleString('en-US') +
                ' of the additional loadshape. Use one finite kW reading per row with no header.');
        }
        values[i] = Number(cell);
    }
    return values;
}

// The same precedence as _additional_profile: replacement file, saved file,
// then no adjustment. A slow file read must never reinstate a removed profile.
export function watchAdditional(fetchSaved, refresh) {
    const file = document.getElementById('ADDITIONAL_LOADSHAPE') ?? document.querySelector('[name=ADDITIONAL_LOADSHAPE]');
    const saved = document.querySelector('[name=ADDITIONAL_LOADSHAPE_NAME]');
    const meter = document.getElementById('additionalLoadshapeMeterSelect');
    if (!file || !meter) return () => ({});
    let revision = 0;
    let values;
    async function read() {
        const current = ++revision;
        const upload = file.files[0];
        values = null;
        file.setCustomValidity('');
        refresh();
        if (!upload && !saved?.checked) return;
        file.setCustomValidity('Reading the additional loadshape…');
        try {
            const source = upload || await fetchSaved();
            if (!upload && !source.ok) throw Error();
            const text = await source.text();
            if (current === revision) {
                values = parseAdditional(text);
                file.setCustomValidity('');
            }
        } catch (error) {
            if (current !== revision) return;
            file.setCustomValidity(error.message || 'Could not read the additional loadshape. Upload it again or clear reuse.');
        }
        refresh();
    }
    file.addEventListener('change', read);
    saved?.addEventListener('change', read);
    meter.addEventListener('change', refresh);
    read();
    return () => {
        if (file.validity.customError) return {problem: file.validationMessage};
        if (!values) return {};
        if (!meter.value) return {problem: 'Select a meter for the additional loadshape.'};
        return {additional: {meter: meter.value, values}};
    };
}

export function durationStats(hours) {
    const sorted = hours.slice().sort((a, b) => b - a);
    const average = hours.reduce((a, b) => a + b, 0) / hours.length;
    const peak = sorted[0];
    return {sorted, average, peak, minimum: sorted.at(-1), loadFactor: peak ? average / peak : null};
}

const format = new Intl.NumberFormat('en-US', {maximumFractionDigits: 1}).format;

// Sort a copy only when expanded. REopt's critical window still needs the
// chronological profile, and the largest and smallest readings must be visible.
export function drawDuration(site) {
    const details = document.getElementById('load-duration');
    if (!details) return; // Older saved input reports predate the curve.
    details.hidden = !site;
    if (!site || !details.open) return;
    const {sorted, average, peak, minimum, loadFactor} = durationStats(site.hours);
    const factor = loadFactor === null ? '—' : format(loadFactor * 100) + '%';
    document.getElementById('load-stats').textContent = 'Peak ' + format(peak) + ' kW · Average ' + format(average) +
        ' kW · Minimum ' + format(minimum) + ' kW · Load factor ' + factor;
    const top = peak || 1;
    const points = [];
    for (let x = 0; x <= 464; x++) {
        const kw = sorted[Math.round(x * (sorted.length - 1) / 464)];
        points.push((92 + x) + ',' + (140 - 124 * (kw / top)).toFixed(2));
    }
    details.querySelector('polyline').setAttribute('points', points.join(' '));
    const [max, mid, zero] = details.querySelectorAll('g text');
    const scale = top >= 10000 ? 1000 : 1;
    const unit = scale > 1 ? ' MW' : ' kW';
    max.textContent = format(top / scale) + unit;
    mid.textContent = format(top / scale / 2);
    zero.textContent = '0' + unit;
}
