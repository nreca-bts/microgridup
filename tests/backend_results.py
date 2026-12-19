"""Cross-check solved examples against the original meters and the reports a planner sees."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from omf.solvers.opendss import dssConvert
from openpyxl import load_workbook


def check_control(project, data, start, duration):
	"""The pipeline can publish a report even if Control returned an error panel."""
	page = (project / 'output_control.html').read_text()
	timestamp = pd.Timestamp(int(data['REOPT_INPUTS']['year']), 1, 1) + pd.Timedelta(hours=start)
	if f'{timestamp:%Y-%m-%d %H:%M} for {duration} hours' not in page or 'timezcontrol_inrush_plot.html' not in page:
		raise AssertionError(f'{project.name}: missing or failed {duration}-hour control simulation. {page[:500]}')
	table = pd.read_html(project / 'timezcontrol_inrush_plot.html', encoding='utf-8')[0].set_index('Microgrid')
	islands = data['MICROGRIDS']
	np.testing.assert_equal(sorted(table.index), sorted(islands))
	monitors = pd.read_csv(project / 'timezcontrol_load.csv')
	# The monitor starts 24 hours early and increments before the first solve.
	first = (start - 24) % 8760 + 25
	hours = range(first, first + duration)
	columns = ['V1(PU)', 'V2(PU)', 'V3(PU)']
	critical = set(data['CRITICAL_LOADS'])
	for name, island in islands.items():
		meters = critical.intersection(island['loads'])
		row = table.loc[name]
		np.testing.assert_equal(row['Critical meters'], len(meters), err_msg=name)
		if not meters:
			np.testing.assert_equal(row['Island model'], 'No critical meters')
			continue
		# A feasible time-limited solution can have a different equipment mix.
		# Only the fossil-backed islands have an OpenDSS voltage source.
		if row['Island model'] == 'Energy balance only':
			result = json.loads((project / f'reopt_{name}/results.json').read_text())
			np.testing.assert_equal(result.get('Generator', {}).get('size_kw', 0), 0, err_msg=name)
			continue
		np.testing.assert_equal(row['Island model'], 'Voltage source', err_msg=name)
		names = ['monload-' + meter.casefold() for meter in meters]
		samples = monitors[monitors.Name.str.casefold().isin(names) & monitors.hour.isin(hours)]
		expected = pd.MultiIndex.from_product([names, hours])
		volts = samples.set_index([samples.Name.str.casefold(), 'hour']).reindex(index=expected, columns=columns)
		# Empty phase columns are normal for single-phase meters. Missing hours are not.
		if not np.isfinite(volts.min(axis=1)).all():
			raise AssertionError(f'{project.name}/{name}: missing critical voltage measurements')
		np.testing.assert_allclose(float(row['Minimum phase voltage (pu)']), volts.min().min(),
			rtol=0, atol=.00051, err_msg=name)


def _schedule(feeder, key):
	"""Read the final DSS command, after all islands have been added."""
	device = feeder[key]
	shape = feeder['loadshape.' + device['yearly']]
	storage = key.startswith('storage.')
	np.testing.assert_equal(shape['useactual'], 'no' if storage else 'yes', err_msg=key)
	np.testing.assert_equal((int(shape['npts']), float(shape['interval'])), (8760, 1), err_msg=key)
	values = np.asarray(shape['mult'].strip('[]()').split(','), dtype=float)
	np.testing.assert_equal(values.shape, (8760,), err_msg=key)
	return values * float(device['kwrated']) if storage else values


def check_energy(name, island, feeder, result, scenario, inputs, window):
	"""Compare scheduled AC power. Actual QSTS delivery also depends on voltage and feeder losses."""
	grid = result['ElectricUtility']
	grid_charge = np.asarray(grid['electric_to_storage_series_kw'])
	imports = grid_charge + grid['electric_to_load_series_kw']
	np.testing.assert_allclose(imports[window], 0, rtol=0, atol=.001, err_msg=f'{name} outage imports')
	# REopt rounds each hourly flow to .001 kW and purchases to .01 kWh.
	per_series = 8760 * .0005
	purchased = grid['annual_energy_supplied_kwh']
	np.testing.assert_allclose(imports.sum(), purchased, rtol=0, atol=2 * per_series + .005,
		err_msg=f'{name} grid purchases')
	# These scenarios have a flat energy price. Demand and exports are billed separately.
	np.testing.assert_allclose(result['ElectricTariff']['year_one_energy_cost_before_tax'],
		purchased * float(inputs['energyCost']), rtol=0, atol=.01, err_msg=f'{name} energy charge')

	# Each example has one distinct generation bus per island. Unassigned
	# legacy units elsewhere on the feeder do not serve this island in REopt.
	existing = set(island['gen_obs_existing'])
	local_charge = np.zeros(8760)
	for source, kind in [('PV', 'solar'), ('Wind', 'wind'), ('Generator', 'fossil'), ('ElectricStorage', 'battery')]:
		device = 'storage.' if kind == 'battery' else 'generator.'
		names = [n for n in existing if n.startswith(kind + '_')] + [kind + '_' + island['gen_bus']]
		scheduled = sum((_schedule(feeder, device + n) for n in names if device + n in feeder), np.zeros(8760))
		unit = result.get(source, {})
		expected = np.zeros(8760)
		if source == 'ElectricStorage':
			discharge = np.asarray(unit.get('storage_to_load_series_kw') or np.zeros(8760))
			expected = discharge - grid_charge - local_charge
			if unit.get('size_kwh'):
				battery = scenario['storage']['attr']['ElectricStorage']
				soc = unit['soc_series_fraction']
				initial = soc[-1] if battery.get('optimize_soc_init_fraction') else battery['soc_init_fraction']
				change = (soc[-1] - initial) * unit['size_kwh']
				loss = (grid_charge.sum() * (1 - battery['grid_charge_efficiency'])
					+ local_charge.sum() * (1 - battery['charge_efficiency'])
					+ discharge.sum() * (1 / battery['discharge_efficiency'] - 1))
				# Allow for four charging sources, discharge and the rounded SOC endpoints.
				margin = per_series * (4 + 1 / battery['discharge_efficiency']) + .001 * unit['size_kwh'] + .01
				np.testing.assert_allclose(-expected.sum(), change + loss, rtol=0, atol=margin,
					err_msg=f'{name} storage losses and change in stored energy')
		elif unit:
			# Exclude curtailment. Battery charging is counted here as a generator
			# output and in the signed storage schedule as a withdrawal.
			local_charge += unit['electric_to_storage_series_kw']
			expected = sum(np.asarray(unit[f'electric_to_{sink}_series_kw']) for sink in ('load', 'storage', 'grid'))
			if source == 'Generator':
				gen = scenario['generator']
				gallons = unit['annual_fuel_consumption_gal']
				if gen['electric_efficiency_full_load'] == gen['electric_efficiency_half_load']:
					yield_kwh = gen['electric_efficiency_full_load'] * gen['fuel_higher_heating_value_kwh_per_gal']
					np.testing.assert_allclose(expected.sum(), gallons * yield_kwh, rtol=0,
						atol=3 * per_series + .005 * yield_kwh, err_msg=f'{name} diesel fuel')
				rate = float(inputs['dieselFuelCostGal'])
				np.testing.assert_allclose(unit['year_one_fuel_cost_before_tax'], gallons * rate,
					rtol=0, atol=.5 + .005 * rate, err_msg=f'{name} fuel cost')
		np.testing.assert_allclose(scheduled, expected, rtol=0, atol=.01, err_msg=f'{name} OpenDSS {source}')


def check_costs(name, row, costs, result, scenario, feeder, bus):
	"""Rebuild credits from the actual purchase in DSS, independently of the report's inventory."""
	finance = result['Financial']
	battery = result.get('ElectricStorage', {})
	purchase = feeder.get('storage.battery_' + bus, {})
	gross = net = 0
	# None of the six examples has existing wind. REopt prices existing
	# diesel and PV natively, but treats every modeled battery as new.
	for unit, label, replacement in [('kw', 'Power (kW)', 'inverter'), ('kwh', 'Energy Storage (kWh)', 'battery')]:
		bought = float(purchase.get(unit + 'rated', 0))
		np.testing.assert_allclose(row['New Battery ' + label], bought, atol=.0001, rtol=0, err_msg=name)
		reuse = battery.get('size_' + unit, 0) - bought
		if not reuse:
			continue
		storage = scenario['storage']['attr']['ElectricStorage']
		terms = scenario['financial']
		gross += reuse * storage['installed_cost_per_' + unit]
		rate = storage['net_present_cost_per_' + unit]
		year = storage[replacement + '_replacement_year']
		if year < terms['analysis_years']:
			# Reusing the battery does not avoid the future replacement.
			rate -= storage['replace_cost_per_' + unit] * (1 - terms['owner_tax_rate_fraction']) / (
				1 + terms['owner_discount_rate_fraction']) ** year
		net += reuse * max(0, rate)
	capital = finance['initial_capital_costs']
	after_tax = finance['initial_capital_costs_after_incentives']
	net = min(net, max(0, after_tax))
	expected = {
		'CapEx ($)': capital - min(gross, max(0, capital)) + costs,
		'CapEx after Tax Incentives ($)': after_tax - net + costs,
		'Net Present Value ($)': finance['lcc_bau'] - finance['lcc'] + net - costs,
		'O+M Costs (Yr 1 $ before tax)': finance['year_one_om_costs_before_tax'],
	}
	for label, value in expected.items():
		np.testing.assert_allclose(row[label], value, rtol=0, atol=.51, err_msg=f'{name} {label}')
	return row[list(expected)]


