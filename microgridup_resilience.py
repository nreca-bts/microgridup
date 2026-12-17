import random, json, os, csv
from calendar import isleap
from html import escape
from math import isfinite
from pathlib import Path
from random import randint
from datetime import datetime as dt
from datetime import timedelta as td
import networkx as nx
import pandas as pd
from numpy.random import exponential
import plotly.graph_objects as go
import microgridup
import microgridup_validation as validation
from omf.solvers import opendss
from omf.solvers.opendss import dssConvert
from omf.models.microgridControl import customerCost1, utilityOutageTable


def _internal_components(tree, microgrids):
	"""Trace the same physical islands as validation, regardless of branch orientation."""
	omd = dssConvert.evilDssTreeToGldTree(tree)
	graph, edges = validation._circuit_graph(omd)
	edges = {str(name).strip().casefold(): edge for name, edge in edges.items()}
	switches = {name: str(validation._microgrid_switch(mg)).strip().casefold() for name, mg in microgrids.items()}
	islands = graph.to_undirected()
	islands.remove_edges_from(edges[switch] for switch in switches.values())
	components = {}
	for name, mg in microgrids.items():
		root = str(mg.get('gen_bus') or edges[switches[name]][1]).strip().casefold()
		buses = nx.node_connected_component(islands, root)
		components[name] = {key for key, (source, target) in edges.items()
			if key not in switches.values() and source in buses and target in buses}
	return components


def _critical_survival_profile(name):
	"""Return REopt hours of critical service for each start hour and flag legacy averages."""
	def valid(hours):
		return type(hours) in (int, float) and isfinite(hours) and hours >= 0

	folder = Path(f'reopt_{name}')
	path = folder / 'resultsResilience.json'
	if path.is_file():
		results = json.loads(path.read_text())
		if not isinstance(results, dict):
			raise ValueError(f'{path} must contain a JSON object with REopt resilience results.')
		if 'resilience_by_time_step' in results:
			values = results['resilience_by_time_step']
			if not isinstance(values, list) or len(values) != 8760 or not all(map(valid, values)):
				raise ValueError(f'{path} must contain 8760 finite, nonnegative hours in resilience_by_time_step.')
			return values, False
	# Older saved projects may only have the annual mean.
	average = json.loads((folder / 'allOutputData.json').read_text()).get('avgOutage1')
	if not valid(average):
		raise ValueError(f'Microgrid {name} has neither hourly survival data nor a valid avgOutage1.')
	return [average] * 8760, True


def _start_hour(timestamp):
	"""Return the zero-based local hour in a nonleap year, mapping February 29 to February 28."""
	day = 28 if (timestamp.month, timestamp.day) == (2, 29) else timestamp.day
	days = (dt(2001, timestamp.month, day) - dt(2001, 1, 1)).days
	return days * 24 + timestamp.hour


def _sustained_minutes(events):
	"""Use OMF's 200-second threshold on one interruption per meter, before rounding."""
	seconds = (events['Finish'] - events['Start']).dt.total_seconds()
	return seconds[seconds > 200] / 60


def _caidi(minutes):
	"""Mean sustained interruption duration, avoiding a ratio of rounded indices."""
	return round(minutes.mean(), 3) if len(minutes) else 0


