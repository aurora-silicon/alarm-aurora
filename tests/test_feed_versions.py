"""A changed archive must advance pacman's version at publish and deploy time."""
import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tracemalloc
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/check-feed-versions.py'
A = 'a' * 64
B = 'b' * 64


def load_module():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location('check_feed_versions', SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


def archive(path, entries):
    with tarfile.open(path, 'w:gz') as tar:
        for name, text in entries:
            data = text.encode() if isinstance(text, str) else text
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def zst_archive(path, entries):
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode='w') as tar:
        for name, payload in entries:
            data = payload.encode() if isinstance(payload, str) else payload
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    subprocess.run(['zstd', '-q', '-o', str(path)], input=tar_buf.getvalue(), check=True)
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FeedVersions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.count = self.root / 'changes.txt'

    def db(self, name, rows):
        entries = []
        for package, version, digest in rows:
            desc = f'%NAME%\n{package}\n\n%VERSION%\n{version}\n\n'
            if digest is not None:
                desc += f'%SHA256SUM%\n{digest}\n\n'
            entries.append((f'{package}-{version}/desc', desc))
        path = self.root / name
        archive(path, entries)
        return path

    def check(self, old, new, *flags):
        return subprocess.run([sys.executable, str(SCRIPT), '--old', old, '--new', new,
                               '--changes-output', self.count, *flags], capture_output=True, text=True)

    def test_live_channel_rebuild_blocks_even_when_other_packages_advance(self):
        old = self.db('old', [('linux-aurora', '7.3-61', A), ('topbar', '44.71-2', A)])
        new = self.db('new', [('linux-aurora', '7.3-61', B), ('topbar', '44.74-1', B)])
        for flags in ([], ['--allow-downgrade']):
            result = self.check(old, new, *flags)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('REBUILD linux-aurora', result.stderr)
            self.assertNotIn('REBUILD topbar', result.stderr)
            self.assertFalse(self.count.exists())

    def test_pacman_equivalent_versions(self):
        old = self.db('old', [('aura', '1:2.0-01', A)])
        new = self.db('new', [('aura', '1:2.0-1', B)])
        self.assertIn('REBUILD aura', self.check(old, new).stderr)

    def test_presign_compares_actual_archive_bytes(self):
        path = self.root / 'packages'
        path.mkdir()
        digest = archive(path / 'aura-2-1-aarch64.pkg.tar.gz',
                         [('.PKGINFO', 'pkgname = aura\npkgver = 2-1\n'), ('boot', 'changed')])
        old = self.db('old', [('aura', '2-1', A)])
        self.assertIn(digest, self.check(old, path).stderr)
        same = self.db('same', [('aura', '2-1', digest)])
        self.assertEqual(self.check(same, path).returncode, 0)
        self.assertEqual(self.count.read_text(), '0\n')

    def test_new_removed_and_version_increase(self):
        old = self.db('old', [('old', '1-1', A), ('aura', '2-1', A)])
        new = self.db('new', [('new', '1-1', B), ('aura', '2-2', B)])
        self.assertEqual(self.check(old, new).returncode, 0)
        self.assertEqual(self.count.read_text(), '3\n')

    def test_rollback_requires_explicit_permission(self):
        old = self.db('old', [('aura', '2-2', B)])
        new = self.db('new', [('aura', '2-1', A)])
        self.assertIn('DOWNGRADE aura', self.check(old, new).stderr)
        self.assertEqual(self.check(old, new, '--allow-downgrade').returncode, 0)

    def test_missing_invalid_and_ambiguous_records_fail(self):
        old = self.db('old', [('aura', '2-1', A)])
        for rows in ([('aura', '2-1', None)], [('aura', '2-1', 'bad')],
                     [('aura', '2-1', A), ('aura', '2-2', B)]):
            with self.subTest(rows=rows):
                self.assertNotEqual(self.check(old, self.db('new', rows)).returncode, 0)

    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_zst_streaming_stops_early_on_large_trailing_payload(self):
        mod = load_module()
        pkg = self.root / 'linux-aurora-7.3-1-aarch64.pkg.tar.zst'
        # 32 MiB uncompressed trailing payload; compresses to a few KiB in zstd.
        zst_archive(pkg, [
            ('.PKGINFO', 'pkgname = linux-aurora\npkgver = 7.3-1\n'),
            ('usr/lib/modules/vmlinuz', b'\x00' * (32 * 1024 * 1024)),
        ])
        for mode_name, patch_zstd in (('native', False), ('subprocess', True)):
            with self.subTest(mode=mode_name):
                ctx = mock.patch.object(mod, '_zstd', None) if patch_zstd else contextlib.nullcontext()
                with ctx:
                    tracemalloc.start()
                    try:
                        name, ver = mod.pkginfo(pkg)
                        _, peak = tracemalloc.get_traced_memory()
                    finally:
                        tracemalloc.stop()
                self.assertEqual((name, ver), ('linux-aurora', '7.3-1'))
                self.assertLess(peak, 4 * 1024 * 1024)

    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_zst_streaming_accepts_dot_slash_pkginfo(self):
        mod = load_module()
        pkg = self.root / 'aura-2-1-aarch64.pkg.tar.zst'
        zst_archive(pkg, [
            ('./.PKGINFO', 'pkgname = aura\npkgver = 2-1\n'),
            ('usr/bin/aura', b'bin'),
        ])
        for patch_zstd in (False, True):
            with mock.patch.object(mod, '_zstd', None) if patch_zstd else contextlib.nullcontext():
                self.assertEqual(mod.pkginfo(pkg), ('aura', '2-1'))

    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_zst_missing_pkginfo_fails_cleanly(self):
        mod = load_module()
        pkg = self.root / 'empty-1-1-aarch64.pkg.tar.zst'
        zst_archive(pkg, [('usr/bin/tool', b'hello')])
        for mode_name, patch_zstd in (('native', False), ('subprocess', True)):
            with self.subTest(mode=mode_name):
                ctx = mock.patch.object(mod, '_zstd', None) if patch_zstd else contextlib.nullcontext()
                with ctx, self.assertRaises(KeyError):
                    mod.pkginfo(pkg)

    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_zst_corrupt_archive_fails_cleanly(self):
        mod = load_module()
        corrupt_zst = self.root / 'corrupt-1-1-aarch64.pkg.tar.zst'
        corrupt_zst.write_bytes(b'not a valid zstd frame at all')
        for mode_name, patch_zstd in (('native', False), ('subprocess', True)):
            with self.subTest(kind='bad-zst', mode=mode_name):
                ctx = mock.patch.object(mod, '_zstd', None) if patch_zstd else contextlib.nullcontext()
                with ctx, self.assertRaises(Exception):
                    mod.pkginfo(corrupt_zst)

        corrupt_tar = self.root / 'corrupt-tar-1-1-aarch64.pkg.tar.zst'
        subprocess.run(['zstd', '-q', '-o', str(corrupt_tar)], input=b'not a valid tar archive' * 100, check=True)
        for mode_name, patch_zstd in (('native', False), ('subprocess', True)):
            with self.subTest(kind='bad-tar', mode=mode_name):
                ctx = mock.patch.object(mod, '_zstd', None) if patch_zstd else contextlib.nullcontext()
                with ctx, self.assertRaises(tarfile.TarError):
                    mod.pkginfo(corrupt_tar)

    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_zst_presign_cli_integration(self):
        pkg_dir = self.root / 'zst-pkgs'
        pkg_dir.mkdir()
        digest = zst_archive(
            pkg_dir / 'mesa-aurora-25.0-1-aarch64.pkg.tar.zst',
            [('.PKGINFO', 'pkgname = mesa-aurora\npkgver = 25.0-1\n'), ('usr/lib/libGL.so', b'0' * (4 * 1024 * 1024))],
        )
        same = self.db('same-zst', [('mesa-aurora', '25.0-1', digest)])
        res = self.check(same, pkg_dir)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.count.read_text(), '0\n')
