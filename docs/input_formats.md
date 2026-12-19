# MicrogridUP input files

## Hourly load CSV

In **Site and data**, select the CSV and set the load year to the year
the readings represent. New projects suggest the most recent complete
nonleap year. The file always covers 8,760 hours starting January 1.
In a leap year that includes February 29 and ends on December 30.

Provide a header followed by 8,760 rows of hourly kW readings. Use one
column for each load in the OpenDSS circuit, including those outside the
proposed microgrids. Use distinct, nonempty meter names containing only
letters, digits, hyphens and underscores. OpenDSS ignores case. Keep
leading zeros in names such as `004`.

The full-site bill and hosting search include active circuit loads outside the
islands. MicrogridUP warns about extra columns and excludes inactive and
unmatched meters from those calculations. It preserves the original upload.

An optional first column can number the hours from 0 to 8759 or 1 to 8760.
Use the heading `hour` and keep the rows in order. A repeated or missing
hour is an error. MicrogridUP does not sort or interpolate readings. It
recognizes a complete leading sequence even with an empty heading. If a
meter itself is an exact increasing sequence, put an explicit hour column
ahead of it. Do not include a separate timestamp column.

[Example load CSV](https://github.com/nreca-bts/microgridup/blob/main/tests/fixtures/lehigh_load.csv)

## Optional load adjustments

Open **Load growth and additional profiles** in **Site and data**. Use
the exact CSV headings for meter growth, e.g. `{"004": 10}` for a 10%
increase at meter `004`.

For an additional load shape, provide one column of 8,760 hourly kW
values without a header. Select the meter by its exact CSV name. The
model applies global growth, then meter growth, then adds the extra
profile. Each rerun starts from the saved original readings when available.

## OpenDSS circuit

Under **Upload circuit from file**, provide a self-contained `.dss`
or a ZIP containing every file the circuit reads. If the ZIP contains
multiple `.dss` files, name the entry point `master.dss`. Supply site
coordinates if the circuit lacks them. Alternatively, choose **Build
circuit manually** to assign CSV meters to feeders and enter site
coordinates in decimal degrees.

[Example OpenDSS circuit](https://github.com/nreca-bts/microgridup/blob/main/tests/fixtures/lehigh_base_phased.dss)

## Optional outage history CSV

In **Backup requirements**, open **Control simulation and historical
outages**. To replay historical interruptions, supply one row per event
with these five columns.

```csv
ComponentAff,Start,Finish,Duration_min,Meters Affected
632633,2020-07-12 19:00:00,2020-07-12 20:30:00,90,634a_data_center 634b_radar
```

Use the circuit branch name in `ComponentAff`. Separate meter names with
spaces. Use consistent timestamps and a nonnegative duration in minutes.
If the duration differs from the timestamps by at least one second,
the replay uses the timestamps. A blank or unknown branch receives no
local generation credit. The replay excludes unknown meters.

[Example outage CSV](https://github.com/nreca-bts/microgridup/blob/main/tests/fixtures/lehigh_random_outages.csv)
