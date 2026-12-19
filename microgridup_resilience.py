import random, json, os, csv
from calendar import isleap
from html import escape
from math import fsum
from pathlib import Path
from random import randint
from datetime import datetime as dt
from datetime import timedelta as td
import networkx as nx
import pandas as pd
from numpy.random import exponential
import plotly.graph_objects as go
from microgridup_plot import style_chart
from microgridup_assets import project_plotlyjs
import microgridup
import microgridup_validation as validation
from omf.solvers import opendss
from omf.solvers.opendss import dssConvert
from omf.models.microgridControl import customerCost1, utilityOutageTable


def _internal_components(omd, microgrids, branches):
	"""Trace the same physical islands as validation, regardless of branch orientation."""
	graph, edges = validation._circuit_graph(omd)
	edges = {str(name).strip().casefold(): edge for name, edge in edges.items()}
	switches = {name: str(validation._microgrid_switch(mg)).strip().casefold() for name, mg in microgrids.items()}
	islands = graph.to_undirected()
	switch_edges = {edges[switch] for switch in switches.values()}
	islands.remove_edges_from(switch_edges)
	components = {}
	for name, mg in microgrids.items():
		root = str(mg.get('gen_bus') or edges[switches[name]][1]).strip().casefold()
		buses = nx.node_connected_component(islands, root)
		internal = {key for key, (source, target) in branches.items()
			if source in buses and target in buses and (source, target) not in switch_edges}
		components[name] = internal | {bare for _, bare in internal}
	return components


def _valid_hours(hours):
	# REopt stops at one full year even when backup is still available.
	return type(hours) in (int, float) and 0 <= hours <= 8760


def hourly_survival(folder, outputs=None):
	"""Read REopt start hours from either export and reject mixed or invalid results."""
	path = folder / 'resultsResilience.json'
	results = json.loads(path.read_text()) if path.is_file() else {}
	report = folder / 'allOutputData.json'
	if outputs is None:
		outputs = json.loads(report.read_text()) if report.is_file() else {}
	profile = None
	for source, record, field, stats in (
		(path, results, 'resilience_by_time_step', ('resilience_hours_min', 'resilience_hours_max', 'resilience_hours_avg')),
		(report, outputs, 'resilience1', ('minOutage1', 'maxOutage1', 'avgOutage1'))):
		if not isinstance(record, dict):
			raise ValueError(f'{source} must contain a JSON object.')
		if field not in record:
			continue
		values = record[field]
		if not isinstance(values, list) or len(values) != 8760 or not all(map(_valid_hours, values)):
			raise ValueError(f'{source} must contain 8760 values between 0 and 8760 hours in {field}.')
		if profile is not None and profile != values:
			raise ValueError('REopt survival hours differ from the report.')
		profile = values
		# REopt exports the mean to two decimal places.
		for key, actual, precision in zip(stats, (min(values), max(values), fsum(values) / 8760), (0, 0, .005000001)):
			if key in record and (not _valid_hours(record[key]) or abs(record[key] - actual) > precision):
				raise ValueError(f'{source} {key} is inconsistent with hourly survival.')
	return profile


def _critical_survival_profile(name):
	"""Return REopt hours of critical service for each start hour and flag legacy averages."""
	folder = Path(f'reopt_{name}')
	profile = hourly_survival(folder)
	if profile is not None:
		return profile, False
	# Older saved projects may only have the annual mean.
	report = folder / 'allOutputData.json'
	average = json.loads(report.read_text()).get('avgOutage1') if report.is_file() else None
	if not _valid_hours(average):
		raise ValueError(f'Microgrid {name} has neither hourly survival data nor a valid avgOutage1.')
	return [average] * 8760, True


def _start_hour(timestamp, load_year=None):
	"""Return the zero-based REopt profile hour, or None for an unmodeled start."""
	# Saved projects without a load year used the nonleap convention.
	year = 2001 if load_year is None else int(load_year)
	day = 28 if (timestamp.month, timestamp.day) == (2, 29) and not isleap(year) else timestamp.day
	days = (dt(year, timestamp.month, day) - dt(year, 1, 1)).days
	# REopt uses the first 8,760 hours, dropping December 31 in leap years.
	return days * 24 + timestamp.hour if days < 365 else None


