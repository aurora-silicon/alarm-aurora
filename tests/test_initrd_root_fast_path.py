"""Fast-path finalized plaintext roots in aurora-initrd-root without weakening LUKS/firstboot."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages/aurora-firstboot'
PATCH = PKG / '0001-aurora-initrd-root-fast-path-plaintext.patch'

ROOT_UUID = '424a4a29-3396-479d-85d8-f61b6e2755b8'
BOOT_UUID = '19f9d8cf-0abc-4ff7-9281-8d09e54e3a15'
ROOT_PARTUUID = '7c8d9e0f-1234-4567-89ab-cdef01234567'
ESP_PARTUUID = '5a1e0001-0000-4000-8000-00000000e5b0'
ESP_UUID = '5A1E-0001'


def extract_added_section(patch_text: str, file_path: str) -> str:
    """Return the '+'-prefixed lines added to file_path in a unified diff."""
    out = []
    in_file = False
    for line in patch_text.splitlines():
        if line.startswith('+++ b/'):
            in_file = (line.split('\t', 1)[0] == f'+++ b/{file_path}')
            continue
        if line.startswith('diff --git ') or line.startswith('diff -ruN '):
            in_file = False
            continue
        if in_file and line.startswith('+') and not line.startswith('+++'):
            out.append(line[1:])
    return '\n'.join(out) + '\n'


class InitrdRootFastPathTests(unittest.TestCase):
    def test_patch_is_wired_and_digest_pinned_in_pkgbuild(self):
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        digest = hashlib.sha256(PATCH.read_bytes()).hexdigest()
        self.assertIn("'0001-aurora-initrd-root-fast-path-plaintext.patch'", pkgbuild)
        self.assertIn(digest, pkgbuild)
        self.assertIn('patch -d "aurora-platform-$_commit" -Np1 < "$srcdir/0001-aurora-initrd-root-fast-path-plaintext.patch"',
                      pkgbuild)

    def run_fast_path(self, root: Path, cmdline: str, *, stamp_text: str | None = None,
                      root_present: bool = True, fstype: str = 'btrfs',
                      reported_uuid: str = ROOT_UUID, live_partuuid: str = ROOT_PARTUUID,
                      is_luks: bool = False, root_target: str | None = None,
                      root_disk: str = 'nvme0n1', esp_prop_val: str | None = ESP_PARTUUID,
                      esp_present: bool = True, esp_disk: str = 'nvme0n1',
                      esp_uuid: str = ESP_UUID, shared_ids_fail: bool = False,
                      shared_ids_return_fail: bool = False):
        added = extract_added_section(PATCH.read_text(), 'libexec/aurora-initrd-root')
        # Keep the aurora_plaintext_fast_path function definition and the
        # aurora_root_main() fast-path `if ...; then ... fi` block so
        # aurora_refuse_shared_ids runs in the exact errexit context as boot.
        fn_start = added.index('aurora_plaintext_fast_path() {')
        fn_end = added.index('# END Aurora plaintext root fast path')
        fn_body = added[fn_start:fn_end]
        main_section = added[fn_end:]
        if_start = main_section.index('  if aurora_plaintext_fast_path; then')
        if_end = main_section.index('\n  fi\n', if_start) + len('\n  fi\n')
        fast_branch = main_section[if_start:if_end].replace('    return 0\n', '    echo FAST_PATH\n    exit 0\n')

        dev = root / 'dev'
        (dev / 'disk/by-uuid').mkdir(parents=True, exist_ok=True)
        (dev / 'disk/by-partuuid').mkdir(parents=True, exist_ok=True)
        root_node = dev / 'disk/by-uuid' / ROOT_UUID
        if root_present:
            if root_target is not None:
                root_node.symlink_to(root_target)
            else:
                root_node.write_text('')
        if esp_present and esp_prop_val:
            (dev / 'disk/by-partuuid' / esp_prop_val.lower()).write_text('')

        cmdline_file = root / 'cmdline'
        cmdline_file.write_text(cmdline + '\n')

        stamp_file = root / 'initrd-root-declined'
        if stamp_text is not None:
            stamp_file.write_text(stamp_text)

        esp_prop = root / 'esp-prop'
        if esp_prop_val is not None:
            esp_prop.write_bytes(esp_prop_val.encode() + b'\0')

        tools = root / 'bin'
        tools.mkdir(exist_ok=True)
        calls = root / 'calls'
        for name, body in (
            ('mount', 'echo "mount $*" >> "$TEST_CALLS"; exit 99'),
            ('udevadm', 'echo "udevadm $*" >> "$TEST_CALLS"; exit 0'),
            ('lsblk',
             'target="${@: -1}"\n'
             'case "$target" in\n'
             f'  *{ESP_PARTUUID}*) printf "%s\\n" "{esp_disk}" ;;\n'
             f'  *) printf "%s\\n" "{root_disk}" ;;\n'
             'esac\n'),
            ('blkid',
             'target="${@: -1}"\n'
             'case "$*" in\n'
             f'  *"-s TYPE"*) printf "%s\\n" "{fstype}" ;;\n'
             '  *"-s UUID"*)\n'
             '    case "$target" in\n'
             f'      *{ESP_PARTUUID}*) printf "%s\\n" "{esp_uuid}" ;;\n'
             f'      *) printf "%s\\n" "{reported_uuid}" ;;\n'
             '    esac ;;\n'
             'esac\n'),
        ):
            (tools / name).write_text(f'#!/bin/bash\n{body}\n')
            (tools / name).chmod(0o755)

        if shared_ids_return_fail:
            shared_ids_action = '  echo "SHARED_IDS_REFUSED" >&2; return 1\n'
        elif shared_ids_fail:
            shared_ids_action = '  echo "SHARED_IDS_REFUSED" >&2; exit 1\n'
        else:
            shared_ids_action = '  return 0\n'
        shared_ids_fn = (
            'aurora_refuse_shared_ids() {\n'
            '  echo "refuse_shared_ids:$1:${2:-}" >> "$TEST_CALLS"\n'
            + shared_ids_action +
            '}\n'
        )
        harness = (
            'set -euo pipefail\n'
            f'AURORA_ROOT_UUID="{ROOT_UUID}"\n'
            f'BOOT_UUID="{BOOT_UUID}"\n'
            'omarchy_mac_encrypt_say() { printf "aurora-root: %s\\n" "$*"; }\n'
            f'omarchy_mac_encrypt_fstype() {{ {"printf crypto_LUKS\\\\n" if is_luks else f"printf {fstype}\\\\n"}; }}\n'
            f'omarchy_mac_encrypt_partuuid() {{ printf "%s\\n" "{live_partuuid}"; }}\n'
            + shared_ids_fn + fn_body + '\n'
            + fast_branch +
            'echo FULL_PATH\n'
        )
        env = dict(
            os.environ,
            PATH=f'{tools}:{os.environ["PATH"]}',
            AURORA_DECLINED_STAMP=str(stamp_file),
            AURORA_KERNEL_CMDLINE=str(cmdline_file),
            AURORA_DEV_ROOT=str(dev),
            AURORA_ESP_PROPERTY=str(esp_prop),
            TEST_CALLS=str(calls),
        )
        res = subprocess.run(['bash', '-c', harness], env=env, capture_output=True, text=True)
        recorded = calls.read_text().splitlines() if calls.exists() else []
        return res, recorded

    def test_finalized_plaintext_root_skips_mounts_and_runs_shared_id_check(self):
        stamp = (
            f'format=1\nphase=declined\nroot_uuid={ROOT_UUID}\n'
            f'boot_uuid={BOOT_UUID}\nroot_partuuid={ROOT_PARTUUID}\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            res, calls = self.run_fast_path(
                Path(tmp),
                f'root=UUID={ROOT_UUID} rw rootflags=subvol=root quiet splash',
                stamp_text=stamp,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('FAST_PATH', res.stdout)
            self.assertEqual(calls, [f'refuse_shared_ids:nvme0n1:{ESP_UUID}'])

        # Without Stage 1 ESP handoff, fast path still runs aurora_refuse_shared_ids on root disk.
        with tempfile.TemporaryDirectory() as tmp:
            res, calls = self.run_fast_path(
                Path(tmp),
                f'root=UUID={ROOT_UUID} rw',
                stamp_text=stamp,
                esp_prop_val=None,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('FAST_PATH', res.stdout)
            self.assertEqual(calls, ['refuse_shared_ids:nvme0n1:'])

    def test_shared_ids_on_disk_fail_closed_even_on_fast_path(self):
        stamp = (
            f'format=1\nphase=declined\nroot_uuid={ROOT_UUID}\n'
            f'boot_uuid={BOOT_UUID}\nroot_partuuid={ROOT_PARTUUID}\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            res, calls = self.run_fast_path(
                Path(tmp),
                f'root=UUID={ROOT_UUID} rw',
                stamp_text=stamp,
                shared_ids_fail=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('SHARED_IDS_REFUSED', res.stderr)
            self.assertNotIn('FAST_PATH', res.stdout)
            self.assertNotIn('FULL_PATH', res.stdout)
            self.assertEqual(calls, [f'refuse_shared_ids:nvme0n1:{ESP_UUID}'])

        # Non-exit return 1 must also fail closed (set -e is active in the `then`
        # body, not suppressed by `if aurora_plaintext_fast_path`).
        with tempfile.TemporaryDirectory() as tmp:
            res, calls = self.run_fast_path(
                Path(tmp),
                f'root=UUID={ROOT_UUID} rw',
                stamp_text=stamp,
                shared_ids_return_fail=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('SHARED_IDS_REFUSED', res.stderr)
            self.assertNotIn('FAST_PATH', res.stdout)
            self.assertNotIn('FULL_PATH', res.stdout)
            self.assertEqual(calls, [f'refuse_shared_ids:nvme0n1:{ESP_UUID}'])

    def test_luks_and_firstboot_and_mismatches_fall_back_to_full_path(self):
        good_stamp = (
            f'format=1\nphase=declined\nroot_uuid={ROOT_UUID}\n'
            f'boot_uuid={BOOT_UUID}\nroot_partuuid={ROOT_PARTUUID}\n'
        )
        cases = (
            ('missing stamp (fresh image)', f'root=UUID={ROOT_UUID} rw', dict(stamp_text=None)),
            ('stamp missing root_partuuid', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=f'format=1\nphase=declined\nroot_uuid={ROOT_UUID}\nboot_uuid={BOOT_UUID}\n')),
            ('wrong phase in stamp', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=f'format=1\nphase=finished\nroot_uuid={ROOT_UUID}\nboot_uuid={BOOT_UUID}\nroot_partuuid={ROOT_PARTUUID}\n')),
            ('mismatched root_uuid in stamp', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=f'format=1\nphase=declined\nroot_uuid=00000000-0000-0000-0000-000000000000\nboot_uuid={BOOT_UUID}\nroot_partuuid={ROOT_PARTUUID}\n')),
            ('mismatched boot_uuid in stamp', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=f'format=1\nphase=declined\nroot_uuid={ROOT_UUID}\nboot_uuid=00000000-0000-0000-0000-000000000000\nroot_partuuid={ROOT_PARTUUID}\n')),
            ('live root_partuuid mismatch (cloned partition)', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=good_stamp, live_partuuid='aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee')),
            ('ESP on different disk than root', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=good_stamp, esp_disk='nvme1n1')),
            ('missing handed-off ESP node', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=good_stamp, esp_present=False)),
            ('non-FAT handed-off ESP', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=good_stamp, esp_uuid='not-fat')),
            ('rd.luks on cmdline', f'root=UUID={ROOT_UUID} rd.luks.name={ROOT_UUID}=root',
             dict(stamp_text=good_stamp)),
            ('cryptdevice on cmdline', f'root=UUID={ROOT_UUID} cryptdevice=UUID={ROOT_UUID}:root',
             dict(stamp_text=good_stamp)),
            ('aurora.firstboot=text', f'root=UUID={ROOT_UUID} aurora.firstboot=text',
             dict(stamp_text=good_stamp)),
            ('different root= on cmdline', 'root=UUID=11111111-1111-1111-1111-111111111111 rw',
             dict(stamp_text=good_stamp)),
            ('offline-encrypted LUKS root', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=good_stamp, is_luks=True, fstype='crypto_LUKS')),
            ('missing root node (encrypted offline)', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=good_stamp, root_present=False)),
            ('mapper symlink', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=good_stamp, root_target='/dev/mapper/root')),
            ('uuid mismatch on block device', f'root=UUID={ROOT_UUID} rw',
             dict(stamp_text=good_stamp, reported_uuid='11111111-1111-1111-1111-111111111111')),
        )
        for name, cmdline, kwargs in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                res, _ = self.run_fast_path(Path(tmp), cmdline, **kwargs)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn('FULL_PATH', res.stdout, f'{name}: {res.stdout}')
                self.assertNotIn('FAST_PATH', res.stdout, f'{name}: {res.stdout}')

    def test_full_path_ends_the_vendor_firmware_extraction_first(self):
        # The full path may mount the ESP read-write, which the kernel refuses
        # beside the extraction's read-only mount. The fast path mounts nothing.
        added = extract_added_section(PATCH.read_text(), 'libexec/aurora-initrd-root')
        body = added[added.index('# END Aurora plaintext root fast path'):]
        for fast, flag, expected in ((True, True, ['fast']),
                                     (False, True, ['fast', 'stop aurora-vendor-firmware-stage.service', 'esp']),
                                     (False, False, ['fast', 'esp'])):
            with self.subTest(fast=fast, flag=flag), tempfile.TemporaryDirectory() as tmp:
                if flag:
                    (Path(tmp) / 'flag').touch()
                harness = ('set -euo pipefail\n'
                           f'AURORA_ROOT_UUID="{ROOT_UUID}"\n'
                           'AURORA_FAST_ROOT_DISK=nvme0n1\n'
                           f'AURORA_FAST_ESP_UUID="{ESP_UUID}"\n'
                           f'AURORA_FAST_STAMP_PARTUUID="{ROOT_PARTUUID}"\n'
                           'aurora_refuse_shared_ids() { return 0; }\n'
                           'omarchy_mac_encrypt_say() { :; }\n'
                           f'aurora_plaintext_fast_path() {{ echo fast; return {0 if fast else 1}; }}\n'
                           # A unit this initramfs lacks must not fail the root.
                           'systemctl() { echo "$*"; return 5; }\n'
                           'aurora_root_main() {\n'
                           + body[body.index('  if aurora_plaintext_fast_path'):] +
                           '  echo esp\n}\naurora_root_main\n')
                res = subprocess.run(['bash', '-c', harness], capture_output=True, text=True,
                                     env=dict(os.environ, AURORA_FIRMWARE_STAGE_FLAG=f'{tmp}/flag'))
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.splitlines(), expected)

    def run_mkinitcpio_stamp(self, root: Path, *, phase: str | None = 'declined',
                             pending: bool = False, ids_changed: bool = False,
                             crypttab: str | None = None, fstype: str = 'btrfs',
                             root_present: bool = True, blkid_partuuid: str = ROOT_PARTUUID,
                             lsblk_partuuid: str = ''):
        added = extract_added_section(PATCH.read_text(), 'mkinitcpio/aurora-root')
        layout = root / 'image-layout'
        layout.write_text(f'format=1\nroot_uuid={ROOT_UUID}\nboot_uuid={BOOT_UUID}\nroot_subvolume=root\n')
        fb = root / 'firstboot'
        fb.mkdir()
        if pending:
            (fb / 'pending').write_text('')
        if ids_changed:
            (fb / 'ids-changed').write_text('')
        enc = root / 'encrypt.state'
        if phase is not None:
            enc.write_text(f'format=1\nphase={phase}\npartition=unknown\nluks_uuid=\n')
        ctab = root / 'crypttab.initramfs'
        if crypttab is not None:
            ctab.write_text(crypttab)
        dev = root / 'dev'
        (dev / 'disk/by-uuid').mkdir(parents=True)
        if root_present:
            (dev / 'disk/by-uuid' / ROOT_UUID).write_text('')
        blkid = root / 'blkid'
        blkid.write_text(
            '#!/bin/sh\n'
            'case "$*" in\n'
            f'  *"-s PARTUUID"*) printf "%s\\n" "{blkid_partuuid}" ;;\n'
            f'  *"-s TYPE"*) printf "%s\\n" "{fstype}" ;;\n'
            'esac\n'
        )
        blkid.chmod(0o755)
        lsblk = root / 'lsblk'
        lsblk.write_text(f'#!/bin/sh\nprintf "%s\\n" "{lsblk_partuuid}"\n')
        lsblk.chmod(0o755)
        buildroot = root / 'buildroot'
        buildroot.mkdir()
        script = (
            'set -euo pipefail\n'
            'build() {\n'
            f'  local layout="{layout}"\n'
            + added +
            '}\n'
            'build\n'
        )
        env = dict(
            os.environ,
            BUILDROOT=str(buildroot),
            AURORA_FIRSTBOOT_STATE=str(fb),
            AURORA_ENCRYPT_STATE=str(enc),
            AURORA_CRYPTTAB_INITRAMFS=str(ctab),
            AURORA_DEV_ROOT=str(dev),
            AURORA_BLKID=str(blkid),
            AURORA_LSBLK=str(lsblk),
        )
        subprocess.run(['bash', '-c', script], env=env, check=True, capture_output=True, text=True)
        return buildroot / 'etc/aurora/initrd-root-declined'

    def test_mkinitcpio_writes_stamp_only_for_finalized_declined_plaintext(self):
        expected = (
            f'format=1\nphase=declined\nroot_uuid={ROOT_UUID}\n'
            f'boot_uuid={BOOT_UUID}\nroot_partuuid={ROOT_PARTUUID}\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            stamp = self.run_mkinitcpio_stamp(Path(tmp), crypttab='# empty\n')
            self.assertTrue(stamp.is_file())
            self.assertEqual(stamp.read_text(), expected)

        # Fallback to lsblk PARTUUID when blkid returns none (also lowercases).
        with tempfile.TemporaryDirectory() as tmp:
            stamp = self.run_mkinitcpio_stamp(
                Path(tmp), blkid_partuuid='', lsblk_partuuid=ROOT_PARTUUID.upper()
            )
            self.assertTrue(stamp.is_file())
            self.assertEqual(stamp.read_text(), expected)

        for name, kwargs in (
            ('pending firstboot', dict(pending=True)),
            ('ids-changed pending', dict(ids_changed=True)),
            ('no encrypt.state (fresh image)', dict(phase=None)),
            ('encrypted finished', dict(phase='finished')),
            ('reencrypting', dict(phase='reencrypting')),
            ('active crypttab.initramfs', dict(crypttab=f'root UUID={ROOT_UUID} none luks\n')),
            ('crypto_LUKS root', dict(fstype='crypto_LUKS')),
            ('missing root node', dict(root_present=False)),
            ('missing root PARTUUID', dict(blkid_partuuid='', lsblk_partuuid='')),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                stamp = self.run_mkinitcpio_stamp(Path(tmp), **kwargs)
                self.assertFalse(stamp.exists(), f'{name}: stamp must not be created')


if __name__ == '__main__':
    unittest.main()
