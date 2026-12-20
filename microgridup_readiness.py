"""Check bundled resources in the serving worker without touching the projects volume."""
from functools import cache
from hashlib import sha256


class NotReady(Exception):
	"""A fixed diagnostic safe to return from the health endpoint."""


def _read(app, path):
	# The health request has already passed authentication. Dispatch only
	# fixed local GETs, without forwarding credentials or looping over HTTP.
	# In particular, Home can recover interrupted project writes.
	try:
		with app.test_request_context(path):
			with app.make_response(app.dispatch_request()) as response:
				if response.status_code == 200:
					return b''.join(response.response)
	except Exception as error:
		raise NotReady(path) from error
	raise NotReady(path)


@cache
def check_image(app):
	"""Run once per worker. A failed check must be retried on the next probe."""
	editor = _read(app, '/new')
	if any(marker not in editor for marker in (b'id="submitEverything"', b'id="load-test-files"', b'id="wizard"')):
		raise NotReady('/new')
	# A 200 alone misses stale modules. Compare the served bytes with the
	# versioned URLs that New Project actually advertised to the browser.
	for module in ('projectForm', 'projectInputs', 'projectCircuit', 'circuitBuilder/circuitBuilder', 'runInputs'):
		path = f'/static/js/components/{module}.js'
		source = _read(app, path)
		version = sha256(source).hexdigest()[:16]
		if not source or f'{path}?v={version}'.encode() not in editor:
			raise NotReady(path)
	loads = _read(app, '/test-files/lehigh_load.csv')
	if not loads.startswith(b'hour,') or len(loads.splitlines()) != 8761:
		raise NotReady('/test-files/lehigh_load.csv')
	if b'circuit.lehigh' not in _read(app, '/test-files/lehigh_base_phased.dss').lower():
		raise NotReady('/test-files/lehigh_base_phased.dss')
	if b'<h2' not in _read(app, '/doc'):
		raise NotReady('/doc')
