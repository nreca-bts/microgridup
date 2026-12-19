"""Store each Plotly runtime once inside a portable project directory."""
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


def _publish(path, content):
	# Parallel island renderers can all encounter a new runtime at once.
	with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
		staged = Path(temp.name)
		try:
			temp.write(content)
			temp.close()
			staged.chmod(0o644)
			staged.replace(path)
		finally:
			staged.unlink(missing_ok=True)


def _asset(root, runtime):
	name = 'plotly-' + sha256(runtime).hexdigest()[:20] + '.min.js'
	path = root / name
	if not path.is_file() or path.read_bytes() != runtime:
		_publish(path, runtime)
	return path


@lru_cache(maxsize=1)
def _installed_runtime():
	from plotly.offline import get_plotlyjs
	return get_plotlyjs().encode('utf-8')


def project_plotlyjs(page):
	"""Return a relative script URL, keeping standalone exports self-contained."""
	root = Path.cwd()
	parent = Path(page).absolute().parent
	if not (root / 'allInputData.json').is_file() or (parent != root and parent.parent != root):
		return True
	asset = _asset(root, _installed_runtime())
	return Path(os.path.relpath(asset, parent)).as_posix()


# Match only Plotly's generated library element. Leave every figure, caption,
# annotation, script option and user-supplied string in the HTML untouched.
_PREFIX = b'<script type="text/javascript">'
_FOOTER = b'</script>'
_LIBRARY = re.compile(re.escape(_PREFIX) + rb'(?=/\*\*\r?\n\* plotly\.js v[0-9]+\.)')


def compact(project):
	"""Factor identical inline libraries out of the bundled legacy HTML reports."""
	root = Path(project)
	for page in sorted(root.glob('**/*.html')):
		if page.is_symlink() or len(page.relative_to(root).parts) > 2:
			continue
		html = page.read_bytes()
		scripts = set()
		offset = 0
		output = []
		for start in _LIBRARY.finditer(html):
			end = html.find(_FOOTER, start.end())
			if end < 0:
				raise ValueError(f'Incomplete Plotly script in {page.name}')
			script = _asset(root, html[start.end():end])
			url = Path(os.path.relpath(script, page.parent)).as_posix()
			output.append(html[offset:start.start()])
			if url not in scripts:
				output.append(f'<script charset="utf-8" src="{url}"></script>'.encode('ascii'))
				scripts.add(url)
			offset = end + len(_FOOTER)
		if output:
			output.append(html[offset:])
			_publish(page, b''.join(output))


if __name__ == '__main__':
	import argparse
	parser = argparse.ArgumentParser(description='Share embedded Plotly libraries within each project. Updates HTML in place.')
	parser.add_argument('projects', nargs='+', type=Path)
	for project in parser.parse_args().projects:
		if not (project / 'allInputData.json').is_file():
			parser.error(f'Expected a project directory at {project}')
		compact(project)
