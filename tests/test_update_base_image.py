"""Tests for scripts/update-base-image.py."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True  # scripts/ is scanned with bash -n in CI

spec = importlib.util.spec_from_file_location('update_base_image', ROOT / 'scripts/update-base-image.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class UpdateBaseImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'images').mkdir()
        (self.root / 'keys').mkdir()
        shutil.copyfile(ROOT / 'images/base.json', self.root / 'images/base.json')
        shutil.copyfile(ROOT / 'keys/archlinuxarm-build-system.asc', self.root / 'keys/archlinuxarm-build-system.asc')
        self.lock = json.loads((self.root / 'images/base.json').read_text())

    def _opener(self, payload, sig=b'fake-sig'):
        def open_url(url, timeout=180):
            if url == self.lock['url']:
                return io.BytesIO(payload)
            if url == self.lock['signature_url']:
                return io.BytesIO(sig)
            raise AssertionError(f'unexpected url: {url}')
        return open_url

    def _runner(self, fingerprint):
        def run(cmd, **kwargs):
            if '--verify' in cmd:
                return SimpleNamespace(stdout=f'[GNUPG:] VALIDSIG {fingerprint} 2026-12-01\n', stderr='')
            return SimpleNamespace(stdout='', stderr='')
        return run

    def test_refreshes_lock_after_gpg_verification(self):
        payload = b'new-alarm-rootfs-tar-gz'
        changed, updated = mod.refresh_base_lock(
            self.root,
            opener=self._opener(payload),
            runner=self._runner(self.lock['signing_fingerprint']),
        )
        self.assertTrue(changed)
        self.assertEqual(updated['sha256'], hashlib.sha256(payload).hexdigest())
        self.assertEqual(updated['bytes'], len(payload))
        written = json.loads((self.root / 'images/base.json').read_text())
        self.assertEqual(written, updated)

    def test_check_mode_reports_drift_without_modifying_file(self):
        payload = b'different-alarm-rootfs'
        before = (self.root / 'images/base.json').read_text()
        changed, _ = mod.refresh_base_lock(
            self.root,
            check=True,
            opener=self._opener(payload),
            runner=self._runner(self.lock['signing_fingerprint']),
        )
        self.assertTrue(changed)
        self.assertEqual((self.root / 'images/base.json').read_text(), before)

    def test_refuses_wrong_gpg_signer_without_modifying_file(self):
        before = (self.root / 'images/base.json').read_text()
        with self.assertRaisesRegex(ValueError, 'signer mismatch'):
            mod.refresh_base_lock(
                self.root,
                opener=self._opener(b'tampered'),
                runner=self._runner('0' * 40),
            )
        self.assertEqual((self.root / 'images/base.json').read_text(), before)


if __name__ == '__main__':
    unittest.main()
