import importlib.util
from pathlib import Path
import unittest

import yaml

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


if __name__ == '__main__':
    unittest.main()
