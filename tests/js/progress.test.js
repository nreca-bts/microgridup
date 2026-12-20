import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { islandText, monitorRun, runTiming } from '../../static/js/progress.js';

async function scenario(states) {
    const events = [];
    const timers = [];
    const view = {needsInputs: () => false};
    for (const method of ['notice', 'logs', 'finish', 'running', 'open', 'refresh']) {
        view[method] = (...args) => events.push([method, ...args]);
    }
    view.onCancel = send => { view.cancel = send; };
    const calls = [];
    const request = async (url, options) => {
        calls.push({url, options});
        if (url.startsWith('/get_logs/')) return {offset: 45, file_id: '3-5', logs: ['test']};
        if (url.startsWith('/cancel/')) return {status: 'cancelling'};
        const next = states.shift();
        if (!next) throw new Error('503');
        return next;
    };
    await monitorRun('test', view, request, (fn, ms) => timers.push({fn, ms}));
    return {calls, events, timers, view, advance: () => timers.shift().fn()};
}

describe('Run monitoring', () => {
    it('shows worker time separately from queueing and retains failed island details', async () => {
        assert.equal(islandText({name: 'mg0', status: 'queued'}), 'mg0 · queued');
        assert.equal(islandText({name: 'mg0', status: 'running', seconds: 71}), 'mg0 · running · 1m 11s');
        const islands = [{name: 'mg1', status: 'failed', seconds: 241}];
        const run = await scenario([{status: 'crashed', islands}]);
        assert.deepEqual(run.events.at(-2).at(-1), islands);
    });

    it('shows elapsed time and the last log entry without treating a quiet solver as stalled', () => {
        assert.equal(runTiming({}), '');
        assert.equal(runTiming({elapsed_seconds: 0}), '0s elapsed');
        assert.equal(runTiming({elapsed_seconds: 75, log_age_seconds: 0}), '1m 15s elapsed · Last log entry just now');
        assert.equal(runTiming({elapsed_seconds: 3780, log_age_seconds: 1204}), '1h 3m elapsed · Last log entry 20m 4s ago');
    });

    it('retries a transient failure and opens the report without another scheduled poll', async () => {
        const run = await scenario([null, {status: 'in_progress'}, {status: 'complete', url: '/report'}]);
        assert.equal(run.timers[0].ms, 2000);
        assert.equal(run.calls.length, 1);
        await run.advance();
        assert.equal(run.timers.length, 1);
        await run.advance();
        assert.deepEqual(run.events.at(-1), ['open', '/report']);
        assert.equal(run.timers.length, 0);
    });

    for (const status of ['crashed', 'interrupted', 'incomplete', 'cancelled']) {
        it(`reads the remaining log once after ${status} and stops`, async () => {
            const run = await scenario([{status: 'in_progress'}, {status}]);
            await run.advance();
            assert.equal(run.calls.at(-1).url, '/get_logs/test?offset=45&file_id=3-5');
            assert.equal(run.events.at(-2)[0], 'finish');
            assert.equal(run.timers.length, 0);
        });
    }

    it('sends the observed attempt id and refreshes when another run starts', async () => {
        const run = await scenario([{status: 'in_progress', run_id: 'one'}, {status: 'in_progress', run_id: 'two'}]);
        await run.view.cancel();
        const call = run.calls.at(-1);
        assert.equal(call.url, '/cancel/test');
        assert.equal(call.options.method, 'POST');
        assert.deepEqual(JSON.parse(call.options.body), {run_id: 'one'});
        await run.advance();
        assert.deepEqual(run.events.at(-1), ['refresh']);
        assert.equal(run.timers.length, 0);
    });

    it('waits for the log before scheduling a new poll', async () => {
        let done;
        const logs = new Promise(resolve => { done = resolve; });
        const request = url => url.startsWith('/get_logs/') ? logs : {status: 'in_progress'};
        const view = {running() {}, notice() {}, logs() {}, onCancel() {}, needsInputs: () => false};
        const scheduled = [];
        const pending = monitorRun('test', view, request, fn => scheduled.push(fn));
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(scheduled.length, 0);
        done({logs: [], offset: 0, file_id: ''});
        await pending;
        assert.equal(scheduled.length, 1);
    });
});
