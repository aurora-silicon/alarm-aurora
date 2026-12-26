"""aurora-qos packages the foreground and efficiency-core scheduler service."""
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages/aurora-qos'


class QosPackageTests(unittest.TestCase):
    def setUp(self):
        self.recipe = (PACKAGE / 'PKGBUILD').read_text()

    def test_recipe_matches_the_recorded_pin_and_runs_the_upstream_tests(self):
        pin = json.loads((ROOT / 'sources.json').read_text())['aurora-qos']
        self.assertIn(f"_commit={pin['commit']}\n", self.recipe)
        self.assertIn(f"sha256sums=('{pin['sha256']}')", self.recipe)
        self.assertRegex(self.recipe, rf"(?m)^pkgver={re.escape(pin['version'])}$")
        for suite in ('adapters', 'compositor_rt', 'conflict', 'enforcer', 'topology'):
            self.assertIn(f'tests.test_qos_{suite}', self.recipe)

    def test_config_is_under_etc_and_kept_across_upgrades(self):
        self.assertIn('install-qos DESTDIR="$pkgdir" PREFIX=/usr SYSCONFDIR=/etc', self.recipe)
        self.assertIn("backup=('etc/aurora/qos.conf')", self.recipe)

    def test_service_is_enabled_by_preset_restarted_on_upgrade_and_stopped_on_removal(self):
        self.assertIn('\nenable aurora-qos.service\n', self.recipe)
        self.assertIn('install=aurora-qos.install\n', self.recipe)
        script = (PACKAGE / 'aurora-qos.install').read_text()
        body = {m.group(1): m.group(2) for m in re.finditer(r'(?ms)^(\w+)\(\) \{\n(.*?)^\}', script)}
        self.assertIn('systemctl --preset-mode=enable-only preset aurora-qos.service', body['post_install'])
        self.assertIn('systemctl try-restart aurora-qos.service', body['post_upgrade'])
        self.assertIn('systemctl disable --now aurora-qos.service', body['pre_remove'])


if __name__ == '__main__':
    unittest.main()
