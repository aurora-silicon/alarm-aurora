# Restore the ARM64 RMAPI library in nvidia-utils

The signed Arch Linux ARM extra package `nvidia-utils 620.85.02-1` omits
`libnvidia-rmapi-tegra.so.620.85.02`. Five shipped ELF objects require it,
including `libnvidia-glsi` on the EGL and GLX load path. A local driver
installation can mask this failure. See [#644](https://github.com/aurora-silicon/alarm-aurora/issues/644).

## Identify the builder input

Verify the archive and detached signature with the
[Arch Linux ARM build key](https://archlinuxarm.org/about/package-signing)
before unpacking it into an empty directory. Keep the metadata files.
Compare the recipe as it reached makepkg, including any builder edits.

    python3 check_builder.py /path/to/nvidia-utils-root /path/to/PKGBUILD

This reads package metadata without sourcing the recipe. It checks the
package, base, architecture and version in both metadata files and compares
the recipe bytes with the SHA-256 recorded in `.BUILDINFO`. The checker
does not authenticate an archive or evaluate the contents of a recipe.

For the signed ARM64 620.85.02-1 archive with SHA-256
`0defec62de4f7f14be55f073e6d019d54248b5f2efa06257ac74a7c9f374e777`,
the recorded recipe hash is
`870bd637ca422acb89eb8591f1feaef5a792166c1d060cc2d0e220a76e5cb5db`.
The Arch recipe below hashes to
`8d0b4219c96157b6593c238e90560e7bf700b9cb076b488edb5c38ae11fd2bd1`.
The check rejects that pair. The [former ARM override](https://github.com/archlinuxarm/PKGBUILDs/commit/2074f42003c0ce6e5368080f571d4308b8b916ad)
was removed before this build. Obtain the builder input and review the
difference before porting the patch. Repeat the check with the new signed
package and its own recipe.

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

## Existing installations

Audit all package destinations with pacman before installation. Even an
identical unowned file blocks the transaction. On the affected J773g the
four versioned GSP and microcode files and the EGL vendor manifest matched
the payload. The GBM link and Vulkan manifest pointed into a local driver
installation. Other machines may have different conflicts.

In a maintenance window with an independent recovery path, stop the
graphics clients and verify the backup first. Preserve the original files,
link targets, numeric owners, modes, timestamps and parent directories.
Move only previously verified unowned entries aside on the same filesystem.
Abort if ownership or contents have changed. Run the normal signed package
transaction without overwrite flags. Check package ownership and integrity,
then verify actual library mappings and display output in a fresh session.
A local loader search path can still select the previous driver.

For rollback, reverse the package transaction before restoring the originals.
Package removal may prune empty parents. Verify each parent and recreate
missing directories from recorded metadata. Refuse a redirected parent or
an occupied destination, including dangling links, before restoring any file.
