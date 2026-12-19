"""Release a tested main image to desktop users or the shared host."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

REPO = "nreca-bts/microgridup"
DIGEST = r"sha256:[0-9a-f]{64}"
LATEST = "deploy latest successful build"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}"]))


def tested_digest(sha):
    runs = api("actions/workflows/build-and-test.yml/runs?"
               f"branch=main&event=push&head_sha={sha}&per_page=1")["workflow_runs"]
    require(runs and runs[0]["head_sha"] == sha and runs[0]["head_branch"] == "main"
            and runs[0]["event"] == "push" and runs[0]["conclusion"] == "success",
            "Wait for build-and-test to pass, then re-run this deploy. No older build will be used.")
    return release_digest(runs[0], sha)


def latest_build(main):
    # Select by successful main push, never by a mutable image tag or PR result.
    runs = api("actions/workflows/build-and-test.yml/runs?"
               "branch=main&event=push&status=success&per_page=1")["workflow_runs"]
    require(runs, "No successful main push build is available.")
    run = runs[0]
    sha = run["head_sha"]
    require(run["head_branch"] == "main" and run["event"] == "push"
            and run["status"] == "completed" and run["conclusion"] == "success"
            and re.fullmatch(r"[0-9a-f]{40}", sha), "Invalid main build. No deployment requested.")
    if sha != main:
        require(api(f"compare/{sha}...{main}?per_page=1")["status"] == "ahead",
                "The last successful build is no longer in main's history.")
    return run


def release_digest(run, sha):
    with tempfile.TemporaryDirectory() as tmp:
        result = subprocess.run(["gh", "run", "download", str(run["id"]), "--repo", REPO,
                                 "--name", f"microgridup-release-{run['run_attempt']}", "--dir", tmp])
        require(result.returncode == 0, "Release record missing or expired. Re-run the main push build.")
        path = Path(tmp) / "release.txt"
        require(path.is_file() and not path.is_symlink(), "Release record missing or invalid.")
        record = path.read_text().split()
    require(len(record) == 2 and record[0] == sha and re.fullmatch(DIGEST, record[1]),
            "Invalid release record or wrong commit.")
    print(f"Build {run['id']} / attempt {run['run_attempt']} · ghcr.io/{REPO}@{record[1]}")
    return record[1]


def require_current_main(sha):
    require(api("git/ref/heads/main")["object"]["sha"] == sha, "main moved. Start a new dispatch.")


def promote_desktop():
    sha = os.environ["GITHUB_SHA"]
    digest = tested_digest(sha)
    require_current_main(sha)
    image = f"docker://ghcr.io/{REPO}"
    subprocess.run(["skopeo", "copy", "--all", "--preserve-digests",
                    f"{image}@{digest}", f"{image}:main"], check=True)
    published = subprocess.check_output(["skopeo", "inspect", "--no-tags", "--format",
                                         "{{.Digest}}", f"{image}:main"], text=True).strip()
    require(published == digest, f"Desktop tag resolved to {published}, expected {digest}.")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print(f"Verified `ghcr.io/{REPO}:main` for `{sha}` · `{digest}`", file=summary)


def target():
    try:
        config = json.loads(os.environ.get("TARGET", ""))
        valid = (set(config) == {"role", "instance", "document"}
                 and re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_-]+", config["role"])
                 and re.fullmatch(r"i-(?:[a-f0-9]{8}|[a-f0-9]{17})", config["instance"])
                 and re.fullmatch(r"[A-Za-z0-9_.-]{3,128}", config["document"])
                 and not config["document"].startswith("AWS-"))
    except (ValueError, TypeError, KeyError):
        valid = False
    require(valid, "Set MICROGRIDUP_DEPLOY_TARGET to the DeployTarget stack output.")
    for value in config.values():
        print(f"::add-mask::{value}", flush=True)
    return config


def plan(config):
    env = os.environ
    op, sha = env["OPERATION"], env["GITHUB_SHA"]
    require(op in ("deploy", "check", "rollback", LATEST), "Unknown operation.")
    if env["GITHUB_RUN_ATTEMPT"] != "1":
        require(op != "rollback", "Start a new rollback. Replaying a rollback can reverse it.")
        require(op != LATEST, "Start a new latest-build deployment. The selected build may have changed.")
        require(env.get("GITHUB_ACTOR") and env["GITHUB_ACTOR"] == env.get("GITHUB_TRIGGERING_ACTOR"),
                "Only the original operator can retry this run. Start a new dispatch.")
    require_current_main(sha)
    if op == LATEST:
        run = latest_build(sha)
        sha = run["head_sha"]
        release = release_digest(run, sha)
        require_current_main(env["GITHUB_SHA"])
        with open(env["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(f"Selected [build {run['id']}](https://github.com/{REPO}/actions/runs/{run['id']}) "
                  f"attempt {run['run_attempt']} from main at `{env['GITHUB_SHA']}`.\n", file=summary)
    else:
        release = tested_digest(sha) if op == "deploy" else op
    with open(env["GITHUB_OUTPUT"], "a") as output:
        print(f"role={config['role']}\nrelease={release}", file=output)
    with open(env["GITHUB_STEP_SUMMARY"], "a") as summary:
        print(f"Requested **{op}** for `{sha}` · `{release}`", file=summary)
        print("\nAfter the host command succeeds, open `/static/editor-check.html` on the shared site "
              "in your signed-in browser to verify the live editor.", file=summary)


def ssm(*args):
    # Even stderr can contain host details. Never forward raw AWS output to public logs.
    return subprocess.run(["aws", "ssm", *args, "--output", "json"], text=True,
                          capture_output=True, timeout=90,
                          env={**os.environ, "AWS_MAX_ATTEMPTS": "1" if args[0] == "send-command" else "4"})


def failure_message(detail):
    # Only fixed strings may leave the runner. Host output can contain private data.
    reasons = (
        ("Recovery incomplete", "Recovery failed. Have the host operator inspect SSM before retrying."),
        ("Preserve staged uploads", "Staged uploads need persistent storage. Migrate /uploads before deploying."),
        ("analysis or project edit is active", "An analysis or edit is active. Wait for it to finish."),
        ("Running marker found", "A project is marked running. Verify completion before retrying."),
        ("already in progress", "Another host operation is running. Wait for it to finish."),
        ("1 GiB free", "Host storage is low. Check the root and Docker disks."),
        ("Insufficient disk space", "The host needs more space for the pre-deployment snapshot."),
        ("HTTP check failed", "The application health check failed. Inspect the service in SSM."),
    )
    message = next((hint for marker, hint in reasons if marker in detail),
                   "Platform command failed. Inspect the private SSM result before retrying.")
    if "Previous service restored." in detail and "Recovery incomplete" not in detail:
        message += " Previous service restored."
    return message


def execute(config, release, run_id):
    require(release in ("check", "rollback") or re.fullmatch(DIGEST, release), "Invalid release.")
    result = ssm("send-command", "--document-name", config["document"], "--instance-ids", config["instance"],
                 "--parameters", json.dumps({"Release": [release]}), "--timeout-seconds", "120",
                 "--comment", f"MicrogridUP Actions run {run_id}", "--query", "Command.CommandId")
    require(result.returncode == 0, "SSM did not confirm submission. Inspect Run Command before retrying.")
    command = json.loads(result.stdout)
    print(f"Submitted. Look up MicrogridUP Actions run {run_id} in Systems Manager.", flush=True)
    deadline = time.monotonic() + 3750
    while time.monotonic() < deadline:
        result = ssm("get-command-invocation", "--command-id", command, "--instance-id", config["instance"],
                     "--query", "[Status,ResponseCode,StandardErrorContent]")
        if result.returncode:
            require("InvocationDoesNotExist" in result.stderr, "Lost SSM status. Check Run Command before retrying.")
        else:
            status, code, detail = json.loads(result.stdout)
            if status == "Success" and code == 0:
                print("The platform command succeeded.")
                return
            if status not in ("Pending", "InProgress", "Delayed", "Cancelling"):
                message = failure_message(detail or "")
                if os.environ.get("GITHUB_STEP_SUMMARY"):
                    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
                        print(f"\n**Deployment command failed** — {message}", file=summary)
                raise SystemExit(f"::error::{message}")
        time.sleep(5)
    raise SystemExit("Timed out. The command may still be running. Check SSM before retrying.")


if __name__ == "__main__":
    if sys.argv[1:] == ["desktop"]:
        promote_desktop()
    elif sys.argv[1:] == ["plan"]:
        plan(target())
    elif sys.argv[1:] == ["execute"]:
        try:
            execute(target(), os.environ["RELEASE"], os.environ["GITHUB_RUN_ID"])
        except subprocess.TimeoutExpired:
            sys.exit("AWS request timed out. Check SSM before retrying.")
    else:
        sys.exit("Expected desktop, plan or execute.")
