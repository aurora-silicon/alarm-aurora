"""Refuse Arch package install scripts or pacman hooks that stop/restart a login manager.

Stopping a display manager during package upgrade terminates the active desktop
session and causes user@.service to kill the package manager mid-transaction
(aurora-silicon/linux#8092).
"""

from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]

PROTECTED_UNITS = (
    "plasmalogin.service",
    "sddm.service",
    "gdm.service",
    "gdm3.service",
    "lightdm.service",
    "display-manager.service",
    "greetd.service",
    "ly.service",
    "systemd-logind.service",
    "dbus.service",
    "dbus-broker.service",
    "user@.service",
)

PROTECTED_BASE = {u.removesuffix(".service") for u in PROTECTED_UNITS}

STOP_OR_RESTART = re.compile(
    r"systemctl\b[^#\n;|&]*?\b(stop|restart|try-restart|reload-or-restart)\b([^#\n;|&]*)"
)
UNIT_TOKEN = re.compile(r"['\"]?([A-Za-z0-9@._-]+)['\"]?")


def scan_script_text(text: str) -> list[str]:
    violations: list[str] = []
    in_remove = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if re.match(r"^(pre_remove|post_remove)\s*\(\)", line):
            in_remove = True
            continue
        if re.match(r"^[a-z_]+\s*\(\)", line):
            in_remove = False
            continue
        if in_remove:
            continue
        for match in STOP_OR_RESTART.finditer(line):
            rest = match.group(2)
            for tok in UNIT_TOKEN.findall(rest):
                if tok.startswith("-"):
                    continue
                if tok in PROTECTED_UNITS or tok in PROTECTED_BASE:
                    violations.append(f"line {lineno}: stops/restarts protected unit {tok!r}: {line}")
    return violations


class NoDisplayManagerStopTests(unittest.TestCase):
    def test_rejects_upgrade_dm_stop(self):
        bad = "post_upgrade() {\n  systemctl restart plasmalogin.service\n}\n"
        self.assertTrue(scan_script_text(bad))

    def test_allows_remove_only_dm_stop(self):
        ok = "pre_remove() {\n  systemctl stop plasmalogin.service\n}\n"
        self.assertEqual(scan_script_text(ok), [])

    def test_no_package_install_or_hook_stops_login_manager(self):
        all_hits: list[str] = []
        for pattern in ("*.install", "*.hook"):
            for path in sorted((ROOT / "packages").rglob(pattern)):
                for hit in scan_script_text(path.read_text(errors="replace")):
                    all_hits.append(f"{path.relative_to(ROOT)}:{hit}")
        self.assertEqual(all_hits, [], "\n".join(all_hits))


if __name__ == "__main__":
    unittest.main()
