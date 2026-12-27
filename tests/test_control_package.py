"""aurora-control is packaged from its pin and reaches every installation."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ControlPackageTests(unittest.TestCase):
    def test_pkgbuild_follows_the_pin(self):
        pin = json.loads((ROOT / 'sources.json').read_text())['aurora-control']
        recipe = (ROOT / 'packages/aurora-control/PKGBUILD').read_text()
        for text in (f"_commit={pin['commit']}", pin['sha256'], f"pkgver={pin['version']}",
                     'install-control', 'python3 -m unittest tests.test_control', "'polkit'"):
            self.assertIn(text, recipe)

    def test_system_fixes_pulls_it_in(self):
        recipe = (ROOT / 'packages/aurora-system-fixes/PKGBUILD').read_text()
        self.assertRegex(recipe, r"depends\+=\(.*'aurora-control'")


if __name__ == '__main__':
    unittest.main()