def _interruption_groups(events, key='Meter'):
	"""Group service interruptions by meter or continuous backup demand by island."""
	ordered = events.sort_values([key, 'Start', 'Finish'], ascending=[True, True, False])
	# A nested fault may have ended while an earlier fault is still active.
	previous_end = ordered.groupby(key)['Finish'].cummax().shift()
	first = ordered[key].ne(ordered[key].shift()) | ordered['Start'].gt(previous_end)
	if key == 'Meter':
		# Touching records count as separate customer events, but leave no
		# time for the island to recharge or refuel between external faults.
		adjacent = ordered['Start'].eq(previous_end)
		if 'Backup expired' in ordered:
			# If a previous fault clears just as backup expires, service never resumed.
			# Another record may start at this instant and sort before the clipped interval.
			adjacent &= ~ordered.groupby([key, 'Start'])['Backup expired'].transform('any')
		first |= adjacent
	return ordered.groupby(first.fillna(True).cumsum(), sort=False)


def _interruptions(events):
	"""Use one interval per customer interruption, not one per fault report."""
	groups = _interruption_groups(events)
	rows = groups.head(1)[['Start', 'Finish', 'Duration_min']].copy()
	# Timestamps determine overlap and reliability indices. For customer-minute
	# totals, retain the CSV's subsecond precision even when a later fault extends service loss.
	rows['Finish'] = groups['Finish'].transform('max').loc[rows.index]
	offsets = (events['Start'] - groups['Start'].transform('min')).dt.total_seconds() / 60
	durations = offsets + events['Duration_min']
	rows['Duration_min'] = durations.groupby(groups.ngroup()).transform('max').loc[rows.index]
	return rows


def _replay_critical(events, internal, data):
	"""Share backup across known external faults. Never infer a location from a missing ID."""
	residual = events.copy()
	residual['Backup expired'] = False
	known = events.dropna(subset=['Component'])
	external = known.loc[[component not in internal[mg] for component, mg in zip(known['Component'], known['Microgrid'])]]
	legacy = []
	unmodeled = set()
	for mg, rows in external.groupby('Microgrid'):
		hours, used_average = _critical_survival_profile(mg)
		load_year = None
		if used_average:
			legacy.append(mg)
		else:
			overrides = data['MICROGRIDS'][mg].get('parameter_overrides', {}).get('reopt_inputs', {})
			load_year = overrides.get('year', data.get('REOPT_INPUTS', {}).get('year'))

		def backup_cutoff(start):
			index = _start_hour(start, load_year)
			if index is None:
				unmodeled.add(mg)
				return start
			return start + pd.Timedelta(hours=hours[index])

		# REopt simulates all critical loads together. A later fault affecting
		# another meter cannot replenish the island's fuel or battery.
		starts = _interruption_groups(rows, 'Microgrid')['Start'].transform('min').reindex(rows.index)
		cutoffs = starts.map(backup_cutoff)
		# An event starting after backup ran out retains its original start.
		covered = cutoffs > rows['Start']
		# The CSV can retain fractional customer minutes past a finish
		# timestamp truncated to whole seconds, even right at the cutoff.
		covered_minutes = (cutoffs - rows['Start']).dt.total_seconds() / 60
		remaining = (rows['Duration_min'] - covered_minutes).clip(lower=0)
		restored = (cutoffs >= rows['Finish']) & (remaining == 0)
		residual.drop(index=rows.index[covered & restored], inplace=True)
		shifted = rows.index[covered & ~restored]
		residual.loc[shifted, 'Backup expired'] = True
		residual.loc[shifted, 'Start'] = cutoffs.clip(upper=rows['Finish']).loc[shifted]
		residual.loc[shifted, 'Duration_min'] = remaining.loc[shifted]
	return residual, legacy, unmodeled


