# aurora-diag

`aurora-diag` is the bring-up and regression tool for Aurora on Apple
silicon. It lists sensors, clocks, hardware blocks, services and the GPU
APIs, says what works and what does not, and has `check`, `snapshot`,
`diff` and `report` commands for comparing kernels. `status` sums up
the kernel, fleet tag, boot chain and firmware versions, each block
reported against working, the GPU APIs and services. `report` removes
host and user names, MAC and IP addresses, serials, Wi-Fi names and
UUIDs, and writes its files mode 0600. `aurora-panic-log`
prints the last panic iBoot kept for the next OS and any kdump crash
dumps. Source: https://github.com/aurora-silicon/aurora-diag (MIT).

The package is installed by default through `aurora-system-fixes`, so
every Arch Linux ARM and Omarchy Aurora image and upgraded system has
`aurora-help` (one command to write a redacted support report to attach
to a question or bug report) and `aurora-diag`. It needs only `python`;
the dashboard uses `python-textual` and some sections read `vulkaninfo`,
`eglinfo`/`glxinfo`, `wayland-info`, `amixer`, `iw`, `smartctl`,
`bluetoothctl` and `gdbus` when present. These remain optional
dependencies.

Fedora (`aurora-platform-core`), Debian/Ubuntu (`aurora-system-fixes`)
and NixOS (`aurora.diag.enable`, default `true`) also install this tool
by default and run the same `make check` suite during the build.

## Updating the pin

`sources.json` pins the commit, version and SHA-256 of the GitHub
archive. To move to a new commit, set `commit`, `version`, `source_url`,
`archive_root` and `sha256` there, then set `_commit`, `pkgver` and
`sha256sums` in `packages/aurora-diag/PKGBUILD`. Increment `pkgrel` when
`pkgver` stays the same and reset it to 1 for a new version. The hash is that of
`https://codeload.github.com/aurora-silicon/aurora-diag/tar.gz/<commit>`.
`tests/test_pins.py` checks that the PKGBUILD and the pin agree.
