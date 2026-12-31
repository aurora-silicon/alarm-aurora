import configparser
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages/aurora-hibernate'
LAYOUT = 'ConditionPathExists=/proc/device-tree/chosen/aura,hibernate-layout'
UUID = '0a1b2c3d-1111-2222-3333-444455556666'
PLAIN = f'root=UUID={UUID} rw'
WORDS = f'resume=UUID={UUID} resume_offset=1050944'
RUNNING, OTHER = '#1 SMP PREEMPT_DYNAMIC Thu, 31 Dec 2026 05:59:36 +0000', '#1 SMP PREEMPT_DYNAMIC Fri, 01 Jan 2027 07:00:00 +0000'
UNITS = ('aurora-hibernate-setup.service', 'aurora-hibernate-audio.service', 'aurora-hibernate-mounts.service')


def ini(path):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    parser.read_string(path.read_text())
    return parser


def banner(build, release='7.4.0-test'):
    """The kernel's linux_banner, which /proc/version shows."""
    return f'Linux version {release} (x@y) (clang) {build}'


def limine_menu(*entries, default=1):
    """A menu as aurora-limine-update writes it. An entry is a command line, or None for a UKI, whose
    command line is not in the menu but in the file."""
    menu = f'# Written by aurora-limine-update\ntimeout: 0\ndefault_entry: {default}\nremember_last_entry: no\n'
    for n, cmdline in enumerate(entries, 1):
        menu += f'\n/Arch Linux ARM (k{n})\n'
        if cmdline is None:
            menu += f'  protocol: efi\n  path: boot():/Aurora/limine/k{n}/linux.efi\n'
        else:
            menu += (f'  protocol: linux\n  path: boot():/Aurora/limine/k{n}/Image\n'
                     f'  module_path: boot():/Aurora/limine/k{n}/initramfs.img\n  cmdline: {cmdline}\n')
    return menu


def stub(bindir, name, body):
    path = bindir / name
    path.write_text('#!/bin/bash\n' + body + '\n')
    path.chmod(0o755)


class Setup:
    """aurora-hibernate-setup against stubbed tools: an existing swap file on a btrfs root at
    /dev/nvme0n1p8 (259:8), or /dev/mapper/root (254:0) when ROOT_CRYPT, physical start 16 KiB pages."""

    def __init__(self, tmp, crypt_root=False, crypt_swap=False, limine_ok=True, boot_loader='limine', hugepage=32768):
        self.tmp = tmp = Path(tmp)
        self.bin = tmp / 'bin'
        self.bin.mkdir()
        dt, self.power = tmp / 'dt', tmp / 'power'
        (dt / 'chosen').mkdir(parents=True)
        (dt / 'chosen/aura,hibernate-layout').write_bytes(b'\0' * 16)
        self.power.mkdir()
        (self.power / 'state').write_text('freeze mem disk\n')
        (self.power / 'resume').write_text('0:0\n')
        (self.power / 'resume_offset').write_text('0\n')
        self.swap = tmp / 'swap/hibernate'
        self.swap.parent.mkdir()
        self.swap.write_bytes(b'')
        self.dropin = tmp / 'grub.d/60-aurora-hibernate.cfg'
        self.esp = tmp / 'esp'
        self.limine_conf = self.esp / 'limine.conf'
        self.grub_cfg = tmp / 'grub.cfg'
        self.cmdline = tmp / 'cmdline'
        self.cmdline.write_text('root=UUID=%s rw\n' % UUID)
        self.calls = tmp / 'calls'
        self.made = tmp / 'made'
        # The 16K kernel (its PMD is 32 MiB), whatever page size the host running the tests has.
        (tmp / 'meminfo').write_text(f'MemTotal:       16000000 kB\nHugepagesize:   {hugepage} kB\n')
        (tmp / 'conf').write_text(f'SWAP_FILE={self.swap}\n')
        root_dev = '/dev/mapper/root' if crypt_root else '/dev/nvme0n1p8'
        stub(self.bin, 'findmnt', f'''
case "$*" in
  *SOURCE*) echo "{root_dev}[/root]" ;;
  *UUID*) echo {UUID} ;;
  *FSTYPE*) echo btrfs ;;
esac''')
        stub(self.bin, 'readlink', 'case "$2" in /dev/mapper/root) echo /dev/dm-0 ;; *) echo "$2" ;; esac')
        types = {'/dev/dm-0': 'crypt\\npart\\ndisk' if crypt_swap or crypt_root else 'part\\ndisk',
                 '/dev/nvme0n1p8': 'part\\ndisk'}
        stub(self.bin, 'lsblk', 'case "${@: -1}" in ' + ' '.join(
            f'{d}) printf "{t}\\n" ;;' for d, t in types.items()) + ' esac')
        stub(self.bin, 'mountpoint', 'case "$2" in /dev/dm-0) echo 254:0 ;; *) echo 259:8 ;; esac')
        stub(self.bin, 'btrfs', 'echo "Physical start: $((1050944 * 16384))"')
        stub(self.bin, 'swapon', f'[[ $1 == --show* ]] && echo {self.swap}; exit 0')
        stub(self.bin, 'swapoff', f'echo swapoff "$@" >> {self.calls}')
        if boot_loader == 'limine':
            (self.esp / 'Aurora/limine').mkdir(parents=True)
            (self.esp / 'Aurora/limine/state').write_text('native\n')
            self.limine_conf.write_text(limine_menu(PLAIN))
        if boot_loader == 'grub':
            self.cmdline.write_text(f'BOOT_IMAGE=/@/boot/vmlinuz-k1 {PLAIN}\n')
        # The running kernel is every kernel on the ESP and in /boot, until a test says otherwise.
        stub(self.bin, 'uname', '[[ $1 == -r ]] && echo 7.4.0-test')
        (tmp / 'version').write_text(banner(RUNNING) + '\n')
        self.boot = tmp / 'boot'
        self.boot.mkdir()
        for n in (1, 2):
            self.kernel(n)
        # Limine's update: the drop-in's words onto the menu's command line, or a failure.
        stub(self.bin, 'limine-update', f'''echo limine-update "$@" >> {self.calls}
[[ {int(limine_ok)} == 1 ]] || exit 1
[[ -d {self.esp}/Aurora ]] || exit 0
words=$(sed -n 's/.*}}\\(resume=[^"]*\\)".*/\\1/p' {self.dropin} 2>/dev/null)
printf 'default_entry: 1\\n\\n/Arch Linux ARM (k1)\\n  protocol: linux\\n  path: boot():/Aurora/limine/k1/Image\\n  cmdline: {PLAIN} %s\\n' "$words" > {self.limine_conf}''')
        # bootctl kernel-inspect, for UKIs that uki() made.
        stub(self.bin, 'bootctl', '''[[ $1 == kernel-inspect && -f $2 ]] || exit 1
printf 'Kernel Type: uki\\n    Cmdline: %s\\n\\n    Version: 7.4.0\\n' "$(head -n 1 "$2")"''')
        self.env = {'PATH': f'{self.bin}:/usr/bin:/bin', 'AURORA_HIBERNATE_CONF': str(tmp / 'conf'),
                    'AURORA_HIBERNATE_DT': str(dt), 'AURORA_HIBERNATE_POWER': str(self.power),
                    'AURORA_HIBERNATE_DROPIN': str(self.dropin),
                    'AURORA_HIBERNATE_LIMINE_UPDATE': str(self.bin / 'limine-update'),
                    'ESP': str(self.esp), 'AURORA_HIBERNATE_GRUB_CFG': str(self.grub_cfg),
                    'AURORA_HIBERNATE_GRUB_MKCONFIG': str(tmp / 'no-grub-mkconfig'),
                    'AURORA_HIBERNATE_BOOTCTL': str(self.bin / 'bootctl'),
                    'AURORA_HIBERNATE_ONESHOT': str(self.bin / 'oneshot'),
                    'AURORA_HIBERNATE_BOOT': str(self.boot),
                    'AURORA_HIBERNATE_MODULES_DIR': str(tmp / 'modules'),
                    'AURORA_HIBERNATE_VERSION': str(tmp / 'version'),
                    'AURORA_HIBERNATE_CMDLINE': str(self.cmdline), 'AURORA_HIBERNATE_MADE': str(self.made),
                    'AURORA_HIBERNATE_MEMINFO': str(tmp / 'meminfo'),
                    'AURORA_OMARCHY_LIMINE_GATE': str(tmp / 'omarchy-limine.enabled')}

    def run(self, *args):
        return subprocess.run(['bash', str(PKG / 'aurora-hibernate-setup'), *args], env=self.env,
                              capture_output=True, text=True, timeout=30)

    def kernel(self, n, build=RUNNING, release='7.4.0-test'):
        """Kernel k<n>, for Limine and for GRUB: an Image has the text of /proc/version in it."""
        image = b'\0MZ\xff\n%s\n\0' % banner(build, release).encode()
        for path in (self.esp / f'Aurora/limine/k{n}/Image', self.boot / f'vmlinuz-k{n}'):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(image)

    def uki(self, n, cmdline, build=RUNNING):
        path = self.esp / f'Aurora/limine/k{n}/linux.efi'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'{cmdline}\n{banner(build)}\n')

    def resume(self):
        return (self.power / 'resume').read_text().strip(), (self.power / 'resume_offset').read_text().strip()

    def calls_text(self):
        return self.calls.read_text() if self.calls.exists() else ''


