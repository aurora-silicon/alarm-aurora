"""When load-driver waits for the enclave and when it stops.

It waits only while diag/keystore says the bring-up is still running
("unknown"), probes trusted keys once after that, and stops at once when
there is nothing to wait for:

- no *.sep device: the kernel enabled no SEP on this Mac (no apple_sep
  platform profile for the SoC or board; aurora-sep.service held the boot
  for 120 s on a J614c before that was handled);
- diag/keystore "closed": the bring-up ended without the key store, which
  is final for the boot;
- a probe that failed after the bring-up ended: the driver's answer does not
  change within the boot, so a retry only held the boot.
"""

import os
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / 'packages/aurora-sep'
LOAD_DRIVER = PACKAGE / 'load-driver'
BWRAP = shutil.which('bwrap')

# keyctl that seals and loads keys, as on a Mac whose key store is open.
KEYCTL_WORKS = '''
echo "$*" >>"$KEYCTL_LOG"
case "$1" in
padd) cat >/dev/null; echo 123 ;;
pipe) echo 0123abcd ;;
esac
exit 0
'''

# keyctl that never gets a sealed key back.
KEYCTL_FAILS = '''
echo "$*" >>"$KEYCTL_LOG"
exit 1
'''


class LoadDriverWaitTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        tmp = Path(self.tmpdir.name)
        self.sysfs = tmp / 'devices'
        self.sysfs.mkdir()
        self.driver = tmp / 'drivers' / 'apple_sep'
        self.driver.mkdir(parents=True)
        self.bin_dir = tmp / 'bin'
        self.bin_dir.mkdir()
        self.keyctl_log = tmp / 'keyctl.log'
        self.keyctl_log.write_text('')
        # Its scratch folder is in /run, which only root may write; the test
        # runs unprivileged, so give it one in the test's own folder.
        scratch = shlex.quote(f'{tmp}/aurora-sep-load.XXXXXX')
        self.stub('modprobe', 'exit 0')
        self.stub('mktemp', f'exec {shlex.quote(shutil.which("mktemp"))} -d {scratch}')
        self.stub('keyctl', KEYCTL_FAILS)
        self.env = dict(os.environ, PATH=f'{self.bin_dir}:{os.environ["PATH"]}',
                        AURORA_SEP_SESSION='1', AURORA_SEP_SYSFS=str(self.sysfs),
                        AURORA_SEP_READY_TIMEOUT='20', KEYCTL_LOG=str(self.keyctl_log))

    def tearDown(self):
        self.tmpdir.cleanup()

    def stub(self, name, body):
        path = self.bin_dir / name
        path.write_text(f'#!/bin/sh\n{body}\n')
        path.chmod(0o755)

    def diag(self, **attrs):
        diag = self.sysfs / '2c3800000.sep' / 'diag'
        diag.mkdir(parents=True, exist_ok=True)
        for name, value in attrs.items():
            (diag / name).write_text(f'{value}\n')
        return diag

    def probes(self):
        return [l for l in self.keyctl_log.read_text().splitlines() if l.startswith('padd trusted aurora-sep-check')]

    def run_load_driver(self):
        start = time.monotonic()
        done = subprocess.run(['sh', str(LOAD_DRIVER)], env=self.env, capture_output=True,
                              text=True, check=False, timeout=60)
        return done, time.monotonic() - start

    def test_no_sep_device_returns_at_once(self):
        done, took = self.run_load_driver()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertLess(took, 5)
        self.assertIn('enabled no SEP', done.stderr)
        self.assertEqual(self.probes(), [])

    def test_without_diag_the_probe_runs_once(self):
        # A kernel without diag/keystore waits for the bring-up inside the
        # first trusted-key call; its answer is final.
        (self.sysfs / '2c3800000.sep').mkdir()
        done, took = self.run_load_driver()
        self.assertEqual(done.returncode, 1)
        self.assertLess(took, 5)
        self.assertNotIn('enabled no SEP', done.stderr)
        self.assertIn('did not seal and unseal', done.stderr)
        self.assertEqual(len(self.probes()), 1)

    def test_a_keybag_the_driver_gave_up_on_is_named(self):
        # An unfinished create the driver can't clear: no key seals this boot.
        self.diag(keystore='open', keybag='failed')
        done, took = self.run_load_driver()
        self.assertEqual(done.returncode, 1)
        self.assertLess(took, 5)
        self.assertIn("run 'aurora-xart status'", done.stderr)
        self.assertNotIn('did not seal and unseal', done.stderr)
        self.assertEqual(len(self.probes()), 1)

    def test_a_closed_key_store_stops_at_once_without_a_probe(self):
        self.diag(keystore='closed', keybag='unknown')
        done, took = self.run_load_driver()
        self.assertEqual(done.returncode, 1)
        self.assertLess(took, 5)
        self.assertIn('key store did not open', done.stderr)
        self.assertEqual(self.probes(), [])

    def test_a_failed_probe_after_the_bring_up_is_not_retried(self):
        self.diag(keystore='open', keybag='present')
        done, took = self.run_load_driver()
        self.assertEqual(done.returncode, 1)
        self.assertLess(took, 5)
        self.assertIn('did not seal and unseal a trusted key (key store open, keybag present)',
                      done.stderr)
        self.assertEqual(len(self.probes()), 1)

    def test_a_bring_up_that_never_ends_times_out_without_a_probe(self):
        self.diag(keystore='unknown', keybag='unknown')
        self.env['AURORA_SEP_READY_TIMEOUT'] = '1'
        done, took = self.run_load_driver()
        self.assertEqual(done.returncode, 1)
        self.assertIn('bring-up did not end within 1 s', done.stderr)
        self.assertEqual(self.probes(), [])

    def test_the_probe_waits_for_the_bring_up_to_end(self):
        diag = self.diag(keystore='unknown', keybag='unknown')
        self.stub('keyctl', KEYCTL_WORKS)
        opened = []

        def open_key_store():
            time.sleep(1)
            # Nothing may have probed while the bring-up still ran.
            opened.append(self.probes())
            (diag / 'keystore').write_text('open\n')

        writer = threading.Thread(target=open_key_store)
        writer.start()
        done, took = self.run_load_driver()
        writer.join()
        self.assertEqual(opened, [[]])
        self.assertGreaterEqual(took, 1)
        self.assertIn('trusted keys work after', done.stderr)
        self.assertEqual(len(self.probes()), 1)

    def test_a_timeout_that_is_not_whole_seconds_is_refused(self):
        self.env['AURORA_SEP_READY_TIMEOUT'] = '1.5'
        done, _ = self.run_load_driver()
        self.assertEqual(done.returncode, 2)
        self.assertIn('whole seconds', done.stderr)

    def bind_sep(self, **attrs):
        diag = self.diag(**attrs)
        (self.driver / diag.parent.name).symlink_to(diag.parent)
        return diag

    def check_keystore_profile(self, expected):
        self.env['AURORA_SEP_SESSION'] = '0'
        done = subprocess.run(['sh', str(LOAD_DRIVER), '--check-keystore-profile'],
                              env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(done.returncode, expected, done.stderr)
        self.assertEqual(self.keyctl_log.read_text(), '')
        if expected == 1:
            self.assertEqual(done.stderr.splitlines(),
                             ['aurora-sep-load: sleep-only SEP profile active; skipping keystore check'])
        else:
            self.assertEqual(done.stderr, '')

    def test_a_sleep_only_profile_skips_after_modprobe_binds_the_device(self):
        diag = self.diag(profile='T6030/J516s (sleep only)')
        self.stub('modprobe', '[ "$*" = apple_sep ] && '
                  f'ln -s {shlex.quote(str(diag.parent))} '
                  f'{shlex.quote(str(self.driver / diag.parent.name))}')
        self.check_keystore_profile(1)

    def test_sleep_only_attribute_without_profile_skips(self):
        self.bind_sep(sleep_only='1')
        self.check_keystore_profile(1)

    def test_an_already_bound_touch_id_profile_continues(self):
        self.bind_sep(profile='T8103/J313', sleep_only='0')
        self.check_keystore_profile(0)

    def test_a_bound_device_without_profile_continues(self):
        self.bind_sep(keystore='open')
        self.check_keystore_profile(0)

    def test_an_unreadable_profile_continues(self):
        profile = self.bind_sep() / 'profile'
        profile.symlink_to(profile.name)
        self.check_keystore_profile(0)

    def test_an_unbound_sleep_only_platform_device_continues(self):
        self.diag(profile='T6030/J516s (sleep only)')
        self.check_keystore_profile(0)

    def test_module_load_failure_is_a_failed_condition(self):
        self.stub('modprobe', 'exit 1')
        self.check_keystore_profile(255)

    def unit_conditions(self, unit, sandbox=()):
        scripts = {'aurora-sep-load': LOAD_DRIVER,
                   'touchid-setup-needed': PACKAGE / 'touchid-setup-needed'}
        lines = (PACKAGE / unit).read_text().split('[Service]', 1)[1].splitlines()
        # systemd sets up StateDirectory before running any conditions.
        self.assertFalse(any(line.startswith('StateDirectory=') for line in lines))
        for line in lines:
            if not line.startswith('ExecCondition='):
                continue
            argv = shlex.split(line.split('=', 1)[1])
            script = scripts.get(Path(argv[0]).name)
            if script:
                argv = ['sh', str(script), *argv[1:]]
            result = subprocess.run([*sandbox, *argv], env=self.env,
                                    capture_output=True, text=True, timeout=5)
            if result.returncode != 0:
                return result.returncode, result.stderr
        return 0, ''

    @unittest.skipUnless(BWRAP, 'needs bubblewrap for a read-only /var/lib')
    def test_sleep_only_units_skip_on_first_boot_with_read_only_var_lib(self):
        tmp = Path(self.tmpdir.name)
        var_lib = tmp / 'var-lib'
        var_lib.mkdir()
        self.env['AURORA_TOUCHID_FILES'] = '/var/lib/aurora-sep/touchid-files'
        self.env['AURORA_SEP_RUN'] = str(tmp / 'run')
        diag = self.diag(profile='T6030/J516s (sleep only)', sleep_only='1')
        binding = self.driver / diag.parent.name
        self.stub('modinfo', "printf '%s\\n' /modules/apple_sep.ko")
        self.stub('modprobe', '[ "$*" = apple_sep ] && '
                  f'ln -sfn {shlex.quote(str(diag.parent))} {shlex.quote(str(binding))}')

        sandbox = [BWRAP, '--unshare-user', '--uid', '0', '--gid', '0',
                   '--ro-bind', '/', '/', '--bind', str(tmp), str(tmp),
                   '--ro-bind', str(var_lib), '/var/lib', '--dev', '/dev']
        probe = subprocess.run([*sandbox, 'true'], capture_output=True, text=True, timeout=5)
        if probe.returncode:
            self.skipTest(probe.stderr.strip())
        for fingerprint in (False, True):
            devices = ['--dev-bind', '/dev/null', '/dev/sep-bio'] if fingerprint else []
            for unit, operation in [('aurora-sep.service', 'keystore check'),
                                    ('aurora-touchid-setup.service', 'Touch ID setup')]:
                with self.subTest(fingerprint=fingerprint, unit=unit):
                    binding.unlink(missing_ok=True)
                    code, stderr = self.unit_conditions(unit, [*sandbox, *devices, '--'])
                    self.assertEqual(code, 1, stderr)
                    self.assertIn(f'skipping {operation}', stderr)
                    self.assertTrue(binding.is_symlink())
                    self.assertEqual(list(var_lib.iterdir()), [])

    def test_touchid_setup_first_boot_checks_the_bound_profile(self):
        self.env['AURORA_TOUCHID_FILES'] = str(Path(self.tmpdir.name) / 'touchid-files')
        self.env['AURORA_SEP_RUN'] = str(Path(self.tmpdir.name) / 'run')
        diag = self.bind_sep(sleep_only='1')
        code, stderr = self.unit_conditions('aurora-touchid-setup.service')
        self.assertEqual(code, 1, stderr)
        self.assertIn('skipping Touch ID setup', stderr)
        (diag / 'sleep_only').write_text('0\n')
        self.assertEqual(self.unit_conditions('aurora-touchid-setup.service'), (0, ''))
        (self.driver / diag.parent.name).unlink()
        self.stub('modprobe', 'exit 1')
        self.assertEqual(self.unit_conditions('aurora-touchid-setup.service'), (0, ''))


if __name__ == '__main__':
    unittest.main()
