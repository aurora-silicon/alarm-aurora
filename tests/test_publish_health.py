"""Publish health monitoring and Stable release-tag gate tests."""
import base64
import datetime
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True  # scripts/ is scanned with bash -n in CI


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


health = load_module('check_publish_health', 'scripts/check-publish-health.py')
site = load_module('channel_site_stable', 'scripts/channel-site.py')
NOW = datetime.datetime(2026, 12, 1, 20, 0, 0, tzinfo=datetime.timezone.utc)


class PublishHealthTests(unittest.TestCase):
    def _run(self, conclusion, *, run_id=100, updated='2026-12-01T19:00:00Z', event='schedule'):
        return {
            'id': run_id,
            'status': 'completed',
            'conclusion': conclusion,
            'event': event,
            'updated_at': updated,
            'html_url': f'https://github.com/aurora-silicon/alarm-aurora/actions/runs/{run_id}',
        }

    def test_healthy_publish_and_current_testing_channel_pass(self):
        problems = health.evaluate(
            runs=[self._run('success')],
            testing_channel={'tag': 'testing-20261201.1', 'commit': 'a' * 40, 'deployed_at': '2026-12-01T19:10:00Z'},
            latest_packaging={'sha': 'a' * 40, 'date': '2026-12-01T18:00:00Z', 'path': 'sources.json'},
            now=NOW,
            track_sources='true',
            auto_publish_testing='true',
            auto_deploy_testing='true',
        )
        self.assertEqual(problems, [])

    def test_failed_or_skipped_publish_run_turns_red(self):
        for conclusion in ('failure', 'skipped', 'cancelled', 'timed_out'):
            with self.subTest(conclusion=conclusion):
                problems = health.evaluate(
                    runs=[
                        self._run('success', run_id=99, updated='2026-12-01T12:00:00Z'),
                        self._run(conclusion, run_id=100, updated='2026-12-01T19:00:00Z'),
                    ],
                    testing_channel={'tag': 'testing-20261201.1', 'commit': 'a' * 40, 'deployed_at': '2026-12-01T12:05:00Z'},
                    latest_packaging={'sha': 'a' * 40, 'date': '2026-12-01T11:00:00Z', 'path': 'sources.json'},
                    now=NOW,
                )
                self.assertEqual(len(problems), 1)
                self.assertIn(conclusion, problems[0])
                self.assertIn('runs/100', problems[0])

    def test_no_completed_publish_run_turns_red(self):
        problems = health.evaluate(
            runs=[{'id': 1, 'status': 'in_progress', 'conclusion': None}],
            testing_channel={'tag': 'testing-20261201.1', 'commit': 'a' * 40, 'deployed_at': '2026-12-01T19:00:00Z'},
            latest_packaging={'sha': 'a' * 40, 'date': '2026-12-01T18:00:00Z', 'path': 'sources.json'},
            now=NOW,
        )
        self.assertTrue(any('No completed publish.yml run' in item for item in problems))

    def test_stale_testing_channel_behind_main_packaging_commit_turns_red(self):
        problems = health.evaluate(
            runs=[self._run('success')],
            testing_channel={'tag': 'testing-20261129.1', 'commit': 'a' * 40, 'deployed_at': '2026-11-29T18:00:00Z'},
            latest_packaging={'sha': 'b' * 40, 'date': '2026-11-30T10:00:00Z', 'path': 'packages'},
            now=NOW,
            max_stale_hours=24.0,
            snapshot_includes_packaging=False,
        )
        self.assertEqual(len(problems), 1)
        self.assertIn('testing-20261129.1', problems[0])
        self.assertIn('b' * 12, problems[0])

    def test_redeployed_older_snapshot_still_turns_red_when_missing_packaging_commit(self):
        problems = health.evaluate(
            runs=[self._run('success')],
            testing_channel={'tag': 'testing-20261128.1', 'commit': 'a' * 40, 'deployed_at': '2026-12-01T19:50:00Z'},
            latest_packaging={'sha': 'b' * 40, 'date': '2026-11-29T09:00:00Z', 'path': 'sources.json'},
            now=NOW,
            max_stale_hours=24.0,
            snapshot_includes_packaging=False,
        )
        self.assertEqual(len(problems), 1)
        self.assertIn('does not include main packaging commit', problems[0])
        self.assertIn('b' * 12, problems[0])

    def test_snapshot_at_later_commit_including_packaging_commit_is_ok(self):
        problems = health.evaluate(
            runs=[self._run('success')],
            testing_channel={'tag': 'testing-20261201.1', 'commit': 'c' * 40, 'deployed_at': '2026-12-01T19:00:00Z'},
            latest_packaging={'sha': 'b' * 40, 'date': '2026-11-29T09:00:00Z', 'path': 'sources.json'},
            now=NOW,
            max_stale_hours=24.0,
            snapshot_includes_packaging=True,
        )
        self.assertEqual(problems, [])

    def test_recent_unshipped_commit_within_grace_window_is_ok(self):
        problems = health.evaluate(
            runs=[self._run('success')],
            testing_channel={'tag': 'testing-20261201.1', 'commit': 'a' * 40, 'deployed_at': '2026-12-01T14:00:00Z'},
            latest_packaging={'sha': 'b' * 40, 'date': '2026-12-01T18:00:00Z', 'path': 'sources.json'},
            now=NOW,
            max_stale_hours=24.0,
            snapshot_includes_packaging=False,
        )
        self.assertEqual(problems, [])

    def test_live_tracker_without_auto_publish_or_deploy_turns_red(self):
        problems = health.evaluate(
            runs=[self._run('success')],
            testing_channel={'tag': 'testing-20261201.1', 'commit': 'a' * 40, 'deployed_at': '2026-12-01T19:00:00Z'},
            latest_packaging={'sha': 'a' * 40, 'date': '2026-12-01T18:00:00Z', 'path': 'sources.json'},
            now=NOW,
            track_sources='true',
            auto_publish_testing='false',
            auto_deploy_testing='false',
        )
        self.assertEqual(len(problems), 2)
        self.assertTrue(any('AUTO_PUBLISH_TESTING' in item for item in problems))
        self.assertTrue(any('AUTO_DEPLOY_TESTING' in item for item in problems))

    def test_workflow_wires_publish_health_strict_on_schedule_and_warn_only_on_pr(self):
        workflow = (ROOT / '.github/workflows/track-sources.yml').read_text()
        self.assertIn('publish-health:', workflow)
        self.assertIn('scripts/check-publish-health.py', workflow)
        self.assertIn('if [[ $EVENT == pull_request ]]; then', workflow)
        self.assertIn('--warn-only', workflow)


