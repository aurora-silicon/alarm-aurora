#!/usr/bin/env python3
"""Fetch the shared Flatpak GL payload for the pinned Mesa commit.

aurora-silicon/mesa builds org.freedesktop.Platform.GL.aurora once per pinned
commit (.github/workflows/flatpak-gl.yml) and attests it; it links against the
Freedesktop runtimes, not against a distribution. This writes the payload's tar
(an OSTree repository in "repo/") to OUTPUT. When a build of the commit is
running, it waits for it.

Without a verified payload nothing is written and the exit status is still 0:
the package then builds the extension from source. Needs docker and gh, so CI
runs it on the runner, outside the build container.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tarfile
import time
import urllib.error
import urllib.request

REPO = 'aurora-silicon/mesa'
IMAGE = 'aurora-silicon/mesa-ci'
WORKFLOW = 'flatpak-gl.yml'
SHA = re.compile(r'[0-9a-f]{40}')


class Unavailable(Exception):
    """There is no payload that may be packaged."""


def run(*command, timeout=900):
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unavailable(f'{command[0]}: {error}') from error
    if done.returncode:
        raise Unavailable(f'{" ".join(command[:3])} failed with status {done.returncode}')
    return done.stdout


def published(commit):
    """Whether the public registry has the commit's payload."""
    try:
        with urllib.request.urlopen(
                f'https://ghcr.io/token?scope=repository:{IMAGE}:pull', timeout=60) as response:
            token = json.load(response)['token']
        request = urllib.request.Request(
            f'https://ghcr.io/v2/{IMAGE}/manifests/flatpak-gl-{commit}', method='HEAD',
            headers={'Authorization': f'Bearer {token}',
                     'Accept': 'application/vnd.oci.image.index.v1+json, '
                               'application/vnd.oci.image.manifest.v1+json, '
                               'application/vnd.docker.distribution.manifest.v2+json'})
        with urllib.request.urlopen(request, timeout=60):
            return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise Unavailable(f'registry: {error}') from error
    except (OSError, ValueError, KeyError) as error:
        raise Unavailable(f'registry: {error}') from error


def building(commit):
    """Whether a run of the payload workflow is building the commit now."""
    for status in ('in_progress', 'queued'):
        runs = json.loads(run('gh', 'api', f'repos/{REPO}/actions/workflows/{WORKFLOW}/runs'
                              f'?status={status}&branch=aurora-wip&per_page=20'))
        for item in runs['workflow_runs']:
            if item['event'] == 'pull_request':
                continue
            jobs = json.loads(run('gh', 'api', f'repos/{REPO}/actions/runs/{item["id"]}/jobs?per_page=50'))
            open_jobs = {job['name'] for job in jobs['jobs'] if job['status'] != 'completed'}
            # The build jobs appear only when the plan is done.
            if not jobs['jobs'] or open_jobs & {'plan', f'build ({commit})'}:
                return True
    return False


def wait_until_published(commit, limit, sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + limit
    while not published(commit):
        if not building(commit):
            # It may have finished between the two looks.
            if published(commit):
                return
            raise Unavailable(f'Mesa {commit[:12]} has no shared build')
        if clock() >= deadline:
            raise Unavailable(f'the shared build of Mesa {commit[:12]} is still running')
        print(f'Waiting for the shared build of Mesa {commit[:12]}', flush=True)
        sleep(60)


def check_stamps(archive, commit, libva):
    """The payload names the Mesa and libva commits it was built from."""
    stamps = {'mesa': set(), 'libva': set()}
    with tarfile.open(archive) as tar:
        for member in tar:
            match = re.fullmatch(r'repo/aurora-(mesa|libva)-commit\.[0-9.]+', member.name)
            if match and member.isfile():
                stamps[match[1]].add(tar.extractfile(member).read().decode().strip())
    if stamps['mesa'] != {commit}:
        raise Unavailable(f'the payload is from Mesa {sorted(stamps["mesa"])}, not {commit}')
    if libva and stamps['libva'] != {libva}:
        raise Unavailable(f'the payload has libva-v4l2-request {sorted(stamps["libva"])}, not {libva}')


def fetch(commit, libva, output, limit):
    wait_until_published(commit, limit)
    part = output.with_name(output.name + '.part')
    output.parent.mkdir(parents=True, exist_ok=True)
    container = run('docker', 'create', '--platform', 'linux/arm64',
                    f'ghcr.io/{IMAGE}:flatpak-gl-{commit}').strip()
    try:
        run('docker', 'cp', f'{container}:/flatpak-gl.tar', str(part))
        run('gh', 'attestation', 'verify', str(part), '--repo', REPO,
            '--signer-workflow', f'{REPO}/.github/workflows/{WORKFLOW}',
            '--source-ref', 'refs/heads/aurora-wip')
        check_stamps(part, commit, libva)
        part.rename(output)
    finally:
        part.unlink(missing_ok=True)
        subprocess.run(['docker', 'rm', container], stdout=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('commit', help='full Mesa commit')
    parser.add_argument('output', type=Path)
    parser.add_argument('--libva', help='libva-v4l2-request commit the payload has to contain')
    parser.add_argument('--wait', type=int, default=45, metavar='MINUTES')
    args = parser.parse_args()
    if not SHA.fullmatch(args.commit) or (args.libva and not SHA.fullmatch(args.libva)):
        parser.error('full 40-character commits are required')
    try:
        fetch(args.commit, args.libva, args.output, args.wait * 60)
    except Unavailable as reason:
        print(f'::notice::Building the Flatpak GL extension from source: {reason}')
        return
    print(f'Using the shared Flatpak GL build of Mesa {args.commit}')


if __name__ == '__main__':
    main()