def check_overview(project, budgets, gallons):
	"""The overview splits wide tables for print. Mackelroy's summary is in the second table."""
	tables = pd.read_html(project / 'overview.html', match='Microgrid Name', encoding='utf-8', index_col=0)
	shown = pd.concat(tables, axis=1)
	for name, costs in budgets.items():
		for label, dollars in costs.items():
			np.testing.assert_equal(float(shown.at[label, name]), dollars, err_msg=f'{name} {label}')
	for label, dollars in pd.DataFrame(budgets).sum(axis=1).items():
		# The island tariffs are separate. A shared-meter NPV cannot be added.
		if label == 'Net Present Value ($)' and len(budgets) > 1:
			np.testing.assert_equal(shown.at[label, 'Summary'], '—')
		else:
			np.testing.assert_equal(float(shown.at[label, 'Summary']), dollars, err_msg=f'Summary {label}')
	coverage, = pd.read_html(project / 'overview.html', match='Annual diesel', encoding='utf-8', index_col=0)
	for name, fuel in gallons.items():
		np.testing.assert_allclose(float(coverage.at[name, 'Annual diesel (gal)']), fuel,
			rtol=0, atol=.0501, err_msg=f'{name} reported fuel')


def check_proforma(folder, finance, years):
	"""Compare the exported, undiscounted project cash flows through the final operating year."""
	proposed = np.asarray(finance['offtaker_annual_free_cashflows'])
	baseline = np.asarray(finance['offtaker_annual_free_cashflows_bau'])
	project = proposed - baseline
	book = load_workbook(folder / 'ProForma.xlsx', read_only=True, data_only=True)
	try:
		rows = {row[0]: row[1:years+2] for row in book.active.values}
		for label, amounts in [('Project Free Cash Flow', project), ('Cumulative Project Free Cash Flow', project.cumsum())]:
			np.testing.assert_equal(amounts.shape, (years + 1,))
			np.testing.assert_allclose(np.asarray(rows[label], dtype=float), amounts, rtol=0, atol=.005,
				err_msg=f'{folder.name} {label}')
	finally:
		book.close()


