"""Cross-check solved examples against the original meters and the reports a planner sees."""
import json

import numpy as np
import pandas as pd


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


def check_design(project, data, meters, *, check_normal_load=True):
	"""Verify output consistency without assuming a particular optimal resource mix."""
	passes = {}
	for name, island in data['MICROGRIDS'].items():
		folder = project / f'reopt_{name}'
		inputs = json.loads((folder / 'allInputData.json').read_text())
		result = json.loads((folder / 'results.json').read_text())
		np.testing.assert_equal(int(inputs['outageDuration']), 48)
		start = int(inputs['outage_start_hour']) - 1
		window = slice(start, start + 48)
		critical = [m for m in island['loads'] if m in data['CRITICAL_LOADS']]
		target = meters[island['loads']].sum(axis=1).clip(lower=0).to_numpy()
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
		np.testing.assert_allclose(result['ElectricUtility']['electric_to_load_series_kw'][window],
			0, rtol=0, atol=.001, err_msg=name)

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
		# Project costs and reused equipment credits enter net capex and NPV
		# with opposite signs. Both are rounded independently to whole dollars.
		finance = result['Financial']
		costs = pd.read_csv(project / f'mg_add_cost_{name}.csv')['Cost Estimate ($)'].sum()
		if not 0 < costs <= row['CapEx ($)'] + .5:
			raise AssertionError(f'{name}: project budget does not cover its distribution and control costs')
		np.testing.assert_allclose(row['CapEx after Tax Incentives ($)'] + row['Net Present Value ($)'],
			finance['initial_capital_costs_after_incentives'] + finance['npv'], rtol=0, atol=1, err_msg=name)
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


def check_project(project, data):
	"""Check the six real scenarios after the solver returns, including cached runs."""
	if (project / '0crashed.txt').exists():
		raise AssertionError(f'{project.name} crashed. Check logs.log')
	meters = pd.read_csv(data['LOAD_CSV'])
	# All six scenarios request 48 hours and have zero load growth.
	peak = meters[data['CRITICAL_LOADS']].sum(axis=1).argmax()
	check_control(project, data, max(0, min(peak - 24, 8760 - 48)), 48)
	check_coverage(project, check_design(project, data, meters))
	final = (project / 'output_final.html').read_text()
	reports = ['overview.html', 'view_inputs.html', 'output_control.html']
	if data['OUTAGE_CSV']:
		reports.append('output_resilience.html')
	reports.extend(f'reopt_{name}/cleanMicrogridDesign.html' for name in data['MICROGRIDS'])
	for report in reports:
		if report not in final or not (project / report).stat().st_size:
			raise AssertionError(f'{project.name}: missing or empty {report}')
