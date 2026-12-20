"""Desktop images hand owner setup to the desktop after a splash disk prompt."""
from pathlib import Path
import os
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BUILD_IMAGE = (ROOT/'scripts/build-image').read_text()
PROFILES = ('arch-kde', 'arch-gnome', 'arch-minimal')
# ALARM's gnome group in extra.db on 2026-12-21 (pacman -Sgq gnome).
GNOME_GROUP = '''baobab decibels epiphany gdm gnome-backgrounds gnome-books gnome-boxes gnome-calculator gnome-calendar
gnome-characters gnome-clocks gnome-color-manager gnome-connections gnome-console gnome-contacts
gnome-control-center gnome-disk-utility gnome-font-viewer gnome-getting-started-docs gnome-keyring gnome-logs
gnome-maps gnome-menus gnome-music gnome-remote-desktop gnome-session gnome-settings-daemon gnome-shell
gnome-software gnome-system-monitor gnome-text-editor gnome-themes-standard gnome-tour gnome-user-docs
gnome-user-share gnome-weather grilo-plugins gst-thumbnailers gvfs gvfs-afc gvfs-dnssd gvfs-goa gvfs-gphoto2
gvfs-mtp gvfs-nfs gvfs-onedrive gvfs-smb gvfs-wsdd loupe malcontent nautilus orca papers rygel showtime
simple-scan snapshot sushi tecla vino xdg-desktop-portal-gnome xdg-user-dirs-gtk yelp'''.split()
GNOME_REPLACED = ('gnome-shell', 'gnome-control-center', 'gnome-settings-daemon', 'mutter', 'epiphany')


def heredoc(path):
    match = re.search(r'cat > "\$mountroot/' + re.escape(path) + r"\" <<'EOF'\n(.*?)\nEOF\n", BUILD_IMAGE, re.S)
    assert match, path
    return match.group(1) + '\n'


def profile_packages(profile):
    match = re.search(r'(?m)^  ' + re.escape(profile) + r'\) packages\+=\(([^)]*)\);;$', BUILD_IMAGE)
    return match.group(1).split() if match else []


def bash(script, *args):
    return subprocess.run(['bash', '-c', script, 'test', *args], check=True, text=True, capture_output=True,
                          env={**os.environ, 'LC_ALL': 'C.UTF-8', 'GNOME_GROUP': ' '.join(GNOME_GROUP)}).stdout


