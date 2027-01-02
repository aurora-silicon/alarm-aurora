#!/usr/bin/env python3
"""Refuse downgrades and changed archives that pacman would skip.

Each side is a pacman database (aurora.db.tar.gz or aurora.db) or a directory
of package archives. Compare the complete archive SHA-256 recorded by the
repository, including rebuild metadata. Reuse the published archive for an
unchanged package, or bump its version. Removed packages are reported.
"""
import argparse
import hashlib
import re
from pathlib import Path
import signal
import subprocess
import sys
import tarfile

try:
    from compression import zstd as _zstd
except ImportError:
    _zstd = None

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import updatelib as lib  # noqa: E402


def _fields(text):
    fields, key = {}, None
    for line in text.splitlines():
        if line.startswith('%') and line.endswith('%'):
            key = line.strip('%')
            fields[key] = []
        elif line and key:
            fields[key].append(line)
    return fields


def database_packages(path):
    found = {}
    with tarfile.open(path, 'r:*') as archive:
        for member in archive:
            if member.isfile() and member.name.endswith('/desc'):
                fields = _fields(archive.extractfile(member).read().decode())
                name, = fields['NAME']
                version, = fields['VERSION']
                hashes = fields.get('SHA256SUM', [])
                if len(hashes) != 1 or not re.fullmatch(r'[0-9a-fA-F]{64}', hashes[0]):
                    raise ValueError(f'{name} needs one valid SHA256SUM in {path}')
                if name in found:
                    raise ValueError(f'{name} appears twice in {path}')
                found[name] = version, hashes[0].lower()
    return found


def _extract_pkginfo_from_archive(archive, path):
    for member in archive:
        if member.name in ('.PKGINFO', './.PKGINFO') and member.isfile():
            extracted = archive.extractfile(member)
            if extracted is None:
                raise ValueError(f'.PKGINFO in {path} is not readable')
            raw = extracted.read()
            if len(raw) != member.size:
                raise tarfile.ReadError(
                    f'truncated .PKGINFO in {path}: got {len(raw)} of {member.size} bytes'
                )
            return raw.decode()
    raise KeyError(f"'.PKGINFO' not found in {path}")


def _pkginfo_zstd_subprocess(path):
    proc = subprocess.Popen(
        ['zstd', '-dcq', '--', str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        try:
            with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                text = _extract_pkginfo_from_archive(archive, path)
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
    except (tarfile.TarError, KeyError, OSError, ValueError) as exc:
        stderr = proc.stderr.read().decode(errors='replace') if proc.stderr is not None else ''
        if proc.stderr is not None:
            proc.stderr.close()
        rc = proc.wait()
        if rc != 0 and not (isinstance(exc, tarfile.TarError) and rc == -signal.SIGPIPE):
            raise subprocess.CalledProcessError(rc, proc.args, stderr=stderr) from exc
        raise
    else:
        if proc.stderr is not None:
            proc.stderr.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        return text


def pkginfo(path):
    """Fast-read pkgname and pkgver from .PKGINFO for version comparison.

    Stops as soon as .PKGINFO is read without decompressing or validating
    trailing payload bytes; full-archive integrity is verified before signing
    in scripts/sign-repository.py.
    """
    path = Path(path)
    if path.name.endswith('.zst'):
        if _zstd is not None:
            with _zstd.open(path, 'rb') as stream:
                with tarfile.open(fileobj=stream, mode='r|') as archive:
                    text = _extract_pkginfo_from_archive(archive, path)
        else:
            text = _pkginfo_zstd_subprocess(path)
    else:
        with tarfile.open(path, 'r|*') as archive:
            text = _extract_pkginfo_from_archive(archive, path)
    values = dict(line.split(' = ', 1) for line in text.splitlines() if ' = ' in line and not line.startswith('#'))
    return values['pkgname'], values['pkgver']


def packages(source):
    source = Path(source)
    if source.is_dir():
        found = {}
        for path in sorted(source.iterdir()):
            if '.pkg.tar.' in path.name and not path.name.endswith('.sig'):
                name, version = pkginfo(path)
                if name in found:
                    raise ValueError(f'{name} appears twice')
                with path.open('rb') as archive:
                    found[name] = version, hashlib.file_digest(archive, 'sha256').hexdigest()
        return found
    return database_packages(source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--old', required=True, help='previous database or package directory')
    parser.add_argument('--new', required=True, help='candidate database or package directory')
    parser.add_argument('--allow-downgrade', action='store_true')
    parser.add_argument('--changes-output', type=Path,
                        help='write the number of changed, added and removed packages here')
    args = parser.parse_args()
    before, after = packages(args.old), packages(args.new)
    old = {name: row[0] for name, row in before.items()}
    new = {name: row[0] for name, row in after.items()}
    # Even an approved rollback cannot deliver different bytes at equal version.
    reused = sorted(name for name in old.keys() & new.keys()
                    if lib.alpm_vercmp(old[name], new[name]) == 0 and before[name][1] != after[name][1])
    for name in reused:
        print(f'REBUILD {name} {old[name]} -> {new[name]} '
              f'SHA256 {before[name][1]} -> {after[name][1]}', file=sys.stderr)
    if reused:
        raise SystemExit('Pacman would skip changed packages. Bump pkgver or pkgrel, or reuse the published archives.')
    downgraded, removed, added = lib.regressions(old, new, lib.alpm_vercmp)
    changed = sorted(name for name in old.keys() & new.keys() if lib.alpm_vercmp(old[name], new[name]) != 0)
    for name in changed:
        print(f'{name}: {old[name]} -> {new[name]}')
    for name in added:
        print(f'{name}: new at {new[name]}')
    for name in removed:
        print(f'{name}: removed (was {old[name]})')
    if args.changes_output:
        args.changes_output.write_text(f'{len(changed) + len(added) + len(removed)}\n')
    if downgraded:
        for name, before, after in downgraded:
            print(f'DOWNGRADE {name}: {before} -> {after}', file=sys.stderr)
        if not args.allow_downgrade:
            raise SystemExit('The candidate would downgrade installed packages; see above.')
    print(f'{len(changed)} changed, {len(added)} added, {len(removed)} removed, {len(downgraded)} downgraded')


if __name__ == '__main__':
    main()
