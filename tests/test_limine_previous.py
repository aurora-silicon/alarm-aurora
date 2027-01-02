"""aurora-limine-update's previous kernel: the replaced kernel that this boot runs stays on the ESP with
its modules, as a menu entry after the new one, and never keeps the new kernel from being written."""
import os
import shutil
import unittest

import test_limine_boot as lb
from test_limine_boot import BOOT, PKGBUILD, UUID, run, write

OLD, NEW, NEWER = '7.3.0-1-90-ARCH', '7.4.0-1-3-ARCH', '7.4.1-1-1-ARCH'
UPDATE = str(BOOT / 'aurora-limine-update')


@unittest.skipUnless(lb.LINUX, 'aurora-limine-update uses GNU stat and df')
class PreviousKernelTests(lb.Fixture):
    ctxr = lb.UpdateTests.ctxr

    def setUp(self):
        super().setUp()
        self.modules = self.root / 'usr/lib/modules'
        shutil.rmtree(self.modules)
        for name in ('linux-aurora-trial',):
            (self.root / f'boot/vmlinuz-{name}').unlink()
            (self.root / f'boot/initramfs-{name}.img').unlink()
        self.kept = self.root / 'usr/lib/aurora/previous-modules'
        self.off = self.root / 'etc/aurora/no-previous-kernel'
        self.cleanup_unit = self.root / 'usr/lib/systemd/system/linux-modules-cleanup.service'
        self.env.update(AURORA_LIMINE_RUNNING_RELEASE=OLD)
        self.dir = self.esp / 'Aurora/limine'
        self.previous = self.dir / '@previous'
        self.conf = self.esp / 'limine.conf'
        write(self.dir / 'state', 'native\n')
        self.install(OLD)

    def install(self, release, generation=None):
        """What the kernel package and mkinitcpio leave behind."""
        d = self.modules / release
        if generation:
            write(d / 'dtb-abi', f'{generation}\n')
        write(d / 'pkgbase', 'linux-aurora\n')
        write(d / 'vmlinuz', f'IMAGE {release}')
        write(d / 'dtbs/t6040.dtb', 'DTB')
        write(d / 'modules.dep', f'dep {release}')
        write(d / 'kernel/wifi.ko', f'KO {release}')
        write(self.root / 'boot/vmlinuz-linux-aurora', f'IMAGE {release}')
        write(self.root / 'boot/initramfs-linux-aurora.img', f'INITRD {release}')

    def remove(self, release):
        """pacman removes the files it owns, and the directory if nothing else is in it."""
        d = self.modules / release
        for f in ('pkgbase', 'vmlinuz', 'dtb-abi', 'dtbs/t6040.dtb', 'modules.dep', 'kernel/wifi.ko'):
            (d / f).unlink(missing_ok=True)
        for sub in ('dtbs', 'kernel', ''):
            if (d / sub).is_dir() and not list((d / sub).iterdir()):
                (d / sub).rmdir()

    def update(self, *args, check=True):
        return run([UPDATE, *args], self.env, check=check)

    def upgrade(self, old, new, check=True, generation=None):
        self.update('--keep-modules')
        self.remove(old)
        self.install(new, generation)
        result = self.update(check=check)
        return result

    def boot(self, release):
        self.env['AURORA_LIMINE_RUNNING_RELEASE'] = release

    def titles(self):
        return [l for l in self.conf.read_text().splitlines() if l.startswith('/')]

    def interrupt(self):
        """pacman stops while it unpacks: no hook after the transaction runs, and /boot is empty."""
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        for f in ('vmlinuz-linux-aurora', 'initramfs-linux-aurora.img'):
            (self.root / 'boot' / f).unlink()

    def test_the_next_start_puts_the_modules_back_after_an_interrupted_update(self):
        self.interrupt()
        (self.dir / 'state').unlink()   # the ESP is not mounted that early
        self.assertIn('pacman -S linux-aurora', self.update('--restore-modules').stdout)
        d = self.modules / OLD
        self.assertEqual((d / 'kernel/wifi.ko').read_text(), f'KO {OLD}')
        self.assertTrue((d / 'modules.dep').is_file())
        self.assertFalse((d / 'pkgbase').exists() or (d / 'vmlinuz').exists())
        # It does nothing when they are there, or for another kernel.
        self.assertEqual(self.update('--restore-modules').stdout, '')
        self.boot(NEW)
        self.assertEqual(self.update('--restore-modules').stdout, '')
        self.assertFalse((self.modules / NEW).exists())

    def test_a_retry_before_the_restart_keeps_the_modules_set_aside(self):
        self.interrupt()
        self.update('--keep-modules')
        self.assertTrue((self.kept / OLD / 'modules.dep').is_file())
        self.install(NEW)
        self.update()
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)', f'/Aurora Linux (previous kernel {OLD})'])
        self.assertEqual((self.modules / OLD / 'kernel/wifi.ko').read_text(), f'KO {OLD}')

    def test_the_unit_runs_before_drivers_load_on_every_install(self):
        unit = (BOOT / 'aurora-limine-modules.service').read_text()
        self.assertIn('ExecStart=/usr/lib/aurora/aurora-limine-update --restore-modules\n', unit)
        before = next(l for l in unit.splitlines() if l.startswith('Before='))
        for name in ('systemd-udevd.service', 'systemd-udev-trigger.service', 'systemd-modules-load.service'):
            self.assertIn(name, before)
        self.assertIn('sysinit.target.wants/aurora-limine-modules.service', PKGBUILD)

    def test_turned_off_it_leaves_nothing_behind(self):
        write(self.off, '')
        self.update()
        self.upgrade(OLD, NEW)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())
        self.assertFalse(self.kept.exists())
        self.assertFalse((self.modules / OLD).exists())
        self.assertEqual(sorted(p.name for p in (self.dir / 'linux-aurora').iterdir()), ['Image', 'initramfs.img'])

    def test_the_replaced_running_kernel_stays_as_the_second_entry_with_its_modules(self):
        self.update()
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.upgrade(OLD, NEW)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)', f'/Aurora Linux (previous kernel {OLD})'])
        self.assertIn('default_entry: 1\n', self.conf.read_text())
        self.assertEqual((self.previous / 'Image').read_text(), f'IMAGE {OLD}')
        self.assertEqual((self.previous / 'initramfs.img').read_text(), f'INITRD {OLD}')
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {NEW}')
        entry = self.conf.read_text().split(f'previous kernel {OLD})\n')[1]
        self.assertIn('path: boot():/Aurora/limine/@previous/Image\n', entry)
        self.assertIn('module_path: boot():/Aurora/limine/@previous/initramfs.img\n', entry)
        self.assertIn(f'cmdline: root=UUID={UUID} ', entry)
        old = self.modules / OLD
        self.assertEqual((old / 'kernel/wifi.ko').read_text(), f'KO {OLD}')
        self.assertEqual((old / 'modules.dep').read_text(), f'dep {OLD}')
        # update-aura, aurora-limine-check and the updater itself read these as an installed kernel.
        for name in ('pkgbase', 'vmlinuz', 'dtbs'):
            self.assertFalse((old / name).exists(), name)
        self.assertEqual(list(self.esp.rglob('*.new')), [])

    def test_running_again_in_the_same_boot_changes_nothing(self):
        self.update()
        self.upgrade(OLD, NEW)
        before = {p: p.read_bytes() for p in self.esp.rglob('*') if p.is_file()}
        self.update()
        self.assertEqual({p: p.read_bytes() for p in self.esp.rglob('*') if p.is_file()}, before)
        self.assertTrue((self.modules / OLD / 'modules.dep').exists())

    def test_a_kernel_that_never_started_does_not_replace_the_kept_one(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.upgrade(NEW, NEWER)     # still running OLD
        self.assertEqual(self.titles()[1], f'/Aurora Linux (previous kernel {OLD})')
        self.assertEqual((self.previous / 'Image').read_text(), f'IMAGE {OLD}')
        self.assertTrue((self.modules / OLD / 'modules.dep').exists())
        self.assertFalse((self.modules / NEW).exists())

    def test_the_next_upgrade_keeps_the_new_running_kernel_and_drops_the_older_one(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.boot(NEW)
        self.upgrade(NEW, NEWER)
        self.assertEqual(self.titles()[1:], [f'/Aurora Linux (previous kernel {NEW})'])
        self.assertEqual((self.previous / 'Image').read_text(), f'IMAGE {NEW}')
        self.assertFalse((self.modules / OLD).exists())
        self.assertTrue((self.modules / NEW / 'modules.dep').exists())

    def test_going_back_to_the_kept_release_leaves_the_package_s_modules_alone(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.remove(NEW)
        self.install(OLD)            # pacman -U --overwrite, from the previous kernel
        self.update()
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())
        for f in ('pkgbase', 'vmlinuz', 'modules.dep', 'kernel/wifi.ko'):
            self.assertTrue((self.modules / OLD / f).exists(), f)
        self.assertFalse((self.modules / OLD / '.aurora-previous').exists())

    def test_on_a_ctxr_mac_the_kept_kernel_is_the_uki_it_started_from(self):
        self.ctxr('apple,j704', 'apple,t8142', 'apple,arm-platform')
        write(self.root / 'proc/device-tree/chosen/aurora,ctxr-exec-window', b'\1')
        self.update()
        old = (self.dir / 'linux-aurora/linux.efi').read_bytes()
        self.upgrade(OLD, NEW)
        self.assertEqual((self.previous / 'linux.efi').read_bytes(), old)
        self.assertFalse((self.previous / 'Image').exists())
        self.assertIn('  protocol: efi\n  path: boot():/Aurora/limine/@previous/linux.efi\n', self.conf.read_text())

    def small_esp(self, free):
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\necho {free}\n', 0o755)

    def test_a_failed_initramfs_rename_leaves_a_matching_pair_on_the_menu(self):
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        self.install(NEW)
        write(self.bin / 'mv', '#!/bin/bash\ncase "${!#}" in */linux-aurora/initramfs.img) exit 1;; esac\n'
              'exec /usr/bin/mv "$@"\n', 0o755)
        self.assertNotEqual(self.update(check=False).returncode, 0)
        prefix = 'boot():/Aurora/limine/'
        files = [self.dir / line.split(prefix)[1] for line in self.conf.read_text().splitlines() if prefix in line]
        self.assertEqual([f.read_text() for f in files[:2]], [f'IMAGE {NEW}', f'INITRD {NEW}'])
        self.assertEqual([f.read_text() for f in files[2:]], [f'IMAGE {OLD}', f'INITRD {OLD}'])
        (self.bin / 'mv').unlink()
        self.update()
        self.assertNotIn('.next', self.conf.read_text())
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_text(), f'INITRD {NEW}')
        self.assertIn(f'/Aurora Linux (previous kernel {OLD})', self.titles())

    def test_after_a_cut_between_the_two_files_the_next_update_keeps_a_matching_pair(self):
        self.update()
        # Power goes when Image is refreshed and initramfs.img is still the old release's.
        write(self.bin / 'rm', '#!/bin/bash\ncase "$*" in *linux-aurora/initramfs.img) kill -9 $PPID; exit 1;; esac\n'
              'exec /usr/bin/rm "$@"\n', 0o755)
        self.assertNotEqual(self.upgrade(OLD, NEW, check=False).returncode, 0)
        (self.bin / 'rm').unlink()
        self.assertIn('Image.next', self.conf.read_text())
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {NEW}')
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_text(), f'INITRD {OLD}')
        self.boot(NEW)
        self.upgrade(NEW, NEWER)
        self.assertEqual(self.titles()[1:], [f'/Aurora Linux (previous kernel {NEW})'])
        self.assertEqual((self.previous / 'Image').read_text(), f'IMAGE {NEW}')
        self.assertEqual((self.previous / 'initramfs.img').read_text(), f'INITRD {NEW}')
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_text(), f'INITRD {NEWER}')

    def test_clean_fat_with_truncated_image_fails_the_update(self):
        self.update()
        image = self.dir / 'linux-aurora/Image'
        write(self.bin / 'fsck.vfat', f'#!/bin/sh\nprintf short > "{image}"\nexit 0\n', 0o755)
        result = self.upgrade(OLD, NEW, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('changed after the FAT check', result.stderr)
        write(self.bin / 'fsck.vfat', '#!/bin/sh\nexit 0\n', 0o755)
        self.update()
        self.assertEqual(image.read_text(), f'IMAGE {NEW}')

    def test_pair_fits_without_fallback_and_running_modules_stay(self):
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        self.install(NEW)
        self.small_esp(4194304 + 512)
        # Make the outgoing image too large for an additional fallback.
        write(self.dir / 'linux-aurora/Image', b'o' * 1024)
        self.assertIn('no room to keep', self.update().stdout)
        self.assertFalse(self.previous.exists())
        self.assertEqual((self.modules / OLD / 'kernel/wifi.ko').read_text(), f'KO {OLD}')
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {NEW}')
        self.boot(NEW)
        self.update()
        self.assertFalse((self.modules / OLD).exists())

    def test_retry_can_reclaim_inactive_copies_before_checking_space(self):
        self.update()
        write(self.bin / 'mv', '#!/bin/bash\ncase "${!#}" in */linux-aurora/Image) exit 1;; esac\n'
              'exec /usr/bin/mv "$@"\n', 0o755)
        self.assertNotEqual(self.upgrade(OLD, NEW, check=False).returncode, 0)
        self.assertIn('initramfs.img.next', self.conf.read_text())
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_text(), f'INITRD {OLD}')
        (self.bin / 'mv').unlink()
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\n[ -e "{self.dir}/linux-aurora/initramfs.img" ] && echo 4096 || echo 99999999\n', 0o755)
        self.update()
        self.assertNotIn('.next', self.conf.read_text())
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_text(), f'INITRD {NEW}')
        self.assertIn(f'/Aurora Linux (previous kernel {OLD})', self.titles())

    def test_a_full_esp_refuses_to_split_the_live_kernel_and_initramfs(self):
        self.update()
        # Room for one staged file and its margin, not for both halves of the incoming pair.
        big = 6 * 1024 * 1024
        for f in ('vmlinuz-linux-aurora', 'initramfs-linux-aurora.img'):
            write(self.root / 'boot' / f, b'o' * big)
        write(self.modules / OLD / 'vmlinuz', b'o' * big)
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        self.install(NEW)
        for f in ('vmlinuz-linux-aurora', 'initramfs-linux-aurora.img'):
            write(self.root / 'boot' / f, b'n' * big)
        self.small_esp(big + 4194304 + 4096)
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('needs', result.stderr)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertEqual((self.dir / 'linux-aurora/Image').read_bytes(), b'o' * big)
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_bytes(), b'o' * big)
        self.assertFalse(self.previous.exists())
        self.assertTrue((self.modules / OLD / "modules.dep").exists())

    def test_room_lost_to_fat_clusters_gives_up_the_previous_kernel(self):
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        self.install(NEW)
        # Enough for both by size; once the old kernel is copied, less is left than the new one needs.
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\n[ -e "{self.previous}/release" ] && echo 4194304 || echo 4195000\n', 0o755)
        result = self.update()
        self.assertIn('no room to keep', result.stdout)
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {NEW}')
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())
        self.assertTrue((self.modules / OLD / 'kernel/wifi.ko').exists())
        self.boot(NEW)
        self.update()
        self.assertFalse((self.modules / OLD).exists())
        self.assertFalse(self.kept.exists())

    def test_without_room_for_the_new_kernel_the_running_one_gets_its_modules_back(self):
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        self.install(NEW)
        write(self.root / 'boot/initramfs-linux-aurora.img', b'n' * (6 * 1024 * 1024))
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\necho {5 * 1024 * 1024}\n', 0o755)
        menu = self.conf.read_text()
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f'keeps starting {OLD}, and its modules are back', result.stdout)
        self.assertEqual(self.conf.read_text(), menu)
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {OLD}')
        self.assertEqual((self.modules / OLD / 'kernel/wifi.ko').read_text(), f'KO {OLD}')
        self.assertFalse((self.modules / OLD / 'pkgbase').exists())
        self.assertFalse(self.kept.exists())
        # Once there is room, the new kernel follows, and the old modules go when it runs.
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\necho {500 * 1024 * 1024}\n', 0o755)
        self.update()
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {NEW}')
        self.boot(NEW)
        self.update()
        self.assertFalse((self.modules / OLD).exists())

    def test_a_run_during_the_transaction_leaves_the_modules_for_the_last_one(self):
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        self.install(NEW)
        initramfs = self.root / 'boot/initramfs-linux-aurora.img'
        initramfs.rename(self.root / 'boot/later')   # mkinitcpio has not written it yet
        self.assertNotIn('modules are back', self.update(check=False).stdout)
        self.assertTrue((self.kept / OLD / 'modules.dep').exists())
        (self.root / 'boot/later').rename(initramfs)
        self.update()
        self.assertEqual(self.titles()[1], f'/Aurora Linux (previous kernel {OLD})')
        self.assertFalse(self.kept.exists())

    def test_a_first_write_that_fails_gives_the_running_kernel_its_modules_back(self):
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        self.install(NEW)
        write(self.bin / 'install', '#!/bin/sh\ncase "$*" in *linux-aurora/Image.next.new) exit 1;; esac\n'
              'exec /usr/bin/install "$@"\n', 0o755)
        self.assertNotEqual(self.update(check=False).returncode, 0)
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {OLD}')
        self.assertEqual((self.modules / OLD / 'modules.dep').read_text(), f'dep {OLD}')

    def test_a_kept_kernel_makes_way_when_the_new_one_needs_its_space(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.boot(NEW)
        big = 6 * 1024 * 1024
        write(self.root / 'boot/initramfs-linux-aurora.img', b'n' * big)   # same release, larger initramfs
        # Free space grows once the kept copy is gone.
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\n[ -e "{self.previous}" ] && echo 4096 || echo {4 * big}\n', 0o755)
        self.update()
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_bytes(), b'n' * big)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())
        self.assertFalse((self.modules / OLD).exists())

    def upgrade_with_a_failing(self, name, script):
        self.update()
        self.update('--keep-modules')
        self.remove(OLD)
        self.install(NEW)
        write(self.bin / name, script, 0o755)
        result = self.update()
        self.assertEqual(self.titles()[0], '/Aurora Linux (linux-aurora)')
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {NEW}')
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_text(), f'INITRD {NEW}')
        return result

    def test_a_failed_copy_of_the_old_kernel_does_not_stop_the_new_one(self):
        result = self.upgrade_with_a_failing(
            'install', '#!/bin/sh\ncase "$*" in *@previous/initramfs*) exit 1;; esac\nexec /usr/bin/install "$@"\n')
        self.assertIn(f'cannot keep {OLD}', result.stdout)
        self.assertEqual(len(self.titles()), 1)
        self.assertFalse(self.previous.exists())
        self.assertTrue((self.modules / OLD / 'kernel/wifi.ko').exists())
        self.boot(NEW)
        self.update()
        self.assertFalse((self.modules / OLD).exists())

    def test_modules_that_cannot_go_back_do_not_stop_the_new_kernel(self):
        result = self.upgrade_with_a_failing(
            'cp', '#!/bin/sh\ncase "$1" in -aln) exit 1;; esac\nexec /usr/bin/cp "$@"\n')
        self.assertIn(f'cannot put the modules of {OLD} back', result.stdout)
        self.assertEqual(len(self.titles()), 1)
        self.assertFalse(self.previous.exists())

    def test_an_esp_too_full_for_a_new_menu_still_drops_the_old_kernel(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.boot(NEW)
        write(self.root / 'boot/initramfs-linux-aurora.img', 'REBUILT')
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\n[ -e "{self.previous}/release" ] && echo 0 || echo 99999999\n', 0o755)
        write(self.bin / 'awk', '#!/bin/sh\ncase "$*" in *@previous*) exit 1;; esac\nexec /usr/bin/awk "$@"\n', 0o755)
        self.update()
        self.assertEqual((self.dir / 'linux-aurora/initramfs.img').read_text(), 'REBUILT')
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())

    def test_a_copy_left_by_a_cut_off_run_does_not_block_later_updates(self):
        self.update()
        left = [write(self.dir / f'linux-aurora/{f}.new', b'half') for f in ('Image', 'initramfs.img', 'linux.efi', 'release')]
        # Short of space for as long as the unfinished copy is there.
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\n[ -e "{left[0]}" ] && echo 4096 || echo 99999999\n', 0o755)
        self.upgrade(OLD, NEW)
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {NEW}')
        self.assertEqual([f for f in left if f.exists()], [])

    def test_a_stray_file_beside_the_kept_kernel_stops_nothing(self):
        self.update()
        self.upgrade(OLD, NEW)
        stray = write(self.previous / '._Image', b'macOS')
        self.boot(NEW)
        self.upgrade(NEW, NEWER)
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {NEWER}')
        self.assertEqual(self.titles()[1:], [f'/Aurora Linux (previous kernel {NEW})'])
        write(self.off, '')
        self.update()
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertEqual(list(self.previous.iterdir()), [stray])

    def test_a_kernel_that_needs_older_device_trees_is_not_offered(self):
        # (old kernel's dtb-abi, new kernel's, offered); no file is generation 1, an unreadable one suits nothing.
        for old, new, offered in ((None, 1, True), (1, 1, True), (2, 2, True), (2, 1, True),
                                  (None, 2, False), (1, 2, False), (9, 10, False), ('x', 1, False)):
            with self.subTest(old=old, new=new):
                shutil.rmtree(self.modules)
                self.boot(OLD)
                self.install(OLD, old)
                self.update()
                result = self.upgrade(OLD, NEW, generation=new)
                self.assertEqual(len(self.titles()), 1 + offered)
                self.assertEqual((self.modules / OLD).exists(), offered)
                self.assertEqual('older device trees' in result.stdout, not offered)

    def test_a_later_upgrade_to_newer_device_trees_takes_the_kept_kernel_off_the_menu(self):
        self.update()
        self.upgrade(OLD, NEW, generation=1)
        self.assertEqual(len(self.titles()), 2)
        self.upgrade(NEW, NEWER, generation=2)       # still running OLD
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())

    def test_without_its_modules_the_replaced_kernel_is_not_offered(self):
        self.update()
        self.remove(OLD)             # no hook ran before the transaction
        self.install(NEW)
        self.update()
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())

    def test_turning_it_off_removes_the_kept_kernel(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.boot(NEW)
        write(self.off, '')
        self.update()
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())
        self.assertFalse((self.modules / OLD).exists())
        self.assertFalse((self.dir / 'linux-aurora/release').exists())

    def test_the_running_kernel_s_modules_are_never_removed(self):
        self.update()
        self.upgrade(OLD, NEW)
        write(self.off, '')         # turned off while the previous kernel runs
        self.update()
        self.assertTrue((self.modules / OLD / 'modules.dep').exists())
        self.boot(NEW)
        self.update()
        self.assertFalse((self.modules / OLD).exists())

    def test_kernel_modules_hook_s_cleanup_turns_it_off(self):
        write(self.cleanup_unit, '')
        self.update()
        result = self.upgrade(OLD, NEW)
        self.assertIn('kernel-modules-hook', result.stdout)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])

    def test_undo_removes_the_kept_kernel_s_modules(self):
        write(self.dir / 'state', 'switched\n')
        write(self.esp / 'EFI/grub/grubaa64.efi', b'GRUB EFI')
        self.update()
        self.upgrade(OLD, NEW)
        self.boot(NEW)
        run([str(BOOT / 'aurora-limine-migrate'), '--undo'], self.env)
        self.assertFalse(self.dir.exists())
        self.assertFalse((self.modules / OLD).exists())
        self.assertTrue((self.modules / NEW / 'pkgbase').exists())

    def test_the_check_tool_accepts_the_menu(self):
        self.update()
        self.upgrade(OLD, NEW)
        r = run([str(BOOT / 'aurora-limine-check')], self.env, check=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_package_installs_the_hook_that_runs_before_the_transaction(self):
        hook = (BOOT / 'aurora-limine-keep.hook').read_text()
        self.assertIn('When = PreTransaction', hook)
        self.assertIn('Exec = /usr/lib/aurora/aurora-limine-update --keep-modules', hook)
        self.assertNotIn('AbortOnFail', hook)
        self.assertIn('aurora-limine-keep.hook "$pkgdir/usr/share/libalpm/hooks/10-aurora-limine-keep.hook"', PKGBUILD)

    def test_downgrade_does_not_keep_newer_kernel_or_block_later_upgrade(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.boot(NEW)
        result = self.upgrade(NEW, OLD)
        self.assertIn(f'not keeping {NEW}: downgraded to {OLD}', result.stdout)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())
        self.assertFalse((self.modules / NEW).exists())
        self.assertFalse(self.kept.exists())
        self.assertFalse((self.modules / OLD / '.aurora-previous').exists())
        # Upgrading back to NEW (both before and after rebooting into OLD) has no stale module directory.
        self.boot(OLD)
        self.upgrade(OLD, NEW)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)', f'/Aurora Linux (previous kernel {OLD})'])
        self.assertTrue((self.modules / NEW / 'pkgbase').exists())
        self.assertTrue((self.modules / OLD / '.aurora-previous').exists())

    def test_downgrade_with_failed_esp_write_still_restores_running_modules(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.boot(NEW)
        self.update('--keep-modules')
        self.remove(NEW)
        self.install(OLD)
        write(self.root / 'boot/initramfs-linux-aurora.img', b'o' * (6 * 1024 * 1024))
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\necho {5 * 1024 * 1024}\n', 0o755)
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f'keeps starting {NEW}, and its modules are back', result.stdout)
        self.assertTrue((self.modules / NEW / 'kernel/wifi.ko').exists())
        self.assertFalse(self.kept.exists())
        write(self.bin / 'df', f'#!/bin/sh\necho Avail\necho {500 * 1024 * 1024}\n', 0o755)
        self.update()
        self.assertEqual((self.dir / 'linux-aurora/Image').read_text(), f'IMAGE {OLD}')
        self.boot(OLD)
        self.update()
        self.assertFalse((self.modules / NEW).exists())

    def test_stale_newer_previous_kernel_from_earlier_downgrade_is_cleaned(self):
        self.update()
        self.upgrade(OLD, NEW)
        self.boot(NEW)
        # Simulate an older aurora-boot that left NEW in @previous and /usr/lib/modules/NEW/.aurora-previous
        # after a downgrade to OLD, then booted OLD and ran aurora-limine-update.
        write(self.previous / 'release', f'{NEW}\ncmdline\n')
        write(self.previous / 'Image', f'IMAGE {NEW}')
        write(self.previous / 'initramfs.img', f'INITRD {NEW}')
        self.remove(NEW)
        write(self.modules / NEW / 'modules.dep', f'dep {NEW}')
        write(self.modules / NEW / '.aurora-previous', '')
        self.install(OLD)
        self.boot(OLD)
        self.update()
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())
        self.assertFalse((self.modules / NEW).exists())

    def test_rc_to_final_upgrade_keeps_rc_and_reverse_downgrade_does_not(self):
        rc = '7.4.0-rc1-aurora1'
        final = '7.4.0-aurora1'
        shutil.rmtree(self.modules)
        self.boot(rc)
        self.install(rc)
        self.update()
        self.upgrade(rc, final)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)', f'/Aurora Linux (previous kernel {rc})'])
        self.assertTrue((self.modules / rc / '.aurora-previous').exists())
        self.boot(final)
        self.upgrade(final, rc)
        self.assertEqual(self.titles(), ['/Aurora Linux (linux-aurora)'])
        self.assertFalse(self.previous.exists())
        self.assertFalse((self.modules / final).exists())