def _sustained_minutes(events):
	"""Use OMF's 200-second threshold on one interruption per meter, before rounding."""
	seconds = (events['Finish'] - events['Start']).dt.total_seconds()
	return seconds[seconds > 200] / 60


def _caidi(minutes):
	"""Mean sustained interruption duration, avoiding a ratio of rounded indices."""
	return round(minutes.mean(), 3) if len(minutes) else 0


def _annual_downtime(events):
	"""Split sustained customer minutes at midnight on January 1 for availability."""
	# Classify each whole interruption before splitting it. Two short portions can
	# be a single sustained outage, and a restoration at midnight ends the interval.
	minutes = _sustained_minutes(events)
	starts = events.loc[minutes.index, 'Start']
	ends = events.loc[minutes.index, 'Finish']
	if ends.dt.tz != starts.dt.tz:
		ends = ends.dt.tz_convert(starts.dt.tz)
	crossing = starts.dt.year != ends.dt.year
	totals = minutes[~crossing].groupby(starts.dt.year).sum().to_dict()
	for start, end in zip(starts[crossing], ends[crossing]):
		while start < end:
			stop = min(end, pd.Timestamp(year=start.year + 1, month=1, day=1, tz=start.tz))
			totals[start.year] = totals.get(start.year, 0) + (stop - start).total_seconds() / 60
			start = stop
	return totals


def _annual_stats(events, year, load_count, downtime=None):
	"""Count interruptions in their start year and lost service time in each affected year."""
	if downtime is None:
		downtime = _annual_downtime(events)
	rows = events[events['Start'].dt.year == year]
	minutes = _sustained_minutes(rows)
	saidi = minutes.sum() / load_count
	saifi = len(minutes) / load_count
	asai = 1 - downtime.get(year, 0) / (load_count * (366 if isleap(year) else 365) * 1440)
	# A zero-duration record belongs in the history, not the interruption count.
	interrupted = (rows['Finish'] > rows['Start']) | (rows['Duration_min'] > 0)
	maifi = (interrupted.sum() - len(minutes)) / load_count
	return [round(saidi, 3), round(saifi, 3), _caidi(minutes), round(asai, 8), round(maifi, 3)]


def _monthly_minutes(events):
	"""Sum unrounded customer minutes by interruption start month."""
	return events.groupby(events['Start'].dt.strftime('%Y-%m'))['Duration_min'].sum()


