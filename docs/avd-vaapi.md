# AVD VA-API driver

`libva-v4l2-request-avd` packages commit
`bdb86cb5abba9a93e19f2be18f0d92d3bf1773b0` from the `avd-fixes` branch of
Aurora's fork, `aurora-silicon/libva-v4l2_request`. Driver fixes land in that
fork first, so the package is pinned to its commits. It installs:

```text
/usr/lib/dri/v4l2_request_drv_video.so
/usr/lib/dri/aurora_drv_video.so -> v4l2_request_drv_video.so
/usr/lib/dri/aurora-agx_drv_video.so -> v4l2_request_drv_video.so
```

The aliases match Aurora's render-node driver names (`aurora` for `drm/asahi`
and `aurora-agx` for `drm/aurora`), so libva's
normal discovery selects the driver. No global `LIBVA_DRIVER_NAME`, browser
preference, firmware, permission change, or sandbox exception is installed.
The package also ships `/usr/lib/environment.d/60-aurora-vaapi.conf` and
`/etc/profile.d/aurora-vaapi.sh` setting `GST_VA_ALL_DRIVERS=1` (preserving any
explicit user value) so GStreamer's `gst-plugin-va` accepts the `v4l2_request`
driver alongside Intel/AMD/NVIDIA drivers.

Validate the installed package with `env -u LIBVA_DRIVER_NAME vainfo --display
drm`, then compare `ffmpeg -hwaccel vaapi` frame MD5 output with software for
licensed H.264, HEVC, VP9 and AV1 clips. Run mpv muted with both `--hwdec=vaapi`
and `--hwdec=vaapi-copy`. Native Firefox must use its normal RDD sandbox;
capture `about:support` and
`MOZ_LOG=PlatformDecoderModule:5,FFmpegVideo:5`. A software fallback or sandbox
denial is not a hardware pass. Keep bounded kernel logs and repeat `vainfo`
after seek, close and reopen tests.

## Firefox

Firefox's RDD sandbox does not admit the media controller node and the four
media/request ioctls that libva-v4l2-request needs, and it rejects `sysinfo`,
without which Mesa's zink driver cannot create the GBM device behind VA-API
DMABuf surfaces, so stock Firefox decodes in software. `packages/firefox` is
Arch Linux ARM's `extra/firefox` recipe with `rdd-v4l2-request.patch` (Mozilla
bug 2080696 plus the RDD `sysinfo` patch), imported by
`scripts/import-alarm-firefox.py`; its `pkgrel` gets a `.2` so it replaces
ALARM's build. The build carries no Google API key (Arch's is for Arch Linux
only). The recipe is marked `# aurora-builder: heavy`: it builds only when a
manual `packages.yml` run names it. `.github/workflows/track-firefox.yml`
imports ALARM's newest recipe every two hours, builds it on a proposal branch
and merges it once the build passed (`TRACK_FIREFOX=false` /
`AUTO_MERGE_FIREFOX=false` turn that off).

## Chromium

Arch Linux ARM's stock `extra/chromium` PKGBUILD compiles aarch64 with
`use_vaapi=false` and `use_v4l2_codec=true`. Shipped without flags it falls
back to software decode (0 AVD interrupts); forcing Chromium's native
`V4L2VideoDecoder` drops frames on H.264/AV1 and hangs/resets AVD firmware on
HEVC.

`packages/chromium` imports ALARM's `extra/chromium` recipe via
`scripts/import-alarm-chromium.py` with `use_vaapi=true` and
`use_v4l2_codec=false` (keeping `use_av1_hw_decoder=true` and clearing Arch's
Google API key), marked `# aurora-builder: heavy` (manual dispatch on
30/32-core arm64 runners). `aurora-system-fixes` ships
`/etc/chromium-flags.conf` (read by `chromium-launcher` before
`~/.config/chromium-flags.conf`) setting
`--enable-features=AcceleratedVideoEncoder,AcceleratedVideoDecodeLinuxGL,ChromeOSHWVBREncoding,VaapiIgnoreDriverChecks`
so VA-API hardware encode and Vulkan/WebGPU VA-API decode work out of the box.
Until ALARM flips `use_vaapi=true` on aarch64, Flathub `org.chromium.Chromium`
(via `aurora-flatpak-gl`) also decodes H.264, HEVC, VP9, AV1, 4K and 4K HDR10
on AVD without an Aurora Chromium build.
