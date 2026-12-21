"""The shared Flatpak GL payload is used only when it is the pinned one."""
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True  # tests here require scripts/ without __pycache__
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('fetch_flatpak_gl', ROOT / 'scripts/fetch-flatpak-gl.py')
gl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gl)

MESA = 'a' * 40
LIBVA = 'b' * 40


def payload(path, mesa=MESA, libva=LIBVA):
    with tarfile.open(path, 'w') as tar:
        for branch in ('25.08', '26.08'):
            for name, commit in (('mesa', mesa), ('libva', libva)):
                data = (commit + '\n').encode()
                member = tarfile.TarInfo(f'repo/aurora-{name}-commit.{branch}')
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))


class Fetch(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / 'out/flatpak-gl.tar'
        self.verified = True

    def run_command(self, *command, timeout=900):
        if command[:2] == ('docker', 'create'):
            return 'container\n'
        if command[:2] == ('docker', 'cp'):
            payload(command[-1])
        elif command[:3] == ('gh', 'attestation', 'verify'):
            self.assertIn('refs/heads/aurora-wip', command)
            if not self.verified:
                raise gl.Unavailable('gh attestation verify failed with status 1')
        return ''

    def fetch(self, commit=MESA, libva=LIBVA):
        with mock.patch.object(gl, 'published', return_value=True), \
                mock.patch.object(gl, 'run', self.run_command), \
                mock.patch.object(gl.subprocess, 'run'):
            gl.fetch(commit, libva, self.output, 0)

    def assert_nothing_left(self):
        self.assertEqual([p.name for p in self.output.parent.iterdir()], [])

    def test_a_verified_payload_is_written(self):
        self.fetch()
        self.assertTrue(self.output.is_file())

    def test_an_unattested_payload_is_dropped(self):
        self.verified = False
        with self.assertRaises(gl.Unavailable):
            self.fetch()
        self.assert_nothing_left()

    def test_another_commit_is_dropped(self):
        for pins in ({'commit': 'c' * 40}, {'libva': 'c' * 40}):
            with self.subTest(pins), self.assertRaises(gl.Unavailable):
                self.fetch(**pins)
            self.assert_nothing_left()

    def test_waits_only_while_the_commit_is_building(self):
        naps = []
        with mock.patch.object(gl, 'published', side_effect=[False, False, True]), \
                mock.patch.object(gl, 'building', return_value=True):
            gl.wait_until_published(MESA, 600, naps.append, lambda: 0)
        self.assertEqual(len(naps), 2)
        with mock.patch.object(gl, 'published', return_value=False), \
                mock.patch.object(gl, 'building', return_value=False), \
                self.assertRaises(gl.Unavailable):
            gl.wait_until_published(MESA, 600, naps.append, lambda: 0)
        self.assertEqual(len(naps), 2)

    def test_a_run_that_is_still_planning_counts_as_building(self):
        def building(jobs):
            answers = iter((json.dumps({'workflow_runs': [{'id': 1, 'event': 'schedule'}]}),
                            json.dumps({'jobs': jobs}), json.dumps({'workflow_runs': []})))
            with mock.patch.object(gl, 'run', lambda *_: next(answers)):
                return gl.building(MESA)
        planned = {'name': 'plan', 'status': 'completed'}
        self.assertTrue(building([]))
        self.assertTrue(building([{'name': 'plan', 'status': 'queued'}]))
        self.assertTrue(building([planned, {'name': f'build ({MESA})', 'status': 'in_progress'}]))
        self.assertFalse(building([planned, {'name': f'build ({LIBVA})', 'status': 'in_progress'}]))

    def test_the_wait_has_a_limit(self):
        clock = iter((0, 30, 60, 90))
        with mock.patch.object(gl, 'published', return_value=False), \
                mock.patch.object(gl, 'building', return_value=True), \
                self.assertRaisesRegex(gl.Unavailable, 'still running'):
            gl.wait_until_published(MESA, 60, lambda _: None, lambda: next(clock))


class Pins(unittest.TestCase):
    def test_the_workflow_reads_the_libva_pin(self):
        script = (ROOT / 'packages/aurora-flatpak-gl/build-extension.sh').read_text()
        self.assertEqual(len(re.findall(r'^libva_commit=.*:-([0-9a-f]{40})}$', script, re.M)), 1)


if __name__ == '__main__':
    unittest.main()