class DesktopFirstBootTests(unittest.TestCase):
    def test_each_desktop_installs_its_owner_setup_and_the_splash(self):
        self.assertIn('plasma-setup', profile_packages('arch-kde'))
        self.assertIn('gnome-initial-setup', profile_packages('arch-gnome'))
        self.assertIn('gnome-extensions-app', profile_packages('arch-gnome'))
        self.assertNotIn('gnome-extensions-app', profile_packages('arch-kde'))
        self.assertNotIn('gnome-extensions-app', re.search(r'(?s)^packages=\((.*?)\)\n', BUILD_IMAGE, re.M).group(1).split())
        for profile in ('arch-kde', 'arch-gnome'):
            self.assertIn('plymouth', profile_packages(profile))
            self.assertIn('plymouth-theme-aurora', profile_packages(profile))
            # GameMode with Aurora's settings and Center Stage framing: desktops only, not minimal.
            self.assertIn('gamemode', profile_packages(profile))
            self.assertIn('aurora-gamemode', profile_packages(profile))
            self.assertIn('aurora-camera-denoise-framing', profile_packages(profile))
        self.assertEqual(profile_packages('arch-minimal'), [])
        self.assertNotIn('plymouth', re.search(r'(?s)^packages=\((.*?)\)\n', BUILD_IMAGE, re.M).group(1).split())
        self.assertFalse({'gamemode', 'aurora-gamemode', 'aurora-camera-denoise-framing'} & set(re.search(r'(?s)^packages=\((.*?)\)\n', BUILD_IMAGE, re.M).group(1).split()))
        self.assertRegex(BUILD_IMAGE, r'(?m)^  arch-kde\) chroot "\$mountroot" systemctl enable plasmalogin\.service plasma-setup\.service;')
        self.assertNotRegex(BUILD_IMAGE, r'(?m)^  arch-gnome\).*plasma-setup')

    def test_gnome_installs_the_gstreamer_ffmpeg_decoder(self):
        self.assertIn('gst-libav', profile_packages('arch-gnome'))
        self.assertNotIn('gst-libav', profile_packages('arch-kde'))
        base = re.search(r'(?ms)^packages=\((.*?)\)\n', BUILD_IMAGE).group(1).split()
        self.assertNotIn('gst-libav', base + profile_packages('arch-minimal'))

    def test_desktop_selects_aurora_xwayland_when_in_the_snapshot(self):
        # Exercise the selection between repository sync and the first transaction.
        start = BUILD_IMAGE.index('\nPY\nfi\n', BUILD_IMAGE.index('pacman -Sy;')) + len('\nPY\nfi\n')
        end = BUILD_IMAGE.index('chroot "$mountroot" pacman -Sup', start)
        selector = '''
set -euo pipefail
profile=$1
mountroot=/fixture
packages=(base)
chroot() {
    case $* in
        "/fixture pacman -Slq aurora") printf '%s\\n' "$snapshot" ;;
        "/fixture pacman -Sgq gnome") printf '%s\\n' $GNOME_GROUP ;;
        *) return 2 ;;
    esac
}
snapshot=$2
''' + BUILD_IMAGE[start:end] + 'printf "%s\\n" "${packages[@]}"'
        gnome = [p for p in GNOME_GROUP if p not in GNOME_REPLACED] + ['gnome-tweaks']
        for profile in PROFILES:
            with self.subTest(profile=profile):
                extra = gnome if profile == 'arch-gnome' else []
                self.assertEqual(bash(selector, profile, 'xorg-xwayland-aurora-debug').split(), ['base'] + extra)
                expected = ['base'] if profile == 'arch-minimal' else ['base', 'aurora/xorg-xwayland-aurora']
                self.assertEqual(bash(selector, profile, 'aura\nxorg-xwayland-aurora\nzlib').split(), expected + extra)

    def test_gnome_installs_the_stock_gnome_group(self):
        # archinstall's GNOME profile installs the gnome group and gnome-tweaks.
        # Aurora's forks replace the group's shell, Settings and settings daemon,
        # and Aurora's Firefox replaces Epiphany; everything else is stock.
        block = BUILD_IMAGE[BUILD_IMAGE.index('if [[ $profile == arch-gnome ]]; then\n  mapfile -t gnome_group'):]
        block = block[:block.index('\nfi\n') + 4]
        script = 'set -euo pipefail\nprofile=$1\nmountroot=/fixture\npackages=()\nchroot() { printf "%s\\n" $GNOME_GROUP; }\n' + block + 'printf "%s\\n" "${packages[@]}"'
        got = bash(script, 'arch-gnome').split()
        self.assertEqual(got, [p for p in GNOME_GROUP if p not in GNOME_REPLACED] + ['gnome-tweaks'])
        for name in ('gnome-software', 'gnome-text-editor', 'gnome-calculator', 'loupe', 'papers', 'gnome-console',
                     'gnome-system-monitor', 'gnome-disk-utility', 'gvfs-mtp', 'gnome-calendar'):
            self.assertIn(name, got)
        self.assertFalse(set(GNOME_REPLACED) & set(got))
        self.assertEqual(bash(script, 'arch-kde').split(), [])
        # A broken or empty group fails the build instead of shipping a bare desktop.
        with self.assertRaises(subprocess.CalledProcessError):
            subprocess.run(['bash', '-c', script, 'test', 'arch-gnome'], check=True, capture_output=True,
                           env={**os.environ, 'GNOME_GROUP': 'baobab nautilus'})
        # One terminal, as stock GNOME: Console, not gnome-terminal beside it.
        self.assertNotIn('gnome-terminal', profile_packages('arch-gnome'))
        self.assertIn('gnome-console', profile_packages('arch-gnome'))

    def test_gnome_dash_pins_installed_apps_with_firefox(self):
        override = (ROOT/'packages/aurora-gnome-topbar/60_aurora-favorites.gschema.override').read_text()
        favorites = re.search(r"(?m)^favorite-apps=\[(.*)\]$", override).group(1)
        apps = re.findall(r"'([^']+)'", favorites)
        self.assertEqual(apps[0], 'firefox.desktop')
        self.assertNotIn('org.gnome.Epiphany.desktop', apps)
        desktop_ids = {'firefox': 'firefox.desktop', 'gnome-calendar': 'org.gnome.Calendar.desktop',
                       'nautilus': 'org.gnome.Nautilus.desktop', 'gnome-software': 'org.gnome.Software.desktop',
                       'gnome-text-editor': 'org.gnome.TextEditor.desktop',
                       'gnome-calculator': 'org.gnome.Calculator.desktop'}
        installed = set(profile_packages('arch-gnome')) | (set(GNOME_GROUP) - set(GNOME_REPLACED))
        for app in apps:
            self.assertIn(app, desktop_ids.values(), app)
            self.assertIn(next(p for p, d in desktop_ids.items() if d == app), installed, app)
        pkgbuild = (ROOT/'packages/aurora-gnome-topbar/PKGBUILD').read_text()
        self.assertIn('/usr/share/glib-2.0/schemas/60_aurora-favorites.gschema.override', pkgbuild)

    def test_splash_and_hook_are_configured_before_the_initramfs(self):
        initramfs = BUILD_IMAGE.index('chroot "$mountroot" mkinitcpio -P')
        theme = BUILD_IMAGE.index('chroot "$mountroot" plymouth-set-default-theme aurora\n')
        hook = BUILD_IMAGE.index('/etc/mkinitcpio.conf.d/95-aurora-plymouth.conf')
        self.assertLess(theme, initramfs)
        self.assertLess(hook, initramfs)
        self.assertIn('if [[ $profile != arch-minimal ]]; then\n  # The splash theme', BUILD_IMAGE)

    def test_desktop_initramfs_compression(self):
        common = ROOT/'packages/aurora-boot/90-aurora.conf'
        dropin = heredoc('etc/mkinitcpio.conf.d/95-aurora-plymouth.conf')
        show = 'source "$1"; eval "$2"; printf "%s\\n" "$COMPRESSION" "${COMPRESSION_OPTIONS[@]}"'
        self.assertEqual(bash(show, str(common), dropin).splitlines(), ['zstd', '-12', '-T2'])

    def test_plymouth_follows_systemd_and_keeps_the_aurora_hook_order(self):
        common = ROOT/'packages/aurora-boot/90-aurora.conf'
        dropin = heredoc('etc/mkinitcpio.conf.d/95-aurora-plymouth.conf')
        expected = []
        for hook in bash('source "$1"; printf "%s\\n" "${HOOKS[@]}"', str(common)).split():
            expected.append(hook)
            if hook == 'systemd':
                expected.append('plymouth')
        self.assertEqual(expected[:3], ['base', 'systemd', 'plymouth'])
        self.assertLess(expected.index('plymouth'), expected.index('sd-encrypt'))
        # The drop-in leaves no helper variables behind in mkinitcpio's shell.
        show = 'source "$1"; eval "$2"; [[ -z ${_aurora_hook+x}${_aurora_hooks+x} ]]; printf "%s\\n" "${HOOKS[@]}"'
        self.assertEqual(bash(show, str(common), dropin).split(), expected)
        # Reading the drop-in twice, or after a plymouth hook elsewhere, leaves one plymouth.
        self.assertEqual(bash('source "$1"; HOOKS+=(plymouth); eval "$2"; eval "$2"; printf "%s\\n" "${HOOKS[@]}"',
                              str(common), dropin).split(), expected)
        self.assertEqual(bash('HOOKS="base systemd block"; eval "$1"; printf "%s\\n" "${HOOKS[@]}"', dropin).split(),
                         ['base', 'systemd', 'plymouth', 'block'])
        # mkinitcpio reads drop-ins in version order after the main file.
        names = bash('printf "%s\\n" 95-aurora-plymouth.conf 90-aurora.conf | sort -V').split()
        self.assertEqual(names, ['90-aurora.conf', '95-aurora-plymouth.conf'])

    def test_only_desktops_boot_to_the_splash(self):
        block = re.search(r"(?m)^cmdline='.*\n.*\n", BUILD_IMAGE).group(0)
        for profile in PROFILES:
            words = bash(f'profile=$1; {block} printf "%s" "$cmdline"', profile).split()
            self.assertEqual(words[:4], ['quiet', 'loglevel=3', 'rd.udev.log_level=3', 'systemd.show_status=auto'])
            self.assertEqual('splash' in words, profile != 'arch-minimal', profile)
        self.assertIn('printf \'GRUB_CMDLINE_LINUX_DEFAULT="%s"\\n\' "$cmdline" >> "$mountroot/etc/default/grub"', BUILD_IMAGE)

    def test_kde_ships_plasma_wallpapers_and_signs_in_with_plasma_login(self):
        kde = profile_packages('arch-kde')
        self.assertIn('plasma-workspace-wallpapers', kde)
        # Plasma Login's greeter runs on KWin Wayland at the display's scale;
        # SDDM's runs on Xorg at 96 DPI and drew the login screen at 1x.
        self.assertIn('plasma-login-manager', kde)
        self.assertNotIn('sddm', kde)
        self.assertNotIn('sddm.conf.d', BUILD_IMAGE)
        self.assertNotIn('sddm.service.d', BUILD_IMAGE)

    def test_every_profile_draws_on_the_display_console(self):
        self.assertRegex(BUILD_IMAGE, r"(?m)^cmdline='[^']*\bconsole=tty0\b[^']*'$")

    def test_kde_display_manager_checks_fail_the_build(self):
        # Run build-image's own KDE checks against stub roots: chroot answers
        # for systemctl as an image with the given units would.
        block = re.search(r'(?ms)^if \[\[ \$profile == arch-kde \]\]; then\n  # Plasma Setup writes.*?^fi\n',
                          BUILD_IMAGE).group(0)
        stub = '''chroot() { shift; case "$*" in
          "systemctl is-enabled plasmalogin.service") echo "$PLASMALOGIN"; [[ $PLASMALOGIN == enabled ]];;
          "systemctl is-enabled --quiet sddm.service") [[ $SDDM == enabled ]];;
          *) return 2;; esac; }
        '''
        def run(plasmalogin, sddm, alias):
            with tempfile.TemporaryDirectory() as mountroot:
                units = Path(mountroot, 'etc/systemd/system')
                units.mkdir(parents=True)
                (units / 'display-manager.service').symlink_to(f'/usr/lib/systemd/system/{alias}')
                # The build carries on after the block, as build-image does.
                return subprocess.run(['bash', '-c', 'set -euo pipefail; profile=arch-kde; mountroot=$1; ' + stub + block
                                       + 'true\n',
                                       'test', mountroot], text=True, capture_output=True,
                                      env={**os.environ, 'PLASMALOGIN': plasmalogin, 'SDDM': sddm}).returncode
        self.assertEqual(run('enabled', 'disabled', 'plasmalogin.service'), 0)
        self.assertNotEqual(run('enabled', 'enabled', 'plasmalogin.service'), 0)
        self.assertNotEqual(run('disabled', 'disabled', 'plasmalogin.service'), 0)
        self.assertNotEqual(run('enabled', 'disabled', 'sddm.service'), 0)

    def test_desktops_boot_to_the_greeter_and_minimal_to_the_console(self):
        for profile, target in [('arch-kde', 'graphical'), ('arch-gnome', 'graphical'), ('*', 'multi-user')]:
            self.assertRegex(BUILD_IMAGE, r'(?m)^  ' + re.escape(profile) + r'\).*systemctl set-default '
                             + target + r'\.target;;$')


