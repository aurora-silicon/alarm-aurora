#!/usr/bin/env python3
"""On main, take over the packages a merged pull request already built.

    reuse-pr-build.py --package NAME [--out out]

Prints `reused=true` when out/ holds the pull request's packages.
Prints `reused=false`, and the reason on stderr, in every other case:
the caller then builds the package as usual.

A build is taken over only if all of this holds:

  - this commit is the merge of a pull request from this repository;
  - the newest successful packages.yml run of that pull request's final head
    holds the package;
  - that run is at most a day old, so it used nearly the same distribution
    packages;
  - every package carries an attestation from that run, made by packages.yml at
    the pull request's test merge;
  - the test merge has exactly the tree of this commit. So the workflow, the
    build scripts, the recipe and every recipe it builds against are the ones
    that were reviewed and merged.

Packages that restore a compiler cache are always built here. A pull request
can write to its own cache, so its objects are not covered by the tree.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = '.github/workflows/packages.yml'
# Keep in step with the "Restore compiler cache" step of packages.yml.
COMPILER_CACHE = frozenset({'linux-aurora', 'mesa-aurora'})
LIMIT = 2_000_000_000
# The distribution's own packages, which a build also uses, are not in the tree.
MAX_AGE = datetime.timedelta(days=1)


class NotReusable(Exception):
    """This package has to be built."""


def gh(*args, binary=False):
    return subprocess.run(['gh', *args], check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          text=not binary, timeout=120).stdout


def api(route):
    return json.loads(gh('api', route))


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def merged_pull(repository, commit):
    for pull in api(f'repos/{repository}/commits/{commit}/pulls'):
        if (pull.get('merged_at') and pull.get('merge_commit_sha') == commit
                and pull['base']['ref'] == 'main' and pull['base']['repo']['full_name'] == repository
                and (pull['head'].get('repo') or {}).get('full_name') == repository):
            return pull
    raise NotReusable('this commit is not the merge of a pull request from this repository')


def newest_run(repository, head):
    runs = api(f'repos/{repository}/actions/workflows/packages.yml/runs'
               f'?event=pull_request&head_sha={head}&per_page=100')['workflow_runs']
    runs = [run for run in runs if run.get('head_sha') == head and run.get('event') == 'pull_request'
            and run.get('path') == WORKFLOW and run.get('status') == 'completed'
            and run.get('conclusion') == 'success'
            and (run.get('head_repository') or {}).get('full_name') == repository]
    if not runs:
        raise NotReusable('the pull request has no successful build of its final commit')
    run = max(runs, key=lambda run: run['id'])
    created = datetime.datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
    if datetime.datetime.now(datetime.timezone.utc) - created > MAX_AGE:
        raise NotReusable("the pull request's build is more than a day old")
    return run


def download(repository, run, name, target):
    artifacts = api(f'repos/{repository}/actions/runs/{run["id"]}/artifacts?name={name}&per_page=100')['artifacts']
    artifacts = [item for item in artifacts if item['name'] == name and not item['expired']]
    if not artifacts:
        raise NotReusable('the pull request did not build this package')
    artifact = max(artifacts, key=lambda item: item['id'])
    data = gh('api', f'repos/{repository}/actions/artifacts/{artifact["id"]}/zip', binary=True)
    if 'sha256:' + hashlib.sha256(data).hexdigest() != artifact.get('digest'):
        raise NotReusable('the artifact does not match its digest')
    archive = target / 'artifact.zip'
    archive.write_bytes(data)
    with zipfile.ZipFile(archive) as entries:
        if sum(entry.file_size for entry in entries.infolist()) > LIMIT:
            raise NotReusable('the artifact is too large')
        # Only the packages; logs and test output stay with the pull request's run.
        for entry in entries.infolist():
            match = re.fullmatch(r'(?:out/)?packages/([A-Za-z0-9][A-Za-z0-9_.+:~-]*\.pkg\.tar\.(?:xz|zst|gz))',
                                 entry.filename)
            if not match or (entry.external_attr >> 16) & 0o170000 == 0o120000:
                continue
            directory = target / 'packages'
            directory.mkdir(exist_ok=True)
            with entries.open(entry) as source, (directory / match[1]).open('xb') as stream:
                shutil.copyfileobj(source, stream)
    archive.unlink()
    files = sorted((target / 'packages').glob('*'))
    if not files:
        raise NotReusable('the artifact holds no package')
    return files


def attested_commit(path, repository, pull, run):
    """The commit GitHub's certificate names as the source of this file's build in `run`."""
    ref = f'refs/pull/{pull["number"]}/merge'
    try:
        verified = json.loads(gh('attestation', 'verify', str(path), '--repo', repository,
                                 '--signer-workflow', f'{repository}/{WORKFLOW}', '--source-ref', ref,
                                 '--limit', '1000', '--format', 'json'))
    except subprocess.SubprocessError as error:
        raise NotReusable(f'{path.name} has no attestation from the pull request') from error
    invocation = re.compile(re.escape(f'https://github.com/{repository}/actions/runs/{run["id"]}/attempts/')
                            + r'[0-9]+')
    commits = set()
    for entry in verified:
        certificate = entry['verificationResult']['signature']['certificate']
        if (certificate.get('sourceRepositoryRef') == ref
                and certificate.get('githubWorkflowTrigger') == 'pull_request'
                and invocation.fullmatch(certificate.get('runInvocationURI') or '')
                and certificate.get('buildSignerDigest') == certificate.get('sourceRepositoryDigest')):
            commits.add(certificate.get('sourceRepositoryDigest'))
    if len(commits) != 1 or not re.fullmatch('[0-9a-f]{40}', next(iter(commits)) or ''):
        raise NotReusable(f'{path.name} has no attestation from the build of the final commit')
    return commits.pop()


def reuse(repository, commit, package, out):
    if package in COMPILER_CACHE:
        raise NotReusable('packages with a compiler cache are always built on main')
    if git(ROOT, 'rev-parse', 'HEAD') != commit:
        raise NotReusable('the checkout is another commit')
    pull = merged_pull(repository, commit)
    run = newest_run(repository, pull['head']['sha'])
    with tempfile.TemporaryDirectory(dir=os.environ.get('RUNNER_TEMP')) as directory:
        files = download(repository, run, 'alarm-' + package, Path(directory))
        sources = {attested_commit(item, repository, pull, run) for item in files}
        if len(sources) != 1:
            raise NotReusable('the packages come from different commits')
        source = sources.pop()
        git(ROOT, 'fetch', '--quiet', '--no-tags', '--depth=1',
            f'https://github.com/{repository}.git', source)
        if git(ROOT, 'rev-parse', source + '^{tree}') != git(ROOT, 'rev-parse', commit + '^{tree}'):
            raise NotReusable('main changed after the pull request was built')
        (out / 'packages').mkdir(parents=True, exist_ok=True)
        for item in files:
            shutil.copyfile(item, out / 'packages' / item.name)
    return run, pull


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--package', required=True)
    parser.add_argument('--out', type=Path, default=ROOT / 'out')
    args = parser.parse_args()
    recipe = ROOT / 'packages' / args.package / 'PKGBUILD'
    if not re.fullmatch('[a-z0-9][a-z0-9._+-]*', args.package) or not recipe.is_file():
        parser.error('unknown package')
    try:
        run, pull = reuse(os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_SHA'], args.package, args.out)
    except (NotReusable, subprocess.SubprocessError, OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        print(f'Building {args.package}: {error}', file=sys.stderr)
        print('reused=false')
        return
    print(f'::notice::{args.package}: reused the build of pull request #{pull["number"]} (run {run["id"]})',
          file=sys.stderr)
    print('reused=true')


if __name__ == '__main__':
    main()
