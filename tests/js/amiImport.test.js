import assert from 'node:assert/strict';
import {describe, it} from 'node:test';
import Papa from '../../static/js/libraries/papaparse.js';
import {hourlyCsv} from '../../static/js/components/amiImport.js';

const read = (source, opts) => hourlyCsv(source, {minutes: 60, unit: 'kW', position: 'start', ...opts}, Papa);
const stamp = ms => new Date(ms).toISOString().slice(0, 16);

function fixture({minutes = 60, hours = 8760, year = 2025, end = false, label = stamp} = {}) {
    const rows = ['\ufeff"Time","004",net'];
    for (let i = 0; i < hours * 60 / minutes; i++) {
        const ms = Date.UTC(year, 0, 1) + (i + Number(end)) * minutes * 60000;
        rows.push(`"${label(ms)}",${(i % 4) + 1},-0.25`);
    }
    return rows.join('\r\n') + '\r\n';
}

describe('Interval CSV conversion', () => {
    it('averages quarter-hour kW and sums interval kWh, keeping signs and meter IDs', () => {
        const input = fixture({minutes: 15});
        for (const [unit, kW, net] of [['kW', 2.5, -0.25], ['kWh', 10, -1]]) {
            const result = read(input, {minutes: 15, unit});
            const lines = result.csv.trimEnd().split('\n');
            assert.equal(result.year, 2025);
            assert.equal(result.meters, 2);
            assert.equal(result.total, (kW + net) * 8760);
            assert.equal(lines.length, 8761);
            assert.equal(lines[0], 'hour,004,net');
            assert.equal(lines[1], `1,${kW},${net}`);
            assert.equal(lines.at(-1), `8760,${kW},${net}`);
        }
    });

    it('supports US dates, AM/PM and end-of-interval timestamps through midnight', () => {
        const input = fixture({minutes: 30, end: true})
            .replace('2025-01-01T00:30', '1/1/2025 12:30 AM')
            .replace('2025-01-01T12:00', '1/1/2025 12:00 PM')
            .replace('2026-01-01T00:00', '12/31/2025 24:00');
        const result = read(input, {minutes: 30, unit: 'kWh', position: 'end'});
        assert.deepEqual(result.csv.split('\n').slice(1, 3), ['1,3,-0.5', '2,7,-0.5']);
        assert.throws(() => read(input, {minutes: 30}), /January 1/);
    });

    it('keeps February 29 and explicitly reports any omitted December 31', () => {
        const full = fixture({year: 2024, hours: 8784}).replace('2024-02-29T00:00",1,', '2024-02-29T00:00",44,');
        const result = read(full);
        assert.equal(result.csv.split('\n')[59 * 24 + 1], '1417,44,-0.25');
        assert(result.leap && result.fullLeap);
        const standard = read(fixture({year: 2024}));
        assert(standard.leap && !standard.fullLeap);
        assert.equal(result.total, standard.total + 43);
        assert.throws(() => read(fixture({hours: 8784})), /8,760 intervals/);
    });

    it('accepts DST transitions with explicit UTC offsets and rejects ambiguous local gaps', () => {
        const file = fixture({label: ms => {
            const dst = ms >= Date.UTC(2025, 2, 9, 2) && ms < Date.UTC(2025, 10, 2, 1);
            return dst ? stamp(ms + 3600000) + '-04:00' : stamp(ms) + '-05:00';
        }});
        assert.equal(read(file).csv, read(fixture()).csv);
        assert.throws(() => read(file.replaceAll(/-0[45]:00/g, '')), /Gap.*daylight saving/);
        assert.throws(() => read(file.replace('-05:00', '')), /Inconsistent time zone/);
    });

    it('rejects incomplete years, duplicate dates, malformed readings and ambiguous meter names', () => {
        const input = 'timestamp,abc,004\n2025-01-01 00:00,1,2\n2025-01-01 01:00,3,4';
        assert.throws(() => read(input), /8,760 intervals/);
        assert.throws(() => read(input.replace('01:00', '00:00')), /Duplicate.*row 3/);
        assert.throws(() => read(input.replace('01:00', '02:00')), /Gap.*row 3/);
        assert.throws(() => read(input.replace('01:00', '26:00')), /Invalid date.*row 3/);
        assert.throws(() => read(input.replace('01-01', '02-29')), /Invalid date.*row 2/);
        for (const name of ['hour', 'ABC', 'timeseries', 'x y', '', '=SUM()']) {
            assert.throws(() => read(input.replace('004', name)), /meter/);
        }
        for (const cell of ['', 'null', '0xff', '1e555', 'NaN', ' + ']) {
            assert.throws(() => read(input.replace(',3,', ',' + cell + ',')), /row 3.*abc/);
        }
        assert.throws(() => read(input + ',5'), /Row 3/);
        assert.throws(() => read(input, {minutes: 10}), /Choose/);
    });
});
