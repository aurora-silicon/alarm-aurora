#!/bin/bash
# Inspect the staged nvidia-utils package root without executing target binaries.
set -euo pipefail
export LC_ALL=C
root=${1:?usage: check-rmapi.sh PACKAGE_ROOT DRIVER_VERSION}
version=${2:?missing driver version}
cd "$root/usr/lib"
provider=libnvidia-rmapi-tegra.so.$version
consumers=(libnvidia-{glcore,eglcore,glsi,vksc-core}.so."$version" xorg/modules/drivers/nvidia_drv.so)
for p in "${consumers[@]}"; do
    readelf -h "$p" | grep -E "Machine: +AArch64" >/dev/null
    readelf -d "$p" | grep -F '(NEEDED)' | grep -F "[$provider]" >/dev/null
done
test -f "$provider" && test ! -L "$provider" || { echo "Missing regular file $provider" >&2; exit 1; }
test "$(readlink libnvidia-rmapi-tegra.so)" = "$provider"
readelf -h "$provider" | grep -E 'Machine: +AArch64' >/dev/null
readelf -d "$provider" | grep -F '(SONAME)' | grep -F "[$provider]" >/dev/null
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
nm -D --defined-only "$provider" | awk '$NF ~ /^_nv[0-9]+rmt$/ {print $NF}' | sort -u >"$tmp/provides"
nm -D --undefined-only "${consumers[@]}" | awk '$NF ~ /^_nv[0-9]+rmt$/ {print $NF}' | sort -u >"$tmp/requires"
test -s "$tmp/requires"
comm -23 "$tmp/requires" "$tmp/provides" >"$tmp/missing"
if test -s "$tmp/missing"; then cat "$tmp/missing" >&2; exit 1; fi
echo "$provider supplies all $(wc -l <"$tmp/requires") RMAPI imports across ${#consumers[@]} consumers"
