# Mackelroy generator sizing benchmark

Keep the original equipment limits. With a 120-second budget, Standard found a feasible design under the original limit. The tighter limit exhausted the budget without a usable solution. Quick solve reached its 15% target with either limit. Tightening the limit took more LP iterations to find the first feasible point (113,328 vs. 93,244) and made no difference to the reported cost or generator size.

| Target gap | Diesel limit (kW) | Limit (s) | Design solve (s) | Outcome | Gap | Lifecycle cost | Diesel (kW) |
|---|---:|---:|---:|---|---:|---:|---:|
| Standard 5% | 1,000,000 | 120 | 121.8 | Feasible at limit | 9.11% | $1,499,793 | 120.82 |
| Standard 5% | 10,285 | 120 | 128.0 | No feasible point found | — | — | — |
| Quick 15% | 1,000,000 | 240 | 153.7 | Met target | 9.11% | $1,499,793 | 120.82 |
| Quick 15% | 10,285 | 240 | 139.9 | Met target | 9.11% | $1,499,793 | 120.82 |

REopt measures elapsed time around the design optimization call. The call can return after the configured limit. These times exclude Julia startup and report generation. Each row represents one run. CPU contention varied. After the tighter Standard run timed out, we doubled the time budget for the Quick pair in this benchmark only. These observations cannot establish a speedup between modes. The relative gap compares the objective value to the solver's bound. It does not bound the error in individual equipment prices.

## Conditions

The test uses 15 meters on Mackelroy island `mg2`, including eight critical loads, all 8,760 hours of demand and the 48-hour outage beginning at hour 4,744. It allows grid-connected diesel dispatch. In each pair, only the generator capacity ceiling changes.

Feasibility here refers to the REopt model. All three completed designs warned that diesel output dropped below 30% of nameplate in four outage hours, reaching 28.738 kW. REopt applies the 30% minimum only while grid-connected. Verify the generator's low-load operating limits before using this design.

The existing fixture permits 1,000,000 kW of diesel. Here the generator cannot export or curtail. Adding peak demand (284.093 kW) to the maximum battery charge rate (10,000 kW) and rounding up gives a 10,285 kW ceiling. There is no existing generator or minimum purchase. A larger nameplate cannot increase useful output on this island. The benchmark leaves user limits and the release tests unchanged.

## Reproduce

From a full checkout, build the application image and run the two pairs offline. The script reports failures per trial, finishes the pair and exits with a nonzero status if either design fails verification. Run each command independently.

```sh
docker build --build-arg OMF_REV=41c260ea078fbd04672c89890cc806d8f21d9202 -t mguim .
docker run --rm --network none -e JULIA_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 mguim -m tests.benchmark_bounds --mode standard --seconds 120
docker run --rm --network none -e JULIA_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 mguim -m tests.benchmark_bounds --mode quick --seconds 240
```

The measurements used Julia 1.10.10, REopt.jl 0.59.2 and HiGHS 1.6.0 with seed 0. The script reads the archived Mackelroy PV and emissions series. It builds the request from the current test's loads and constraints and starts a fresh solver for each trial in a temporary project. It uses MicrogridUP's normal checks on the solution, hourly dispatch and outage replay. The benchmark runs only on request. It adds no solves to CI.
