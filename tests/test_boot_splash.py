"""The splash comes up early and GRUB leaves the boot logo on screen (Fedora #148, #149, #151)."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT/'packages/aurora-boot'
PLYMOUTH = ROOT/'packages/plymouth'
DROPIN = BOOT/'40-aurora-console.cfg'


def grub(defaults):
    """grub-mkconfig sources /etc/default/grub, then each grub.d drop-in."""
    script = (defaults + '\n. "$1"\nprintf "%s|%s|%s" "${GRUB_TERMINAL_OUTPUT-}" '
              '"${GRUB_TIMEOUT_STYLE-}" "${GRUB_TIMEOUT-}"')
    return subprocess.run(['sh', '-c', script, 'sh', str(DROPIN)], check=True,
                          capture_output=True, text=True).stdout.split('|')


class BootSplashTests(unittest.TestCase):
    def test_initramfs_coldplugs_the_display_before_the_other_devices(self):
        hooks = subprocess.run(['bash', '-c', 'source "$1"; printf "%s\\n" "${HOOKS[@]}"', 'test',
                                str(BOOT/'90-aurora.conf')], check=True, capture_output=True, text=True).stdout.split()
        self.assertIn('aurora-early-kms', hooks)
        install = (BOOT/'aurora-early-kms.install').read_text()
        for line in ("add_module 'appledrm?'", 'add_binary bash', 'add_binary udevadm',
                     'add_file /usr/libexec/aurora/aurora-early-kms',
                     'add_file /usr/lib/aurora/initrd/aurora-early-kms.service /usr/lib/systemd/system/aurora-early-kms.service',
                     'add_symlink /usr/lib/systemd/system/sysinit.target.wants/aurora-early-kms.service ../aurora-early-kms.service'):
            self.assertIn('\n  ' + line + '\n', install)
        unit = (BOOT/'aurora-early-kms.service').read_text()
        self.assertIn('\nDefaultDependencies=no\n', unit)
        self.assertIn('\nAfter=systemd-udevd.service\n', unit)
        self.assertIn('\nBefore=systemd-udev-trigger.service plymouth-start.service\n', unit)
        self.assertIn('\nExecStart=/usr/libexec/aurora/aurora-early-kms\n', unit)
        script = (BOOT/'aurora-early-kms').read_text()
        self.assertIn('*Capple,*display-subsystem|*Capple,*display-subsystemC*|*Capple,*dcp|*Capple,*dcpC*|*Capple,*dcpext|*Capple,*dcpextC*)', script)
        # appledrm waits for every DCP: an external DCP's Type-C/DP chain comes up with it.
        case_patterns = set()
        for line in script.splitlines():
            stripped = line.strip()
            if stripped.endswith(') ;;'):
                case_patterns.update(stripped[:-4].split('|'))
        for pat in ('*Capple,*atcphy*', '*Capple,*-dp-phy', '*Capple,*-combo-phy',
                    '*Capple,*-dptx-phy', '*Capple,*-display-crossbar',
                    '*Capple,*-i2cC*', '*Capple,i2c', '*Capple,*spmi', '*Capple,*-usb4-acio', '*Capple,*-usb4-nhi'):
            self.assertIn(pat, case_patterns)
        for module in ('i2c-pasemi-platform', 'phy-apple-atc', 'phy-ti-cd2e22', 'tps6598x', 'spmi-apple-controller', 'sn201202x', 'thunderbolt_apple'):
            self.assertIn(f"\n  add_module '{module}?'\n", install)
        self.assertIn('"$dev"/supplier:*', script)
        self.assertTrue(script.rstrip().endswith('udevadm trigger --action=add --subsystem-match=drm'))
        # It queues the display ahead of the coldplug but never waits for it.
        self.assertNotIn('--settle', script)
        self.assertNotIn('udevadm settle', script)
        subprocess.run(['bash', '-n', str(BOOT/'aurora-early-kms')], check=True)
        pkgbuild = (BOOT/'PKGBUILD').read_text()
        for line in ('install -Dm644 aurora-early-kms.install "$pkgdir/usr/lib/initcpio/install/aurora-early-kms"',
                     'install -Dm755 aurora-early-kms "$pkgdir/usr/libexec/aurora/aurora-early-kms"',
                     'install -Dm644 aurora-early-kms.service "$pkgdir/usr/lib/aurora/initrd/aurora-early-kms.service"'):
            self.assertIn(line, pkgbuild)
        hook = (BOOT/'aurora-boot.hook').read_text().splitlines()
        for target in ('usr/lib/initcpio/install/aurora-early-kms', 'usr/libexec/aurora/aurora-early-kms',
                       'usr/lib/aurora/initrd/aurora-early-kms.service'):
            self.assertIn('Target = ' + target, hook)

    def test_plymouth_starts_without_waiting_for_the_coldplug(self):
        patch = (PLYMOUTH/'0001-systemd-units-Start-plymouthd-without-waiting-for-coldplug.patch').read_text()
        self.assertIn('\n+After=systemd-vconsole-setup.service systemd-udevd.service dracut-pre-trigger.service\n', patch)
        self.assertIn('patch -Np1 -i "$srcdir/0001-systemd-units-Start-plymouthd-without-waiting-for-coldplug.patch"',
                      (PLYMOUTH/'PKGBUILD').read_text())

    def test_plymouth_keeps_drm_fbdevs_off_the_frame_buffer_plugin(self):
        # Fedora's carry, byte for byte: a DRM-emulated fbdev is the DRM device
        # plymouth already drives, whatever udev has enumerated so far.
        name = '0001-ply-device-manager-Fix-race-in-fb_device_has_drm_dev.patch'
        patch = (PLYMOUTH/name).read_text()
        self.assertIn('drmfb', patch)
        pkgbuild = (PLYMOUTH/'PKGBUILD').read_text()
        apply = f'patch -Np1 -i "$srcdir/{name}"'
        self.assertIn(apply, pkgbuild)
        # git cherry-pick needs a clean tree for ply-device-manager.c.
        self.assertGreater(pkgbuild.index(apply), pkgbuild.index('git cherry-pick -n cea90be39d263e388003a07d125b469c0803d55c'))

    def test_a_serial_console_does_not_force_the_text_splash(self):
        def cmdline(defaults):
            script = defaults + '\n. "$1"\nprintf "%s" "${GRUB_CMDLINE_LINUX-}"'
            return subprocess.run(['sh', '-c', script, 'sh', str(DROPIN)], check=True,
                                  capture_output=True, text=True).stdout
        self.assertEqual(cmdline('GRUB_CMDLINE_LINUX=""'), 'plymouth.ignore-serial-consoles')
        self.assertEqual(cmdline('GRUB_CMDLINE_LINUX="rw"'), 'rw plymouth.ignore-serial-consoles')
        # Already there, on either line: added once only.
        self.assertEqual(cmdline('GRUB_CMDLINE_LINUX_DEFAULT="quiet plymouth.ignore-serial-consoles"'), '')

    def test_grub_stays_on_the_console_unless_the_owner_chose(self):
        arch = 'GRUB_TIMEOUT=5\nGRUB_TIMEOUT_STYLE=menu\n#GRUB_TERMINAL_OUTPUT=console'
        self.assertEqual(grub(arch), ['console', 'hidden', '1'])
        # Unset or empty defaults (e.g. Limine-native images without grub's
        # default file) resolve to GRUB's built-in menu + 5 and must become
        # hidden + 1 too, so limine-visible and aurora-limine-update do not
        # fall back to a visible 5-second menu.
        self.assertEqual(grub(''), ['console', 'hidden', '1'])
        self.assertEqual(grub('GRUB_CMDLINE_LINUX="rootflags=subvol=root"'), ['console', 'hidden', '1'])
        self.assertEqual(grub('GRUB_TIMEOUT=""\nGRUB_TIMEOUT_STYLE=""'), ['console', 'hidden', '1'])
        self.assertEqual(grub('GRUB_TIMEOUT=5'), ['console', 'hidden', '1'])
        self.assertEqual(grub('GRUB_TIMEOUT_STYLE=menu'), ['console', 'hidden', '1'])
        # The owner's own choices win, even when only one variable is set.
        self.assertEqual(grub(arch + '\nGRUB_TERMINAL_OUTPUT=gfxterm'), ['gfxterm', 'hidden', '1'])
        self.assertEqual(grub('GRUB_TIMEOUT=5\nGRUB_TIMEOUT_STYLE=countdown'), ['console', 'countdown', '5'])
        self.assertEqual(grub('GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu'), ['console', 'menu', '10'])
        self.assertEqual(grub('GRUB_TIMEOUT=10'), ['console', '', '10'])
        self.assertEqual(grub('GRUB_TIMEOUT=-1'), ['console', '', '-1'])
        self.assertEqual(grub('GRUB_TIMEOUT=0'), ['console', '', '0'])
        self.assertEqual(grub('GRUB_TIMEOUT_STYLE=countdown'), ['console', 'countdown', ''])
        self.assertEqual(grub('GRUB_TIMEOUT=0\nGRUB_TIMEOUT_STYLE=hidden'), ['console', 'hidden', '0'])
        pkgbuild = (BOOT/'PKGBUILD').read_text()
        self.assertIn('install -Dm644 40-aurora-console.cfg "$pkgdir/etc/default/grub.d/40-aurora-console.cfg"', pkgbuild)
        self.assertIn('install -Dm644 aurora-grub.hook "$pkgdir/usr/share/libalpm/hooks/95-aurora-grub.hook"', pkgbuild)
        # pacman runs hooks in name order; grub-mkconfig must see the kernel that
        # 90-mkinitcpio-install puts back in /boot.
        self.assertGreater('95-aurora-grub.hook', '90-mkinitcpio-install.hook')
        hook = (BOOT/'aurora-grub.hook').read_text()
        self.assertIn('\nTarget = etc/default/grub.d/40-aurora-console.cfg\n', hook)
        self.assertIn('\nTarget = etc/default/grub.d/50-aurora-user4k.cfg\n', hook)
        self.assertIn('\nTarget = usr/lib/modules/*/vmlinuz\n', hook)
        # A removed kernel or user4k=on fragment leaves grub.cfg too (alarm-aurora#286).
        self.assertIn('\nOperation = Remove\n', hook)
        self.assertIn("[ -f /boot/grub/grub.cfg ] && [ -x /usr/bin/grub-mkconfig ] || exit 0; "
                      "exec /usr/bin/grub-mkconfig -o /boot/grub/grub.cfg'", hook)

    def test_early_kms_skips_platform_crawl_on_plaintext_and_keeps_it_for_encrypted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdev = root / 'platform/display-subsystem'
            pdev.mkdir(parents=True)
            (pdev / 'modalias').write_text('of:Ndisplay-subsystemT(null)Capple,t6050-display-subsystem\n')
            tools = root / 'bin'
            tools.mkdir()
            calls = root / 'calls'
            udevadm = tools / 'udevadm'
            udevadm.write_text('#!/bin/sh\necho "$*" >> "$TEST_CALLS"\n')
            udevadm.chmod(0o755)
            stamp = root / 'initrd-plaintext-root'
            stamp.write_text('format=1\n')
            cmdline = root / 'cmdline'
            cmdline.write_text('root=UUID=424a4a29-3396-479d-85d8-f61b6e2755b8 rw quiet splash\n')
            base_env = dict(
                os.environ,
                PATH=f'{tools}:{os.environ["PATH"]}',
                TEST_CALLS=str(calls),
                AURORA_PLATFORM_DEVICES=str(root / 'platform'),
                AURORA_PLAINTEXT_STAMP=str(stamp),
                AURORA_INITRD_FIRSTBOOT=str(root / 'no-firstboot'),
                AURORA_CRYPTTAB_INITRAMFS=str(root / 'no-crypttab'),
                AURORA_KERNEL_CMDLINE=str(cmdline),
            )
            # Plaintext boot with stamp: triggers only existing DRM cards (simpledrm).
            subprocess.run(['bash', str(BOOT / 'aurora-early-kms')], env=base_env, check=True)
            self.assertEqual(calls.read_text().splitlines(),
                             ['trigger --action=add --subsystem-match=drm'])

            # Encrypted cmdline (rd.luks) or missing stamp: runs full Apple display coldplug.
            for label, override in (
                ('rd.luks', dict(cmdline='root=UUID=424a4a29-3396-479d-85d8-f61b6e2755b8 rd.luks.name=x=root')),
                ('mapper root', dict(cmdline='root=/dev/mapper/root rw')),
                ('no stamp', dict(stamp=str(root / 'absent-stamp'))),
                ('firstboot marker', dict(firstboot=True)),
            ):
                with self.subTest(label):
                    calls.unlink(missing_ok=True)
                    env = dict(base_env)
                    if 'cmdline' in override:
                        c = root / f'cmdline-{label.replace(" ", "_")}'
                        c.write_text(override['cmdline'] + '\n')
                        env['AURORA_KERNEL_CMDLINE'] = str(c)
                    if 'stamp' in override:
                        env['AURORA_PLAINTEXT_STAMP'] = override['stamp']
                    if override.get('firstboot'):
                        fb = root / 'firstboot-marker'
                        fb.write_text('')
                        env['AURORA_INITRD_FIRSTBOOT'] = str(fb)
                    subprocess.run(['bash', str(BOOT / 'aurora-early-kms')], env=env, check=True)
                    out = calls.read_text().splitlines()
                    self.assertEqual(len(out), 3, f'{label}: {out}')
                    self.assertIn('display-subsystem', out[0])
                    self.assertIn('--subsystem-match=spmi', out[1])
                    self.assertEqual(out[2], 'trigger --action=add --subsystem-match=drm')

    def test_kms_handover_skips_wait_on_plaintext_and_waits_on_encrypted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dsub = root / 'platform/display-subsystem'
            (dsub / 'drm/card1').mkdir(parents=True)
            tools = root / 'bin'
            tools.mkdir()
            calls = root / 'calls'
            (tools / 'udevadm').write_text('#!/bin/sh\necho "udevadm $*" >> "$TEST_CALLS"\n')
            (tools / 'udevadm').chmod(0o755)
            findmnt = tools / 'findmnt'
            findmnt.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_SYSROOT_SRC"\n')
            findmnt.chmod(0o755)
            cmdline = root / 'cmdline'
            cmdline.write_text('root=UUID=424a4a29-3396-479d-85d8-f61b6e2755b8 rw quiet splash\n')
            base_env = dict(
                os.environ,
                PATH=f'{tools}:{os.environ["PATH"]}',
                TEST_CALLS=str(calls),
                TEST_SYSROOT_SRC='/dev/nvme0n1p6[/root]',
                AURORA_PLATFORM_DEVICES=str(root / 'platform'),
                AURORA_INITRD_FIRSTBOOT=str(root / 'no-firstboot'),
                AURORA_CRYPTTAB_INITRAMFS=str(root / 'no-crypttab'),
                AURORA_MAPPER_ROOT=str(root / 'no-mapper-root'),
                AURORA_KERNEL_CMDLINE=str(cmdline),
                AURORA_SYSROOT='/sysroot',
            )
            # Plaintext /sysroot: exits immediately without waiting on appledrm.
            subprocess.run(['bash', str(BOOT / 'aurora-early-kms-wait')], env=base_env, check=True)
            self.assertFalse(calls.exists())

            # Encrypted /sysroot (/dev/mapper/root, dm-0, rd.luks, or firstboot): waits for card1.
            for label, env_extra in (
                ('dm-crypt sysroot', {'TEST_SYSROOT_SRC': '/dev/mapper/root[/root]'}),
                ('dm-0 sysroot', {'TEST_SYSROOT_SRC': '/dev/dm-0[/root]'}),
                ('mapper node present', {'AURORA_MAPPER_ROOT': str(cmdline)}),
                ('firstboot marker', {'AURORA_INITRD_FIRSTBOOT': str(cmdline)}),
            ):
                with self.subTest(label):
                    calls.unlink(missing_ok=True)
                    env = dict(base_env, **env_extra)
                    subprocess.run(['bash', str(BOOT / 'aurora-early-kms-wait')], env=env, check=True)
                    self.assertEqual(calls.read_text().splitlines(),
                                     ['udevadm wait --timeout=1 /dev/dri/card1'])

    def test_early_kms_install_stamps_only_finalized_plaintext_root(self):
        driver = (
            'add_module() { :; }; add_binary() { :; }; add_file() { :; }; add_symlink() { :; }\n'
            'source "$1"; build\n'
        )
        for label, expect_stamp, setup in (
            ('declined plaintext nvme', True, dict(src='/dev/nvme0n1p6[/root]', layout=True, phase='declined')),
            ('non-layout plaintext nvme', True, dict(src='/dev/nvme0n1p3', layout=False, phase=None)),
            ('encrypted finished', False, dict(src='/dev/mapper/root[/root]', layout=True, phase='finished')),
            ('fresh image loop', False, dict(src='/dev/loop0p3', layout=True, phase=None, pending=True)),
            ('pending firstboot', False, dict(src='/dev/nvme0n1p6[/root]', layout=True, phase='declined', pending=True)),
            ('active crypttab', False, dict(src='/dev/nvme0n1p6[/root]', layout=True, phase='declined', crypttab='root UUID=x none luks\n')),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                br = root / 'buildroot'
                br.mkdir()
                fb = root / 'firstboot'
                fb.mkdir()
                if setup.get('pending'):
                    (fb / 'pending').write_text('')
                layout = root / 'image-layout'
                if setup.get('layout'):
                    layout.write_text('format=1\n')
                enc = root / 'encrypt.state'
                if setup.get('phase') is not None:
                    enc.write_text(f'format=1\nphase={setup["phase"]}\n')
                ctab = root / 'crypttab.initramfs'
                if setup.get('crypttab') is not None:
                    ctab.write_text(setup['crypttab'])
                env = dict(
                    os.environ,
                    BUILDROOT=str(br),
                    AURORA_FIRSTBOOT_STATE=str(fb),
                    AURORA_IMAGE_LAYOUT=str(layout),
                    AURORA_ENCRYPT_STATE=str(enc),
                    AURORA_CRYPTTAB_INITRAMFS=str(ctab),
                    AURORA_ROOT_SOURCE=setup['src'],
                )
                subprocess.run(['bash', '-c', driver, 'test', str(BOOT / 'aurora-early-kms.install')],
                               env=env, check=True)
                self.assertEqual((br / 'etc/aurora/initrd-plaintext-root').is_file(), expect_stamp)


if __name__ == '__main__':
    unittest.main()
