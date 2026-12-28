# MicrogridUP Software Playbook: A User Guide

**PREPARED BY:**

NRECA Research

March 2024

Prepared by NRECA Research with funding from the Department of Defense’s
Environmental Security Technology Certification Program (ESTCP) under
award number EW20-B8-5055.

**NRECA Research Project Team**

**Lauren Khair**

Co-PI, MicrogridUP  

Senior Director of Energy Research & Resilience  

<Lauren.Khair@nreca.coop>

**David Pinney**

Co-PI, MicrogridUP

Principal Analytical Tools & Software Products

<David.Pinney@nreca.coop>

Copyright © 2024 by the National Rural Electric Cooperative Association.
All Rights Reserved.

> **Legal Notice**
>
> This work contains findings that are general in nature. Readers are
> reminded to perform due diligence in applying these findings to their
> specific needs, as it is not possible for NRECA to have sufficient
> understanding of any specific situation to ensure applicability of the
> findings in all cases. The information in this work is not a
> recommendation, model, or standard for all electric cooperatives.
> Electric cooperatives are: (1) independent entities; (2) governed by
> independent boards of directors; and (3) affected by different member,
> financial, legal, political, policy, operational, and other
> considerations. For these reasons, electric cooperatives make
> independent decisions and investments based upon their individual
> needs, desires, and constraints. Neither the authors nor NRECA assume
> liability for how readers may use, interpret, or apply the
> information, analysis, templates, and guidance herein or with respect
> to the use of, or damages resulting from the use of, any information,
> apparatus, method, or process contained herein. In addition, the
> authors and NRECA make no warranty or representation that the use of
> these contents does not infringe on privately held rights. This work
> product constitutes the intellectual property of NRECA and its
> suppliers, and as such, it must be used in accordance with the NRECA
> copyright policy.

## Acknowledgements

NRECA Research and the MicrogridUP team thank the following individuals
and organizations for their contributions to the MicrogridUP software
development and Playbook:

- Brunswick EMC (Georgia)

- NCEMC (North Carolina)

- Cobb EMC (Georgia)

- Rio Grande Electric Cooperative (Texas)

- Choctawhatchee Electric Cooperative, Inc. (CHELCO) (Florida)

- Sussex Rural Electric Cooperative (New Jersey)

- Fort Bliss (U.S. Army) (Texas), Department of Public Works

- Laughlin Air Force Base (Texas), Energy Office

- Eglin Air Force Base (Florida), Energy Office

- Picatinny Arsenal (U.S. Army) (New Jersey), Department of Public Works

- Chris Nichols, Renewables Forward

- Chris Wilkins and Laura Moorefield, Moorefield Research & Consulting,
  LLC

## Table of Contents