def main(in_csv, data, in_dss, out_html):
	'''
	Output for resilience before/after microgrid deployment.

	:param in_csv: the path of the outage CSV that was created via _many_random_outages()
	:type csv_path: str
	:param data: the data which contains the microgrid definitions
	:type data: dict
	:param in_dss: the path of the circuit file that contains the microgrids
	:type in_dss: str
	:param out_html: the path of the HTML file that will be created in this function
	:type out_html: str
	:rtype: None
	'''
	tree = dssConvert.dssToTree(in_dss)
	omd = dssConvert.evilDssTreeToGldTree(tree)
	load_names = validation._outage_load_aliases(omd)
	branches = validation._outage_branches(omd)
	component_names = validation._outage_component_aliases(branches)
	no_microgrids_df = validation._read_outages_csv(in_csv)
	no_microgrids_df['Meters Affected'] = no_microgrids_df['Meters Affected'].map(
		lambda names: validation._unique_outage_meters(names, load_names))
	for column in ('Start', 'Finish'):
		no_microgrids_df[column] = validation._outage_times(no_microgrids_df[column])
	no_microgrids_df['Replay Duration_min'] = validation._replay_minutes(no_microgrids_df)
	mismatch = (no_microgrids_df['Replay Duration_min'] != no_microgrids_df['Duration_min']).any()
	# Keep meterless events in the raw history, but exclude them from the per-meter replay.
	outages = no_microgrids_df[no_microgrids_df['Meters Affected'] != ''].copy()
	outages['Meters Affected'] = outages['Meters Affected'].str.split()
	atomic_outages = outages.explode('Meters Affected').reset_index(names='Event')
	atomic_outages['Duration_min'] = atomic_outages['Replay Duration_min']
	# OpenDSS identifiers are case insensitive. Preserve the supplied spelling in the report.
	by_meter = {str(meter).strip().casefold(): name for name, mg in data['MICROGRIDS'].items() for meter in mg['loads']}
	critical = {str(meter).strip().casefold() for meter in data['CRITICAL_LOADS']}
	# Keep unmatched IDs for reconciliation, but use the same circuit population
	# for both numerators and denominators. A bad ID is not an avoided outage.
	atomic_outages['Meter'] = atomic_outages['Meters Affected'].str.casefold().map(load_names)
	unmatched = atomic_outages[atomic_outages['Meter'].isna()]
	if not unmatched.empty:
		no_microgrids_df['Unmatched Meters'] = unmatched.groupby('Event')['Meters Affected'].agg(' '.join)
		no_microgrids_df['Unmatched Meters'] = no_microgrids_df['Unmatched Meters'].fillna('')
		atomic_outages = atomic_outages.dropna(subset=['Meter']).copy()
	meters = atomic_outages['Meter']
	atomic_outages['Component'] = atomic_outages['ComponentAff'].str.casefold().map(component_names)
	atomic_outages['Microgrid'] = meters.map(by_meter)
	atomic_outages['Criticality'] = meters.isin(critical)
	# Group meters by criticality and island membership.
	noncritical_without_mg = atomic_outages[(atomic_outages['Criticality'] == False) & (pd.isna(atomic_outages['Microgrid']))]
	noncritical_mg = atomic_outages[(atomic_outages['Criticality'] == False) & (~pd.isna(atomic_outages['Microgrid']))]
	critical_without_mg = atomic_outages[(atomic_outages['Criticality'] == True) & (pd.isna(atomic_outages['Microgrid']))]
	critical_mg = atomic_outages[(atomic_outages['Criticality'] == True) & (~pd.isna(atomic_outages['Microgrid']))]
	# The control simulation sheds noncritical loads. REopt's survival profile only covers critical loads.
	internal = _internal_components(omd, data['MICROGRIDS'], branches)
	unknown = critical_mg.loc[critical_mg['Component'].isna(), 'Event'].nunique()
	critical_mg, legacy, unmodeled = _replay_critical(critical_mg, internal, data)
	# Count each load once even when there are qualified aliases or DSS edits.
	load_count = len(set(load_names.values()))
	if not load_count:
		raise ValueError('Outage replay requires at least one circuit load.')
	categories = {
		'noncritical_without_mg': noncritical_without_mg,
		'noncritical_mg': noncritical_mg,
		'critical_mg': critical_mg,
		'critical_without_mg': critical_without_mg}
	interruptions = {name: _interruptions(events) for name, events in categories.items()}
	df = pd.DataFrame({'CAIDI': {name: _caidi(_sustained_minutes(rows)) for name, rows in interruptions.items()}})
	fig = go.Figure(data=[
		go.Bar(name='Noncritical Outside Microgrid', x=df.columns.to_series(), y=df.loc['noncritical_without_mg'], hoverlabel_namelength=-1),
		go.Bar(name='Noncritical Inside Microgrid', x=df.columns.to_series(), y=df.loc['noncritical_mg'], hoverlabel_namelength=-1),
		go.Bar(name='Critical Inside Microgrid', x=df.columns.to_series(), y=df.loc['critical_mg'], hoverlabel_namelength=-1),
		go.Bar(name='Critical Outside Microgrid', x=df.columns.to_series(), y=df.loc['critical_without_mg'], hoverlabel_namelength=-1)])
	legend_spec = {'orientation':'h', 'xanchor':'left'}#, 'x':0, 'y':-0.2}
	fig.update_layout(
		title = 'Average sustained interruption duration by load category (CAIDI, minutes)',
		legend = legend_spec,
		font = dict(
			family="sans-serif",
			color="black"))
	style_chart(fig)
	caidi_groupings_html = fig.to_html(full_html=False, include_plotlyjs=project_plotlyjs(out_html), default_height='300px')
	# - Generate resilience statistics for SAIDI, SAIFI, CAIDI, ASAI, and MAIFI. Compare stats by year and by no microgrids vs. microgrids
	microgrid_events = pd.concat(categories.values())
	atomic_outages = _interruptions(atomic_outages)
	microgrids_df = pd.concat(interruptions.values())
	# Include years with sustained service loss even if no new outage starts.
	scenarios = [(events, _annual_downtime(events)) for events in (atomic_outages, microgrids_df)]
	# Don't report perfect availability for a year whose only meters were unmatched.
	years = set(atomic_outages['Start'].dt.year) | set(microgrids_df['Start'].dt.year)
	years.update(no_microgrids_df.loc[no_microgrids_df['Meters Affected'] == '', 'Start'].dt.year)
	years = sorted(years.union(*(downtime for _, downtime in scenarios)))
	df = pd.DataFrame(
		[_annual_stats(events, year, load_count, downtime) for year in years for events, downtime in scenarios],
		columns=['SAIDI', 'SAIFI', 'CAIDI', 'ASAI', 'MAIFI'],
		index=[f'stats_{kind}_{year}' for year in years for kind in ('raw', 'new')])
	fig = go.Figure(data=[
		go.Bar(name=f'{name} ({year})', x=df.columns.to_series(), y=df.loc[f'stats_{kind}_{year}'], marker_color=color,
			hovertemplate=['%{x} %{y:.8f}' if column == 'ASAI' else '%{x} %{y:.3f}' for column in df.columns],
			hoverlabel_namelength=-1)
		for year in years
		for kind, name, color in (('raw', 'Without Microgrid', '#c47736'), ('new', 'Microgrid', '#237344'))])
	fig.update_layout(
		title = 'Original and Adjusted Resilience Metrics by Year',
		legend = legend_spec,
		font = dict(
			family="sans-serif",
			color="black"))
	style_chart(fig)
	years_grouping_html = fig.to_html(full_html=False, include_plotlyjs=False, default_height='300px')
	# - Generate outage table
	# Use the same residual events as the annual statistics, including unprotected meters.
	microgrid_meters = microgrid_events.groupby('Event').agg(**{
		'Average Microgrid Duration_min': ('Duration_min', 'mean'),
		'Microgrid Meters Affected': ('Meters Affected', ' '.join),
		'Microgrid Meter Count': ('Meters Affected', 'size'),
		'Microgrid Customer Outage Minutes': ('Duration_min', 'sum')})
	# Retain the original event dates in the history.
	no_microgrids_df['Date'] = no_microgrids_df['Start'].dt.strftime('%Y-%m-%d')
	no_microgrids_df['Meter Count'] = no_microgrids_df['Meters Affected'].str.split().str.len()
	if not unmatched.empty:
		no_microgrids_df['Meter Count'] -= no_microgrids_df['Unmatched Meters'].str.split().str.len()
	no_microgrids_df['Customer Outage Minutes'] = no_microgrids_df['Meter Count'] * no_microgrids_df['Replay Duration_min']
	# Combine the two scenarios by event.
	table_df = no_microgrids_df.join(microgrid_meters)
	table_df['Meters Affected'] = table_df['Meters Affected'].replace('', 'None')
	table_df['Average Microgrid Duration_min'] = table_df['Average Microgrid Duration_min'].fillna(0)
	table_df['Microgrid Meters Affected'] = table_df['Microgrid Meters Affected'].fillna('None')
	table_df['Microgrid Meter Count'] = table_df['Microgrid Meter Count'].fillna(0)
	table_df['Microgrid Customer Outage Minutes'] = table_df['Microgrid Customer Outage Minutes'].fillna(0)
	table_df['Duration_min'] = table_df['Duration_min'].round(2)
	table_df['Replay Duration_min'] = table_df['Replay Duration_min'].round(2)
	table_df['Average Microgrid Duration_min'] = table_df['Average Microgrid Duration_min'].round(2)
	table_df['Customer Outage Minutes'] = table_df['Customer Outage Minutes'].round(2)
	table_df['Microgrid Customer Outage Minutes'] = table_df['Microgrid Customer Outage Minutes'].round(2)
	table_df = table_df.reindex(columns=[
		'ComponentAff',
		'Start',
		'Finish',
		'Duration_min',
		*(['Replay Duration_min'] if mismatch else []),
		'Meters Affected',
		*(['Unmatched Meters'] if not unmatched.empty else []),
		'Average Microgrid Duration_min',
		'Microgrid Meters Affected',
		'Date',
		'Meter Count',
		'Microgrid Meter Count',
		'Customer Outage Minutes',
		'Microgrid Customer Outage Minutes'])
	table_html = '<h1>Full Outage History and Microgrid Adjustments</h1>' + table_df.to_html()
	# Use the actual residual start month for each meter, including shifts across years.
	monthly = pd.DataFrame({
		'Customer Outage Minutes': _monthly_minutes(atomic_outages),
		'Microgrid Customer Outage Minutes': _monthly_minutes(microgrids_df)})
	months = monthly.index.union(no_microgrids_df['Date'].str[:7].unique()).sort_values()
	monthly = monthly.reindex(months).fillna(0).round(2)
	fig = go.Figure(data=[
		go.Bar(name=name, x=monthly.index.tolist(), y=monthly[name].tolist()) for name in monthly.columns])
	fig.update_layout(
		title = 'Outage Timeline, Original and Microgrid',
		legend = legend_spec,
		font = dict(
			family="sans-serif",
			color="black"))
	style_chart(fig)
	outage_timeline_html = fig.to_html(full_html=False, include_plotlyjs=False, default_height='600px')
	# A single standalone document keeps all three figures usable offline.
	with open(out_html, 'w', encoding='utf-8') as report:
		report.write("""<!doctype html>
<html><head><meta charset="utf-8"><title>Historical outage replay</title>
<style>body {font-family: sans-serif} table {border-collapse: collapse} th, td {padding: .4em}</style>
</head><body>
<p>Noncritical loads are shed. Meters outside an island stay interrupted, as do critical loads affected by a fault inside their island.
For external faults, critical loads receive REopt survival hours from the recorded start month, day and hour.
Coverage begins at the recorded minute and second. Nonleap or unspecified load years use February 28 for February 29.
Leap load years include February 29 and end on December 30.</p>
<p>The history retains each fault record. Where records overlap, use the charts for totals.
The charts count overlapping intervals for the same meter once.
External faults affecting critical meters on the same island share the first fault's backup window
if they overlap or one starts when another ends. Any positive gap starts a new window.
Customer interruption counts still treat adjacent fault records separately.
If an internal fault clears just as external backup expires, the interruption continues.
The reliability indices use elapsed time from the timestamps. Sustained interruptions exceed 200 seconds.
Customer-minute totals retain fractional durations that agree with the timestamps to within one second.
SAIDI and CAIDI use minutes. SAIFI and MAIFI use interruptions per customer.
These four indices and the timeline count each interruption in its start month and year. The timeline includes momentary interruptions.
ASAI measures availability over each calendar year. It counts only the portion of each sustained interruption that falls in that year,
using the start timestamp's time zone. Rates per customer use the circuit's load definitions, including disabled loads.</p>
""")
		if mismatch:
			report.write('<p>Some supplied durations differ from the timestamps by at least one second. '
				'Both scenarios use elapsed time for those records. Compare Duration_min and Replay Duration_min below.</p>')
		if not unmatched.empty:
			report.write(f'<p>Unmatched meters are listed in the history (affected records: {unmatched["Event"].nunique()}). '
				'Both scenarios exclude these meters from counts, outage minutes and reliability indices. '
				'Check the meter IDs before relying on the comparison.</p>')
		if unknown:
			report.write(f'<p>The replay found an unknown or blank ComponentAff in {unknown} fault '
				f'{"record" if unknown == 1 else "records"} affecting critical microgrid loads. '
				'These interruptions receive no backup credit. Check the circuit names.</p>')
		if unmodeled:
			report.write(f'<p>REopt has no December 31 start hours for {escape(", ".join(sorted(unmodeled)))}. '
				'Interruptions starting that day remain unchanged in the replay.</p>')
		if legacy:
			report.write(f'<p>Legacy average survival used for {escape(", ".join(sorted(legacy)))} because hourly profiles were unavailable.</p>')
		report.write('\n'.join([caidi_groupings_html, years_grouping_html, outage_timeline_html, table_html, '</body></html>']))


