#!/usr/bin/python3
# SPDX-License-Identifier: MIT
"""Arch Linux ARM layout for Aurora's shared Stage 2 updater.

bootchain.py is fedora-aurora's packages/update-m1n1/bootchain.py, unchanged.
It owns the DT ABI generation guard, the aura-try trial, the boot-time commit,
the guard, and the checks that Stage 2 goes only to the file this boot's Stage 1
loads and is never an older aura than the running one (fedora-aurora#452).
This file only says where Arch keeps things:

- a kernel package installs /usr/lib/modules/<release>/{vmlinuz,dtbs/,dtb-abi}
  and mkinitcpio copies its image to /boot/vmlinuz-<pkgbase>;
- GRUB boots with the device tree U-Boot hands it, so there is no /boot/dtb
  link or /boot/dtb-<release> copy to keep;
- pacman removes packages, so the refusal names `pacman -R`.
"""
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
        env = dict(os.environ if env is None else env)
        source = env.get('SOURCE') or '/usr/lib/asahi-boot'
        if not env.get('M1N1'):
            env['M1N1'] = f'{source}/m1n1.bin'
        if not env.get('U_BOOT'):
            env['U_BOOT'] = f'{source}/u-boot-nodtb.bin'
        super().__init__(root, env, allow_downgrade)
        self._dtb_only_images = None
        # A pacman hook cannot take arguments: AURORA_STAGE2_ALLOW_DOWNGRADE=1
        # allows one downgrade run, as `update-m1n1 --allow-downgrade` does.
        if self.env.get('AURORA_STAGE2_ALLOW_DOWNGRADE') == '1':
            self.allow_downgrade = True

    def downgrade_hold(self, payload):
        reason = super().downgrade_hold(payload)
        return reason and reason.replace("'sudo update-aura --allow-downgrade'",
                                         "'sudo update-m1n1 --allow-downgrade'")

    def kernel_images(self):
        if self._dtb_only_images is not None:
            return dict(self._dtb_only_images)
        modules = {p.parent.name: p for p in self.path('/usr/lib/modules').glob('*/vmlinuz')}
        for version in modules:
            self.validate_version(version)
        pkgbases = set()
        for version in modules:
            pkgbase = self.path(f'/usr/lib/modules/{version}/pkgbase')
            if pkgbase.is_file():
                pkgbases.add(pkgbase.read_text().strip())
        images = dict(modules)
        # GRUB boots every /boot/vmlinuz-<pkgbase> mkinitcpio left there. Keep
        # track of images without a package so DT ABI generation checks cover
        # them too.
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

    def dtb_dir(self, version):
        self.validate_version(version)
        path = self.path(f'/usr/lib/modules/{version}/dtbs')
        if path.is_dir():
            return path
        raise Refused(f'kernel {version} has no DTB directory')

    def plan(self):
        all_images = self.kernel_images()
        with_dtbs = {version: image for version, image in all_images.items()
                     if self.path(f'/usr/lib/modules/{version}/dtbs').is_dir()}
        without_dtbs = {version: image for version, image in all_images.items()
                        if version not in with_dtbs}
        # Skip kernels lacking /usr/lib/modules/<ver>/dtbs (such as locally
        # built kernels installed without dtbs) as DTB sources when another
        # installed kernel provides dtbs, while still checking their images
        # and DT ABI generations. Adding a kernel without dtbs or having no
        # kernel with dtbs at all still refuses.
        skip_dtbless = bool(with_dtbs and without_dtbs and
                            not (self.action == 'add' and self.version in without_dtbs))
        extra_generations = {}
        if skip_dtbless:
            for version, image in without_dtbs.items():
                if not image.is_file():
                    raise Refused(f'kernel image missing for {version}')
                extra_generations[version] = self.generation(version)
        try:
            if skip_dtbless:
                self._dtb_only_images = with_dtbs
            result = super().plan()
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
        finally:
            self._dtb_only_images = None
        if skip_dtbless:
            older_extra = sorted(v for v in without_dtbs
                                 if extra_generations[v] < self.selected_generation)
            if older_extra:
                kernels = ', '.join(f'{v} (generation {extra_generations[v]})' for v in older_extra)
                paths = ' '.join(f"'/{without_dtbs[v].relative_to(self.root)}'" for v in older_extra)
                raise Refused(
                    f'selected DTBs use DT ABI generation {self.selected_generation}, but retained kernels '
                    f'{kernels} require an older generation. Stage 2 is kept. '
                    f'After verifying a working compatible fallback, remove {paths} '
                    f'and run `sudo update-m1n1` again. '
                    'No fallback kernel is removed automatically.')
            for version in sorted(without_dtbs):
                print(f'update-m1n1: kernel {version} has no /usr/lib/modules/{version}/dtbs; '
                      f'skipping as DTB source (DT ABI generation {extra_generations[version]} kept)',
                      file=sys.stderr)
        return result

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
                os.replace(staged, target)
                bootchain.sync_dir(target.parent)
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
        elif args.check:
            update.plan()
        else:
            update.apply()
    except (Refused, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'update-m1n1: {error}; keeping the last complete Stage 2 and trial evidence', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
