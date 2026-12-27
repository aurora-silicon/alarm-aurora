"""Check aurora-gnome-topbar packaging, checksums, and user enable helper."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages' / 'aurora-gnome-topbar'

FILES = (
    'aurora-topbar-extension.js',
    'aurora-topbar-geometry.js',
    'aurora-topbar-stylesheet.css',
    'aurora-topbar-metadata.json',
    'aurora-topbar-prefs.js',
    '60_aurora-topbar.gschema.override',
    'org.gnome.shell.extensions.aurora-topbar.gschema.xml',
    'aurora-gnome-topbar-enable',
    'aurora-gnome-topbar-enable.service',
    '60-aurora-topbar-gdm.dconf',
    '60-aurora-topbar-gdm.locks',
    'aurora-gdm-monitors-sync',
    '60-aurora-gdm-monitors-sync-gdm.conf',
    '60-aurora-gdm-monitors-sync-user.conf',
    'aurora-gdm-monitors-sync-logout@.service',
)


class AuroraGnomeTopbarTests(unittest.TestCase):
    def test_sources_and_sha256sums(self):
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        sums = re.findall(r"'([0-9a-f]{64})'", pkgbuild)
        self.assertEqual(len(sums), len(FILES))
        for fname, expected in zip(FILES, sums):
            path = PKG / fname
            self.assertTrue(path.is_file(), f'missing {fname}')
            self.assertIn(fname, pkgbuild)
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(actual, expected, f'checksum mismatch for {fname}')

        unit = (PKG / 'aurora-gnome-topbar-enable.service').read_text()
        self.assertIn('ExecStart=/usr/lib/aurora-gnome-topbar-enable', unit)
        self.assertIn('org.gnome.Shell@user.service', unit)
        self.assertIn('org.gnome.Shell@gdm.service', unit)
        self.assertIn('ConditionPathExists=!%E/aurora-topbar-enabled', unit)

        gdm_dconf = (PKG / '60-aurora-topbar-gdm.dconf').read_text()
        self.assertIn('disable-user-extensions=false', gdm_dconf)
        self.assertIn("enabled-extensions=['aurora-topbar@aurorasilicon.org']", gdm_dconf)

        gdm_locks = (PKG / '60-aurora-topbar-gdm.locks').read_text()
        self.assertIn('/org/gnome/shell/disable-user-extensions', gdm_locks)
        self.assertIn('/org/gnome/shell/enabled-extensions', gdm_locks)

        build_img = (ROOT / 'scripts' / 'build-image').read_text()
        self.assertIn('aurora-gnome-topbar', build_img)

    def test_monitors_sync_uses_only_the_systems_python(self):
        self.assertEqual((PKG / 'aurora-gdm-monitors-sync').read_text().splitlines()[0], '#!/usr/bin/python3 -I')

    def test_logout_sync_template_unit(self):
        user_drop = (PKG / '60-aurora-gdm-monitors-sync-user.conf').read_text()
        user_lines = user_drop.splitlines()
        self.assertIn('Wants=aurora-gdm-monitors-sync-logout@%i.service', user_lines)
        self.assertIn('ExecStartPre=+-/usr/lib/aurora-gdm-monitors-sync --uid %i', user_lines)
        self.assertFalse(any(line.startswith('ExecStopPost=') for line in user_lines))

        logout_unit = (PKG / 'aurora-gdm-monitors-sync-logout@.service').read_text()
        logout_lines = logout_unit.splitlines()
        self.assertIn('BindsTo=user@%i.service', logout_lines)
        self.assertIn('After=user@%i.service', logout_lines)
        self.assertIn('Type=oneshot', logout_lines)
        self.assertIn('RemainAfterExit=yes', logout_lines)
        self.assertIn('ExecStart=/usr/bin/true', logout_lines)
        self.assertIn('ExecStop=-/usr/lib/aurora-gdm-monitors-sync --from-uid %i', logout_lines)
        self.assertFalse(any(line.startswith('User=') for line in logout_lines))

        pkgbuild = (PKG / 'PKGBUILD').read_text()
        self.assertIn('/usr/lib/systemd/system/aurora-gdm-monitors-sync-logout@.service', pkgbuild)

        if shutil.which('systemd-analyze'):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sysdir = root / 'usr/lib/systemd/system'
                (sysdir / 'user@.service.d').mkdir(parents=True)
                (root / 'usr/bin').mkdir(parents=True, exist_ok=True)
                (root / 'usr/lib').mkdir(parents=True, exist_ok=True)
                (sysdir / 'user@.service').write_text(
                    '[Unit]\nDescription=User Manager for UID %i\n\n'
                    '[Service]\nUser=%i\nExecStart=/usr/bin/true\n',
                )
                for stub in ('sysinit.target', 'basic.target', 'shutdown.target', 'system.slice', '-.slice'):
                    (sysdir / stub).write_text('[Unit]\nDefaultDependencies=no\n')
                (sysdir / 'user@.service.d/60-aurora-gdm-monitors-sync.conf').write_text(user_drop)
                (sysdir / 'aurora-gdm-monitors-sync-logout@.service').write_text(logout_unit)
                for exe in (root / 'usr/bin/true', root / 'usr/lib/aurora-gdm-monitors-sync'):
                    exe.write_text('#!/bin/sh\nexit 0\n')
                    exe.chmod(0o755)
                res = subprocess.run(
                    ['systemd-analyze', f'--root={root}', '--man=no', 'verify',
                     'aurora-gdm-monitors-sync-logout@1000.service', 'user@1000.service'],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_named_pipes_do_not_block(self):
        # GDM waits for this script, so a pipe left by a user must not hang it.
        script = f'''
import importlib.machinery, importlib.util, os, stat, sys
from pathlib import Path
loader = importlib.machinery.SourceFileLoader('sync', {str(PKG / 'aurora-gdm-monitors-sync')!r})
mod = importlib.util.module_from_spec(importlib.util.spec_from_loader('sync', loader))
loader.exec_module(mod)
pipe = Path(sys.argv[1]) / 'monitors.xml'
os.mkfifo(pipe)
assert mod.read_valid_monitors_xml(pipe, os.getuid()) is None
assert mod.sync_to_dir(pipe.parent, b'data')
assert stat.S_ISREG(os.lstat(pipe).st_mode) and pipe.read_bytes() == b'data'
'''
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, '-B', '-c', script, tmp], check=True, timeout=20)

    def test_enable_helper_behavior(self):
        helper = PKG / 'aurora-gnome-topbar-enable'
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cfg = t / 'cfg'
            bin_dir = t / 'bin'
            state = t / 'state.json'
            bin_dir.mkdir()
            state.write_text(json.dumps({
                'enabled-extensions': '@as []',
                'disabled-extensions': '@as []',
                'disable-user-extensions': 'true',
                'sets': [],
            }))
            fake = bin_dir / 'gsettings'
            fake.write_text(
                '#!/usr/bin/python3\n'
                'import json, os, sys\n'
                'p = os.environ["FAKE_GS_STATE"]\n'
                'd = json.load(open(p))\n'
                'if sys.argv[1] == "get": print(d[sys.argv[3]])\n'
                'elif sys.argv[1] == "set":\n'
                '    if sys.argv[3] == os.environ.get("DROP_SET"): sys.exit(0)\n'
                '    d[sys.argv[3]] = sys.argv[4]\n'
                '    d["sets"].append([sys.argv[3], sys.argv[4]])\n'
                '    json.dump(d, open(p, "w"))\n'
            )
            fake.chmod(0o755)
            env = {
                **os.environ,
                'PATH': f'{bin_dir}:{os.environ.get("PATH", "")}',
                'XDG_CONFIG_HOME': str(cfg),
                'FAKE_GS_STATE': str(state),
            }
            # gsettings can exit zero even when dconf could not commit.
            # Neither a failed first write nor a partial update is final.
            for key in ('disable-user-extensions', 'enabled-extensions'):
                with self.subTest(lost_write=key):
                    subprocess.run([sys.executable, str(helper)], env={**env, 'DROP_SET': key}, check=True)
                    self.assertFalse((cfg / 'aurora-topbar-enabled').exists())

            res = subprocess.run([sys.executable, str(helper)], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            d = json.loads(state.read_text())
            self.assertEqual(d['sets'], [['disable-user-extensions', 'false'], ['enabled-extensions', "['aurora-topbar@aurorasilicon.org']"]])
            stamp = cfg / 'aurora-topbar-enabled'
            self.assertTrue(stamp.exists())

            # An explicit opt-out needs no write and still completes setup.
            stamp.unlink()
            d.update({'disabled-extensions': d['enabled-extensions'], 'enabled-extensions': '@as []',
                      'disable-user-extensions': 'true', 'sets': []})
            state.write_text(json.dumps(d))
            subprocess.run([sys.executable, str(helper)], env=env, check=True)
            self.assertEqual(json.loads(state.read_text()), d)
            self.assertTrue(stamp.exists())


if __name__ == '__main__':
    unittest.main()
