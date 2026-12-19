// Plotly fixes each SVG to the screen width. Reflow at a width that fits
// Letter and A4 with the report margins, then restore responsive sizing.
window.addEventListener('beforeprint', () => {
    const charts = document.querySelectorAll('.plotly-graph-div.js-plotly-plot');
    for (const chart of charts) {
        Plotly.relayout(chart, {width: 660, height: Math.min(chart.clientHeight * .75, 360)});
    }
    window.addEventListener('afterprint', () => {
        for (const chart of charts) {
            Plotly.relayout(chart, {width: null, height: null, autosize: true});
        }
    }, {once: true});
});