def _customer_outage_cost(csv_path):
	rows = [x.split(',') for x in open(csv_path).readlines()]
	header = rows[0]
	values = rows[1:]
	# print(header, values)
	for in_row in values:
		payload = in_row[1:5]
		print(in_row[0], payload)
		out = customerCost1(*payload)
		print(out)


def _utility_outage_cost_TEST():
	# utilityOutageTable(average_lost_kwh, profit_on_energy_sales, restoration_cost, hardware_cost, outageDuration, output_dir)
	utilcost = utilityOutageTable([1000,1000,1000], 0.02, 5000, 9000, 5, None) #None = tempfile output.
	print(utilcost)


def __test_getting_affloads(affected_obj='692675', test_file='lehigh_base_phased.dss'):
	''' Test getting loads affected by an outage on a TREE. '''
	tree = dssConvert.dssToTree(test_file)
	sub_obs = opendss.get_subtree_obs(affected_obj, tree)
	print('SUB_OBS', len(sub_obs), sub_obs)
	sub_loads = [x['object'][5:] for x in sub_obs if x.get('object','').startswith('load.')]
	print('SUBLOAD_NAMES', len(sub_loads), sub_loads)


def _write_csv(filename, fields, rows):
	''' Helper function to write a CSV. '''
	with open(filename, 'w') as csvfile:
		csvwriter = csv.writer(csvfile)
		csvwriter.writerow(fields)
		csvwriter.writerows(rows)


