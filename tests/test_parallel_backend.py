"""Exercise the release benchmark's orchestration without Docker or a solver."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / '.github/scripts/test-backend.sh'


class TestParallelBackend(unittest.TestCase):
    def run_groups(self, fail=''):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            docker = root / 'docker'
            docker.write_text('''#!/bin/bash
set -eu
if [[ "$1" == image ]]; then echo 'sha256:exact-image'; exit; fi
group=${!#}
echo "$*" > "$group"
# Both jobs must start before either can finish.
for i in {1..100}; do
    if [[ -e lehigh && -e mackelroy ]]; then break; fi
    sleep .02
done
[[ -e lehigh && -e mackelroy ]] || exit 11
echo "weather?api_key=hidden&lat=40" >&2
if [[ "$FAIL" == "$group" ]]; then exit 9; fi
''')
            docker.chmod(0o755)
            # A predictable runner size on development machines of any size.
            (root / 'awk').write_text('#!/bin/bash\necho 16384\n')
            (root / 'awk').chmod(0o755)
            summary = root / 'summary'
            result = subprocess.run(['bash', str(SCRIPT)], cwd=root, timeout=10,
                env=dict(os.environ, PATH=folder + os.pathsep + os.environ['PATH'],
                         FAIL=fail, GITHUB_STEP_SUMMARY=str(summary)),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertNotIn('hidden', result.stdout)
            self.assertEqual(result.stdout.count('api_key=[redacted]&lat=40'), 2, result.stdout)
            for group in ('lehigh', 'mackelroy'):
                cmd = (root / group).read_text()
                self.assertIn('--memory 7168m sha256:exact-image -m tests.backend_full ' + group, cmd)
                self.assertIn(group + ' took', summary.read_text())
            self.assertIn('Parallel backend wall time', summary.read_text())
            return result.returncode

    def test_both_groups_must_succeed(self):
        self.assertEqual(self.run_groups(), 0)
        for group in ('lehigh', 'mackelroy'):
            with self.subTest(group=group):
                self.assertEqual(self.run_groups(group), 9)