def check_design(project, data, meters, *, check_normal_load=True):
	"""Verify output consistency without assuming a particular optimal resource mix."""
	passes = {}
	budgets, gallons = {}, {}
	feeder = {obj['object']: obj for obj in dssConvert.dssToTree(project / 'circuit_plus_mgAll.dss')
		if obj.get('!CMD') == 'new'}
	for name, island in data['MICROGRIDS'].items():
		folder = project / f'reopt_{name}'
		inputs = json.loads((folder / 'allInputData.json').read_text())
		result = json.loads((folder / 'results.json').read_text())
		np.testing.assert_equal(int(inputs['outageDuration']), 48)
		start = int(inputs['outage_start_hour']) - 1
		window = slice(start, start + 48)
		critical = [m for m in island['loads'] if m in data['CRITICAL_LOADS']]
		for meter in island['loads']:
			np.testing.assert_allclose(_schedule(feeder, 'load.' + meter.casefold()), meters[meter],
				rtol=0, atol=.0001, err_msg=f'{name} OpenDSS {meter}')
		target = meters[island['loads']].sum(axis=1).clip(lower=0).to_numpy(copy=True)
		target[window] = meters[critical].sum(axis=1).clip(lower=0).to_numpy()[window]
		served = np.zeros(8760)
		for source in ('ElectricUtility', 'PV', 'Wind', 'Generator'):
			if source in result:
				served += result[source]['electric_to_load_series_kw']
		discharge = result.get('ElectricStorage', {}).get('storage_to_load_series_kw')
		if discharge:
			served += discharge
		# Individual REopt flows are rounded to thousandths of a kW.
		period = slice(None) if check_normal_load else window
		np.testing.assert_allclose(served[period], target[period], rtol=0, atol=.01, err_msg=name)
		scenario = json.loads((folder / 'REoptInputs.json').read_text())['s']
		check_energy(name, island, feeder, result, scenario, inputs, window)
		if check_normal_load:
			check_proforma(folder, result['Financial'], int(inputs['analysisYears']))

		replay = json.loads((folder / 'resultsResilience.json').read_text())
		survival = np.asarray(replay['resilience_by_time_step'])
		if survival.shape != (8760,) or not ((0 <= survival) & (survival <= 8760)).all():
			raise AssertionError(f'{project.name}/{name}: incomplete outage replay')
		passes[name] = survival >= 48

		tag = 'mgAll' if name == max(data['MICROGRIDS']) else name
		report = pd.read_csv(project / f'ultimate_rep_circuit_plus_{tag}.dss.csv')
		np.testing.assert_equal(report['Microgrid Name'].tolist(), [name])
		row = report.iloc[0]
		for tech, label in [('Generator', 'Fossil Generation'), ('PV', 'Solar'), ('Wind', 'Wind')]:
			rated = result.get(tech, {}).get('size_kw', 0)
			existing = row[f'Existing {label} (kW)']
			np.testing.assert_allclose(row[f'New {label} (kW)'], max(0, rated - existing),
				rtol=0, atol=.0001, err_msg=f'{name} {tech}')
		np.testing.assert_allclose(row['Average Outage Survived (h)'], survival.mean(),
			rtol=0, atol=.51, err_msg=name)
		costs = pd.read_csv(project / f'mg_add_cost_{name}.csv')['Cost Estimate ($)'].sum()
		if not 0 < costs <= row['CapEx ($)'] + .5:
			raise AssertionError(f'{name}: project budget does not cover its distribution and control costs')
		budgets[name] = check_costs(name, row, costs, result, scenario, feeder, island['gen_bus'])
		gallons[name] = result.get('Generator', {}).get('annual_fuel_consumption_gal', 0)
	# Saved smoke tests rebuild only the feeder and island CSVs. Full runs
	# also publish the current overview and incremental cash-flow workbook.
	if check_normal_load:
		check_overview(project, budgets, gallons)
	return passes


