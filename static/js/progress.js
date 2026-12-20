// A single poll owns status and logs. Schedule the next only when both settle.
const terminal = {
    crashed: ['Project Crashed', 'The run failed. See the log for details.'],
    cancelled: ['Cancelled', 'The run was cancelled.'],
    interrupted: ['Interrupted', 'The worker stopped before it could finish.'],
    incomplete: ['Incomplete', 'No active worker or completed report was found.'],
    missing: ['Unavailable', 'This project is no longer available.'],
};

async function requestJson(url, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
        const response = await fetch(url, { ...options, cache: 'no-store', signal: controller.signal });
        if (response.status === 404 && url.startsWith('/check_status/')) return {status: 'missing'};
        const data = await response.json();
        if (!response.ok) throw new Error(data.message || 'Request failed.');
        return data;
    } finally {
        clearTimeout(timeout);
    }
}

export function monitorRun(project, view, request = requestJson, schedule = setTimeout) {
    const name = encodeURIComponent(project);
    let cursor = {offset: 0, file_id: ''};
    let failures = 0;
    let activeId = null;

    async function poll() {
        let state;
        try {
            state = await request('/check_status/' + name);
            if (state.status === 'complete' && state.url) {
                view.open(state.url);
                return;
            }
            if (!Object.hasOwn(terminal, state.status) &&
                    !['starting', 'in_progress', 'cancelling'].includes(state.status)) {
                throw new Error('Invalid status.');
            }
            failures = 0;
        } catch {
            const seconds = Math.min(30, 2 ** (++failures));
            view.notice(`Connection interrupted. Checking again in ${seconds} seconds.`);
            schedule(poll, seconds * 1000);
            return;
        }

        if ((activeId && state.run_id && state.run_id !== activeId) || view.needsInputs(state)) {
            view.refresh();
            return;
        }
        activeId = state.run_id || null;
        const finished = Object.hasOwn(terminal, state.status);
        view.notice('');
        if (finished) {
            view.finish(state.status, ...terminal[state.status], state.islands);
            if (state.status === 'missing') return;
        } else {
            view.running(state);
        }
        try {
            const query = new URLSearchParams(cursor);
            const page = await request(`/get_logs/${name}?${query}`);
            view.logs(page.logs, page.reset);
            cursor = {offset: page.offset ?? 0, file_id: page.file_id ?? ''};
        } catch {
            view.notice(finished ? 'Refresh to retry loading the log.' : 'Log unavailable. Retrying shortly.');
        }
        if (!finished) schedule(poll, 5000);
    }

    view.onCancel(async () => {
        if (!activeId) return;
        try {
            await request('/cancel/' + name, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({run_id: activeId})
            });
        } catch (error) {
            view.notice(error.message || 'Unable to confirm cancellation. Check the run status.');
        }
    });
    return poll();
}

function duration(seconds) {
    const h = Math.floor(seconds / 3600);
    const m = Math.floor(seconds / 60) % 60;
    if (h > 0) return h + 'h ' + m + 'm';
    return (m > 0 ? m + 'm ' : '') + seconds % 60 + 's';
}

export function runTiming({elapsed_seconds: elapsed, log_age_seconds: age}) {
    if (!Number.isInteger(elapsed) || elapsed < 0) return '';
    const activity = Number.isInteger(age) && age >= 0
        ? ' · Last log entry ' + (age < 5 ? 'just now' : duration(age) + ' ago') : '';
    return duration(elapsed) + ' elapsed' + activity;
}

export function islandText({name, status, seconds}) {
    const time = Number.isInteger(seconds) && seconds >= 0 ? ' · ' + duration(seconds) : '';
    return name + ' · ' + status + time;
}

export function showProgress(project, hasInputs, initialStatus) {
    const byId = id => document.getElementById(id);
    const cancel = byId('cancel-run');
    const logs = byId('logs-container');
    const header = byId('header-text');
    const islands = byId('island-progress');
    function showIslands(rows = []) {
        islands.replaceChildren(...rows.map(row => {
            const item = document.createElement('li');
            item.textContent = islandText(row);
            item.dataset.status = row.status;
            return item;
        }));
    }
    monitorRun(project, {
        open(url) { location.replace(url); },
        needsInputs(state) {
            // Only a stopped attempt can offer saved files for a retry.
            return (!hasInputs && state.inputs_ready) ||
                (state.status !== initialStatus && ['crashed', 'cancelled', 'interrupted'].includes(state.status));
        },
        refresh() { location.reload(); },
        notice(text) { byId('run-notice').textContent = text; },
        running(state) {
            const stopping = state.status === 'cancelling';
            cancel.hidden = !state.run_id;
            cancel.disabled = stopping;
            const stage = stopping ? 'Cancelling run…' : state.stage || 'Project running. Updates appear automatically.';
            if (header.textContent !== stage) header.textContent = stage;
            byId('run-timing').textContent = runTiming(state);
            showIslands(state.islands);
        },
        finish(status, title, message, rows) {
            showIslands(rows);
            document.title = 'MicrogridUP » ' + title;
            byId('span--sectionTitle').textContent = title;
            header.textContent = message;
            byId('run-timing').textContent = '';
            cancel.hidden = true;
            document.querySelector('.spinner-container').hidden = true;
            byId('run-actions').hidden = status === 'missing';
        },
        logs(lines, reset) {
            if (reset) logs.replaceChildren();
            const follow = logs.scrollHeight - logs.scrollTop - logs.clientHeight < 10;
            for (const line of lines) {
                const row = document.createElement('div');
                row.className = 'log-line';
                if (line.includes('Likely outage feasibility issue in reopt_')) {
                    row.classList.add('log-line--highlight');
                }
                row.textContent = line.replace(/\n$/, '');
                logs.appendChild(row);
            }
            if (follow) logs.scrollTop = logs.scrollHeight;
        },
        onCancel(send) {
            cancel.addEventListener('click', () => {
                if (!confirm('Stop this run and its solver jobs?')) return;
                cancel.disabled = true;
                send();
            });
        },
    });
}
