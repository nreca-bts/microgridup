# Release MicrogridUP

Each push to `main` starts a full build. A newer push cancels the previous build if it is still running. A successful build publishes the tested image to GHCR as `sha-<commit>` and records its registry digest. Merging alone changes neither the desktop tag nor the live site.

Both releases use that digest. Wait for **build-and-test** on the current `main` commit. If the release record is missing or expired, rerun the **push** build for that commit. PRs and manual test runs do not publish release images.

## Desktop and Docker users

Run **Actions → [Promote desktop image](https://github.com/nreca-bts/microgridup/actions/workflows/docker-image.yml) → Run workflow** on `main`. The workflow updates `ghcr.io/nreca-bts/microgridup:main` and verifies that its digest matches the tested image. Desktop users get it on their next pull. This step does not rebuild the image or touch the shared host.

## Shared host

Open **Actions → [Deploy MicrogridUP](https://github.com/nreca-bts/microgridup/actions/workflows/deploy.yml) → Run workflow** on `main`. Run `check` (the default) first. If it succeeds, start a new run and choose `deploy`. Confirm the commit and operation when reviewing the production request.

| Operation | Result |
| --- | --- |
| `check` | Verify the existing service, image, data mounts, idle state, internal health and protected HTTPS endpoint. Use this first. |
| `deploy` | Release the image tested by the successful push build for the selected main commit. The site briefly returns 503 while the host snapshots data and replaces the service. |
| `rollback` | Switch to the previous local image digest after another snapshot. Keep the current project files. Use only for data-compatible versions. |

Use a fresh dispatch for every operation. A second rollback can swap the two versions again. Checks and rollbacks do not need a successful build of the new version.

### Verify the editor

The full build checks the release container in Chrome before publishing. The host command checks the service and the HTTPS sign-in challenge. It has no site password.

After a successful deploy or rollback, open `/static/editor-check.html` on the site in your signed-in browser. This loads New Project, checks the name and CSV fields, opens the circuit builder and verifies that Run Project is enabled. It uses the same scripts and browser cache as a real session. It sends no files, saves no drafts and starts no study.

If the project controls fail to load, **Check editor** in the error message opens the same check in a new tab. Try it in a private window too. A difference suggests stale browser data. If both fail, inspect failed script requests on New Project. On versions without the check page, open `/new` and verify the same controls manually.

## Setup for maintainers

1. Protect main and review changes to deployment code. Create the [GitHub environment](https://github.com/nreca-bts/microgridup/settings/environments) `microgridup-production`, restrict it to the main branch, exclude tags and require a trusted reviewer. Confirm Actions can write to this repository's GHCR package and the host can pull it.
2. Have the host administrator generate and review the MicrogridUP release stack from the private `dockerAwsSingleHostPlatform` repository. Use its **MicrogridUP deploy button** instructions. It supplies a restricted Systems Manager document and a dedicated [GitHub OIDC role](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws) in `us-east-1`. Keep the host administrator role separate.
3. Save the entire `DeployTarget` output as the environment secret **`MICROGRIDUP_DEPLOY_TARGET`**. It is a JSON object with `role`, `instance` and `document` identifiers. Refresh the value when these change. GitHub obtains temporary AWS credentials for each approved run. No SSH key, AWS access key, site password or personal token is needed.
4. Run `check` and confirm a recent off-host backup before the first release. For a legacy installation, review password forwarding and preserve pending uploads first. The shared host already owns TLS and routing. Keep [the standalone installer](../microgridup_prod_setup.sh) off this host.

## If a release fails

The host serializes changes, checks for active work and verifies a snapshot of the stopped service's persistent data. It checks the image digest, mounts, `/healthcheck` status and the proxy's HTTPS Basic challenge. The HTTPS check runs on the host. Verify the public site and an existing project after release.

The platform attempts to restore the prior service on failure before cutover. A failure after reopening traffic may leave the new version serving users. Canceling a workflow does not stop an accepted SSM command. Before retrying, have the host operator inspect **Systems Manager → Run Command** for the GitHub run ID and follow the platform recovery procedure. Host logs stay in AWS. An image rollback never reverses data migrations or restores an old snapshot automatically.
