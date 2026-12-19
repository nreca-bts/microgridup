// Plotly fixes each SVG to the screen width. Reflow at a width that fits
// Letter and A4 with the report margins, then restore responsive sizing.
window.addEventListener('beforeprint', () => {
    // Include the procurement table, missed starts and saved study details.
    // After printing, close only the sections this handler opened.
    const collapsed = document.querySelectorAll('details:not([open])');
    for (const section of collapsed) section.open = true;
    const charts = document.querySelectorAll('.plotly-graph-div.js-plotly-plot');
    for (const chart of charts) {
        Plotly.relayout(chart, {width: 660, height: Math.min(Math.max(chart.clientHeight * .75, 300), 360)});
    }
    window.addEventListener('afterprint', () => {
        for (const section of collapsed) section.open = false;
        for (const chart of charts) {
            Plotly.relayout(chart, {width: null, height: null, autosize: true});
        }
    }, {once: true});
});
