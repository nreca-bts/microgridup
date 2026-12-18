# Load data

Provide a header followed by 8,760 rows of hourly kW readings. Use one
column for each load in the OpenDSS circuit, including those outside the
proposed microgrids. Use distinct, nonempty meter names. OpenDSS ignores
case. Keep leading zeros in names such as `004`.

The full-site bill and hosting search include active circuit loads outside the
islands. MicrogridUP warns about extra columns and excludes inactive and
unmatched meters from those calculations. It preserves the original upload.

An optional first column can number the hours from 0 to 8759 or 1 to 8760.
Use the heading `hour` and keep the rows in order. A repeated or missing
hour is an error. MicrogridUP does not sort or interpolate readings. It
recognizes a complete leading sequence even with an empty heading. If a
meter itself is an exact increasing sequence, put an explicit hour column
ahead of it. Do not include a separate timestamp column.

For an additional load shape, provide one column of 8,760 hourly kW
values without a header. Select the meter by its exact CSV name. The
model applies global growth, then meter growth, then adds the extra
profile. Each rerun starts from the saved original readings when available.

Example historical outage: https://github.com/nreca-bts/microgridup/blob/main/tests/fixtures/lehigh_random_outages.csv
Example load data csv: https://github.com/nreca-bts/microgridup/blob/main/tests/fixtures/lehigh_load.csv
