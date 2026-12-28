#!/usr/bin/env python3
"""Refuse an image whose boot chain is not the one this repository pins.

  check-boot-pins.py --root ROOT [--edge]
  check-boot-pins.py --boot-bin ESP/m1n1/boot.bin

--root compares the installed uboot-aurora and linux-aurora versions (the
image's pacman database) with the versions packages/<name>/PKGBUILD builds.
An image built from a snapshot that does not carry the pinned packages yet
installs the older ones without an error from pacman; this check turns that
into a failed build. --edge skips the kernel: an Edge image installs the
kernel of its [aurora-edge] overlay (edgelib.FAMILIES), which
edge-image-proof.py ties to the signed Edge record.

--boot-bin reads the U-Boot banner from the composed Stage 2 (the gzip
members after aura and the device trees) and requires its -g<commit> to be
the uboot-aurora commit in sources.json.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import zlib

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
# Installed package -> the recipe (packages/<recipe>/PKGBUILD) that builds it.
PINNED_PACKAGES = {
    'uboot-aurora': 'uboot-aurora',
    'linux-aurora': 'linux-aurora',
}
KERNEL_PACKAGES = {'linux-aurora'}
UBOOT_COMMIT = re.compile(r'-g([0-9a-f]{7,40})(?![0-9a-zA-Z])')
# Sourcing a PKGBUILD only defines variables and functions; print what makepkg
# would name each package (as check-published-versions.py does).
PRINT = r'''source ./PKGBUILD || exit
v="$pkgver-$pkgrel"
[[ -z ${epoch:-} ]] || v="$epoch:$v"
for n in "${pkgname[@]}"; do printf '%s %s\n' "$n" "$v"; done
'''


class Mismatch(Exception):
    pass


def bootchain():
    spec = importlib.util.spec_from_file_location('bootchain', ROOT / 'packages/update-aura/bootchain.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def recipe_version(package, recipe, repo=ROOT):
    """The version packages/<recipe>/PKGBUILD builds `package` at."""
    run = subprocess.run(['bash', '-c', PRINT], cwd=repo / 'packages' / recipe,
                         capture_output=True, text=True)
    if run.returncode:
        raise Mismatch(f'packages/{recipe}/PKGBUILD: cannot read its version: {run.stderr.strip()}')
    for line in run.stdout.splitlines():
        name, version = line.split(' ', 1)
        if name == package:
            return version
    raise Mismatch(f'packages/{recipe}/PKGBUILD does not build {package}')


def pinned_uboot_commit(repo=ROOT):
    return json.loads((repo / 'sources.json').read_text())['uboot-aurora']['commit']


def installed_versions(root):
    """{package: version} of the packages in ROOT's pacman database."""
    found = {}
    for desc in sorted((Path(root) / 'var/lib/pacman/local').glob('*/desc')):
        key, fields = None, {}
        for line in desc.read_text().splitlines():
            if line.startswith('%') and line.endswith('%'):
                key = line.strip('%')
            elif line and key and key not in fields:
                fields[key] = line
        if 'NAME' in fields:
            found[fields['NAME']] = fields.get('VERSION')
    return found


def check_packages(root, edge=False, repo=ROOT):
    installed = installed_versions(root)
    problems = []
    for package, recipe in PINNED_PACKAGES.items():
        if edge and package in KERNEL_PACKAGES:
            continue
        want = recipe_version(package, recipe, repo)
        have = installed.get(package)
        if have is None:
            problems.append(f'{package} is not installed (pinned {want})')
        elif have != want:
            problems.append(f'{package} {have} is installed, but packages/{recipe}/PKGBUILD pins {want}')
    if problems:
        raise Mismatch('; '.join(problems))
    return {p: installed[p] for p in PINNED_PACKAGES if p in installed}


def gzip_members(data, start):
    """Every gzip member from `start` on, decompressed, until the data ends."""
    out = []
    while data[start:start + 2] == b'\x1f\x8b':
        stream = zlib.decompressobj(wbits=31)
        try:
            out.append(stream.decompress(data[start:]))
        except zlib.error:
            break
        if not stream.eof:
            break
        start = len(data) - len(stream.unused_data)
    return out


def stage2_uboot_version(image, chain=None):
    """The U-Boot banner version in a composed Stage 2, or None."""
    chain = chain or bootchain()
    trees = chain.stage2_dtbs(image)
    if not trees:
        return None
    blob = b''.join(trees)
    offset = image.find(blob)
    if offset < 0:
        return None
    for member in gzip_members(image, offset + len(blob)):
        version = chain.uboot_version(member)
        if version:
            return version
    return None


def check_boot_bin(path, repo=ROOT, chain=None):
    pinned = pinned_uboot_commit(repo)
    version = stage2_uboot_version(Path(path).read_bytes(), chain)
    if version is None:
        raise Mismatch(f'{path} carries no U-Boot banner after its device trees')
    match = UBOOT_COMMIT.search(version)
    if not match:
        raise Mismatch(f'{path}: U-Boot {version} names no source commit')
    if not pinned.startswith(match[1]):
        raise Mismatch(f'{path}: U-Boot {version} was built from {match[1]}, '
                       f'but sources.json pins uboot-aurora {pinned[:12]}')
    return version


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', help='the image root (its pacman database)')
    parser.add_argument('--edge', action='store_true', help='Edge image: the kernel comes from the Edge overlay')
    parser.add_argument('--boot-bin', help="the image's ESP m1n1/boot.bin")
    args = parser.parse_args(argv)
    if not args.root and not args.boot_bin:
        parser.error('--root or --boot-bin required')
    try:
        if args.root:
            for package, version in check_packages(args.root, args.edge).items():
                print(f'boot pins: {package} {version} matches its recipe')
        if args.boot_bin:
            print(f'boot pins: {args.boot_bin} carries U-Boot {check_boot_bin(args.boot_bin)}')
    except (Mismatch, OSError, KeyError, ValueError) as error:
        print(f'boot pins: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
