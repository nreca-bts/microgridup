# Running MicrogridUP tests

Run these commands from the repository root. Use a checkout with the example projects in `data/projects/`. Use Python 3.10 with the Dockerfile's Python dependencies. For JavaScript, use Node.js 22.7 or later.

## Quick checks

These are the default pull request checks. They need neither Docker nor Julia.

```sh
python3 -m tests
node --test tests/js/*.test.js
```

Python discovers every `tests/test_*.py` module and runs up to four worker processes. Each worker reuses imports and has its own OpenDSS state. Use `-j 1` to run serially or `-j 4` to match CI. The time for each module includes any imports in that worker.

For just the six backend input fixtures, run `python3 -m unittest tests.test_backend_inputs`. The tests pass the real Lehigh and Mackelroy cases through MicrogridUP and OMF, intercepting the request before Julia launches. They check island switches, meter assignments, all 8,760 hours of load and critical load per island, and the 48-hour outage windows. They cannot verify optimizer feasibility or cost.

The same suite runs partitioning, wizard, resilience, control and hosting capacity checks. Each writable example gets its own temporary copy. Both bundled Lehigh studies are checked against their assigned meters for all 8,760 hours, including the 48-hour sizing outage. These checks also reconcile OpenDSS voltage minima, equipment purchases, cash flows and outage coverage without running another optimization. Keep the saved `lehigh1mg` and `lehigh4mgs` projects and the inputs in `tests/fixtures/` available.

Both examples protect the same ten meters for a target of 48 hours. Each has 12,000 gallons of outage-only diesel at $3 per gallon, split equally among the physical islands. These are tutorial assumptions. The separate pooled sizing comparison in the four-island report uses one set of equipment and fuel limits (3,000 gallons). Use `lehigh1mg` for the 12,000-gallon single-island case.

The saved runs used Julia 1.10.10 and REopt.jl 0.59.2 with the same saved Lehigh hourly PV, wind and grid emissions profiles. Renewable share counts on-site generation only. Live reruns can use updated resource data and produce different results. See each project's `study_run.json` and `reopt_*/REoptInputs.json` for the versions and inputs. The voltage and generator warnings describe real limits in these simulations. Passing the consistency checks does not establish electrical feasibility.

## Integration checks

For changes to optimization, solver integration or engineering calculations, include `[full-ci]` in the PR title when opening it or pushing an update. Changing the title alone does not start a run. Manual **build-and-test** runs also run both scenario groups. Every upstream push to `main` starts the full suite on the exact image before publication, including live REopt, five backend scenarios and one end-to-end Lehigh demo in Chrome. A newer push cancels the previous build. See [release instructions](../docs/deployment.md) for the two manual release options.

The main release job runs Lehigh and Mackelroy in separate containers from the same image ID. The job waits for both groups and reports their individual and combined times. To reproduce this step on a Linux Docker host, build `mguim` and run `bash .github/scripts/test-backend.sh`. Hosts with less than 8 GiB of RAM run the five backend cases serially. Full PR and manual jobs still use separate runners.

Use a fresh container for each command below. These tests write project outputs, and some use the same sample projects. The design and full backend checks run Julia and REopt and may require external data services.

```sh
docker build --build-arg OMF_REV="$(git ls-remote --exit-code https://github.com/nreca-bts/omf.git HEAD | cut -f1)" -t mguim .
docker run --rm -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 mguim -m tests -j 4
docker run --rm mguim -m tests.smoke design
docker run --rm mguim -m tests.backend_full
```

The backend command runs five scenarios. Each must produce a complete control report for the coincident peak window. The checks reconcile voltage readings with the Control table, dispatch with meter demand, capacities and costs with the island CSVs, and individual and joint survival counts with the Overview. A time-limited but feasible design may pass. An incomplete simulation or missing result fails the checks even if the final page was written. To run just the four Lehigh backend cases (two to four islands and automatic partitioning), append `lehigh`. Append `mackelroy` for the larger feeder. Full PR and manual runs require both parallel groups to pass. The older project matrix is available separately via `python3 -m tests.smoke legacy`.

