"""Release checks never contact GitHub or a registry."""
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import microgridup_study as study

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release', ROOT / '.github/scripts/release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
TAG = 'v2.0.0'
SHA = 'b' * 40
DIGEST = 'sha256:' + 'd' * 64


class ReleaseVersion(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.path)
        Path('VERSION').write_text(TAG + '\n')
        env = patch.dict(os.environ, GITHUB_REF='refs/heads/main', GITHUB_EVENT_NAME='push',
                         GITHUB_REPOSITORY=release.REPO, GITHUB_SHA=SHA, GITHUB_OUTPUT='output',
                         GITHUB_STEP_SUMMARY='summary', RELEASE=TAG, DIGEST=DIGEST)
        env.start()
        self.addCleanup(env.stop)

    def test_tagged_release_and_following_development_build(self):
        with patch.object(release, 'api', return_value=[{'ref': 'refs/tags/v2.0.01'}]):
            release.main('prepare')
        self.assertEqual(Path('output').read_text(), 'label=v2.0.0\nrelease=v2.0.0\n')
        with patch.object(release, 'api', return_value=[{'ref': 'refs/tags/' + TAG, 'object': {'sha': SHA}}]):
            self.assertEqual(release.prepare(TAG, SHA), ('v2.0.0+rebuild', ''))
            self.assertEqual(release.prepare(TAG, 'c' * 40), ('v2.0.0+changes', ''))

    def test_no_release_outside_upstream_main(self):
        for override in [dict(GITHUB_EVENT_NAME='pull_request'), dict(GITHUB_EVENT_NAME='workflow_dispatch'),
                         dict(GITHUB_REF='refs/heads/topic'), dict(GITHUB_REPOSITORY='someone/other')]:
            with patch.dict(os.environ, **override), patch.object(release, 'api') as call, self.assertRaises(SystemExit):
                release.main('publish')
            call.assert_not_called()
        for invalid in ('v2', '2.0.0', 'v2.00.0', 'v2.0.0\nrelease=other'):
            Path('VERSION').write_text(invalid)
            with self.assertRaises(SystemExit):
                release.main('prepare')

    def test_exact_digest_and_safe_retry(self):
        for existing, published in ((None, False), (SHA, False), (SHA, True)):
            with patch.object(release, 'api', return_value={'object': {'sha': SHA}}) as api, \
                    patch.object(release, 'tag_sha', side_effect=[existing, SHA]), \
                    patch.object(release.subprocess, 'check_output', side_effect=[
                        json.dumps({'Tags': [TAG] if published else ['main']}), DIGEST]), \
                    patch.object(release.subprocess, 'run') as copy:
                release.main('publish')
                if published:
                    copy.assert_not_called()
                else:
                    copy.assert_called_once_with(['skopeo', 'copy', '--all', '--preserve-digests',
                        'docker://' + release.IMAGE + '@' + DIGEST, 'docker://' + release.IMAGE + ':' + TAG], check=True)
                if existing:
                    self.assertEqual(api.call_count, 1)
                else:
                    api.assert_called_with('git/refs', '-f', 'ref=refs/tags/' + TAG, '-f', 'sha=' + SHA)
                self.assertIn(TAG, Path('summary').read_text())

    def test_do_not_tag_stale_commits_or_overwrite_existing_versions(self):
        other = 'c' * 40
        for current, tag in [(other, None), (SHA, other), (SHA, None)]:
            with patch.object(release, 'api', return_value={'object': {'sha': current}}) as api, \
                    patch.object(release, 'tag_sha', return_value=tag), \
                    patch.object(release.subprocess, 'check_output', side_effect=[json.dumps({'Tags': [TAG]}), 'wrong']), \
                    patch.object(release.subprocess, 'run') as copy, self.assertRaises(SystemExit):
                release.main('publish')
            copy.assert_not_called()
            api.assert_called_once_with('git/ref/heads/main')

    def test_existing_version_cannot_change_digest(self):
        with patch.object(release, 'api', return_value={'object': {'sha': SHA}}), \
                patch.object(release, 'tag_sha', return_value=SHA), \
                patch.object(release.subprocess, 'check_output', side_effect=[json.dumps({'Tags': [TAG]}), 'other']), \
                patch.object(release.subprocess, 'run') as copy, self.assertRaisesRegex(SystemExit, 'Refusing'):
            release.main('publish')
        copy.assert_not_called()

    def test_report_keeps_original_release_and_diagnostics(self):
        with patch.dict(os.environ, MGU_VERSION=TAG, MGU_REV=SHA, OMF_REV='e'*40):
            study.record_run(17)
        with patch.dict(os.environ, MGU_VERSION='v2.1.0'):
            self.assertEqual(dict(study.details({}, {}))['MicrogridUP'], TAG)
        self.assertEqual(json.loads(study.RUN_FILE.read_text())['microgridup'], SHA)
        with patch.dict(os.environ, MGU_VERSION='bogus', MGU_REV='private', OMF_REV='bad'):
            self.assertEqual(study.build_info(), {'version': 'development', 'microgridup': None, 'omf': None})
