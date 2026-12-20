"""Exercise the keyboard backlight pacman scriptlet without contacting systemd."""
from pathlib import Path
import subprocess
import unittest

PACKAGE = Path(__file__).resolve().parents[1] / 'packages/aurora-kbd-light'
UNIT = 'aurora-kbd-light.service'
DISPLAY_PRESET = '--global --preset-mode=enable-only preset aurora-display-light.service'
PRESETS = [f'--preset-mode=enable-only preset {UNIT}', DISPLAY_PRESET]
CHECK = f'-q is-enabled {UNIT}'


class KeyboardLightInstallTests(unittest.TestCase):
    def calls(self, action='post_install', *, booted=True, chroot=False, enabled=True,
              old_version='0.1.0-9', start_fails=False):
        # Preserve the call log even when the scriptlet redirects systemctl output.
        stub = """
exec 3>&1
systemd-notify() { [[ $1 == --booted && $BOOTED == 1 ]]; }
systemd-detect-virt() { [[ $* == *--chroot* && $CHROOT == 1 ]]; }
systemctl() {
    echo "$*" >&3
    case "$*" in
        *is-enabled*) [[ $ENABLED == 1 ]] ;;
        *' start '*) [[ $START_FAILS == 0 ]] ;;
    esac
}
vercmp() { [[ $1 == 0.1.0-5 && $2 == 0.1.0-6 ]] && echo -1 || echo 1; }
"""
        script = (PACKAGE / 'aurora-kbd-light.install').read_text()
        result = subprocess.run(
            ['bash', '-c', stub + script + '\n' + action + ' 0.1.0-10 "$OLD_VERSION"'],
            env={'BOOTED': str(int(booted)), 'CHROOT': str(int(chroot)),
                 'ENABLED': str(int(enabled)), 'START_FAILS': str(int(start_fails)),
                 'OLD_VERSION': old_version}, text=True, capture_output=True, check=True)
        return result.stdout.splitlines()

    def test_live_install_starts_enabled_unit_without_waiting_for_another_add(self):
        for fails in (False, True):
            with self.subTest(start_fails=fails):
                self.assertEqual(self.calls(start_fails=fails),
                                 PRESETS + [CHECK, f'--no-block start {UNIT}'])

    def test_disabled_or_masked_unit_is_left_alone(self):
        self.assertEqual(self.calls(enabled=False), PRESETS + [CHECK])

    def test_image_install_only_applies_presets(self):
        self.assertEqual(self.calls(booted=False), PRESETS)
        self.assertEqual(self.calls(chroot=True), PRESETS)

    def test_upgrade_keeps_stopped_units_stopped_and_presets_display_only_once(self):
        restart = [f'try-restart {UNIT}']
        self.assertEqual(self.calls('post_upgrade'), restart)
        self.assertEqual(self.calls('post_upgrade', old_version='0.1.0-5'),
                         [DISPLAY_PRESET] + restart)
