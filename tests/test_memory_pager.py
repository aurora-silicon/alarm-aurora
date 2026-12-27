"""The pager is a separate, opt-in alternative to generated zram0 swap."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages/aurora-memory-pager'


class MemoryPagerTests(unittest.TestCase):
    def test_source_and_install(self):
        pin = json.loads((ROOT / 'sources.json').read_text())['aurora-memory-pager']
        recipe = (PACKAGE / 'PKGBUILD').read_text()
        self.assertIn(f"_commit={pin['commit']}", recipe)
        self.assertIn(f"pkgver={pin['version']}", recipe)
        self.assertIn(pin['sha256'], recipe)
        self.assertIn(pin['source_url'].replace(pin['commit'], '$_commit'), recipe)
        self.assertIn('install-memory-pager', recipe)
        self.assertIn("backup=('etc/aurora/pager.conf')", recipe)
        self.assertIn('encrypt_unencrypted = require', recipe)
        self.assertNotIn('aurora-memory-pager', (ROOT / 'packages/aurora-boot/PKGBUILD').read_text())

    def test_preset_without_live_swap_changes(self):
        script = (PACKAGE / 'aurora-memory-pager.install').read_text()
        self.assertIn('systemctl --preset-mode=enable-only preset aurora-pagerd.service', script)
        self.assertIn('systemctl disable aurora-pagerd.service', script)
        self.assertNotIn('--now', script)
        self.assertNotIn('systemctl start', script)
        self.assertNotIn('swapoff', script)
