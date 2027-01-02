#!/usr/bin/python3
# SPDX-License-Identifier: MIT
"""Arch Linux ARM layout for Aurora's shared Stage 2 updater.

bootchain.py is fedora-aurora's packages/update-aura/bootchain.py, unchanged.
It owns the DT ABI generation guard, the aura-try trial, the boot-time commit,
the guard, and the checks that Stage 2 goes only to the file this boot's Stage 1
loads and is never an older aura than the running one (fedora-aurora#452).
This file handles interrupted replacements and the Arch layout:

- a kernel package installs /usr/lib/modules/<release>/{vmlinuz,dtbs/,dtb-abi}
  and mkinitcpio copies its image to /boot/vmlinuz-<pkgbase>;
- GRUB boots with the device tree U-Boot hands it, so there is no /boot/dtb
  link or /boot/dtb-<release> copy to keep;
- pacman removes packages, so the refusal names `pacman -R`.
"""
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

_spec = importlib.util.spec_from_file_location(
    'bootchain', Path(os.environ.get('BOOTCHAIN_MODULE', Path(__file__).with_name('bootchain.py'))))
bootchain = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bootchain)
Refused = bootchain.Refused

# The shared refusal names Fedora's command and its /boot/dtb link.
_DNF = re.compile(r"`sudo dnf remove ((?:'[^']*'(?: |(?=`)))+)`")


