"""Guardrails for aurora-system-fixes SDR-safe mpv defaults and Omarchy coexistence."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXES = ROOT / 'packages/aurora-system-fixes'


def parse_mpv_conf(text):
    """Split an mpv.conf into (top_level_options, {profile: options}) dictionaries."""
    top = {}
    profiles = {}
    current = top
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('[') and line.endswith(']'):
            current = profiles.setdefault(line[1:-1], {})
            continue
        key, sep, value = line.partition('=')
        assert sep == '=', f'unexpected mpv.conf line: {raw!r}'
        current[key.strip()] = value.strip()
    return top, profiles


class MpvDefaultsTests(unittest.TestCase):
    def test_mpv_conf_avoids_sdr_rgba16f_and_async_queues_while_preserving_hdr(self):
        top, profiles = parse_mpv_conf((FIXES / 'mpv.conf').read_text())
        self.assertEqual(top.get('hwdec'), 'auto-safe')
        self.assertEqual(top.get('vulkan-async-compute'), 'no')
        self.assertEqual(top.get('vulkan-async-transfer'), 'no')
        self.assertNotIn('target-colorspace-hint', top)

        self.assertIn('aurora-sdr', profiles)
        sdr = profiles['aurora-sdr']
        self.assertEqual(sdr.get('target-colorspace-hint'), 'no')
        self.assertEqual(sdr.get('profile-restore'), 'copy')
        cond = sdr.get('profile-cond', '')
        self.assertIn('get("video-params/gamma") ~= nil', cond)
        for trc in ('pq', 'hlg', 'scrgb', 'v-log', 's-log1', 's-log2'):
            self.assertIn(f'get("video-params/gamma") ~= "{trc}"', cond)
        self.assertIn('get("video-params/colormatrix") ~= "dolbyvision"', cond)
        self.assertIn('get("video-params/sig-peak", 1) <= 1', cond)
        for prim in ('bt.709', 'bt.601-525', 'bt.601-625'):
            self.assertIn(f'get("video-params/primaries") == "{prim}"', cond)
        non_comment = [l.strip() for l in (FIXES / 'mpv.conf').read_text().splitlines()
                       if l.strip() and not l.strip().startswith('#')]
        self.assertEqual(non_comment[-1], '[default]')
        self.assertNotIn('target-colorspace-hint', cond)

    def test_tmpfiles_populates_etc_mpv_without_pacman_ownership_or_omarchy_conflict(self):
        lines = [l.strip() for l in (FIXES / 'zz-aurora-mpv.conf').read_text().splitlines()
                 if l.strip() and not l.strip().startswith('#')]
        self.assertEqual(lines, ['C /etc/mpv/mpv.conf - - - - /usr/share/aurora/mpv/mpv.conf'])
        self.assertGreater('zz-aurora-mpv.conf', 'omarchy-mac-mpv.conf')

        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / 'pkg'
            subprocess.run(
                ['bash', '-ec', 'source PKGBUILD; pkgdir=$1; package', 'bash', str(stage)],
                cwd=FIXES, check=True,
            )
            self.assertTrue((stage / 'usr/share/aurora/mpv/mpv.conf').is_file())
            self.assertTrue((stage / 'usr/lib/tmpfiles.d/zz-aurora-mpv.conf').is_file())
            # Must not own /etc/mpv/mpv.conf directly or upgrades conflict with
            # existing Omarchy installs whose tmpfiles.d created it unowned.
            self.assertFalse((stage / 'etc/mpv/mpv.conf').exists())

            tmpfiles = shutil.which('systemd-tmpfiles')
            if not tmpfiles:
                return

            # 1. Fresh ALARM root: populates /etc/mpv/mpv.conf from Aurora defaults.
            alarm_root = Path(tmp) / 'alarm-root'
            (alarm_root / 'usr/share/aurora/mpv').mkdir(parents=True)
            (alarm_root / 'usr/lib/tmpfiles.d').mkdir(parents=True)
            shutil.copy2(stage / 'usr/share/aurora/mpv/mpv.conf',
                         alarm_root / 'usr/share/aurora/mpv/mpv.conf')
            shutil.copy2(stage / 'usr/lib/tmpfiles.d/zz-aurora-mpv.conf',
                         alarm_root / 'usr/lib/tmpfiles.d/zz-aurora-mpv.conf')
            subprocess.run([tmpfiles, '--create', f'--root={alarm_root}'], check=True)
            self.assertEqual(
                (alarm_root / 'etc/mpv/mpv.conf').read_text(),
                (FIXES / 'mpv.conf').read_text(),
            )

            # 2. Existing user-edited /etc/mpv/mpv.conf is preserved untouched.
            (alarm_root / 'etc/mpv/mpv.conf').write_text('hwdec=no\n')
            subprocess.run([tmpfiles, '--create', f'--root={alarm_root}'], check=True)
            self.assertEqual((alarm_root / 'etc/mpv/mpv.conf').read_text(), 'hwdec=no\n')

            # 3. Omarchy coexistence: omarchy-mac-mpv.conf sorts earlier and wins.
            omarchy_root = Path(tmp) / 'omarchy-root'
            (omarchy_root / 'usr/share/aurora/mpv').mkdir(parents=True)
            (omarchy_root / 'usr/share/omarchy-mac/mpv').mkdir(parents=True)
            (omarchy_root / 'usr/lib/tmpfiles.d').mkdir(parents=True)
            shutil.copy2(stage / 'usr/share/aurora/mpv/mpv.conf',
                         omarchy_root / 'usr/share/aurora/mpv/mpv.conf')
            shutil.copy2(stage / 'usr/lib/tmpfiles.d/zz-aurora-mpv.conf',
                         omarchy_root / 'usr/lib/tmpfiles.d/zz-aurora-mpv.conf')
            (omarchy_root / 'usr/share/omarchy-mac/mpv/mpv.conf').write_text('# omarchy default\n')
            (omarchy_root / 'usr/lib/tmpfiles.d/omarchy-mac-mpv.conf').write_text(
                'C /etc/mpv/mpv.conf - - - - /usr/share/omarchy-mac/mpv/mpv.conf\n'
            )
            res = subprocess.run(
                [tmpfiles, '--create', f'--root={omarchy_root}'],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(res.returncode, 0)
            self.assertEqual((omarchy_root / 'etc/mpv/mpv.conf').read_text(), '# omarchy default\n')

    def test_mpv_parses_config_without_warnings(self):
        mpv = shutil.which('mpv')
        if not mpv:
            self.skipTest('mpv not installed')
        res = subprocess.run(
            [mpv, '--no-config', f'--include={FIXES / "mpv.conf"}', '--show-profile=aurora-sdr'],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(res.stderr, '')
        self.assertIn('Profile aurora-sdr:', res.stdout)
        self.assertIn('target-colorspace-hint=no', res.stdout)


if __name__ == '__main__':
    unittest.main()
