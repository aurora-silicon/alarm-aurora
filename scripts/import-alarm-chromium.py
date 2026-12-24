#!/usr/bin/env python3
"""Import Arch Linux ARM's Chromium recipe into packages/chromium with Aurora's changes.

The recipe is archlinuxarm/PKGBUILDs extra/chromium at the newest commit that
touched it, with these PKGBUILD edits (see `edit_pkgbuild`):

- flip use_vaapi=false to use_vaapi=true and use_v4l2_codec=true to
  use_v4l2_codec=false on aarch64 so Chromium decodes H.264, HEVC, VP9 and AV1
  on Apple AVD via libva-v4l2-request instead of stalling/resetting AVD in
  Chromium's native V4L2 stateless decoder;
- pkgrel N becomes N.1, so the rebuild replaces ALARM's chromium N;
- arch is ('aarch64') (the native builder's CARCH);
- Arch's Google API key is for Arch Linux only, so it is cleared;
- marked `# aurora-builder: heavy` (manual dispatch on 30/32-core arm64 runners).
"""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages' / 'chromium'
UPSTREAM = 'archlinuxarm/PKGBUILDs'
PATH = 'extra/chromium'
KEEP = ('PKGBUILD', 'LICENSE')
SUBREL = 1


def once(text, pattern, replacement, what):
    if len(re.findall(pattern, text, flags=re.M)) != 1:
        raise SystemExit(f'PKGBUILD: {what}: expected exactly one match for {pattern!r}')
    return re.sub(pattern, replacement, text, count=1, flags=re.M)


def array(text, name):
    match = re.search(rf'^{name}=\((.*?)\)$', text, re.M | re.S)
    if not match:
        raise SystemExit(f'PKGBUILD: no {name} array')
    return match


def local_sources(text):
    """File names of the source array entries that are not URLs, in order."""
    pkgname = re.search(r'^pkgname=(\S+)$', text, re.M)
    if not pkgname:
        raise SystemExit('PKGBUILD: no pkgname')
    names = []
    for line in array(text, 'source')[1].splitlines():
        entry = line.split('#', 1)[0].strip().strip('\'"')
        if not entry or '://' in entry:
            continue
        entry = entry.split('::', 1)[0]
        entry = entry.replace('${pkgname}', pkgname[1]).replace('$pkgname', pkgname[1])
        if not re.fullmatch(r'[A-Za-z0-9._+-]+', entry):
            raise SystemExit(f'PKGBUILD: cannot resolve local source {entry!r}')
        names.append(entry)
    return names


def edit_pkgbuild(text, commit):
    ver_match = re.search(r'^pkgver=(\S+)$', text, re.M)
    if not ver_match:
        raise SystemExit('PKGBUILD: no pkgver')
    text = once(text, r'^pkgrel=(\d+)$', rf'pkgrel=\g<1>.{SUBREL}', 'pkgrel')
    text = once(text, r"^arch=\('x86_64'\)$", "arch=('aarch64')", 'arch')
    text = once(text, r'^_google_api_key=\S+$', '_google_api_key=', 'Google API key')
    text = once(
        text,
        r"^(\s*)'use_vaapi=false'\n(\s*)'use_v4l2_codec=true'$",
        r"\g<1>'use_vaapi=true'\n\g<2>'use_v4l2_codec=false'",
        'VA-API / V4L2 GN flags',
    )
    header = (
        '# aurora-builder: heavy\n'
        '# Aurora Silicon: Arch Linux ARM\'s chromium recipe (archlinuxarm/PKGBUILDs\n'
        f'# {PATH} at {commit[:12]}), imported by scripts/import-alarm-chromium.py;\n'
        '# edit that script, not this file.\n'
    )
    return header + text


def api(path):
    request = urllib.request.Request(
        f'https://api.github.com/{path}',
        headers={'Accept': 'application/vnd.github+json'},
    )
    try:
        token = subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True).stdout.strip()
    except FileNotFoundError:
        token = ''
    if token:
        request.add_header('Authorization', f'Bearer {token}')
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--commit', help='archlinuxarm/PKGBUILDs commit (default: newest touching extra/chromium)')
    parser.add_argument('--check', action='store_true', help='fail if packages/chromium differs instead of writing')
    args = parser.parse_args()
    commit = args.commit or api(f'repos/{UPSTREAM}/commits?path={PATH}&per_page=1')[0]['sha']

    def fetch(name):
        return base64.b64decode(api(f'repos/{UPSTREAM}/contents/{PATH}/{name}?ref={commit}')['content'])

    recipe = fetch('PKGBUILD').decode()
    wanted = {'PKGBUILD': edit_pkgbuild(recipe, commit).encode()}
    for name in KEEP[1:] + tuple(n for n in local_sources(recipe) if n not in KEEP):
        wanted[name] = fetch(name)

    present = {p.name: p.read_bytes() for p in PACKAGE.iterdir() if p.is_file()} if PACKAGE.exists() else {}
    if args.check:
        if present != wanted:
            raise SystemExit('packages/chromium is not the import of ' + commit[:12])
        print(f'packages/chromium matches {UPSTREAM} {commit[:12]}')
        return
    PACKAGE.mkdir(parents=True, exist_ok=True)
    for name in set(present) - set(wanted):
        (PACKAGE / name).unlink()
    for name, data in wanted.items():
        if present.get(name) != data:
            (PACKAGE / name).write_bytes(data)
    version = re.search(r'^pkgver=(\S+)$', wanted['PKGBUILD'].decode(), re.M)[1]
    print(f'Imported Chromium {version} from {UPSTREAM} {commit[:12]}')


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    main()
