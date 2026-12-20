## MicrogridUP

MicrogridUP is planning software that quickly identifies detailed microgrid investment options across a distribution system to improve resilience for critical facilities. The software uses distribution data utilities commonly use in their day-to-day operations to calculate a cost-optimal set of microgrids, and provides detailed analysis of generation mix, interconnection requirements, distribution upgrades, control characteristics, and backup survivability of the proposed systems. The ultimate goal of the software is to reduce the planning costs for microgrid deployments, which are currently much higher than other hardware deployments on the distribution system.

### MicrogridUP video walkthrough (5:20)

Unmute the player to hear the narration, or [open the video directly](https://github.com/user-attachments/assets/97c6a8ac-c330-49ff-8ef7-28e3a0306caf).

https://github.com/user-attachments/assets/97c6a8ac-c330-49ff-8ef7-28e3a0306caf

Can a hospital and nine other critical loads stay online for 48 hours? Follow NRECA Research through a MicrogridUP v2 study of the fictional Lehigh Air Force Base. Start with meter readings or estimate loads from building data. Upload a circuit model or build one with the wizard. Then compare the cost, outage coverage and hospital downtime for one central microgrid and four local islands.

[Download the video (MP4, 62 MB)](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP.mp4) · [English captions](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP.vtt) · [Chapters](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/MicrogridUP-Chapters.vtt) · [Transcript and study notes](docs/walkthrough/MicrogridUP-Transcript.txt) · [Lehigh practice files](https://raw.githubusercontent.com/nreca-bts/microgridup/main/docs/walkthrough/Lehigh-Example.zip)

## Installation

1. Install [Docker](https://docs.docker.com/get-docker/)
1. Get the app `docker pull ghcr.io/nreca-bts/microgridup:main`
1. Create the container and start it with `docker run -d -p 5001:5000 --name mgucont ghcr.io/nreca-bts/microgridup:main`
1. The web app will then be running at http://127.0.0.1:5001
1. You can stop/start the app via `docker stop mgucont`/`docker start mgucont`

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

Our microgrid planning process, in the order we perform it, goes as follows:
- Data Import – Import comprehensive data sets from distribution operators to give a full picture of historical reliability and costs across tens of thousands of components.
- Network Segmentation – Segment the distribution network automatically, weighted by load criticality, to find sets of maximum impact and mutually beneficial microgrid options.
- Distribution Design – Add distribution upgrades to the system model to determine cost impacts and screen existing and proposed generation against feeder constraints.
- Generation Planning – Determine resilient and cost-optimal generation mixes of solar, wind, natural gas, energy storage and diesel for all candidate microgrids that satisfy their requirements for outage survival.
- System Control – Simulate hourly switching, dispatch and voltage during an outage. Protection and black start require separate checks.
- Resilience and Financial Reports – Calculate detailed costs for each microgrid and a resilience summary explaining the survival characteristics during outages.

### Lehigh Air Force Base

The fictional Lehigh Air Force Base uses load and feeder data modeled on public examples. Open the bundled `lehigh4mgs` study and choose **Edit**. Under **Microgrids**, select **Switch 671692** to see where the hospital, two residences and a warehouse disconnect from the feeder. The black diamond marks the selected switch.

![Lehigh circuit with four color-coded microgrids. Diamonds mark switches and rings mark critical loads.](docs/screenshots/lehigh-partitions.png)

**Overview** compares the four islands with one pooled design for the same ten critical meters. REopt sizes each design for a 48-hour outage around its critical peak. The replay tests an outage starting at every hour of the year. All four islands meet the target together for 6,625 of 8,760 starts (75.63%). The bundled study gives the pooled estimate 3,000 gallons of diesel. It meets the target for 8,506 starts (97.10%).

![Lehigh report comparing 48-hour coverage, fuel use, net present value and capital costs after tax incentives.](docs/screenshots/lehigh-overview.png)

To match the video, select **Whole site** under **Limit applies to** in Step 4 and enter **12,000 gallons**. Each island still gets 3,000 gallons. The pooled estimate now gets the full 12,000 gallons and meets the target for 8,562 starts (97.74%).

Check the Control tab for voltage and generator rating violations during the common outage. The pooled mgCentral estimate has no switching or feeder simulation. To study a physical central island, run the single-island example. It also includes the three noncritical residential meters at bus 670 behind the isolation switch. Both bundled Lehigh studies limit diesel generation to outages.

For a more detailed overview of the components of the software and how they operate, please see the documentation in section 4 of the MicrogridUP Planning Playbook [4].

## Project Partners 

We have developed this software in partnership with three cooperatives that serve four major military installations as shown in the map below. As of 2023, the software has been used to run planning exercises at each installation, and 4 microgrids identified by the software have had funding identified and are moving into deployment. The project team is interested in running similar planning exercise with additional utilities and military installations starting in 2024.

![Map of the four military installations served by the three partner electric cooperatives](https://github.com/nreca-bts/microgridup/assets/2131438/de3bfaed-9c89-48c9-a638-efe764b83bc4)

## References and Resources
-	[1] “Department of Defense Annual Energy Management and Resilience Report (AEMRR),” Fiscal Year 2018
-	[2] “Phase I Microgrid Cost Study: Data Collection and Analysis of Microgrid Costs in the United States,” Giraldez et al., NREL, 2018
-	[3] “Power Begins at Home: Assured Energy for US Military Bases,” Noblis commissioned by the PEW Charitable Trust, 2017
- [4] [MicrogridUP Planning Playbook](docs/microgridup-playbook/README.md).
