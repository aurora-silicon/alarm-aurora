# On-demand encrypted swap

Installing `aurora-memory-pager` opts into a different swap policy at the next
boot. Keep the existing zram package installed. The pager suppresses generated
zram0 to prevent double compression and leaves other swap devices alone.
Do not start it by hand while the system is relying on zram.

The daemon selects WKdm, zstd or lz4 according to kernel support. It sets
`vm.page-cluster=0`, `vm.watermark_boost_factor=0` and, with compressed
swap, `vm.swappiness=180`. Swapfiles under `/var/swap/aurora-pager` grow
under pressure. Without an encrypted filesystem, loop and dm-crypt support
are required. If encryption fails or free space is too low, no new swapfile
is added. Keep at least 2 GiB or 10% of the filesystem free, whichever is larger,
in addition to space for swap.

After reboot check `systemctl status aurora-pagerd`, `aurora-pagerd status --json`,
`swapon --show` and `/sys/module/zswap/parameters/compressor`. For rollback,
close memory-intensive apps, wait for the pager to release its files, remove
the package and reboot. Disabling the service alone leaves the generator
override in place. Never delete an active swapfile.
