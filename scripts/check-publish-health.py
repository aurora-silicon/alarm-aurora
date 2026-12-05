#!/usr/bin/env python3
"""Verify that ALARM testing snapshot publication is healthy and current.

Runs from track-sources.yml so a failed, skipped, or stalled publish.yml run
turns the tracker workflow red instead of silently serving stale packages.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'scripts'))
import updatelib as lib  # noqa: E402

PUBLISH_WORKFLOW = 'publish.yml'
WATCHED_PATHS = ('sources.json', 'packages')
DEFAULT_MAX_STALE_HOURS = 24.0


def parse_timestamp(value):
    return datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))


def _latest_packaging_commit(repository, *, api=lib.gh_api):
    """Newest commit on main touching sources.json or packages/."""
    newest = None
    for path in WATCHED_PATHS:
        encoded = urllib.parse.quote(path, safe='')
        commits = api(f'repos/{repository}/commits?sha=main&path={encoded}&per_page=1')
        if not commits:
            continue
        item = commits[0]
        stamp = item['commit']['committer']['date']
        if newest is None or parse_timestamp(stamp) > parse_timestamp(newest['date']):
            newest = {'sha': item['sha'], 'date': stamp, 'path': path}
    return newest


def _latest_publish_runs(repository, *, api=lib.gh_api):
    data = api(f'repos/{repository}/actions/workflows/{PUBLISH_WORKFLOW}/runs?branch=main&per_page=20')
    return data.get('workflow_runs', [])


def _live_testing_channel(repository, *, api=lib.gh_api):
    try:
        state = lib.load_channels(ROOT, repository)
    except Exception as error:
        return None, f'could not read channels.json on the channels branch: {error}'
    return state.get('channels', {}).get('testing'), None


def _snapshot_includes_commit(repository, packaging_sha, deployed_commit, *, api=lib.gh_api):
    """True when `deployed_commit` contains `packaging_sha` in git ancestry."""
    if not deployed_commit:
        return False
    if deployed_commit == packaging_sha:
        return True
    base = urllib.parse.quote(packaging_sha, safe='')
    head = urllib.parse.quote(deployed_commit, safe='')
    data = api(f'repos/{repository}/compare/{base}...{head}')
    return data.get('status') in ('identical', 'ahead')


def evaluate(
    *,
    runs,
    testing_channel,
    latest_packaging,
    now,
    max_stale_hours=DEFAULT_MAX_STALE_HOURS,
    track_sources='',
    auto_publish_testing='',
    auto_deploy_testing='',
    channel_error=None,
    snapshot_includes_packaging=None,
):
    """Return a list of human-readable health problems (empty when healthy)."""
    problems = []

    if track_sources == 'true':
        if auto_publish_testing != 'true':
            problems.append(
                'TRACK_SOURCES is enabled while AUTO_PUBLISH_TESTING is not true; '
                'tracked updates will merge without publishing testing snapshots.'
            )
        if auto_deploy_testing != 'true':
            problems.append(
                'TRACK_SOURCES is enabled while AUTO_DEPLOY_TESTING is not true; '
                'published testing snapshots will not deploy to the live testing feed.'
            )

    completed = [run for run in runs if run.get('status') == 'completed']
    completed.sort(
        key=lambda run: (run.get('updated_at') or run.get('created_at') or '', run.get('id', 0)),
        reverse=True,
    )
    if not completed:
        problems.append(f'No completed {PUBLISH_WORKFLOW} run found on main.')
    else:
        latest = completed[0]
        conclusion = latest.get('conclusion') or 'unknown'
        if conclusion != 'success':
            url = latest.get('html_url') or f'run {latest.get("id")}'
            event = latest.get('event') or 'unknown'
            when = latest.get('updated_at') or latest.get('created_at') or 'unknown time'
            problems.append(
                f'Latest completed {PUBLISH_WORKFLOW} run on main ended with '
                f'`{conclusion}` (event `{event}`, at {when}): {url}'
            )

    if channel_error:
        problems.append(channel_error)
    elif latest_packaging is not None:
        commit_time = parse_timestamp(latest_packaging['date'])
        age_hours = (now - commit_time).total_seconds() / 3600.0
        if not testing_channel:
            if age_hours >= max_stale_hours:
                problems.append(
                    f'No testing channel deployment is recorded while main has '
                    f'packaging commit `{latest_packaging["sha"][:12]}` from '
                    f'{latest_packaging["date"]} ({age_hours:.1f} h old).'
                )
        else:
            deployed_commit = testing_channel.get('commit', '')
            deployed_at = testing_channel.get('deployed_at', 'unknown')
            tag = testing_channel.get('tag', '(unknown)')
            if deployed_commit == latest_packaging['sha']:
                included = True
            elif snapshot_includes_packaging is not None:
                included = bool(snapshot_includes_packaging)
            else:
                included = False
            if not included and age_hours >= max_stale_hours:
                problems.append(
                    f'Live testing feed (`{tag}`, commit `{deployed_commit[:12] or "unknown"}`, '
                    f'deployed {deployed_at}) does not include main packaging commit '
                    f'`{latest_packaging["sha"][:12]}` ({latest_packaging["date"]}, '
                    f'{age_hours:.1f} h old; limit {max_stale_hours:.0f} h).'
                )

    return problems


def render_report(repository, problems, testing_channel, latest_packaging):
    lines = ['## ALARM testing publish health', '']
    if testing_channel:
        lines.append(
            f'- Live testing snapshot: `{testing_channel.get("tag", "(none)")}` '
            f'(commit `{str(testing_channel.get("commit", ""))[:12]}`, '
            f'deployed {testing_channel.get("deployed_at", "unknown")})'
        )
    else:
        lines.append('- Live testing snapshot: `(none recorded)`')
    if latest_packaging:
        lines.append(
            f'- Latest main packaging commit: `{latest_packaging["sha"][:12]}` '
            f'({latest_packaging["date"]}, via `{latest_packaging["path"]}`)'
        )
    lines.append('')
    if not problems:
        lines.append(f'Status: **OK** (`{repository}` testing publication is healthy).')
    else:
        lines.append(f'Status: **RED** ({len(problems)} issue(s) detected):')
        lines.append('')
        for problem in problems:
            lines.append(f'- {problem}')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', default=os.environ.get('GITHUB_REPOSITORY', ''))
    parser.add_argument('--max-stale-hours', type=float, default=DEFAULT_MAX_STALE_HOURS)
    parser.add_argument('--track-sources', default=os.environ.get('TRACK_SOURCES', ''))
    parser.add_argument('--auto-publish-testing', default=os.environ.get('AUTO_PUBLISH_TESTING', ''))
    parser.add_argument('--auto-deploy-testing', default=os.environ.get('AUTO_DEPLOY_TESTING', ''))
    parser.add_argument('--warn-only', action='store_true',
                        help='Report issues without failing the command (for pull request checks)')
    args = parser.parse_args(argv)

    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', args.repository):
        parser.error('--repository owner/name is required')

    now = datetime.datetime.now(datetime.timezone.utc)
    runs = _latest_publish_runs(args.repository)
    testing_channel, channel_error = _live_testing_channel(args.repository)
    latest_packaging = _latest_packaging_commit(args.repository)
    snapshot_includes = None
    if not channel_error and testing_channel and latest_packaging is not None:
        try:
            snapshot_includes = _snapshot_includes_commit(
                args.repository,
                latest_packaging['sha'],
                testing_channel.get('commit', ''),
            )
        except Exception as error:
            channel_error = (
                f'could not verify whether testing snapshot commit '
                f'`{str(testing_channel.get("commit", ""))[:12]}` includes '
                f'packaging commit `{latest_packaging["sha"][:12]}`: {error}'
            )
    problems = evaluate(
        runs=runs,
        testing_channel=testing_channel,
        latest_packaging=latest_packaging,
        now=now,
        max_stale_hours=args.max_stale_hours,
        track_sources=args.track_sources,
        auto_publish_testing=args.auto_publish_testing,
        auto_deploy_testing=args.auto_deploy_testing,
        channel_error=channel_error,
        snapshot_includes_packaging=snapshot_includes,
    )
    sys.stdout.write(render_report(args.repository, problems, testing_channel, latest_packaging))
    if problems and not args.warn_only:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
