import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import yaml

sys.dont_write_bytecode = True  # scripts/ is scanned with bash -n in CI

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
WORKFLOWS = ROOT / '.github/workflows'

spec = importlib.util.spec_from_file_location('resolve_chained_run', SCRIPTS / 'resolve-chained-run.py')
resolver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resolver)


class AlarmAutoChainTests(unittest.TestCase):
    def test_resolve_images_skips_when_release_job_did_not_succeed(self):
        for jobs in (
            [],
            [{'name': 'plan', 'conclusion': 'success'}, {'name': 'release', 'conclusion': 'skipped'}],
            [{'name': 'sign-dry-run', 'conclusion': 'success'}],
        ):
            result = resolver.resolve_images(jobs, [], 'a' * 40)
            self.assertFalse(result['should_build'])
            self.assertEqual(result['profiles'], [])
            self.assertEqual(result['release_tag'], '')

    def test_resolve_images_picks_published_release_in_window(self):
        sha = '94798f987720c1341f0b800dff6057c0de3f643e'
        jobs = [{
            'name': 'release',
            'conclusion': 'success',
            'started_at': '2026-12-19T05:16:28Z',
            'completed_at': '2026-12-19T05:23:16Z',
        }]
        releases = [
            {'tag_name': 'testing-20261219.3', 'draft': True, 'target_commitish': sha,
             'published_at': '2026-12-19T05:23:14Z'},
            {'tag_name': 'testing-20261219.1', 'draft': False, 'target_commitish': sha,
             'published_at': '2026-12-19T02:00:00Z'},
            {'tag_name': 'testing-20261219.2', 'draft': False, 'target_commitish': sha,
             'published_at': '2026-12-19T05:23:13Z'},
            {'tag_name': 'payload-arch-kde-123', 'draft': False, 'target_commitish': sha,
             'published_at': '2026-12-19T05:23:14Z'},
        ]
        result = resolver.resolve_images(jobs, releases, sha)
        self.assertTrue(result['should_build'])
        self.assertEqual(result['release_tag'], 'testing-20261219.2')
        self.assertEqual(result['profiles'], ['arch-kde', 'arch-gnome', 'arch-minimal'])

    def test_resolve_images_fails_loudly_if_release_succeeded_without_matching_tag(self):
        jobs = [{
            'name': 'release',
            'conclusion': 'success',
            'started_at': '2026-12-19T05:16:28Z',
            'completed_at': '2026-12-19T05:23:16Z',
        }]
        with self.assertRaisesRegex(ValueError, 'no matching published testing-\\* release'):
            resolver.resolve_images(jobs, [], 'a' * 40)

    def test_resolve_payloads_publishes_built_non_expired_profiles_in_order(self):
        jobs = [{'name': 'image (arch-kde)', 'steps': [
            {'name': resolver.EDGE_STEP_NAME, 'conclusion': 'skipped'},
        ]}]
        artifacts = [
            {'name': 'arch-minimal-candidate', 'expired': False},
            {'name': 'arch-kde-candidate', 'expired': False},
            {'name': 'arch-gnome-candidate', 'expired': True},
        ]
        result = resolver.resolve_payloads(jobs, artifacts)
        self.assertTrue(result['should_publish'])
        self.assertEqual(result['profiles'], ['arch-kde', 'arch-minimal'])

    def test_resolve_payloads_skips_edge_images_and_empty_runs(self):
        edge_jobs = [{'name': 'image (arch-kde)', 'steps': [
            {'name': resolver.EDGE_STEP_NAME, 'conclusion': 'success'},
        ]}]
        artifacts = [{'name': 'arch-kde-candidate', 'expired': False}]
        edge_result = resolver.resolve_payloads(edge_jobs, artifacts)
        self.assertFalse(edge_result['should_publish'])
        self.assertEqual(edge_result['profiles'], [])

        empty_result = resolver.resolve_payloads([], [])
        self.assertFalse(empty_result['should_publish'])
        self.assertEqual(empty_result['profiles'], [])

    def test_workflows_guard_auto_chaining_with_opt_in_var_and_preserve_dispatch(self):
        images = yaml.load((WORKFLOWS / 'images.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(images['on']['workflow_run']['workflows'], ['Publish signed ALARM testing snapshot'])
        self.assertEqual(images['on']['workflow_run']['branches'], ['main'])
        self.assertIn('profile', images['on']['workflow_dispatch']['inputs'])
        self.assertIn('release-tag', images['on']['workflow_dispatch']['inputs'])
        self.assertIn("vars.AUTO_BUILD_IMAGES == 'true'", images['jobs']['resolve']['if'])
        self.assertIn("github.event.workflow_run.head_branch == 'main'", images['jobs']['resolve']['if'])

        payload = yaml.load((WORKFLOWS / 'publish-payload.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(payload['on']['workflow_run']['workflows'], ['Native Aurora Alarm images'])
        self.assertEqual(payload['on']['workflow_run']['branches'], ['main'])
        self.assertIn('profile', payload['on']['workflow_dispatch']['inputs'])
        self.assertIn('image-run', payload['on']['workflow_dispatch']['inputs'])
        self.assertIn("vars.AUTO_BUILD_IMAGES == 'true'", payload['jobs']['resolve']['if'])
        self.assertIn("github.event.workflow_run.head_branch == 'main'", payload['jobs']['resolve']['if'])

    def test_only_runs_of_this_repository_start_or_queue_a_publication(self):
        # The repository and the event of the finished run count, not only its branch.
        # The group matters too: a waiting run is cancelled when another one arrives.
        publish = yaml.load((WORKFLOWS / 'publish.yml').read_text(), Loader=yaml.BaseLoader)
        for gate in (publish['concurrency']['group'], publish['jobs']['plan']['if']):
            self.assertIn('github.event.workflow_run.head_repository.full_name == github.repository', gate)
            self.assertIn("github.event.workflow_run.event != 'pull_request'", gate)

    def test_resolve_nightly_builds_variants_without_a_payload_since_the_newest_snapshot(self):
        releases = [
            {'tag_name': 'testing-20261220.1', 'published_at': '2026-12-20T02:00:20Z'},
            {'tag_name': 'testing-20261219.9', 'published_at': '2026-12-19T23:17:29Z'},
            {'tag_name': 'testing-20261221.1', 'published_at': '2026-12-21T01:00:00Z', 'draft': True},
            {'tag_name': 'payload-arch-kde-50568051113', 'published_at': '2026-12-20T02:12:00Z'},
            {'tag_name': 'payload-arch-gnome-50554945805', 'published_at': '2026-12-19T23:57:08Z'},
        ]
        result = resolver.resolve_nightly(releases)
        self.assertTrue(result['should_build'])
        self.assertEqual(result['release_tag'], 'testing-20261220.1')
        self.assertEqual(result['profiles'], ['arch-gnome', 'arch-minimal'])

    def test_resolve_nightly_skips_when_every_variant_is_current_or_no_snapshot(self):
        releases = [{'tag_name': 'testing-20261220.1', 'published_at': '2026-12-20T02:00:20Z'}] + [
            {'tag_name': f'payload-{p}-1', 'published_at': '2026-12-20T03:00:00Z'} for p in resolver.PROFILES]
        self.assertFalse(resolver.resolve_nightly(releases)['should_build'])
        self.assertFalse(resolver.resolve_nightly([])['should_build'])

    def test_nightly_schedule_builds_and_publishes_without_the_opt_in_var(self):
        images = yaml.load((WORKFLOWS / 'images.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(len(images['on']['schedule']), 1)
        self.assertIn("github.event_name == 'schedule' && github.ref == 'refs/heads/main'",
                      images['jobs']['resolve']['if'])
        self.assertIn('resolve-chained-run.py nightly', (WORKFLOWS / 'images.yml').read_text())
        payload = yaml.load((WORKFLOWS / 'publish-payload.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertIn("github.event.workflow_run.event == 'schedule'", payload['jobs']['resolve']['if'])

    def test_resolve_images_handles_more_than_30_jobs(self):
        sha = '94798f987720c1341f0b800dff6057c0de3f643e'
        jobs = [{'name': f'build-pkg-{i}', 'conclusion': 'success'} for i in range(45)]
        jobs.append({
            'name': 'release',
            'conclusion': 'success',
            'started_at': '2026-12-19T05:16:28Z',
            'completed_at': '2026-12-19T05:23:16Z',
        })
        releases = [{
            'tag_name': 'testing-20261219.4',
            'draft': False,
            'target_commitish': sha,
            'published_at': '2026-12-19T05:23:10Z',
        }]
        result = resolver.resolve_images(jobs, releases, sha)
        self.assertTrue(result['should_build'])
        self.assertEqual(result['release_tag'], 'testing-20261219.4')

    def test_main_paginates_jobs_artifacts_and_releases_across_pages(self):
        sha = '94798f987720c1341f0b800dff6057c0de3f643e'
        calls = []

        def fake_check_output(cmd, text=True):
            calls.append(cmd)
            path = cmd[-1]
            if '/jobs?' in path:
                return json.dumps([
                    {'jobs': [{'name': f'pkg-{i}', 'conclusion': 'success'} for i in range(100)]},
                    {'jobs': [{
                        'name': 'release',
                        'conclusion': 'success',
                        'started_at': '2026-12-19T05:16:28Z',
                        'completed_at': '2026-12-19T05:23:16Z',
                    }]},
                ])
            if '/releases?' in path:
                return json.dumps([
                    [{'tag_name': f'old-{i}', 'draft': False, 'target_commitish': '0' * 40,
                      'published_at': '2026-12-01T00:00:00Z'} for i in range(100)],
                    [{'tag_name': 'testing-20261219.9', 'draft': False, 'target_commitish': sha,
                      'published_at': '2026-12-19T05:23:12Z'}],
                ])
            if '/artifacts?' in path:
                return json.dumps([
                    {'artifacts': [{'name': f'log-{i}', 'expired': False} for i in range(100)]},
                    {'artifacts': [{'name': 'arch-kde-candidate', 'expired': False}]},
                ])
            raise AssertionError(f'unexpected gh api call: {cmd}')

        with tempfile.TemporaryDirectory() as tmpdir:
            out_img = Path(tmpdir) / 'img.out'
            out_pay = Path(tmpdir) / 'pay.out'
            with mock.patch.object(resolver.subprocess, 'check_output', side_effect=fake_check_output):
                rc_img = resolver.main([
                    'images', '--repository', 'aurora-silicon/alarm-aurora',
                    '--run-id', '12345', '--head-sha', sha, '--github-output', str(out_img),
                ])
                rc_pay = resolver.main([
                    'payload', '--repository', 'aurora-silicon/alarm-aurora',
                    '--run-id', '67890', '--github-output', str(out_pay),
                ])
            self.assertEqual(rc_img, 0)
            self.assertEqual(rc_pay, 0)
            img_text = out_img.read_text()
            self.assertIn('should-build=true\n', img_text)
            self.assertIn('release-tag=testing-20261219.9\n', img_text)
            pay_text = out_pay.read_text()
            self.assertIn('should-publish=true\n', pay_text)
            self.assertIn('profiles=["arch-kde"]\n', pay_text)

        self.assertEqual(len(calls), 4)
        for cmd in calls:
            self.assertIn('--paginate', cmd)
            self.assertIn('--slurp', cmd)
            expected = 'per_page=20' if '/releases?' in cmd[-1] else 'per_page=100'
            self.assertIn(expected, cmd[-1])

    def test_loading_resolver_leaves_no_scripts_pycache(self):
        self.assertFalse((SCRIPTS / '__pycache__').exists())


if __name__ == '__main__':
    unittest.main()
