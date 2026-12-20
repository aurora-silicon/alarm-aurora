"""Exercise the package migration and updater configuration without a real ESP."""
import subprocess
import tempfile
import unittest
from pathlib import Path


PACKAGE = Path(__file__).resolve().parents[1] / 'packages/update-aura'
CONFIG = '/etc/default/'


class LegacyConfigTests(unittest.TestCase):
    def test_upgrade_and_disable_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            old = Path(directory, 'update-m1n1')
            backup = Path(directory, 'update-m1n1.aurora-backup')
            migrated = Path(directory, 'update-aura.legacy')
            current = Path(directory, 'update-aura')
            content = 'M1N1_UPDATE_DISABLED=1\nTARGET=/esp/aura/stage2.bin\n'
            old.write_text(content)
            current.write_text('# stock\n')
            script = (PACKAGE / 'update-aura').read_text().split('if [[ -n ${AURA:-} ]]', 1)[0]
            script = script.replace(CONFIG, directory + '/') + '\nprintf "%s" "$TARGET"\n'
            hook = (PACKAGE / 'update-aura.install').read_text()
            migration = hook[hook.index('# Retire old disable'):hook.index('# End legacy migration')]
            migration = migration.replace(CONFIG, directory + '/')

            def run():
                return subprocess.run(['bash', '-c', script], env={'PATH': '/usr/bin:/bin'},
                                      capture_output=True, text=True, check=True)

            def migrate():
                subprocess.run(['sh', '-ec', migration], capture_output=True, check=True)

            for value in ('0', '1'):
                old.write_text(f'M1N1_UPDATE_DISABLED={value}\nTARGET=/esp/aura/stage2.bin\n')
                self.assertEqual(run().stdout, '/esp/aura/stage2.bin')
            before = run()
            self.assertEqual(before.stdout, '/esp/aura/stage2.bin')
            self.assertIn(str(old), before.stderr)
            migrate()
            migrate()
            self.assertFalse(old.exists())
            self.assertEqual(backup.read_text(), content)
            self.assertEqual(migrated.read_text(), content)
            self.assertEqual(run().stdout, before.stdout)
            self.assertEqual(current.read_text(), '# stock\n')
            migrated.write_text(content + 'M1N1=/old.bin\nU_BOOT=/old.uboot\nDTBS=/old.dtbs\n')
            current.write_text('TARGET=/esp/custom.bin\nM1N1=/new.bin\nU_BOOT=/new.uboot\nDTBS=/new.dtbs\n')
            script += '\nprintf "|%s|%s|%s" "$M1N1" "$U_BOOT" "$DTBS"\n'
            self.assertEqual(run().stdout, '/esp/custom.bin|/new.bin|/new.uboot|/new.dtbs')
            current.write_text('AURA_UPDATE_DISABLED=1\n')
            self.assertEqual(run().stdout, '')
            old.write_text(content + '# later edit\n')
            migrate()
            self.assertTrue(old.exists())
            self.assertEqual(backup.read_text(), content)
            self.assertIn('M1N1=/old.bin', migrated.read_text())