class PlasmaSetupRecipeTests(unittest.TestCase):
    def recipe(self, expression):
        return bash('cd "$1"; source ./PKGBUILD; ' + expression, str(ROOT/'packages/plasma-setup')).split('\n')[:-1]

    def test_release_tarball_is_digest_pinned(self):
        version, = self.recipe('printf "%s\\n" "$pkgver"')
        source, *patches = self.recipe('printf "%s\\n" "${source[@]}"')
        digests = self.recipe('printf "%s\\n" "${sha256sums[@]}"')
        self.assertEqual(source, f'https://download.kde.org/stable/plasma/{version}/plasma-setup-{version}.tar.xz')
        self.assertEqual(len(digests), 1 + len(patches))
        for digest in digests:
            self.assertRegex(digest, r'^[0-9a-f]{64}$')
        for patch in patches:
            self.assertTrue((ROOT/'packages/plasma-setup'/patch).is_file(), patch)

    def test_setup_user_files_stay_non_executable(self):
        # A recursive mode of 0750 made the setup user's autostart entry
        # executable, and systemd's autostart generator warns about that.
        patch = (ROOT/'packages/plasma-setup/0001-tmpfiles-keep-the-setup-user-s-files-non-executable.patch').read_text()
        self.assertIn('-Z /run/plasma-setup 0750 plasma-setup plasma-setup - -\n', patch)
        self.assertIn('+Z /run/plasma-setup ~0750 plasma-setup plasma-setup - -\n', patch)
        self.assertIn('0001-tmpfiles-keep-the-setup-user-s-files-non-executable.patch',
                      (ROOT/'packages/plasma-setup/PKGBUILD').read_text())

    def test_runtime_dependencies_cover_the_wizard_modules(self):
        depends = set(self.recipe('printf "%s\\n" "${depends[@]}"'))
        for name in ['kirigami-addons', 'plasma-nm', 'qt6-location', 'qt6-base', 'qt6-declarative', 'qt6-svg',
                     'kauth', 'kcoreaddons', 'ki18n', 'kpackage', 'kconfig', 'libkscreen', 'kwindowsystem',
                     'plasma-workspace', 'plasma-desktop', 'kirigami', 'kitemmodels', 'polkit', 'shadow', 'systemd']:
            self.assertIn(name, depends)
        self.assertEqual(self.recipe('printf "%s\\n" "${arch[@]}"'), ['aarch64'])

    def test_helpers_install_where_the_unit_and_autostart_expect_them(self):
        recipe = (ROOT/'packages/plasma-setup/PKGBUILD').read_text()
        self.assertIn('-DCMAKE_INSTALL_PREFIX=/usr', recipe)
        self.assertIn('-DKDE_INSTALL_LIBEXECDIR=lib', recipe)
        self.assertIn('DESTDIR="$pkgdir" cmake --install build', recipe)


if __name__ == '__main__':
    unittest.main()
