"""Unit tests for streaming copy+hash and fast-read .PKGINFO extraction in
scripts/sign-repository.py and scripts/edge-overlay.py.
"""
import hashlib
import importlib.util
import io
from pathlib import Path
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

    def test_sign_repository_uses_bsdtar_fast_read(self):
        text = SIGN_SCRIPT.read_text()
        self.assertIn("['bsdtar', '-xOqf', str(package), '.PKGINFO']", text)
        self.assertNotIn("['bsdtar', '-xOf',", text)


class EdgeOverlayPkginfo(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_pkginfo_fast_read_with_large_trailing_payload(self):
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

    def test_pkginfo_passes_fast_read_flag_to_bsdtar(self):
        mod = load_module('edge_overlay', OVERLAY_SCRIPT)
        with mock.patch.object(
            mod.subprocess,
            'check_output',
            return_value='pkgname = mesa-aurora-edge\npkgver = 25.0-1\n',
        ) as check_output:
            result = mod.pkginfo(Path('/tmp/mesa.pkg.tar.zst'))
        self.assertEqual(result, ('mesa-aurora-edge', 'mesa-aurora-edge', '25.0-1'))
        check_output.assert_called_once_with(
            ['bsdtar', '-xOqf', '/tmp/mesa.pkg.tar.zst', '.PKGINFO'],
            text=True,
        )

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


if __name__ == '__main__':
    unittest.main()
