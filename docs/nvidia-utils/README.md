# Restore the ARM64 RMAPI library in nvidia-utils

The signed Arch Linux ARM extra package `nvidia-utils 620.85.02-1` omits
`libnvidia-rmapi-tegra.so.620.85.02`. Five shipped ELF objects require it,
including `libnvidia-glsi` on the EGL and GLX load path. A local driver
installation can mask this failure. See [#644](https://github.com/aurora-silicon/alarm-aurora/issues/644).

## Patch the provider

The [recipe patch](nvidia-utils.patch) targets the
[Arch recipe at 488b04257461](https://gitlab.archlinux.org/archlinux/packaging/packages/nvidia-utils/-/commit/488b04257461adbe10876e3b3134c52f864e7913).
It installs the library from the existing NVIDIA archive on AArch64.
The recipe's `create_links` supplies the unversioned link. The Aurora
DKMS package already depends on `nvidia-utils` at the matching driver
version. Keeping both paths in that package avoids an ownership conflict.

From a clean checkout of that recipe, run the following with the path
to this directory as `fix`.

    patch --dry-run --fuzz=0 -p1 < "$fix/nvidia-utils.patch"
    patch --fuzz=0 -p1 < "$fix/nvidia-utils.patch"

The proposed release is 620.85.02-2. Recheck the release number and
actual builder recipe before use. The Arch Linux ARM build metadata
records a different recipe digest. Rebuild the split packages on both
architectures and check that the x86_64 payload is unchanged.

## Check the ARM package before installation

Run the [checker](check-rmapi.sh) with Bash, GNU binutils and coreutils
against a trusted staging root or an unpacked, signature-verified package.
Use a fresh directory so local files cannot satisfy missing dependencies.

    bash "$fix/check-rmapi.sh" /path/to/nvidia-utils-root 620.85.02

The signed 620.85.02-1 package fails with a missing provider. In the
patched ARM64 split the provider resolves all 73 distinct RMAPI imports
across the five consumers. Its SHA-256 is
`9900e6fc12d27437cfae2c78002734d2bbf1285d2d8a7c5ea3c3bd006cdd461c`.
Only the versioned library and its link should be added.

The checker reads ELF metadata without running any target code. This
repository does not publish the Arch package. Verify a signed Arch Linux
ARM rebuild, package ownership and runtime EGL and GLX library mappings
before declaring the desktop upgrade fixed.
