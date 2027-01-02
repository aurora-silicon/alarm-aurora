"""The keyring unit checks the keys themselves on every boot (alarm-aurora#245)."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

BOOT = Path(__file__).resolve().parents[1]/'packages/aurora-boot'


class KeyringCheckTest(unittest.TestCase):
    def test_unit_does_not_trust_a_marker(self):
        unit = (BOOT/'aurora-alarm-keyring.service').read_text()
        self.assertNotIn('ConditionPathExists', unit)
        self.assertIn('ExecStart=/usr/libexec/aurora/initialize-keyring\n', unit)

    def test_script_checks_master_key_and_trusted_keys(self):
        script = (BOOT/'initialize-keyring').read_text()
        self.assertIn('--list-secret-keys', script)
        self.assertIn('-trusted', script)
        self.assertIn('--import-ownertrust', script)
        # Keys reach the disk before the run counts as done.
        self.assertLess(script.index('sync -f "$gnupg"'), script.index('touch /var/lib/aurora/pacman-keyring-ready'))
        subprocess.run(['bash', '-n', str(BOOT/'initialize-keyring')], check=True)

    def boot(self, state):
        """Run the script on stub tools. `state` is what gpg says about Omarchy's key: q = signed, but the trust
        was never recalculated; f = trusted. Only a forced recalculation turns q into f, as with GnuPG 2.4."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for d in ('bin', 'gnupg', 'keyrings', 'ready'):
            (root/d).mkdir()
        for name, key in (('aurora', 'A'*40), ('omarchy', 'B'*40)):
            (root/'keyrings'/f'{name}.gpg').touch()
            (root/'keyrings'/f'{name}-trusted').write_text(f'{key}:4:\n')
        (root/'state').write_text(state)
        tools = {
            'gpg': f"""case "$*" in
*--list-secret-keys*) printf 'sec:u:\\nfpr:::::::::{'C'*40}:\\n' ;;
*--list-keys*) printf 'pub:u:\\nfpr:::::::::{'C'*40}:\\npub:f:\\nfpr:::::::::{'A'*40}:\\npub:%s:\\nfpr:::::::::{'B'*40}:\\n' "$(cat {root}/state)" ;;
*--yes*--check-trustdb*) echo forced >> {root}/calls; echo f > {root}/state ;;
esac""",
            'pacman-key': f'echo "$*" >> {root}/calls',
            'gpgconf': ':', 'sync': ':',
        }
        for name, body in tools.items():
            (root/'bin'/name).write_text(f'#!/bin/bash\n{body}\n')
            (root/'bin'/name).chmod(0o755)
        script = (BOOT/'initialize-keyring').read_text()
        for old, new in (('/etc/pacman.d/gnupg', f'{root}/gnupg'), ('/usr/share/pacman/keyrings', f'{root}/keyrings'),
                         ('/var/lib/aurora', f'{root}/ready')):
            script = script.replace(old, new)
        result = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                                env=dict(os.environ, PATH=f'{root}/bin:{os.environ["PATH"]}'))
        calls = root/'calls'
        return result, calls.read_text() if calls.exists() else ''

    def test_signed_but_untrusted_key_is_repaired(self):
        result, calls = self.boot('q')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, '--populate aurora omarchy\nforced\n')

    def test_healthy_keyring_is_left_alone(self):
        result, calls = self.boot('f')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, '')


if __name__ == '__main__':
    unittest.main()
