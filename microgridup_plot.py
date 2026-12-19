"""Shared presentation for the standalone Plotly reports."""


# Tie equipment to a color even when a zero-cost item is omitted from a stack.
_SOLAR, _WIND, _FOSSIL, _BATTERY = '#b16d1e', '#7855a0', '#b34248', '#178585'
_COST_COLORS = {
	'Solar PV': _SOLAR, 'Wind': _WIND, 'Genset': _FOSSIL,
	'Battery Energy': _BATTERY, 'Battery Power': '#3266a1',
	'Microgrid Design': '#237344', 'Microgrid Controls': '#a8487e',
	'Distribution Upgrades': '#606e82', 'Other project costs': '#997428',
	'Other capital costs and rounding': '#8b9592',
}
_CAPACITY_COLORS = {
	'New Solar': _SOLAR, 'New Wind': _WIND, 'New Fossil': _FOSSIL, 'New Storage (kWh)': _BATTERY,
	'Existing Solar': '#d8aa6c', 'Existing Wind': '#b39fca',
	'Existing Fossil': '#d29195', 'Existing Storage (kWh)': '#77b4b4',
}


def equipment_colors(fig):
	"""Use the same equipment hues in the overview and OMF dispatch stacks."""
	for trace in fig.data:
		if trace.type == 'bar':
			color = _COST_COLORS.get(trace.name) or _CAPACITY_COLORS.get(trace.name)
			if color:
				trace.marker.color = color
		elif trace.type == 'scatter' and trace.stackgroup:
			# OMF identifies each source or destination by its line color. Set
			# the fill explicitly since Plotly ignores lines in mode='none'.
			color = {'yellow': _SOLAR, 'purple': _WIND, 'brown': _FOSSIL,
				'gray': _BATTERY, 'blue': '#3266a1', 'red': '#a8487e'}.get(trace.line.color)
			if color and not trace.fillcolor:
				trace.fillcolor = color


def style_chart(fig):
	"""Keep trace colors, axis units, limits and subplot geometry set by each report."""
	fig.update_layout(
		template='plotly_white',
		colorway=['#237344', '#3266a1', '#b16d1e', '#7855a0', '#178585',
		          '#b34248', '#606e82', '#997428', '#397595', '#a8487e'],
		font=dict(family='Arial, sans-serif', size=13, color='#222a25'),
		title=dict(x=0.02, xanchor='left', font_size=17),
		margin=dict(l=52, r=32, t=100 if fig.layout.annotations or '<br>' in (fig.layout.title.text or '') else 62, b=48),
		hoverlabel=dict(namelength=-1, font_family='Arial, sans-serif'),
		legend=dict(font_size=12),
	)
	fig.update_xaxes(automargin=True, gridcolor='#ebeeec', zerolinecolor='#b6bfba')
	fig.update_yaxes(automargin=True, gridcolor='#e2e7e4', zerolinecolor='#a8b4ad')

	# Keep financial and capacity tooltips readable even on narrow plots. Use
	# the report's units and four-place rating precision, without padding zeros.
	axis = fig.layout.yaxis
	if axis.tickprefix == '$':
		value = '%{y:$,.2f}'
	elif axis.ticksuffix in (' kW', ' kWh'):
		value = '%{y:,.4~f}' + axis.ticksuffix
	else:
		return
	for trace in fig.select_traces(selector=dict(type='bar')):
		if trace.hovertemplate is None:
			label = '%{fullData.name}'
			if trace.name in ('Existing Storage (kWh)', 'New Storage (kWh)'):
				label = trace.name.removesuffix(' (kWh)')
			trace.hovertemplate = '%{x}<br>' + label + ' · ' + value + '<extra></extra>'