def check_coverage(project, passes):
	"""Read displayed rows so a skipped island or an averaged success rate fails CI."""
	coverage, = pd.read_html(project / 'overview.html', match='Starts meeting target', encoding='utf-8')
	coverage = coverage.set_index('Design')
	if len(passes) > 1:
		passes = {**passes, 'All islands together': np.logical_and.reduce(list(passes.values()))}
	for name, hits in passes.items():
		np.testing.assert_equal(float(coverage.loc[name, 'Target (h)']), 48)
		shown = coverage.loc[name, 'Starts meeting target']
		if not shown.startswith(f'{hits.sum():,} / 8,760'):
			raise AssertionError(f'{name}: expected {hits.sum()} successful starts, got {shown}')


def check_project(project, data, *, expect_control=True):
	"""Check the six real scenarios after the solver returns, including cached runs."""
	if (project / '0crashed.txt').exists():
		raise AssertionError(f'{project.name} crashed. Check logs.log')
	meters = pd.read_csv(data['LOAD_CSV'])
	# All six scenarios request 48 hours and have zero load growth.
	if expect_control:
		peak = meters[data['CRITICAL_LOADS']].sum(axis=1).argmax()
		check_control(project, data, max(0, min(peak - 24, 8760 - 48)), 48)
	elif 'Control simulation skipped' not in (project / 'output_control.html').read_text():
		raise AssertionError(f'{project.name}: expected the no-fault control report')
	check_coverage(project, check_design(project, data, meters))
	final = (project / 'output_final.html').read_text()
	reports = ['overview.html', 'view_inputs.html', 'output_control.html']
	if data['OUTAGE_CSV']:
		reports.append('output_resilience.html')
	reports.extend(f'reopt_{name}/cleanMicrogridDesign.html' for name in data['MICROGRIDS'])
	for report in reports:
		if report not in final or not (project / report).stat().st_size:
			raise AssertionError(f'{project.name}: missing or empty {report}')


