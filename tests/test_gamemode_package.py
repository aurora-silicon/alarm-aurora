"""GameMode's core detection and Cyberpunk 2077's CPU count must ship together."""
import hashlib
from pathlib import Path
import re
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

    def test_steam_needs_the_patched_gamemode_by_name(self):
        # A version would also accept a newer stock package.
        provides = values('gamemode', '"${provides[@]}"')
        self.assertIn(CAPABILITY, provides)
        # What other packages take from Arch's GameMode.
        for name in ('libgamemode.so', 'libgamemodeauto.so'):
            self.assertIn(name, provides)
        steam = (PACKAGES / 'aurora-steam-native/PKGBUILD').read_text().split('\npackage_steam() {', 1)[1]
        self.assertIn(f"'{CAPABILITY}'", re.search(r'(?m)^  depends=\(.*\)$', steam)[0])

    def test_gamemode_refuses_launchers_from_before_the_ten_cpu_set(self):
        conflict, = values('gamemode', '"${conflicts[@]}"')
        first = re.fullmatch(r'aurora-steam-native<1:0\.r(\d{12})\.[0-9a-f]{11}', conflict)
        self.assertTrue(first, conflict)
        # The launcher in this tree must be installable with it.
        epoch, version = values('aurora-steam-native', '"$epoch" "$pkgver"')
        self.assertEqual(epoch, '1')
        self.assertGreaterEqual(re.match(r'0\.r(\d{12})\.', version)[1], first[1])


if __name__ == '__main__':
    unittest.main()
