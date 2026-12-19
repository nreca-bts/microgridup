# Running MicrogridUP tests

Run these commands from the repository root. Use a checkout with the example projects in `data/projects/`. Use Python 3.10 with the Dockerfile's Python dependencies. For JavaScript, use Node.js 22.7 or later.

## Quick checks

These are the default pull request checks. They need neither Docker nor Julia.

```sh
python3 -m tests
node --test tests/js/*.test.js
```

Python discovers every `tests/test_*.py` module and runs up to four worker processes. Each worker reuses imports and has its own OpenDSS state. Use `-j 1` to run serially or `-j 4` to match CI. The time for each module includes any imports in that worker.

For just the six backend scenarios, run `python3 -m unittest tests.test_backend_inputs`. The tests pass the real Lehigh and Mackelroy cases through MicrogridUP and OMF, intercepting the request before Julia launches. They check island switches, meter assignments, all 8,760 hours of load and critical load per island, and the 48-hour outage windows. They cannot verify optimizer feasibility or cost.

The same suite runs partitioning, wizard, resilience, control and hosting capacity checks. Each writable example gets its own temporary copy. The saved Lehigh run checks OpenDSS voltage minima, the 48-hour outage dispatch, equipment purchases and project financials. Its historical normal demand is site-wide, so only the full scenarios compare all 8,760 hours of dispatch with the assigned meters. Keep the saved `lehigh1mg` and `lehigh4mgs` projects and the inputs in `tests/fixtures/` available.

## Integration checks

For changes to optimization, solver integration or engineering calculations, include `[full-ci]` in the PR title when opening it or pushing an update. Changing the title alone does not start a run. Manual **build-and-test** runs also run both scenario groups. Every upstream push to `main` starts the full suite on the exact image before publication, including live REopt, all six backend runs and the container health check. A newer push cancels the previous build. See [release instructions](../docs/deployment.md) for the two manual release options.

Use a fresh container for each command below. These tests write project outputs, and some use the same sample projects. The design and full backend checks run Julia and REopt and may require external data services.

```sh
docker build --build-arg OMF_REV="$(git ls-remote --exit-code https://github.com/nreca-bts/omf.git HEAD | cut -f1)" -t mguim .
docker run --rm -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 mguim -m tests -j 4
docker run --rm mguim -m tests.smoke design
docker run --rm mguim -m tests.backend_full
```

The backend command runs all six scenarios. Each must produce a complete control report for the coincident peak window. The checks reconcile voltage readings with the Control table, dispatch with meter demand, capacities and costs with the island CSVs, and individual and joint survival counts with the Overview. A time-limited but feasible design may pass. An incomplete simulation or missing result fails the checks even if the final page was written. To run just the five Lehigh cases (one to four islands and automatic partitioning), append `lehigh`. Append `mackelroy` for the larger feeder. Full PR and manual runs require both parallel groups to pass. The older project matrix is available separately via `python3 -m tests.smoke legacy`.

Docker defaults to OMF's `master` branch. Passing the current commit as above invalidates cached layers when OMF changes. To reproduce a CI run, use the SHA logged by `resolve_omf` as `OMF_REV`. The Docker jobs read the layer cache populated on `main`.

## CodeQL

Keep GitHub's default setup for JavaScript/TypeScript, Python and Actions. After merging the [configuration file](../.github/codeql/codeql-config.yml), set the [repository property](https://docs.github.com/en/code-security/concepts/code-scanning/repository-properties) `github-codeql-config-file` to `./.github/codeql/codeql-config.yml` for this repository only. If the property is absent, an organization owner can define it as an optional text property without an organization-wide default.

Committing the file alone does not activate it. Check the next CodeQL initialization log for the configured path. The JavaScript extractor should still read `templates/` and `static/js/` while skipping the saved HTML reports in `data/projects/` and `scratch/iowa240/`.

## Browser checks

For the interactive circuit builder, run `python3 -m http.server --bind 127.0.0.1 8000` from the repository root and open [the test page](http://127.0.0.1:8000/tests/js/circuitBuilder.html).

The Selenium suite requires Chrome, Selenium and webdriver-manager. Start the GUI in a disposable checkout and run `python3 -m tests.frontend http://localhost:5000` in the same checkout. The browser and server must share the uploads directory. Each project triggers a full model run.
