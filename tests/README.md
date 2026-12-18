# Running MicrogridUP tests

Run these commands from the repository root. Use a checkout with the example projects in `data/projects/`. For Python, use the dependencies in the Dockerfile. For JavaScript, use Node.js 22.7 or later.

## Quick checks

```sh
python3 -m tests -j 4
node --test tests/js/*.test.js
```

Running `python3 -m tests` uses one process. Each parallel worker runs whole modules and reuses imported libraries. OpenDSS state stays local to the process. Use fewer workers on memory-limited hosts. Select one module with `python3 -m unittest tests.test_island_service`.

The default suite discovers `tests/test_*.py`. Keep new regression tests there and shared inputs in `tests/fixtures/`. The full solver and browser scenarios run separately.

## Integration checks

Use a fresh container for each command below. These tests write project outputs, and some use the same sample projects. The design and full backend checks run Julia and REopt and may require external data services.

```sh
docker build --build-arg OMF_REV="$(git ls-remote --exit-code https://github.com/nreca-bts/omf.git HEAD | cut -f1)" -t mguim .
docker run --rm -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 mguim -m tests -j 4
docker run --rm mguim -m tests.smoke gen_mgs gui resilience control
docker run --rm mguim -m tests.smoke hosting_cap
docker run --rm mguim -m tests.smoke design
docker run --rm mguim -m tests.backend_full
```

The backend command runs all six scenarios. To run just the five Lehigh cases (one to four islands and automatic partitioning), append `lehigh`. Append `mackelroy` for the larger feeder. Pull requests run the groups on separate runners and requires both to pass. The older project matrix is available separately via `python3 -m tests.smoke legacy`.

Docker defaults to OMF's `master` branch. Passing the current commit as above invalidates cached layers when OMF changes. To reproduce a CI run, use the SHA logged by `resolve_omf` as `OMF_REV`. Both runners read the Docker layer cache populated on `main`. The release job runs every check on the single image it publishes.

## Browser checks

For the interactive circuit builder, run `python3 -m http.server --bind 127.0.0.1 8000` from the repository root and open [the test page](http://127.0.0.1:8000/tests/js/circuitBuilder.html).

The Selenium suite requires Chrome, Selenium and webdriver-manager. Start the GUI in a disposable checkout and run `python3 -m tests.frontend http://localhost:5000` in the same checkout. The browser and server must share the uploads directory. Each project triggers a full model run.
