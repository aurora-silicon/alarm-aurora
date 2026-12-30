"""Unit tests for aurora-initrd-check (kernel/initrd module match check)."""

from __future__ import annotations

import gzip
import os
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "packages/aurora-boot/aurora-initrd-check"


def _make_uki(sections: list[tuple[bytes, bytes]]) -> bytes:
    """Build a minimal PE/COFF image carrying the named sections."""
    pe_off = 0x40
    hdr_end = pe_off + 24 + 40 * len(sections)
    out = bytearray(hdr_end)
    out[0:2] = b"MZ"
    struct.pack_into("<I", out, 0x3C, pe_off)
    out[pe_off : pe_off + 4] = b"PE\0\0"
    struct.pack_into("<H12xH", out, pe_off + 6, len(sections), 0)
    for i, (name, payload) in enumerate(sections):
        start = len(out)
        out.extend(payload)
        struct.pack_into(
            "<8s4I",
            out,
            pe_off + 24 + 40 * i,
            name.ljust(8, b"\0")[:8],
            len(payload),
            0,
            len(payload),
            start,
        )
    return bytes(out)


def _make_cpio_newc(entries: list[tuple[str, bytes]]) -> bytes:
    out = bytearray()
    ino = 1
    for name, data in entries:
        nb = name.encode("utf-8") + b"\x00"
        hdr = (
            b"070701"
            + f"{ino:08x}".encode()
            + f"{0o100644:08x}".encode()
            + b"00000000" * 2
            + f"{1:08x}".encode()
            + b"00000000"
            + f"{len(data):08x}".encode()
            + b"00000000" * 4
            + f"{len(nb):08x}".encode()
            + b"00000000"
        )
        ino += 1
        out.extend(hdr)
        out.extend(nb)
        while len(out) % 4:
            out.append(0)
        out.extend(data)
        while len(out) % 4:
            out.append(0)
    trailer = b"TRAILER!!!\x00"
    hdr = (
        b"070701"
        + b"00000000" * 11
        + f"{len(trailer):08x}".encode()
        + b"00000000"
    )
    out.extend(hdr)
    out.extend(trailer)
    while len(out) % 4:
        out.append(0)
    return bytes(out)


class AuroraInitrdCheckTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.kver = "7.3.0-11-aurora"
        self.mods = self.base / "modules" / self.kver / "kernel/drivers"
        self.mods.mkdir(parents=True)
        self.nvme_good = b"FAKE_NVME_KO_BUILD_41"
        self.kbd_good = b"FAKE_KBD_KO_BUILD_41"
        self.nvme_old = b"FAKE_NVME_KO_BUILD_35"
        (self.mods / "nvme-apple.ko").write_bytes(self.nvme_good)
        (self.mods / "dockchannel-hid.ko").write_bytes(self.kbd_good)
        self.vmlinuz = self.base / "vmlinuz"
        self.vmlinuz.write_bytes(b"FAKE_VMLINUZ_PREFIX" + bytes.fromhex("aabbccddeeff00112233445566778899aabbccdd") + b"END")
        self.initrd = self.base / "initrd.img"

    def tearDown(self):
        self.td.cleanup()

    def _write_initrd(self, nvme: bytes | None, kbd: bytes | None):
        entries = []
        if nvme is not None:
            entries.append((f"usr/lib/modules/{self.kver}/kernel/drivers/nvme-apple.ko", nvme))
        if kbd is not None:
            entries.append((f"usr/lib/modules/{self.kver}/kernel/drivers/dockchannel-hid.ko", kbd))
        self.initrd.write_bytes(gzip.compress(_make_cpio_newc(entries)))

    def _run(self, *extra: str, env_override: dict[str, str] | None = None):
        env = os.environ.copy()
        if env_override:
            env.update(env_override)
        return subprocess.run(
            [sys.executable, str(SCRIPT), self.kver, str(self.vmlinuz), str(self.initrd),
             "--modules-dir", str(self.base / "modules" / self.kver), *extra],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_matching_modules_pass(self):
        self._write_initrd(self.nvme_good, self.kbd_good)
        res = self._run()
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_stale_module_detected_and_rebuilt_once(self):
        self._write_initrd(self.nvme_old, self.kbd_good)
        # Rebuild helper fixes the initrd to match on-disk modules.
        rebuilder = self.base / "rebuild.py"
        good_blob = gzip.compress(_make_cpio_newc([
            (f"usr/lib/modules/{self.kver}/kernel/drivers/nvme-apple.ko", self.nvme_good),
            (f"usr/lib/modules/{self.kver}/kernel/drivers/dockchannel-hid.ko", self.kbd_good),
        ]))
        good_path = self.base / "good.img"
        good_path.write_bytes(good_blob)
        rebuilder.write_text(
            f"#!/usr/bin/env python3\nimport shutil\nshutil.copyfile({str(good_path)!r}, {str(self.initrd)!r})\n"
        )
        rebuilder.chmod(0o755)
        res = self._run("--rebuild", sys.executable, str(rebuilder))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("does not match", res.stderr)
        self.assertIn("rebuilt", res.stderr)

    def test_missing_keyboard_module_fails(self):
        self._write_initrd(self.nvme_good, None)
        res = self._run()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("missing dockchannel-hid", res.stderr)

    def test_sig_key_mismatch_against_vmlinuz_fails(self):
        self._write_initrd(self.nvme_good, self.kbd_good)
        # Provide a fake modinfo that returns a sig_key absent from vmlinuz.
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        modinfo = fake_bin / "modinfo"
        modinfo.write_text(
            "#!/bin/sh\n"
            "if [ \"$2\" = sig_key ]; then echo '11:22:33:44:55:66:77:88:99:00:11:22:33:44:55:66:77:88:99:00'; fi\n"
            "if [ \"$2\" = vermagic ]; then echo '7.3.0-11-aurora SMP preempt mod_unload aarch64'; fi\n"
        )
        modinfo.chmod(0o755)
        res = self._run(env_override={"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("sig_key", res.stderr)

    def _write_uki(self, path: Path, nvme: bytes | None, kbd: bytes | None,
                   *, uname: str | None = None, linux_blob: bytes | None = None):
        entries = []
        if nvme is not None:
            entries.append((f"usr/lib/modules/{self.kver}/kernel/drivers/nvme-apple.ko", nvme))
        if kbd is not None:
            entries.append((f"usr/lib/modules/{self.kver}/kernel/drivers/dockchannel-hid.ko", kbd))
        sections = [
            (b".linux", linux_blob if linux_blob is not None else self.vmlinuz.read_bytes()),
            (b".initrd", gzip.compress(_make_cpio_newc(entries))),
            (b".uname", ((uname if uname is not None else self.kver) + "\n").encode("utf-8")),
        ]
        path.write_bytes(_make_uki(sections))

    def _run_uki(self, uki: Path, *extra: str, env_override: dict[str, str] | None = None):
        env = os.environ.copy()
        if env_override:
            env.update(env_override)
        return subprocess.run(
            [sys.executable, str(SCRIPT), self.kver, str(uki), str(uki),
             "--modules-dir", str(self.base / "modules" / self.kver), *extra],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_uki_matching_modules_pass(self):
        uki = self.base / "omarchy_linux-aurora.efi"
        self._write_uki(uki, self.nvme_good, self.kbd_good)
        res = self._run_uki(uki)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_uki_stale_module_rebuilt_once(self):
        uki = self.base / "omarchy_linux-aurora.efi"
        good_uki = self.base / "good.efi"
        self._write_uki(uki, self.nvme_old, self.kbd_good)
        self._write_uki(good_uki, self.nvme_good, self.kbd_good)
        rebuilder = self.base / "rebuild-uki.py"
        rebuilder.write_text(
            f"#!/usr/bin/env python3\nimport shutil\nshutil.copyfile({str(good_uki)!r}, {str(uki)!r})\n"
        )
        rebuilder.chmod(0o755)
        res = self._run_uki(uki, "--rebuild", sys.executable, str(rebuilder))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("does not match", res.stderr)
        self.assertIn("rebuilt", res.stderr)

    def test_uki_sig_key_checked_only_in_linux_section(self):
        # Put the module's sig_key inside .initrd but NOT in .linux: checking
        # the whole PE file would miss the mismatch; checking .linux catches it.
        sig_bytes = bytes.fromhex("1122334455667788990011223344556677889900")
        nvme_with_sig = self.nvme_good + sig_bytes
        (self.mods / "nvme-apple.ko").write_bytes(nvme_with_sig)
        uki = self.base / "omarchy_linux-aurora.efi"
        self._write_uki(uki, nvme_with_sig, self.kbd_good, linux_blob=b"KERNEL_WITHOUT_SIG")
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        modinfo = fake_bin / "modinfo"
        modinfo.write_text(
            "#!/bin/sh\n"
            "if [ \"$2\" = sig_key ]; then echo '11:22:33:44:55:66:77:88:99:00:11:22:33:44:55:66:77:88:99:00'; fi\n"
            "if [ \"$2\" = vermagic ]; then echo '7.3.0-11-aurora SMP preempt mod_unload aarch64'; fi\n"
        )
        modinfo.chmod(0o755)
        res = self._run_uki(uki, env_override={"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("sig_key", res.stderr)

    def test_uki_truncated_fails(self):
        uki = self.base / "truncated.efi"
        self._write_uki(uki, self.nvme_good, self.kbd_good)
        uki.write_bytes(uki.read_bytes()[:-10])
        res = self._run_uki(uki)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("cut off", res.stderr)

    def test_uki_holding_previous_release_does_not_rebuild(self):
        uki = self.base / "omarchy_linux-aurora.efi"
        self._write_uki(uki, self.nvme_old, self.kbd_good, uname="7.3.0-10-aurora")
        calls = self.base / "rebuild-calls"
        rebuilder = self.base / "should-not-run.sh"
        rebuilder.write_text(f"#!/bin/sh\necho ran >> {shlex.quote(str(calls))}\n")
        rebuilder.chmod(0o755)
        res = self._run_uki(uki, "--rebuild", str(rebuilder))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("still holds 7.3.0-10-aurora", res.stderr)
        self.assertFalse(calls.exists())


class CheckAllTests(unittest.TestCase):
    """Which kernels and boot images aurora-initrd-check-all hands to the checker."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        for path in ("boot/vmlinuz-linux-aurora", "boot/initramfs-linux-aurora.img",
                     "etc/mkinitcpio.d/linux-aurora.preset"):
            self._write(path, "x")
        self.checker = self._script(
            "checker",
            'printf "%s\\n" "$*" >>"' + str(self.root) + '/calls"\n'
            'echo "$1" >>"' + str(self.root) + '/checked"',
        )

    def _write(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def _script(self, path, body):
        p = self._write(path, f"#!/bin/sh\n{body}\n")
        p.chmod(0o755)
        return p

    def _run_all(self, releases, owned, *, checker: Path | None = None,
                 with_limine_update: bool = False, extra_path: str | None = None):
        for release in releases:
            self._write(f"usr/lib/modules/{release}/pkgbase", "linux-aurora\n")
        cases = "".join(f"*/{r}/pkgbase) exit 0 ;; " for r in owned)
        self._script("bin/pacman", f'case $2 in {cases}*) exit 1 ;; esac')
        if with_limine_update:
            self._script("bin/limine-update", 'echo limine-update >>"' + str(self.root) + '/rebuilds"')
        base_path = extra_path if extra_path is not None else os.environ["PATH"]
        env = {
            **os.environ,
            "PATH": f"{self.root}/bin:{base_path}",
            "AURORA_INITRD_CHECK": str(checker or self.checker),
            "AURORA_INITRD_CHECK_ROOT": str(self.root),
        }
        return subprocess.run(
            ["bash", str(SCRIPT.with_name("aurora-initrd-check-all"))],
            capture_output=True, text=True, env=env,
        )

    def _checked(self, releases, owned):
        res = self._run_all(releases, owned)
        self.assertEqual(res.returncode, 0, res.stderr)
        log = self.root / "checked"
        return log.read_text().split() if log.exists() else []

    def _calls(self) -> list[str]:
        log = self.root / "calls"
        return log.read_text().splitlines() if log.exists() else []

    def test_replaced_kernel_put_back_by_kernel_modules_hook_is_skipped(self):
        new, old = "7.3.0-1-100-ARCH", "7.3.0-1-97-ARCH"
        self.assertEqual(self._checked([new, old], owned=[new]), [new])

    def test_installed_kernel_is_checked(self):
        self.assertEqual(self._checked(["7.3.0-1-100-ARCH"], owned=["7.3.0-1-100-ARCH"]), ["7.3.0-1-100-ARCH"])

    def test_every_kernel_is_checked_when_pacman_names_no_owner(self):
        releases = ["7.3.0-1-100-ARCH", "7.3.0-1-97-ARCH"]
        self.assertEqual(self._checked(releases, owned=[]), releases)

    def test_grub_system_checks_boot_initrd_with_mkinitcpio_rebuild(self):
        kver = "7.3.0-1-100-ARCH"
        res = self._run_all([kver], owned=[kver])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            self._calls(),
            [
                f"{kver} {self.root}/boot/vmlinuz-linux-aurora "
                f"{self.root}/boot/initramfs-linux-aurora.img "
                f"--modules-dir {self.root}/usr/lib/modules/{kver} "
                f"--rebuild mkinitcpio -p linux-aurora"
            ],
        )

    def test_limine_active_with_stale_boot_checks_esp_uki_not_boot(self):
        kver = "7.3.0-1-100-ARCH"
        self._write("var/lib/omarchy/limine.enabled", "")
        self._write(
            "etc/default/limine",
            'ESP_PATH="/boot/efi"\nENABLE_UKI=yes\nCUSTOM_UKI_NAME="omarchy"\n',
        )
        uki = self._write("boot/efi/EFI/Linux/omarchy_linux-aurora.efi", "uki")
        res = self._run_all([kver], owned=[kver], with_limine_update=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            self._calls(),
            [
                f"{kver} {uki} {uki} "
                f"--modules-dir {self.root}/usr/lib/modules/{kver} "
                f"--rebuild limine-update"
            ],
        )
        self.assertNotIn("initramfs-linux-aurora.img", "\n".join(self._calls()))
        self.assertNotIn("mkinitcpio", "\n".join(self._calls()))

    def test_limine_active_end_to_end_ignores_stale_boot_and_verifies_uki(self):
        kver = "7.3.0-11-aurora"
        mods = self.root / "usr/lib/modules" / kver / "kernel/drivers"
        mods.mkdir(parents=True)
        nvme_good = b"FAKE_NVME_NEW"
        kbd_good = b"FAKE_KBD_NEW"
        nvme_old = b"FAKE_NVME_STALE"
        (mods / "nvme-apple.ko").write_bytes(nvme_good)
        (mods / "dockchannel-hid.ko").write_bytes(kbd_good)

        # Leftover stale /boot initramfs (old module) + preset must be ignored.
        stale_cpio = gzip.compress(_make_cpio_newc([
            (f"usr/lib/modules/{kver}/kernel/drivers/nvme-apple.ko", nvme_old),
            (f"usr/lib/modules/{kver}/kernel/drivers/dockchannel-hid.ko", kbd_good),
        ]))
        (self.root / "boot/initramfs-linux-aurora.img").write_bytes(stale_cpio)
        (self.root / "boot/vmlinuz-linux-aurora").write_bytes(b"FAKE_VMLINUZ")

        self._write("var/lib/omarchy/limine.enabled", "")
        self._write(
            "etc/default/limine",
            "ESP_PATH=/boot/efi\nENABLE_UKI=yes\nCUSTOM_UKI_NAME=omarchy\n",
        )
        good_cpio = gzip.compress(_make_cpio_newc([
            (f"usr/lib/modules/{kver}/kernel/drivers/nvme-apple.ko", nvme_good),
            (f"usr/lib/modules/{kver}/kernel/drivers/dockchannel-hid.ko", kbd_good),
        ]))
        good_uki_bytes = _make_uki([
            (b".linux", b"FAKE_VMLINUZ"),
            (b".initrd", good_cpio),
            (b".uname", f"{kver}\n".encode()),
        ])
        uki = self.root / "boot/efi/EFI/Linux/omarchy_linux-aurora.efi"
        uki.parent.mkdir(parents=True, exist_ok=True)
        uki.write_bytes(good_uki_bytes)

        self._script("bin/mkinitcpio", f'echo mkinitcpio "$@" >>"{self.root}/mkinitcpio-calls"')
        repaired_src = self.root / "repaired.efi"
        repaired_src.write_bytes(good_uki_bytes)
        self._script(
            "bin/limine-update",
            f'echo limine-update >>"{self.root}/limine-calls"\n'
            f'cp "{repaired_src}" "{uki}"',
        )

        # 1) Good UKI + stale /boot: must pass with zero mkinitcpio and zero limine-update calls.
        res = self._run_all([kver], owned=[kver], checker=SCRIPT)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse((self.root / "mkinitcpio-calls").exists())
        self.assertFalse((self.root / "limine-calls").exists())

        # 2) Stale UKI (same .uname, old module) + stale /boot: must invoke limine-update once, never mkinitcpio.
        uki.write_bytes(_make_uki([
            (b".linux", b"FAKE_VMLINUZ"),
            (b".initrd", stale_cpio),
            (b".uname", f"{kver}\n".encode()),
        ]))
        res = self._run_all([kver], owned=[kver], checker=SCRIPT)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("rebuilt", res.stderr)
        self.assertFalse((self.root / "mkinitcpio-calls").exists())
        self.assertEqual((self.root / "limine-calls").read_text(), "limine-update\n")

    def test_limine_active_honors_custom_esp_path_uki_name_and_machine_id(self):
        kver = "7.3.0-1-100-ARCH"
        self._write("var/lib/omarchy/limine.enabled", "")
        self._write(
            "etc/default/limine",
            'ESP_PATH="/efi" # mounted ESP\nCUSTOM_UKI_NAME="custom1"\n',
        )
        uki = self._write("efi/EFI/Linux/custom1_linux-aurora.efi", "uki")
        res = self._run_all([kver], owned=[kver], with_limine_update=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            self._calls(),
            [
                f"{kver} {uki} {uki} "
                f"--modules-dir {self.root}/usr/lib/modules/{kver} "
                f"--rebuild limine-update"
            ],
        )

        # Without CUSTOM_UKI_NAME, falls back to /etc/machine-id.
        (self.root / "calls").unlink()
        uki.unlink()
        mid = "0123456789abcdef0123456789abcdef"
        self._write("etc/machine-id", f"{mid}\n")
        self._write("etc/default/limine", "ESP_PATH=/efi\n")
        uki_mid = self._write(f"efi/EFI/Linux/{mid}_linux-aurora.efi", "uki")
        res = self._run_all([kver], owned=[kver], with_limine_update=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            self._calls(),
            [
                f"{kver} {uki_mid} {uki_mid} "
                f"--modules-dir {self.root}/usr/lib/modules/{kver} "
                f"--rebuild limine-update"
            ],
        )

    def test_limine_active_non_uki_split_fallback(self):
        kver = "7.3.0-1-100-ARCH"
        mid = "0123456789abcdef0123456789abcdef"
        self._write("var/lib/omarchy/limine.enabled", "")
        self._write("etc/default/limine", "ESP_PATH=/boot/efi\nENABLE_UKI=no\n")
        # Even if a UKI happens to exist, ENABLE_UKI=no checks the split files and ignores /boot/*.img.
        self._write("boot/efi/EFI/Linux/omarchy_linux-aurora.efi", "unused-uki")
        vm = self._write(f"boot/efi/{mid}/linux-aurora/vmlinuz-linux-aurora", "v")
        rd = self._write(f"boot/efi/{mid}/linux-aurora/initramfs-linux-aurora", "i")
        self._write(f"boot/efi/{mid}/linux-aurora/initramfs-linux-aurora-fallback", "f")
        res = self._run_all([kver], owned=[kver], with_limine_update=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            self._calls(),
            [
                f"{kver} {vm} {rd} "
                f"--modules-dir {self.root}/usr/lib/modules/{kver} "
                f"--rebuild limine-update"
            ],
        )

    def test_limine_active_without_limine_update_still_checks_uki_readonly(self):
        kver = "7.3.0-1-100-ARCH"
        self._write("var/lib/omarchy/limine.enabled", "")
        self._write("etc/default/limine", "ESP_PATH=/boot/efi\nCUSTOM_UKI_NAME=omarchy\n")
        uki = self._write("boot/efi/EFI/Linux/omarchy_linux-aurora.efi", "uki")
        # Build a clean PATH that definitely lacks limine-update.
        clean_bin = self.root / "clean-bin"
        clean_bin.mkdir()
        for tool in ("sed", "tail", "find", "sort", "head", "bash"):
            for d in ("/usr/bin", "/bin"):
                p = Path(d) / tool
                if p.exists():
                    (clean_bin / tool).symlink_to(p)
                    break
        res = self._run_all([kver], owned=[kver], with_limine_update=False, extra_path=str(clean_bin))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            self._calls(),
            [f"{kver} {uki} {uki} --modules-dir {self.root}/usr/lib/modules/{kver}"],
        )

    def test_half_activated_limine_keeps_checking_boot_initrd(self):
        kver = "7.3.0-1-100-ARCH"
        self._write("boot/efi/EFI/Linux/omarchy_linux-aurora.efi", "uki")
        expected = [
            f"{kver} {self.root}/boot/vmlinuz-linux-aurora "
            f"{self.root}/boot/initramfs-linux-aurora.img "
            f"--modules-dir {self.root}/usr/lib/modules/{kver} "
            f"--rebuild mkinitcpio -p linux-aurora"
        ]

        # Only limine.enabled (missing /etc/default/limine) -> still GRUB.
        marker = self._write("var/lib/omarchy/limine.enabled", "")
        res = self._run_all([kver], owned=[kver], with_limine_update=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._calls(), expected)

        # Only /etc/default/limine (missing limine.enabled) -> still GRUB.
        marker.unlink()
        (self.root / "calls").unlink()
        self._write("etc/default/limine", "ESP_PATH=/boot/efi\nCUSTOM_UKI_NAME=omarchy\n")
        res = self._run_all([kver], owned=[kver], with_limine_update=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._calls(), expected)

    def test_checker_failure_sets_nonzero_exit(self):
        kver = "7.3.0-1-100-ARCH"
        failing = self._script("failing-checker", "exit 1")
        res = self._run_all([kver], owned=[kver], checker=failing)
        self.assertEqual(res.returncode, 1)


if __name__ == "__main__":
    unittest.main()
