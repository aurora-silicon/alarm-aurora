#!/usr/bin/env python3
"""Compare an unpacked nvidia-utils package to its proposed build input."""
import argparse
import hashlib
from pathlib import Path


def field(path, key):
    prefix = key + ' = '
    values = [line[len(prefix):] for line in path.read_text().splitlines()
              if line.startswith(prefix)]
    if len(values) != 1 or not values[0]:
        raise SystemExit(f'{path}: expected one {key}')
    return values[0]


def check(root, recipe):
    build = root / '.BUILDINFO'
    package = root / '.PKGINFO'
    for key, expected in [('pkgname', 'nvidia-utils'), ('pkgbase', 'nvidia-utils'),
                          ('pkgarch', 'aarch64')]:
        package_key = 'arch' if key == 'pkgarch' else key
        if field(build, key) != expected or field(package, package_key) != expected:
            raise SystemExit(f'Unexpected {key}, expected {expected}')
    version = field(build, 'pkgver')
    if version != field(package, 'pkgver'):
        raise SystemExit('Package version disagrees with .BUILDINFO')
    recorded = field(build, 'pkgbuild_sha256sum')
    actual = hashlib.sha256(recipe.read_bytes()).hexdigest()
    if actual != recorded:
        raise SystemExit(f'nvidia-utils {version} records {recorded}, {recipe} hashes to {actual}')
    print(f'nvidia-utils {version} aarch64 matches PKGBUILD SHA-256 {actual}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='freshly unpacked, signature-verified package')
    parser.add_argument('recipe', type=Path, help='exact PKGBUILD used by the builder')
    args = parser.parse_args()
    check(args.root, args.recipe)
