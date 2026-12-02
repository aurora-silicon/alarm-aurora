#!/usr/bin/env bash
set -euo pipefail

package=${1:?package required}
case "$package" in
  mesa-aurora|linux-aurora|aura) ;;
  *) exit 2 ;;
esac

disk=/var/lib/aurora-ci
mountpoint -q "$disk"
test -w "$disk/ccache"
test "$(uname -m)" = aarch64
test "$(nproc)" = 32
test "$(podman info --format '{{.Host.Security.Rootless}}')" = true

base_cache="$disk/toolchains/alarm-base"
sources="$disk/toolchains/alarm-sources"
pacman_cache="$disk/toolchains/alarm-pacman"
alarm_ccache="$disk/toolchains/alarm-ccache"
rustup_cache="$disk/toolchains/alarm-rustup"
cargo_cache="$disk/toolchains/alarm-cargo"
mkdir -p "$base_cache" "$sources" "$pacman_cache" "$alarm_ccache" "$rustup_cache" "$cargo_cache" cache/base
find "$pacman_cache" -maxdepth 1 -type f -name '*.pkg.tar.*' -atime +7 -delete

base_archive=cache/base/ArchLinuxARM-aarch64.tar.gz
base_sig=cache/base/ArchLinuxARM-aarch64.tar.gz.sig
base_sha=$(python3 -c 'import json; print(json.load(open("images/base.json"))["sha256"])')

if [[ ! -f "$base_archive" && -f "$base_cache/ArchLinuxARM-aarch64.tar.gz" && -f "$base_cache/ArchLinuxARM-aarch64.tar.gz.sig" ]]; then
  if [[ $(sha256sum "$base_cache/ArchLinuxARM-aarch64.tar.gz" | cut -d' ' -f1) == "$base_sha" ]]; then
    cp -f "$base_cache/ArchLinuxARM-aarch64.tar.gz" "$base_archive"
    cp -f "$base_cache/ArchLinuxARM-aarch64.tar.gz.sig" "$base_sig"
  fi
fi

python3 scripts/fetch-base.py

if [[ ! -f "$base_cache/ArchLinuxARM-aarch64.tar.gz" ]] || \
   [[ $(sha256sum "$base_cache/ArchLinuxARM-aarch64.tar.gz" | cut -d' ' -f1) != "$base_sha" ]]; then
  cp -f "$base_archive" "$base_cache/ArchLinuxARM-aarch64.tar.gz.tmp"
  cp -f "$base_sig" "$base_cache/ArchLinuxARM-aarch64.tar.gz.sig.tmp"
  mv -f "$base_cache/ArchLinuxARM-aarch64.tar.gz.tmp" "$base_cache/ArchLinuxARM-aarch64.tar.gz"
  mv -f "$base_cache/ArchLinuxARM-aarch64.tar.gz.sig.tmp" "$base_cache/ArchLinuxARM-aarch64.tar.gz.sig"
fi

image="localhost/aurora-alarm-base:${base_sha:0:16}"
if ! podman image exists "$image"; then
  # Rootless podman cannot create device nodes during import; strip dev/* and devices.
  python3 - "$base_archive" <<'PY' | TMPDIR="${RUNNER_TEMP:?runner temporary directory required}" podman import - "$image"
import sys
import tarfile

with tarfile.open(sys.argv[1], 'r:gz') as src, tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as dst:
    for member in src:
        name = member.name.lstrip('./')
        if name.startswith('dev/') or member.isdev():
            continue
        dst.addfile(member, src.extractfile(member) if member.isfile() else None)
PY
fi

