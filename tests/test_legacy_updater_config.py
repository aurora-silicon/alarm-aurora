"""Check the updater's config handling before it opens any boot files."""
from pathlib import Path
import subprocess
import tempfile
import unittest


PACKAGE = Path(__file__).resolve().parents[1] / 'packages/update-aura'
CONFIG = '/etc/default/'


class LegacyConfigTests(unittest.TestCase):
    def test_disable_precedence_and_local_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            old = Path(directory, 'update-m1n1')
            current = Path(directory, 'update-aura')
            script = (PACKAGE / 'update-aura').read_text().split('if [[ -n ${AURA:-}', 1)[0]
            script = script.replace(CONFIG, directory + '/') + '\nprintf "%s|%s" "$TARGET" "$U_BOOT"\n'

            def run(**env):
                return subprocess.run(['bash', '-c', script], env=env,
                                      capture_output=True, text=True, check=True)

            for value in ('0', '1'):
                content = f'M1N1_UPDATE_DISABLED={value}\nTARGET=/esp/custom\nU_BOOT=/old.bin\n'
                old.write_text(content)
                current.write_text('# stock\n')
                frozen = run()
                self.assertEqual(frozen.stdout, '')
                self.assertIn('M1N1_UPDATE_DISABLED', frozen.stderr)
                self.assertEqual(old.read_text(), content)

                # An explicit empty value is the owner's opt-in to resume.
                current.write_text('AURA_UPDATE_DISABLED=\nU_BOOT=/new.bin\n')
                resumed = run()
                self.assertEqual(resumed.stdout, '/esp/custom|/new.bin')
                self.assertEqual(resumed.stderr, '')

            old.unlink()
            current.write_text('M1N1_UPDATE_DISABLED=1\n')
            self.assertIn('M1N1_UPDATE_DISABLED', run().stderr)
            current.write_text('# stock\n')
            self.assertIn('M1N1_UPDATE_DISABLED', run(M1N1_UPDATE_DISABLED='1').stderr)
            current.write_text('AURA_UPDATE_DISABLED=1\n')
            self.assertEqual(run().stdout, '')
