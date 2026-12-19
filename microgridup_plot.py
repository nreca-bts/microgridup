"""Shared presentation for the standalone Plotly reports."""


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
