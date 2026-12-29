"""Regression checks for report links and island labels, independent of a solve."""
from collections import defaultdict
import csv
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import microgridup as mgu


class CurrentReportTests(unittest.TestCase):
	def test_chart_axes_preserve_island_ids_and_portfolio_labels(self):
		names = ['2020-01', '2020-02', '2020-04', '2022-01', 'Summary']
		stats = defaultdict(lambda: [1, 2, 3, 4, 10], {'Microgrid Name': names})
		with patch.object(mgu, '_capital_breakdown', side_effect=lambda name, cap: {'Solar PV': cap, 'Battery Energy': 1}), \
				patch.object(mgu.go.Figure, 'to_html', autospec=True, return_value='') as render:
			mgu.summary_charts(stats)
		self.assertEqual(render.call_count, 5)
		figures = {call.args[0].layout.title.text: call.args[0] for call in render.call_args_list}
		mix = figures['Generation by Technology']
		self.assertEqual(mix.layout.yaxis.ticksuffix, ' kW')
		self.assertFalse(any('Storage' in bar.name for bar in mix.data))
		storage = figures['Battery Energy Capacity']
		self.assertEqual(storage.layout.yaxis.ticksuffix, ' kWh')
		self.assertEqual([bar.name for bar in storage.data], ['Existing Storage (kWh)', 'New Storage (kWh)'])
		self.assertEqual(list(storage.data[1].y), stats['New Battery Energy Storage (kWh)'])
		# Preserve tiny additions and distinguish battery energy from generation.
		self.assertIn('%{y:,.4~f} kWh', storage.data[1].hovertemplate)
		self.assertIn('%{y:,.4~f} kW<extra></extra>', mix.data[1].hovertemplate)
		self.assertIn('%{y:$,.2f}', figures['Financial Summary'].data[0].hovertemplate)
		# Colors must agree even when some kinds of equipment are absent.
		capital = figures['Capital Costs Before Tax Incentives']
		self.assertTrue(capital.data[0].marker.color)
		self.assertEqual(capital.data[0].marker.color, mix.data[1].marker.color)
		self.assertEqual(capital.data[1].marker.color, storage.data[1].marker.color)
		self.assertNotEqual(mix.data[0].marker.color, mix.data[1].marker.color)
		self.assertEqual(mix.layout.yaxis.exponentformat, 'none')
		for call in render.call_args_list:
			figure = call.args[0]
			self.assertEqual(figure.layout.xaxis.type, 'category')
			self.assertEqual(list(figure.data[0].x[:-1]), names[:-1])
			self.assertIn(figure.data[0].x[-1], ('Summary', 'Portfolio Total'))

	def test_summary_island_does_not_shift_costs_to_the_next_project(self):
		stats = {'Microgrid Name': ['Summary', 'west', 'Summary'], 'CapEx ($)': [10, 20, 30]}
		with patch.object(mgu, '_capital_breakdown', side_effect=lambda name, cap: {'PV': cap}) as breakdown, \
				patch.object(mgu.go.Figure, 'to_html', autospec=True, return_value='') as render:
			mgu._build_cost_breakdown_chart(stats, {}, '400px')
		self.assertEqual([call.args for call in breakdown.call_args_list], [('Summary', 10), ('west', 20)])
		self.assertEqual(list(render.call_args.args[0].data[0].y), [10, 20, 30])

	def test_navigation_distinguishes_island_names_from_page_titles(self):
		template = Path(__file__).resolve().parents[1] / 'templates' / 'template_output.html'
		folders = {name: f'reopt_{name}' for name in ('Control', 'Overview', "St Anne's")}
		html = mgu.j2.Template(template.read_text()).render(mg_names_and_reopt_folders=folders)
		targets = re.findall(r'<section[^>]*data-content="([^"]+)"', html)
		self.assertEqual(len(targets), len(set(targets)))
		for target in targets:
			self.assertNotIn("'", target)
			self.assertIn(f'<button data-content="{target}"', html)

	def test_overview_is_the_only_initial_report_request(self):
		template = Path(__file__).resolve().parents[1] / 'templates' / 'template_output.html'
		folders = {name: f'reopt_{name}' for name in ('west', 'east wing', 'mgCentral', 'mgEconomic')}
		html = mgu.j2.Template(template.read_text()).render(mg_names_and_reopt_folders=folders,
			resilience_show=True, timeseries_control_csv_plot_html_show=True, timeseries_gen_csv_plot_html_show=True)
		self.assertEqual(re.findall(r'<iframe[^>]*\ssrc="([^"]+)"', html), ['overview.html'])
		deferred = re.findall(r'<iframe[^>]*\sdata-src="([^"]+)"', html)
		self.assertCountEqual(deferred, [
			'circuit_map/geoJson_offline.html', 'output_resilience.html', 'timeseries_gen.csv.plot.html',
			'timeseries_load.csv.plot.html', 'timeseries_source.csv.plot.html', 'timeseries_control.csv.plot.html',
			'hosting_capacity/traditionalGraphData.html', 'hosting_capacity/traditionalGraphTable.html',
			'output_control.html', 'view_inputs.html', 'reopt_west/cleanMicrogridDesign.html',
			'reopt_east%20wing/cleanMicrogridDesign.html', 'reopt_mgCentral/cleanMicrogridDesign.html',
			'reopt_mgEconomic/cleanMicrogridDesign.html'])

	def test_map_uses_dss_case_and_distinguishes_island_zero(self):
		islands = mgu.get_immutable_dict({'0': {'loads': ['Clinic']}})
		elements = [{'!CMD': 'new', 'object': 'load.Clinic'}, {'!CMD': 'new', 'object': 'load.other'}]
		with patch.object(mgu.microgridup_control, 'get_all_mg_elements', return_value={'0': {'clinic'}}), \
				patch.object(mgu, 'get_all_colorable_elements', return_value=elements):
			colors = mgu.colorby_mgs('circuit.omd', islands, ('CLINIC',))
		rows = list(csv.DictReader(colors['coloringFiles']['microgridColoring.csv']['csv'].splitlines()))
		self.assertEqual([row['bus'].lower() for row in rows], ['clinic', 'other'])
		self.assertEqual(rows[0]['crit_color'], '1')
		self.assertNotEqual(rows[0]['mg_color'], rows[1]['mg_color'])

	def test_map_preserves_named_critical_meters(self):
		loads = ['straße', 'east.wing', 'clinic,west']
		islands = mgu.get_immutable_dict({'west': {'loads': loads}})
		elements = [{'!CMD': 'new', 'object': 'load.' + name} for name in loads + ['off.site']]
		with patch.object(mgu.microgridup_control, 'get_all_mg_elements', return_value={'west': loads}), \
				patch.object(mgu, 'get_all_colorable_elements', return_value=elements):
			colors = mgu.colorby_mgs('circuit.omd', islands, ('STRASSE', 'east.wing', 'clinic,west'))
		rows = list(csv.reader(colors['coloringFiles']['microgridColoring.csv']['csv'].splitlines()))
		self.assertCountEqual(rows[1:], [[name, 'west', '1'] for name in loads] + [['off.site', '0', '0']])

	def test_outside_meter_names_survive_class_filter_and_repeated_edits(self):
		tree = [{'!CMD': 'new', 'object': name} for name in ('line.a', 'load.pipeline', 'load.other', 'loadshape.daily')]
		tree.append({'!CMD': 'edit', 'object': 'load.other', 'kw': '20'})
		with patch.object(mgu.dssConvert, 'omdToTree', return_value=tree), \
				patch.object(mgu.microgridup_control, 'get_all_mg_elements', return_value={}):
			colors = mgu.colorby_mgs('circuit.omd', mgu.get_immutable_dict({}), ())
		rows = csv.DictReader(colors['coloringFiles']['microgridColoring.csv']['csv'].splitlines())
		self.assertCountEqual([row['bus'] for row in rows], ['pipeline', 'other'])

	def test_files_exclude_stale_outputs_and_keep_reused_results(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.addCleanup(os.chdir, Path.cwd())
		os.chdir(tmp.name)
		kept = {'reopt_001/results.json', 'mg_add_cost_001.csv', 'ultimate_rep_circuit_plus_mgAll.dss.csv',
			'circuit_plus_mgAll.dss', 'output_control.html', 'loads_original.csv', 'production_factor_series.csv'}
		outdated = {'reopt_gone/results.json', 'reopt_mgCentral/results.json', 'reopt_mgEconomic/results.json',
			'ultimate_rep_circuit_plus_001.dss.csv', 'circuit_plus_gone.dss', 'mg_add_cost_gone.csv', '0running.txt'}
		optional = {'output_resilience.html', 'outage_resilience/allOutputData.json', 'microgridUP_resilience_warnings.csv',
			'microgridUP_resilience_workflow.csv', 'outages.csv', 'additional_loadshape.csv',
			'001_gen_load_storage.plot.html', 'circuit_control.dss', 'timezcontrol_load.csv'}
		for filename in kept | outdated | optional:
			Path(filename).parent.mkdir(exist_ok=True)
			Path(filename).touch()
		data = dict(MICROGRIDS={'001': {}}, OUTAGE_CSV=None, ADDITIONAL_LOADSHAPE_CSV=None)
		folders = {'001': 'reopt_001'}
		listed = {str(Path(p)) for p in mgu._report_files(data, folders, False)}
		self.assertEqual(listed, kept)
		data.update(OUTAGE_CSV='outages.csv', ADDITIONAL_LOADSHAPE_CSV='additional_loadshape.csv')
		folders['mgEconomic'] = 'reopt_mgEconomic'
		listed = {str(Path(p)) for p in mgu._report_files(data, folders, True)}
		self.assertEqual(listed, kept | optional | {'reopt_mgEconomic/results.json'})
		self.assertTrue(Path('reopt_gone/results.json').exists())
