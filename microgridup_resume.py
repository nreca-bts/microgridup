"""Checkpoints for completed island solves in a single, explicitly retried study."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import tempfile


_retry = ContextVar('microgridup_retry', default=None)


@contextmanager
def stage(directory, limits=None):
	"""Scope the previous attempt to this launch, even if validation fails before REopt."""
	token = _retry.set((Path(directory).resolve(), limits or {}))
	try:
		yield
	finally:
		_retry.reset(token)


def retrying():
	attempt = _retry.get()
	return attempt is not None and attempt[0] == Path.cwd()


def retry_limits():
	return _retry.get()[1] if retrying() else {}


def solver_version(logger):
	"""Identify the model, solver wrapper and pinned Julia packages without starting Julia."""
	from omf.models import microgridDesign, __neoMetaModel__
	from omf.solvers import reopt_jl
	project = Path(reopt_jl.__file__).parent / 'REoptSolver'
	files = [Path(__file__), Path(__file__).with_name('microgridup_design.py'),
		Path(microgridDesign.__file__), Path(__neoMetaModel__.__file__), Path(reopt_jl.__file__),
		project / 'Project.toml', project / 'Manifest.toml', project / 'src' / 'REoptSolver.jl']
	digest = sha256()
	try:
		for path in sorted(set(files).union((project / 'src').rglob('*.jl')), key=lambda p: p.name):
			contents = path.read_bytes()
			if not contents:
				raise ValueError(f'Empty model file {path.name}')
			digest.update(sha256(contents).digest())
	except (OSError, ValueError) as exc:
		logger.warning('Cannot identify the REopt version. Solving without checkpoints: %s', exc)
		return None
	return digest.hexdigest()


# The HTML is always regenerated. Include optional solver exports if produced,
# so a lost or changed tariff, resilience file or workbook invalidates the solve.
_REQUIRED = ('allInputData.json', 'loadShape.csv', 'criticalLoadShape.csv',
	'REoptInputs.json', 'results.json', 'allOutputData.json')
_OPTIONAL = ('Scenario_test_POST.json', 'resultsResilience.json', 'ProForma.xlsx')


@dataclass(frozen=True)
class IslandCheckpoints:
	"""Pass the explicit retry flag and shared resource identity to spawned workers."""
	retry: bool
	version: str
	resources: str

	def _digest(self, folder, inputs):
		# Compare the complete prepared request too. Removed overrides would be
		# invisible to a comparison of only the keys left in the new request.
		# A different wall-clock budget does not invalidate an already verified
		# design. The original solver input file is still hashed in full.
		request = {k: v for k, v in inputs.items() if k not in ('created', 'runTime', 'maxRuntimeSeconds')}
		key = [self.version, self.resources, folder.name, request]
		digest = sha256(json.dumps(key, sort_keys=True).encode())
		for name in _REQUIRED + _OPTIONAL:
			path = folder / name
			if path.is_symlink():
				raise ValueError('Expected a local solver output')
			if name in _OPTIONAL and not path.exists():
				continue
			digest.update(name.encode())
			digest.update(sha256(path.read_bytes()).digest())
		return digest.hexdigest()

	def save(self, directory, inputs, logger):
		"""Commit last, only after the solve, consistency checks and rendering succeed."""
		try:
			folder = Path(directory)
			stamp = folder.parent / f'.{folder.name}.sha256'
			with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
				pending = Path(tmp, stamp.name)
				pending.write_text(self._digest(folder, inputs))
				pending.replace(stamp)
		except (OSError, ValueError) as exc:
			logger.warning('Could not checkpoint %s: %s', directory, exc)

	def matches(self, directory, inputs):
		"""A matching fingerprint still requires the normal REopt consistency checks."""
		if not self.retry:
			return False
		folder = Path(directory)
		stamp = folder.parent / f'.{folder.name}.sha256'
		try:
			return (stamp.is_file() and not folder.is_symlink()
				and stamp.read_text() == self._digest(folder, inputs))
		except (OSError, ValueError):
			return False