def _random_outage(tree):
	''' Generate single random outage on a tree, return affected loads. '''
	all_line_names = [x.get('object')[5:] for x in tree if x.get('object','').startswith('line.')]
	all_transformer_names = [x.get('object')[12:] for x in tree if x.get('object', '').startswith('transformer.')]
	all_line_names.extend(all_transformer_names)
	# for lehigh: all_line_names = ['670671','645646','692675','684611','684652','671692','632633','671684','632645','632670','650632','671680']
	out_line = random.choice(all_line_names)
	duration = exponential(scale=100)
	start_date = f'{randint(2015, 2021)}-{randint(1,12)}-{randint(1,28)} {randint(0,23)}:{randint(0,59)}:{randint(0,59)}'
	start_date_dt = dt.strptime(start_date, '%Y-%m-%d %H:%M:%S')
	end_date_dt = start_date_dt + td(minutes=duration)
	end_date = dt.strftime(end_date_dt, '%Y-%-m-%-d %-H:%M:%S') # yuck! stftime and strptime have different format string syntaxes
	obs_affected = opendss.get_subtree_obs(out_line, tree)
	loads_affected = [x['object'][5:] for x in obs_affected if x.get('object','').startswith('load.')]
	return [out_line, start_date, end_date, duration, ' '.join(loads_affected)]


def _many_random_outages(count, out_filename, in_dss):
	''' Create <count> outages for the Lehigh circuit. '''
	tree = dssConvert.dssToTree(in_dss)
	rows = []
	for x in range(count):
		rows.append(_random_outage(tree))
	OUTAGE_CSV_COLS = ['ComponentAff', 'Start', 'Finish', 'Duration_min', 'Meters Affected']
	_write_csv(out_filename, OUTAGE_CSV_COLS, rows)


def _tests():
	from tests.smoke_projects import check_resilience
	return check_resilience()


if __name__ == '__main__':
	_tests()