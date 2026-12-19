// Use UTC arithmetic for the meter's clock. Browser time zones and daylight
// saving rules must never move a reading into a different hour.
function timestamp(text, row) {
    const match = text.trim().match(/^(?:(\d{4})-(\d{2})-(\d{2})|(\d{1,2})\/(\d{1,2})\/(\d{4}))[ T](\d{1,2}):(\d{2})(?::00(?:\.0+)?)?\s*(AM|PM)?\s*(Z|([+-])(\d{2}):?(\d{2}))?$/i);
    if (!match) throw Error(`Row ${row} needs a timestamp such as 2025-01-01 00:15 or 1/1/2025 12:15 AM.`);
    const [, y, m, d, usMonth, usDay, usYear, h, mm, meridian, zone, sign, zh, zm] = match;
    const year = Number(y || usYear), month = Number(m || usMonth), day = Number(d || usDay);
    const date = new Date(Date.UTC(year, month - 1, day));
    const hour = Number(h), minute = Number(mm);
    if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day ||
        minute > 59 || (meridian ? hour < 1 || hour > 12 : hour > 24 || (hour === 24 && minute !== 0)) ||
        +zh > 14 || +zm > 59 || (+zh === 14 && +zm !== 0)) {
        throw Error(`Invalid date or time on row ${row}.`);
    }
    const clockHour = meridian ? hour % 12 + (meridian.toUpperCase() === 'PM' ? 12 : 0) : hour;
    const local = date.getTime() / 60000 + clockHour * 60 + minute;
    const offset = sign ? (+zh * 60 + +zm) * (sign === '-' ? -1 : 1) : 0;
    return {local, instant: local - offset, zoned: !!zone};
}

// The first column is local interval time. Every remaining column is a meter.
// Papa's step callback processes one row at a time without retaining the AMI matrix.
export function hourlyCsv(source, {minutes, unit, position}, papa = globalThis.Papa) {
    if (![15, 30, 60].includes(minutes) || !['kW', 'kWh'].includes(unit) || !['start', 'end'].includes(position)) {
        throw Error('Choose the reading interval, units and timestamp position.');
    }
    const perHour = 60 / minutes;
    const lines = [];
    let row = 0, names, sums, year, previous, leap, total = 0;
    papa.parse(source.trimEnd(), {delimiter: ',', dynamicTyping: false, step({data, errors}) {
        row++;
        if (errors.length) throw Error(`Check CSV quoting near row ${row}.`);
        if (row === 1) {
            names = data.slice(1).map(value => value.trim());
            if (!names.length || names.some(name => !/^[\w-]+$/.test(name))) {
                throw Error('Start with a timestamp column, then name each meter using letters, digits, underscores or hyphens.');
            }
            const seen = new Set(['hour', 'timeseries']);
            for (const name of names) {
                if (seen.has(name.toLowerCase())) throw Error(`Duplicate or reserved meter name “${name}”.`);
                seen.add(name.toLowerCase());
            }
            sums = new Float64Array(names.length);
            lines.push(['hour', ...names].join(','));
            return;
        }
        if (data.length !== names.length + 1) throw Error(`Row ${row} needs a timestamp and ${names.length} meter readings.`);
        const stamp = timestamp(data[0], row);
        if (!previous) {
            const start = stamp.local - (position === 'end' ? minutes : 0);
            year = new Date(start * 60000).getUTCFullYear();
            if (start !== Date.UTC(year, 0, 1) / 60000 || year < 1900 || year > 2100) {
                throw Error('Start the first interval on January 1 at midnight. Check the timestamp position and interval length.');
            }
            leap = new Date(Date.UTC(year, 1, 29)).getUTCMonth() === 1;
        } else {
            if (stamp.zoned !== previous.zoned) throw Error(`Inconsistent time zone on row ${row}. Include UTC offsets on every timestamp or none.`);
            const step = stamp.instant - previous.instant;
            if (step !== minutes) {
                const issue = step === 0 ? 'Duplicate timestamp' : step < 0 ? 'Out-of-order timestamp' :
                    step > minutes ? 'Gap or wrong interval' : 'Wrong interval';
                throw Error(`${issue} on row ${row}. Expected ${minutes} minutes between readings. For daylight saving changes, include UTC offsets or use fixed local standard time.`);
            }
        }
        previous = stamp;
        for (let i = 0; i < names.length; i++) {
            const cell = data[i + 1].trim();
            if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(cell) || !Number.isFinite(Number(cell))) {
                throw Error(`Check row ${row}, meter “${names[i]}”. Enter a finite number in ${unit}.`);
            }
            sums[i] += Number(cell) / (unit === 'kW' ? perHour : 1);
        }
        if ((row - 1) % perHour === 0) {
            // The model includes February 29 and ends after 365 days. Check any
            // supplied December 31 readings too, but leave them out of the output.
            if (lines.length <= 8760) {
                for (const kw of sums) total += kw;
                if (!Number.isFinite(total)) throw Error(`Check meter magnitudes near row ${row}.`);
                lines.push(lines.length + ',' + sums.join(','));
            }
            sums.fill(0);
        }
    }});
    const intervals = row - 1;
    const fullLeap = leap && intervals === 8784 * perHour;
    if (intervals !== 8760 * perHour && !fullLeap) {
        throw Error(`Expected ${(8760 * perHour).toLocaleString('en-US')} intervals${leap ? ' or a full leap year' : ''}. Found ${Math.max(0, intervals).toLocaleString('en-US')}.`);
    }
    return {csv: lines.join('\n') + '\n', year, meters: names.length, total, zoned: previous.zoned, leap, fullLeap};
}

