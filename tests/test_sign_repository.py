"""Unit tests for streaming copy+hash and full-archive .PKGINFO verification in
scripts/sign-repository.py and scripts/edge-overlay.py.
"""
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SIGN_SCRIPT = ROOT / 'scripts/sign-repository.py'
OVERLAY_SCRIPT = ROOT / 'scripts/edge-overlay.py'


def load_module(name, path):
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


def make_zst_pkg(path, entries):
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode='w') as tar:
        for name, payload in entries:
            data = payload.encode() if isinstance(payload, str) else payload
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    subprocess.run(['zstd', '-q', '-o', str(path)], input=tar_buf.getvalue(), check=True)


def make_damaged_zst_variants(root, filename, pkginfo_text):
    """Build an intact .pkg.tar.zst and three post-.PKGINFO damaged copies."""
    good = root / filename
    # Use a 2 MiB incompressible payload so .PKGINFO sits at the front and
    # mid-archive truncation/corruption lands well past .PKGINFO.
    make_zst_pkg(good, [
        ('.PKGINFO', pkginfo_text),
        ('usr/lib/payload.bin', os.urandom(2 * 1024 * 1024)),
    ])
    raw = good.read_bytes()
    mid = len(raw) // 2

    truncated = root / f'truncated-{filename}'
    truncated.write_bytes(raw[:mid])

    corrupt_bytes = bytearray(raw)
    for i in range(mid, mid + 16):
        corrupt_bytes[i] ^= 0xff
    mid_corrupt = root / f'corrupt-{filename}'
    mid_corrupt.write_bytes(bytes(corrupt_bytes))

    trailing_garbage = root / f'trailing-{filename}'
    trailing_garbage.write_bytes(raw + b'trailing-garbage-bytes')

    return good, {
        'truncated_after_pkginfo': truncated,
        'mid_payload_corruption': mid_corrupt,
        'trailing_garbage': trailing_garbage,
    }


class SignRepositoryHelpers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_copy_and_sha256_matches_hashlib_across_sizes(self):
        mod = load_module('sign_repository', SIGN_SCRIPT)
        for label, data in (
            ('empty', b''),
            ('small', b'hello alarm-aurora\n'),
            ('multi-chunk', bytes(range(256)) * (10 * 1024)),  # 2.5 MiB
        ):
            with self.subTest(label=label):
                src = self.root / f'{label}.src'
                dst = self.root / f'{label}.dst'
                src.write_bytes(data)
                digest, size = mod.copy_and_sha256(src, dst)
                self.assertEqual(dst.read_bytes(), data)
                self.assertEqual(size, len(data))
                self.assertEqual(digest, hashlib.sha256(data).hexdigest())

    def test_sign_repository_verifies_full_archive_without_fast_read(self):
        text = SIGN_SCRIPT.read_text()
        self.assertIn("['bsdtar', '-xOf', str(package), '.PKGINFO']", text)
        self.assertNotIn("['bsdtar', '-xOqf',", text)

    @unittest.skipUnless(shutil.which('bsdtar'), 'bsdtar not installed')
    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_read_pkginfo_rejects_post_pkginfo_archive_damage(self):
        mod = load_module('sign_repository', SIGN_SCRIPT)
        good, damaged = make_damaged_zst_variants(
            self.root,
            'linux-aurora-7.3-1-aarch64.pkg.tar.zst',
            'pkgname = linux-aurora\npkgver = 7.3-1\n',
        )
        self.assertIn('pkgname = linux-aurora', mod.read_pkginfo(good))
        for kind, path in damaged.items():
            with self.subTest(kind=kind):
                with self.assertRaises(subprocess.CalledProcessError):
                    mod.read_pkginfo(path)

    @unittest.skipUnless(shutil.which('bsdtar'), 'bsdtar not installed')
    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_main_rejects_post_pkginfo_archive_damage_before_signing(self):
        mod = load_module('sign_repository', SIGN_SCRIPT)
        fingerprint = (ROOT / 'keys/fingerprint.txt').read_text().strip()
        _, damaged = make_damaged_zst_variants(
            self.root,
            'linux-aurora-7.3-1-aarch64.pkg.tar.zst',
            'pkgname = linux-aurora\npkgver = 7.3-1\n',
        )
        real_check_output = subprocess.check_output

        def fake_check_output(cmd, *args, **kwargs):
            if cmd and cmd[0] == 'gpg':
                return f'fpr:::::::::{fingerprint}:\n'
            return real_check_output(cmd, *args, **kwargs)

        for kind, bad_pkg in damaged.items():
            with self.subTest(kind=kind):
                pkg_dir = self.root / f'pkgs-{kind}'
                out_dir = self.root / f'out-{kind}'
                pkg_dir.mkdir()
                shutil.copyfile(bad_pkg, pkg_dir / 'linux-aurora-7.3-1-aarch64.pkg.tar.zst')
                run_calls = []

                def fake_run(*args, **kwargs):
                    run_calls.append(args)

                env = {
                    'ALARM_SIGNING_KEY': 'dummy-key',
                    'ALARM_SIGNING_PASSPHRASE': 'dummy-passphrase',
                }
                argv = ['sign-repository.py', '--packages', str(pkg_dir), '--output', str(out_dir)]
                with (
                    mock.patch.dict(os.environ, env, clear=False),
                    mock.patch.object(sys, 'argv', argv),
                    mock.patch.object(mod, 'run', side_effect=fake_run),
                    mock.patch.object(mod.subprocess, 'check_output', side_effect=fake_check_output),
                ):
                    with self.assertRaises(subprocess.CalledProcessError):
                        mod.main()

                self.assertFalse(any('--detach-sign' in call for call in run_calls))
                self.assertEqual(list(out_dir.glob('*.sig')), [])
                self.assertFalse((out_dir / 'manifest.json').exists())


