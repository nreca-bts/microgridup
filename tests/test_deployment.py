"""Offline tests for the manual deployment workflow. Never contact AWS or GitHub."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/deploy.py"
spec = importlib.util.spec_from_file_location("deployment", SCRIPT)
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)

SHA = "b" * 40
DIGEST = "sha256:" + "a" * 64
TARGET = {"role": "arn:aws:iam::123456789012:role/release",
          "instance": "i-0123456789abcdef0", "document": "stack-ReleaseCommand-123"}
RUN = dict(head_sha=SHA, head_branch="main", event="push", conclusion="success", id=19, run_attempt=2)


class Deployment(unittest.TestCase):
    def test_only_successful_push_for_exact_commit(self):
        for runs in ([], [dict(RUN, head_sha="a"*40)], [dict(RUN, conclusion=None)],
                     [dict(RUN, event="pull_request")], [dict(RUN, head_branch="feature")],
                     [dict(RUN, conclusion="failure"), RUN]):
            with patch.object(deploy, "api", return_value={"workflow_runs": runs}), \
                    patch("subprocess.run") as gh, self.assertRaises(SystemExit):
                deploy.tested_digest(SHA)
            gh.assert_not_called()

    @patch.object(deploy, "api", return_value={"workflow_runs": [RUN]})
    def test_attempt_bound_record(self, api):
        def download(cmd):
            self.assertIn("microgridup-release-2", cmd)
            self.assertIn("19", cmd)
            (Path(cmd[-1]) / "release.txt").write_text(record)
            return CompletedProcess(cmd, 0)

        with patch("subprocess.run", side_effect=download):
            record = SHA + " " + DIGEST + "\n"
            self.assertEqual(deploy.tested_digest(SHA), DIGEST)
            for record in ("", SHA + " main", SHA + " " + DIGEST + "\nextra",
                           "0"*40 + " " + DIGEST, SHA + " " + DIGEST.upper()):
                with self.assertRaises(SystemExit):
                    deploy.tested_digest(SHA)
        with patch("subprocess.run", return_value=CompletedProcess([], 1)), self.assertRaises(SystemExit):
            deploy.tested_digest(SHA)

    @patch("subprocess.check_output")
    @patch("subprocess.run")
    @patch.object(deploy, "api", return_value={"object": {"sha": SHA}})
    @patch.object(deploy, "tested_digest", return_value=DIGEST)
    def test_desktop_promotes_only_the_tested_digest(self, select, api, copy, inspect):
        image = "docker://ghcr.io/nreca-bts/microgridup"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "GITHUB_SHA": SHA, "GITHUB_STEP_SUMMARY": tmp + "/summary",
        }):
            inspect.return_value = DIGEST + "\n"
            deploy.promote_desktop()
            select.assert_called_once_with(SHA)
            api.assert_called_once_with("git/ref/heads/main")
            copy.assert_called_once_with(["skopeo", "copy", "--all", "--preserve-digests",
                                          f"{image}@{DIGEST}", f"{image}:main"], check=True)
            self.assertEqual(inspect.call_args.args[0][-1], f"{image}:main")
            self.assertIn(DIGEST, Path(tmp, "summary").read_text())
            inspect.return_value = "sha256:" + "c" * 64
            with self.assertRaisesRegex(SystemExit, "Desktop tag"):
                deploy.promote_desktop()
            copy.reset_mock()
            api.return_value = {"object": {"sha": "a" * 40}}
            with self.assertRaisesRegex(SystemExit, "main moved"):
                deploy.promote_desktop()
            copy.assert_not_called()

    def test_target_and_control_operations(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "GITHUB_SHA": SHA, "GITHUB_RUN_ATTEMPT": "1", "GITHUB_OUTPUT": tmp+"/out",
            "GITHUB_STEP_SUMMARY": tmp+"/summary", "TARGET": json.dumps(TARGET),
        }), patch.object(deploy, "api", return_value={"object": {"sha": SHA}}) as api, \
                patch.object(deploy, "tested_digest") as select, redirect_stdout(io.StringIO()):
            self.assertEqual(deploy.target(), TARGET)
            for bad in ("", "{}", '{"role":3}', json.dumps(dict(TARGET, instance="*")),
                        json.dumps(dict(TARGET, document="AWS-RunShellScript"))):
                with patch.dict(os.environ, TARGET=bad), self.assertRaises(SystemExit):
                    deploy.target()
            for op in ("check", "rollback"):
                os.environ["OPERATION"] = op
                deploy.plan(TARGET)
                self.assertIn("release=" + op, Path(tmp, "out").read_text().splitlines())
                summary = Path(tmp, "summary").read_text()
                self.assertIn("/static/editor-check.html", summary)
                for private_value in TARGET.values():
                    self.assertNotIn(private_value, summary)
            with patch.dict(os.environ, GITHUB_RUN_ATTEMPT="2"), self.assertRaises(SystemExit):
                deploy.plan(TARGET)
            api.return_value = {"object": {"sha": "d"*40}}
            with self.assertRaises(SystemExit):
                deploy.plan(TARGET)
            select.assert_not_called()

    @patch("time.sleep")
    @patch("subprocess.run")
    def test_send_once_and_wait_for_exit(self, aws, sleep):
        for release in ("check", "rollback", DIGEST):
            aws.reset_mock()
            aws.side_effect = [CompletedProcess([], 0, '"cmd"'),
                               CompletedProcess([], 1, "", "InvocationDoesNotExist"),
                               CompletedProcess([], 0, '["InProgress",-1,""]'),
                               CompletedProcess([], 0, '["Success",0,""]')]
            deploy.execute(TARGET, release, "33")
            send, *polls = aws.call_args_list
            self.assertEqual(send.kwargs["env"]["AWS_MAX_ATTEMPTS"], "1")
            cmd = send.args[0]
            self.assertEqual(cmd[:7], ["aws", "ssm", "send-command", "--document-name",
                                       TARGET["document"], "--instance-ids", TARGET["instance"]])
            self.assertEqual(json.loads(cmd[cmd.index("--parameters")+1]), {"Release": [release]})
            self.assertTrue(all(p.args[0][2] == "get-command-invocation" for p in polls))

    @patch("subprocess.run")
    def test_refuse_bad_inputs_failures_and_uncertain_results(self, aws):
        for value in ("deploy", "recover", "main", DIGEST+"\n", "rollback demo"):
            with self.assertRaises(SystemExit):
                deploy.execute(TARGET, value, "1")
        aws.assert_not_called()
        for replies in ([CompletedProcess([], 1, "", "raw-Sensitive-SSM-message")],
                        [CompletedProcess([], 0, '"cmd"'), CompletedProcess([], 1, "", "raw-Sensitive-SSM-message")],
                        [CompletedProcess([], 0, '"cmd"'), CompletedProcess([], 0, '["Failed",1,""]')],
                        [CompletedProcess([], 0, '"cmd"'), CompletedProcess([], 0, '["Success",1,""]')]):
            aws.side_effect = replies
            with redirect_stdout(io.StringIO()) as logs, self.assertRaises(SystemExit) as err:
                deploy.execute(TARGET, "rollback", "1")
            self.assertNotIn("raw-Sensitive-SSM-message", logs.getvalue() + str(err.exception))
        with patch("time.monotonic", side_effect=[0, 4000]), self.assertRaisesRegex(SystemExit, "Timed out"):
            aws.side_effect = [CompletedProcess([], 0, '"cmd"')]
            deploy.execute(TARGET, "check", "1")

    def test_retry_same_operator_and_main_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "GITHUB_SHA": SHA, "GITHUB_RUN_ATTEMPT": "2", "GITHUB_OUTPUT": tmp+"/out",
            "GITHUB_STEP_SUMMARY": tmp+"/summary", "GITHUB_ACTOR": "operator",
            "GITHUB_TRIGGERING_ACTOR": "operator", "OPERATION": "deploy",
        }), patch.object(deploy, "api", return_value={"object": {"sha": SHA}}) as api, \
                patch.object(deploy, "tested_digest", return_value=DIGEST) as select:
            deploy.plan(TARGET)
            select.assert_called_once_with(SHA)
            with patch.dict(os.environ, OPERATION="check"):
                deploy.plan(TARGET)
            for change in (dict(OPERATION="rollback"), dict(OPERATION=deploy.LATEST),
                           dict(GITHUB_TRIGGERING_ACTOR="other")):
                with patch.dict(os.environ, change), self.assertRaises(SystemExit):
                    deploy.plan(TARGET)
            api.return_value = {"object": {"sha": "0"*40}}
            with self.assertRaisesRegex(SystemExit, "main moved"):
                deploy.plan(TARGET)
            select.assert_called_once_with(SHA)

    def test_public_failure_summary_is_allowlisted(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, GITHUB_STEP_SUMMARY=tmp+"/summary"):
            for detail, expected in [
                ("Preserve staged uploads on the data disk. Previous service restored.", "Migrate /uploads"),
                ("Recovery incomplete: Preserve staged uploads", "Recovery failed"),
                ("Running marker found", "marked running"),
                ("", "private SSM"),
            ]:
                response = json.dumps(["Failed", 1, detail + " PRIVATE-HOST-DATA"])
                with patch.object(deploy, "ssm", side_effect=[
                        CompletedProcess([], 0, '"cmd"'), CompletedProcess([], 0, response)]), \
                        redirect_stdout(io.StringIO()) as logs, self.assertRaises(SystemExit) as err:
                    deploy.execute(TARGET, DIGEST, "33")
                summary = Path(tmp, "summary").read_text()
                self.assertIn(expected, str(err.exception))
                self.assertIn(expected, summary)
                self.assertNotIn("PRIVATE-HOST-DATA", logs.getvalue() + summary + str(err.exception))