class ArchUpdate(bootchain.Update):
    def __init__(self, root=Path('/'), env=None, allow_downgrade=False):
        super().__init__(root, env, allow_downgrade)
        # A pacman hook cannot take arguments: AURORA_STAGE2_ALLOW_DOWNGRADE=1
        # allows one downgrade run, as `update-aura --allow-downgrade` does.
        if self.env.get('AURORA_STAGE2_ALLOW_DOWNGRADE') == '1':
            self.allow_downgrade = True

    def kernel_images(self):
        modules = {p.parent.name: p for p in self.path('/usr/lib/modules').glob('*/vmlinuz')}
        for version in modules:
            self.validate_version(version)
        named = {}
        for version in modules:
            pkgbase = self.path(f'/usr/lib/modules/{version}/pkgbase')
            if pkgbase.is_file():
                named.setdefault(pkgbase.read_text().strip(), []).append(version)
        pkgbases = set(named)
        # One /boot/vmlinuz-<pkgbase> can hold only one kernel: the installed
        # package's. kernel-modules-hook (in Omarchy's default set) puts the
        # running kernel's modules back during the update; that copy no longer
        # boots, so its trees must not reach Stage 2.
        if any(len(versions) > 1 for versions in named.values()):
            owned = self.packaged_kernels()
            for versions in named.values():
                if owned.intersection(versions):
                    for version in set(versions) - owned:
                        del modules[version]
        images = dict(modules)
        # GRUB boots every /boot/vmlinuz-<pkgbase> mkinitcpio left there. One
        # whose package is gone has no provable device trees, so it is checked
        # (and refused) like Fedora's orphaned boot entries, never skipped.
        for p in self.path('/boot').glob('vmlinuz-*'):
            name = p.name.removeprefix('vmlinuz-')
            if name not in pkgbases:
                self.validate_version(name)
                images.setdefault(name, p)
        if self.action == 'add':
            images.setdefault(self.version, self.path(f'/usr/lib/modules/{self.version}/vmlinuz'))
        if self.action == 'remove':
            images.pop(self.version, None)
        return images

    def packaged_kernels(self):
        """Kernel releases whose vmlinuz an installed package owns, from pacman's local database."""
        owned = set()
        for files in self.path('/var/lib/pacman/local').glob('*/files'):
            for line in files.read_text(errors='replace').splitlines():
                match = re.fullmatch(r'usr/lib/modules/([^/]+)/vmlinuz', line)
                if match:
                    owned.add(match[1])
        return owned

    def dtb_dir(self, version):
        self.validate_version(version)
        path = self.path(f'/usr/lib/modules/{version}/dtbs')
        if path.is_dir():
            return path
        raise Refused(f'kernel {version} has no DTB directory')

    def kernels_without_dtbs(self, images):
        """Bootable kernels with no device trees to check Stage 2 against."""
        return sorted(version for version, image in images.items()
                      if image.is_file() and not self.path(f'/usr/lib/modules/{version}/dtbs').is_dir())

    def without_dtbs_message(self, missing, images):
        """Name every kernel without device trees and how to clear it.

        A /boot/vmlinuz-<name> whose package is gone stays bootable (GRUB
        lists every /boot/vmlinuz-*), so it is refused rather than skipped.
        """
        def shown(path):
            return f'/{path.relative_to(self.root)}'
        boot = self.path('/boot')
        lines = []
        stray, modules = [], []
        for version in missing:
            image = images[version]
            if image.parent == boot:
                stray.append(version)
                lines.append(f'kernel {version} has no DTB directory ({shown(image)}: no installed '
                             'kernel package provides it)')
            else:
                modules.append(version)
                lines.append(f'kernel {version} has no DTB directory (/usr/lib/modules/{version}/dtbs '
                             'is missing)')
        lines.append("GRUB can boot each of these, so update-aura must check the new Stage 2's device "
                     'trees against them. Stage 2 is kept. To fix it:')
        if stray:
            files = []
            for name in stray:
                files.append(f'/boot/vmlinuz-{name}')
                # Exact names: a glob would also catch linux-aurora's for a stray linux.
                files += [shown(boot / f'initramfs-{name}{suffix}.img') for suffix in ('', '-fallback')
                          if (boot / f'initramfs-{name}{suffix}.img').is_file()]
            lines.append('  a /boot/vmlinuz-* that no installed package provides is left over from a '
                         'removed or hand-installed kernel: move it and its initramfs to a directory neither '
                         'GRUB nor update-aura reads, '
                         f'`sudo mkdir -p /boot/stray-kernels && sudo mv {" ".join(files)} '
                         '/boot/stray-kernels/`, then `sudo grub-mkconfig -o /boot/grub/grub.cfg`')
        for version in modules:
            vmlinuz = f'/usr/lib/modules/{version}/vmlinuz'
            lines.append(f'  {version}: install its device trees in /usr/lib/modules/{version}/dtbs/, '
                         f'or remove the kernel (`pacman -Qo {vmlinuz}` names its package, '
                         '`sudo pacman -R <package>` removes it)')
        lines.append('Then run `sudo update-aura` again. No kernel is removed automatically')
        return '\n'.join(lines)

    def plan(self):
        # Name every kernel without device trees at once, rather than the first.
        images = self.kernel_images()
        missing = self.kernels_without_dtbs(images)
        if missing:
            raise Refused(self.without_dtbs_message(missing, images))
        try:
            return super().plan()
        except Refused as error:
            message = str(error)
            if 'sudo dnf remove ' not in message:
                raise
            match = _DNF.search(message)
            if not match:
                raise
            paths = match[1].strip()
            message = (message[:match.start()] + f'`sudo pacman -R $(pacman -Qqo {paths})`' +
                       message[match.end():]).replace('Stage 2 and /boot/dtb are kept', 'Stage 2 is kept')
            raise Refused(message) from None

    @property
    def replacement(self):
        return self.attempts().parent / 'replacement'

    def withdraw_trial(self, paths, details, reason):
        # The shared updater has validated the waiting trial and is about to
        # remove its marker. Record the intended successor on the root disk
        # first. Withdrawing a stale trial without a successor needs no retry.
        if self._successor and self._successor != details['sha256']:
            bootchain.replace_file(self.replacement, f'{paths[-1]}\n{self._successor}\n'.encode())
        super().withdraw_trial(paths, details, reason)

    _successor = None

    def stage_trial(self, selected, payload):
        digest = hashlib.sha256(payload).hexdigest()
        _, prior = self.attempt(digest)
        self._successor = digest
        try:
            super().stage_trial(selected, payload)
        finally:
            self._successor = None
        if self.held:
            return
        if prior is None or prior.get('result') == 'committed':
            # A spent marker inherited from the old package may already
            # have hit its guard. Opt only newly armed trials into retry.
            bootchain.replace_file(self.attempts().parent / 'retry-eligible', digest.encode())
        self.clear_replacement()

    def rearm_interrupted_trial(self, digest):
        eligible = self.attempts().parent / 'retry-eligible'
        return (eligible.is_file() and eligible.read_bytes() == digest.encode()
                and super().rearm_interrupted_trial(digest))

    def clear_replacement(self):
        if self.replacement.exists():
            self.replacement.unlink()
            bootchain.sync_dir(self.replacement.parent)

    def replacement_ready(self, paths):
        target, candidate, receipt, _, relative = paths
        details = self.armed_trial(candidate, receipt, relative)
        return (details and details.get('result') is None
                and self.replacement.read_text() == f"{relative}\n{details['sha256']}\n"
                and self.file_hash(target) == details.get('previous_sha256'))

    def commit(self):
        super().commit()
        if not self.replacement.exists():
            return
        paths = self.trial_paths()
        target, _, _, marker, relative = paths
        if self.replacement.read_text() == f'{relative}\n{self.file_hash(target)}\n':
            self.clear_replacement()
            return
        ready = self.replacement_ready(paths)
        if ready and self.marker(marker) in (('armed', relative), ('spent', relative)):
            self.clear_replacement()
            return
        command = self.retry_command if ready and not marker.exists() else 'sudo update-aura'
        self.notice('A boot loader update was interrupted while replacing a waiting update.\n'
                    f'Run {command} to finish staging it before restarting.\n')

    _unarmed_retry = None

    def marker(self, path):
        current = super().marker(path)
        if current is None and self._unarmed_retry:
            # Only the explicit retry below may use a fully recorded but
            # never armed replacement as a spent attempt. Never write a
            # synthetic spent marker to the ESP or grant an automatic retry.
            return 'spent', self._unarmed_retry
        return current

    def retry_trial(self):
        if self.replacement.exists():
            paths = self.trial_paths()
            if not paths[3].exists() and self.replacement_ready(paths):
                self._unarmed_retry = paths[-1]
        try:
            # Keep all shared ownership, receipt, kernel and CTXR checks.
            super().retry_trial()
            if self._unarmed_retry:
                self.clear_replacement()
        finally:
            self._unarmed_retry = None

    def apply(self):
        selected, _source, _own, payload = self.plan()
        payload = self.sign(payload)
        target = self.target()
        if target.is_symlink():
            raise Refused('Stage 2 target is a symlink')
        previous = target.read_bytes() if target.exists() else None
        # The same decisions as bootchain.Update.apply(); Arch has no
        # /boot/dtb-<release> copy or /boot/dtb link to manage.
        if previous is not None and self.supports_trial():
            if previous != payload:
                self.stage_trial(selected, payload)
            else:
                unloaded = self.stage1_hold(target)
                self.withdraw_stale_trial(selected, reason=unloaded)
                if unloaded:
                    self.keep(selected, target, unloaded)
        elif previous != payload and (hold := self.stage2_hold(target, payload)):
            self.keep(selected, target, hold)
        elif previous != payload:
            # The same SEP identity check bootchain.Update.apply() makes before
            # a direct write (stage_trial() makes it for the trial path).
            self.verify_sep_identity_mirror(target)
            # Finish and sync the candidate before changing even the backup.
            fd, name = tempfile.mkstemp(prefix=f'.{target.name}.', dir=target.parent)
            staged = Path(name)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fchmod(stream.fileno(), 0o644)
                    os.fsync(stream.fileno())
                if staged.read_bytes() != payload:
                    raise Refused('Stage 2 read-back failed')
                if previous is not None:
                    bootchain.replace_file(target.with_name(target.name + '.old'), previous)
                with bootchain.keep_open(target):
                    os.replace(staged, target)
                    bootchain.sync_renamed(target)
            finally:
                staged.unlink(missing_ok=True)
        elif (unloaded := self.stage1_hold(target)):
            self.keep(selected, target, unloaded)
        print(f'Stage 2 {"left unchanged" if self.held else "verified"} at {target}; DTBs from kernel {selected}')


def main():
    parser = bootchain.argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--commit', action='store_true')
    parser.add_argument('--guard', action='store_true')
    parser.add_argument('--retry', action='store_true')
    parser.add_argument('--wait-probe', action='store_true')
    parser.add_argument('--allow-downgrade', action='store_true')
    args = parser.parse_args()
    try:
        update = ArchUpdate(allow_downgrade=args.allow_downgrade)
        if args.guard:
            update.guard()
        elif args.wait_probe:
            update.wait_probe()
        elif args.commit:
            update.commit()
        elif args.retry:
            update.retry_trial()
        elif args.check:
            update.plan()
        else:
            update.apply()
    except (Refused, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'update-aura: {error}; keeping the last complete Stage 2 and trial evidence', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
