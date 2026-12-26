"""Chromium: Arch Linux ARM's recipe with VA-API enabled and system flags."""
import hashlib
import importlib.util
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages' / 'chromium'
FIXES = ROOT / 'packages' / 'aurora-system-fixes'
_spec = importlib.util.spec_from_file_location('importer', ROOT / 'scripts/import-alarm-chromium.py')
importer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(importer)

ALARM_PKGBUILD = """\
pkgname=chromium
pkgver=159.0.8154.112
pkgrel=1
arch=('x86_64')
source=(https://example.invalid/chromium-$pkgver-lite.tar.xz
        enable-widevine-arm64.patch)
_google_api_key=AIzaSyFAKE
build() {
  local _flags=(
    'enable_widevine=true'
    'use_vaapi=false'
    'use_v4l2_codec=true'
    'use_av1_hw_decoder=true'
  )
}
"""


class ChromiumRecipeTests(unittest.TestCase):
    def test_pkgbuild_edit_enables_vaapi_and_marks_heavy(self):
        text = importer.edit_pkgbuild(ALARM_PKGBUILD, 'a' * 40)
        self.assertTrue(text.startswith('# aurora-builder: heavy\n'))
        self.assertIn('\npkgrel=1.1\n', text)
        self.assertIn("\narch=('aarch64')\n", text)
        self.assertIn('\n_google_api_key=\n', text)
        self.assertIn("    'use_vaapi=true'\n    'use_v4l2_codec=false'\n", text)
        self.assertNotIn('AIza', text)

    def test_pkgbuild_edit_refuses_unknown_recipe(self):
        for old in ("pkgrel=1\n", "_google_api_key=AIzaSyFAKE\n", "    'use_vaapi=false'\n"):
            with self.subTest(removed=old), self.assertRaises(SystemExit):
                importer.edit_pkgbuild(ALARM_PKGBUILD.replace(old, ''), 'a' * 40)

    def test_imported_recipe_has_every_local_source_and_vaapi(self):
        text = (PACKAGE / 'PKGBUILD').read_text()
        self.assertTrue(text.startswith('# aurora-builder: heavy\n'))
        self.assertRegex(text, r'(?m)^pkgrel=\d+\.\d+$')
        self.assertIn("\narch=('aarch64')\n", text)
        self.assertRegex(text, r'(?m)^_google_api_key=$')
        self.assertNotRegex(text, r'AIza')
        self.assertIn("'use_vaapi=true'", text)
        self.assertIn("'use_v4l2_codec=false'", text)
        self.assertIn("'use_av1_hw_decoder=true'", text)
        for name in importer.local_sources(text):
            self.assertTrue((PACKAGE / name).is_file(), name)

    def test_system_fixes_ships_chromium_flags_conf_with_matching_sha256(self):
        flags = FIXES / 'chromium-flags.conf'
        lines = [
            line.strip()
            for line in flags.read_text().splitlines()
            if line.strip() and not line.strip().startswith('#')
        ]
        self.assertEqual(
            lines,
            ['--enable-features=AcceleratedVideoEncoder,AcceleratedVideoDecodeLinuxGL,'
             'ChromeOSHWVBREncoding,VaapiIgnoreDriverChecks'],
        )
        digest = hashlib.sha256(flags.read_bytes()).hexdigest()
        pkgbuild = (FIXES / 'PKGBUILD').read_text()
        self.assertIn("backup=('etc/chromium-flags.conf')", pkgbuild)
        self.assertIn('chromium-flags.conf', pkgbuild)
        self.assertIn(digest, pkgbuild)
        self.assertIn('install -Dm644 chromium-flags.conf "$pkgdir/etc/chromium-flags.conf"', pkgbuild)


if __name__ == '__main__':
    unittest.main()
