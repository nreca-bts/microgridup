import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {describe, it} from 'node:test';
import {estimateBuilding, buildingCsv, validateMeters, meanDays} from '../../static/js/components/buildingProfiles.js';

const library = new URL('../../static/load-profiles/', import.meta.url);
const catalog = JSON.parse(readFileSync(new URL('catalog.json', library)));
const data = city => {
    const b = readFileSync(new URL(city + '.bin', library));
    return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
};
const bytes = data('Chicago');
const building = (unit, size, year = 2017) =>
    estimateBuilding(bytes, catalog, 'Chicago', year, {kind: 'SmallOffice', unit, size});

describe('Reference building loads', () => {
    it('covers all 256 reference buildings with a finite hourly year and the published annual energy', () => {
        assert.equal(Object.keys(catalog.cities).length, 16);
        assert.equal(catalog.types.length, 16);
        for (const [city, settings] of Object.entries(catalog.cities)) {
            const b = data(city);
            for (const [index, type] of catalog.types.entries()) {
                const {kw, peak} = estimateBuilding(b, catalog, city, 2025, {kind: type.id, unit: 'area', size: type.area});
                assert.equal(kw.length, 8760);
                assert(kw.every(n => Number.isFinite(n) && n >= 0));
                assert(Math.abs(kw.reduce((a,b) => a+b, 0) - settings.kwh[index]) < 0.001);
                assert(Math.abs(Math.max(...kw) - peak) < 0.000001);
            }
        }
    });
    it('scales independently by ft², kWh or kW and preserves weekday timing across a leap year', () => {
        assert.equal(building('area', 2750).energy, 43112);
        const a = building('peak', 50);
        const b = building('peak', 50, 2024);
        assert.equal(a.peak, 50);
        assert.deepEqual(b.kw.slice(0, 24), a.kw.slice(24, 48));
        assert.deepEqual(b.kw.slice(-24), a.kw.slice(24, 48));
        assert.equal(building('energy', 120000, 2026).energy, 120000);
        const [weekday, weekend] = meanDays(a.kw, 2017);
        assert.equal(weekday.length, 24);
        assert(weekday[12] > weekend[12]);
    });
    it('does not generate CSVs with bad meter IDs or invalid inputs', () => {
        for (const names of [['clinic','CLINIC'], ['hour'], [''], ['=1'], ['foo,bar'], ['a\nb']]) {
            assert.throws(() => validateMeters(names));
        }
        for (const value of [0, -1, Infinity, NaN]) assert.throws(() => building('energy', value));
        assert.throws(() => building('peak', 1, 2022.5));
        assert.throws(() => estimateBuilding(bytes.slice(0, 860), catalog, 'Chicago', 2017, {kind: 'SmallOffice'}));
    });
    it('uses one-based hours and preserves numeric-looking IDs and the requested peak', () => {
        const csv = buildingCsv([{name: '004', ...building('peak', 43.25)}]).trim().split('\n');
        assert.equal(csv.length, 8761);
        assert.equal(csv[0], 'hour,004');
        assert(csv[1].startsWith('1,') && csv[8760].startsWith('8760,'));
        assert.equal(Math.max(...csv.slice(1).map(line => Number(line.split(',')[1]))), 43.25);
    });
});