export function initializeAmiImport(panel) {
    const controls = panel.querySelector('.ami-controls');
    const status = panel.querySelector('[role=status]');
    const year = document.getElementById('year');
    // These unnamed inputs are local conversion controls. Only the normalized
    // hourly file goes through FormData and the existing CSV picker.
    controls.innerHTML = `
        <p class="hint">Use one year starting January 1. Put timestamps first (2025-01-01 00:15 or 1/1/2025 12:15 AM), then one column per meter with its name at the top.</p>
        <div class="sample-row">
            <label>Interval CSV<input type="file" accept=".csv"></label>
            <label>Interval<select class="minutes"><option value="">Choose…</option><option value="15">15 min</option><option value="30">30 min</option><option value="60">60 min</option></select></label>
            <label>Readings<select class="units"><option value="">Choose…</option><option value="kW">Average kW</option><option value="kWh">kWh per interval</option></select></label>
            <label>Timestamp<select class="position"><option value="">Choose…</option><option value="start">Interval start</option><option value="end">Interval end</option></select></label>
        </div>
        <button type="button" disabled>Use hourly loads</button>`;
    const input = controls.querySelector('input');
    const apply = controls.querySelector('button');
    const minutes = controls.querySelector('.minutes');
    const unit = controls.querySelector('.units');
    const position = controls.querySelector('.position');
    let revision = 0, result;
    status.textContent = '';
    controls.onchange = async () => {
        const ticket = ++revision;
        result = null;
        apply.disabled = true;
        const file = input.files[0];
        status.textContent = '';
        if (!file || !minutes.value || !unit.value || !position.value) return;
        status.textContent = 'Checking intervals…';
        try {
            const text = await file.text();
            if (ticket !== revision) return;
            const data = hourlyCsv(text, {minutes: Number(minutes.value), unit: unit.value, position: position.value});
            const csv = new File([data.csv], `hourly-${data.year}.csv`, {type: 'text/csv'});
            if (csv.size > 16 * 1024 * 1024) throw Error('The hourly CSV exceeds 16 MB. Use fewer meters.');
            result = {csv, year: data.year};
            status.textContent = `${data.meters} meter${data.meters === 1 ? '' : 's'} · 8,760 hours · ${data.total.toLocaleString('en-US', {maximumFractionDigits: 2})} net kWh. Applying sets the load year to ${data.year}.` +
                (data.zoned ? ' Hours use the first timestamp’s UTC offset.' : '') +
                (data.leap ? ' Includes February 29 and ends December 30.' : '') +
                (data.fullLeap ? ' December 31 will be omitted.' : '');
            apply.disabled = false;
        } catch (error) {
            if (ticket === revision) status.textContent = error.message;
        }
    };
    apply.onclick = () => {
        if (!result) return;
        const saved = document.getElementById('LOAD_CSV_NAME');
        if ((saved || document.getElementById('LOAD_CSV')).value &&
            !confirm('Replace the current load file with the converted hourly readings? Check the circuit and critical loads afterward.')) return;
        const transfer = new DataTransfer();
        transfer.items.add(result.csv);
        if (saved) saved.closest('.chunk').querySelector('button.remove-btn').click();
        const picker = document.getElementById('LOAD_CSV');
        picker.files = transfer.files;
        year.value = result.year;
        year.dispatchEvent(new Event('change', {bubbles: true}));
        picker.dispatchEvent(new Event('change', {bubbles: true}));
        status.textContent = `Converted the readings to ${result.csv.name}. Check the load summary below.`;
        input.value = '';
        apply.disabled = true;
        result = null;
    };
}
