"""aurora-grub-keep: a cut-off update leaves a Mac that starts through GRUB with its old kernel."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / 'packages/aurora-boot'
KERNEL, INITRD = 'vmlinuz-linux-aurora', 'initramfs-linux-aurora.img'


def initrd(text):
    """A compressed cpio archive, as mkinitcpio writes it."""
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / 'release').write_text(text)
        (Path(directory) / 'modules').write_bytes(os.urandom(200000))
        image = Path(directory) / 'image'  # into a pipe, bsdtar pads what it compressed
        subprocess.run(['bsdtar', '--format=newc', '--zstd', '-cf', image, '-C', directory, 'release', 'modules'],
                       check=True)
        return image.read_bytes()


@unittest.skipUnless(shutil.which('bsdtar'), 'needs bsdtar')
class GrubKeep(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.boot = self.root / 'boot'
        self.saved = self.boot / 'aurora-previous'
        (self.boot / 'grub').mkdir(parents=True)
        self.cfg = self.boot / 'grub/grub.cfg'
        self.cfg.write_text('first\n')
        (self.root / 'usr/bin').mkdir(parents=True)
        mkconfig = self.root / 'usr/bin/grub-mkconfig'
        mkconfig.write_text('#!/bin/sh\necho rewritten >"$2"\n')
        mkconfig.chmod(0o755)
        self.package('old')
        self.write('old')

    def package(self, release):
        base = self.root / 'usr/lib/modules' / release
        base.mkdir(parents=True)
        (base / 'pkgbase').write_text('linux-aurora\n')

    def write(self, release, files=(KERNEL, INITRD)):
        # As mkinitcpio does: a new file, never into the old one, which the saved pair shares.
        for name in files:
            (self.boot / name).unlink(missing_ok=True)
            (self.boot / name).write_bytes(initrd(release) if name == INITRD else release.encode())

    def keep(self, mode, code=0):
        result = subprocess.run(['bash', str(BOOT / 'aurora-grub-keep'), mode], capture_output=True, text=True,
                                env=dict(os.environ, AURORA_GRUB_KEEP_ROOT=str(self.root)))
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stderr

    def before_unpacking(self):
        """Hooks 59, 60 (mkinitcpio's own) and 61."""
        self.keep('save')
        for name in (KERNEL, INITRD):
            (self.boot / name).unlink(missing_ok=True)
        self.keep('back')

    def pair(self):
        kernel, image = self.boot / KERNEL, self.boot / INITRD
        release = subprocess.run(['bsdtar', '-xOf', image, 'release'], capture_output=True, text=True).stdout
        return [kernel.read_text() if kernel.exists() else None, release if image.exists() else None]

    def test_a_finished_update_has_only_the_new_pair(self):
        self.before_unpacking()
        self.package('new')
        self.keep('clear')
        self.assertEqual(self.pair(), [None, None])
        self.write('new')
        self.keep('finish')
        self.assertEqual(self.pair(), ['new', 'new'])
        self.assertFalse(self.saved.exists())
        self.assertEqual(self.cfg.read_text(), 'first\n')

    def test_an_update_that_stops_while_unpacking_leaves_the_old_pair(self):
        self.before_unpacking()
        self.assertEqual(self.pair(), ['old', 'old'])

    def test_an_incomplete_new_pair_is_replaced_by_the_whole_old_one(self):
        for written in ((), (KERNEL,), (INITRD,)):
            with self.subTest(written=written):
                self.before_unpacking()
                self.keep('clear')
                self.write('new', written)
                self.assertIn('sudo pacman -S linux-aurora', self.keep('finish', 1))
                self.assertEqual(self.pair(), ['old', 'old'])
                self.assertEqual(self.cfg.read_text(), 'rewritten\n')

    def test_an_initramfs_cut_short_by_a_full_disk_is_not_complete(self):
        self.before_unpacking()
        self.keep('clear')
        self.write('new')
        os.truncate(self.boot / INITRD, 100000)
        self.keep('finish', 1)
        self.assertEqual(self.pair(), ['old', 'old'])

    def test_a_nearly_full_boot_has_no_room_for_two_pairs(self):
        tools = self.root / 'tools'
        tools.mkdir()
        (tools / 'df').write_text('#!/bin/sh\nprintf "Avail\\n250000\\n"\n')
        (tools / 'df').chmod(0o755)
        with unittest.mock.patch.dict(os.environ, PATH=f'{tools}:{os.environ["PATH"]}'):
            self.assertIn('nearly full', self.keep('save'))
        self.assertFalse(self.saved.exists())

    def test_the_next_update_starts_from_the_saved_pair_if_boot_has_none(self):
        # Power cut after hook 89: nothing in /boot but the saved pair.
        self.before_unpacking()
        self.keep('clear')
        self.before_unpacking()
        self.assertEqual(self.pair(), ['old', 'old'])

    def test_removing_the_kernel_leaves_nothing(self):
        self.before_unpacking()
        (self.root / 'usr/lib/modules/old/pkgbase').unlink()
        self.keep('clear')
        self.keep('finish')
        self.assertEqual(self.pair(), [None, None])
        self.assertFalse(self.saved.exists())

    def test_it_leaves_other_loaders_alone(self):
        for path in ('boot/efi/Aurora/limine/state', 'var/lib/omarchy/limine.enabled'):
            with self.subTest(path=path):
                gate, default = self.root / path, self.root / 'etc/default/limine'
                for file in (gate, default):
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.touch()
                self.keep('save')
                self.assertFalse(self.saved.exists())
                gate.unlink()
        self.cfg.unlink()
        self.keep('save')
        self.assertFalse(self.saved.exists())

    def test_hooks_run_around_mkinitcpios(self):
        pkgbuild = (BOOT / 'PKGBUILD').read_text()
        steps = re.search(r'for step in (.*); do', pkgbuild)[1].split()
        self.assertEqual(steps, ['59:save:PreTransaction', '61:back:PreTransaction',
                                 '89:clear:PostTransaction', '97:finish:PostTransaction'])
        hook = (BOOT / 'aurora-grub-keep.hook').read_text()
        for line in ('Operation = Remove', 'Target = usr/lib/modules/*/vmlinuz', 'When = @WHEN@'):
            self.assertIn(line + '\n', hook)


if __name__ == '__main__':
    unittest.main()
