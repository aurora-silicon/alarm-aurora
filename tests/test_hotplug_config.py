"""Verify the hotplug peripheral config gate and Arch firmware/userspace lists."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class HotplugPeripheralTests(unittest.TestCase):
    def test_gate_enforces_required_modules_and_keeps_xe_off(self):
        manifest = SCRIPTS / "hotplug.config"
        gate = SCRIPTS / "check-hotplug-config.py"
        self.assertTrue(manifest.is_file())
        self.assertTrue(gate.is_file())
        with tempfile.TemporaryDirectory() as td:
            bad_cfg = Path(td) / ".config"
            bad_cfg.write_text("# Linux/arm64 7.4.0 Kernel Configuration\n# CONFIG_MT7925U is not set\nCONFIG_DRM_XE=m\n")
            res = subprocess.run([sys.executable, str(gate), str(manifest), str(bad_cfg)],
                                 capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("CONFIG_MT7925U", res.stderr)
            self.assertIn("CONFIG_DRM_XE", res.stderr)

    def test_arch_images_include_hotplug_firmware_and_userspace(self):
        build_image = (ROOT / "scripts/build-image").read_text()
        self.assertNotIn("ntfs-3g", build_image)
        for pkg in ("linux-firmware-marvell", "linux-firmware-qlogic", "usb_modeswitch",
                    "modemmanager", "exfatprogs", "ntfsprogs", "f2fs-tools", "xfsprogs",
                    "udftools", "pcsclite", "ccid", "libwacom", "cups", "ipp-usb",
                    "sane", "sane-airscan"):
            with self.subTest(pkg=pkg):
                self.assertIn(pkg, build_image)
        for unit in ("ModemManager.service", "pcscd.socket", "cups.socket"):
            with self.subTest(unit=unit):
                self.assertIn(unit, build_image)


if __name__ == "__main__":
    unittest.main()