podman run --rm --security-opt=no-new-privileges \
  --http-proxy=false --platform linux/arm64 \
  -v "$PWD:/src" -w /src \
  -v "$alarm_ccache:/alarm-ccache" \
  -v "$sources:/alarm-sources" \
  -v "$pacman_cache:/var/cache/pacman/pkg" \
  -v "$rustup_cache:/alarm-rustup" \
  -v "$cargo_cache:/alarm-cargo" \
  -e OMARCHY_BUILD_JOBS=32 \
  -e MAKEFLAGS=-j32 \
  -e CCACHE_DIR=/alarm-ccache \
  -e CCACHE_BASEDIR=/tmp/package-build \
  -e CCACHE_COMPILERCHECK=content \
  -e CCACHE_NAMESPACE=alarm-pkg \
  -e CCACHE_MAXSIZE=12G \
  -e SRCDEST=/alarm-sources \
  -e RUSTUP_HOME=/alarm-rustup \
  -e CARGO_HOME=/alarm-cargo \
  "$image" /bin/bash -euo pipefail -c '
    package=$1
    pacman-key --init
    pacman-key --populate archlinuxarm
    attempt=1
    while true; do
      if (( attempt > 1 )); then flags=-Syyu; else flags=-Syu; fi
      if pacman "$flags" --noconfirm --needed base-devel git python ccache; then
        break
      fi
      (( attempt++ < 3 ))
      sleep 15
    done
    sed -i "s/^#\(en_US\.UTF-8 UTF-8\)/\1/" /etc/locale.gen
    grep -q "^en_US\.UTF-8 UTF-8" /etc/locale.gen
    locale-gen

    mkdir -p /etc/makepkg.conf.d
    printf "MAKEFLAGS=\"-j32\"\n" > /etc/makepkg.conf.d/aurora-ci.conf

    id builder >/dev/null 2>&1 || useradd -m builder
    mkdir -p /tmp/package-build
    cp -a "/src/packages/$package/." /tmp/package-build/
    chown -R builder:builder /tmp/package-build

    find /alarm-sources -mindepth 1 -maxdepth 1 -mtime +14 -exec rm -rf -- {} +
    chown builder:builder /alarm-sources /alarm-ccache /alarm-rustup /alarm-cargo

    cd /tmp/package-build
    # Install build dependencies as root so makepkg needs no setuid sudo under no-new-privileges.
    mapfile -t deps < <(
      runuser -u builder -- makepkg --printsrcinfo | awk "
        /^[[:space:]]*pkgname[[:space:]]*=/ { in_pkg = 1 }
        /^[[:space:]]*(makedepends|checkdepends)[[:space:]]*=/ {
          sub(/^[^=]*=[[:space:]]*/, \"\")
          print
        }
        !in_pkg && /^[[:space:]]*depends[[:space:]]*=/ {
          sub(/^[^=]*=[[:space:]]*/, \"\")
          print
        }
      " | sort -u
    )
    if (( ${#deps[@]} > 0 )); then
      attempt=1
      while true; do
        if (( attempt > 1 )); then pacman -Syy --noconfirm; fi
        if pacman -S --noconfirm --needed --asdeps "${deps[@]}"; then
          break
        fi
        (( attempt++ < 3 ))
        sleep 15
      done
    fi

    mkdir -p /tmp/ccache-wrappers
    for compiler in cc c++ gcc g++ clang clang++; do
      ln -sf /usr/bin/ccache "/tmp/ccache-wrappers/$compiler"
    done

    printf "Building %s for ALARM with %s jobs\n" "$package" "$OMARCHY_BUILD_JOBS"
    runuser -u builder -- env \
      PATH="/tmp/ccache-wrappers:$PATH" \
      OMARCHY_BUILD_JOBS="$OMARCHY_BUILD_JOBS" \
      MAKEFLAGS="$MAKEFLAGS" \
      CCACHE_DIR="$CCACHE_DIR" \
      CCACHE_BASEDIR="$CCACHE_BASEDIR" \
      CCACHE_COMPILERCHECK="$CCACHE_COMPILERCHECK" \
      CCACHE_NAMESPACE="$CCACHE_NAMESPACE" \
      CCACHE_MAXSIZE="$CCACHE_MAXSIZE" \
      CCACHE_STATSLOG=/tmp/aurora-ccache-stats \
      SRCDEST="$SRCDEST" \
      RUSTUP_HOME="$RUSTUP_HOME" \
      CARGO_HOME="$CARGO_HOME" \
      makepkg --noconfirm
    runuser -u builder -- env \
      CCACHE_DIR="$CCACHE_DIR" \
      CCACHE_STATSLOG=/tmp/aurora-ccache-stats \
      ccache --show-log-stats || true

    mkdir -p /src/out/packages
    for archive in ./*.pkg.tar.*; do
      name=${archive##*/}
      cp "$archive" "/src/out/packages/${name//:/_}"
    done

    if [[ $package == linux-aurora ]]; then
      for cfg in /tmp/package-build/src/linux-*/build/base/.config; do
        [[ -f $cfg ]] || continue
        rel=${cfg#/tmp/package-build/}
        target="/src/out/container/tmp/package-build/$rel"
        mkdir -p "$(dirname "$target")"
        cp "$cfg" "$target"
      done
    fi

    if [[ $package == mesa-aurora ]]; then
      /bin/bash /src/scripts/test-graphics-upgrade /tmp/package-build
    fi
  ' build "$package"
