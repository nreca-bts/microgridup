"""Name the tested main image once per VERSION. Never move a release tag."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REPO = 'nreca-bts/microgridup'
IMAGE = f'ghcr.io/{REPO}'


def api(path, *args):
    return json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/{path}', *args]))


def tag_sha(version):
    refs = api(f'git/matching-refs/tags/{version}')
    for ref in refs:
        if ref['ref'] == 'refs/tags/' + version:
            return ref['object']['sha']
    return None


def prepare(version, sha):
    # A superseded or failed build doesn't reserve the tag. Later main commits
    # must be distinguishable from the released binary even before VERSION changes.
    tagged = tag_sha(version)
    if tagged:
        # A full rebuild may pick up a new OMF commit. Never relabel it as
        # the original release. Retrying only the final job reuses the digest.
        return version + ('+rebuild' if tagged == sha else '+changes'), ''
    return version, version


def publish(version, sha, digest):
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
        raise SystemExit('Missing or invalid tested image digest.')
    if api('git/ref/heads/main')['object']['sha'] != sha:
        raise SystemExit('Main moved. Leave the release to the next successful main build.')
    tagged = tag_sha(version)
    if tagged and tagged != sha:
        raise SystemExit(f'{version} already exists at a different commit.')
    # Preserve the digest that passed all checks, even on a retry after a partial release.
    destination = f'docker://{IMAGE}:{version}'
    tags = json.loads(subprocess.check_output(['skopeo', 'list-tags', f'docker://{IMAGE}']))['Tags']
    # Reserve the Git name first. If image promotion fails, a retry of
    # this job can finish it. Future main commits see an existing Git ref.
    if not tagged:
        if version in tags:
            raise SystemExit(f'{version} already exists in GHCR without a Git tag. Check the registry before releasing.')
        api('git/refs', '-f', f'ref=refs/tags/{version}', '-f', f'sha={sha}')
    if tag_sha(version) != sha:
        raise SystemExit('Could not verify the release tag.')
    if version not in tags:
        subprocess.run(['skopeo', 'copy', '--all', '--preserve-digests',
                        f'docker://{IMAGE}@{digest}', destination], check=True)
    found = subprocess.check_output(['skopeo', 'inspect', '--no-tags', '--format',
                                     '{{.Digest}}', destination], text=True).strip()
    if found != digest:
        raise SystemExit(f'Refusing to replace {version}. Its image digest differs from the tested image.')
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        print(f'[{version}](https://github.com/{REPO}/tree/{version}) · `{IMAGE}:{version}` · `{digest}`', file=summary)


def main(mode):
    sha = os.environ['GITHUB_SHA']
    version = Path('VERSION').read_text().strip()
    if (os.environ['GITHUB_REPOSITORY'] != REPO or os.environ['GITHUB_EVENT_NAME'] != 'push'
            or os.environ['GITHUB_REF'] != 'refs/heads/main' or not re.fullmatch('[0-9a-f]{40}', sha)):
        raise SystemExit('A release requires an upstream main push.')
    if not re.fullmatch(r'v(?:0|[1-9][0-9]*)(?:[.](?:0|[1-9][0-9]*)){2}', version):
        raise SystemExit('VERSION must be a release tag such as v2.0.0.')
    if mode == 'prepare':
        label, release = prepare(version, sha)
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            print(f'label={label}\nrelease={release}', file=output)
    elif mode == 'publish' and os.environ['RELEASE'] == version:
        publish(version, sha, os.environ['DIGEST'])
    else:
        raise SystemExit('Unexpected release or operation.')


if __name__ == '__main__':
    main(sys.argv[1])
