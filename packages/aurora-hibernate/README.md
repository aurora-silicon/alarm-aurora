# aurora-hibernate

Hibernation (suspend to disk) on Macs whose boot loader gives Linux a fixed hibernation layout.
aura publishes `/chosen/aura,hibernate-layout` on T6040 and T8142 (the M5 MacBook Airs J813 and
J815, the M5 MacBook Pro J704), and a kernel with hibernation support for the chip then offers
`disk` in `/sys/power/state`. Without both, nothing is set up; an image left from before is still made
invalid (below).

It needs a kernel with `CONFIG_HIBERNATION` and `CONFIG_APPLE_AURA_HIBERNATE` (T8142:
aurora-silicon/linux#4187), and an aura whose Stage 2 publishes the layout (aura#653, aura#660).

## What it sets up

- **A swap file for the image.** `aurora-hibernate-setup.service` makes `/var/swap/hibernate`
  once: half the memory, in its own btrfs subvolume (snapshots of the root leave it out), NOCOW,
  starting on a kernel page, as the kernel reads the swap header at `resume_offset` pages. It is
  not made when the file system would keep less than 8 GiB free, nor in an existing `/var/swap`
  that is a plain directory. It is turned on at every boot with the kernel's automatic priority,
  behind any swap with a priority of its own (zram).
- **Encryption.** On an encrypted root, the file must be on an encrypted device too, or nothing
  is set up: the image holds all of memory, the disk keys included.
- **`resume=` on the kernel command line.** `/etc/default/grub.d/60-aurora-hibernate.cfg` adds
  `resume=UUID=<file system> resume_offset=<pages>`, which `systemd-hibernate-resume` in the
  initramfs reads. Limine (`aurora-limine-update`) and GRUB are refreshed when it changes, and
  again at any boot whose boot loader configuration lacks the words.
- **The resume target, last.** Only once the next boot is known to carry those words, the unit
  writes the file's device and offset to `/sys/power/resume` and `/sys/power/resume_offset`.
  These Macs boot without EFI variables, so systemd cannot leave `HibernateLocation` for the next
  boot, and logind offers hibernation (`CanHibernate`) only when `resume=` is set. Plasma and
  GNOME then show Hibernate. An image the next boot would not find is never written: when the
  boot loader does not take the words, nothing is offered and the unit fails. The drop-in stays, so
  the boot loader's next update adds them. What counts is what the next boot starts by default:
  - Limine: the default entry of `limine.conf`. A kernel image that has its command line inside (a
    UKI) is asked with `bootctl kernel-inspect`.
  - GRUB: the first entry of `grub.cfg` when the menu starts that one, else every kernel of this
    system, as the default can be a saved entry. With `GRUB_DEFAULT=saved` and two kernels installed,
    hibernation is therefore not offered.
  - While the move from GRUB to Limine is pending: both.
  - Any other boot loader: this boot's command line. A `grub.cfg` left from before does not count when
    GRUB did not start this Mac (no `BOOT_IMAGE=` on the command line).
- **The same kernel.** Only the kernel that wrote an image can restore it. When the next boot
  starts another one, because of a kernel update or because the previous kernel was picked in the
  boot menu, hibernation is not offered until a restart. A pacman hook (`zz-aurora-hibernate.hook`)
  looks after every kernel update, so a closed lid sleeps meanwhile. `aurora-hibernate-mounts.service`
  looks again right before the image is written and refuses the hibernation. With a boot loader that
  is not Aurora's this cannot be checked.
- **`/boot` and the ESP unmounted across the hibernation.** The resume boot's initramfs runs
  before the image is restored, and on an Aurora image `aurora-initrd-root` mounts the Boot
  partition read-write to find the disk key. `aurora-hibernate-mounts.service` unmounts every file
  system at or below `/boot` and `/efi` before the image is written and mounts them again after
  the resume. If one is busy, the hibernation is refused.
- **No old image.** A boot that did not resume the image, for example with an older kernel picked in
  the boot menu, writes to the disk that the image remembers. A later boot must not restore it, so
  `aurora-hibernate-setup.service` makes it invalid at every boot, with any kernel and boot loader.
- **Audio off across the hibernation.** A resume from disk starts from a cold boot: the AOP and
  the speaker amps come back unconfigured, and the restored kernel probes the AOP again.
  `aurora-hibernate-audio.service` runs after speakerguardd-v2's own sleep hook
  (`speakerguardd-v2-sleep.service`, which unlinks the amps and stops the daemon). It stops the
  users' PipeWire, then unloads and blocks the internal audio drivers. After the resume, and
  before that sleep hook's wake, it loads what it unloaded in boot order, once the buses they sit
  on (the AOP, the I2C controller) are back. Where speakerguardd-v2 ran, audio is on again only
  once it owns the speakers on the same interface as before; otherwise audio stays off until the
  next boot. Where no speaker daemon ran, the drivers come back at the kernel's floor, as at boot.
  If a sound device stays open, the hibernation is refused: a sound card is never unloaded while
  open. The battery charge limit is put back too, as the SMC starts from 0 after the cold boot.
  `systemd-hibernate`, `systemd-hybrid-sleep` and `systemd-suspend-then-hibernate` require both
  units. Audio is therefore also off during the suspend part of suspend-then-hibernate.

## Settings

`/etc/aurora-hibernate.conf`: `SWAP_FILE`, `SWAP_SIZE_GIB` and `MIN_FREE_GIB` change the file. The
file is made only once. To change its size, turn it off (`swapoff /var/swap/hibernate`), delete it,
and start `aurora-hibernate-setup.service` again.

## Turning it off

`HIBERNATE=no` in `/etc/aurora-hibernate.conf`, then `systemctl restart aurora-hibernate-setup`
(or the next boot): the resume target, the drop-in and the boot loader's `resume=` words go, and
the swap file is turned off but kept. Removing the package does the same and also deletes the
swap file and the subvolume it made.

## Checking

```
busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanHibernate
journalctl -b -u aurora-hibernate-setup -u aurora-hibernate-mounts -u aurora-hibernate-audio
```

`CanHibernate` answers `inhibited` rather than `yes` while a program holds a block inhibitor on
sleep (`systemd-inhibit --list`). Plasma then hides Sleep and Hibernate until the lock is released.
