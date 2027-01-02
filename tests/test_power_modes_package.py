"""aurora-power-budget ships aurora-power-modes, and pacman applies its presets."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages/aurora-firstboot'
PKGBUILD = (PACKAGE / 'PKGBUILD').read_text()
MARKER = '/var/lib/aurora/power-modes-preset-done'


def body(name):
    return PKGBUILD.split(f'package_{name}() {{', 1)[1].split('\n}', 1)[0]


def preset(name):
    """The units a split package's preset file enables."""
    text = body(name).split("<<'EOF'\n", 1)[1].split('\nEOF', 1)[0]
    return [line.split()[1] for line in text.splitlines() if line.startswith('enable ')]


def functions(script):
    """A scriptlet's functions, by name."""
    return {m.group(1): m.group(2) for m in re.finditer(r'(?ms)^(\w+)\(\) \{\n(.*?)^\}', script)}


class PowerModesPackageTests(unittest.TestCase):
    def setUp(self):
        self.budget = body('aurora-power-budget')
        self.script = (PACKAGE / 'aurora-power-budget.install').read_text()

    def test_config_is_under_etc_and_kept_across_upgrades(self):
        self.assertIn('make -C "aurora-platform-$_commit" install-power DESTDIR="$pkgdir" PREFIX=/usr SYSCONFDIR=/etc',
                      self.budget)
        self.assertIn("backup=('etc/aurora/power-modes.conf')", self.budget)
        self.assertIn('install -dm755 "$pkgdir/var/lib/aurora"', self.budget)

    def test_both_power_units_are_enabled_by_preset(self):
        self.assertEqual(preset('aurora-power-budget'), ['aurora-power-budget.service', 'aurora-power-modes.service'])

    def test_every_package_with_a_preset_applies_it_on_install(self):
        # pacman runs no presets: each split package that ships one has an
        # install script whose post_install presets exactly those units.
        for name in ('aurora-firstboot', 'aurora-power-budget', 'aurora-secboot'):
            with self.subTest(package=name):
                self.assertIn(f'  install={name}.install\n', body(name))
                post = functions((PACKAGE / f'{name}.install').read_text())['post_install']
                line = next(l for l in post.splitlines() if 'preset' in l)
                self.assertEqual(line.split(' >')[0], '  systemctl --preset-mode=enable-only preset ' +
                                 ' '.join(preset(name)))
        self.assertNotIn('install=', body('aurora-gamemode'))

    def test_every_enabled_unit_is_disabled_on_removal(self):
        for name in ('aurora-firstboot', 'aurora-power-budget', 'aurora-secboot'):
            with self.subTest(package=name):
                remove = functions((PACKAGE / f'{name}.install').read_text())['pre_remove']
                line = next(l for l in remove.splitlines() if 'systemctl disable' in l)
                self.assertEqual(line.split('disable', 1)[1].replace('--now', '').split('>')[0].split(), preset(name))

    def test_upgrades_never_restart_first_boot_setup(self):
        upgrade = functions((PACKAGE / 'aurora-firstboot.install').read_text())['post_upgrade']
        self.assertNotIn('systemctl', upgrade)
        self.assertNotIn('restart', (PACKAGE / 'aurora-firstboot.install').read_text().replace('restarts', ''))

    @unittest.skipUnless(shutil.which('sh'), 'needs sh')
    def test_presets_follow_budget_state_and_marker(self):
        # Run the functions with systemctl, mkdir, touch and rm kept inside a
        # scratch root: which units each transaction presets.
        def run(function, *, marker, budget):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                if marker:
                    (root / 'var/lib/aurora').mkdir(parents=True)
                    (root / MARKER[1:]).touch()
                script = self.script.replace('/var/lib/aurora', f'{root}/var/lib/aurora')
                stub = f"""systemctl() {{
  case "$*" in
    *is-enabled*) echo {budget}; return {0 if budget == 'enabled' else 1};;
    *) printf '%s\\n' "$*" >> {root}/calls;;
  esac
}}
"""
                subprocess.run(['sh', '-euc', stub + script + f'\n{function} 0.1.13-7 0.1.13-6\n'], check=True)
                calls = (root / 'calls').read_text().splitlines() if (root / 'calls').exists() else []
                if function == 'post_upgrade':
                    self.assertIn('try-restart aurora-power-budget.service aurora-power-modes.service', calls)
                return [c for c in calls if ' preset ' in f' {c} '], (root / MARKER[1:]).exists()

        both = '--preset-mode=enable-only preset aurora-power-budget.service aurora-power-modes.service'
        modes = '--preset-mode=enable-only preset aurora-power-modes.service'
        self.assertEqual(run('post_install', marker=False, budget='disabled'), ([both], True))
        self.assertEqual(run('post_upgrade', marker=False, budget='enabled'), ([modes], True))
        # The administrator disabled aurora-power-budget: the new unit stays off, for good.
        self.assertEqual(run('post_upgrade', marker=False, budget='disabled'), ([], True))
        self.assertEqual(run('post_upgrade', marker=False, budget='masked'), ([], True))
        # Failure to query the unit is not an administrator opt-out.
        self.assertEqual(run('post_upgrade', marker=False, budget='not-found'), ([], False))
        # A later upgrade never presets again.
        self.assertEqual(run('post_upgrade', marker=True, budget='enabled'), ([], True))
        self.assertEqual(run('pre_remove', marker=True, budget='enabled'), ([], False))

    @unittest.skipUnless(shutil.which('systemctl'), 'needs systemctl --root')
    def test_failed_preset_is_retried_on_upgrade(self):
        for transaction in ('post_install', 'post_upgrade'):
            with self.subTest(transaction=transaction), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                units = root / 'usr/lib/systemd/system'
                units.mkdir(parents=True)
                presets = root / 'usr/lib/systemd/system-preset'
                presets.mkdir()
                names = preset('aurora-power-budget')
                (presets / '90-aurora-power-budget.preset').write_text(
                    ''.join(f'enable {name}\n' for name in names))
                for name in names:
                    (units / name).write_text('[Service]\nExecStart=/bin/true\n'
                                              '[Install]\nWantedBy=multi-user.target\n')
                wants = root / 'etc/systemd/system/multi-user.target.wants'
                wants.mkdir(parents=True)
                (wants / names[0]).symlink_to('/usr/lib/systemd/system/' + names[0])
                modes = wants / names[1]
                marker = root / MARKER[1:]
                script = self.script.replace('/var/lib/aurora', '"$root"/var/lib/aurora')

                def run(action):
                    wrapper = """root=$1
systemctl() {
  if [ "$1" = try-restart ]; then return 0; fi
  command systemctl --root="$root" "$@"
}
"""
                    subprocess.run(['sh', '-euc', wrapper + script + '\n' + action, 'test', tmp], check=True)

                # A nonempty file blocks the enable symlink. systemd 263
                # treats an empty file as a mask and removes it on preset.
                modes.write_text('blocked\n')
                run(transaction)
                self.assertFalse(marker.exists())
                self.assertEqual(modes.read_text(), 'blocked\n')
                modes.unlink()
                run('post_upgrade')
                self.assertTrue(modes.is_symlink())
                self.assertTrue(marker.exists())
                # A subsequent administrator disable must stick.
                modes.unlink()
                run('post_upgrade')
                self.assertFalse(modes.is_symlink())

    def test_scriptlets_are_valid_sh(self):
        for path in sorted(PACKAGE.glob('*.install')):
            with self.subTest(script=path.name):
                subprocess.run(['sh', '-n', str(path)], check=True)

    def test_power_defaults_still_come_first(self):
        # aurora-power-modes records the values it finds at start as its baseline.
        unit = (ROOT / 'packages/aurora-system-fixes/aurora-power-defaults.service').read_text()
        self.assertRegex(unit, r'(?m)^Before=.*\baurora-power-modes\.service\b')


if __name__ == '__main__':
    unittest.main()
