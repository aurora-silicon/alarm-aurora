import hashlib
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages/aurora-firmware'
MT7932_FIRMWARE = (
    'mediatek/mt7932/IZUBA_WIFI_MT7932_patch_mcu_1_2_hdr.bin', 'mediatek/mt7932/IZUBA_W7932_2.bin',
    'mediatek/mt7932/ppr.bin', 'mediatek/mt7932/oca2.bin', 'mediatek/mt7932/wcal.bin',
    'mediatek/mt7932/config-original.bin', 'mediatek/MT7932B0_OS_TypeB_0.1.44.0_241001003711.bin',
    'mediatek/MT7932B1_OS_TypeB_0.1.133.0_260128190103.bin',
    'mediatek/MT7932_PTB_IzubaA_0.1.0.0_20251021141303.ptx', 'mediatek/j700-mt7932-btcal.bin',
    'mediatek/j700-mt7932-bdaddr.bin', 'mediatek/mt7932/policy/world-XZ.bin',
)


NEO = 'apple,j700\0apple,t8140\0'
M2 = 'apple,j413\0apple,t8112\0'


def device_tree(root, compatible, radio='pci14e4,4433', als_calibration=None, trackpad=True,
                trackpad_firmware=None):
    """A device tree in the shape of the live one: the parts the admission reads."""
    dt = root / 'dt'
    dt.mkdir(parents=True, exist_ok=True)

    def node(path, compatible, **properties):
        directory = dt / path
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'compatible').write_bytes(compatible.encode())
        for name, value in properties.items():
            (directory / name.replace('_', '-')).write_bytes(value.encode())
        return directory

    (dt / 'compatible').write_bytes(compatible.encode())
    soc = compatible.split('\0')[1].removeprefix('apple,')
    node('soc', 'simple-bus\0')
    wifi = '/soc/pcie@1cb0000000/pci@0,0/wifi@0,0'
    node(wifi.lstrip('/'), radio + '\0')
    (dt / 'aliases').mkdir(exist_ok=True)
    (dt / 'aliases/wifi0').write_bytes(wifi.encode() + b'\0')
    node('soc/aop@310c00000', f'apple,{soc}-aop\0')
    als = {} if als_calibration is None else {'firmware_name': als_calibration + '\0'}
    node('soc/aop@310c00000/als', f'apple,{soc}-aop-als\0apple,aop-als\0', **als)
    if trackpad:
        hid = node('soc/fifo@314b14000/input@8000', 'apple,dockchannel-hid\0')
        (hid / 'multi-touch').mkdir()
        if trackpad_firmware is not None:
            (hid / 'multi-touch/firmware-name').write_bytes(trackpad_firmware.encode() + b'\0')
    return dt