The sixth case runs in a fresh application container on the Lehigh or combined job. Chrome opens **New Project**, clicks **Load Lehigh test files** and **Run Project** without editing the form, and waits up to 20 minutes for the progress page to open the new Overview. The container checks the uploaded files, submitted defaults, hourly dispatch, purchases, costs and outage coverage. With no fault selected, the Control report must say the simulation was skipped. The input and saved-study tests still cover the tutorial with ten critical meters.

To run only the demo, install Chrome and Playwright as described below. Use a disposable container with no project volume mounted.

```sh
(
  set -e
  docker run --rm --init -d -p 127.0.0.1:5000:5000 --name mgu-demo mguim
  trap 'docker stop mgu-demo' EXIT
  curl -fsS --retry 20 --retry-connrefused --retry-delay 1 http://127.0.0.1:5000/healthcheck
  demo=$(python3 -m tests.browser_smoke --lehigh-demo)
  docker exec mgu-demo python3 -m tests.backend_results "$demo"
)
```

Docker defaults to OMF's `master` branch. Passing the current commit as above invalidates cached layers when OMF changes. To reproduce a CI run, use the SHA logged by `resolve_omf` as `OMF_REV`. The Docker jobs read the layer cache populated on `main`.

## CodeQL

Keep GitHub's default setup for JavaScript/TypeScript, Python and Actions. After merging the [configuration file](../.github/codeql/codeql-config.yml), set the [repository property](https://docs.github.com/en/code-security/concepts/code-scanning/repository-properties) `github-codeql-config-file` to `./.github/codeql/codeql-config.yml` for this repository only. If the property is absent, an organization owner can define it as an optional text property without an organization-wide default.

Committing the file alone does not activate it. Check the next CodeQL initialization log for the configured path. The JavaScript extractor should still read `templates/` and `static/js/` while skipping the saved HTML reports in `data/projects/` and `scratch/iowa240/`.

## Browser checks

Every PR runs the headless browser smoke once. The quick job starts a local Flask server. For `[full-ci]` PRs, the Lehigh job starts the same test server inside the built image. Both use Chrome on the runner. To reproduce the quick check on Linux with the Python dependencies above and Chrome or Chromium installed, run

```sh
python3 -m pip install playwright==1.55.0
python3 -m tests.browser_smoke
```

Set `CHROME_BIN` if the browser executable is outside `PATH`. No browser download, external server or Julia installation is required. The test uses temporary project and upload directories. It duplicates the saved Lehigh study, opens the Overview chart and Inputs report, changes the description in Edit and reloads the draft. It checks editor startup with a stale module, a failed request and a broken draft. It builds a new circuit from a synthetic year of data, loads the paired Lehigh test files and checks a separate three-island DSS upload. The manual and uploaded cases both start a run and cancel it through the progress page.

The test blocks external browser requests. It checks the generated preview data but skips Leaflet and external map tiles. The run pauses at the first hosting capacity calculation so cancellation exercises the real worker without running the solvers.

For the interactive circuit builder, run `python3 -m http.server --bind 127.0.0.1 8000` from the repository root and open [the test page](http://127.0.0.1:8000/tests/js/circuitBuilder.html).

The Selenium suite requires Chrome, Selenium and webdriver-manager. Start the GUI in a disposable checkout and run `python3 -m tests.frontend http://localhost:5000` in the same checkout. The browser and server must share the uploads directory. Each project triggers a full model run.

## Portable charts

Keep a saved project folder together when copying it. Interactive charts share a local
`plotly-*.min.js` file per runtime version. Each project includes its own copies
so charts can load offline. Charts generated outside a project still embed the library.

To compact older generated reports, run `python -m microgridup_assets data/projects/lehigh4mgs`
on a copy of the study while it is idle. This rewrites generated HTML in place.
The tool preserves the exact original runtime and license for each page, including
projects with multiple Plotly versions. Running it again leaves compacted pages unchanged.
