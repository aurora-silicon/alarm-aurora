"""Four initrd scripts decide from the command line whether the root is a plain, unattended one.

They must agree: one that misses an option leaves a passphrase prompt or a rescue shell
without its keyboard or display.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import test_initrd_root_fast_path as fast_path
import test_peripheral_admission as admission

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / 'packages/aurora-boot'
ROOT_UUID = fast_path.ROOT_UUID
NORMAL = f'root=UUID={ROOT_UUID} rw rootflags=subvol=root quiet splash'

ACCEPTED = (
    '', 'rd.luks=0', 'rd.luks=no', 'rd.luks=false', 'rd.luks=off',
    'luks=0', 'luks=no', 'luks=false', 'luks=off',
    'systemd.unit=graphical.target', 'systemd.show_status=0', 'rd.udev.log_level=3', 'init=/usr/lib/systemd/systemd',
)
REJECTED = (
    # systemd-cryptsetup-generator reads both spellings in the initrd.
    'rd.luks', 'rd.luks=1', 'rd.luks.uuid=x', 'rd.luks.name=x=home',
    'luks', 'luks=1', 'luks=yes', 'luks.uuid=x', 'luks.name=x=home', 'luks.key=x=/key',
    'luks.options=discard', 'luks.data=x=/dev/sda', 'luks.crypttab=yes', 'cryptdevice=UUID=x:root',
    'aurora.firstboot=text',
    # systemd's rescue, emergency and debugging options, and dracut's.
    'rd.shell', 'rd.shell=1', 'rd.break', 'rd.break=pre-mount', 'rd.emergency', 'rd.rescue',
    'emergency', 'rescue', 'single', '1', 's', 'S', '-s', '-b',
    'rd.systemd.unit=emergency.target', 'rd.systemd.unit=rescue.target', 'rd.systemd.unit=custom.target',
    'systemd.unit=emergency.target', 'systemd.unit=rescue.target',
    'rd.systemd.break', 'rd.systemd.break=pre-mount', 'systemd.break', 'systemd.break=pre-switch-root',
    'rd.systemd.debug_shell', 'rd.systemd.debug_shell=1', 'rd.systemd.debug-shell=tty9',
    'systemd.debug_shell', 'systemd.debug_shell=1', 'systemd.debug-shell', 'systemd.debug-shell=ttyS0',
    'init=/bin/sh', 'init=/bin/bash', 'init=/usr/bin/bash',
)


def load_vendor_firmware(root, cmdline):
    case = admission.PeripheralAdmissionTests('initrd_defer_run')
    result, calls = case.initrd_defer_run(root, cmdline, fstypes={ROOT_UUID: 'btrfs'})
    assert result.returncode == 0, result.stderr
    # Deferred, or extracted and admitted before any prompt.
    assert calls in ([], ['cpio', 'admit bt=0 input=0']), calls
    return not calls


def early_kms(root, cmdline):
    calls = kms(root, cmdline, 'aurora-early-kms')
    full = [call for call in calls if 'display-subsystem' in call]
    return not full


def early_kms_wait(root, cmdline):
    return kms(root, cmdline, 'aurora-early-kms-wait') == []


def kms(root, cmdline, script):
    device = root / 'platform/display-subsystem'
    (device / 'drm/card1').mkdir(parents=True)
    (device / 'modalias').write_text('of:Ndisplay-subsystemT(null)Capple,t6050-display-subsystem\n')
    (root / 'stamp').write_text('format=1\n')
    (root / 'cmdline').write_text(cmdline + '\n')
    tools = root / 'bin'
    tools.mkdir()
    for name, body in (('udevadm', 'echo "$*" >> "$TEST_CALLS"'), ('findmnt', 'echo "/dev/nvme0n1p6[/root]"')):
        (tools / name).write_text(f'#!/bin/sh\n{body}\n')
        (tools / name).chmod(0o755)
    subprocess.run(['bash', str(BOOT / script)], check=True, env=dict(
        os.environ, PATH=f'{tools}:{os.environ["PATH"]}', TEST_CALLS=str(root / 'calls'),
        AURORA_PLATFORM_DEVICES=str(root / 'platform'), AURORA_PLAINTEXT_STAMP=str(root / 'stamp'),
        AURORA_INITRD_FIRSTBOOT=str(root / 'no-firstboot'), AURORA_CRYPTTAB_INITRAMFS=str(root / 'no-crypttab'),
        AURORA_MAPPER_ROOT=str(root / 'no-mapper'), AURORA_KERNEL_CMDLINE=str(root / 'cmdline')))
    return (root / 'calls').read_text().splitlines() if (root / 'calls').exists() else []


def initrd_root(root, cmdline):
    case = fast_path.InitrdRootFastPathTests('run_fast_path')
    stamp = (f'format=1\nphase=declined\nroot_uuid={ROOT_UUID}\n'
             f'boot_uuid={fast_path.BOOT_UUID}\nroot_partuuid={fast_path.ROOT_PARTUUID}\n')
    result, _ = case.run_fast_path(root, cmdline, stamp_text=stamp)
    assert result.returncode == 0, result.stderr
    return 'FAST_PATH' in result.stdout


PARSERS = (load_vendor_firmware, early_kms, early_kms_wait, initrd_root)


class PlaintextCommandLineTests(unittest.TestCase):
    def check(self, words, expected):
        for parser in PARSERS:
            for word in words:
                # Before and after root=: the position must not matter.
                for cmdline in (f'{word} {NORMAL}', f'{NORMAL} {word}'):
                    with self.subTest(parser=parser.__name__, cmdline=cmdline), \
                            tempfile.TemporaryDirectory() as temporary:
                        self.assertEqual(parser(Path(temporary), cmdline), expected)

    def test_normal_boots_stay_on_the_fast_path(self):
        self.check(ACCEPTED, True)

    def test_encrypted_volumes_and_rescue_shells_leave_it(self):
        self.check(REJECTED, False)

    def test_a_disabled_luks_does_not_hide_a_later_volume(self):
        self.check(('luks=0 luks.uuid=x', 'rd.luks=0 rd.luks.name=x=home'), False)

    def test_the_four_parsers_carry_the_same_options(self):
        texts = [(BOOT / 'aurora-early-kms').read_text(), (BOOT / 'aurora-early-kms-wait').read_text(),
                 (admission.PACKAGE / 'load-vendor-firmware').read_text(),
                 fast_path.extract_added_section(fast_path.PATCH.read_text(), 'libexec/aurora-initrd-root')]
        arms = []
        for text in texts:
            block = text[text.index('rd.luks=0|'):]
            block = block[:block.index('root=')]
            arms.append([line.strip() for line in block.splitlines() if line.strip()])
        self.assertEqual(len(arms[0]), 8)
        for other in arms[1:]:
            self.assertEqual(other, arms[0])


if __name__ == '__main__':
    unittest.main()
