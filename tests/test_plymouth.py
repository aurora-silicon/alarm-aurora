"""Regression coverage for the KDE splash deadlock in alarm-aurora#824."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('basics', ROOT / 'scripts/check-basics.py')
basics = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(basics)

LEGACY = """[Unit]
# The splash stays up until the greeter starts, as with GDM; if Plasma Login
# fails, plymouth-quit.service still removes it.
Conflicts=plymouth-quit.service
After=plymouth-start.service
OnFailure=plymouth-quit.service

[Service]
ExecStartPre=-/usr/bin/timeout --kill-after=2 20 /usr/bin/plymouth quit
"""
DROPIN = '/etc/systemd/system/plasmalogin.service.d/10-aurora-plymouth.conf'


class PlymouthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.legacy = self.root / DROPIN.lstrip('/')
        self.legacy.parent.mkdir(parents=True)
        self.units = self.root / 'usr/lib/systemd/system'
        self.units.mkdir(parents=True)

    def upgrade(self):
        script = (ROOT / 'packages/aurora-firstboot/aurora-firstboot.install').read_text()
        self.assertIn(DROPIN, script)
        script = script.replace(DROPIN, '"$path"')
        command = 'path=$1\n' + script + '\npost_upgrade 0.1.13-19 0.1.13-18'
        subprocess.run(['sh', '-ec', command, 'test', self.legacy], check=True)

    def test_upgrade_retires_only_stock_override(self):
        self.upgrade()
        self.legacy.write_text(LEGACY + '# local edit\n')
        self.upgrade()
        self.assertEqual(self.legacy.read_text(), LEGACY + '# local edit\n')
        self.legacy.unlink()
        target = self.root / 'local'
        target.write_text(LEGACY)
        self.legacy.symlink_to(target)
        self.upgrade()
        self.assertTrue(self.legacy.is_symlink())
        self.legacy.unlink()
        self.legacy.write_text(LEGACY)
        backup = Path(str(self.legacy) + '.disabled')
        backup.write_text('previous backup')
        self.upgrade()
        self.upgrade()
        self.assertFalse(self.legacy.exists())
        self.assertEqual(backup.read_text(), LEGACY)
        self.assertEqual(Path(str(backup) + '.~1~').read_text(), 'previous backup')

    def test_image_and_package_order(self):
        self.assertNotIn(DROPIN, (ROOT / 'scripts/build-image').read_text())

        def unit(name, directives):
            path = self.units / name
            path.parent.mkdir(exist_ok=True)
            path.write_text('[Unit]\n' + directives + '\n')

        unit('aurora-gpu-ready.service', 'Before=display-manager.service greetd.service plymouth-quit.service')
        unit('display-manager.service.d/aurora-firstboot.conf', 'After=aurora-firstboot.service aurora-gpu-ready.service')
        unit('plymouth-quit.service.d/aurora-firstboot.conf', 'After=aurora-firstboot.service aurora-gpu-ready.service')
        unit('plasmalogin.service.d/aurora-gpu-ready.conf', 'After=plymouth-quit-wait.service')
        unit('greetd.service.d/aurora-gpu-ready.conf', 'After=aurora-gpu-ready.service')
        alias = self.root / 'etc/systemd/system/display-manager.service'
        image = basics.Root(self.root)
        for manager, ordering in [('sddm', 'After=plymouth-quit.service'),
                                  ('gdm', 'Conflicts=plymouth-quit.service'),
                                  ('greetd', 'After=plymouth-quit-wait.service'),
                                  ('plasmalogin', 'After=plymouth-quit.service')]:
            with self.subTest(manager=manager):
                unit(manager + '.service', ordering)
                alias.unlink(missing_ok=True)
                alias.symlink_to('/usr/lib/systemd/system/' + manager + '.service')
                self.assertIsNone(basics.check_plymouth_order(image))
        self.legacy.write_text(LEGACY)
        self.assertIn('plymouth-quit-wait.service', basics.check_plymouth_order(image))
        self.upgrade()
        self.assertIsNone(basics.check_plymouth_order(image))
        unit('aurora-gpu-ready.service.d/loop.conf', 'After=display-manager.service')
        self.assertIn('aurora-gpu-ready.service', basics.check_plymouth_order(image))
