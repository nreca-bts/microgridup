"""Opt-in REopt benchmark for Mackelroy mg2. See docs/solver-benchmark.md."""
import argparse
import csv
import json
import logging
import math
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

import pandas as pd

import microgridup as mgu
import microgridup_design as design
from tests import backend_full


def prepare(directory):
    # Stop the existing case just before the worker pool and weather lookup.
    with patch.object(mgu, 'PROJ_DIR', directory), \
            patch.object(mgu.microgridup_hosting_cap, 'run_hosting_capacity'), \
            patch.object(design, 'run_reopt', side_effect=SystemExit('prepared')) as run:
        try:
            backend_full.test_mackelroy()
        except SystemExit as e:
            if e.code != 'prepared':
                raise
    return run.call_args.args[0]


def offline_solver(archive):
    # Only use resource series from the archived study. Its old island demand
    # and equipment limits differ from the current test.
    utility = json.loads((archive / 'reopt_mg2/REoptInputs.json').read_text())['s']['electric_utility']
    with (archive / 'production_factor_series.csv').open() as f:
        solar = [float(r['pv_production_factor_series']) for r in csv.DictReader(f)]
    julia = Path(design.reopt_jl.JULIA_CACHE_HOME, 'bin/julia')
    image = Path(design.reopt_jl.__file__).with_name('reopt_jl.so')
    if not image.is_file():
        raise FileNotFoundError(f'Use the MicrogridUP Docker image with its compiled REopt solver. Missing {image}')

    def solve(folder, filename, *, outages, max_runtime_s, tolerance):
        path = Path(folder, filename)
        request = json.loads(path.read_text())
        request['ElectricUtility'].update({k: v for k, v in utility.items() if k.startswith('emissions_factor_series_lb_')})
        request['ElectricUtility']['renewable_energy_fraction_series'] = [0.]
        request['PV']['production_factor_series'] = solar
        if 'Wind' in request:
            assert request['Wind']['max_kw'] == 0
            request['Wind']['production_factor_series'] = [0.] * 8760
        path.write_text(json.dumps(request))
        assert outages
        subprocess.run([str(julia) if julia.is_file() else 'julia', '--startup-file=no', f'--sysimage={image}', '-e',
                        'using .REoptSolver; REoptSolver.run(ARGS[1], true, false, parse(Int, ARGS[2]), '
                        '"offline", parse(Float64, ARGS[3]), 0)',
                        str(path.parent.resolve()), str(max_runtime_s), str(tolerance)], check=True)
        return 'Offline REopt benchmark'
    return solve


def benchmark(data, tight, gap, seconds):
    settings = data['REOPT_INPUTS'].copy()
    if tight:
        # No generator sales or curtailment, no existing assets. In this case
        # the only two sinks are the site's load and the battery charger.
        meters = data['MICROGRIDS']['mg2']['loads']
        peak = pd.read_csv('loads.csv', usecols=meters).sum(axis=1).max()
        settings['dieselMax'] = min(settings['dieselMax'], math.ceil(peak + settings['batteryPowerMax']))
    settings.update(maxRuntimeSeconds=seconds, solverTolerance=gap)
    inputs = mgu.get_immutable_dict({**data, 'REOPT_INPUTS': settings})
    print(f"Starting diesel limit {settings['dieselMax']} kW, target {gap:.0%}", flush=True)
    # _run includes MicrogridUP's normal verification of the solver result.
    design._run(inputs, 'mg2', logging.getLogger(__name__), invalidate_cache=True)
    result = json.loads(Path('reopt_mg2/results.json').read_text())
    print(json.dumps(dict(diesel_max_kw=settings['dieselMax'], target=gap, status=result['status'],
                          primal=result['primal_status'], gap=result['relative_gap'], seconds=result['solver_seconds'],
                          lcc=result['Financial']['lcc'], diesel_kw=result['Generator']['size_kw'])), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, default=Path(mgu.PROJ_DIR, 'mackelroy'))
    parser.add_argument('--seconds', type=int, default=120)
    parser.add_argument('--mode', choices=['standard', 'quick', 'both'], default='both')
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error('--seconds must be positive')
    start = Path.cwd()
    with tempfile.TemporaryDirectory() as projects, \
            patch.object(design.reopt_jl, 'run_reopt_jl', side_effect=offline_solver(args.archive.resolve())):
        try:
            data = prepare(projects)
            os.chdir(Path(projects, data['MODEL_DIR']))
            failed = 0
            for mode, gap in [('standard', 0.05), ('quick', 0.15)]:
                if args.mode not in (mode, 'both'):
                    continue
                for tight in (False, True):
                    try:
                        benchmark(data, tight, gap, args.seconds)
                    except design.ReoptRunError as exc:
                        print(json.dumps(dict(tight=tight, target=gap, error=str(exc))), flush=True)
                        failed += 1
            if failed:
                raise SystemExit(f'{failed} trials did not produce a verified solution.')
        finally:
            os.chdir(start)


if __name__ == '__main__':
    main()
