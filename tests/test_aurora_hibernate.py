import configparser
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages/aurora-hibernate'
LAYOUT = 'ConditionPathExists=/proc/device-tree/chosen/aura,hibernate-layout'


def ini(path):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    parser.read_string(path.read_text())
    return parser


class AuroraHibernateTests(unittest.TestCase):
    def test_units_run_only_with_the_layout(self):
        for name in ('aurora-hibernate-setup.service', 'aurora-hibernate-audio.service'):
            self.assertIn(LAYOUT, (PKG / name).read_text().splitlines(), name)
        setup = ini(PKG / 'aurora-hibernate-setup.service')
        self.assertEqual(setup['Service']['Type'], 'oneshot')
        self.assertIn('display-manager.service', setup['Unit']['Before'].split())
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        self.assertIn('ln -s ../aurora-hibernate-setup.service '
                      '"$pkgdir/usr/lib/systemd/system/multi-user.target.wants/aurora-hibernate-setup.service"',
                      pkgbuild)
        self.assertIn("backup=('etc/aurora-hibernate.conf')", pkgbuild)

    def test_every_hibernation_requires_audio_off(self):
        dropin = ini(PKG / 'hibernate-audio.conf')['Unit']
        self.assertEqual((dropin['Requires'], dropin['After']),
                         ('aurora-hibernate-audio.service', 'aurora-hibernate-audio.service'))
        unit = ini(PKG / 'aurora-hibernate-audio.service')
        self.assertEqual(unit['Unit']['StopWhenUnneeded'], 'yes')
        self.assertEqual(unit['Service']['ExecStart'], '/usr/lib/aurora/aurora-hibernate-audio pre')
        # post runs after a refused or failed start too, so audio never stays unloaded and blocked by mistake.
        self.assertEqual(unit['Service']['ExecStopPost'], '/usr/lib/aurora/aurora-hibernate-audio post')
        self.assertIn('for name in systemd-hibernate systemd-hybrid-sleep systemd-suspend-then-hibernate; do',
                      (PKG / 'PKGBUILD').read_text())

    def test_setup_does_nothing_without_the_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            dt, power = Path(tmp) / 'dt', Path(tmp) / 'power'
            (dt / 'chosen').mkdir(parents=True)
            power.mkdir()
            (power / 'state').write_text('freeze mem disk\n')
            env = {'PATH': '/usr/bin:/bin', 'AURORA_HIBERNATE_CONF': str(Path(tmp) / 'none.conf'),
                   'AURORA_HIBERNATE_DT': str(dt), 'AURORA_HIBERNATE_POWER': str(power),
                   'AURORA_HIBERNATE_DROPIN': str(Path(tmp) / 'dropin.cfg')}
            run = lambda: subprocess.run(['bash', str(PKG / 'aurora-hibernate-setup')], env=env,
                                         capture_output=True, text=True, timeout=30)
            self.assertEqual((run().returncode, run().stdout), (0, ''))
            # The layout without a kernel that offers disk: nothing either.
            (dt / 'chosen/aura,hibernate-layout').write_bytes(b'\0' * 16)
            (power / 'state').write_text('freeze mem\n')
            result = run()
            self.assertEqual(result.returncode, 0)
            self.assertIn("no 'disk'", result.stdout)
            self.assertFalse((Path(tmp) / 'dropin.cfg').exists())

    def test_resume_words_reach_the_limine_command_line(self):
        script = (PKG / 'aurora-hibernate-setup').read_text()
        want = re.search(r'^want="(.*)"$', script, re.M)[1].replace('\\"', '"').replace('\\$', '$')
        line = want.replace('$uuid', '0a1b2c3d-1111-2222-3333-444455556666').replace('$offset', '1050944')
        with tempfile.TemporaryDirectory() as tmp:
            fstab, dropins = Path(tmp) / 'fstab', Path(tmp) / 'grub.d'
            dropins.mkdir()
            fstab.write_text('UUID=0a1b2c3d-1111-2222-3333-444455556666 / btrfs subvol=root 0 0\n')
            (dropins / '50-aurora-user4k.cfg').write_text('GRUB_CMDLINE_LINUX="${GRUB_CMDLINE_LINUX:+$GRUB_CMDLINE_LINUX }user4k=on"\n')
            (dropins / '60-aurora-hibernate.cfg').write_text(line + '\n')
            out = subprocess.run(['bash', str(ROOT / 'packages/aurora-boot/aurora-limine-cmdline')],
                                 env={'PATH': '/usr/bin:/bin', 'AURORA_LIMINE_FSTAB': str(fstab),
                                      'AURORA_LIMINE_GRUB_DEFAULT': str(Path(tmp) / 'grub'),
                                      'AURORA_LIMINE_GRUB_DROPINS': str(dropins)},
                                 capture_output=True, text=True, timeout=30, check=True).stdout.split()
        self.assertIn('user4k=on', out)
        self.assertEqual(out[-2:], ['resume=UUID=0a1b2c3d-1111-2222-3333-444455556666', 'resume_offset=1050944'])

    def test_audio_finds_the_internal_cards_only(self):
        script = (PKG / 'aurora-hibernate-audio').read_text()
        cards = re.search(r"^cards\(\) \{ awk '(.*)' /proc/asound/cards", script, re.M)[1]
        sample = (' 0 [AppleJ815HPAI  ]: aop_audio - MacBook Air J815 HPAI\n'
                  '                      MacBook Air J815 High-Power Audio Interface\n'
                  ' 1 [AppleJ815      ]: macaudio - MacBook Air J815\n'
                  '                      MacBook Air J815\n'
                  ' 8 [USBC           ]: apple_dcp - Apple USB-C DisplayPort\n'
                  '                      Apple USB-C DisplayPort audio\n')
        out = subprocess.run(['awk', cards], input=sample, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.split(), ['0', '1'])
        with tempfile.TemporaryDirectory() as tmp:
            # post with no state from a pre: nothing to do.
            result = subprocess.run(['sh', str(PKG / 'aurora-hibernate-audio'), 'post'],
                                    env={'PATH': '/usr/bin:/bin', 'AURORA_HIBERNATE_STATE': str(Path(tmp) / 'none')},
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_kernel_and_boot_package(self):
        config = (ROOT / 'packages/linux-aurora/config').read_text().splitlines()
        # The aura layout check (aurora-silicon/linux#4187) comes with hibernation, never hibernation alone.
        for line in ('CONFIG_HIBERNATION=y', 'CONFIG_APPLE_AURA_HIBERNATE=y'):
            self.assertIn(line, config)
        self.assertIn("'aurora-hibernate'", (ROOT / 'packages/aurora-boot/PKGBUILD').read_text())


if __name__ == '__main__':
    unittest.main()