- [Overview](#overview)
- [Prerequisites](#prerequisites)
  - [Docker Requirements](#docker-requirements)
  - [MicrogridUP Hardware and Software Requirements](#microgridup-hardware-and-software-requirements)
  - [MicrogridUP Input Data Requirements](#microgridup-input-data-requirements)
- [Installation](#installation)
- [Using MicrogridUP](#using-microgridup)
  - [General Guidance/Tips](#general-guidancetips)
  - [Working with Projects](#working-with-projects)
  - [Creating a New Project](#creating-a-new-project)
- [Outputs](#outputs)
  - [Overview](#overview-1)
  - [Map](#map)
  - [Interconnection](#interconnection)
  - [Control](#control)
  - [Microgrids](#microgrids)
  - [Files](#files)
  - [Inputs](#inputs)
- [Appendix A: Descriptions of Input Data Requirements](#appendix-a-descriptions-of-input-data-requirements)
  - [User Goals](#user-goals)
  - [Circuit File](#circuit-file)
  - [Existing Distributed Generation](#existing-distributed-generation)
  - [Distribution System Equipment Specifications](#distribution-system-equipment-specifications)
  - [Critical Loads](#critical-loads)
  - [Metering Data](#metering-data)
  - [Full Rate Schedule](#full-rate-schedule)
  - [Outage Statistics](#outage-statistics)
  - [Weather Data](#weather-data)
  - [Resilience Metrics and Microgrid Siting](#resilience-metrics-and-microgrid-siting)
  - [Microgrid Specifications](#microgrid-specifications)
- [Appendix B: Technology-Specific Considerations for MicrogridUP Modeling](#appendix-b-technology-specific-considerations-for-microgridup-modeling)
  - [Diesel and Natural Gas Generators (Reciprocating Internal Combustion Engines (RICE))](#diesel-and-natural-gas-generators-reciprocating-internal-combustion-engines-rice)
  - [Combined Heat & Power (CHP)](#combined-heat--power-chp)
  - [Other Generators](#other-generators)
  - [PV Systems](#pv-systems)
  - [Wind Generators](#wind-generators)
  - [Energy Storage Systems (ESS)](#energy-storage-systems-ess)
  - [Codes and Standards](#codes-and-standards)

## Overview

The MicrogridUP software is a microgrid planning tool that enables
military installations and utility privatization (UP) system owners to
quickly and accurately determine microgrid investment options to improve
installation resilience. The MicrogridUP Playbook is a step-by-step
software user manual to guide U.S. military energy managers, military
advisors and contractors, and utilities through the microgrid design
process using the MicrogridUP software.

From 2021-2024, NRECA Research developed the MicrogridUP software,
leveraging previously funded Department of Energy (DOE) and national
laboratory projects. MicrogridUP supports military installation energy
resilience, defined by the U.S. Department of Defense (DoD) as “the
ability to prepare for and recover from energy disruptions that affect
mission assurance on military installations.”[^1] With decreasing costs
for renewable generation and energy storage, military planners are
exploring microgrids as a resilient and increasingly cost-effective
energy management solution to ensure continuity of critical loads.

> **What is a Microgrid?**
>
> A microgrid, as defined by the U.S. DOE, is: “a group of interconnected
> loads and distributed energy resources that acts as a single
> controllable entity with respect to the grid. It can connect and
> disconnect from the grid to operate in grid-connected or island mode.”

While other microgrid planning tools are available, they may lack the
robust elements needed to fully anticipate hardware, software, and
budgeting needs for the complex microgrid configurations needed to
provide continuity of operations for large and/or critical military
loads. The MicrogridUP tool fills this gap by enabling planners to enter
the complete set of data needed to design microgrids and networks of
microgrids for multibuilding sites at military installations, including:

- Resilience requirements (e.g., 14-day resilience requirement for U.S.
  Army installations)

- Load characterization

- Existing energy sources

- Gas and electric rates

- All relevant installation circuits—low voltage (building), medium
  voltage (distribution), and high voltage (transmission)

This software uses standard assumptions and data requirements to the
extent possible, while allowing maximum design flexibility. Based on
user inputs and locational data, MicrogridUP solves the key
computational problems in large installation microgrid design—optimal
distribution design and generation mix. Prior to release, the tool was
field-validated at four diverse military installations.

<img src="./media/image3.png" alt="Figure 1. Four test installations and the utilities that serve them through UP contracts." />
<caption><p>Figure 1. Four test installations and the utilities that serve them through UP contracts.</p></caption>

Key goals of the MicrogridUP tool are:

- Increasing resilience—100% of critical load is supported through a
  proposed microgrid design solution, including microgrids or networks
  of microgrids to serve a single critical load (e.g., server control
  room, a single building (e.g., hospital), a group of buildings (e.g.,
  military headquarters or remote artillery range), an entire campus or
  military base, or a city block or neighborhood.

- Reducing labor requirements and soft costs to design an appropriate
  microgrid—Optimization using MicrogridUP modeling results in a 30%
  (approximate) reduction in labor hours for design tasks, related
  engineering, and other soft costs compared to existing methods.

- Producing accurate cost estimates for the lifecycle of microgrid
  solution(s)—Realistic cost expectations developed to enable user to
  implement the proposed microgrid solution at the military
  installation.

MicrogridUP is a technical software designed for use by distribution
engineers and other microgrid planners with similar expertise. Although
tailored to a military use case, MicrogridUP can also be used by energy
services companies and utilities for large industrial or commercial use
cases.

The software is a web application installed by the user on a local
system using Docker (details provided in [Docker
Requirements](#docker-requirements) section). All files stay on the
local system; no information is shared beyond the system on which it is
installed. For information on microgrid cybersecurity, see the 2020
Sandia National Laboratories Report entitled [*Cybersecurity of
Networked Microgrids: Challenges, Potential Solutions, and Future
Directions*](https://www.sandia.gov/research/publications/details/cybersecurity-of-networked-microgrids-challenges-potential-solutions-and-fu-2020-12-22/).

## Prerequisites

### Docker Requirements

MicrogridUP is a web application that is installed on a local system
using Docker, a software platform designed to run containerized
applications. This means that MicrogridUP can run on any Mac, Windows,
or Linux system that supports Docker. You must install Docker Desktop
software before you can install and run MicrogridUP.

For Docker Desktop system requirements, see the appropriate link below
for your operating system:

- **Mac**: <https://docs.docker.com/desktop/install/mac-install/>

- **Windows**: <https://docs.docker.com/desktop/install/windows-install/>

- **Linux**: <https://docs.docker.com/desktop/install/linux-install/>

### MicrogridUP Hardware and Software Requirements

As mentioned above, MicrogridUP can run on any Mac, Windows, or Linux
system that supports Docker Desktop software. See the links above in
[Docker Requirements](#docker-requirements) for supported platforms.

**Note:** Because MicrogridUP is a containerized web application, all
files and data used in the analysis stay on the local system. No
information is shared beyond the system on which MicrogridUP is
installed.

### MicrogridUP Input Data Requirements

The quality of the outputs that MicrogridUP generates is directly
related to the quality of the input data it receives. The table below
specifies ideal and minimum required input data.

With the **Ideal** level of data in the table below, MicrogridUP can
return results for every load in the system. The **Minimum Required**
level of data allows for circuit-level modeling of potential microgrids.

If additional sources of data become available during the evaluation
process, they can be incorporated later.

Most fields in the MicrogridUP software include default values, which
are listed and described in [Microgrid
Specifications](#microgrid-specifications) in Appendix A. The software
will output more accurate projects and estimates if you provide actual
data for each **Data Type** below.

<table>
<colgroup>
<col style="width: 16%" />
<col style="width: 29%" />
<col style="width: 36%" />
<col style="width: 17%" />
</colgroup>
<thead>
<tr class="header">
<th>Data Type</th>
<th>Ideal</th>
<th>Minimum Required</th>
<th>Supported<br />
File Formats</th>
</tr>
</thead>
<tbody>
<tr class="odd">
<td>Meter Data for Base</td>
<td>One year of AMI data aggregated to hourly averages</td>
<td>8,760 hourly kW readings or estimates for each circuit load</td>
<td>.csv</td>
</tr>
<tr class="even">
<td>Circuit</td>
<td>Windmil/<br />
Cymedist model</td>
<td>Substation and feeder data to manually construct a circuit
model</td>
<td>.dss or .zip</td>
</tr>
<tr class="odd">
<td>GIS</td>
<td>Geographic bus coordinates in the circuit</td>
<td>Site latitude and longitude</td>
<td>Circuit or form fields</td>
</tr>
<tr class="even">
<td>Cost of Power</td>
<td>Full rate schedule</td>
<td>Energy ($/kWh) and monthly demand ($/kW) charges</td>
<td>Form fields or URDB JSON</td>
</tr>
<tr class="odd">
<td>Resilience Requirements</td>
<td>Specific resilience targets in numbers like SAIDI</td>
<td>Critical loads and required backup hours</td>
<td>Form fields</td>
</tr>
<tr class="even">
<td>Outage Statistics</td>
<td>Data from all historical outages, including locations and
equipment</td>
<td>No outage data</td>
<td>.csv</td>
</tr>
</tbody>
</table>

Figure 1. Four test installations and the utilities that serve them
through UP contracts.

For additional descriptions of input data requirements and uses, see
[Appendix A: Descriptions of Input Data
Requirements](#appendix-a-descriptions-of-input-data-requirements).

## Installation

MicrogridUP is a web application using Docker, a software platform
designed to run containerized applications. To use MicrogridUP, you must
first install the Docker Desktop software. Then you will download and
install the MicrogridUP app.

**To install MicrogridUP:**

1.  Install Docker Desktop using the instructions at the appropriate
    link below:

> **Mac**: <https://docs.docker.com/desktop/install/mac-install/>
>
> **Windows**:
> <https://docs.docker.com/desktop/install/windows-install/>
>
> **Linux**: <https://docs.docker.com/desktop/install/linux-install/>
>
> **Note:** MicrogridUP is a Linux container, not a Windows container.

2.  Open a command prompt and enter this command to download the
    MicrogridUP app:
    ```
    docker pull ghcr.io/nreca-bts/microgridup:main
    ```

3.  To start MicrogridUP, run this command:
    ```
    docker run -d -p 5001:5000 --name mgucont ghcr.io/nreca-bts/microgridup:main
    ```

4.  Once the command completes, open a web browser and navigate to
    <http://127.0.0.1:5001>.

    The MicrogridUP app should open to the Home screen below.

    <img src="./media/image4.png"/>

    For next steps, see [Using MicrogridUP](#using-microgridup).

5.  To stop using the MicrogridUP app:

    1.  Run the following with a command prompt:
        ```
        docker stop mgucont
        ```
    2.  Close Docker Desktop.

6.  To start the app again:

    1.  Open Docker Desktop.

    2.  Run the following command with a command prompt:
        ```
        docker start mgucont
        ```

    3.  Open a web browser and navigate to <http://127.0.0.1:5001>.

To upgrade, repeat steps 2-4 above. To retain your project data, migrate
the folder /data/projects/ from the original container to the new one
before deleting the old container.

## Using MicrogridUP

[Watch the NRECA Research walkthrough of MicrogridUP v2 (5:20)](https://github.com/user-attachments/assets/97c6a8ac-c330-49ff-8ef7-28e3a0306caf)

At the fictional Lehigh Air Force Base, a hospital and nine other
critical loads need 48 hours of backup power. [Estimate loads or use
meter readings (0:50)](https://github.com/user-attachments/assets/97c6a8ac-c330-49ff-8ef7-28e3a0306caf#t=50.25), [upload a circuit or use the
wizard (1:11)](https://github.com/user-attachments/assets/97c6a8ac-c330-49ff-8ef7-28e3a0306caf#t=71), then [compare the central and four-island
standby projects (4:11)](https://github.com/user-attachments/assets/97c6a8ac-c330-49ff-8ef7-28e3a0306caf#t=251).

[Download the MP4 (62 MB)](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP.mp4) ·
[English captions](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP.vtt) ·
[Chapter times](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP-Chapters.vtt) ·
[Transcript and study notes](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP-Transcript.txt) ·
[Lehigh practice files](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/Lehigh-Example.zip)

### General Guidance/Tips

MicrogridUP is a robust optimization model that incorporates a wide
range of input data. Due to the complexity of the underlying
calculations, **expect long processing times—**from 30 minutes for
simple queries to six hours or longer for more complex scenarios.

In addition, **optimization models like** **MicrogridUP can fail** for
many reasons, for example if a proposed scenario is not feasible or
requires too long to process.

To mitigate these issues, we suggest the following approaches to using
MicrogridUP:

- Start small and build up. When creating a complex project, it may be
  helpful to first run MicrogridUP with a smaller subset of data. Then
  gradually increase the complexity by adding additional critical loads,
  circuits, etc. in later projects.

- Run complex scenarios overnight.

Open the project to see the current stage, elapsed time and time since
the last log entry. During sizing, the counter includes finished REopt
jobs even if a job failed. A quiet log can be normal during a long solve.
On a rerun, **Last successful report** opens the previous results in a
separate tab. The new report replaces those results only on success.

After a failed solve, look above the log for checks specific to the
affected microgrid. Choose **Retry latest attempt** when available to
review the saved inputs and correct the settings before submitting.

### Working with Projects

When opening MicrogridUP, you should see the Home screen below.

<img src="./media/image5.png"/>

Each box on this screen represents a completed project. A **project**
consists of a set of input data and the microgrid design created by
MicrogridUP based on that data. MicrogridUP includes five example
projects (lehigh 1-5) to demonstrate the functionality of the software.
You can create a different project for each installation, or create
multiple projects for the same installation to test different sets of
assumptions or inputs.

From the Home screen you can:

- Create a new project. See [Creating a New
  Project](#creating-a-new-project).

- View the output of an existing project by clicking its title. See
  [Outputs](#outputs) for more information.

- Choose **Compare projects** when two or more projects have finished.
  Pick a baseline and an alternative, then click **Compare**. The change
  column subtracts the baseline from the alternative. Check any differences
  in loads, fuel, targets and other assumptions before attributing a change
  to the design. Open **What changed between projects?** for meter and
  equipment assignments, island settings, costs and overrides. Islands
  match by name. **Download comparison (CSV)** exports the results and
  differences. If both designs have a complete hourly replay, the same
  load year, assigned critical meters, adjusted hourly critical readings
  and one common outage target,
  **Outage starts** counts the hours when both, one or neither meets
  the target. **Download changed starts (CSV)** lists starts when only
  one design succeeds. If the targets or hourly critical demands differ,
  each design keeps its own result. The comparison explains the mismatch
  and omits the change in coverage and the changed-starts export.
  Both reports stay intact and no models run.

- Duplicate, edit, or delete an existing project.

To rename a project, open **Edit**, change **Project Name** and click
**Rename**. The saved report moves to the new name without rerunning the
study. Other changes remain in the editor. If you already submitted a
replacement circuit, submit or upload it again under the new name.

### Creating a New Project

On the Home screen, click **+ New Project**. For a quick test, click
**Load Lehigh test files**. MicrogridUP loads the hourly readings and
circuit, selects eight critical loads and previews one microgrid.
Review the settings in Steps 4 and 5 before clicking **Run Project**.

Use **Save draft** to keep one unfinished new project, including its files,
in this browser profile. Anyone using that profile can open it. Choose
**Resume draft** on New Project to return. Submit the same circuit again
to restore its critical loads and layout, then preview before running.
**Delete draft** removes the local copy and leaves the form unchanged.

To follow the video, duplicate `lehigh4mgs` on the Home screen and
choose **Edit** on the copy. Keep its ten critical meters and 48-hour
target. In Step 4, open **Generator fuel**. Under **Limit applies to**,
choose **Whole site** and enter **12,000 gallons**. Clear any individual
tank limits. This gives each of the four islands 3,000 gallons and
the single central island the full 12,000 gallons.

Open `Start-here.txt` in the [Lehigh practice files](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/Lehigh-Example.zip)
for the generator ratings and layout instructions. In **Compare**, use
central standby as the baseline and four-island standby as the alternative.

#### Step 1. Site and data

**Import interval data** converts a timestamped CSV with 15-, 30- or
60-minute readings to hourly kW. Select the interval, units (average kW
or kWh per interval) and timestamp position. Review the year and
consumption, then choose **Use hourly loads**. Resolve any gaps or
duplicates in the source file. See the [timestamped example](https://github.com/nreca-bts/microgridup/blob/main/docs/input_formats.md#timestamped-interval-csv).

**Estimate loads by building** creates a load CSV when you lack interval
data. Choose a reference climate, name a meter and select a building type.
Enter its floor area in ft², annual consumption in kWh or peak demand in kW.
Use **Add building** for more meters. After submitting a circuit you can
choose **Use circuit meter names** to start with its load names.
If only some readings are missing, select the partial load CSV and
submit the circuit. Choose **Estimate missing meters** and leave the
option to keep the existing meters checked. The editor retains their
readings and adds one synthetic column for each missing meter.
**Edit** restores the building settings applied to the saved CSV.
**Save draft** can also preserve unfinished changes to those settings.

Review the average weekday and weekend curves, annual kWh and coincident
peak. Click **Use these loads** to fill the CSV field or **Download CSV**
to save it. Use matching meter names in the circuit wizard or uploaded
DSS. Regenerate the file after changing the load year or estimates.
Growth and additional load profiles still apply to these values.

These estimates use [REopt's EnergyPlus profiles](https://github.com/NatLabRockies/REopt.jl/tree/9dafc721f85ea7a383183faa2f5d9a30bc8e4b0a/data/load_profiles)
and [DOE commercial reference buildings](https://www.energy.gov/cmei/buildings/commercial-reference-buildings).
Area scaling multiplies the reference annual kWh by the ratio of actual
to reference area. The year sets the starting weekday. The model does
not recreate actual site weather, holidays or occupancy. Buildings of
the same type in one climate share an hourly pattern. Check estimated
loads against bills or meter data before relying on a result.

1. Enter a unique project name using lowercase letters, digits and hyphens.
2. Choose a load CSV with one column per meter and 8,760 hourly kW
   readings per column. Check the load year. New projects suggest the
   most recent complete nonleap year. Open **Load growth and additional
   profiles** to adjust demand. See the
   [CSV formats and examples](https://github.com/nreca-bts/microgridup/blob/main/docs/input_formats.md).
3. Supply a circuit using one of the options below. Check the meter
   counts after submitting. Each circuit load needs a matching profile,
   including loads outside the proposed microgrids.

Open **Load duration curve** to see how often demand reaches each level.
The preview starts with all CSV meters. After circuit submission it uses
the matched circuit loads. It applies global growth, then meter growth,
then the additional profile (8,760 hourly kW values in one column without
a heading). The peak before adjustments uses the original readings.
Load factor is average demand divided by peak demand. Net exports count
as zero demand.

**Upload circuit from file**

Choose an OpenDSS file (.dss) or a ZIP containing the circuit and every
file it reads. If there are several .dss files, name the entry point
`master.dss`. Include existing generation and storage. If the circuit
lacks geographic coordinates, enter latitude and longitude in decimal
degrees. Click **Upload** and review any import notes. The circuit must
contain at least one load.

**Build circuit manually**

1. Enter the site's latitude and longitude in decimal degrees. Use a
   location inside the site, such as the substation, to estimate solar
   and wind resources.
2. Check the substation voltage (initially 2.4 kV). The example feeder
   has 10 kW of solar, 5 kW of wind, a 10 kW generator and a 5 kW / 20 kWh
   battery. Edit or remove these assets to match the equipment already
   installed at your site.
3. Under **Add new**, choose **load**, select a meter from the CSV and
   choose the feeder that serves it. A single feeder is preselected.
   Choose **All remaining meters** to assign the rest together. Click
   **Add Element**.
4. Check peak kW and choose **Power factor** or **kvar at peak** for
   each meter. New loads start at 0.95 lagging. At 35 kW this gives
   11.50 kvar. Use negative values for leading loads or a power
   factor of 1 for zero kvar. The selected value stays fixed if you
   replace the CSV. Hourly kvar scales with hourly kW.
   Each meter starts with one three-phase service. Adjust the service
   counts for disconnect costs. Deleting a substation or feeder also
   removes its downstream elements after confirmation.
5. Click **Submit circuit**. If you change the circuit, its coordinates
   or the circuit source, resubmit or upload it and check the critical
   loads and outage location again.

The Circuit Builder models balanced three-phase loads at the substation's
line-to-line voltage. Under each feeder’s **Advanced** settings, enter
length in feet and normal ampacity in amps. Defaults are 1,333 ft and
400 A. The emergency rating is 1.5 times normal. Each feeder uses the
[OpenDSS default line impedance](https://opendss.epri.com/Line.html)
per 1,000 ft. Check bus voltages and delivered power. A converged solution
can still serve much less than the specified kW at low voltage. Upload
a circuit if these assumptions do not match your system.

After submitting or uploading a circuit, check the OpenDSS snapshot in
Step 1. It uses the circuit’s own load and generator settings. The wizard
sets each meter to its individual maximum, which can overstate simultaneous
demand. The CSV summary shows the highest combined hourly kW alongside
the sum of the separate peaks. Check equipment units if a rating reaches
ten times the site peak. Warnings about thermal limits, voltage outside
0.95–1.05 pu or a failed snapshot are advisory. They do not replace the
hourly power flow and outage checks.

Older wizard projects retain their original 660 kvar per load. To update
one, open **Edit** and click **Use 0.95 PF for unchanged legacy loads**
or enter the measured values individually. Check the service counts and
coordinates, then click **Submit circuit** to regenerate the ratings,
feeder units and voltage bases. Review critical loads and partitions
before running.

#### Step 2. Backup requirements

Select at least one meter to keep powered during an outage. Use **Find
a meter** to filter the list. Set the outage duration in whole hours
from 1 through 8,760. The default is 48 hours.

Check the coincident peak and energy for the selected meters. This
estimate includes load growth and adds the additional profile if its
meter is critical.
REopt sizes each microgrid for one outage around that island's own
critical peak. Check the Overview results for other start times.

Open **Control simulation and historical outages** for two optional tests.

- To test all islands together around the combined critical peak, choose
  a line under **Outage Location(s)**. The list shows the first line on
  each path from the substation. Choose **Other lines...** to enter
  comma-separated line names. **None (no outage simulation)** skips
  Control. Sizing still uses the specified duration.
- Upload an outage history CSV to [replay recorded
  interruptions](#historical-outage-replay) against the proposed design.

#### Step 3. Microgrids

New projects start with **Critical Loads**, which groups critical meters
by working upstream. **Bottom-Up** starts at feeder ends. **Branch**
divides the circuit at a branching bus.

These three methods require a preview. Choose an available count and
click **Preview partitions**. A single available count is preselected.
For **Critical Loads** on a new project, a single verified count also
starts the preview automatically. Changing the circuit, critical loads,
method or count requires a new preview.

For **Manual** or **Load Grouping**, enter a count, click **Go** and
assign at least one load to each group.

- **Manual** uses your explicit assignments. Assign every critical load
  and specify the existing generation for each island.
- **Load Grouping** includes all loads behind the selected switches.
  If you leave critical loads unassigned, preview to verify coverage.

For uploaded circuits you can specify the generation bus and isolation
switch for each group. The wizard chooses these automatically. Preview
the groups to check boundaries and enable overrides in Step 5.

The preview includes $250,000 per island for design, controls and the
SCADA switch, plus meters and relays for all assigned loads. This
subtotal excludes generation and storage. Adjust disconnect costs in
Step 4.

#### Step 4. Equipment and economics

Select the equipment MicrogridUP may add. New projects allow solar,
batteries and standby generators. Enable wind if appropriate. Check
installation costs and capacity limits. Expand each technology's
settings to adjust minimum sizes, battery reserve and replacement,
generator operation or depreciation.

**Set the fuel budget.** Under **Generator fuel**, enter the usable
gallons and delivered price per gallon. The limit covers existing and
new generators. The default is 12,000 gallons for the whole site at
$3 per gallon. Replace these estimates with site data.

- **Whole site** reserves individual tank limits first, then divides
  the remaining gallons equally among the other islands. Four islands
  get 3,000 gallons each by default. If one has a 6,000-gallon tank
  limit, the other three get 2,000 gallons each. The sum of the tank
  limits cannot exceed the site total. If every island has an override,
  any unassigned fuel stays unused.
- **Each microgrid** applies the entered gallons to each island unless
  overridden. Older studies with per-microgrid limits retain this mode.
  Check the total when comparing different numbers of islands.

Once the layout is known, switching between **Whole site** and **Each
microgrid** converts the displayed gallons to preserve the current
allocation. Review the total after any change. To enter a tank limit
after previewing, click **Edit tank limits by microgrid**. A blank
field uses the automatic allocation shown. Enter zero for a location
with no usable fuel.

**Check rates and financing.** Enter energy and monthly demand charges,
or open **Custom tariff and curtailment** to supply a URDB rate. Check
export terms separately. New projects assume no exports or investment
tax credits. Enter percentages as displayed, e.g. 8.3 for an 8.3%
discount rate or 30 for a 30% investment tax credit. See [Microgrid
Specifications](#microgrid-specifications) for the other defaults.

The diesel hours estimate divides the allocated gallons times 13.1 kWh/gal
by that island’s peak critical kW. It assumes enough generator capacity and
constant output. It does not model dispatch, storage or renewable generation.
Expand **Fuel for critical loads by microgrid** to see the gallons needed
at the same conversion rate for two windows. The sizing window contains
the peak. The highest consumption window uses the most energy across
all possible starts, including windows that continue into January.
The margin compares the tank allocation with this larger requirement.
These screening estimates cannot establish outage survival. See
**Critical load coverage** in the finished report for outage replay.

#### Step 5. Review and run

1. Review the outage tests, cost subtotal, equipment, fuel allocation,
   rates and overrides. Use the button beside **Run Project** to go to
   the first incomplete step.
2. For an exception such as a different installed cost, open
   **Per-microgrid overrides**, select the island, click **+**,
   select the parameter and enter its value. Review the project
   summary for all active overrides, including tank limits from Step 4.
3. If you preview again, overrides follow islands with the same circuit,
   loads, switch, generation bus and existing equipment. Review any
   unmatched settings. Re-enter those you want to keep on the new
   islands before clicking **Discard unmatched overrides**.
4. Open **Simulation settings** if you need to change the interconnection
   analysis length, REopt time limit or solve mode. Click **Run Project** when
   ready. The status page refreshes until the [results](#outputs) open.

## Outputs

MicrogridUP produces the following outputs for each modeled microgrid
project: overview of the economics and resilience of the design;
one-line and GIS displays of the proposed microgrid solution; results of
the interconnection and control simulations; and detailed design
results. Each output is on a separate tab—Overview, Map,
Interconnection, Control, Microgrids, Files, and Inputs—and most output
tabs include graphs or images. Where relevant, tabular outputs are also
included for easy export to other tools such as Microsoft Excel.

Open a tab or individual microgrid and copy the address to share that
view with someone who can access the project. Back and Forward revisit
earlier tabs. A link to a missing island opens Overview.

In Overview, expand **Equipment procurement** to compare existing
equipment, new purchases and total capacity in service. Replacing a
battery can retire existing capacity. Print includes the expanded details
and restores the interactive view afterward.

### Rerunning a design

MicrogridUP preserves uploaded readings in `loads_original.csv`. Each run
starts with that file, applies global and meter-specific growth, then adds
the optional profile to its selected meter. The adjusted `loads.csv` feeds
the simulations. In Edit, clear the reuse checkbox to remove a saved
additional profile or upload a replacement. Older projects with only
adjusted readings open with growth reset to zero and profile reuse off.
To change those adjustments, upload the original readings. Select reuse
to add the saved profile to those readings.

### Overview

The Overview tab provides results of the full design with the following
outputs:

- Open **What drove these results?** to inspect zero hosting capacity,
  no new generation, negative NPV or missed outage targets when present.
  Use **Refresh report** on Home to update an older Overview from saved results.

- Financial Summary shows capital costs and net present value (NPV) for
  each island. Each REopt run uses the island's assigned meters for normal
  operation and its assigned critical meters during the outage. The summary
  adds capital costs and calculates coincident peaks from the hourly profiles.
  It omits a portfolio NPV for multiple islands. Evaluating one shared utility
  bill requires a joint dispatch to value peak shaving correctly.

- Critical load coverage counts the hourly outage starts when each island
  meets its target. The joint count requires all islands to meet their
  respective targets at the same start. A separate row shows the pooled
  estimate when available. A missing hourly replay leaves the joint count
  unavailable. Peak power shortfall subtracts available solar and wind
  output and the full generator and battery kW ratings from critical
  demand. It ignores network losses, fuel limits and battery state of
  charge. Small deficits may reflect rounding in the solver export.
  Annual diesel use includes the sizing outage. Grid-connected operating
  hours exclude it. Check these figures before using the cost estimates.

- Average outage survival for multiple islands uses the first island to
  lose critical service for each of 8,760 common outage starts. The summary
  averages those durations. It leaves this value blank if hourly survival
  results are unavailable. This average is not a guarantee of service.

- Microgrid Load and Generation—breakdown of existing generation and
  loads.

- Microgrid Generation Mix, Existing and New—suggested new generation
  additions and how this compares to the load that needs to be served

- User Warnings—warnings about assumptions made within MicrogridUP (such
  as decommissioning of storage, which can’t be integrated due to power
  limitations).

- Distribution Upgrades needed to create Microgrids—detailed list of all
  distribution upgrades that will be necessary to host the microgrids.

<img src="./media/image11.png"/>
<caption><p>Figure 1. Screenshot of sample graphs from Overview tab</p></caption>

### Map

The circuit preview and Map tab include a schematic you can use without
map tiles or online mapping libraries. Select a load to locate it on
the circuit. The interactive map needs its online resources for editing.
Use **Refresh report** to add the schematic to an older saved map.

The Map tab includes a GIS map of modeled microgrid or network of
microgrids, with different colors indicating distinct microgrids. This
image illustrates how the buildings and circuit align and displays the
circuit and microgrid boundaries along with geospatial map tiles. You
can inspect each of the generation resources added to the circuit model
and their detailed specifications. Should you need to manually adjust
the circuit, the overlaid one-line interface allows full editing
support.

<img src="./media/image12.png"/>
<caption><p>Figure 2. Screenshot of sample microgrid map from Map tab</p></caption>

### Interconnection

The Interconnection tab shows hourly power flow with the proposed
microgrids during normal operation. The charts include the following
measurements where available.

- Generator Output shows generator kW by phase.

- Load Voltage shows voltage by load and phase, with reference lines
  at 0.95 and 1.05 per unit.

- Voltage Source Output shows real power in kW by source and phase.

- Tap Position shows regulator settings over time.

Traditional Hosting Capacity By Bus tests additional generation at one
load bus at a time on a snapshot of the original circuit. Do not sum
the bars. Each limit shows the highest passing kW found in that search.
The color identifies the constraint at the next failing trial or marks
the test ceiling if no violation was found.

Check the warnings above the table. An existing overload or voltage
above 1.05 per unit anywhere on the circuit can produce a zero result
at several buses. The table also flags voltages below 0.95 per unit
for review. Low voltage alone does not stop the hosting search.
If a bus could not be solved, its capacity is unknown.

<img src="./media/image13.png"/>
<caption><p>Figure 3. Screenshot of sample graph from Interconnection tab</p></caption>

### Control

Control simulates one simultaneous outage around the first maximum of
the combined hourly critical load. The window shifts at a year boundary
to keep the full duration inside the year. If islands request different
durations, Control uses the longest and identifies differences from each
island’s sizing interval. If **Outage Location(s)** was left on **None
(no outage simulation)**, the control simulation is skipped and the
Control tab says so instead. The Control tab includes graphics depicting:

- Generator Output—maximum output required of generators.

- Load Voltage shows critical-meter traces. Check the warnings for
  excursions below 0.95 or above 1.05 per unit and missing observations.

- Tap Position and Switching shows regulator taps and switch commands.
  The switch trace holds each commanded state until the next change.
  A value of 1 means closed and 0 means open.

- Battery Cycles During Analysis Period—number of battery cycles during
  the critical outage.

- Fossil Genset Loading Percentage—fossil generator loading during the
  critical outage.

  - Check the simulated loading against equipment ratings. The control
    simulation flags generator overload and reverse power. Revise the
    equipment or dispatch assumptions and rerun the design as needed.

- Diesel and Natural Gas Equivalent Consumption During Outage by
  Microgrid—fuel requirements for the fossil generators on the
  microgrids. This is used to calculate the amount of fuel storage
  needed, which impacts price as well as land required to develop the
  microgrid.

  - The diesel table covers 20–2,250 kW generators and the natural gas
    table covers 20–1,000 kW. For positive output the calculation uses
    loading between 25% and 100%, with the nearest endpoint beyond that
    range. Idle and reverse power hours contribute no fuel. If a running
    generator falls outside a table's size range, the report marks the
    affected fuel, storage area and totals as unavailable and omits the
    corresponding bar. The loading chart still shows actual simulated
    output, including overloads.

- The control report lists the minimum monitored voltage on critical
  loads and the hours when renewables and storage alone fall short.
  An ideal source can absorb excess output or supply more than its
  rating. Check the Overview warnings for these hours before accepting
  a design. A renewable-only manual power balance cannot verify voltage.

- The motor current table estimates nominal line current in amperes,
  assuming 50% motor load and unity power factor. Hourly power flow
  cannot determine black-start inrush or size a capacitor bank. Those
  estimates require starting currents, start sequencing and transient
  voltage limits.

<img src="./media/image14.png"/>
<caption><p>Figure 4. Screenshot of sample graphs from Control tab</p></caption>

### Historical outage replay

OMF's outageResilience model replays each recorded outage on the circuit
without the microgrids and on the circuit with them. It works out which
loads lose power from the circuit's protective devices and switching. The
**Resilience** tab shows the model's own page.

The replay assumes noncritical meters are shed. In a sustained outage a
microgrid carries its critical meters for REopt's simulated survival hours
at the outage's starting month, day and hour, after 10 seconds without
power while it takes over. Outages of the same microgrid share the first
outage's hours if they overlap or one starts when another ends. Any gap
starts new hours. The replay does not simulate recharge or refueling
during that gap. February 29 uses the hours of February 28. The hours of a
leap load year end on December 30, so a December 31 start receives no
backup. A fault inside a microgrid gets no backup from it.

Rows of the CSV that cannot be replayed, such as one with an unknown or
blank component ID, are left out. The top of the tab links to
`microgridUP_resilience_warnings.csv`, which lists these rows with the
reasons, and to `microgridUP_resilience_workflow.csv`, which says what
MicrogridUP did before the model ran. It also links to the model's own
warnings, `outageResilience_log_warnings.csv`, and to
`outageResilience_log_workflow.csv`, which says how the model computed the
results. Older runs without an hourly survival series use their reported
mean, and a warning names those microgrids. Check the warnings before
relying on the comparison.

### Microgrids

Two optional comparisons are separate from the island results.

- **mgCentral** pools the assigned meters and existing equipment when two
  or more islands share compatible REopt settings. It uses the first
  island's location, one set of capacity limits and an outage around the
  combined critical peak. For a whole-site fuel budget, it combines the
  allocated gallons even if the tank limits differ. With **Each
  microgrid**, it uses one island's limit and requires matching limits.
  This sizing run excludes switching design, distribution upgrades and
  power flow. Evaluate those by creating an explicit single-island project.
- **mgEconomic** uses the full site, including unassigned meters, without
  an outage requirement. It uses project-wide technology choices and
  equipment limits. With a whole-site budget it uses the combined fuel
  allocations. It estimates economic potential only.

REopt treats storage as new. The Overview credits existing storage only up
to the selected power and energy ratings. This accounting adjustment does
not model existing storage as a free asset in the optimization. Rerun saved
projects to regenerate outputs from the corrected inputs.

MicrogridUP passes the configured PV, wind and generator capacity limits
to REopt. The outage peak alone cannot determine these limits. For example,
a 10 kW load needs at least 50 kW of PV at a 20% production factor if no
other resource can serve it.

The Microgrids tab includes detailed annual results for the generation
additions and annual energy consumption and generation. Because outages
are infrequent and outage costs are difficult or impossible to
calculate, the economics of normal operation will dominate those of
operation during an outage. The Microgrids tab includes outputs for each
individual microgrid in the system, with graphics depicting:

- Lifetime Financial Comparison Overview

- Generation Overview

- Generation Serving Load

- Solar Generation Detail

- Wind Generation Detail

- Fossil Generation Detail

- Storage Charge Source

- Storage State of Charge

- Resilience Overview – Longest Outage Survived

- Outage Survival Probability

- Input Data

<img src="./media/image15.png"/>
<caption><p>Figure 5. Screenshot of sample graphs from Microgrids tab</p></caption>

### Files

The Files tab includes a list of files used and generated the
MicrogridUP analysis.

### Inputs

The Inputs tab displays all input values provided by the MicrogridUP
user.

## Appendix A: Descriptions of Input Data Requirements

This appendix describes the inputs to MicrogridUP. For more detail on
the techno-economic analysis, see the
[REopt Web Tool User Manual](https://reopt.nrel.gov/tool/reopt-user-manual.pdf).

### User Goals 

- Description: Resilience and operational goals for the target
  facilities. Includes providing for both long-term outages and
  shorter-term disruptions. Includes specific requirements/restrictions
  for distributed generation options (especially renewable generation
  goals and net-metering status). Should be coordinated with the base
  utility and water plan.

- Use: Design of the microgrid options depends on the user’s resilience
  requirements as well as restrictions on the use of new fossil and
  renewable generation.

- Source: Customer

### Circuit File

- Description: Full Windmil/Cymdist data model (including GIS data
  showing physical locations of buildings and other assets).

- Use: MicrogridUP does an economic analysis which includes selected
  existing generation equipment, then runs a power-flow model using full
  circuit data.

- Source: Owner of distribution system

### Existing Distributed Generation

- Description: Optional list of existing distributed generation, both
  renewable and fossil-based (e.g., combined heat and power (CHP),
  solar, wind, and energy storage.) Renewable generation should include
  type and capacity (both DC and AC if applicable). Fossil generation
  should include type, fuel source, fuel storage capacity, and age. This
  category also includes existing backup generation that could be used
  in microgrid operations.

- Use: MicrogridUP does an economics analysis which includes existing
  distributed generation sources that could be used with the microgrid.

- Source: Customer

### Distribution System Equipment Specifications

- Description: Technical specifications of equipment in existing
  distribution system which might need to be used in the microgrid,
  including any existing capabilities for providing distribution system
  and building-level load management. Equipment includes applicable
  switches, relays, and load control options for feeders, line sections,
  building, or sub-building loads.

- Use: Required for power-flow analysis, especially to identify
  equipment which may need to be upgraded/replaced for a microgrid
  project.

- Source: Customer, owner of distribution system (likely multiple
  documents)

### Critical Loads

- Description: Prioritized list of critical loads, defined as loads that
  must be powered during resiliency events. These loads must be
  identified with facilities on the circuit model.

- Use: Critical loads are used to determine the most cost-effective
  solutions. Prioritized lists are used to implement “Fast Load
  Shedding” control schemes, if necessary.

- Source: Customer

> **Is your military base able to sub-meter individual buildings and
> loads?**
> 
> Sub-metering allows the installation to control which buildings or
> portions of a circuit may be “islanded," or included inside the
> microgrid.
> 
> **What:** Loads that must be supported during an external outage.
> 
> **Need:** Defined size, duration, location, to be able to design an
> optimal microgrid.

### Metering Data

- Description: One year of hourly electric demand in kW per meter.
  Match each meter to a circuit load using the
  [load CSV format](https://github.com/nreca-bts/microgridup/blob/main/docs/input_formats.md).

- Use: Historical load data is used to simulate system performance in
  both the economic optimization and power-flow modeling parts of
  MicrogridUP. One year of detailed data is needed both to show load
  profiles (time of use over a single day) and seasonal variations in
  total energy requirements.

- Source: Customer and customer utilities

### Full Rate Schedule

- Description: Details of the electric utility rate structure, include
  rate name, fixed charges, energy charges (kWh), and demand charges
  (kW). Details should include time-of-use energy rates, seasonal
  variation in energy and demand, coincident/non-coincident demand
  charges if applicable, net metering or distributed generation “buy-in”
  options, and gas supply contract.

- Use: MicrogridUP uses these rates to estimate and optimize operating
  costs for future microgrids including savings from renewable
  generation. The data is also used to estimate the value of ancillary
  services such as net-metered energy and peak shaving.

- Source: Customer and customer utilities

### Outage Statistics

- Description: Data from all historical outages, including locations and
  equipment (optional)

- Use: This information is needed to define goals for the microgrid and
  to evaluate the ability of the microgrid to manage resilience events
  of differing durations.

- Source: Customer

### Weather Data

- Description: MicrogridUP accesses weather data, especially solar
  insolation and wind resource, through the REOpt performance software;
  there is no need to supply it separately.

- Use: This data is used to calculate performance of existing and
  proposed renewable generation.

- Source: MicrogridUP

### Resilience Metrics and Microgrid Siting

- Description: A core input to MicrogridUP is the minimum survival time
  for critical loads (e.g., 336 hours in the case of Army resilience
  goals) which is called the Critical Outage. Each load in the project
  is classified as critical or non-critical. During outage simulations,
  MicrogridUP commands the microgrid to shed the non-critical loads. The
  result is a set of microgrids sized precisely for the critical loads,
  minimizing capital cost. Our military partners have validated that
  this is the most important resilience metric overall for mission
  success and continuity.

- Use: MicrogridUP also calculates average outage survival time for a
  given microgrid solution considering outages of all possible lengths
  and starting hours. This often exceeds the critical survival time,
  which is an ancillary benefit of microgrid deployments.

- Source: Customer

### Microgrid Specifications

Each island has a set of loads, an isolation switch, a generation bus
and any existing equipment. The optional fault in Step 2 tests the
design. Step 3 sets the island boundaries.

These defaults apply to new projects. Review saved settings when
editing an older project. Step 5 overrides apply to individual islands.

**Table 1. Project, backup, rate and simulation settings**

<table>
<colgroup>
<col style="width: 35%" />
<col style="width: 18%" />
<col style="width: 46%" />
</colgroup>
<thead>
<tr class="header">
<th><strong>Field Name</strong></th>
<th><strong>Default Value</strong></th>
<th><strong>Description</strong></th>
</tr>
</thead>
<tbody>
<tr class="odd">
<td><strong>Project Name</strong></td>
<td>(blank)</td>
<td>Use a unique name with lowercase letters, digits and hyphens.</td>
</tr>
<tr class="even">
<td><strong>Load Data (.csv)</strong></td>
<td>(none)</td>
<td>One year of hourly kW by meter. See the
<a href="https://github.com/nreca-bts/microgridup/blob/main/docs/input_formats.md">load CSV format</a>.</td>
</tr>
<tr class="odd">
<td><strong>Load year</strong></td>
<td>Last complete nonleap year</td>
<td>Choose the calendar year represented by the 8,760 readings.</td>
</tr>
<tr class="even">
<td><strong>Description</strong></td>
<td>(blank)</td>
<td>Include an optional description of the project. Max 140
characters.</td>
</tr>
<tr class="odd">
<td><strong>Global Load Growth (%)</strong></td>
<td>0</td>
<td>Percentage increase applied to all hourly readings.</td>
</tr>
<tr class="even">
<td><strong>Meter growth (%)</strong></td>
<td>(none)</td>
<td>Select a meter and enter its percentage. For bulk changes open <strong>Edit as JSON</strong>. For example,
<code>{"004": 10}</code> increases meter 004 by 10% after global growth.</td>
</tr>
<tr class="odd">
<td><strong>Outage Duration (hours)</strong></td>
<td>48</td>
<td>Enter 1 to 8,760 whole hours. Each microgrid must sustain its critical
load during one outage around its own critical peak. Check the Overview
for coverage at other start hours.</td>
</tr>
<tr class="even">
<td><strong>Outage Location(s)</strong></td>
<td>None (no outage simulation)</td>
<td><p>The line or lines in the circuit where the outage of the control
simulation takes place. The dropdown shows <strong>Please submit
circuit</strong> until a circuit is uploaded or submitted in Step 1. It
then lists the first line on each path out of the substation, because
an outage on such a line cuts everything behind it off from the grid.
For a circuit built manually, these lines are its feeders.</p>
<p>Choose <strong>Other lines...</strong> to type the names of any lines
in the circuit, separated by commas, for example
<code>line_1,line_2</code>. Every name must be the name of a line in the
circuit.</p>
<p>Choose <strong>None (no outage simulation)</strong> to skip the
control simulation. The microgrids are still sized to sustain the
critical load for the Outage Duration.</p></td>
</tr>
<tr class="odd">
<td><strong>Outage history (.csv)</strong></td>
<td>(none)</td>
<td>Optional historical replay. See the
<a href="https://github.com/nreca-bts/microgridup/blob/main/docs/input_formats.md">outage CSV format</a>.</td>
</tr>
<tr class="even">
<td><strong>Value of lost load ($/kWh)</strong></td>
<td>1</td>
<td>Specify the value of lost load during a power outage in $/kWh.</td>
</tr>
<tr class="odd">
<td><strong>Energy price ($/kWh)</strong></td>
<td>0.12</td>
<td>Energy charge per kWh.</td>
</tr>
<tr class="even">
<td><strong>Demand charge ($/kW-month)</strong></td>
<td>20</td>
<td>Monthly demand charge per kW.</td>
</tr>
<tr class="odd">
<td><strong>Allow exports?</strong></td>
<td>No</td>
<td>Enable only if the site can export to the grid.</td>
</tr>
<tr class="even">
<td><strong>Export credit ($/kWh)</strong></td>
<td>0.034</td>
<td>Payment per kWh exported. Applies only when export is enabled, including
with a custom tariff. A price of zero allows unpaid exports.</td>
</tr>
<tr class="odd">
<td><strong>Allow curtailment?</strong></td>
<td>Yes</td>
<td>Allows for excess distributed generation to be automatically
curtailed.</td>
</tr>
<tr class="even">
<td><strong>Custom tariff (URDB JSON)</strong></td>
<td>(none)</td>
<td>A custom rate in <a href="https://openei.org/services/doc/rest/util_rates/?version=7">URDB
JSON format</a> replaces the energy price and demand charge. Export
terms apply separately. You can create a rate with the
<a href="https://reopt.nlr.gov/tool/custom_tariffs">REopt tariff builder</a>. The keys energyratestructure,
energyweekdayschedule, and energyweekendschedule are required. Demand charges,
tiers, and fixed charges are optional. Rate periods are zero-indexed. See the <a
href="https://natlabrockies.github.io/REopt.jl/dev/reopt/inputs/#ElectricTariff"><u>REopt.jl
ElectricTariff inputs</u></a> for the full list of recognized keys.</td>
</tr>
<tr class="odd">
<td><strong>Analysis period (years)</strong></td>
<td>25</td>
<td>Financial analysis period from 2 to 75 years. Check the battery
replacement years against this period.</td>
</tr>
<tr class="even">
<td><strong>Discount rate (%/year)</strong></td>
<td>8.3</td>
<td>Rate used to discount future costs and savings. Use an after-tax rate
for a taxable host. Hold this rate constant when comparing net present
values across designs.</td>
</tr>
<tr class="odd">
<td><strong>O&amp;M escalation (%/year)</strong></td>
<td>2.5</td>
<td>Annual nominal increase in operations and maintenance costs.</td>
</tr>
<tr class="even">
<td><strong>Single-phase disconnect ($)</strong></td>
<td>300</td>
<td>Unit cost of a single-phase AMI disconnect.</td>
</tr>
<tr class="odd">
<td><strong>Three-phase disconnect ($)</strong></td>
<td>20000</td>
<td>Unit cost of a three-phase relay.</td>
</tr>
<tr class="even">
<td><strong>Interconn. Time Steps (hours)</strong></td>
<td>480</td>
<td>Step 5 accepts 1 to 480 hourly power-flow steps for normal operation.</td>
</tr>
<tr class="odd">
<td><strong>Maximum REopt Run-time (seconds)</strong></td>
<td>240</td>
<td>Enter 30 to 86,400 seconds. If REopt reaches the time limit with
a solution, MicrogridUP checks its hourly load balance, outage dispatch,
generator and battery limits, and fuel use. The Overview and individual
report flag a time-limited result. A longer run may find a lower cost.
If a microgrid times out without a usable solution, select <strong>Retry latest attempt</strong>.
You can allow 50% more time for just the timed-out microgrids, up to 86,400 seconds.
The retry reuses verified results when only the time allowance changes.
The running page shows the status and elapsed time of each microgrid.</td>
</tr>
<tr class="even">
<td><strong>REopt solve mode</strong></td>
<td>Standard (5% gap target)</td>
<td>Quick solve raises the relative gap target to 15% for the whole project.
REopt can stop sooner when the cost of a feasible design is close enough
to the solver’s lower bound. A lower-cost design may exist. The time limit
and feasibility checks stay the same. A time-limited result can have a
larger gap than the target.</td>
</tr>
</tbody>
</table>

**Table 2. Equipment and fuel settings in Step 4**

Capacity limits apply separately to each microgrid. To specify a fixed
addition, set its minimum and maximum to the same value. For instance,
enter 350 kW for both generator limits to add exactly 350 kW. Verify
that site space and interconnection limits can accommodate the result.

<table>
<colgroup>
<col style="width: 35%" />
<col style="width: 18%" />
<col style="width: 46%" />
</colgroup>
<thead>
<tr class="header">
<th><strong>Field Name</strong></th>
<th><strong>Default Value</strong></th>
<th><strong>Description</strong></th>
</tr>
</thead>
<tbody>
<tr class="odd">
<td><strong>Solar cost ($/kW DC)</strong></td>
<td>1600</td>
<td>Installed PV cost per kW of DC capacity.</td>
</tr>
<tr class="even">
<td><strong>Solar maximum (kW DC)</strong></td>
<td>10000</td>
<td>Maximum new solar capacity in addition to existing PV. Set to zero to
exclude new solar.</td>
</tr>
<tr class="odd">
<td><strong>Solar tax credit (%)</strong></td>
<td>0</td>
<td>Enter the applicable investment tax credit as a percentage from 0 to 100.</td>
</tr>
<tr class="even">
<td><strong>Solar minimum (kW DC)</strong></td>
<td>0</td>
<td>Minimum new solar capacity. Check land and interconnection constraints
before setting a positive minimum.</td>
</tr>
<tr class="odd">
<td><strong>Solar MACRS (years)</strong></td>
<td>0</td>
<td>MACRS schedule for financial analysis. Possible inputs are 0, 5 and
7 years. Set to zero to disable accelerated depreciation accounting for
solar.</td>
</tr>
<tr class="even">
<td><strong>Battery energy cost ($/kWh AC)</strong></td>
<td>420</td>
<td>Cost per kWh of stored energy, including the battery pack.
REopt sizes the battery energy capacity and power rating separately.</td>
</tr>
<tr class="odd">
<td><strong>Battery power cost ($/kW AC)</strong></td>
<td>840</td>
<td>Cost per kW for the inverter and other power components. Add the cost
of energy capacity to estimate the total. For example, at the default
prices, a 5 kW / 10 kWh battery costs 5 × $840 + 10 × $420 = $8,400.</td>
</tr>
<tr class="even">
<td><strong>Battery tax credit (%)</strong></td>
<td>0</td>
<td>Enter the applicable investment tax credit as a percentage from 0 to 100.</td>
</tr>
<tr class="odd">
<td><strong>Battery energy maximum (kWh AC)</strong></td>
<td>100000</td>
<td>Specify the maximum desired battery capacity in kWh.</td>
</tr>
<tr class="even">
<td><strong>Battery power maximum (kW AC)</strong></td>
<td>10000</td>
<td>Specify the maximum desired battery power in kW.</td>
</tr>
<tr class="odd">
<td><strong>Minimum state of charge (%)</strong></td>
<td>20</td>
<td>Minimum stored energy as a percentage of battery energy capacity.</td>
</tr>
<tr class="even">
<td><strong>Battery energy minimum (kWh AC)</strong></td>
<td>0</td>
<td>Specify the minimum desired battery capacity in kWh.</td>
</tr>
<tr class="odd">
<td><strong>Battery power minimum (kW AC)</strong></td>
<td>0</td>
<td>Specify the minimum desired battery power in kW.</td>
</tr>
<tr class="even">
<td><strong>Battery MACRS (years)</strong></td>
<td>0</td>
<td>MACRS schedule for financial analysis. Possible inputs are 0, 5 and
7 years. Set to zero to disable accelerated depreciation accounting for
batteries.</td>
</tr>
<tr class="odd">
<td><strong>Inverter replacement ($/kW AC)</strong></td>
<td>410</td>
<td>Replacement cost per kW of inverter power in today's dollars.</td>
</tr>
<tr class="even">
<td><strong>Cell replacement ($/kWh AC)</strong></td>
<td>200</td>
<td>Replacement cost per kWh of battery capacity in today's dollars.</td>
</tr>
<tr class="odd">
<td><strong>Inverter replacement year</strong></td>
<td>10</td>
<td>Year to replace the battery inverter or other power components.</td>
</tr>
<tr class="even">
<td><strong>Cell replacement year</strong></td>
<td>10</td>
<td>Year to replace the battery cells.</td>
</tr>
<tr class="odd">
<td><strong>Generator cost ($/kW)</strong></td>
<td>1000</td>
<td>Installed cost per kW of new diesel generation.</td>
</tr>
<tr class="even">
<td><strong>Generator maximum (kW)</strong></td>
<td>10000</td>
<td>Maximum new generator capacity on this island.</td>
</tr>
<tr class="odd">
<td><strong>Run only during outages?</strong></td>
<td>Yes</td>
<td>Choose No to allow the generator to run while the grid is available.
Grid-connected operation draws on the same fuel budget.</td>
</tr>
<tr class="even">
<td><strong>Generator minimum (kW)</strong></td>
<td>0</td>
<td>Minimum new generator capacity on this island.</td>
</tr>
<tr class="odd">
<td><strong>Minimum generator loading (%)</strong></td>
<td>0</td>
<td>Enter a percentage of the combined generator rating in kW.
For example, 30 sets a 30 kW minimum for a running 100 kW generator
while the grid is available. REopt does not enforce this minimum during
the modeled outage. The overview and design report flag outage hours
with positive generation below the threshold. Check individual generator
loading before relying on the schedule.</td>
</tr>
<tr class="even">
<td><strong>Generator emissions (lb CO₂/gal)</strong></td>
<td>24.1</td>
<td>Carbon dioxide emissions per gallon of diesel consumed.</td>
</tr>
<tr class="odd">
<td><strong>Fixed generator O&amp;M ($/kW-year)</strong></td>
<td>35</td>
<td>Estimated annual backup diesel generator operation and maintenance
(O&amp;M) costs per installed kilowatt (including both new and existing
generators). Includes regular O&amp;M based on calendar intervals
including testing, stored fuel maintenance, and service
contracts.</td>
</tr>
<tr class="even">
<td><strong>Variable generator O&amp;M ($/kWh)</strong></td>
<td>0.02</td>
<td>Estimated non-fuel operation and maintenance (O&amp;M) costs which
vary with the amount of electricity produced (by both new and existing
backup diesel generators). Variable O&amp;M may include filters and oil
changes, and other maintenance requirements based on engine
run-hours.</td>
</tr>
<tr class="odd">
<td><strong>Generator MACRS (years)</strong></td>
<td>0</td>
<td>MACRS schedule for financial analysis. Possible inputs are 0, 5 and
7 years. Set to zero to disable accelerated depreciation accounting for
fossil generators.</td>
</tr>
<tr class="even">
<td><strong>Wind cost ($/kW)</strong></td>
<td>4989</td>
<td>Installed cost per kW of new wind capacity.</td>
</tr>
<tr class="odd">
<td><strong>Wind maximum (kW)</strong></td>
<td>1000</td>
<td>Maximum new wind capacity if wind is enabled.</td>
</tr>
<tr class="even">
<td><strong>Wind tax credit (%)</strong></td>
<td>0</td>
<td>Enter the applicable investment tax credit as a percentage from 0 to 100.</td>
</tr>
<tr class="odd">
<td><strong>Wind minimum (kW)</strong></td>
<td>0</td>
<td>Specify the minimum desired generation in kW.</td>
</tr>
<tr class="even">
<td><strong>Wind MACRS (years)</strong></td>
<td>0</td>
<td>MACRS schedule for financial analysis. Possible inputs are 0, 5 and
7 years. Set to zero to disable accelerated depreciation accounting for
wind turbines.</td>
</tr>
<tr class="odd">
<td><strong>Fuel limit (gal)</strong></td>
<td>12,000 for the whole site</td>
<td>Usable diesel for new and existing generators. For a site total,
deduct any individual tank overrides and divide the balance equally among
the remaining islands. <strong>Each microgrid</strong> repeats the
entered amount for every island without an override.</td>
</tr>
<tr class="even">
<td><strong>Fuel price ($/gal)</strong></td>
<td>3</td>
<td>Delivered diesel cost per gallon.</td>
</tr>
</tbody>
</table>

## Appendix B: Technology-Specific Considerations for MicrogridUP Modeling

Appendix B provides an overview of various technologies commonly used in
microgrids.

### Diesel and Natural Gas Generators (Reciprocating Internal Combustion Engines (RICE))

#### RICE Rating

Diesel and natural gas generators are rated by their real power (kW) and
apparent power (kVA) or power factor (kVA/kW). Generators are typically
rated for standby use, prime power or continuous operation. A standby
generator is used to provide backup power for a building or load and is
typically designed to run less than 250 hours per year, with no more
than 25 hours at the full standby rating.

A prime power generator has a more robust cooling system and typically a
larger alternator, and is designed continuously at reduced load, or for
longer periods of time (500-750 hours per year) at higher loads.
Continuous power generators are designed to operate continuously at a
constant power up to its full rating. They are typically not designed
for variable loads. Prime and continuous generators often have extended
lube oil capacities, which allow maintenance to be extended.

#### RICE Generator Sizing and Minimum Loads

Operation of generators for extended periods at less than 30% loading
for diesel models and 50% loading for natural gas models can cause a
number of problems. For diesel generators, the primary effect is
insufficient heat in the chamber, which causes incomplete combustion and
result in “engine slobbering” or “wet stacking,” which is the release of
a black, oily liquid from manifold joints. This can cause buildup of
carbon in the cylinder or valves (“coking”), resulting in loss of engine
performance, increased engine wear and increased maintenance costs. It
can also result in increased emissions and damage to aftertreatment
components such as oxidation catalysts, selective catalytic reduction
components, or diesel particulate filters.

Natural gas engines do not “slobber,” but reduced gas pressure during
loads below 50% of rating allows oil to work its way into the cylinder,
leasing to ash deposits as well as valve, spark plug and cylinder ring
carbonization. These in turn lead to changes in the compression ratio
and detonation margin, resulting in increased wear and more emissions.
The standard recommendation is to run diesel generators at more than 30%
load for 30 minutes every four hours of operation, using dedicated load
banks if necessary. Natural gas generators should not be run for more
than 30 minutes at less than 30% load, or for more than two hours at
loads between 30 and 50%.

#### RICE Maintenance

Engine/generators should be “exercised” at regular intervals when used
in standby operation. They need to be maintained on a frequent basis
when they are in operation. Daily tasks include checked fuel and oil
levels, weekly tasks include checking/cleaning air and fuel filters and
checking the cooling system. Diesel engine oil needs to be changed based
on hours of operation of the engine. The standard oil sump allows for
250 hours of operation, extended sumps allow for 500 to 1,500 hours of
operation. Used oil but be stored and disposed of properly.

“Top End Overhauls” to decarbonize valves, piston rings and fuel
injectors, and to check top gaskets, are required at 1,500 to 5,000
hours intervals. Full engine overhauls (including bearings) are
typically required every 6,000 to 10,000 hours of operation. Natural gas
generators run cleaner than diesel engines so they typically have oil
change intervals of at least 500 hours, but they also need additional
maintenance on the electrical ignition system. Fuel storage is also a
problem, especially for diesel generators, since diesel becomes sluggish
at low temperatures and is prone to various things growing in diesel
fuel that has been stored for an extended period of time.

#### RICE Decommissioning

Decommissioning can be as simple as towing a trailer-mounted generator
away, but is generally more complex, including removal of the generator
itself, the fuel tank and delivery pipes, and removal of all controls
and electrical connections. It often involves dealing with hazardous
materials which require special handling.

### Combined Heat & Power (CHP)

Combined Heat and Power (CHP) systems use generators to supply
electricity and then use the “waste heat” from these generators to
provide additional energy. Usually, the energy is used for space heating
or water heating, but it can also power an “absorption cooler” to
provide cooling. Most CHPs use natural gas RICE generators, but there
are also CHPs powered from microturbines and fuel cells. (Note: some
co-op systems that use continuous diesel generators, especially in
Alaska, have implemented sophisticated CHP systems.) Large CHP plants
use megawatt-scale utility gas turbines. CHP systems have all of the
issues associated with generators but add “plumbing” associated with
heat recovery.

### Other Generators

#### Microturbines

Microturbines are small (25-500 kW) gas turbines (basically jet engines)
attached to generators. They typically have slightly higher efficiencies
and lower emissions than RICE generators and are often combined with CHP
to improve efficiency.

#### Fuel Cells

Fuel cells are solid state generators that produce DC electricity using
hydrogen as a fuel. The hydrogen is often supplied from electricity
using an electrolier or using methane (natural gas) via a reformer. The
only waste product of a fuel cell is water. The DC is converted to AC
via an inverter. Most fuel cells run best at constant loads. Fuel cells
have high efficiencies, but the overall system efficiency is lower
because of the energy needed to produce and store the hydrogen.
Volkswagen has estimated that an electric car delivers 70-90% of the
electricity generated to the powertrain, while fuel cell cars supply
only 25-35% efficiency. Production of hydrogen using excess renewable
energy has been proposed as a way of reducing the effects of this low
efficiency.

### PV Systems

#### PV System Design and Rating

Photovoltaic (PV) systems are rated in both DC power and AC power. The
PV modules themselves generate DC energy, which must be converted to AC
via an inverter. A typical PV array will have a DC rating of 120-150% of
the AC rating of the inverter. If the DC output of the array exceeds the
rating of the inverter, the extra energy is simply not generated by the
array, a process called “clipping.” In typical operation, annual
clipping in a system with a 1.4 DC/AC ratio is 2-4% of annual
production.

There are three main types of inverters:

1.  Central inverters—Large inverters (typically MW-scale) with
    connections to multiple subarrays. Field wiring is primarily DC.
    Central inverters require complex procedures to repair if they fail.

2.  String inverters—A separate inverter for each series string, or
    small set of series strings. Although the string wiring is DC, much
    of the field wiring is AC, coming the outputs of multiple string
    inverters. String inverters range in size from 25 kW to 250 kW.
    String inverters have the advantage of “graceful degradation;” if
    one inverter fails, it does not affect the rest of the system so
    there is less urgency to fix it. In addition, the faulty inverter is
    simply replaced in the field and then repaired in a dedicated
    facility.

3.  Module level inverters—A separate inverter for each module. Reduces
    the effects of shading but introduces additional complexity and
    failure modes though the use of a large number of inverters. This
    configuration is uncommon on commercial and utility-scale PV
    systems.

There are two primary types of array mounting systems:

1.  Fixed systems are mounted on a structure at a fixed angle. This can
    be on a roof or on a ground mount structure, including parking
    canopies.

2.  Tracking systems use small motors to keep segments of the array
    aimed directly at the sun as it moves across the sky each day.

The most common type of tracker is the single-axis tracker, which uses a
north-south axis to rotate the array from east to west. Some designs use
linkages to move multiple rows with a single motor, while others have
multiple motors which track one row at a time. Dual axis trackers use a
more complicated system to keep the PV array “normal” (i.e., aimed
directly at) the sun. Although they produce the most energy per kW
rating, they are much less common due to the extra costs and complexity.
PV modules are 15-23% efficient, so they take up a good deal of space. A
1.4 MW-DC / 1.0 MW-AC fixed ground-mount system typically covers about
six acres of land. Tracking systems take a slightly larger area due to
interrow shading considerations.

Roof-mounted systems must allow for access pathways and roof
obstructions such as skylights, ventilation outlets and HVAC systems.
Structures must be designed for specific wind and soil conditions. Most
PV system capital costs are described as “dollars per watt” where the
“watt” refers to the DC datasheet rating of the PV array.

#### PV Performance and Warranties

The performance of a PV array is different than “conventional
generators” since they are “intermittent passive” rather than “active”
generators. Unlike conventional generators, which can be turned on and
off as necessary, PV systems only generate power when the sun is
available, and can only be turned off, and not turned on, whenever
needed.

The output of a PV systems varies diurnally, that is, when the sun is
shining, and that energy is variable depending on the time of day and
the current sky clearness, which can produce dramatic changes in power
output over very short periods on time. PV outputs also varies
seasonally, producing less energy in the winter than in the summer.
Because the performance of PV modules has a negative temperature
coefficient (less power with increased cell temperature), PV arrays
often produce the most energy during cool days in the late spring.

Finally, the performance of a PV array depends on the latitude and local
climate, although systems in northern latitudes can sometimes produce as
much annual energy as southern latitudes due to longer summer days and
cooler temperatures. PV systems work with both direct and diffuse
(cloudy) sunlight, but sites with clear skies are obviously much better.
The best solar sites are high deserts because of the clear skies,
reduced atmospheric absorption, and cooler temperatures. Single-axis
trackers can provide up to 30% more energy on an annual basis than fixed
tilt systems.

There are several high-quality PV performance estimation packages which
use increasing sophisticated input data to produce performance
estimates, but the simple fact is that the performance of a PV system
ultimately depends on the local weather, which can vary widely from year
to year.

PV modules degrade slowly over time, typically falling to 80-85% of
initial power after a 20-25 year service life. PV modules usually carry
warranties of up to 25 years with a guaranteed minimum output at end of
life, although they can continue to produce power for many years after
the official warranty period. However, PV systems typically have a
shorter warranty period due to the inverters and other components of the
system. Grid-tied PV systems include “anti-islanding” features which
disconnect them from the grid when the grid becomes unstable. In a
microgrid, the PV array is often coupled with a battery, which provides
isolation from the grid but allows the PV array to continue to provide
power to loads in the “island” formed by the battery. Some PV-battery
systems tie the DC output of the array to the DC battery before the
inverter (DC-coupled), others use separate inverters for the PV array
and battery and tie the inverters together before connecting to the grid
(AC-Coupled).

#### PV Maintenance

PV modules and inverters are solid state with few if any moving parts.
This means that for fixed-mount systems, maintenance is limited to
checking wiring connection and performance of minor components such as
relays, fuses/circuit breakers, fans and relays. Most system have remote
monitoring along with a local weather station so that performance can be
compared with predictions. If the system as a whole is not performing as
expected, the problem can be tracked down to a particular subarray or
even string, depending on the resolution of the monitoring system.

Some modern systems use infrared cameras, either hand-carried or via
drone, to look for “hot spots” in an array field which indicate fault
modules or wiring. These hot spots are typically caused by faulty or
damages modules or faulty wiring.

General maintenance typically involves opening combiner boxes, inverters
and other electrical boxes, and checking for signs of corrosion or arc
flash. Pyranometers in weather stations should be recalibrated or
replaced every two years or according to manufacturer recommendation.
Trackers typically require additional maintenance, although many modern
trackers are made with sealed gearboxes to minimize this need. If
trackers are required, the RFP should ask the vendor to describe all
maintenance needs.

Another potential maintenance step is array cleaning. This is not
typically necessary in environments with periodic rain but can be an
issue in desert climates or sites with extended dry seasons. Washing
modules is a tedious task and care must be taken not to add layers of
residue which would further degrade performance. Robotic cleaners are
becoming available, but they still require some manual operation and a
good water source. Managing vegetative growth in array fields is an
often-overlooked aspect of a large PV array. Techniques to manage growth
include gravel, low profile ground covers, prairie/pollinator crops, or
grass with sheep to manage the growth.

#### PV Decommissioning

PV systems typically have a service life of around 25 years. When this
period is finished, they should either be repowered using new modules
and electronics, or decommissioned, returning the site to its original
condition for reuse. Decommissioning includes de-powering the system,
removal of all modules, electronics, wiring and structures, recycling
material as much as possible. PV module recycling is increasingly
available in the U.S. as some landfills no longer accept PV panels, laws
are changing to require recycling, recovered materials have monetary
value, and new PV panels can be manufactured using recovered materials.

### Wind Generators 

#### Wind System Design and Rating

Modern wind generators use rotating turbine blades to convert wind to
rotary power. There are many different wind turbine designs. The first
classification is “horizontal axis,” with the blades either in from of
or behind the generator on a horizontal shaft, and “vertical axis” with
the generator at the base of a vertical shaft containing blades. These
are often called VAWTs, Darius turbines or “egg-beaters.” This section
will focus on horizontal axis turbines.

The generators in wind turbines are classified into 5 types:

1.  Type 1 – Direct connection Squirrel Cage / Limited variable speed

2.  Type 2 – Type 1 with variable resistor in rotor circuit / Limited
    Variable Speed

3.  Type 3 – Doubly Fed Induction Generator with power electronics

4.  Type 4 – Variable Speed with full power electronics

5.  Type 5 – Variable Speed with speed/torque converter and synchronous
    generator

DC wind turbines are also available for off-grid, battery powered
systems.

As wind power has become a more common part of the generation mix, the
industry is migrating to larger and larger turbines, from 1 MW in 2000
to prototypes up to 13 MW in 2021. As a result, the market for small and
mid-sized turbines (less than 1 MW) has declined. Used wind turbines in
these sizes are available in limited quantities. Wind turbines are often
installed in “farms” of multiple units.

Wind Performance and Warranties

Wind turbine performance is highly dependent on microclimate and tower
height. It is very important to have an accurate estimate of the wind
resource before investing in wind generation. The wind varies over the
course of a day, from day-to day, and seasonally. Wind and solar can be
complementary because often, the wind blows when the sun is not shining,
but this is dependent on individual sites. Most modern turbines are
Types 3-5, which have better efficiencies and have more capability to
provide voltage and reactive power control.

Wind Maintenance

Wind turbine maintenance is typically performed twice a year and is
similar to maintenance on other rotating machines except for the
challenge of accessing equipment at the top of the tower.

Wind Decommissioning

Decommissioning of wind turbines is basically a reverse of the
installation procedure. Wind turbine blade recycling processes are in
development.[^2]

### Energy Storage Systems (ESS)

#### ESS Rating

There are four basic types of electrical energy storage—electrostatic
(super-capacitors, superconducting magnetic energy storage),
electromechanical (pumped hydro, compressed air, gravity-based systems,
flywheels), electro-thermal (reversible heat pumps with thermal
storage), and electrochemical (batteries). This section will focus on
the last category.

Rechargeable electrochemical batteries are divided into two classes:

- Solid-state batteries—batteries of multiple technologies, including
  lead acid, lead-carbon, nickel-metal-hydride, various lithium
  technologies, sodium nickel chloride, and “liquid metal,” among
  others. Typically, there is an electrolyte that interacts with an
  “electrode” with no moving parts or pumps.

- Flow batteries—batteries that use pumped electrolyte to transfer
  energy, typically involving a membrane. The energy capacity is
  determined by the volume of electrolyte, and the “power rating” is
  determined by the size of the membrane and some other factors. These
  batteries have moving parts (pumps) and “plumbing” which introduces
  failure mechanisms not present in solid state batteries. There are two
  primary types of flow batteries— “redox” batteries, where the
  electrolyte is pumped through a membrane, and Zinc-Bromide batteries,
  where zinc is plated from the electrolyte onto a membrane. Redox
  batteries are similar in concept to hydrogen fuel cells.

All electrochemical batteries produce DC electricity, so the associated
energy ESS require a DC to AC inverter and some method of charging the
battery. These may be separate sets of power electronics or they may be
combined into a bidirectional inverter.

Systems are rated both for power (kW/MW-AC – determined by the batteries
and the power electronics) and energy (kWh/MWh-AC – determined by the
batteries alone). Systems are occasionally described by power and hours
(e.g., 500 kW/2 hours), but the energy/power rating is technically more
accurate. It is important to note that any given battery can be used for
more hours at lower power. The next most important rating is the cycle
life versus depth of discharge, which is a measure of how many times the
battery can be cycled to differently end capacities.

The most common batteries used for large scale microgrids are based on
lithium-ion chemistries of various types. For example, Lithium NMC
(nickel, manganese, cobalt) batteries are generally lighter, smaller and
less expensive than LiFEPO4 (lithium iron phosphate), but these
batteries have better cycling characteristics and are considered less
susceptible to fire.

#### ESS Performance and Warranties

Energy storage systems are controlled via their power electronics,
setting specific discharge and recharge rates. It takes more energy to
recharge the battery than was delivered during discharge. This ratio is
called the “AC round trip efficiency” (ACRTE) and is a combination of
the battery DC efficiency and the efficiency of the power electronics.
ACRTE varies widely among different battery types, ranging from 60% for
some flow batteries up to 85-90% for advanced lithium batteries. Lithium
batteries are typically rated for around ten years of life. Flow
batteries are often rated for twenty or more years of life.

Most batteries also experience a decrease in energy storage capacity as
they age. This can be due to usage (cycling) or due to general
degradation of various chemicals and components such as separators. This
degradation is expressed either as an annual percentage (e.g., 3% per
year), or as a fraction of initial capacity at end-of-life (e.g., 70% of
rated capacity after 10 years). Flow batteries (especially redox
batteries) have much lower rates of degradation than lithium batteries,
even with extensive deep cycling.

The physics of degradation means that there are two primary types of
warranties on the battery component of the system. The first is simply
to guarantee a specific capacity based on expected degradation. This is
usually accompanied by requirements to monitor usage of the batteries to
ensure that they operate within expected parameters. The second warranty
guarantees full capacity at the end of life, which is accomplished by
oversizing the initial capacity and then replacing modules within the
warranty period to maintain rated capacity. The second method offers
more useful capacity over the life of the battery, but it comes with an
added cost, both for initial oversizing and for periodic replacement of
modules.

#### ESS Maintenance

Solid state electrochemical energy storage systems require little active
maintenance since there are few moving parts outside of relays and parts
associated with HVAC systems designed to protect the batteries from
extremes of temperature. Modern systems also include comprehensive
monitoring of the batteries to spot early problems with battery modules
that might lead to failure and consequent fires. Flow batteries require
more maintenance since they include pumps and plumbing and must also be
provided with containment of any unanticipated spillage. All energy
storage systems require inspection of electrical and electronic
components to identify corrosion and other problems.

#### ESS Decommissioning

Decommissioning batteries can be as simple as removing the ESS
enclosures to a site where the individual components can be recycled or
sent to landfills. Lithium battery recycling regulations are in
development.[^3] Although the batteries can be recycled, the cost of
doing so is not compensated by the value of the recycled materials. Any
contracts require posting a bond to cover the costs of
decommissioning/recycling at end-of-life. This is problematic since the
recycling technology is still immature so it is very difficult to
estimate costs. Flow batteries have different recycling issues. For
example, the electrolyte in Vanadium flow batteries, although toxic, can
be completely recovered at end of life, and the balance of components
are generally recyclable. Zinc and bromine from that category of flow
batteries can also be recovered at end-of-life.

### Codes and Standards

The following commercial standards may apply to equipment used in
microgrids:

- UFC 3-600-01, 8 August 2016, Change 6, 6 May 2021—Fire Protection for
  Engineering Facilities

- UL9540-2020, 2<sup>nd</sup> edition—Standard for Safety Energy Storage
  Systems and Equipment

- UL1741-2020—Standard for Inverters, Converters, Controllers and
  Interconnection System Equipment for Use with Distributed Energy
  Resources

- NERC Standard PRC-024-2—Generator Frequency and Voltage Protective
  Relay Settings

- IEEE 1547-2018—Standard for Interconnection and Interoperability of
  Distributed Energy Resources with Associated Electric Power Systems
  Interfaces

- IEEE Std 2030–2011 Guide for Smart Grid Interoperability of Energy
  Technology and Information Technology Operation with the Electric
  Power System (EPS), and End-Use Applications and Loads

  - IEEE P2030.2 IEEE—Guide for the Interoperability of Energy Storage
    Systems Integrated with the Electric Power Infrastructure

  - IEEE 2030.2.1-2019—Guide for Design, Operation, and Maintenance of
    Battery Energy Storage Systems, both Stationary and Mobile, and
    Applications Integrated with Electric Power Systems

  - IEEE 2030.3-2016—Standard Test Procedures for Electric Energy
    Storage Equipment and Systems for Electric Power Systems
    Applications

  - IEEE 2030.7-2017—Standard for the Specification of Microgrid
    Controllers

  - IEEE 2030.8-2018—IEEE Standard for the Testing of Microgrid
    Controllers

  - IEEE 2030.9-2019—Recommended Practice for the Planning and Design of
    the Microgrid

- IEEE 519—Recommended Practice and Requirements for Harmonic Control in
  Electric Power Systems

- NFPA 1—Fire Code

- NFPA 70—National Electric Code

- NFPA 855—Standard for the Installation of Stationary Energy Storage
  Systems, 2020 edition

- ANSI C84.1—Electric Power Systems and Equipment – Voltage Ranges

[^1]: <https://www.govinfo.gov/content/pkg/USCODE-2019-title10/html/USCODE-2019-title10-subtitleA-partIV-chap173-subchapI-sec2911.htm>

[^2]: <https://www.energy.gov/eere/wind/articles/carbon-rivers-makes-wind-turbine-blade-recycling-and-upcycling-reality-support>

[^3]: <https://www.epa.gov/hw/lithium-ion-battery-recycling>