@unittest.skipUnless(
    lb.LINUX and shutil.which('pacman') and shutil.which('fakeroot') and shutil.which('repo-add'),
    'end-to-end pacman test requires Linux with pacman, fakeroot, and repo-add',
)
class PacmanDowngradeUpgradeTests(lb.Fixture):
    """Real pacman -U (downgrade) -> pacman -Syu (upgrade) exercising aurora-limine-update hooks."""

    def build_kernel_pkg(self, dest, pkgver, release):
        import io
        import tarfile

        pkg = dest / f'linux-aurora-{pkgver}-1-any.pkg.tar'
        with tarfile.open(pkg, 'w') as tf:
            def add_dir(name):
                ti = tarfile.TarInfo(name)
                ti.type = tarfile.DIRTYPE
                ti.mode = 0o755
                tf.addfile(ti)

            def add_bytes(name, data):
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))

            add_bytes(
                '.PKGINFO',
                f'pkgname = linux-aurora\npkgbase = linux-aurora\npkgver = {pkgver}-1\narch = any\nsize = 64\n'.encode(),
            )
            for d in ('usr/', 'usr/lib/', 'usr/lib/modules/', f'usr/lib/modules/{release}/', f'usr/lib/modules/{release}/kernel/'):
                add_dir(d)
            add_bytes(f'usr/lib/modules/{release}/pkgbase', b'linux-aurora\n')
            add_bytes(f'usr/lib/modules/{release}/vmlinuz', f'IMAGE {release}'.encode())
            add_bytes(f'usr/lib/modules/{release}/modules.dep', f'dep {release}\n'.encode())
            add_bytes(f'usr/lib/modules/{release}/kernel/wifi.ko', f'KO {release}'.encode())
        return pkg

    def test_pacman_u_downgrade_then_pacman_syu_exits_zero(self):
        import subprocess
        import tempfile
        from pathlib import Path

        rel_old, ver_old = '7.4.0-aurora27', '7.4.0.aurora27'
        rel_new, ver_new = '7.4.0-aurora29', '7.4.0.aurora29'

        shutil.rmtree(self.root / 'usr/lib/modules')
        for rel in ('var/lib/pacman', 'var/cache/pacman/pkg', 'usr/lib/modules'):
            (self.root / rel).mkdir(parents=True, exist_ok=True)
        for name in ('linux-aurora-trial', 'linux-aurora'):
            (self.root / f'boot/vmlinuz-{name}').unlink(missing_ok=True)
            (self.root / f'boot/initramfs-{name}.img').unlink(missing_ok=True)

        write(self.esp / 'Aurora/limine/state', 'native\n')

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            empty_hooks = work / 'hooks'
            empty_hooks.mkdir()
            repo_dir = work / 'repo'
            repo_dir.mkdir()
            pkg_old = self.build_kernel_pkg(work, ver_old, rel_old)
            pkg_new = self.build_kernel_pkg(repo_dir, ver_new, rel_new)
            subprocess.run(['repo-add', str(repo_dir / 'aurora.db.tar.gz'), str(pkg_new)], check=True, capture_output=True)

            conf = work / 'pacman.conf'
            write(
                conf,
                '[options]\nArchitecture = auto\nSigLevel = Never\n'
                f'HookDir = {empty_hooks}\n'
                f'[aurora]\nServer = file://{repo_dir}\n',
            )

            def sync_boot_from_modules():
                for p in (self.root / 'usr/lib/modules').glob('*/pkgbase'):
                    k = p.read_text().strip()
                    d = p.parent
                    shutil.copy2(d / 'vmlinuz', self.root / f'boot/vmlinuz-{k}')
                    write(self.root / f'boot/initramfs-{k}.img', f'INITRD {d.name}')

            def pacman_tx(args, running):
                env = dict(self.env, AURORA_LIMINE_RUNNING_RELEASE=running)
                # Mirror real libalpm order: file conflict checks happen inside pacman BEFORE PreTransaction hooks.
                # Run pacman first to exercise real file-conflict checks; when installing/replacing a kernel,
                # snapshot modules right before pacman removes the old package, then run PostTransaction update.
                run([UPDATE, '--keep-modules'], env, check=True)
                res = subprocess.run(
                    [
                        'fakeroot', 'pacman', '--config', str(conf),
                        '-r', str(self.root), '-b', str(self.root / 'var/lib/pacman'),
                        '--cachedir', str(self.root / 'var/cache/pacman/pkg'),
                        '--noconfirm', *args,
                    ],
                    env=env, capture_output=True, text=True,
                )
                if res.returncode == 0:
                    sync_boot_from_modules()
                    run([UPDATE], env, check=True)
                return res

            # 1. Start with aurora29 installed and running.
            r1 = pacman_tx(['-U', str(pkg_new)], running=rel_new)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self.assertTrue((self.root / 'usr/lib/modules' / rel_new / 'pkgbase').exists())

            # 2. Downgrade to aurora27 with pacman -U while running aurora29.
            r2 = pacman_tx(['-U', str(pkg_old)], running=rel_new)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertFalse((self.root / 'usr/lib/modules' / rel_new).exists())
            self.assertFalse((self.esp / 'Aurora/limine/@previous').exists())

            # 3a. Immediate plain pacman -Syu back to aurora29 (without rebooting) exits 0.
            r3a = pacman_tx(['-Syu'], running=rel_new)
            self.assertEqual(r3a.returncode, 0, r3a.stdout + r3a.stderr)
            self.assertNotIn('exists in filesystem', r3a.stderr)
            self.assertTrue((self.root / 'usr/lib/modules' / rel_new / 'pkgbase').exists())

            # 3b. Downgrade again, boot into aurora27, then plain pacman -Syu back to aurora29 exits 0
            #     and keeps aurora27 as @previous.
            r4 = pacman_tx(['-U', str(pkg_old)], running=rel_new)
            self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
            self.assertFalse((self.root / 'usr/lib/modules' / rel_new).exists())
            r5 = pacman_tx(['-Syu'], running=rel_old)
            self.assertEqual(r5.returncode, 0, r5.stdout + r5.stderr)
            self.assertNotIn('exists in filesystem', r5.stderr)
            self.assertTrue((self.root / 'usr/lib/modules' / rel_new / 'pkgbase').exists())
            self.assertTrue((self.root / 'usr/lib/modules' / rel_old / '.aurora-previous').exists())
            self.assertTrue((self.esp / 'Aurora/limine/@previous/release').exists())


if __name__ == '__main__':
    unittest.main()
