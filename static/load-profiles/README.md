# Hourly electricity estimates

This directory contains a modified copy of the electric profiles and reference annual consumption data from [REopt.jl](https://github.com/NatLabRockies/REopt.jl/tree/9dafc721f85ea7a383183faa2f5d9a30bc8e4b0a/data/load_profiles), revision `9dafc721f85ea7a383183faa2f5d9a30bc8e4b0a`. The upstream [license](LICENSE.txt) and [notice](NOTICE.txt) accompany the data.

The profiles represent whole-building electricity from EnergyPlus simulations of the DOE commercial reference buildings. The source describes 1989 code assumptions. The [DOE building areas and climate locations](https://www.energy.gov/cmei/buildings/commercial-reference-buildings) supply the reference floor areas and climate labels. These are screening estimates. Actual schedules, weather, HVAC, process loads and efficiency can differ substantially.

Each city file contains 16 consecutive profiles in catalog order. Each profile has 8,760 little-endian unsigned 16-bit values. We divided each original profile by its peak and rounded to the nearest 1/65,535 of peak. The editor aligns the Sunday-start series to the weekday of January 1 of the selected load year. As in REopt, shifted days wrap from the first Monday. The result has 8,760 consecutive hours, ending December 30 for leap years. This does not update the weather or holidays.

Annual kWh and peak kW scale the aligned series by its sum or maximum. Floor area scales the reference annual kWh in proportion to area. Repeated instances of the same archetype and city have identical timing. No independent occupancy variation or diversity is inferred. Existing growth and additional profiles apply later in the project.

To reproduce from a clean local checkout of the pinned revision, run `python static/load-profiles/build.py /path/to/REopt.jl`. No Julia installation or web service is required.
