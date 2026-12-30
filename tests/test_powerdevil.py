import hashlib
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages/powerdevil'


class PowerdevilPackageTests(unittest.TestCase):
    def test_pkgbuild_declares_external_backlight_patch_and_matching_checksum(self):
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        self.assertRegex(pkgbuild, r'(?m)^pkgname=powerdevil$')
        self.assertRegex(pkgbuild, r'(?m)^pkgver=6\.8\.4$')
        self.assertRegex(pkgbuild, r'(?m)^arch=\(aarch64\)$')
        self.assertIn('patch -d $pkgname-$pkgver -p1 < 0001-external-drm-connector-backlight.patch', pkgbuild)

        result = subprocess.check_output(
            ['bash', '-c',
             'source "$1"; for i in "${!source[@]}"; do printf "%s %s\\n" "${source[$i]}" "${sha256sums[$i]}"; done',
             'sources', str(PKG / 'PKGBUILD')],
            text=True,
        )
        entries = dict(line.split() for line in result.splitlines())
        patch_name = '0001-external-drm-connector-backlight.patch'
        self.assertIn(patch_name, entries)
        self.assertEqual(hashlib.sha256((PKG / patch_name).read_bytes()).hexdigest(), entries[patch_name])


if __name__ == '__main__':
    unittest.main()
