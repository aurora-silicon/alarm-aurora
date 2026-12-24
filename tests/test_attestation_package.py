"""Opt-in aurora-attestation-client and aurora-attestation-verifier split packages."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKGBUILD = (ROOT / 'packages/aurora-firstboot/PKGBUILD').read_text()


class AttestationPackageTests(unittest.TestCase):
    def test_split_packages_declared(self):
        self.assertRegex(PKGBUILD, r'(?m)^pkgname=\(.*\baurora-attestation-client\b.*\baurora-attestation-verifier\b.*\)$')

    def test_client_package(self):
        body = PKGBUILD.split('package_aurora-attestation-client() {', 1)[1].split('\n}', 1)[0]
        self.assertIn("depends=('python>=3.11')", body)
        self.assertIn('install-attestation-client', body)

    def test_verifier_package(self):
        body = PKGBUILD.split('package_aurora-attestation-verifier() {', 1)[1].split('\n}', 1)[0]
        for dep in ("'python>=3.11'", "'python-cbor2'", "'python-cryptography'", "'openssl'"):
            self.assertIn(dep, body)
        self.assertIn('install-attestation-stage1', body)

    def test_no_presets_or_boot_hooks(self):
        for pkg in ('aurora-attestation-client', 'aurora-attestation-verifier'):
            body = PKGBUILD.split(f'package_{pkg}() {{', 1)[1].split('\n}', 1)[0]
            self.assertNotIn('systemd/system', body)
            self.assertNotIn('mkinitcpio', body)


if __name__ == '__main__':
    unittest.main()
