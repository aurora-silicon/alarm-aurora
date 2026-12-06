# aurora-hibernate

Hibernation (suspend to disk) on Macs whose boot loader gives Linux a fixed hibernation layout:
the M5 MacBook Airs (J813, J815, T8142). aura publishes `/chosen/aura,hibernate-layout`, and the
kernel then offers `disk` in `/sys/power/state`. On every other Mac both units are skipped by their
`ConditionPathExists`, and nothing is set up.

It needs a kernel with `CONFIG_HIBERNATION` and the T8142 hibernation support
(aurora-silicon/linux#4187), and an aura whose Stage 2 publishes the layout (aura#660).

## What it sets up

- **A swap file for the image.** `aurora-hibernate-setup.service` makes `/var/swap/hibernate`
  once: half the memory, in its own btrfs subvolume (snapshots of the root leave it out), NOCOW,
  starting on a kernel page, as the kernel reads the swap header at `resume_offset` pages. It is
  not made when the file system would keep less than 8 GiB free. It is turned on at every boot.
- **The resume target.** The unit writes the swap file's device and offset to
  `/sys/power/resume` and `/sys/power/resume_offset`. These Macs boot without EFI variables, so
  systemd cannot leave `HibernateLocation` for the next boot, and logind offers hibernation
  (`CanHibernate`) only when `resume=` is set. Plasma and GNOME then show Hibernate.
- **`resume=` on the kernel command line.** `/etc/default/grub.d/60-aurora-hibernate.cfg` adds
  `resume=UUID=<root> resume_offset=<pages>`, which `systemd-hibernate-resume` in the initramfs
  reads. Limine (`aurora-limine-update`) and GRUB are refreshed when it changes.
- **Audio off across the hibernation.** A resume from disk starts from a cold boot: the AOP and
  the speaker amps come back unconfigured, and the restored kernel probes the AOP again. Before the
  image is written, `aurora-hibernate-audio.service` stops the speaker daemon and the users'
  PipeWire, then unloads and blocks the internal audio drivers. After the resume it loads them in
  boot order and starts speakerguardd-v2, and audio is on again only once speakerguardd-v2 owns the
  speakers on the same interface as before. Otherwise audio stays off until the next boot. If a
  sound device stays open, the hibernation is refused: a sound card is never unloaded while open.
  The battery charge limit is put back too, as the SMC starts from 0 after the cold boot.
  `systemd-hibernate`, `systemd-hybrid-sleep` and `systemd-suspend-then-hibernate` require the
  unit. Audio is therefore also off during the suspend part of suspend-then-hibernate.

## Settings

`/etc/aurora-hibernate.conf`: `HIBERNATE=no` turns the setup off, and `SWAP_FILE`, `SWAP_SIZE_GIB`
and `MIN_FREE_GIB` change the file. The file is made only once. To change its size, turn it off
(`swapoff /var/swap/hibernate`), delete it, and start `aurora-hibernate-setup.service` again.

## Checking

```
busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanHibernate
journalctl -b -u aurora-hibernate-setup -u aurora-hibernate-audio
```

`CanHibernate` answers `inhibited` rather than `yes` while a program holds a block inhibitor on
sleep (`systemd-inhibit --list`). Plasma then hides Sleep and Hibernate until the lock is released.
