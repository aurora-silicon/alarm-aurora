"""Exercise the initramfs display trigger against a private platform bus."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest


HOOK = Path(__file__).resolve().parents[1] / 'packages/aurora-boot/aurora-early-kms'


class EarlyKmsTriggerTests(unittest.TestCase):
    def test_display_aliases_and_suppliers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            devices = root / 'devices'
            # J773g does not advertise the generic display or DCP compatibles.
            aliases = {
                'display-subsystem': 'of:Ndisplay-subsystemT(null)Capple,t8132-display-subsystemCapple,t8132-display-diagnostics',
                '286e00000.dcp': 'of:NdcpT(null)Capple,t8132-dcpext',
                '48ae00000.dcp': 'of:NdcpT(null)Capple,t8132-dcpext',
                '41b04c000.mux': 'of:NmuxT(null)Capple,t8132-display-crossbar',
                'internal': 'of:NdcpT(null)Capple,t8132-dcp',
                'generic': 'of:NdcpT(null)Capple,dcp',
                'expert': 'of:NexpertT(null)Capple,t8132-dcp-expert',
                'other': 'of:NdcpT(null)Cvendor,t8132-dcp',
            }
            for name, alias in aliases.items():
                (devices / name).mkdir(parents=True)
                (devices / name / 'modalias').write_text(alias + '\n')
            link = devices / '48ae00000.dcp' / 'supplier:platform:phy'
            link.mkdir()
            (root / 'phy').mkdir()
            (link / 'supplier').symlink_to(root / 'phy')
            udevadm = root / 'udevadm'
            udevadm.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            udevadm.chmod(0o755)
            self.assertIn('/sys/bus/platform/devices/', HOOK.read_text())
            script = HOOK.read_text().replace('/sys/bus/platform/devices/', '"$BUS"/')
            env = dict(os.environ, BUS=str(devices), PATH=f'{root}:/usr/bin:/bin')
            for shell in ('bash',):
                with self.subTest(shell=shell):
                    result = subprocess.run([shell, '-c', script], env=env, check=True,
                                            capture_output=True, text=True)
                    args = result.stdout.splitlines()
                    self.assertEqual(args[:2], ['trigger', '--action=add'])
                    self.assertEqual(args[-3:], ['trigger', '--action=add', '--subsystem-match=drm'])
                    expected = [str(devices / n) for n in ('display-subsystem', '286e00000.dcp',
                                                           '48ae00000.dcp', '41b04c000.mux',
                                                           'internal', 'generic')]
                    self.assertCountEqual(args[2:-3], expected + [str(root / 'phy')])
