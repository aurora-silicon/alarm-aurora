"""scripts/check-boot-pins.py: an image must carry the pinned U-Boot and kernel.

On 20 Dec images were built from a snapshot that still served the previous
U-Boot (g2b7cca5b) after the pin had moved to e03891d1; nothing failed.
These cases pin that down.
"""
from pathlib import Path
import gzip
import importlib.util
import json
import re
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True  # scripts/ is scanned with bash -n in CI
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/check-boot-pins.py'


def load():
    spec = importlib.util.spec_from_file_location('check_boot_pins', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pins = load()
UBOOT = pins.recipe_version('uboot-aurora', 'uboot-aurora')
KERNEL = pins.recipe_version('linux-aurora', 'linux-aurora')
COMMIT = pins.pinned_uboot_commit()


def stage2(*members, trees=2):
    """aura, then FDTs, then gzip members: the shape update-m1n1 composes."""
    fdt = b'\xd0\x0d\xfe\xed' + (64).to_bytes(4, 'big') + bytes(56)
    return b'aura' + bytes(60) + fdt * trees + b''.join(gzip.compress(m) for m in members)


def banner(commit):
    # The version uboot-aurora's PKGBUILD writes to .scmversion.
    return (b'\0junk\0U-Boot 2026.07-aurora-src.20261220091928-g' + commit[:12].encode() +
            b' (Dec 20 2026 - 09:19:28 +0000)\0more')


class Packages(unittest.TestCase):
    def root(self, packages):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, version in packages:
            desc = Path(tmp.name) / 'var/lib/pacman/local' / f'{name}-{version}' / 'desc'
            desc.parent.mkdir(parents=True)
            desc.write_text(f'%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%BASE%\n{name}\n\n'
                            f'%DESC%\ntest\n\n%ARCH%\naarch64\n\n')
        return tmp.name

    def test_recipes_give_full_versions(self):
        self.assertRegex(UBOOT, r'^(\d+:)?[^-\s]+-[0-9.]+$')
        self.assertRegex(KERNEL, r'^(\d+:)?[^-\s]+-[0-9.]+$')

    def test_pinned_versions_pass(self):
        root = self.root([('uboot-aurora', UBOOT), ('linux-aurora', KERNEL), ('linux-aurora-headers', KERNEL)])
        self.assertEqual(pins.check_packages(root), {'uboot-aurora': UBOOT, 'linux-aurora': KERNEL})
        self.assertEqual(pins.main(['--root', root]), 0)

    def test_older_uboot_fails(self):
        root = self.root([('uboot-aurora', '2026.07.aurora15-16'), ('linux-aurora', KERNEL)])
        with self.assertRaisesRegex(pins.Mismatch, 'uboot-aurora 2026.07.aurora15-16 is installed'):
            pins.check_packages(root)
        self.assertEqual(pins.main(['--root', root]), 1)

    def test_older_kernel_fails_except_on_edge(self):
        root = self.root([('uboot-aurora', UBOOT), ('linux-aurora', '7.3.0.aurora1-80')])
        with self.assertRaisesRegex(pins.Mismatch, 'linux-aurora 7.3.0.aurora1-80 is installed'):
            pins.check_packages(root)
        self.assertEqual(pins.main(['--root', root]), 1)
        # Edge installs the kernel of its overlay; edge-image-proof.py checks it.
        self.assertEqual(pins.check_packages(root, edge=True),
                         {'uboot-aurora': UBOOT, 'linux-aurora': '7.3.0.aurora1-80'})
        self.assertEqual(pins.main(['--root', root, '--edge']), 0)

    def test_edge_still_checks_uboot(self):
        root = self.root([('uboot-aurora', '2026.07.aurora15-16'), ('linux-aurora', '7.3.0.aurora1-80')])
        with self.assertRaisesRegex(pins.Mismatch, 'uboot-aurora 2026.07.aurora15-16'):
            pins.check_packages(root, edge=True)

    def test_missing_package_fails(self):
        root = self.root([('linux-aurora', KERNEL)])
        with self.assertRaisesRegex(pins.Mismatch, 'uboot-aurora is not installed'):
            pins.check_packages(root)


class BootBin(unittest.TestCase):
    def path(self, data):
        tmp = tempfile.NamedTemporaryFile(delete=False)
        self.addCleanup(Path(tmp.name).unlink)
        tmp.write(data)
        tmp.close()
        return tmp.name

    def test_pinned_commit_passes(self):
        path = self.path(stage2(banner(COMMIT)))
        self.assertIn('-g' + COMMIT[:12], pins.check_boot_bin(path))
        self.assertEqual(pins.main(['--boot-bin', path]), 0)

    def test_banner_in_a_later_member(self):
        path = self.path(stage2(b'no banner here', banner(COMMIT)))
        self.assertIn(COMMIT[:12], pins.check_boot_bin(path))

    def test_other_commit_fails(self):
        path = self.path(stage2(banner('2b7cca5bb0c88cfc0a2c5a6da91d593c88521a82')))
        with self.assertRaisesRegex(pins.Mismatch, 'built from 2b7cca5bb0c8'):
            pins.check_boot_bin(path)
        self.assertEqual(pins.main(['--boot-bin', path]), 1)

    def test_no_banner_fails(self):
        with self.assertRaisesRegex(pins.Mismatch, 'no U-Boot banner'):
            pins.check_boot_bin(self.path(stage2(b'not u-boot')))
        with self.assertRaisesRegex(pins.Mismatch, 'no U-Boot banner'):
            pins.check_boot_bin(self.path(b'aura without trees'))

    def test_banner_without_commit_fails(self):
        data = stage2(b'U-Boot 2026.07 (Dec 20 2026 - 10:10:10 +0000)')
        with self.assertRaisesRegex(pins.Mismatch, 'names no source commit'):
            pins.check_boot_bin(self.path(data))


class Wiring(unittest.TestCase):
    def test_build_image_runs_the_checks(self):
        text = (ROOT / 'scripts/build-image').read_text()
        self.assertIn('check-boot-pins.py" --root "$mountroot" "${pin_args[@]}"', text)
        self.assertIn('[[ $channel != edge ]] || pin_args=(--edge)', text)
        # After update-m1n1 composes Stage 2, and on the shipped installer ESP.
        stage2_at = text.index('update-m1n1 /boot/efi/m1n1/boot.bin\n')
        self.assertGreater(text.index('check-boot-pins.py" --boot-bin "$mountroot/boot/efi/m1n1/boot.bin"'), stage2_at)
        finalize_at = text.index('finalize-image"')
        self.assertGreater(text.index('check-boot-pins.py" --boot-bin "$root/out/$profile-installer/esp/m1n1/boot.bin"'),
                           finalize_at)
        install_at = text.index('chroot "$mountroot" pacman -Su --noconfirm --needed')
        self.assertGreater(text.index('check-boot-pins.py" --root'), install_at)

    def test_uboot_recipe_puts_its_commit_in_the_version(self):
        # The banner check relies on -g<commit> naming the pinned source.
        recipe = (ROOT / 'packages/uboot-aurora/PKGBUILD').read_text()
        self.assertIn(f'_commit={COMMIT}', recipe)
        self.assertIn("'-aurora-src.%s-g%.12s\\n'", recipe)
        self.assertRegex(json.loads((ROOT / 'sources.json').read_text())['uboot-aurora']['commit'], r'^[0-9a-f]{40}$')
        self.assertTrue(re.match(r'\d{4}\.\d{2}', UBOOT))


if __name__ == '__main__':
    unittest.main()
