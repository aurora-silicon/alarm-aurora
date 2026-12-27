"""Unit tests for aurora-initrd-check (kernel/initrd module match check)."""

from __future__ import annotations

import gzip
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "packages/aurora-boot/aurora-initrd-check"


def _make_cpio_newc(entries: list[tuple[str, bytes]], modes: dict[str, int] | None = None) -> bytes:
    out = bytearray()
    ino = 1
    for name, data in entries:
        nb = name.encode("utf-8") + b"\x00"
        hdr = (
            b"070701"
            + f"{ino:08x}".encode()
            + f"{(modes or {}).get(name, 0o100644):08x}".encode()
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


def aurora_archive(kver: str) -> bytes:
    helper = "usr/lib/aurora/aurora-initrd-root"
    link = "usr/lib/systemd/system/initrd.target.wants/aurora-initrd-root.service"
    return _make_cpio_newc([
        ("etc/aurora/image-layout", b"layout"),
        (helper, b"helper"),
        ("usr/lib/aurora/vendor/omarchy-mac-encrypt", b"library"),
        ("usr/lib/systemd/system/aurora-initrd-root.service", b"unit"),
        ("usr/lib/systemd/system/sysroot.mount.d/aurora-root.conf", b"mount"),
        ("usr/lib/systemd/system/dev-mapper-root.device.d/aurora-root.conf", b"mapper"),
        (link, b"../aurora-initrd-root.service"),
        (f"usr/lib/modules/{kver}/kernel/nvme-apple.ko", b"nvme"),
    ], {helper: 0o100755, link: 0o120777})


def _make_uki(sections: dict[str, bytes]) -> bytes:
    start = 0x40 + 24 + 40 * len(sections)
    table, body = b"", b""
    for name, data in sections.items():
        raw = data + b"\0" * (-len(data) % 512)
        table += struct.pack("<8s4I16x", name.encode(), len(data), 0, len(raw), start + len(body))
        body += raw
    return b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x40) + struct.pack("<4s2xH12xH2x", b"PE", len(sections), 0) + table + body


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

    def _signed_env(self):
        """A fake modinfo that returns a sig_key."""
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        modinfo = fake_bin / "modinfo"
        modinfo.write_text(
            "#!/bin/sh\n"
            "if [ \"$2\" = sig_key ]; then echo '11:22:33:44:55:66:77:88:99:00:11:22:33:44:55:66:77:88:99:00'; fi\n"
            "if [ \"$2\" = vermagic ]; then echo '7.3.0-11-aurora SMP preempt mod_unload aarch64'; fi\n"
        )
        modinfo.chmod(0o755)
        return {"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}

    def test_sig_key_mismatch_against_vmlinuz_fails(self):
        self._write_initrd(self.nvme_good, self.kbd_good)
        res = self._run(env_override=self._signed_env())  # the key is absent from vmlinuz
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("sig_key", res.stderr)

    def test_uki_sig_key_is_looked_for_in_its_kernel_only(self):
        env = self._signed_env()
        key = bytes.fromhex("11223344556677889900" * 2)
        self._write_initrd(self.nvme_good, self.kbd_good)
        initrd = self.initrd.read_bytes()
        self.vmlinuz = self.initrd
        for kernel, message in (({".linux": b"KERNEL" + key}, ""), ({".linux": b"KERNEL"}, "sig_key"), ({}, "no .linux section")):
            with self.subTest(message):
                self.initrd.write_bytes(_make_uki({".uname": self.kver.encode(), ".osrel": key, **kernel, ".initrd": initrd}))
                res = self._run(env_override=env)
                self.assertEqual(res.returncode, 1 if message else 0, res.stderr)
                self.assertIn(message, res.stderr)

    def _write_uki(self, release, nvme):
        self._write_initrd(nvme, self.kbd_good)
        self.vmlinuz = self.initrd
        self.initrd.write_bytes(_make_uki({".uname": release.encode(), ".linux": b"KERNEL", ".initrd": self.initrd.read_bytes()}))

    def test_uki_with_matching_modules_passes(self):
        self._write_uki(self.kver, self.nvme_good)
        res = self._run()
        self.assertEqual((res.returncode, res.stderr), (0, ""))

    def test_uki_with_stale_or_missing_module_fails(self):
        for nvme, message in ((self.nvme_old, "nvme-apple in"), (None, "missing nvme-apple")):
            with self.subTest(message):
                self._write_uki(self.kver, nvme)
                res = self._run()
                self.assertEqual(res.returncode, 1, res.stderr)
                self.assertIn(message, res.stderr)

    def test_cut_off_uki_fails(self):
        for release in (self.kver, "7.3.0-10-aurora"):
            self._write_uki(release, self.nvme_good)
            whole = self.initrd.read_bytes()
            # In the header, before .uname, inside it, before .initrd, inside it.
            for size in (0x46, 0x70, 0xD0, 0xD0 + 8, 0xD0 + 512, len(whole) - 1):
                with self.subTest(release=release, size=size):
                    self.initrd.write_bytes(whole[:size])
                    res = self._run()
                    self.assertEqual(res.returncode, 1, res.stderr)
                    self.assertIn("cut off", res.stderr)

    def test_uki_of_the_replaced_kernel_is_named_and_not_rebuilt(self):
        self._write_uki("7.3.0-10-aurora", self.nvme_old)
        res = self._run("--rebuild", "false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("still holds 7.3.0-10-aurora, not 7.3.0-11-aurora", res.stderr)


class CheckAllTests(unittest.TestCase):
    """Which kernels aurora-initrd-check-all hands to the checker."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        for path in ("boot/vmlinuz-linux-aurora", "boot/initramfs-linux-aurora.img",
                     "etc/mkinitcpio.d/linux-aurora.preset"):
            self._write(path, "x")
        self.checker = self._script("checker", f'echo "$1" >>"{self.root}/checked"')

    def _write(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def _script(self, path, body):
        p = self._write(path, f"#!/bin/sh\n{body}\n")
        p.chmod(0o755)
        return p

    def _checked(self, releases, owned, status=0):
        for release in releases:
            self._write(f"usr/lib/modules/{release}/pkgbase", "linux-aurora\n")
        cases = "".join(f"*/{r}/pkgbase) exit 0 ;; " for r in owned)
        self._script("bin/pacman", f'case $2 in {cases}*) exit 1 ;; esac')
        env = {**os.environ, "PATH": f"{self.root}/bin:{os.environ['PATH']}",
               "AURORA_INITRD_CHECK": str(self.checker), "AURORA_INITRD_CHECK_ROOT": str(self.root)}
        res = subprocess.run(["bash", str(SCRIPT.with_name("aurora-initrd-check-all"))],
                             capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, status, res.stderr)
        log = self.root / "checked"
        return log.read_text().split() if log.exists() else []

    def test_replaced_kernel_put_back_by_kernel_modules_hook_is_skipped(self):
        new, old = "7.3.0-1-100-ARCH", "7.3.0-1-97-ARCH"
        self.assertEqual(self._checked([new, old], owned=[new]), [new])

    def test_installed_kernel_is_checked(self):
        self.assertEqual(self._checked(["7.3.0-1-100-ARCH"], owned=["7.3.0-1-100-ARCH"]), ["7.3.0-1-100-ARCH"])

    def test_every_kernel_is_checked_when_pacman_names_no_owner(self):
        releases = ["7.3.0-1-100-ARCH", "7.3.0-1-97-ARCH"]
        self.assertEqual(self._checked(releases, owned=[]), releases)

    def _omarchy(self, checker):
        self._write("var/lib/omarchy/limine.enabled", "")
        self._write("boot/efi/EFI/Linux/omarchy_linux-aurora.efi", "x")
        self._script("bin/limine-update", "")
        self.checker = self._script("checker", f'echo "${{2##*/}}" >>"{self.root}/checked"; {checker}')

    def test_omarchy_start_file_is_checked_too(self):
        self._omarchy("exit 0")
        self.assertEqual(self._checked(["7.3.0-1-100-ARCH"], owned=["7.3.0-1-100-ARCH"]),
                         ["vmlinuz-linux-aurora", "omarchy_linux-aurora.efi"])

    def test_a_failure_does_not_hide_the_next_check(self):
        self._omarchy("exit 1")
        self.assertEqual(self._checked(["7.3.0-1-100-ARCH"], owned=["7.3.0-1-100-ARCH"], status=1),
                         ["vmlinuz-linux-aurora", "omarchy_linux-aurora.efi"])


if __name__ == "__main__":
    unittest.main()
