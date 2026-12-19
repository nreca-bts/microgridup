"""Exercise release selection with mocked GitHub responses and no host access."""
import os
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_deployment import deploy, SHA, DIGEST, RUN, TARGET


class DeployLatest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name, "out")
        self.summary = Path(tmp.name, "summary")
        self.previous = "a" * 40
        self.run = dict(RUN, head_sha=self.previous, status="completed")
        self.main = {"object": {"sha": SHA}}
        self.responses = [self.main, {"workflow_runs": [self.run]}, {"status": "ahead"}, self.main]
        env = patch.dict(os.environ, GITHUB_SHA=SHA, GITHUB_RUN_ATTEMPT="1",
                         GITHUB_OUTPUT=str(self.out), GITHUB_STEP_SUMMARY=str(self.summary),
                         OPERATION=deploy.LATEST)
        env.start()
        self.addCleanup(env.stop)

    def test_latest_uses_exact_successful_push_and_attempt(self):
        def download(args):
            self.assertIn(str(self.run["id"]), args)
            self.assertIn("microgridup-release-2", args)
            Path(args[-1], "release.txt").write_text(self.run["head_sha"] + " " + DIGEST)
            return CompletedProcess(args, 0)
        with patch.object(deploy, "api", side_effect=self.responses) as api, \
                patch("subprocess.run", side_effect=download) as gh:
            deploy.plan(TARGET)
        self.assertEqual(gh.call_count, 1)
        self.assertEqual(api.call_args_list[1].args[0],
                         "actions/workflows/build-and-test.yml/runs?branch=main&event=push&status=success&per_page=1")
        self.assertEqual(api.call_args_list[2].args[0], f"compare/{self.previous}...{SHA}?per_page=1")
        self.assertIn("release=" + DIGEST, self.out.read_text().splitlines())
        for value in (SHA, self.previous, DIGEST, "actions/runs/19", "attempt 2"):
            self.assertIn(value, self.summary.read_text())

    def test_latest_can_also_be_current(self):
        self.run["head_sha"] = SHA
        with patch.object(deploy, "api", side_effect=[self.main, self.responses[1], self.main]), \
                patch.object(deploy, "release_digest", return_value=DIGEST) as record:
            deploy.plan(TARGET)
        record.assert_called_once_with(self.run, SHA)

    def test_missing_unfinished_or_untrusted_builds_do_not_reach_release(self):
        for update in (None, dict(status="in_progress"), dict(conclusion="cancelled"),
                       dict(conclusion="failure"), dict(event="pull_request"), dict(event="workflow_dispatch"),
                       dict(head_branch="feature"), dict(head_sha="short")):
            runs = [] if update is None else [dict(self.run, **update)]
            with self.subTest(update=update), patch.object(deploy, "api", side_effect=[
                    self.main, {"workflow_runs": runs}]), patch("subprocess.run") as gh, self.assertRaises(SystemExit):
                deploy.plan(TARGET)
            gh.assert_not_called()
            self.assertFalse(self.out.exists())

    def test_no_silent_fallback_on_expired_or_replaced_record(self):
        def substituted(args):
            Path(args[-1], "release.txt").write_text(SHA + " " + DIGEST)
            return CompletedProcess(args, 0)
        for download in (lambda args: CompletedProcess(args, 1), lambda args: CompletedProcess(args, 0), substituted):
            with patch.object(deploy, "api", side_effect=self.responses), patch("subprocess.run", side_effect=download), \
                    self.assertRaises(SystemExit):
                deploy.plan(TARGET)
            self.assertFalse(self.out.exists())

    def test_reject_changed_main_and_unrelated_history(self):
        for responses in (self.responses[:2] + [{"status": "diverged"}],
                          self.responses[:-1] + [{"object": {"sha": "d" * 40}}]):
            with patch.object(deploy, "api", side_effect=responses), \
                    patch.object(deploy, "release_digest", return_value=DIGEST), self.assertRaises(SystemExit):
                deploy.plan(TARGET)
            self.assertFalse(self.out.exists())

    def test_regular_deploy_remains_strict(self):
        with patch.dict(os.environ, OPERATION="deploy"), patch.object(deploy, "api", side_effect=[
                self.main, {"workflow_runs": [self.run]}]), self.assertRaisesRegex(SystemExit, "No older build"):
            deploy.plan(TARGET)
        self.assertFalse(self.out.exists())