class PeripheralAdmissionTests(unittest.TestCase):
    def admit(self, root, compatible, bluetooth=False, **tree):
        dt = root / 'dt'
        if not dt.exists():
            device_tree(root, compatible, **tree)
        modprobe = root / 'modprobe'
        modprobe.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$AURORA_TEST_CALLS"\n')
        modprobe.chmod(0o755)
        calls = root / 'module-calls'
        calls.unlink(missing_ok=True)
        env = dict(
            os.environ,
            AURORA_DT_ROOT=str(dt),
            AURORA_FIRMWARE_ROOT=str(root / 'firmware'),
            AURORA_MODPROBE=str(modprobe),
            AURORA_SYS_MODULE=str(root / 'sys-module'),
            AURORA_TEST_CALLS=str(calls),
            AURORA_ADMIT_BLUETOOTH='1' if bluetooth else '0',
        )
        script = PACKAGE / 'aurora-peripheral-firmware.sh'
        result = subprocess.run(['sh', str(script)], check=True, env=env, capture_output=True)
        return calls.read_text().splitlines(), result.stderr

    @staticmethod
    def firmware(root, *names):
        for name in names:
            path = root / 'firmware' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture')

    def neo(self, root):
        device_tree(root, NEO, radio='pci14c3,7932', als_calibration='apple/j700-aop-als-cal.bin',
                    trackpad_firmware='apple/tpmtfw-j700.bin')

    def test_neo_keyboard_probe_follows_firmware_admission(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(root, 'apple/tpmtfw-j700.bin')
            calls, stderr = self.admit(root, NEO)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid'])
            self.assertNotIn(b'trackpad firmware', stderr)
            self.assertIn(b'ALS calibration apple/j700-aop-als-cal.bin missing', stderr)

            (root / 'firmware/apple/tpmtfw-j700.bin').unlink()
            calls, stderr = self.admit(root, NEO)
            self.assertIn(b'trackpad firmware apple/tpmtfw-j700.bin missing', stderr)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid'])

    def test_neo_admits_aop_and_radio_once_their_firmware_is_in_place(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(root, 'apple/tpmtfw-j700.bin', 'apple/j700-aop-als-cal.bin', *MT7932_FIRMWARE)
            # In initrd (bluetooth=False), Wi-Fi and Bluetooth are deferred to real root.
            calls, stderr = self.admit(root, NEO)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'], stderr)
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac', 'mt7932_bt_pcie'], stderr)

            (root / 'firmware' / MT7932_FIRMWARE[0]).unlink()
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertIn(b'required firmware is missing: ' + MT7932_FIRMWARE[0].encode(), stderr)

    def test_neo_admits_27_2_and_stable_bt_firmware_names(self):
        base = [
            f for f in MT7932_FIRMWARE
            if not f.startswith(('mediatek/MT7932B0_', 'mediatek/MT7932B1_', 'mediatek/MT7932_PTB_'))
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(
                root, 'apple/tpmtfw-j700.bin', 'apple/j700-aop-als-cal.bin', *base,
                'mediatek/MT7932B0_OS_TypeB_0.1.44.0_241001003711.bin',
                'mediatek/MT7932B1_OS_TypeB_2.0.177.0_260706180356.bin',
                'mediatek/MT7932_PTB_IzubaA_0.1.0.0_20251021141303.ptx',
            )
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac', 'mt7932_bt_pcie'], stderr)

            (root / 'firmware/mediatek/MT7932B1_OS_TypeB_2.0.177.0_260706180356.bin').unlink()
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertIn(b'required firmware is missing: mediatek/mt7932/bt-b1.bin', stderr)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(
                root, 'apple/tpmtfw-j700.bin', 'apple/j700-aop-als-cal.bin', *base,
                'mediatek/mt7932/bt-b0.bin', 'mediatek/mt7932/bt-b1.bin', 'mediatek/mt7932/bt-ptb.ptx',
            )
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac', 'mt7932_bt_pcie'], stderr)

    def test_neo_without_als_calibration_gets_aop_after_root_extraction(self):
        # The speakers, headphone jack and microphone need aop too, so a
        # missing light sensor file holds it back in the initramfs only.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(root, 'apple/tpmtfw-j700.bin')
            calls, stderr = self.admit(root, NEO)
            self.assertNotIn('aop', calls)
            self.assertIn(b'AOP probe deferred', stderr)
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertIn('aop', calls)
            self.assertIn(b'ALS calibration apple/j700-aop-als-cal.bin missing; the ambient light sensor stays off', stderr)

    def test_selection_follows_the_device_tree_not_the_board(self):
        # The same board name with a Broadcom radio and an ALS that names no
        # calibration file: aop loads and the MT7932 drivers stay out.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls, stderr = self.admit(root, NEO)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'], stderr)
        # An MT7932 behind wifi0 on another board is admitted in real root as on the Neo.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.firmware(root, 'apple/tpmtfw-j413.bin', *MT7932_FIRMWARE)
            calls, stderr = self.admit(root, M2, radio='pci14c3,7932', trackpad_firmware='apple/tpmtfw-j413.bin',
                                       bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac', 'mt7932_bt_pcie'], stderr)

    def test_other_macs_keep_their_keyboard_driver(self):
        # M2 and later MacBooks use the same driver; desktops only load it.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.firmware(root, 'apple/tpmtfw-j413.bin')
            calls, stderr = self.admit(root, M2, trackpad_firmware='apple/tpmtfw-j413.bin')
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertNotIn(b'trackpad firmware', stderr)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls, stderr = self.admit(root, M2, trackpad_firmware='apple/tpmtfw-j413.bin')
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertIn(b'trackpad firmware apple/tpmtfw-j413.bin missing', stderr)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls, stderr = self.admit(root, 'apple,j274\0apple,t8103\0', trackpad=False)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertNotIn(b'trackpad firmware', stderr)

    def test_trackpad_firmware_is_the_one_its_node_names(self):
        # The multi-touch node's firmware-name decides the file, not the board.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.firmware(root, 'apple/tpmtfw-j700.bin')
            calls, stderr = self.admit(root, NEO, trackpad_firmware='apple/tpmtfw-j413.bin')
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertIn(b'trackpad firmware apple/tpmtfw-j413.bin missing', stderr)
            self.assertNotIn(b'tpmtfw-j700', stderr)

            vendor = root / 'firmware/vendor/apple/tpmtfw-j413.bin'
            vendor.parent.mkdir(parents=True)
            vendor.write_bytes(b'fixture')
            calls, stderr = self.admit(root, NEO)
            self.assertNotIn(b'trackpad firmware', stderr)
        # Without the property the driver sends no firmware: nothing to check,
        # even with no trackpad file for the board.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls, stderr = self.admit(root, M2)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertNotIn(b'trackpad firmware', stderr)

    def asmedia_bus(self, root, bound):
        pci = root / 'pci'
        device = pci / 'devices/0000:04:00.0'
        device.mkdir(parents=True)
        (device / 'vendor').write_text('0x1b21\n')
        (device / 'device').write_text('0x2142\n')
        if bound:
            (device / 'driver').mkdir()
        other = pci / 'devices/0000:03:00.0'
        other.mkdir()
        (other / 'vendor').write_text('0x1d6a\n')
        (other / 'device').write_text('0x04c0\n')
        (pci / 'drivers/xhci_hcd').mkdir(parents=True)
        (pci / 'drivers/xhci_hcd/bind').write_text('')
        return pci / 'drivers/xhci_hcd/bind'

    def test_xhci_pci_loads_before_an_optional_load_can_stop_admission(self):
        # Admission runs under set -e. A failed optional load (dockchannel-hid, aop, the
        # radio) must not leave every PCI xHCI without a driver, so xhci-pci comes first.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            device_tree(root, 'apple,j575c\0apple,t6041\0', trackpad=False)
            modprobe = root / 'modprobe'
            calls = root / 'module-calls'
            modprobe.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$AURORA_TEST_CALLS"\n'
                                '[ "$1" != aop ]\n')
            modprobe.chmod(0o755)
            env = dict(os.environ, AURORA_DT_ROOT=str(root / 'dt'),
                       AURORA_FIRMWARE_ROOT=str(root / 'firmware'), AURORA_MODPROBE=str(modprobe),
                       AURORA_SYS_MODULE=str(root / 'sys-module'), AURORA_TEST_CALLS=str(calls))
            result = subprocess.run(['sh', str(PACKAGE / 'aurora-peripheral-firmware.sh')],
                                    env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calls.read_text().splitlines(), ['xhci-pci', 'dockchannel-hid', 'aop'])

    def test_xhci_pci_is_loaded_after_the_handoff_and_probes_once(self):
        # A modular xhci-pci probes the ASMedia controller when it is loaded here, after the
        # firmware is reachable: admission loads it and binds nothing itself.
        compatible = 'apple,j575c\0apple,t6041\0'
        for firmware in (True, False):
            with tempfile.TemporaryDirectory() as temporary, self.subTest(firmware=firmware):
                root = Path(temporary)
                bind = self.asmedia_bus(root, bound=False)
                (root / 'sys-module/xhci_pci').mkdir(parents=True)
                (root / 'sys-module/xhci_pci/initstate').write_text('live\n')
                if firmware:
                    self.firmware(root, 'asmedia/asm2214a-apple.bin')
                os.environ['AURORA_PCI_ROOT'] = str(root / 'pci')
                try:
                    calls, stderr = self.admit(root, compatible, trackpad=False)
                finally:
                    del os.environ['AURORA_PCI_ROOT']
                self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
                self.assertEqual(bind.read_text(), '')

    def test_builtin_xhci_pci_still_gets_its_asmedia_controller_bound(self):
        # LEGACY-BUILTIN-XHCI: a kernel with xhci-pci built in (no initstate) probed too early.
        compatible = 'apple,j575c\0apple,t6041\0'
        for bound, firmware, expected in [(False, True, '0000:04:00.0\n'), (True, True, ''),
                                          (False, False, '')]:
            with tempfile.TemporaryDirectory() as temporary, self.subTest(bound=bound, firmware=firmware):
                root = Path(temporary)
                bind = self.asmedia_bus(root, bound)
                (root / 'sys-module/xhci_pci').mkdir(parents=True)
                if firmware:
                    self.firmware(root, 'asmedia/asm2214a-apple.bin')
                os.environ['AURORA_PCI_ROOT'] = str(root / 'pci')
                try:
                    calls, stderr = self.admit(root, compatible, trackpad=False)
                finally:
                    del os.environ['AURORA_PCI_ROOT']
                self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
                self.assertEqual(bind.read_text(), expected)
                self.assertEqual(b'probed with vendor firmware' in stderr, bool(expected))

    def test_xhci_pci_autoload_waits_for_admission(self):
        self.assertIn('blacklist xhci_pci', (PACKAGE / 'aurora-firmware-order.conf').read_text().splitlines())
        self.assertIn("  add_module 'xhci-pci?'", (PACKAGE / 'aurora-vendor.install').read_text().splitlines())

    def test_keyboard_driver_autoload_waits_for_admission(self):
        blacklist = (PACKAGE / 'aurora-firmware-order.conf').read_text().splitlines()
        self.assertIn('blacklist dockchannel-hid', blacklist)
        self.assertIn('  add_module dockchannel-hid', (PACKAGE / 'aurora-vendor.install').read_text().splitlines())

    def test_handoff_waits_for_the_esp_not_for_udev_to_settle(self):
        unit = (PACKAGE / 'aurora-vendor-firmware.service').read_text()
        self.assertNotIn('systemd-udev-settle', unit)
        self.assertNotIn('After=systemd-udevd.service systemd-udev-trigger.service', unit)
        for line in ('Wants=systemd-udevd.service systemd-udev-trigger.service',
                     'After=systemd-udevd.service'):
            self.assertIn(line, unit.splitlines())
        script = (PACKAGE / 'load-vendor-firmware').read_text()
        self.assertIn('udevadm wait --timeout=60 "$device"', script)
        self.assertNotIn('udevadm settle', script)
        # The keyboard is admitted before the disk unlock prompt, and the ESP
        # wait is bounded to 60 s instead of settling all of udev.
        self.assertIn('cryptsetup-pre.target', unit.split('Before=', 1)[1].splitlines()[0].split())
        self.assertNotIn('TimeoutStartSec', unit)

    def esp_wait(self, root, appears_after, mode='initrd', cmdline=None):
        """Run the handoff while the ESP's device node shows up late or never.

        The fake udevadm honours --timeout in 50 ms ticks, so the 60 s bound
        is 3 s here; findmnt reports the ESP only once its node exists. With a
        command line, the handoff also sees an initrd whose only root is the
        LUKS partition AURORA_ROOT, so it first looks for a plaintext root.
        """
        node = root / 'esp-node'
        initrd = {}
        if cmdline is not None:
            node = root / 'dev/disk/by-partuuid/5a1e0001-0000-4000-8000-00000000e5b0'
            node.parent.mkdir(parents=True)
            (root / 'dev/disk/by-partlabel').mkdir()
            (root / 'dev/disk/by-partlabel/AURORA_ROOT').touch()
            (root / 'cmdline').write_text(cmdline + '\n')
            (root / 'initrd-release').touch()
            (root / 'blkid').write_text('#!/bin/sh\necho crypto_LUKS\n')
            (root / 'blkid').chmod(0o755)
            initrd = dict(
                AURORA_INITRD_RELEASE=str(root / 'initrd-release'),
                AURORA_INITRD_FIRSTBOOT=str(root / 'initrd-firstboot'),
                AURORA_CRYPTTAB_INITRAMFS=str(root / 'crypttab.initramfs'),
                AURORA_DECLINED_STAMP=str(root / 'initrd-root-declined'),
                AURORA_IMAGE_LAYOUT=str(root / 'image-layout'),
                AURORA_KERNEL_CMDLINE=str(root / 'cmdline'),
                AURORA_DEV_ROOT=str(root / 'dev'),
                AURORA_BLKID=str(root / 'blkid'))
        esp = root / 'esp'
        (esp / 'vendorfw').mkdir(parents=True)
        (esp / 'vendorfw/firmware.cpio').write_bytes(b'fixture')
        tools = root / 'bin'
        tools.mkdir()
        for name, body in (
                ('udevadm', '[ "$1" = wait ] || exit 0\n'
                            'echo "udevadm $*" >> "$AURORA_TEST_CALLS"\n'
                            'ticks=${2#--timeout=}; ticks=$((ticks))\n'
                            'while [ ! -e "$AURORA_TEST_ESP_NODE" ]; do\n'
                            '  [ "$ticks" -gt 0 ] || exit 1\n'
                            '  sleep 0.05; ticks=$((ticks - 1))\n'
                            'done'),
                ('findmnt', f'[ -e "$AURORA_TEST_ESP_NODE" ] && echo "{esp}"'),
                ('mount', 'echo "mount $*" >> "$AURORA_TEST_CALLS"; exit 32'),
                ('cpio', 'echo cpio >> "$AURORA_TEST_CALLS"; mkdir -p vendorfw; '
                         'cat > vendorfw/.vendorfw.manifest'),
                ('modprobe', 'echo "modprobe $1" >> "$AURORA_TEST_CALLS"'),
                # The real admission script, installed executable by the package.
                ('admission', f'exec sh "{PACKAGE / "aurora-peripheral-firmware.sh"}"')):
            (tools / name).write_text(f'#!/bin/sh\n{body}\n')
            (tools / name).chmod(0o755)
        (root / 'property').write_bytes(b'5A1E0001-0000-4000-8000-00000000E5B0\0')
        (root / 'compatible').write_bytes(b'apple,j413\0apple,t8112\0')
        env = dict(
            os.environ,
            PATH=f'{tools}:{os.environ["PATH"]}',
            AURORA_ESP_PROPERTY=str(root / 'property'),
            AURORA_PERIPHERAL_ADMISSION=str(tools / 'admission'),
            AURORA_DT_COMPATIBLE=str(root / 'compatible'),
            AURORA_PCI_ROOT=str(root / 'pci'),
            AURORA_SYS_MODULE=str(root / 'sys-module'),
            AURORA_FIRMWARE_DESTINATION=str(root / 'destination'),
            AURORA_FIRMWARE_SEARCH_PATH=str(root / 'search-path'),
            AURORA_TEST_ESP_NODE=str(node),
            AURORA_TEST_CALLS=str(root / 'calls'),
            **initrd,
        )
        start = time.monotonic()
        handoff = subprocess.Popen(['bash', str(PACKAGE / 'load-vendor-firmware'), mode], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if appears_after is not None:
            time.sleep(appears_after)
            node.touch()
        stdout, stderr = handoff.communicate(timeout=30)
        elapsed = time.monotonic() - start
        return handoff.returncode, stderr, (root / 'calls').read_text().splitlines(), elapsed

    def test_late_esp_is_waited_for_and_its_firmware_reaches_the_keyboard_probe(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            status, stderr, calls, elapsed = self.esp_wait(root, appears_after=0.5)
            self.assertEqual(status, 0, stderr)
            # The firmware is unpacked before the keyboard driver probes.
            self.assertEqual(calls, [
                'udevadm wait --timeout=60 /dev/disk/by-partuuid/5a1e0001-0000-4000-8000-00000000e5b0',
                'cpio', 'modprobe xhci-pci', 'modprobe dockchannel-hid', 'modprobe aop'])
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))
            # The wait ends when the node appears, not at its bound.
            self.assertLess(elapsed, 2.5)

    def test_missing_esp_is_bounded_and_still_admits_the_keyboard(self):
        for mode, expected_status, message in (
                ('initrd', 0, b'handoff failed; the real root will retry it'),
                ('runtime', 1, b'handoff failed; admitting peripherals without it')):
            with tempfile.TemporaryDirectory() as temporary, self.subTest(mode=mode):
                root = Path(temporary)
                status, stderr, calls, elapsed = self.esp_wait(root, appears_after=None, mode=mode)
                self.assertEqual(status, expected_status, stderr)
                self.assertIn(message, stderr)
                self.assertEqual(calls, [
                    'udevadm wait --timeout=60 /dev/disk/by-partuuid/5a1e0001-0000-4000-8000-00000000e5b0',
                    'modprobe xhci-pci', 'modprobe dockchannel-hid', 'modprobe aop'])
                self.assertFalse((root / 'search-path').exists())
                # 60 ticks of 50 ms: the wait gives up at its bound.
                self.assertGreaterEqual(elapsed, 2.5)
                self.assertLess(elapsed, 10)

    def test_missing_esp_is_waited_for_once_before_an_encrypted_root(self):
        # can_defer_initrd_handoff and the extraction both need the ESP. Avoid
        # running two 60 s waits on the same missing ESP before admitting the
        # keyboard for a disk unlock prompt.
        cmdline = 'root=UUID=424a4a29-3396-479d-85d8-f61b6e2755b8 rw quiet splash'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            status, stderr, calls, elapsed = self.esp_wait(root, appears_after=None, cmdline=cmdline)
            self.assertEqual(status, 0, stderr)
            self.assertIn(b'handoff failed; the real root will retry it', stderr)
            self.assertEqual([c.split()[:3] for c in calls if c.startswith('udevadm wait')],
                             [['udevadm', 'wait', '--timeout=60']])
            self.assertEqual(calls[1:], ['modprobe xhci-pci', 'modprobe dockchannel-hid', 'modprobe aop'])
            self.assertFalse((root / 'destination/.initrd-stage').exists())
            # One bound of 60 ticks (3 s here), well short of a second one.
            self.assertGreaterEqual(elapsed, 2.5)
            self.assertLess(elapsed, 5.5)
        # An ESP that shows up during that one wait is still used.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            status, stderr, calls, elapsed = self.esp_wait(root, appears_after=0.5, cmdline=cmdline)
            self.assertEqual(status, 0, stderr)
            self.assertEqual(calls[1:], ['cpio', 'modprobe xhci-pci', 'modprobe dockchannel-hid', 'modprobe aop'])
            self.assertLess(elapsed, 2.5)

    def test_initrd_omits_radio_modules_and_keeps_wireless_regdb_for_real_root(self):
        install_hook = (PACKAGE / 'aurora-vendor.install').read_text().splitlines()
        self.assertNotIn("  add_module 'mt7932-fullmac?'", install_hook)
        self.assertNotIn("  add_module 'mt7932_bt_pcie?'", install_hook)
        self.assertNotIn('  add_module mt7932-fullmac', install_hook)
        self.assertNotIn('  add_module mt7932_bt_pcie', install_hook)
        self.assertNotIn('  add_file /usr/lib/firmware/regulatory.db', install_hook)
        self.assertNotIn('  add_file /usr/lib/firmware/regulatory.db.p7s', install_hook)
        alpm_hook = (PACKAGE / 'aurora-firmware.hook').read_text().splitlines()
        self.assertIn('Target = usr/lib/initcpio/install/aurora-vendor', alpm_hook)
        self.assertNotIn('Target = usr/lib/firmware/regulatory.db', alpm_hook)
        self.assertNotIn('Target = usr/lib/firmware/regulatory.db.p7s', alpm_hook)
        self.assertTrue(any(l.startswith("Exec = /usr/bin/sh -c 'for preset in /etc/mkinitcpio.d/*.preset") and 'exec /usr/bin/mkinitcpio -P' in l for l in alpm_hook))
        pkgbuild = (PACKAGE / 'PKGBUILD').read_text()
        self.assertIn("'wireless-regdb'", pkgbuild)
        self.assertIn("'aurora-firmware.hook'", pkgbuild)
        self.assertIn('install -Dm644 aurora-firmware.hook "$pkgdir/usr/share/libalpm/hooks/95-aurora-firmware.hook"',
                      pkgbuild)
        self.assertRegex(pkgbuild, r"(?m)^conflicts=\('asahi-fwextract' 'aurora-fwextract'\)$")
        self.assertRegex(pkgbuild, r"(?m)^replaces=\('asahi-fwextract' 'aurora-fwextract'\)$")

    def test_failed_firmware_handoff_still_admits_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            admission = root / 'admission'
            admission.write_text('#!/bin/sh\necho "$AURORA_ADMIT_BLUETOOTH" >> "$AURORA_TEST_CALLS"\n')
            admission.chmod(0o755)
            calls = root / 'admissions'
            env = dict(
                os.environ,
                AURORA_ESP_PROPERTY=str(root / 'missing-property'),
                AURORA_PERIPHERAL_ADMISSION=str(admission),
                AURORA_TEST_CALLS=str(calls),
            )
            script = PACKAGE / 'load-vendor-firmware'
            subprocess.run(['bash', str(script)], check=True, env=env, capture_output=True)
            self.assertEqual(calls.read_text().splitlines(), ['0'])

            calls.unlink()
            (root / 'property').write_bytes(b'not-a-partition-uuid\0')
            env['AURORA_ESP_PROPERTY'] = str(root / 'property')
            result = subprocess.run(['bash', str(script), 'runtime'], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'handoff failed; admitting peripherals without it', result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ['1'])

            # The initrd leaves the verdict to the real root's retry: a failed
            # initrd unit would stay listed as failed after switch-root.
            calls.unlink()
            result = subprocess.run(['bash', str(script)], env=env, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b'handoff failed; the real root will retry it', result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ['0'])

    def firmware_handoff(self, root, esp, cmdline='', *, mode='runtime', cpio_status=0):
        """Run either handoff with the ESP already mounted at esp."""
        tools = root / 'bin'
        tools.mkdir(exist_ok=True)
        (root / 'cmdline').write_text(cmdline + '\n')
        for name, body in (('udevadm', 'exit 0'), ('findmnt', f'echo "{esp}"'),
                           ('mount', 'echo "mount $*" >> "$AURORA_TEST_CALLS"; exit 32'),
                           ('cpio', 'echo "cpio $*" >> "$AURORA_TEST_CALLS"; mkdir -p vendorfw; '
                                    'cat > vendorfw/.vendorfw.manifest; '
                                    f'exit {cpio_status}')):
            (tools / name).write_text(f'#!/bin/sh\n{body}\n')
            (tools / name).chmod(0o755)
        admission = root / 'admission'
        admission.write_text('#!/bin/sh\necho "admit $AURORA_ADMIT_BLUETOOTH" >> "$AURORA_TEST_CALLS"\n')
        admission.chmod(0o755)
        (root / 'property').write_bytes(b'5A1E0001-0000-4000-8000-00000000E5B0\0')
        env = dict(
            os.environ,
            PATH=f'{tools}:{os.environ["PATH"]}',
            AURORA_ESP_PROPERTY=str(root / 'property'),
            AURORA_KERNEL_CMDLINE=str(root / 'cmdline'),
            AURORA_PERIPHERAL_ADMISSION=str(admission),
            AURORA_FIRMWARE_DESTINATION=str(root / 'destination'),
            AURORA_FIRMWARE_SEARCH_PATH=str(root / 'search-path'),
            AURORA_TEST_CALLS=str(root / 'calls'),
        )
        result = subprocess.run(['bash', str(PACKAGE / 'load-vendor-firmware'), mode], env=env,
                                capture_output=True)
        return result, (root / 'calls').read_text().splitlines()

    def test_runtime_retries_after_cpio_wrote_a_manifest_then_failed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            esp = root / 'esp'
            (esp / 'vendorfw').mkdir(parents=True)
            archive = esp / 'vendorfw/firmware.cpio'
            archive.write_bytes(b'partial')
            result, calls = self.firmware_handoff(root, esp, mode='initrd', cpio_status=2)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b'the real root will retry', result.stderr)
            self.assertEqual(calls[-1], 'admit 0')
            self.assertFalse((root / 'search-path').exists())
            self.assertFalse((root / 'destination/vendorfw').exists())

            archive.write_bytes(b'complete')
            result, calls = self.firmware_handoff(root, esp)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sum(c.startswith('cpio ') for c in calls), 2, calls)
            self.assertEqual(calls[-1], 'admit 1')
            self.assertEqual((root / 'destination/vendorfw/.vendorfw.manifest').read_bytes(), b'complete')
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

    def test_runtime_retry_reads_the_mounted_esp(self):
        # The real root has the ESP mounted read-write; mounting it again
        # read-only is refused, so the retry must read it in place.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'esp/vendorfw').mkdir(parents=True)
            (root / 'esp/vendorfw/firmware.cpio').write_bytes(b'fixture')
            result, calls = self.firmware_handoff(root, root / 'esp')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(calls, ['cpio --quiet --extract --unconditional --no-absolute-filenames --io-size=131072', 'admit 1'])
            self.assertEqual((root / 'destination/vendorfw/.vendorfw.manifest').read_bytes(), b'fixture')
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

    def test_signed_boot_extracts_only_the_archive_it_binds(self):
        # A signed UKI's command line carries the archive's digest; the ESP is
        # outside the signature, so any other archive is refused before cpio
        # runs and the firmware search path is left alone.
        digest = 'sha256:' + hashlib.sha256(b'fixture').hexdigest()
        other = 'sha256:' + hashlib.sha256(b'replaced').hexdigest()
        cases = {
            'matching digest': (f'root=UUID=x aurora.vendorfw={digest} lockdown=integrity', 0),
            'other digest': (f'aurora.vendorfw={other}', 1),
            'no archive trusted': ('aurora.vendorfw=none', 1),
            'malformed digest': ('aurora.vendorfw=sha256:XYZ', 1),
            'empty value': ('quiet aurora.vendorfw= splash', 1),
            'unsigned boot': ('root=UUID=x', 0),
        }
        for name, (cmdline, status) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'esp/vendorfw').mkdir(parents=True)
                (root / 'esp/vendorfw/firmware.cpio').write_bytes(b'fixture')
                result, calls = self.firmware_handoff(root, root / 'esp', cmdline)
                destination = root / 'destination'
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertFalse((destination / '.vendorfw.cpio').exists(), 'the private copy is removed')
                if status == 0:
                    self.assertEqual(calls, ['cpio --quiet --extract --unconditional --no-absolute-filenames --io-size=131072',
                                             'admit 1'])
                    self.assertEqual((destination / 'vendorfw/.vendorfw.manifest').read_bytes(), b'fixture')
                    self.assertEqual((root / 'search-path').read_text(), str(destination / 'vendorfw'))
                else:
                    self.assertEqual(calls, ['admit 1'])
                    self.assertIn(b'<3>Aurora:', result.stderr)
                    self.assertFalse((destination / 'vendorfw').exists())
                    self.assertFalse((root / 'search-path').exists())

    def test_initrd_carries_the_digest_tools(self):
        install = (PACKAGE / 'aurora-vendor.install').read_text()
        for binary in ('cp', 'rm', 'sha256sum'):
            self.assertRegex(install, rf'for binary in [^;]*\b{binary}\b')

    def test_esp_without_vendor_firmware_admits_cleanly(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'esp').mkdir()
            result, calls = self.firmware_handoff(root, root / 'esp')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b'the ESP has no vendor firmware; admitting peripherals without it', result.stderr)
            self.assertNotIn(b'handoff failed', result.stderr)
            self.assertEqual(calls, ['admit 1'])
            self.assertFalse((root / 'search-path').exists())

    def test_load_vendor_firmware_prefers_aurora_and_skips_degenerate(self):
        good = b'5A1E0001-0000-4000-8000-00000000E5B0\0'
        for case, aurora_val, asahi_val in (
            ('aurora only', good, None),
            ('asahi only', None, good),
            ('empty aurora', b'', good),
            ('nul aurora', b'\0', good),
            ('leading nul aurora', b'\0' + good, good),
            ('whitespace aurora', b'  \n\0', good),
            ('malformed aurora', b'not-a-uuid\0', good),
        ):
            with self.subTest(case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'esp/vendorfw').mkdir(parents=True)
                (root / 'esp/vendorfw/firmware.cpio').write_bytes(b'fixture')
                chosen = root / 'chosen'
                chosen.mkdir()
                if aurora_val is not None:
                    (chosen / 'aurora,efi-system-partition').write_bytes(aurora_val)
                if asahi_val is not None:
                    (chosen / 'asahi,efi-system-partition').write_bytes(asahi_val)
                (root / 'cmdline').write_text('root=fstab\n')
                tools = root / 'bin'
                tools.mkdir()
                for name, body in (('udevadm', 'exit 0'), ('findmnt', f'echo "{root / "esp"}"'),
                                   ('mount', 'exit 32'),
                                   ('cpio', 'mkdir -p vendorfw; cat > vendorfw/.vendorfw.manifest')):
                    (tools / name).write_text(f'#!/bin/sh\n{body}\n')
                    (tools / name).chmod(0o755)
                admit = root / 'admit'
                admit.write_text('#!/bin/sh\nexit 0\n')
                admit.chmod(0o755)
                env = dict(os.environ, PATH=f'{tools}:{os.environ["PATH"]}',
                           AURORA_DEVICE_TREE_CHOSEN=str(chosen),
                           AURORA_KERNEL_CMDLINE=str(root / 'cmdline'),
                           AURORA_PERIPHERAL_ADMISSION=str(admit),
                           AURORA_FIRMWARE_DESTINATION=str(root / 'destination'),
                           AURORA_FIRMWARE_SEARCH_PATH=str(root / 'search-path'))
                env.pop('AURORA_ESP_PROPERTY', None)
                result = subprocess.run(['bash', str(PACKAGE / 'load-vendor-firmware'), 'runtime'],
                                        env=env, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root / 'destination/vendorfw/.vendorfw.manifest').read_bytes(), b'fixture')

    def test_asahi_scripts_functions_and_initcpio_hook_aurora_names(self):
        scripts_dir = PACKAGE.parent / 'update-aura'
        functions = scripts_dir / 'functions.sh'
        hook = (scripts_dir / 'initcpio-hook-aurora').read_text()
        self.assertNotIn(':: Asahi', hook)
        self.assertIn('/usr/share/aurora-vendor-firmware/functions.sh', hook)
        self.assertIn('aurora,efi-system-partition', hook)
        self.assertIn('asahi,efi-system-partition', hook)
        good = '5a1e0001-0000-4000-8000-00000000e5b0'
        other = '6b2f0002-0000-4000-8000-00000000e5b1'
        for name, aurora_val, asahi_val in (
            ('aurora only', good.encode() + b'\0', None),
            ('asahi only', None, good.encode() + b'\0'),
            ('both valid aurora wins', good.encode() + b'\0', other.encode() + b'\0'),
            ('empty aurora', b'', good.encode() + b'\0'),
            ('nul aurora', b'\0', good.encode() + b'\0'),
            ('leading nul aurora', b'\0' + other.encode(), good.encode() + b'\0'),
            ('whitespace aurora', b' \t\n\0', good.encode() + b'\0'),
            ('malformed aurora', b'not-a-uuid\0', good.encode() + b'\0'),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                chosen = root / 'proc/device-tree/chosen'
                chosen.mkdir(parents=True)
                if aurora_val is not None:
                    (chosen / 'aurora,efi-system-partition').write_bytes(aurora_val)
                if asahi_val is not None:
                    (chosen / 'asahi,efi-system-partition').write_bytes(asahi_val)
                res = subprocess.run(
                    ['sh', '-c', f'. "{functions}" && aurora_chosen_esp_uuid'],
                    env=dict(os.environ, AURORA_INITRD_ROOT=str(root)),
                    capture_output=True, text=True,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), good)

    def initrd_defer_run(self, root, cmdline, *, fstypes=None, root_present=True,
                         esp_present=True, sysfs_esp=None, blkid_partuuid_dev=None,
                         aurora_root_present=False, crypttab=None,
                         firstboot_pending=False, declined_uuid=None, mode='initrd',
                         real_admission=False, cpio_body=None, image_layout=False):
        """Run load-vendor-firmware in an initrd-like environment."""
        fstypes = fstypes or {}
        dev = root / 'dev'
        (dev / 'disk/by-uuid').mkdir(parents=True, exist_ok=True)
        (dev / 'disk/by-partuuid').mkdir(parents=True, exist_ok=True)
        (dev / 'disk/by-partlabel').mkdir(parents=True, exist_ok=True)
        sys_block = root / 'sys/class/block'
        sys_block.mkdir(parents=True, exist_ok=True)
        esp_uuid = '5a1e0001-0000-4000-8000-00000000e5b0'
        root_uuid = '424a4a29-3396-479d-85d8-f61b6e2755b8'
        if esp_present:
            (dev / 'disk/by-partuuid' / esp_uuid).write_text('')
        if sysfs_esp is not None:
            (dev / sysfs_esp).write_text('')
            blk = sys_block / sysfs_esp
            blk.mkdir(parents=True, exist_ok=True)
            (blk / 'uevent').write_text(
                f'MAJOR=259\nMINOR=1\nDEVNAME={sysfs_esp}\nDEVTYPE=partition\nPARTUUID={esp_uuid.upper()}\n'
            )
        if blkid_partuuid_dev is not None:
            (dev / blkid_partuuid_dev).write_text('')
        if root_present:
            (dev / 'disk/by-uuid' / root_uuid).write_text('')
        if aurora_root_present:
            (dev / 'disk/by-partlabel/AURORA_ROOT').write_text('')
        esp = root / 'esp'
        (esp / 'vendorfw').mkdir(parents=True, exist_ok=True)
        (esp / 'vendorfw/firmware.cpio').write_bytes(b'fixture')
        (root / 'cmdline').write_text(cmdline + '\n')
        (root / 'initrd-release').write_text('ID=aurora\n')
        (root / 'property').write_bytes(esp_uuid.encode() + b'\0')
        crypttab_path = root / 'crypttab.initramfs'
        if crypttab is not None:
            crypttab_path.write_text(crypttab)
        firstboot_path = root / 'initrd-firstboot'
        if firstboot_pending:
            firstboot_path.write_text('')
        declined_path = root / 'initrd-root-declined'
        if declined_uuid is not None:
            declined_path.write_text(f'format=1\nphase=declined\nroot_uuid={declined_uuid}\n')
        if image_layout:
            (root / 'image-layout').write_text('format=1\n')
        tools = root / 'bin'
        tools.mkdir(exist_ok=True)
        blkid_cases = '\n'.join(f'  *{k}) printf "%s\\n" "{v}" ;;' for k, v in fstypes.items())
        blkid_partuuid_line = (
            f'if [[ "$*" == *"-t PARTUUID={esp_uuid}"* ]]; then printf "%s\\n" "{dev / blkid_partuuid_dev}"; exit 0; fi\n'
            if blkid_partuuid_dev is not None else ''
        )
        cpio_script = cpio_body or 'echo cpio >> "$AURORA_TEST_CALLS"; mkdir -p vendorfw; cat > vendorfw/.vendorfw.manifest'
        for name, body in (
            ('udevadm', 'echo "udevadm $*" >> "$AURORA_TEST_CALLS"\nexit 0'),
            ('findmnt', f'echo "{esp}"'),
            ('mount', 'echo "mount $*" >> "$AURORA_TEST_CALLS"; exit 32'),
            ('cpio', cpio_script),
            ('modprobe', 'echo "modprobe $1" >> "$AURORA_TEST_CALLS"'),
            ('blkid', f'{blkid_partuuid_line}target="${{@: -1}}"\ncase "$target" in\n{blkid_cases}\nesac\n'),
        ):
            (tools / name).write_text(f'#!/bin/bash\n{body}\n')
            (tools / name).chmod(0o755)
        if real_admission:
            self.neo(root)
            self.firmware(root, 'apple/tpmtfw-j700.bin', 'apple/j700-aop-als-cal.bin', *MT7932_FIRMWARE)
            admit = root / 'admit'
            admit.write_text(f'#!/bin/sh\nexec sh "{PACKAGE / "aurora-peripheral-firmware.sh"}"\n')
            admit.chmod(0o755)
        else:
            admit = root / 'admit'
            admit.write_text(
                '#!/bin/sh\n'
                'echo "admit bt=${AURORA_ADMIT_BLUETOOTH:-0} input=${AURORA_ADMIT_INPUT_ONLY:-0}" >> "$AURORA_TEST_CALLS"\n'
            )
            admit.chmod(0o755)
        calls = root / 'calls'
        env = dict(
            os.environ,
            PATH=f'{tools}:{os.environ["PATH"]}',
            AURORA_INITRD_RELEASE=str(root / 'initrd-release'),
            AURORA_INITRD_FIRSTBOOT=str(firstboot_path),
            AURORA_CRYPTTAB_INITRAMFS=str(crypttab_path),
            AURORA_DECLINED_STAMP=str(declined_path),
            AURORA_IMAGE_LAYOUT=str(root / 'image-layout'),
            AURORA_DEV_ROOT=str(dev),
            AURORA_SYS_BLOCK=str(sys_block),
            AURORA_BLKID=str(tools / 'blkid'),
            AURORA_DT_ROOT=str(root / 'dt'),
            AURORA_MODPROBE=str(tools / 'modprobe'),
            AURORA_SYS_MODULE=str(root / 'sys-module'),
            AURORA_PCI_ROOT=str(root / 'pci'),
            AURORA_ESP_PROPERTY=str(root / 'property'),
            AURORA_KERNEL_CMDLINE=str(root / 'cmdline'),
            AURORA_PERIPHERAL_ADMISSION=str(admit),
            AURORA_FIRMWARE_DESTINATION=str(root / 'destination'),
            AURORA_FIRMWARE_SEARCH_PATH=str(root / 'search-path'),
            AURORA_TEST_CALLS=str(calls),
        )
        res = subprocess.run(['bash', str(PACKAGE / 'load-vendor-firmware'), mode],
                             env=env, capture_output=True)
        recorded = calls.read_text().splitlines() if calls.exists() else []
        return res, recorded

    def test_initrd_defers_vendor_firmware_and_admission_on_plaintext_root(self):
        root_uuid = '424a4a29-3396-479d-85d8-f61b6e2755b8'
        unit = (PACKAGE / 'aurora-vendor-firmware.service').read_text()
        before_tokens = unit.split('Before=', 1)[1].splitlines()[0].split()
        self.assertNotIn('sysroot.mount', before_tokens)
        self.assertIn('cryptsetup-pre.target', before_tokens)
        self.assertIn('aurora-initrd-root.service', before_tokens)
        self.assertIn('initrd-cleanup.service', before_tokens)
        install = (PACKAGE / 'aurora-vendor.install').read_text()
        self.assertRegex(install, r'for binary in [^;]*\bmv\b')
        self.assertIn('add_file /usr/lib/systemd/system/aurora-emergency-input.service', install)
        self.assertIn(
            'add_symlink /usr/lib/systemd/system/emergency.target.wants/aurora-emergency-input.service ../aurora-emergency-input.service',
            install,
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            res, calls = self.initrd_defer_run(
                root,
                f'root=UUID={root_uuid} rw quiet splash',
                fstypes={root_uuid: 'btrfs'},
                crypttab='# comment-only crypttab\n\n',
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(b'plaintext root detected; deferring', res.stderr)
            self.assertEqual(calls, [])
            self.assertFalse((root / 'destination/vendorfw').exists())
            self.assertFalse((root / 'search-path').exists())

    def test_initrd_runs_vendor_firmware_for_encrypted_and_special_boots(self):
        root_uuid = '424a4a29-3396-479d-85d8-f61b6e2755b8'
        cases = (
            ('rd.luks.name', f'root=UUID={root_uuid} rd.luks.name={root_uuid}=root',
             dict(fstypes={root_uuid: 'btrfs'})),
            ('cryptdevice', f'cryptdevice=UUID={root_uuid}:root root=UUID={root_uuid}',
             dict(fstypes={root_uuid: 'btrfs'})),
            ('mapper root', 'root=/dev/mapper/root rw',
             dict(fstypes={root_uuid: 'btrfs'})),
            ('rd.break', f'root=UUID={root_uuid} rd.break',
             dict(fstypes={root_uuid: 'btrfs'})),
            ('emergency', f'root=UUID={root_uuid} emergency',
             dict(fstypes={root_uuid: 'btrfs'})),
            ('active crypttab', f'root=UUID={root_uuid} rw',
             dict(fstypes={root_uuid: 'btrfs'}, crypttab=f'root UUID={root_uuid} none luks\n')),
            ('firstboot marker', f'root=UUID={root_uuid} rw',
             dict(fstypes={root_uuid: 'btrfs'}, firstboot_pending=True)),
            ('crypto_LUKS root', f'root=UUID={root_uuid} rw',
             dict(fstypes={root_uuid: 'crypto_LUKS'})),
            ('aurora LUKS partition', f'root=UUID={root_uuid} rw',
             dict(root_present=False, aurora_root_present=True,
                  fstypes={'AURORA_ROOT': 'crypto_LUKS'})),
            ('offline-encrypted despite stale stamp', f'root=UUID={root_uuid} rw',
             dict(root_present=False, declined_uuid=root_uuid)),
        )
        for name, cmdline, kwargs in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                res, calls = self.initrd_defer_run(root, cmdline, **kwargs)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn('cpio', calls, f'{name}: {calls}')
                self.assertIn('admit bt=0 input=0', calls, f'{name}: {calls}')
                self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

    def test_plaintext_root_extracts_beside_its_mount(self):
        root_uuid = '424a4a29-3396-479d-85d8-f61b6e2755b8'
        unit = (PACKAGE / 'aurora-vendor-firmware-stage.service').read_text().splitlines()
        self.assertIn('ConditionPathExists=/run/aurora-firmware/.initrd-stage', unit)
        self.assertIn('After=systemd-udevd.service aurora-vendor-firmware.service', unit)
        # The pivot waits for it; the root's mount does not.
        self.assertIn('Before=initrd-cleanup.service', unit)
        self.assertEqual(len([line for line in unit if line.startswith('Before=')]), 1)
        self.assertIn('SuccessExitStatus=143 SIGTERM', unit)
        install = (PACKAGE / 'aurora-vendor.install').read_text()
        self.assertIn('initrd.target.wants/aurora-vendor-firmware-stage.service', install)
        self.assertIn('Target = usr/lib/aurora/initrd/aurora-vendor-firmware-stage.service',
                      (PACKAGE / 'aurora-firmware.hook').read_text().splitlines())

        # aurora-initrd-root's full path may mount the ESP read-write, so with an
        # image layout only a root its fast path accepts is staged beside it.
        for name, staged, kwargs in (
                ('no aurora-initrd-root', True, {}),
                ('finalized root', True, dict(image_layout=True, declined_uuid=root_uuid)),
                ('no stamp', False, dict(image_layout=True)),
                ("another root's stamp", False, dict(
                    image_layout=True, declined_uuid='11111111-1111-1111-1111-111111111111'))):
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                res, calls = self.initrd_defer_run(root, f'root=UUID={root_uuid} rw',
                                                   fstypes={root_uuid: 'btrfs'}, **kwargs)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(b'plaintext root detected; deferring', res.stderr)
                self.assertEqual(calls, [])
                self.assertEqual((root / 'destination/.initrd-stage').exists(), staged)

        # Stage extracts without waiting on udev and without probing any device.
        for name, kwargs in (('udev link', {}),
                             ('sysfs only', dict(esp_present=False, sysfs_esp='nvme0n1p1'))):
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                res, calls = self.initrd_defer_run(root, f'root=UUID={root_uuid} rw', mode='stage', **kwargs)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(calls, ['cpio'])
                self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

        # The unlock path never leaves the flag: it extracts before the prompt.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.initrd_defer_run(root, f'root=UUID={root_uuid} rw', fstypes={root_uuid: 'crypto_LUKS'})
            self.assertFalse((root / 'destination/.initrd-stage').exists())

    def test_stopped_extraction_releases_the_esp(self):
        # systemd signals the whole control group. The mount must go, whether the
        # signal lands in the extraction or while mount itself is finishing.
        for name, slow in (('extracting', 'cpio'), ('mounting', 'mount')):
            for sig in (signal.SIGTERM, signal.SIGINT):
                with self.subTest(name, signal=sig), tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    tools = root / 'bin'
                    tools.mkdir()
                    esp_uuid = '5a1e0001-0000-4000-8000-00000000e5b0'
                    (root / 'dev/disk/by-partuuid').mkdir(parents=True)
                    (root / 'dev/disk/by-partuuid' / esp_uuid).touch()
                    (root / 'property').write_text(esp_uuid)
                    (root / 'cmdline').write_text('root=UUID=x\n')
                    esp = root / 'mnt'
                    (esp / 'vendorfw').mkdir(parents=True)
                    (esp / 'vendorfw/firmware.cpio').write_bytes(b'fixture')
                    script = root / 'load-vendor-firmware'
                    script.write_text((PACKAGE / 'load-vendor-firmware').read_text()
                                      .replace('/run/aurora-esp', str(esp)))
                    hang = 'touch "$AURORA_TEST_READY"; exec sleep 20'
                    for tool, body in (
                            ('findmnt', 'exit 1'),
                            ('mount', 'echo mount >> "$AURORA_TEST_CALLS"' + (f'; {hang}' if slow == 'mount' else '')),
                            ('umount', 'echo "umount $*" >> "$AURORA_TEST_CALLS"'),
                            ('cpio', hang if slow == 'cpio' else 'exit 1'),
                            ('admit', 'echo admit >> "$AURORA_TEST_CALLS"')):
                        (tools / tool).write_text(f'#!/bin/sh\n{body}\n')
                        (tools / tool).chmod(0o755)
                    env = dict(os.environ, PATH=f'{tools}:{os.environ["PATH"]}',
                               AURORA_DEV_ROOT=str(root / 'dev'), AURORA_ESP_PROPERTY=str(root / 'property'),
                               AURORA_KERNEL_CMDLINE=str(root / 'cmdline'),
                               AURORA_PERIPHERAL_ADMISSION=str(tools / 'admit'),
                               AURORA_FIRMWARE_DESTINATION=str(root / 'destination'),
                               AURORA_FIRMWARE_SEARCH_PATH=str(root / 'search-path'),
                               AURORA_TEST_READY=str(root / 'ready'), AURORA_TEST_CALLS=str(root / 'calls'))
                    # A background job of a shell ignores SIGINT; a fresh session does not.
                    run = subprocess.Popen(['bash', str(script), 'stage'], env=env, start_new_session=True,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    deadline = time.monotonic() + 10
                    while not (root / 'ready').exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    os.killpg(run.pid, sig)
                    _, stderr = run.communicate(timeout=10)
                    self.assertEqual(run.returncode, 128 + sig, stderr)
                    self.assertEqual((root / 'calls').read_text().splitlines(), ['mount', f'umount {esp}'])
                    self.assertEqual(list((root / 'destination').glob('vendorfw*')), [])
                    self.assertFalse((root / 'search-path').exists())

    def test_symlinked_vendorfw_in_the_archive_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'elsewhere').mkdir()
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='extract',
                                               cpio_body=f'ln -s "{root / "elsewhere"}" vendorfw')
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(b'handoff failed', res.stderr)
            self.assertFalse(os.path.lexists(root / 'destination/vendorfw'))
            self.assertEqual(list((root / 'elsewhere').iterdir()), [])
            self.assertFalse((root / 'search-path').exists())

    def test_image_is_marked_until_firstboot_and_its_id_change_are_done(self):
        stubs = 'add_module() { :; }; add_binary() { :; }; add_file() { :; }; add_symlink() { :; }\n'
        for state, marked in ((None, False), ('pending', True), ('ids-changed', True)):
            with self.subTest(state), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'firstboot').mkdir()
                if state:
                    (root / 'firstboot' / state).touch()
                subprocess.run(['bash', '-c', stubs + 'source "$1"; build', 'test',
                                str(PACKAGE / 'aurora-vendor.install')], check=True, capture_output=True,
                               env=dict(os.environ, BUILDROOT=str(root / 'image'),
                                        AURORA_FIRSTBOOT_STATE=str(root / 'firstboot')))
                self.assertEqual((root / 'image/etc/aurora/initrd-firstboot').exists(), marked)

    def test_early_input_does_not_hold_up_the_boot(self):
        unit = (PACKAGE / 'aurora-early-input.service').read_text().splitlines()
        self.assertIn('DefaultDependencies=no', unit)
        # The trackpad and ASMedia probes read vendor firmware once.
        self.assertIn('After=aurora-vendor-firmware-extract.service', unit)
        self.assertEqual([line for line in unit if line.startswith('Before=')],
                         ['Before=aurora-peripherals.service shutdown.target'])
        self.assertFalse([line for line in unit if line.startswith('Wants=')])
        self.assertIn('ExecStart=/usr/libexec/aurora/load-vendor-firmware input', unit)
        self.assertIn('sysinit.target.wants/aurora-early-input.service', (PACKAGE / 'PKGBUILD').read_text())

    def test_real_root_extract_mode_unpacks_without_probing_devices(self):
        extract_unit = (PACKAGE / 'aurora-vendor-firmware-extract.service').read_text()
        self.assertIn('ConditionPathExists=!/run/aurora-firmware/vendorfw/.vendorfw.manifest', extract_unit)
        self.assertNotIn('After=systemd-udevd.service', extract_unit)
        wants_tokens = extract_unit.split('Wants=', 1)[1].splitlines()[0].split()
        before_tokens = extract_unit.split('Before=', 1)[1].splitlines()[0].split()
        self.assertIn('cryptsetup-pre.target', wants_tokens)
        self.assertIn('local-fs-pre.target', wants_tokens)
        for target in ('systemd-udev-trigger.service', 'local-fs-pre.target', 'cryptsetup-pre.target'):
            self.assertIn(target, before_tokens)
        self.assertIn('ExecStart=/usr/libexec/aurora/load-vendor-firmware extract', extract_unit)

        emergency_unit = (PACKAGE / 'aurora-emergency-input.service').read_text()
        self.assertIn('Before=emergency.service', emergency_unit)
        self.assertIn('ExecStart=/usr/libexec/aurora/load-vendor-firmware input', emergency_unit)

        pkgbuild = (PACKAGE / 'PKGBUILD').read_text()
        self.assertIn('aurora-vendor-firmware-extract.service', pkgbuild)
        self.assertIn('sysinit.target.wants/aurora-vendor-firmware-extract.service', pkgbuild)
        self.assertIn('aurora-emergency-input.service', pkgbuild)
        self.assertIn('emergency.target.wants/aurora-emergency-input.service', pkgbuild)
        self.assertIn('Target = usr/lib/systemd/system/aurora-emergency-input.service',
                      (PACKAGE / 'aurora-firmware.hook').read_text().splitlines())

        # Extract mode only unpacks: the coldplug waits for it, so it probes nothing.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='extract', real_admission=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(calls, ['cpio'])
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

        # Emergency input mode loads ONLY xhci-pci + dockchannel-hid without touching ESP or udev.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='input', esp_present=False,
                                               real_admission=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(calls, ['modprobe xhci-pci', 'modprobe dockchannel-hid'])
            self.assertFalse((root / 'search-path').exists())

        # When /dev/disk/by-partuuid/<uuid> is not yet populated before udev trigger,
        # extract resolves the ESP via /sys/class/block/*/uevent without calling udevadm.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='extract',
                                               esp_present=False, sysfs_esp='nvme0n1p1')
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(calls, ['cpio'])
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

        # If sysfs uevent has no match, extract falls back to blkid -t PARTUUID=...
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='extract',
                                               esp_present=False, blkid_partuuid_dev='nvme0n1p2')
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(calls, ['cpio'])
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

        # If neither by-partuuid, sysfs, nor blkid has the ESP, extract defers
        # firmware without calling udevadm wait.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='extract', esp_present=False)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(calls, [])
            self.assertIn(b'deferring vendor firmware extraction', res.stderr)
            self.assertFalse((root / 'search-path').exists())

    def test_atomic_extraction_stages_in_temp_dir_and_cleans_stale_dirs(self):
        # 1. Stale vendorfw.tmp.* from a prior killed run is cleaned up on start,
        #    cpio runs inside a sibling temp dir (never touching destination/vendorfw
        #    until mv), and an archive without .vendorfw.manifest gets one written
        #    only after cpio succeeds.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stale = root / 'destination/vendorfw.tmp.99999'
            stale.mkdir(parents=True)
            (stale / 'leftover').write_text('stale')
            cpio_body = (
                'echo "cwd=$(basename "$PWD")" >> "$AURORA_TEST_CALLS"\n'
                'if [ -e "../vendorfw" ]; then echo "LEAKED_DEST" >> "$AURORA_TEST_CALLS"; exit 9; fi\n'
                'mkdir -p vendorfw\n'
                'printf "fwdata" > vendorfw/test.bin\n'
            )
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='extract', cpio_body=cpio_body)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(stale.exists(), 'stale temp dir must be removed on start')
            self.assertEqual(list((root / 'destination').glob('vendorfw.tmp.*')), [])
            self.assertTrue(any(c.startswith('cwd=vendorfw.tmp.') for c in calls), calls)
            self.assertNotIn('LEAKED_DEST', calls)
            self.assertEqual((root / 'destination/vendorfw/test.bin').read_text(), 'fwdata')
            self.assertTrue((root / 'destination/vendorfw/.vendorfw.manifest').stat().st_size > 0)
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

        # 2. Failed/interrupted cpio never exposes destination/vendorfw or a manifest.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cpio_body = (
                'mkdir -p vendorfw\n'
                'printf "partial-manifest" > vendorfw/.vendorfw.manifest\n'
                'exit 2\n'
            )
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='extract', cpio_body=cpio_body)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse((root / 'destination/vendorfw').exists())
            self.assertEqual(list((root / 'destination').glob('vendorfw.tmp.*')), [])
            self.assertFalse((root / 'search-path').exists())
            self.assertEqual(calls, [])

        # 3. A dangling symlink at vendorfw/.vendorfw.manifest inside an archive
        #    is refused without creating or overwriting the symlink target.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            escape_target = root / 'escaped-manifest-target'
            cpio_body = (
                'mkdir -p vendorfw\n'
                f'ln -s "{escape_target}" vendorfw/.vendorfw.manifest\n'
            )
            res, calls = self.initrd_defer_run(root, 'root=UUID=x', mode='extract', cpio_body=cpio_body)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(b'vendor firmware handoff failed', res.stderr)
            self.assertFalse(escape_target.exists(), 'symlink target must never be written')
            self.assertFalse((root / 'destination/vendorfw').exists())
            self.assertFalse((root / 'search-path').exists())


if __name__ == '__main__':
    unittest.main()
