# MicrogridUP v2.1.0

## Running a study

- **Retry latest attempt** offers 50% more time for each microgrid that timed out without a usable design. The increase applies to that attempt only, up to 86,400 seconds. Changing the time limit alone preserves verified solutions. Changes to loads, economics, equipment or the solver can require a fresh solve.
- **In Progress** shows each microgrid’s status and elapsed work time. A reused result appears separately from a new solve.
- **Quick solve** in Step 5 raises the relative gap target from 5% to 15%. It can finish earlier if a feasible design meets that target. Hourly dispatch and feasibility checks still apply. Time-limited results can have larger gaps. Standard remains the default.

The [Mackelroy benchmark](solver-benchmark.md) compares two generator capacity limits. Equipment defaults are unchanged.

## Reviewing a design

- **Overview** groups engineering warnings near the top of the report. A generator loading warning links to the dispatch charts, which mark the outage hours when a running generator fell below the selected minimum.
- **Compare Projects** and its CSV show solver limits, available gaps and differences between recorded MicrogridUP and OMF versions. A relative gap describes the optimization objective, not the uncertainty in each individual cost.

## Walkthrough and deployment

The [updated walkthrough](../README.md#microgridup-video-walkthrough-520) follows the Lehigh study from meter data to a 48-hour outage decision. The [example files](walkthrough/Lehigh-Example.zip), [captions](walkthrough/MicrogridUP.vtt), [chapters](walkthrough/MicrogridUP-Chapters.vtt) and [transcript](walkthrough/MicrogridUP-Transcript.txt) match the new video.

The deployment health check verifies that the running application serves the project editor, its versioned controls, both Lehigh test files and Help. It creates no projects and starts no solver jobs.
