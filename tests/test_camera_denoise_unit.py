import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages' / 'aurora-camera-denoise'


class CameraDenoiseUnitTests(unittest.TestCase):
    def test_user_unit_skips_root_and_system_users(self):
        # camera-denoise#8 (ConditionUser, start limits) is in the pinned
        # commit, and check() runs its unit test (tests/check-unit.sh).
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        pins = json.loads((ROOT / 'sources.json').read_text())
        commit = pins['aurora-camera-denoise']['commit']
        self.assertIn('_commit=' + commit, pkgbuild)
        self.assertNotEqual(commit, '456c567527d6bbba27d0aaeec1199032e0ec88c3')
        self.assertEqual(re.findall(r"'([^']+\.patch)'", pkgbuild), [])
        self.assertIn('meson test -C build', pkgbuild.split('check()', 1)[1])
        self.assertIn(pins['aurora-camera-denoise']['sha256'], pkgbuild)

    def test_framing_plugin_is_its_own_package(self):
        # camera-denoise#25: the OpenCV-backed Center Stage plugin and its
        # face model ship in aurora-camera-denoise-framing, as on Fedora.
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        self.assertIn('pkgname=(aurora-camera-denoise aurora-camera-denoise-framing)', pkgbuild)
        self.assertIn('-Dframing=enabled', pkgbuild.split('build()', 1)[1].split('check()', 1)[0])
        main = pkgbuild.split('package_aurora-camera-denoise()', 1)[1].split('package_aurora-camera-denoise-framing()', 1)[0]
        framing = pkgbuild.split('package_aurora-camera-denoise-framing()', 1)[1]
        self.assertIn('rm -- "${pkgdir:?}/usr/lib/aurora-camera-denoise/libaurora-camera-framing.so"', main)
        self.assertIn('rm -r -- "${pkgdir:?}/usr/share/aurora-camera-denoise/framing"', main)
        self.assertIn('/usr/lib/aurora-camera-denoise/libaurora-camera-framing.so', framing)
        self.assertIn('face_detection_yunet_2023mar.onnx', framing)
        self.assertIn('"aurora-camera-denoise=$pkgver-$pkgrel"', framing)
        self.assertIn("'opencv'", framing)

if __name__ == '__main__':
    unittest.main()
