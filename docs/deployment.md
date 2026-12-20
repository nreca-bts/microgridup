# Release MicrogridUP

Each push to `main` starts a full build. A newer push cancels the previous build if it is still running. A successful build publishes the tested image to GHCR as `sha-<commit>` and records its registry digest. Merging alone changes neither the desktop tag nor the live site.

Both releases use that digest. Desktop promotion and the standard `deploy` option require **build-and-test** to pass on the current `main` commit. If the release record is missing or expired, rerun the **push** build for that commit. PRs and manual test runs do not publish release images.

## Versioned releases

See the [v2.1.0 release notes](releases.md) for the latest changes.

Change `VERSION` to an unused tag such as `v2.0.0` in the final PR of a release.
The first successful main build for that version creates a Git tag at the tested
commit and gives the verified image the same tag in GHCR. Production deployments
continue to use the exact tested digest. This step does not deploy the site or
change the desktop `:main` tag.

The Home footer shows the installed version. For diagnostics, open
`/static/editor-check.html` and choose **Build details** to copy the version,
exact MicrogridUP and OMF commits and editor status.
Later main builds show `+changes`. A full rebuild of a tagged commit shows
`+rebuild` because the OMF dependency can change. Untagged local builds show
`development`. Saved reports keep their original version after refresh.

If the final release job fails after creating the Git tag, retry **failed jobs**
on that same run while the commit is still current. This reuses the original
tested digest. Existing tags are never moved. If main moved, inspect the old
tag and release a new version as needed.

## Desktop and Docker users

Run **Actions → [Promote desktop image](https://github.com/nreca-bts/microgridup/actions/workflows/docker-image.yml) → Run workflow** on `main`. The workflow updates `ghcr.io/nreca-bts/microgridup:main` and verifies that its digest matches the tested image. Desktop users get it on their next pull. This step does not rebuild the image or touch the shared host.

## Shared host

Open **Actions → [Deploy MicrogridUP](https://github.com/nreca-bts/microgridup/actions/workflows/deploy.yml) → Run workflow** on `main`. Run `check` (the default) first. If it succeeds, start a new run and choose the desired deployment option. Confirm the commit and operation when reviewing the production request.

| Operation | Result |
| --- | --- |
| `check` | Verify the existing service, image, data mounts, idle state, internal health and protected HTTPS endpoint. Use this first. |
| `deploy` | Release the image tested by the successful push build for the selected main commit. The site briefly returns 503 while the host snapshots data and replaces the service. |
| `deploy latest successful build` | Use the newest successful **build-and-test** push on `main` at selection time, even if a newer build is running, cancelled or failed. The run summary identifies the selected build, commit and digest. The commit must still be in main’s history. A missing or invalid release record stops deployment. |
| `rollback` | Switch to the previous local image digest after another snapshot. Keep the current project files. Use only for data-compatible versions. |

The original operator can re-run `check` or `deploy` while `main` still points to the same commit. A deploy retry verifies the build again. Start a fresh run for `rollback` or `deploy latest successful build` because a second rollback can reverse the first and a newer build may have passed. Checks and rollbacks do not need a successful build of the new version.

### Verify the editor

The full build checks the release container in Chrome before publishing. During a deployment, the host checks the running container through `/healthcheck` and verifies the HTTPS sign-in challenge. It has no site password.

Starting in v2.1.0, each worker's first health check renders New Project and Help, checks the versioned editor and wizard scripts against their served contents, and reads the sample Lehigh circuit and 8,760-hour CSV. These internal requests never open a saved project or start a study. Workers cache successful checks until restart. If a check fails, the endpoint returns HTTP 503 with the affected path in `failed_check` and tries again on the next request.

After a successful deploy or rollback, open `/static/editor-check.html` on the site in your signed-in browser. This loads New Project, checks the name and CSV fields, opens the circuit builder and verifies that Run Project is enabled. It uses the same scripts and browser cache as a real session. It sends no files, saves no drafts and starts no study.

If the project controls fail to load, **Check editor** in the error message opens the same check in a new tab. Try it in a private window too. A difference suggests stale browser data. If both fail, inspect failed script requests on New Project. On versions without the check page, open `/new` and verify the same controls manually.

## Setup for maintainers

1. Protect main and review changes to deployment code. Create the [GitHub environment](https://github.com/nreca-bts/microgridup/settings/environments) `microgridup-production`, restrict it to the main branch, exclude tags and require a trusted reviewer. Confirm Actions can write to this repository's GHCR package and the host can pull it.
2. Have the host administrator generate and review the MicrogridUP release stack from the private `dockerAwsSingleHostPlatform` repository. Use its **MicrogridUP deploy button** instructions. It supplies a restricted Systems Manager document and a dedicated [GitHub OIDC role](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws) in `us-east-1`. Keep the host administrator role separate.
3. Save the entire `DeployTarget` output as the environment secret **`MICROGRIDUP_DEPLOY_TARGET`**. It is a JSON object with `role`, `instance` and `document` identifiers. Refresh the value when these change. GitHub obtains temporary AWS credentials for each approved run. No SSH key, AWS access key, site password or personal token is needed.
4. Run `check` and confirm a recent off-host backup before the first release. For a legacy installation, review password forwarding and preserve pending uploads first. The shared host already owns TLS and routing. Keep [the standalone installer](../microgridup_prod_setup.sh) off this host.

## If a release fails

The host serializes changes, checks for active work and verifies a snapshot of the stopped service's persistent data. It checks the image digest, mounts, `/healthcheck` status and the proxy's HTTPS Basic challenge. The HTTPS check runs on the host. Verify the public site and an existing project after release.

The platform attempts to restore the prior service on failure before cutover. A failure after reopening traffic may leave the new version serving users. Canceling a workflow does not stop an accepted SSM command. Check the run summary for common failures. If the result is uncertain or recovery failed, have the host operator inspect **Systems Manager → Run Command** for the GitHub run ID and follow the platform recovery procedure. Host logs stay in AWS. An image rollback never reverses data migrations or restores an old snapshot automatically.
