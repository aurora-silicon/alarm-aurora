"""Superwhisper Pods package recipe and post-transaction helper checks."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / 'packages/pods'


def recipe(expression):
    return subprocess.check_output(
        ['bash', '-c', 'cd "$1"; source ./PKGBUILD; ' + expression, 'recipe', str(RECIPE)],
        text=True,
    )


class PodsTests(unittest.TestCase):
    def test_local_sources_are_pinned_and_verified(self):
        sources = recipe('printf "%s\\n" "${source[@]}"').split()
        sums = recipe('printf "%s\\n" "${sha256sums[@]}"').split()
        self.assertEqual(len(sources), len(sums))
        for src, digest in zip(sources, sums):
            self.assertRegex(digest, r'^[0-9a-f]{64}$')
            with self.subTest(source=src):
                self.assertEqual(hashlib.sha256((RECIPE / src).read_bytes()).hexdigest(), digest)
        for arch in ('aarch64', 'x86_64'):
            arch_sums = recipe(f'printf "%s\\n" "${{sha256sums_{arch}[@]}}"').split()
            self.assertEqual(len(arch_sums), 2)
            for digest in arch_sums:
                self.assertRegex(digest, r'^[0-9a-f]{64}$')

    def test_recipe_installs_signature_check_widgets_and_bluez_dropin(self):
        text = (RECIPE / 'PKGBUILD').read_text()
        self.assertIn('minisign -Vm', text)
        self.assertIn('sha256sum -c --quiet MANIFEST.sha256', text)
        self.assertIn('/usr/share/pods/plugin/', text)
        self.assertIn('/usr/share/plasma/plasmoids/$plasma_id/', text)
        self.assertIn('/usr/share/gnome-shell/extensions/$gnome_uuid/', text)
        self.assertIn('/usr/lib/systemd/system/bluetooth.service.d/50-pods-experimental.conf', text)

        dropin = (RECIPE / '50-pods-experimental.conf').read_text()
        self.assertIn('ExecStart=\nExecStart=/usr/lib/bluetooth/bluetoothd --experimental\n', dropin)

    def test_package_user_setup_syntax_and_chroot_noop(self):
        script = RECIPE / 'package-user-setup'
        subprocess.run(['bash', '-n', str(script)], check=True)
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            stub = bin_dir / 'systemd-detect-virt'
            stub.write_text('#!/bin/bash\nexit 0\n')
            stub.chmod(0o755)
            # In a chroot, package-user-setup must exit 0 without touching systemctl.
            env = {**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}'}
            res = subprocess.run([str(script)], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == '__main__':
    unittest.main()
