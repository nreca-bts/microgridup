// Use the same meter identifiers for the editor, preview and run.
export function getTickedCriticalLoads() {
    return [...document.querySelectorAll('#criticalLoadsSelect input:checked')]
        .map(input => input.dataset.loadId ?? input.closest('label').textContent.trim());
}

// Manual is an explicit roster. Load Grouping can include additional loads
// behind each switch, so this check does not apply to that method.
export function manualCoverage(criticalLoads, assignments) {
    const missing = criticalLoads.filter(load => !Object.hasOwn(assignments, load) || !assignments[load]);
    return {total: criticalLoads.length, assigned: criticalLoads.length - missing.length, missing};
}
