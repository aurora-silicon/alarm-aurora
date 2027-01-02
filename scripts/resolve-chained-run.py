#!/usr/bin/env python3
"""Resolve inputs for opt-in workflow_run chaining in alarm-aurora.

Three subcommands:
- `images`: given a completed `publish.yml` run, check whether its `release` job
  actually published a new non-draft `testing-*` snapshot (skipping unchanged,
  dry-run, or request-builds-only runs) and resolve that exact release tag for
  building all three ALARM image variants (`arch-kde`, `arch-gnome`,
  `arch-minimal`) in parallel.
- `payload`: given a completed `images.yml` run, verify it was not an Edge image
  build and list the non-expired `*-candidate` profiles produced by that run so
  `publish-payload.yml` publishes only the built variants in parallel.
- `nightly`: for the daily schedule (the Nightly channel), resolve the newest
  published `testing-*` snapshot and the image variants that have no
  `payload-<profile>-*` release published since it. Nothing new means no build.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True

PROFILES = ('arch-kde', 'arch-gnome', 'arch-minimal')
TAG_RE = re.compile(r'^testing-[A-Za-z0-9._-]+$')
EDGE_STEP_NAME = 'Authenticate the Edge overlay and base the image installs from'


def _parse_ts(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)


def _with_per_page(path, per_page=100):
    if 'per_page=' in path:
        return path
    sep = '&' if '?' in path else '?'
    return f'{path}{sep}per_page={per_page}'


def _gh_paginate(path, key=None):
    gh = Path(__file__).resolve().parent / 'gh-retry'
    cmd = [str(gh) if gh.is_file() else 'gh', 'api', '--paginate', '--slurp', _with_per_page(path)]
    pages = json.loads(subprocess.check_output(cmd, text=True))
    items = []
    for page in pages:
        if key is not None:
            items.extend(page.get(key) or [])
        elif isinstance(page, list):
            items.extend(page)
        else:
            items.append(page)
    return items


def resolve_images(jobs, releases, head_sha):
    release_jobs = [job for job in jobs if job.get('name') == 'release']
    if not release_jobs or release_jobs[0].get('conclusion') != 'success':
        return {
            'should_build': False,
            'profiles': [],
            'release_tag': '',
            'reason': 'publish run did not complete the release job (unchanged, missing, or dry-run)',
        }
    release_job = release_jobs[0]
    started = _parse_ts(release_job.get('started_at'))
    completed = _parse_ts(release_job.get('completed_at'))
    if started is None or completed is None:
        raise ValueError('release job is missing timestamps')
    low = started - timedelta(seconds=30)
    high = completed + timedelta(seconds=120)
    matches = []
    for release in releases:
        if release.get('draft'):
            continue
        tag = release.get('tag_name') or ''
        if not TAG_RE.fullmatch(tag):
            continue
        if release.get('target_commitish') != head_sha:
            continue
        published = _parse_ts(release.get('published_at'))
        if published is None or not (low <= published <= high):
            continue
        matches.append((published, tag))
    if not matches:
        raise ValueError(
            f'release job succeeded for {head_sha} ({started.isoformat()}..{completed.isoformat()}) '
            'but no matching published testing-* release was found'
        )
    matches.sort(reverse=True)
    tag = matches[0][1]
    return {
        'should_build': True,
        'profiles': list(PROFILES),
        'release_tag': tag,
        'reason': f'resolved published ALARM snapshot {tag} for {len(PROFILES)} image variants',
    }


def resolve_payloads(jobs, artifacts):
    for job in jobs:
        for step in job.get('steps') or []:
            if step.get('name') == EDGE_STEP_NAME and step.get('conclusion') == 'success':
                return {
                    'should_publish': False,
                    'profiles': [],
                    'reason': 'Edge image run uses Edge train adoption rather than automatic plain payload publication',
                }
    available = {
        artifact.get('name')
        for artifact in artifacts
        if not artifact.get('expired')
    }
    profiles = [profile for profile in PROFILES if f'{profile}-candidate' in available]
    if not profiles:
        return {
            'should_publish': False,
            'profiles': [],
            'reason': 'image run produced no non-expired candidate artifacts',
        }
    return {
        'should_publish': True,
        'profiles': profiles,
        'reason': f'resolved {len(profiles)} candidate profile(s): {", ".join(profiles)}',
    }


PAYLOAD_RE = re.compile(r'^payload-(arch-(?:kde|gnome|minimal))-[0-9]+(?:-.+)?$')


def resolve_nightly(releases):
    snapshots = []
    for release in releases:
        tag = release.get('tag_name') or ''
        published = _parse_ts(release.get('published_at'))
        if release.get('draft') or published is None or not TAG_RE.fullmatch(tag):
            continue
        snapshots.append((published, tag))
    if not snapshots:
        return {'should_build': False, 'profiles': [], 'release_tag': '',
                'reason': 'no published testing-* snapshot'}
    published, tag = max(snapshots)
    built = set()
    for release in releases:
        match = PAYLOAD_RE.fullmatch(release.get('tag_name') or '')
        when = _parse_ts(release.get('published_at'))
        if match and not release.get('draft') and when is not None and when >= published:
            built.add(match[1])
    profiles = [profile for profile in PROFILES if profile not in built]
    if not profiles:
        return {'should_build': False, 'profiles': [], 'release_tag': tag,
                'reason': f'every image variant already has a payload since {tag}'}
    return {'should_build': True, 'profiles': profiles, 'release_tag': tag,
            'reason': f'nightly: {tag} for {", ".join(profiles)}'}


def _write_outputs(path, values):
    if not path:
        return
    with Path(path).open('a') as stream:
        for key, value in values.items():
            stream.write(f'{key}={value}\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='mode', required=True)

    p_img = sub.add_parser('images')
    p_img.add_argument('--repository', required=True)
    p_img.add_argument('--run-id', required=True)
    p_img.add_argument('--head-sha', required=True)
    p_img.add_argument('--github-output', type=Path, default=None)

    p_night = sub.add_parser('nightly')
    p_night.add_argument('--repository', required=True)
    p_night.add_argument('--github-output', type=Path, default=None)

    p_pay = sub.add_parser('payload')
    p_pay.add_argument('--repository', required=True)
    p_pay.add_argument('--run-id', required=True)
    p_pay.add_argument('--github-output', type=Path, default=None)

    args = parser.parse_args(argv)
    if args.mode == 'nightly':
        result = resolve_nightly(_gh_paginate(f'repos/{args.repository}/releases?per_page=20'))
        _write_outputs(args.github_output, {
            'should-build': 'true' if result['should_build'] else 'false',
            'profiles': json.dumps(result['profiles']),
            'release-tag': result['release_tag'],
            'channel': 'testing',
            'edge-snapshot': '',
        })
        print(f"Nightly images: {result['reason']}")
        return 0
    if not re.fullmatch(r'[0-9]+', args.run_id):
        parser.error('expected a numeric workflow run ID')

    if args.mode == 'images':
        jobs = _gh_paginate(f'repos/{args.repository}/actions/runs/{args.run_id}/jobs', key='jobs')
        releases = _gh_paginate(f'repos/{args.repository}/releases?per_page=20')
        result = resolve_images(jobs, releases, args.head_sha)
        _write_outputs(args.github_output, {
            'should-build': 'true' if result['should_build'] else 'false',
            'profiles': json.dumps(result['profiles']),
            'release-tag': result['release_tag'],
            'channel': 'testing',
            'edge-snapshot': '',
        })
        print(f"Auto-chain images: {result['reason']}")
        return 0

    jobs = _gh_paginate(f'repos/{args.repository}/actions/runs/{args.run_id}/jobs', key='jobs')
    artifacts = _gh_paginate(f'repos/{args.repository}/actions/runs/{args.run_id}/artifacts', key='artifacts')
    result = resolve_payloads(jobs, artifacts)
    _write_outputs(args.github_output, {
        'should-publish': 'true' if result['should_publish'] else 'false',
        'profiles': json.dumps(result['profiles']),
        'image-run': args.run_id,
        'delivery-revision': '',
    })
    print(f"Auto-chain payload: {result['reason']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