class AuroraHibernateTests(unittest.TestCase):
    def test_units_run_only_with_the_layout(self):
        for name in UNITS:
            # The setup runs everywhere: it also makes an image invalid that a boot without the layout left.
            self.assertEqual(LAYOUT in (PKG / name).read_text().splitlines(), name != 'aurora-hibernate-setup.service', name)
        setup = ini(PKG / 'aurora-hibernate-setup.service')
        self.assertEqual(setup['Service']['Type'], 'oneshot')
        self.assertIn('display-manager.service', setup['Unit']['Before'].split())
        # fstab's swaps first: a parallel swapon on the same btrfs fails with EBUSY.
        self.assertIn('swap.target', setup['Unit']['After'].split())
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        self.assertIn('ln -s ../aurora-hibernate-setup.service '
                      '"$pkgdir/usr/lib/systemd/system/multi-user.target.wants/aurora-hibernate-setup.service"',
                      pkgbuild)
        self.assertIn("backup=('etc/aurora-hibernate.conf')", pkgbuild)

    def test_every_hibernation_requires_audio_off_and_boot_unmounted(self):
        dropin = ini(PKG / 'hibernate-units.conf')['Unit']
        both = 'aurora-hibernate-audio.service aurora-hibernate-mounts.service'
        self.assertEqual((dropin['Requires'], dropin['After']), (both, both))
        for name, script in (('aurora-hibernate-audio.service', 'aurora-hibernate-audio'),
                             ('aurora-hibernate-mounts.service', 'aurora-hibernate-mounts')):
            unit = ini(PKG / name)
            self.assertEqual(unit['Unit']['StopWhenUnneeded'], 'yes')
            self.assertEqual(unit['Service']['ExecStart'], f'/usr/lib/aurora/{script} pre')
            # post runs after a refused or failed start too, so nothing stays unloaded or unmounted by mistake.
            self.assertEqual(unit['Service']['ExecStopPost'], f'/usr/lib/aurora/{script} post')
        self.assertIn('for name in systemd-hibernate systemd-hybrid-sleep systemd-suspend-then-hibernate; do',
                      (PKG / 'PKGBUILD').read_text())

    def test_audio_runs_inside_speakerguardd_sleep_hook(self):
        # Started after speakerguardd-v2-sleep (it stops the daemon first), so stopped before its wake.
        unit = ini(PKG / 'aurora-hibernate-audio.service')['Unit']
        self.assertIn('speakerguardd-v2-sleep.service', unit['After'].split())
        self.assertNotIn('speakerguardd-v2-sleep.service', unit.get('Before', '').split())

    def test_setup_does_nothing_without_the_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            dt, power = Path(tmp) / 'dt', Path(tmp) / 'power'
            (dt / 'chosen').mkdir(parents=True)
            power.mkdir()
            (power / 'state').write_text('freeze mem disk\n')
            env = {'PATH': '/usr/bin:/bin', 'AURORA_HIBERNATE_CONF': str(Path(tmp) / 'none.conf'),
                   'AURORA_HIBERNATE_DT': str(dt), 'AURORA_HIBERNATE_POWER': str(power),
                   'AURORA_HIBERNATE_DROPIN': str(Path(tmp) / 'dropin.cfg')}
            run = lambda: subprocess.run(['bash', str(PKG / 'aurora-hibernate-setup')], env=env,
                                         capture_output=True, text=True, timeout=30)
            self.assertEqual((run().returncode, run().stdout), (0, ''))
            # The layout without a kernel that offers disk: nothing either.
            (dt / 'chosen/aura,hibernate-layout').write_bytes(b'\0' * 16)
            (power / 'state').write_text('freeze mem\n')
            result = run()
            self.assertEqual(result.returncode, 0)
            self.assertIn("no 'disk'", result.stdout)
            self.assertFalse((Path(tmp) / 'dropin.cfg').exists())

    def test_an_image_that_a_boot_did_not_resume_is_made_invalid(self):
        """Also by a boot that offers no hibernation: the next one may, and would resume it."""
        def no_layout(s):
            (s.tmp / 'dt/chosen/aura,hibernate-layout').unlink()

        def no_disk(s):
            (s.power / 'state').write_text('freeze mem\n')

        def switched_off(s):
            (s.tmp / 'conf').write_text(f'SWAP_FILE={s.swap}\nHIBERNATE=no\n')

        def another_file_now(s):
            no_layout(s)
            s.made.write_text(f'{s.swap}\n\n')
            (s.tmp / 'conf').write_text(f'SWAP_FILE={s.tmp}/another\n')

        def nothing(s):
            pass
        for signature, page, on, change, gone in (
                (b'S1SUSPEND\0', 16384, False, no_layout, True), (b'S1SUSPEND\0', 16384, False, no_disk, True),
                (b'S1SUSPEND\0', 16384, False, switched_off, True), (b'S1SUSPEND\0', 16384, False, another_file_now, True),
                (b'S1SUSPEND\0', 16384, False, nothing, True), (b'S1SUSPEND\0', 4096, False, no_layout, True),
                (b'SWAPSPACE2', 16384, False, no_layout, False), (b'S1SUSPEND\0', 16384, True, no_layout, False)):
            with self.subTest(signature=signature, page=page, on=on, change=change.__name__), tempfile.TemporaryDirectory() as tmp:
                s = Setup(tmp)
                change(s)
                s.swap.write_bytes(bytes(page - 10) + signature + b'x' * 65536)
                stub(s.bin, 'swapon', f'[[ $1 == --show* && {int(on)} == 1 ]] && echo {s.swap}; exit 0')
                stub(s.bin, 'mkswap', f'echo mkswap "$@" >> {s.calls}')
                result = s.run()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(f'mkswap -p 16384 {s.swap}' in s.calls_text(), gone, s.calls_text())
                self.assertEqual('did not resume' in result.stdout, gone)
        with tempfile.TemporaryDirectory() as tmp:
            # It could not be done: the unit says so, and nothing else happens.
            s = Setup(tmp)
            s.swap.write_bytes(bytes(16374) + b'S1SUSPEND\0')
            stub(s.bin, 'swapon', 'exit 0')
            stub(s.bin, 'mkswap', 'exit 1')
            result = s.run()
            self.assertEqual((result.returncode, s.resume()), (1, ('0:0', '0')))
            self.assertIn('could not make the image', result.stdout)

    def test_resume_target_only_after_the_boot_loader_took_the_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Setup(tmp)
            result = s.run()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(s.resume(), ('259:8', '1050944'))
            self.assertIn(f'resume=UUID={UUID} resume_offset=1050944', s.limine_conf.read_text())
            # Early in the boot: the ESP stays mounted.
            self.assertIn('limine-update --no-clean', s.calls_text())
            # Same drop-in, words on the menu: no refresh at the next boot.
            s.calls.unlink()
            self.assertEqual(s.run().returncode, 0)
            self.assertNotIn('limine-update', s.calls_text())
            # Same drop-in but a menu without the words (an earlier refresh that failed): refreshed again.
            s.limine_conf.write_text(limine_menu(PLAIN))
            self.assertEqual(s.run().returncode, 0)
            self.assertIn('limine-update', s.calls_text())
            self.assertIn('resume_offset=1050944', s.limine_conf.read_text())

    def test_failed_refresh_offers_nothing_until_an_update_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Setup(tmp, limine_ok=False)
            s.dropin.parent.mkdir()
            s.dropin.write_text('# older\nGRUB_CMDLINE_LINUX="resume=UUID=x resume_offset=1"\n')
            result = s.run()
            self.assertEqual(result.returncode, 1)
            self.assertIn('did not take resume=', result.stdout)
            self.assertEqual(s.resume(), ('0:0', '0'))
            # The words wait in the drop-in: the boot loader's next update, for a new kernel say, adds them.
            self.assertIn(WORDS, s.dropin.read_text())
            s.limine_conf.write_text(limine_menu(f'{PLAIN} {WORDS}'))
            self.assertEqual(s.run().returncode, 0)
            self.assertEqual(s.resume(), ('259:8', '1050944'))
        with tempfile.TemporaryDirectory() as tmp:
            # What the menu says decides, not the exit status: here Limine took the words and a grub.cfg from
            # before the move could not be written.
            s = Setup(tmp)
            s.grub_cfg.write_text('')
            stub(s.bin, 'grub-mkconfig', 'exit 1')
            s.env['AURORA_HIBERNATE_GRUB_MKCONFIG'] = str(s.bin / 'grub-mkconfig')
            result = s.run()
            self.assertEqual(result.returncode, 0)
            self.assertIn('reported an error', result.stdout)
            self.assertEqual(s.resume(), ('259:8', '1050944'))
        with tempfile.TemporaryDirectory() as tmp:
            # Neither Limine nor GRUB of Aurora's, and a command line without the words: nothing offered, and
            # not a failure of this unit (whoever writes that command line has to add them).
            s = Setup(tmp, boot_loader=None)
            result = s.run()
            self.assertEqual(result.returncode, 0)
            self.assertIn('add resume=UUID=', result.stdout)
            self.assertEqual(s.resume(), ('0:0', '0'))
            # This boot's command line has them (a boot loader this package does not refresh): offered.
            s.cmdline.write_text(f'root=UUID={UUID} resume=UUID={UUID} resume_offset=1050944\n')
            self.assertEqual(s.run().returncode, 0)
            self.assertEqual(s.resume(), ('259:8', '1050944'))

    def test_omarchy_limine_is_not_refreshed(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Omarchy's Limine manager owns the ESP: aurora-limine-update does nothing, the menu is not ours.
            s = Setup(tmp)
            (s.tmp / 'omarchy-limine.enabled').write_text('')
            result = s.run()
            self.assertEqual(result.returncode, 0)
            self.assertNotIn('limine-update', s.calls_text())
            self.assertEqual(s.resume(), ('0:0', '0'))
            s.cmdline.write_text(f'root=UUID={UUID} resume=UUID={UUID} resume_offset=1050944\n')
            self.assertEqual(s.run().returncode, 0)
            self.assertEqual(s.resume(), ('259:8', '1050944'))

    def offered(self, s):
        """Whether hibernation is offered, and whether the boot loader was refreshed for it."""
        (s.power / 'resume').write_text('0:0\n')
        s.calls.unlink(missing_ok=True)
        s.run()
        return s.resume()[0] != '0:0', 'limine-update' in s.calls_text()

    def current(self, tmp, **kwargs):
        """A setup whose drop-in is up to date and whose boot loader refresh fails: what the menu says decides."""
        s = Setup(tmp, limine_ok=False, **kwargs)
        s.dropin.parent.mkdir()
        s.dropin.write_text(f'GRUB_CMDLINE_LINUX="${{GRUB_CMDLINE_LINUX:+$GRUB_CMDLINE_LINUX }}{WORDS}"\n')
        return s

    def test_only_the_default_entry_of_the_menu_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self.current(tmp)
            good, stale = f'{PLAIN} {WORDS}', f'{PLAIN} resume=UUID={UUID} resume_offset=7'
            for menu, want in ((limine_menu(good), True),
                               (limine_menu(good, PLAIN), True),
                               (limine_menu(PLAIN, good), False),
                               (limine_menu(PLAIN, good, default=2), True),
                               (limine_menu(good, PLAIN, default=2), False),
                               (limine_menu(stale), False),
                               # The initramfs takes the last ones, and noresume before any.
                               (limine_menu(f'{stale} {WORDS}'), True),
                               (limine_menu(f'{good} resume_offset=7'), False),
                               (limine_menu(f'{good} noresume'), False),
                               (limine_menu(f'{good}0'), False),
                               ('', False)):
                with self.subTest(menu=menu):
                    s.limine_conf.write_text(menu)
                    self.assertEqual(self.offered(s), (want, not want))

    def test_the_command_line_of_a_uki_is_in_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self.current(tmp)
            # A Mac with an exec window: the menu has UKIs only, so no command line at all.
            s.limine_conf.write_text(limine_menu(None, None))
            self.assertEqual(self.offered(s), (False, True))
            s.uki(1, PLAIN)
            s.uki(2, f'{PLAIN} {WORDS}')
            self.assertEqual(self.offered(s), (False, True))
            s.uki(1, f'{PLAIN} {WORDS}')
            self.assertEqual(self.offered(s), (True, False))
            # The entry behind it, for Macs without the window, does not speak for the UKI.
            s.uki(1, PLAIN)
            s.limine_conf.write_text(limine_menu(None, f'{PLAIN} {WORDS}'))
            self.assertEqual(self.offered(s), (False, True))

    def test_what_grub_starts_counts(self):
        def entries(*lines, default='0'):
            return ('if [ "${next_entry}" ] ; then\n   set default="${next_entry}"\nelse\n   set default="%s"\nfi\n' % default +
                    ''.join(f"menuentry 'k' {{\n\tlinux\t/@/boot/vmlinuz-k{n} {line}\n\tinitrd /@/boot/initramfs-k{n}.img\n}}\n"
                            for n, line in enumerate(lines, 1)))
        good, other = f'{PLAIN} {WORDS}', 'root=UUID=99999999-aaaa-bbbb-cccc-dddddddddddd rw'
        saved = '${saved_entry}'
        with tempfile.TemporaryDirectory() as tmp:
            s = self.current(tmp, boot_loader='grub')
            for lines, default, want in (
                    # The first entry starts.
                    ((good, PLAIN), '0', True), ((PLAIN, good), '0', False), ((), '0', False), ((other, good), '0', False),
                    # Any entry can be the saved one.
                    ((good, good), saved, True), ((good, PLAIN), saved, False), ((PLAIN, good), saved, False),
                    ((good, other), saved, True), ((other,), saved, False), ((), saved, False),
                    ((good, 'root=/dev/nvme0n1p8 rw'), saved, False)):
                with self.subTest(lines=lines, default=default):
                    s.grub_cfg.write_text(entries(*lines, default=default))
                    self.assertEqual(self.offered(s), (want, not want))
            # Another kernel: only where it can start.
            s.kernel(2, OTHER)
            s.grub_cfg.write_text(entries(good, good))
            self.assertEqual(self.offered(s), (True, False))
            s.grub_cfg.write_text(entries(good, good, default=saved))
            self.assertEqual(self.offered(s), (False, False))
            # A last line without its newline counts too.
            s.kernel(2)
            s.grub_cfg.write_text(entries(good, default=saved) + f'linux /boot/vmlinuz-k2 {PLAIN}')
            self.assertEqual(self.offered(s), (False, True))
            # A first entry that starts no kernel: what the next one starts says nothing.
            chain = "menuentry 'other' {\n\tchainloader /EFI/other.efi\n}\n"
            s.grub_cfg.write_text(entries().replace('fi\n', 'fi\n' + chain) + entries(good).split('fi\n')[1])
            self.assertEqual(self.offered(s), (False, True))
            # Behind the first entry it does not matter. Blanks written by hand don't either.
            s.grub_cfg.write_text(entries(good).replace('linux\t', 'linux  \t') + chain)
            self.assertEqual(self.offered(s), (True, False))
        with tempfile.TemporaryDirectory() as tmp:
            # GRUB did not start this Mac: its grub.cfg is left from before, with a kernel that is long gone.
            s = self.current(tmp, boot_loader=None)
            s.kernel(1, OTHER)
            s.grub_cfg.write_text(entries(PLAIN))
            self.assertEqual(self.offered(s), (False, False))
            s.cmdline.write_text(good + '\n')
            self.assertEqual(self.offered(s), (True, False))
            result = s.run('--check')
            self.assertEqual((result.returncode, result.stdout), (0, ''))
            s.cmdline.write_text(f'BOOT_IMAGE=/@/boot/vmlinuz-k1 {good}\n')
            self.assertEqual(self.offered(s), (False, True))
        with tempfile.TemporaryDirectory() as tmp:
            # On the way from GRUB to Limine either can start next.
            s = self.current(tmp)
            s.limine_conf.write_text(limine_menu(good))
            s.grub_cfg.write_text(entries(PLAIN))
            self.assertEqual(self.offered(s), (True, False))
            (s.esp / 'Aurora/limine/state').write_text('pending\n')
            self.assertEqual(self.offered(s), (False, True))
            s.grub_cfg.write_text(entries(good))
            self.assertEqual(self.offered(s), (True, False))
            # A tool that reads its input does not swallow the second loader.
            s.grub_cfg.write_text(entries(PLAIN))
            s.uki(1, good)
            s.limine_conf.write_text(limine_menu(None))
            stub(s.bin, 'bootctl', f'cat > /dev/null; echo "    Cmdline: {good}"')
            self.assertEqual(self.offered(s), (False, True))
            s.grub_cfg.write_text(entries(good))
            s.limine_conf.write_text(limine_menu(PLAIN))
            self.assertEqual(self.offered(s), (False, True))
        with tempfile.TemporaryDirectory() as tmp:
            # Omarchy's Limine starts this Mac, whatever a grub.cfg that is still there says.
            s = self.current(tmp, boot_loader=None)
            (s.tmp / 'omarchy-limine.enabled').write_text('')
            s.grub_cfg.write_text(entries(good))
            self.assertFalse(self.offered(s)[0])

    def test_only_the_running_kernel_restores_its_image(self):
        good = f'{PLAIN} {WORDS}'
        with tempfile.TemporaryDirectory() as tmp:
            s = self.current(tmp)
            def check():
                result = s.run('--check')
                return result.returncode, result.stdout
            # The previous kernel was picked in the menu: not offered, not a failure, no refresh.
            s.limine_conf.write_text(limine_menu(good, good))
            s.kernel(1, OTHER)
            self.assertEqual(self.offered(s), (False, False))
            self.assertEqual(s.run().returncode, 0)
            self.assertIn('Restart first', check()[1])
            # Two builds of one commit have the same build text: the release differs.
            s.kernel(1, release='7.4.0-test2')
            self.assertEqual(check()[0], 1)
            # The other entry being another kernel does not matter.
            s.kernel(1)
            s.kernel(2, OTHER)
            self.assertEqual(self.offered(s), (True, False))
            before = {f: f.read_bytes() for f in s.tmp.rglob('*') if f.is_file()}
            self.assertEqual(check(), (0, ''))
            self.assertEqual({f: f.read_bytes() for f in s.tmp.rglob('*') if f.is_file()}, before)
            # A kernel update in this session, with the same release name too, and as a UKI.
            s.kernel(1, OTHER)
            self.assertEqual(check()[0], 1)
            # The update replaced the file of that release as well: it does not speak for the running kernel.
            (s.tmp / 'modules/7.4.0-test').mkdir(parents=True)
            (s.tmp / 'modules/7.4.0-test/vmlinuz').write_bytes((s.esp / 'Aurora/limine/k1/Image').read_bytes())
            self.assertEqual(check()[0], 1)
            (s.tmp / 'modules/7.4.0-test/vmlinuz').unlink()
            s.limine_conf.write_text(limine_menu(None))
            s.uki(1, good, OTHER)
            self.assertEqual(check()[0], 1)
            s.uki(1, good)
            self.assertEqual(check(), (0, ''))
            s.uki(1, PLAIN)
            self.assertIn('would not look for the image', check()[1])
            # A compressed kernel does not show its build: the file of the running release tells.
            s.limine_conf.write_text(limine_menu(good))
            zimage = s.esp / 'Aurora/limine/k1/Image'
            zimage.write_bytes(b'MZ\0\0zimg')
            self.assertEqual(check()[0], 1)
            (s.tmp / 'modules/7.4.0-test/vmlinuz').write_bytes(b'MZ\0\0zimg')
            self.assertEqual(check(), (0, ''))
            # A one-time boot entry starts something else, once.
            s.kernel(1)
            stub(s.bin, 'oneshot', '[[ $1 == get ]] && echo Arch-Linux-ARM--previous-kernel-7.3-')
            self.assertIn("start 'Arch-Linux-ARM--previous-kernel-7.3-' once", check()[1])
            stub(s.bin, 'oneshot', 'exit 1')
            self.assertEqual(check(), (0, ''))
            # Someone else's setup, or someone else's boot loader: nothing is known, nothing is refused.
            s.kernel(1, OTHER)
            self.assertEqual(check()[0], 1)
            (s.tmp / 'omarchy-limine.enabled').write_text('')
            self.assertEqual(check(), (0, ''))
            (s.tmp / 'omarchy-limine.enabled').unlink()
            s.dropin.unlink()
            self.assertEqual(check(), (0, ''))
        with tempfile.TemporaryDirectory() as tmp:
            # A boot loader that is not ours: this boot's command line, whatever kernel starts.
            s = Setup(tmp, boot_loader=None)
            s.cmdline.write_text(good + '\n')
            s.kernel(1, OTHER)
            self.assertEqual(s.run().returncode, 0)
            self.assertEqual(s.resume(), ('259:8', '1050944'))

    def test_a_kernel_update_withdraws_the_offer_at_once(self):
        # Without this, logind still offers to hibernate, the hibernation is refused and a closed lid stays awake.
        hook = ini(PKG / 'zz-aurora-hibernate.hook')
        self.assertEqual(hook['Trigger']['Target'], 'usr/lib/modules/*/vmlinuz')
        self.assertEqual(hook['Action']['When'], 'PostTransaction')
        self.assertIn('systemctl try-restart aurora-hibernate-setup.service', hook['Action']['Exec'])
        # pacman runs hooks in the order of their names: after those that put the kernel where it boots from.
        installed = [re.search(r'libalpm/hooks/([^"]+\.hook)"', line)[1]
                     for pkg in ('aurora-boot', 'aurora-hibernate')
                     for line in (ROOT / f'packages/{pkg}/PKGBUILD').read_text().splitlines() if 'libalpm/hooks/' in line]
        self.assertIn('99-aurora-limine.hook', installed)
        self.assertIn('95-aurora-grub.hook', installed)
        self.assertEqual(max(installed), 'zz-aurora-hibernate.hook')
        with tempfile.TemporaryDirectory() as tmp:
            s = self.current(tmp)
            s.limine_conf.write_text(limine_menu(f'{PLAIN} {WORDS}'))
            s.run()
            self.assertEqual(s.resume(), ('259:8', '1050944'))
            s.kernel(1, OTHER)
            self.assertEqual(s.run().returncode, 0)
            self.assertEqual(s.resume(), ('0:0', '0'))
            # The running kernel is back: offered again.
            s.kernel(1)
            s.run()
            self.assertEqual(s.resume(), ('259:8', '1050944'))

    def test_offset_counts_kernel_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A 4K kernel: the same file starts at four times as many pages.
            s = Setup(tmp, hugepage=2048)
            self.assertEqual(s.run().returncode, 0)
            self.assertEqual(s.resume(), ('259:8', str(1050944 * 4)))
        with tempfile.TemporaryDirectory() as tmp:
            # user4k: getconf says 4096 in this process tree, but the default huge page tells the 16K kernel.
            s = Setup(tmp)
            stub(s.bin, 'getconf', 'echo 4096')
            self.assertEqual(s.run().returncode, 0)
            self.assertEqual(s.resume(), ('259:8', '1050944'))

    def test_encrypted_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            # /dev/mapper/root -> /dev/dm-0, the device the kernel resumes from.
            s = Setup(tmp, crypt_root=True)
            result = s.run()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(s.resume(), ('254:0', '1050944'))

    def test_encrypted_root_never_hibernates_to_a_clear_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Setup(tmp)
            # The root on dm-crypt, the swap file's file system not.
            stub(s.bin, 'findmnt', f'''
case "$*" in
  *SOURCE*-T\\ /) echo "/dev/mapper/root[/root]" ;;
  *SOURCE*) echo /dev/nvme0n1p8 ;;
  *UUID*) echo {UUID} ;;
  *FSTYPE*) echo btrfs ;;
esac''')
            stub(s.bin, 'lsblk', 'case "${@: -1}" in /dev/dm-0) printf "crypt\\npart\\n" ;; *) printf "part\\n" ;; esac')
            result = s.run()
            self.assertEqual(result.returncode, 0)
            self.assertIn('written in the clear', result.stdout)
            self.assertEqual(s.resume(), ('0:0', '0'))
            self.assertFalse(s.dropin.exists())

    def test_disable_and_remove_take_everything_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Setup(tmp)
            self.assertEqual(s.run().returncode, 0)
            s.made.write_text(f'{s.swap}\n\n')
            # HIBERNATE=no: resume target, drop-in and the menu's words gone, the file off but kept.
            (s.tmp / 'conf').write_text(f'SWAP_FILE={s.swap}\nHIBERNATE=no\n')
            stub(s.bin, 'swapon', f'[[ $1 == --show* ]] && [[ ! -e {s.tmp}/off ]] && echo {s.swap}; exit 0')
            stub(s.bin, 'swapoff', f'echo swapoff "$@" >> {s.calls}; touch {s.tmp}/off')
            self.assertEqual(s.run().returncode, 0)
            self.assertEqual(s.resume(), ('0:0', '0'))
            self.assertFalse(s.dropin.exists())
            self.assertNotIn('resume=', s.limine_conf.read_text())
            self.assertIn(f'swapoff {s.swap}', s.calls_text())
            self.assertTrue(s.swap.exists())
            # The package's removal: the file it made goes too.
            self.assertEqual(s.run('--remove').returncode, 0)
            self.assertFalse(s.swap.exists())
            self.assertFalse(s.made.exists())

    def test_swap_file_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Setup(tmp)
            s.swap.unlink()
            # A file at the top of the tree (used to loop for ever looking for its parent).
            (s.tmp / 'conf').write_text('SWAP_FILE=/aurora-hibernate-test-swapfile\n')
            stub(s.bin, 'findmnt', 'case "$*" in *FSTYPE*) echo ext4 ;; esac')
            result = s.run()
            self.assertEqual(result.returncode, 0)
            self.assertIn('/ is not btrfs', result.stdout)
            # A plain directory where the subvolume would go: not used.
            plain = s.tmp / 'plain'
            plain.mkdir()
            (s.tmp / 'conf').write_text(f'SWAP_FILE={plain}/hibernate\n')
            stub(s.bin, 'findmnt', 'case "$*" in *FSTYPE*) echo btrfs ;; esac')
            result = s.run()
            self.assertEqual(result.returncode, 0)
            self.assertIn('not a btrfs subvolume', result.stdout)
            self.assertFalse((plain / 'hibernate').exists())
        # The file is made without btrfs filesystem mkswapfile (whose --pagesize is newer than some
        # btrfs-progs), with the kernel's page size given to mkswap.
        script = (PKG / 'aurora-hibernate-setup').read_text()
        self.assertNotIn('mkswapfile --pagesize', script)
        self.assertIn('mkswap -p "$page" "$SWAP_FILE"', script)

    def test_resume_words_reach_the_limine_command_line(self):
        script = (PKG / 'aurora-hibernate-setup').read_text()
        want = re.search(r'^want="(.*)"$', script, re.M)[1].replace('\\"', '"').replace('\\$', '$')
        line = want.replace('$uuid', UUID).replace('$offset', '1050944')
        with tempfile.TemporaryDirectory() as tmp:
            fstab, dropins = Path(tmp) / 'fstab', Path(tmp) / 'grub.d'
            dropins.mkdir()
            fstab.write_text(f'UUID={UUID} / btrfs subvol=root 0 0\n')
            (dropins / '50-aurora-user4k.cfg').write_text('GRUB_CMDLINE_LINUX="${GRUB_CMDLINE_LINUX:+$GRUB_CMDLINE_LINUX }user4k=on"\n')
            (dropins / '60-aurora-hibernate.cfg').write_text(line + '\n')
            out = subprocess.run(['bash', str(ROOT / 'packages/aurora-boot/aurora-limine-cmdline')],
                                 env={'PATH': '/usr/bin:/bin', 'AURORA_LIMINE_FSTAB': str(fstab),
                                      'AURORA_LIMINE_GRUB_DEFAULT': str(Path(tmp) / 'grub'),
                                      'AURORA_LIMINE_GRUB_DROPINS': str(dropins)},
                                 capture_output=True, text=True, timeout=30, check=True).stdout.split()
        self.assertIn('user4k=on', out)
        self.assertEqual(out[-2:], [f'resume=UUID={UUID}', 'resume_offset=1050944'])

    def audio(self, tmp, unit, unloaded, modules, active=()):
        """aurora-hibernate-audio post after a pre that recorded UNIT and UNLOADED, with MODULES loaded."""
        tmp = Path(tmp)
        state, binp = tmp / 'state', tmp / 'bin'
        state.mkdir()
        binp.mkdir()
        (state / 'unit').write_text(unit + '\n')
        (state / 'iface').write_text('1\n')
        (state / 'unloaded').write_text(''.join(m + '\n' for m in unloaded))
        (tmp / 'modules').write_text(''.join(f'{m} 16384 0 - Live 0x0\n' for m in modules))
        calls = tmp / 'calls'
        for name in ('modprobe', 'systemctl', 'amixer'):
            stub(binp, name, f'echo {name} "$@" >> {calls}')
        stub(binp, 'systemctl', f'echo systemctl "$@" >> {calls}; case "$*" in ' +
             ' '.join(f'*"is-active -q {u}"*) exit 0 ;;' for u in active) + ' *is-*) exit 1 ;; esac; exit 0')
        result = subprocess.run(['sh', str(PKG / 'aurora-hibernate-audio'), 'post'],
                                env={'PATH': f'{binp}:/usr/bin:/bin', 'AURORA_HIBERNATE_STATE': str(state),
                                     'AURORA_HIBERNATE_MODULES': str(tmp / 'modules'),
                                     'AURORA_HIBERNATE_BLOCK': str(tmp / 'block.conf')},
                                capture_output=True, text=True, timeout=60)
        return result, (calls.read_text() if calls.exists() else '')

    def test_audio_pre_keeps_a_gated_board_on_speakerguardd(self):
        # speakerguardd-v2 and its sleep hook both inactive (the hook failed or timed out), but the gate says
        # the board is speakerguardd-v2's: post must reload only under it, never at the bare floor.
        for gate, want in ((0, 'speakerguardd-v2.service'), (1, '')):
            with tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                binp, state = tmp / 'bin', tmp / 'state'
                binp.mkdir()
                mods = ['snd_soc_macaudio', 'snd_soc_aop', 'snd_soc_tas2764', 'apple_admac']
                (tmp / 'modules').write_text(''.join(f'{m} 16384 0 - Live 0x0\n' for m in mods))
                (tmp / 'cards').write_text(' 1 [AppleJ815      ]: macaudio - MacBook Air J815\n')
                stub(binp, 'systemctl', 'case "$*" in *is-*) exit 3 ;; esac; exit 0')
                stub(binp, 'fuser', 'exit 1')
                stub(binp, 'amixer', 'echo "  : values=1"')
                stub(binp, 'modprobe', f'[[ $1 == -r ]] && sed -i "/^$2 /d" {tmp}/modules; exit 0')
                stub(binp, 'gate', f'[[ $1 == v2 ]] && exit {gate}; exit 2')
                result = subprocess.run(['sh', str(PKG / 'aurora-hibernate-audio'), 'pre'],
                                        env={'PATH': f'{binp}:/usr/bin:/bin', 'AURORA_HIBERNATE_STATE': str(state),
                                             'AURORA_HIBERNATE_MODULES': str(tmp / 'modules'),
                                             'AURORA_HIBERNATE_BLOCK': str(tmp / 'block.conf'),
                                             'AURORA_HIBERNATE_ASOUND_CARDS': str(tmp / 'cards'),
                                             'AURORA_HIBERNATE_SGV2_GATE': str(binp / 'gate')},
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((state / 'unit').read_text().strip(), want)
                self.assertEqual((state / 'iface').read_text().strip(), '1')
                self.assertEqual((tmp / 'modules').read_text(), '')
                self.assertIn('install snd_soc_macaudio /bin/false', (tmp / 'block.conf').read_text())

    def test_audio_back_without_aop_or_speaker_daemon(self):
        # A Mac with the layout but no AOP and no speaker daemon (aura publishes it on T6040 desktops):
        # what pre unloaded comes back, nothing more is required.
        with tempfile.TemporaryDirectory() as tmp:
            result, calls = self.audio(tmp, '', ['snd_soc_macaudio', 'snd_soc_apple_mca', 'snd_soc_cs42l84'],
                                       ['i2c_pasemi_platform'])
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn('no speaker daemon ran before', result.stdout)
            self.assertEqual(re.findall(r'^modprobe (\S+)$', calls, re.M),
                             ['snd_soc_cs42l84', 'snd_soc_apple_mca', 'snd_soc_macaudio'])
            self.assertNotIn('start', calls)
            self.assertFalse((Path(tmp) / 'block.conf').exists())

    def test_audio_stays_off_when_a_bus_is_missing(self):
        # The AOP's audio children were unloaded and the AOP did not come back: fail closed.
        with tempfile.TemporaryDirectory() as tmp:
            result, calls = self.audio(tmp, 'speakerguardd-v2.service',
                                       ['snd_soc_macaudio', 'snd_soc_aop', 'snd_soc_tas2764'],
                                       ['i2c_pasemi_platform'])
            self.assertIn('aop is not loaded (snd_soc_aop sits on it)', result.stdout)
            self.assertNotIn('modprobe snd_soc_aop', calls)
            self.assertIn('install snd_soc_aop /bin/false', (Path(tmp) / 'block.conf').read_text())

    def test_audio_finds_the_internal_cards_only(self):
        script = (PKG / 'aurora-hibernate-audio').read_text()
        cards = re.search(r"^cards\(\) \{ awk '(.*)' \"\$asound\"", script, re.M)[1]
        sample = (' 0 [AppleJ815HPAI  ]: aop_audio - MacBook Air J815 HPAI\n'
                  '                      MacBook Air J815 High-Power Audio Interface\n'
                  ' 1 [AppleJ815      ]: macaudio - MacBook Air J815\n'
                  '                      MacBook Air J815\n'
                  ' 8 [USBC           ]: apple_dcp - Apple USB-C DisplayPort\n'
                  '                      Apple USB-C DisplayPort audio\n')
        out = subprocess.run(['awk', cards], input=sample, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.split(), ['0', '1'])
        # pre takes speakerguardd-v2 as the daemon when its sleep hook already stopped it.
        self.assertIn('systemctl is-active -q "$sgv2_sleep"', script)
        with tempfile.TemporaryDirectory() as tmp:
            # post with no state from a pre: nothing to do.
            result = subprocess.run(['sh', str(PKG / 'aurora-hibernate-audio'), 'post'],
                                    env={'PATH': '/usr/bin:/bin', 'AURORA_HIBERNATE_STATE': str(Path(tmp) / 'none')},
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def mounts(self, tmp, busy=(), mounted=('/boot', '/boot/efi'), check=0):
        tmp = Path(tmp)
        binp, state, log = tmp / 'bin', tmp / 'state', tmp / 'log'
        binp.mkdir()
        stub(binp, 'setup', f'[[ "$*" == --check ]] || exit 2\n[[ {check} == 0 ]] || {{ echo "not hibernating"; exit {check}; }}')
        (tmp / 'mounted').write_text(''.join(f'{m}\n' for m in mounted))
        stub(binp, 'findmnt', f'''
case "$*" in
  "-n -r -o TARGET,SOURCE,FSTYPE,OPTIONS")
    echo "/ /dev/nvme0n1p5 btrfs rw"
    grep -qx /boot {tmp}/mounted && echo "/boot /dev/nvme0n1p7 ext4 rw,relatime"
    echo "/bootstrap /dev/sda1 ext4 rw"
    grep -qx /boot/efi {tmp}/mounted && echo "/boot/efi /dev/nvme0n1p6 vfat rw,fmask=0077"
    echo "/efi systemd-1 autofs rw" ;;
  "-n -M "*) grep -qx "$3" {tmp}/mounted ;;
  "-s -n "*) exit 0 ;;
  *) exit 1 ;;
esac''')
        stub(binp, 'umount', f'echo umount "$1" >> {log}; case "$1" in ' +
             ' '.join(f'{b}) exit 32 ;;' for b in busy) +
             f' esac; grep -vx "$1" {tmp}/mounted > {tmp}/m; mv {tmp}/m {tmp}/mounted')
        stub(binp, 'mount', f'echo mount "$@" >> {log}; echo "${{@: -1}}" >> {tmp}/mounted')
        stub(binp, 'fuser', 'echo "USER PID ACCESS COMMAND" >&2; echo "/boot: root 1 ..c.. bash" >&2')
        run = lambda arg: subprocess.run(['sh', str(PKG / 'aurora-hibernate-mounts'), arg],
                                         env={'PATH': f'{binp}:/usr/bin:/bin',
                                              'AURORA_HIBERNATE_SETUP': str(binp / 'setup'),
                                              'AURORA_HIBERNATE_MOUNTS_STATE': str(state)},
                                         capture_output=True, text=True, timeout=30)
        return run, log

    def test_boot_unmounted_across_the_hibernation(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, log = self.mounts(tmp)
            self.assertEqual(run('pre').returncode, 0)
            self.assertEqual(run('post').returncode, 0)
            self.assertEqual(log.read_text().splitlines(),
                             ['umount /boot/efi', 'umount /boot', 'mount /boot', 'mount /boot/efi'])

    def test_no_hibernation_when_the_next_boot_cannot_restore_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, log = self.mounts(tmp, check=1)
            self.assertEqual(run('pre').returncode, 1)
            self.assertFalse(log.exists())
            self.assertEqual(run('post').returncode, 0)
            self.assertFalse(log.exists())

    def test_esp_below_a_plain_boot_directory(self):
        # /boot on the root file system, the ESP mounted at /boot/efi: the ESP is still unmounted.
        with tempfile.TemporaryDirectory() as tmp:
            run, log = self.mounts(tmp, mounted=('/boot/efi',))
            self.assertEqual(run('pre').returncode, 0)
            self.assertEqual(run('post').returncode, 0)
            self.assertEqual(log.read_text().splitlines(), ['umount /boot/efi', 'mount /boot/efi'])

    def test_busy_boot_refuses_the_hibernation(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, log = self.mounts(tmp, busy=('/boot',))
            result = run('pre')
            self.assertEqual(result.returncode, 1)
            self.assertIn('/boot is busy', result.stdout)
            # The ESP, already unmounted, is back; post then has nothing to do.
            self.assertEqual(log.read_text().splitlines(), ['umount /boot/efi', 'umount /boot', 'mount /boot/efi'])
            self.assertEqual(run('post').returncode, 0)
            self.assertEqual(len(log.read_text().splitlines()), 3)

    def test_package_sources_match(self):
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        sources = re.findall(r"'([^']+)'", re.search(r'^source=\((.*?)\)', pkgbuild, re.M | re.S)[1])
        sums = re.findall(r"'([0-9a-f]{64})'", re.search(r'^sha256sums=\((.*?)\)', pkgbuild, re.M | re.S)[1])
        import hashlib
        self.assertEqual(sums, [hashlib.sha256((PKG / s).read_bytes()).hexdigest() for s in sources])


if __name__ == '__main__':
    unittest.main()
