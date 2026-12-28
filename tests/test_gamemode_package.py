"""GameMode's core detection and Cyberpunk 2077's CPU count must ship together."""
import hashlib
from pathlib import Path
import subprocess
import unittest

PACKAGES = Path(__file__).resolve().parents[1] / 'packages'
CAPABILITY = 'gamemode-aurora-core-detection'


def values(package, expression):
    return subprocess.check_output(['bash', '-c', f'source "$1"; printf "%s\\n" {expression}', 'values',
                                    str(PACKAGES / package / 'PKGBUILD')], text=True).splitlines()


class GameModePackageTests(unittest.TestCase):
    def test_the_patch_is_pinned_and_applied(self):
        name = '0001-do-not-limit-games-to-cores-with-l3.patch'
        patch = PACKAGES / 'gamemode' / name
        pinned = dict(zip(values('gamemode', '"${source[@]##*/}"'), values('gamemode', '"${b2sums[@]}"')))
        self.assertEqual(hashlib.blake2b(patch.read_bytes()).hexdigest(), pinned[name])
        self.assertIn('Signed-off-by: ', patch.read_text())
        prepare = (PACKAGES / 'gamemode/PKGBUILD').read_text().split('\nprepare() {', 1)[1].split('\n}', 1)[0]
        self.assertIn(name, prepare)


if __name__ == '__main__':
    unittest.main()