def check_lehigh_demo(project):
	"""Verify the project Chrome just created, including the original uploads and editor defaults."""
	root = Path(__file__).resolve().parents[1]
	data = json.loads((project / 'allInputData.json').read_text())
	defaults = json.loads((root / 'static/project_defaults.json').read_text())
	lehigh = json.loads((root / 'static/lehigh_3mg_inputs.json').read_text())
	np.testing.assert_equal(data['MODEL_DIR'], project.name)
	np.testing.assert_equal(data['REOPT_INPUTS'], dict(defaults['REOPT_INPUTS'], year=2017))
	np.testing.assert_equal(sorted(data['CRITICAL_LOADS']), sorted(lehigh['CRITICAL_LOADS']))
	np.testing.assert_equal(data['FAULTED_LINES'], [])
	np.testing.assert_equal(data['OUTAGE_CSV'], None)
	np.testing.assert_equal(list(data['MICROGRIDS']), ['mg0'])
	island = data['MICROGRIDS']['mg0']
	np.testing.assert_equal((island['switch'], island['gen_bus']), ('sub', '650'))
	for saved, original in [('circuit_original.dss', 'lehigh_base_phased.dss'), ('loads_original.csv', 'lehigh_load.csv')]:
		if (project / saved).read_bytes() != (root / 'tests/fixtures' / original).read_bytes():
			raise AssertionError(f'{project.name}: {saved} differs from {original}')
	meters = pd.read_csv(project / 'loads_original.csv', nrows=0).columns.drop('hour')
	np.testing.assert_equal(sorted(island['loads']), sorted(meters))
	check_project(project, data, expect_control=False)


if __name__ == '__main__':
	import sys
	from microgridup import PROJ_DIR
	check_lehigh_demo(Path(PROJ_DIR, sys.argv[1]))
	print('Lehigh demo report, dispatch, costs and outage coverage passed.')
