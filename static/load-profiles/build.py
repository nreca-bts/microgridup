"""Rebuild the offline library from a local REopt.jl checkout. See README.md."""
from pathlib import Path
import json
import math
import shutil
import struct
import subprocess
import sys

REVISION = '9dafc721f85ea7a383183faa2f5d9a30bc8e4b0a'
# Floor areas (ft²) and representative climate locations from DOE Commercial Reference Buildings.
TYPES = {
    'SmallOffice': ('Small office', 5500), 'MediumOffice': ('Medium office', 53628),
    'LargeOffice': ('Large office', 498588), 'Hospital': ('Hospital', 241351),
    'Outpatient': ('Outpatient clinic', 40946), 'PrimarySchool': ('Primary school', 73960),
    'SecondarySchool': ('Secondary school', 210887), 'SmallHotel': ('Small hotel', 43200),
    'LargeHotel': ('Large hotel', 122120), 'MidriseApartment': ('Midrise apartment', 33740),
    'Warehouse': ('Warehouse', 52045), 'RetailStore': ('Stand-alone retail', 24962),
    'StripMall': ('Strip mall', 22500), 'Supermarket': ('Supermarket', 45000),
    'FastFoodRest': ('Quick service restaurant', 2500), 'FullServiceRest': ('Full service restaurant', 5500),
}
CITIES = {'Miami': '1A', 'Houston': '2A', 'Phoenix': '2B', 'Atlanta': '3A', 'LosAngeles': '3B-Coast',
          'LasVegas': '3B', 'SanFrancisco': '3C', 'Baltimore': '4A', 'Albuquerque': '4B',
          'Seattle': '4C', 'Chicago': '5A', 'Boulder': '5B', 'Minneapolis': '6A', 'Helena': '6B',
          'Duluth': '7', 'Fairbanks': '8'}


def build(repo):
    if subprocess.check_output(['git', '-C', repo, 'rev-parse', 'HEAD'], text=True).strip() != REVISION:
        raise ValueError('Check out REopt.jl revision ' + REVISION)
    source = repo / 'data/load_profiles'
    totals = json.loads((source / 'total_electric_annual_kwh.json').read_text())
    output = Path(__file__).resolve().parent
    catalog = dict(revision=REVISION, types=[dict(id=k, label=v[0], area=v[1]) for k, v in TYPES.items()], cities={})
    for city, zone in CITIES.items():
        annual = []
        with (output / f'{city}.bin').open('wb') as stream:
            for kind in TYPES:
                path = source / 'electric' / f'crb8760_norm_{city}_{kind}.dat'
                values = [float(x) for x in path.read_text().split()]
                if len(values) != 8760 or not all(math.isfinite(x) and x >= 0 for x in values) or max(values) <= 0:
                    raise ValueError(path)
                peak = max(values)
                stream.write(struct.pack('<8760H', *(round(v / peak * 65535) for v in values)))
                annual.append(totals[city][kind.lower()])
        catalog['cities'][city] = dict(zone=zone, kwh=annual)
    (output / 'catalog.json').write_text(json.dumps(catalog, indent=2) + '\n')
    for name in ('LICENSE', 'NOTICE'):
        shutil.copyfile(repo / name, output / (name + '.txt'))


if __name__ == '__main__':
    build(Path(sys.argv[1]))