class StableReleaseTagGateTests(unittest.TestCase):
    def _api(self, *, kernel_commit, aura_commit, kernel_refs, aura_refs, tag_objects=None):
        tag_objects = tag_objects or {}
        sources = {
            'kernel-aurora': {
                'repository': 'https://github.com/aurora-silicon/linux',
                'commit': kernel_commit,
            },
            'aura': {
                'repository': 'https://github.com/aurora-silicon/aura',
                'commit': aura_commit,
            },
        }
        encoded = base64.b64encode(json.dumps(sources).encode()).decode()

        def fake_api(endpoint):
            if endpoint.startswith('repos/aurora-silicon/alarm-aurora/contents/sources.json?ref='):
                return {'content': encoded}
            if endpoint == 'repos/aurora-silicon/linux/git/matching-refs/tags/aurora-stable/v':
                return kernel_refs
            if endpoint == 'repos/aurora-silicon/aura/git/matching-refs/tags/v':
                return aura_refs
            if endpoint in tag_objects:
                return tag_objects[endpoint]
            raise AssertionError(f'unexpected endpoint: {endpoint}')

        return fake_api

    def test_accepts_annotated_and_lightweight_release_tags(self):
        k_sha, a_sha, tag_sha = '1' * 40, '2' * 40, '3' * 40
        api = self._api(
            kernel_commit=k_sha,
            aura_commit=a_sha,
            kernel_refs=[{'ref': 'refs/tags/aurora-stable/v7.3.0', 'object': {'type': 'tag', 'sha': tag_sha}}],
            aura_refs=[{'ref': 'refs/tags/v1.0.0b18', 'object': {'type': 'commit', 'sha': a_sha}}],
            tag_objects={
                f'repos/aurora-silicon/linux/git/tags/{tag_sha}': {'object': {'type': 'commit', 'sha': k_sha}},
            },
        )
        matched = site.verify_stable_release_tags('aurora-silicon/alarm-aurora', '9' * 40, api=api)
        self.assertEqual(matched, {'kernel-aurora': 'aurora-stable/v7.3.0', 'aura': 'v1.0.0b18'})

    def test_refuses_untagged_kernel_tip(self):
        k_sha, a_sha = '1' * 40, '2' * 40
        api = self._api(
            kernel_commit=k_sha,
            aura_commit=a_sha,
            kernel_refs=[{'ref': 'refs/tags/aurora-stable/v7.3.0', 'object': {'type': 'commit', 'sha': 'f' * 40}}],
            aura_refs=[{'ref': 'refs/tags/v1.0.0b18', 'object': {'type': 'commit', 'sha': a_sha}}],
        )
        with self.assertRaisesRegex(SystemExit, 'kernel-aurora.*aurora-stable/v'):
            site.verify_stable_release_tags('aurora-silicon/alarm-aurora', '9' * 40, api=api)

    def test_refuses_untagged_aura_tip(self):
        k_sha, a_sha = '1' * 40, '2' * 40
        api = self._api(
            kernel_commit=k_sha,
            aura_commit=a_sha,
            kernel_refs=[{'ref': 'refs/tags/aurora-stable/v7.3.0', 'object': {'type': 'commit', 'sha': k_sha}}],
            aura_refs=[{'ref': 'refs/tags/v1.0.0b17', 'object': {'type': 'commit', 'sha': 'e' * 40}}],
        )
        with self.assertRaisesRegex(SystemExit, 'aura.*v\\*'):
            site.verify_stable_release_tags('aurora-silicon/alarm-aurora', '9' * 40, api=api)

    def test_refuses_when_upstream_has_no_release_tags_yet(self):
        k_sha, a_sha = '1' * 40, '2' * 40
        api = self._api(
            kernel_commit=k_sha,
            aura_commit=a_sha,
            kernel_refs=[],
            aura_refs=[{'ref': 'refs/tags/v1.0.0b18', 'object': {'type': 'commit', 'sha': a_sha}}],
        )
        with self.assertRaisesRegex(SystemExit, 'kernel-aurora.*aurora-stable/v'):
            site.verify_stable_release_tags('aurora-silicon/alarm-aurora', '9' * 40, api=api)

    def test_deploy_snapshot_sequences_stable_release_tag_gate_behind_repo_variable(self):
        workflow = (ROOT / '.github/workflows/deploy-snapshot.yml').read_text()
        self.assertIn("vars.STABLE_REQUIRE_RELEASE_TAGS || 'false'", workflow)
        self.assertIn('if [[ $CHANNEL == stable && $REQUIRE_RELEASE_TAGS != true ]]; then', workflow)
        self.assertIn('--allow-untagged-stable', workflow)


if __name__ == '__main__':
    unittest.main()
