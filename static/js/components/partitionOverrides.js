import { displayPercent } from './reoptParameters/view.js';

// Names like mg0 can be reassigned to a completely different island. Compare
// the actual equipment and connections on the exact same submitted circuit.
function islandKey(version, island) {
    const {loads, gen_bus, gen_obs_existing, switch: boundary} = island;
    if (!version || !loads?.length || !gen_bus || !boundary?.length || !Array.isArray(gen_obs_existing)) return null;
    return JSON.stringify([version, [boundary].flat(), gen_bus, [...loads].sort(), [...gen_obs_existing].sort()]);
}

function entries(overrides) {
    const {reopt_inputs, ...relay} = overrides;
    return Object.entries({...relay, ...reopt_inputs});
}

// Keep unmatched changes in this page only. Never reuse them by display name,
// even when the new partition contains the same number of microgrids.
export class PartitionOverrides {
    pending = [];

    hold(version, microgrids, exported) {
        for (const [name, island] of Object.entries(microgrids)) {
            const overrides = exported[name];
            if (overrides && entries(overrides).length) {
                this.pending.push({name, bus: island.gen_bus, key: islandKey(version, island), overrides});
            }
        }
    }

    restore(version, microgrids) {
        const result = {};
        const matches = new Map();
        for (const [name, island] of Object.entries(microgrids)) {
            const key = islandKey(version, island);
            result[name] = {...island};
            // Require a unique match. An incomplete or ambiguous island must
            // never inherit an override from a previous preview.
            if (key) matches.set(key, matches.has(key) ? null : name);
        }
        const counts = new Map();
        for (const {key} of this.pending) counts.set(key, (counts.get(key) ?? 0) + 1);
        this.pending = this.pending.filter(({key, overrides}) => {
            const name = matches.get(key);
            if (!name || counts.get(key) !== 1) return true;
            result[name].parameter_overrides = overrides;
            return false;
        });
        return result;
    }

    showReview() {
        document.getElementById('partitionOverrideReview')?.remove();
        if (!this.pending.length) return;
        const review = document.createElement('div');
        review.id = 'partitionOverrideReview';
        review.className = 'partitionWarnings';
        review.setAttribute('role', 'status');
        const title = document.createElement('strong');
        title.textContent = 'Overrides awaiting a matching microgrid';
        const list = document.createElement('ul');
        for (const {name, bus, overrides} of this.pending) {
            const item = document.createElement('li');
            const settings = entries(overrides).map(([field, value]) => {
                const label = document.getElementById(field)?.labels?.[0]?.firstChild?.textContent.trim() || field;
                const shown = label.includes('%') ? displayPercent(value) + '%' : value;
                return label + ' = ' + shown;
            });
            item.textContent = name + ' (bus ' + bus + ') · ' + settings.join(', ');
            item.style.overflowWrap = 'anywhere';
            list.append(item);
        }
        const discard = document.createElement('button');
        discard.id = 'discardPartitionOverrides';
        discard.type = 'button';
        discard.textContent = 'Discard unmatched overrides';
        discard.addEventListener('click', () => {
            this.pending = [];
            review.remove();
            document.dispatchEvent(new Event('partitionschanged'));
        });
        review.append(title, list, 'Preview to restore settings on identical islands. Re-enter any remaining settings you want to keep before discarding them. ', discard);
        document.getElementById('partitionPreviewerContainer').append(review);
    }
}
