## MicrogridUP

MicrogridUP is planning software that quickly identifies detailed microgrid investment options across a distribution system to improve resilience for critical facilities. The software uses distribution data utilities commonly use in their day-to-day operations to calculate a cost-optimal set of microgrids, and provides detailed analysis of generation mix, interconnection requirements, distribution upgrades, control characteristics, and backup survivability of the proposed systems. The ultimate goal of the software is to reduce the planning costs for microgrid deployments, which are currently much higher than other hardware deployments on the distribution system.

### MicrogridUP video walkthrough (5:20)

Unmute the player to hear the narration, or [open the video directly](https://github.com/user-attachments/assets/8511c335-49cc-4ac5-b080-cf594ebf5630).

https://github.com/user-attachments/assets/8511c335-49cc-4ac5-b080-cf594ebf5630

How would you keep a hospital and nine other critical loads running through a 48-hour outage? Follow NRECA Research through the fictional Lehigh Air Force Base example. Build a circuit with the wizard or upload an existing model, then compare the cost and hospital downtime for one central microgrid and four local microgrids.

[Download the video (MP4, 84 MB)](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP.mp4) · [English captions](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP.vtt) · [Transcript and study notes](docs/walkthrough/MicrogridUP-Transcript.txt) · [Lehigh practice files](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/Lehigh-Example.zip)

## Installation

1. Install [Docker](https://docs.docker.com/get-docker/)
1. Get the app `docker pull ghcr.io/nreca-bts/microgridup:main`
1. Create the container and start it with `docker run -d -p 5001:5000 --name mgucont ghcr.io/nreca-bts/microgridup:main`
1. The web app will then be running at http://127.0.0.1:5001
1. You can stop/start the app via `docker stop mgucont`/`docker start mgucont`

## Recover or refresh a study

**Retry latest attempt** opens the settings and uploads saved by a failed, interrupted or cancelled run. The option appears once the complete set of inputs is available. Review or edit the inputs before running again. MicrogridUP reuses a completed island design only when its inputs, solver version, resource data and saved outputs still match and the results pass validation. The previous successful report stays available until the replacement succeeds.

**Refresh report** on a completed project rebuilds the overview, design charts, saved inputs and report navigation from existing results. It leaves the original map, power flow, controls and outage simulations in place. No optimization or simulation runs. If required results are missing or inconsistent, the original report stays in place. Run the analysis again to apply modeling changes.

## Shared host deployment

Maintainers can [check, deploy or roll back MicrogridUP](docs/deployment.md) from GitHub Actions. Deployment is manual and uses the tested image digest for the current main commit.

## Testing

See [tests/README.md](tests/README.md) for the parallel regression suite, solver scenarios and browser tests.

## Background

This software was developed through a 3-year research effort started in 2022 and funded by the Department of Defense's Environmental Security Technology Certification Program (ESTCP) under award number EW20-5055. The effort focuses on electric cooperatives that hold utility privatization (UP) contracts to own and operate the electrical infrastructure on US military installations. These installations have stringent requirements for energy resilience, e.g. the Army requirement for 14 days of islanded operation of all critical electric loads [1]. The majority of electric power outages at military installations have been due to disruptions to the bulk grid [1], so local microgrids are a potential solution; however, planning them is challenging (e.g. 20-40% of total project costs spent on planning) [2]. New microgrids must be deployed into a complex environment of legacy generators [3] and distribution infrastructure, there is no standard approach in the electric utility industry or DoD for microgrid planning on multi-building sites, and there is no comprehensive tool available that combines utility input data preparation, distribution analysis, generator sizing, and financial modeling.

Because financial and engineering design isn’t the only consideration when planning microgrids, we have also developed the MicrogridUP Planning Playbook [4], which covers a number of additional aspects of microgrid planning, which include:
-	Processes for gathering requirements from microgrid users.
-	Overviews of hardware and services available in the market.
-	Supply chain and software bill of materials (SBOM) requirements.
-	Commissioning and testing process.
-	Contracting and financial options.
-	Running the RFP process to acquire the microgrid assets.
-	Operations and Maintenance (O&M) of the assets.

## How it Works

![MicrogridUP reports for costs, generation sizing, circuit segmentation, controls and resilience](https://github.com/nreca-bts/microgridup/assets/2131438/234b01c3-04ab-4b14-8fd2-b5debc74d502)

Our microgrid planning process, in the order we perform it, goes as follows:
- Data Import – Import comprehensive data sets from distribution operators to give a full picture of historical reliability and costs across tens of thousands of components.
- Network Segmentation – Segment the distribution network automatically, weighted by load criticality, to find sets of maximum impact and mutually beneficial microgrid options.
- Distribution Design – Add distribution upgrades to the system model to determine cost impacts and screen existing and proposed generation against feeder constraints.
- Generation Planning – Determine resilient and cost-optimal generation mixes of solar, wind, natural gas, energy storage and diesel for all candidate microgrids that satisfy their requirements for outage survival.
- System Control – Simulate hourly switching, dispatch and voltage during an outage. Protection and black start require separate checks.
- Resilience and Financial Reports – Calculate detailed costs for each microgrid and a resilience summary explaining the survival characteristics during outages.

To illustrate what the results look like, we have created an artificial test system called “Lehigh Air Force Base” which has realistic mission, load, and distribution characteristics based on public data. Below are the final summary outputs.

![Screenshot 2023-06-12 at 11 22 02 AM](https://github.com/nreca-bts/microgridup/assets/2131438/4bfe29dd-9d26-4208-9809-31f8e10d334a)

The Lehigh example compares four local islands with one pooled design for the same ten critical meters. REopt sizes each design for a 48-hour outage around its critical peak. The Overview tab shows how many of the 8,760 hourly starts meet the target. A long average survival time can hide shortfalls on particular days.

Check the Control tab for voltage and generator rating violations during the common outage. The pooled mgCentral estimate has no switching or feeder simulation. To study a physical central island, run the single-island example. It also includes the three noncritical residential meters at bus 670 behind the isolation switch. The examples permit diesel operation while grid-connected. Check annual fuel consumption before interpreting savings.

For a more detailed overview of the components of the software and how they operate, please see the documentation in section 4 of the MicrogridUP Planning Playbook [4].

## Project Partners 

We have developed this software in partnership with three cooperatives that serve four major military installations as shown in the map below. As of 2023, the software has been used to run planning exercises at each installation, and 4 microgrids identified by the software have had funding identified and are moving into deployment. The project team is interested in running similar planning exercise with additional utilities and military installations starting in 2024.

![Screenshot 2023-06-12 at 11 22 12 AM](https://github.com/nreca-bts/microgridup/assets/2131438/de3bfaed-9c89-48c9-a638-efe764b83bc4)

## References and Resources
-	[1] “Department of Defense Annual Energy Management and Resilience Report (AEMRR),” Fiscal Year 2018
-	[2] “Phase I Microgrid Cost Study: Data Collection and Analysis of Microgrid Costs in the United States,” Giraldez et al., NREL, 2018
-	[3] “Power Begins at Home: Assured Energy for US Military Bases,” Noblis commissioned by the PEW Charitable Trust, 2017
- [4] [MicrogridUP Planning Playbook](docs/microgridup-playbook/README.md).
