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
ahead of it. Use **Import interval data** for timestamped readings.

## Timestamped interval CSV

Select a UTF-8 comma-separated file with a timestamp first and one
column per meter. For example, a file of 15-minute intervals could start
like this.

```csv
timestamp,004,clinic
2025-01-01 00:00,4,40
2025-01-01 00:15,6,52
2025-01-01 00:30,8,48
2025-01-01 00:45,2,36
```

Choose 15, 30 or 60 minutes, whether timestamps mark interval starts or
ends, and the units. The example starts at midnight. If readings are
average kW, the first hour of meter 004 averages 5 kW. If readings are
kWh per interval, the same numbers represent 20 kWh in one hour, or
20 kW average. Confirm the preview before choosing **Use hourly loads**.

Use local standard time or supply UTC offsets on every timestamp.
With offsets, the first interval sets the fixed offset for the year.
Start on January 1 at midnight. Gaps, duplicates and out-of-order
readings need correction. The importer accepts a complete leap year
and previews the exclusion of December 31 to keep February 29 and the
first 8,760 hours. The editor uses the converted hourly file. Keep the
original interval export for your records.

[Example load CSV](https://github.com/nreca-bts/microgridup/blob/main/tests/fixtures/lehigh_load.csv)

## Optional load adjustments

Open **Load growth and additional profiles** in **Site and data**. Use
**Meter growth (%)** to select a meter and enter its percentage.
For bulk changes, expand **Edit as JSON** and use the exact CSV headings.
For example, `{"004": 10}` increases meter `004` by 10%.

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
with these four columns.

```csv
ComponentAff,Start,Finish,Duration_min
632633,2020-07-12 19:00:00,2020-07-12 20:30:00,90
```

In `ComponentAff`, name the line, transformer or load that failed. If
several components share the name, add the class, as in `Line.632633`.
OMF's outageResilience model works out which loads lose power from the
circuit's protective devices and switching. A `Meters Affected` column
is optional and ignored.

Use consistent timestamps in local time and a nonnegative duration in
minutes. The replay uses the clock time as written and drops any time
zone. If the duration differs from the timestamps by at least one
second, the replay uses the timestamps.

The replay leaves out a row with a blank, unknown or ambiguous component,
a component that carries no power in the circuit, or the same start and
finish. Rows that name one component at overlapping times become one
outage. MicrogridUP's two files below name these rows.

The **Resilience** tab shows OMF's own outageResilience page. It compares
the circuit without the microgrids to the circuit with them, with a map of
how long each load is out, charts of the reliability metrics for a year and
a load group, a timeline of the outages and a log of every outage. Each
outage's ID is the line of its row in the CSV. If several rows became one
outage, it is the line of the row that starts first. The map needs an
internet connection.

The top of the tab counts the warnings of each tool and links to its
files.

- `microgridUP_resilience_warnings.csv` has MicrogridUP's warnings, such as
  each row that was left out and why.
- `microgridUP_resilience_workflow.csv` says what MicrogridUP did to the CSV
  and the microgrids before the model ran, and what it set in the model.
- `outage_resilience/outageResilience_log_warnings.csv` has the model's
  warnings about the circuit, its protection and the outages.
- `outage_resilience/outageResilience_log_workflow.csv` says how the model
  computed the results.

A tool without warnings has no warnings file.

Disabled loads do not count as customers. Switching can close a disabled
or open line between two live buses to restore loads.

The model needs a radial circuit with one source, and every line needs a
length unit. A circuit built with the wizard works if it has one
substation. The model refuses several connected sources, except that
it leaves out the loads of the others if one substation is named
`source`. It also refuses the `batchedit` and `reconductor` commands. If
it cannot use the circuit, the **Resilience** tab shows why and the rest
of the study continues.

[Example outage CSV](https://github.com/nreca-bts/microgridup/blob/main/tests/fixtures/lehigh_random_outages.csv)