def _annual_stats(events, year, load_count):
	"""Compute indices from per-meter interruptions in their start year."""
	rows = events[events['Start'].dt.year == year]
	minutes = _sustained_minutes(rows)
	saidi = minutes.sum() / load_count
	saifi = len(minutes) / load_count
	asai = 1 - saidi / ((366 if isleap(year) else 365) * 1440)
	maifi = (len(rows) - len(minutes)) / load_count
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
	no_microgrids_df = validation._read_outages_csv(in_csv)
	no_microgrids_df['Meters Affected'] = no_microgrids_df['Meters Affected'].map(validation._unique_outage_meters)
	for column in ('Start', 'Finish'):
		no_microgrids_df[column] = pd.to_datetime(no_microgrids_df[column])
	# Keep meterless events in the raw history, but exclude them from the per-meter replay.
	outages = no_microgrids_df[no_microgrids_df['Meters Affected'] != ''].copy()
	outages['Meters Affected'] = outages['Meters Affected'].str.split()
	atomic_outages = outages.explode('Meters Affected')
	# OpenDSS identifiers are case insensitive. Preserve the supplied spelling in the report.
	by_meter = {str(meter).strip().casefold(): name for name, mg in data['MICROGRIDS'].items() for meter in mg['loads']}
	critical = {str(meter).strip().casefold() for meter in data['CRITICAL_LOADS']}
	meters = atomic_outages['Meters Affected'].str.casefold()
	atomic_outages['Microgrid'] = meters.map(by_meter)
	atomic_outages['Criticality'] = meters.isin(critical)
	# Group meters by criticality and island membership.
	noncritical_without_mg = atomic_outages[(atomic_outages['Criticality'] == False) & (pd.isna(atomic_outages['Microgrid']))]
	noncritical_mg = atomic_outages[(atomic_outages['Criticality'] == False) & (~pd.isna(atomic_outages['Microgrid']))]
	critical_without_mg = atomic_outages[(atomic_outages['Criticality'] == True) & (pd.isna(atomic_outages['Microgrid']))]
	critical_mg = atomic_outages[(atomic_outages['Criticality'] == True) & (~pd.isna(atomic_outages['Microgrid']))]
	# The control simulation sheds noncritical loads. REopt's survival profile only covers critical loads.
	profiles = {}
	legacy = []
	tree = dssConvert.dssToTree(in_dss)
	internal = _internal_components(tree, data['MICROGRIDS'])

	def adjust_outage_duration(series):
		# - Don't mutate the passed object
		series = series.copy()
		mg = series['Microgrid']
		if series['ComponentAff'].casefold() in internal[mg]:
			return series
		if mg not in profiles:
			profiles[mg], used_average = _critical_survival_profile(mg)
			if used_average:
				legacy.append(mg)
		# Coverage starts at the actual fault timestamp, using REopt's containing-hour estimate.
		hours = profiles[mg][_start_hour(series['Start'])]
		if hours == 0:
			return series
		start = series['Start'] + pd.Timedelta(hours=hours)
		if start >= series['Finish']:
			series['ComponentAff'] = None
		else:
			series['Start'] = start
			series['Duration_min'] = (series['Finish'] - start).total_seconds() / 60
		return series

	critical_mg = critical_mg.apply(adjust_outage_duration, axis=1)
	# Remove interruptions that were fully mitigated.
	critical_mg = critical_mg[~pd.isna(critical_mg['ComponentAff'])]
	# A load may also have edit commands. Count its definition only once.
	load_count = len({x['object'] for x in tree if x.get('!CMD') == 'new' and x.get('object', '').startswith('load.')})
	categories = {
		'noncritical_without_mg': noncritical_without_mg,
		'noncritical_mg': noncritical_mg,
		'critical_mg': critical_mg,
		'critical_without_mg': critical_without_mg}
	df = pd.DataFrame({'CAIDI': {name: _caidi(_sustained_minutes(events)) for name, events in categories.items()}})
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
	caidi_groupings_html = fig.to_html(full_html=False, default_height='300px')
	# - Generate resilience statistics for SAIDI, SAIFI, CAIDI, ASAI, and MAIFI. Compare stats by year and by no microgrids vs. microgrids
	microgrids_df = pd.concat([noncritical_without_mg, noncritical_mg, critical_mg, critical_without_mg])
	# - Compare every year that has an outage in the file. The microgrid adjustment moves an outage's start later, which can move it into the next
	#   year
	years = sorted(set(no_microgrids_df['Start'].dt.year) | set(microgrids_df['Start'].dt.year))
	df = pd.DataFrame(
		[_annual_stats(events, year, load_count) for year in years for events in (atomic_outages, microgrids_df)],
		columns=['SAIDI', 'SAIFI', 'CAIDI', 'ASAI', 'MAIFI'],
		index=[f'stats_{kind}_{year}' for year in years for kind in ('raw', 'new')])
	fig = go.Figure(data=[
		go.Bar(name=f'{name} ({year})', x=df.columns.to_series(), y=df.loc[f'stats_{kind}_{year}'], marker_color=color,
			hovertemplate=['%{x} %{y:.8f}' if column == 'ASAI' else '%{x} %{y:.3f}' for column in df.columns],
			hoverlabel_namelength=-1)
		for year in years
		for kind, name, color in (('raw', 'Without Microgrid', '#fa9563'), ('new', 'Microgrid', '#48cb11'))])
	fig.update_layout(
		title = 'Original and Adjusted Resilience Metrics by Year',
		legend = legend_spec,
		font = dict(
			family="sans-serif",
			color="black"))
	years_grouping_html = fig.to_html(full_html=False, include_plotlyjs=False, default_height='300px')
	# - Generate outage table
	# Use the same residual events as the annual statistics, including unprotected meters.
	microgrid_meters = microgrids_df.groupby(level=0).agg(**{
		'Average Microgrid Duration_min': ('Duration_min', 'mean'),
		'Microgrid Meters Affected': ('Meters Affected', ' '.join),
		'Microgrid Meter Count': ('Meters Affected', 'size'),
		'Microgrid Customer Outage Minutes': ('Duration_min', 'sum')})
	# Retain the original event dates in the history.
	no_microgrids_df['Date'] = no_microgrids_df['Start'].dt.strftime('%Y-%m-%d')
	no_microgrids_df['Meter Count'] = no_microgrids_df['Meters Affected'].str.split().str.len()
	no_microgrids_df['Customer Outage Minutes'] = no_microgrids_df['Meter Count'] * no_microgrids_df['Duration_min']
	# Combine the two scenarios by event.
	table_df = no_microgrids_df.join(microgrid_meters)
	table_df['Meters Affected'] = table_df['Meters Affected'].replace('', 'None')
	table_df['Average Microgrid Duration_min'] = table_df['Average Microgrid Duration_min'].fillna(0)
	table_df['Microgrid Meters Affected'] = table_df['Microgrid Meters Affected'].fillna('None')
	table_df['Microgrid Meter Count'] = table_df['Microgrid Meter Count'].fillna(0)
	table_df['Microgrid Customer Outage Minutes'] = table_df['Microgrid Customer Outage Minutes'].fillna(0)
	table_df['Duration_min'] = table_df['Duration_min'].round(2)
	table_df['Average Microgrid Duration_min'] = table_df['Average Microgrid Duration_min'].round(2)
	table_df['Customer Outage Minutes'] = table_df['Customer Outage Minutes'].round(2)
	table_df['Microgrid Customer Outage Minutes'] = table_df['Microgrid Customer Outage Minutes'].round(2)
	table_df = table_df.reindex(columns=[
		'ComponentAff',
		'Start',
		'Finish',
		'Duration_min',
		'Meters Affected',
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
	outage_timeline_html = fig.to_html(full_html=False, include_plotlyjs=False, default_height='600px')
	# A single standalone document keeps all three figures usable offline.
	with open(out_html, 'w', encoding='utf-8') as report:
		report.write("""<!doctype html>
<html><head><meta charset="utf-8"><title>Historical outage replay</title>
<style>body {font-family: sans-serif} table {border-collapse: collapse} th, td {padding: .4em}</style>
</head><body>
<p>Noncritical loads are shed. Meters outside an island stay interrupted, as do critical loads affected by a fault inside their island.
For external faults, critical loads receive REopt survival hours from the recorded start month, day and hour.
February 29 uses February 28. Coverage begins at the recorded minute and second.</p>
<p>Each meter counts once per event. Sustained interruptions exceed 200 seconds.
SAIDI and CAIDI use minutes, SAIFI and MAIFI use interruptions per customer, and ASAI is the fraction of time service was available.
The timeline includes momentary interruptions. Each interruption counts in its start month and year.</p>
""")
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
	# - Test outage generation
	#_many_random_outages(100, './testfiles/lehigh_random_outages999.csv', './testfiles/lehigh_base_phased.dss')
	# - Test model run
	test_model = 'lehigh1mg'
	absolute_model_directory = f'{microgridup.PROJ_DIR}/{test_model}'
	# HACK: work in directory because we're very picky about the current dir.
	curr_dir = os.getcwd()
	if curr_dir != absolute_model_directory:
		os.chdir(absolute_model_directory)
	with open('allInputData.json') as file:
		data = json.load(file)
	main('outages.csv', data, 'circuit.dss', 'zoutput.html')
	assert os.path.isfile('zoutput.html')
	#os.system('open zoutput.html')
	os.chdir(curr_dir)
	#_utility_outage_cost_TEST()
	#_customer_outage_cost(f'{omf.omfDir}/static/testFiles/customerInfo.csv')


if __name__ == '__main__':
	_tests()