class EdgeOverlayPkginfo(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    @unittest.skipUnless(shutil.which('bsdtar'), 'bsdtar not installed')
    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_pkginfo_reads_valid_archive_with_large_trailing_payload(self):
        mod = load_module('edge_overlay', OVERLAY_SCRIPT)
        pkg = self.root / 'linux-aurora-edge-7.3-1-aarch64.pkg.tar.zst'
        make_zst_pkg(pkg, [
            ('.PKGINFO', 'pkgbase = linux-aurora-edge\npkgname = linux-aurora-edge-headers\npkgver = 7.3-1\n'),
            ('usr/lib/modules/big.bin', b'\x00' * (16 * 1024 * 1024)),
        ])
        self.assertEqual(
            mod.pkginfo(pkg),
            ('linux-aurora-edge', 'linux-aurora-edge-headers', '7.3-1'),
        )

    def test_pkginfo_verifies_full_archive_without_fast_read(self):
        mod = load_module('edge_overlay', OVERLAY_SCRIPT)
        with mock.patch.object(
            mod.subprocess,
            'check_output',
            return_value='pkgname = mesa-aurora-edge\npkgver = 25.0-1\n',
        ) as check_output:
            result = mod.pkginfo(Path('/tmp/mesa.pkg.tar.zst'))
        self.assertEqual(result, ('mesa-aurora-edge', 'mesa-aurora-edge', '25.0-1'))
        check_output.assert_called_once_with(
            ['bsdtar', '-xOf', '/tmp/mesa.pkg.tar.zst', '.PKGINFO'],
            text=True,
        )

    @unittest.skipUnless(shutil.which('bsdtar'), 'bsdtar not installed')
    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_pkginfo_fails_on_corrupt_archive_or_missing_pkginfo(self):
        mod = load_module('edge_overlay', OVERLAY_SCRIPT)
        corrupt = self.root / 'corrupt.pkg.tar.zst'
        corrupt.write_bytes(b'corrupt')
        with self.assertRaises(subprocess.CalledProcessError):
            mod.pkginfo(corrupt)

        missing = self.root / 'missing.pkg.tar.zst'
        make_zst_pkg(missing, [('usr/bin/a', b'x')])
        with self.assertRaises(subprocess.CalledProcessError):
            mod.pkginfo(missing)

    @unittest.skipUnless(shutil.which('bsdtar'), 'bsdtar not installed')
    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_pkginfo_rejects_post_pkginfo_archive_damage(self):
        mod = load_module('edge_overlay', OVERLAY_SCRIPT)
        good, damaged = make_damaged_zst_variants(
            self.root,
            'linux-aurora-edge-7.3-1-aarch64.pkg.tar.zst',
            'pkgbase = linux-aurora-edge\npkgname = linux-aurora-edge\npkgver = 7.3-1\n',
        )
        self.assertEqual(mod.pkginfo(good), ('linux-aurora-edge', 'linux-aurora-edge', '7.3-1'))
        for kind, path in damaged.items():
            with self.subTest(kind=kind):
                with self.assertRaises(subprocess.CalledProcessError):
                    mod.pkginfo(path)


if __name__ == '__main__':
    unittest.main()
