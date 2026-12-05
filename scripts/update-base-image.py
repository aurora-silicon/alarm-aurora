#!/usr/bin/env python3
"""Verify and refresh images/base.json against the signed upstream ALARM rootfs.

Downloads the upstream ArchLinuxARM-aarch64-latest.tar.gz and its detached
signature, verifies the signature against keys/archlinuxarm-build-system.asc
and the recorded signing_fingerprint, and updates sha256 and bytes in
images/base.json (or exits non-zero under --check if an update is available).
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True


def _download(url, target, *, opener=urllib.request.urlopen):
    pending = target.with_name(target.name + '.download')
    with opener(url, timeout=180) as source, pending.open('wb') as dest:
        shutil.copyfileobj(source, dest)
    pending.rename(target)


def verify_signature(archive, signature, keyring_path, fingerprint, *, runner=subprocess.run):
    with tempfile.TemporaryDirectory() as home:
        gpg = ['gpg', '--no-options', '--homedir', home, '--batch']
        runner(gpg + ['--import', str(keyring_path)], check=True, capture_output=True, text=True)
        result = runner(
            gpg + ['--status-fd', '1', '--verify', str(signature), str(archive)],
            check=True,
            capture_output=True,
            text=True,
        )
        if '[GNUPG:] VALIDSIG ' + fingerprint not in result.stdout:
            raise ValueError(f'ALARM root filesystem signer mismatch (expected {fingerprint})')


def compute_lock(lock, keyring_path, *, opener=urllib.request.urlopen, runner=subprocess.run):
    with tempfile.TemporaryDirectory() as work:
        work_dir = Path(work)
        archive = work_dir / 'ArchLinuxARM-aarch64.tar.gz'
        signature = work_dir / 'ArchLinuxARM-aarch64.tar.gz.sig'
        _download(lock['url'], archive, opener=opener)
        _download(lock['signature_url'], signature, opener=opener)
        verify_signature(archive, signature, keyring_path, lock['signing_fingerprint'], runner=runner)
        with archive.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        size = archive.stat().st_size
    updated = dict(lock)
    updated['sha256'] = digest
    updated['bytes'] = size
    return updated


def refresh_base_lock(root, *, check=False, opener=urllib.request.urlopen, runner=subprocess.run):
    root = Path(root)
    lock_path = root / 'images/base.json'
    keyring_path = root / 'keys/archlinuxarm-build-system.asc'
    current = json.loads(lock_path.read_text())
    updated = compute_lock(current, keyring_path, opener=opener, runner=runner)
    changed = updated != current
    if changed and not check:
        tmp = lock_path.with_name(lock_path.name + '.tmp')
        tmp.write_text(json.dumps(updated, indent=2) + '\n')
        tmp.replace(lock_path)
    return changed, updated


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true',
                        help='Verify upstream image and exit 1 if images/base.json is out of date')
    args = parser.parse_args(argv)
    changed, updated = refresh_base_lock(ROOT, check=args.check)
    if not changed:
        print(f'images/base.json is current (sha256={updated["sha256"]}, bytes={updated["bytes"]})')
        return
    if args.check:
        print(f'images/base.json is out of date (upstream sha256={updated["sha256"]}, bytes={updated["bytes"]})',
              file=sys.stderr)
        raise SystemExit(1)
    print(f'Updated images/base.json (sha256={updated["sha256"]}, bytes={updated["bytes"]})')


if __name__ == '__main__':
    main()
