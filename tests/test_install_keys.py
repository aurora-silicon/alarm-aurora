"""aurora-install-keys: each Mac makes its own BrlAPI key and default TLS pair, once."""
import configparser
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages/aurora-system-fixes'
SCRIPT = PACKAGE / 'aurora-install-keys'
UNIT = PACKAGE / 'aurora-install-keys.service'
DAY = 86400
MADE = 'openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 -subj "/CN=$name"'


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


@unittest.skipUnless(shutil.which('openssl') and shutil.which('mcookie'), 'needs openssl and mcookie')
class InstallKeysTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.root, self.bin = base / 'root', base / 'bin'
        self.brlapi = self.root / 'etc/brlapi.key'
        self.key = self.root / 'etc/ssl/private/ssl-cert-snakeoil.key'
        self.certs = self.root / 'etc/ssl/certs'
        self.cert = self.certs / 'ssl-cert-snakeoil.pem'
        self.state = self.root / 'var/lib/aurora/install-keys-done'
        self.key.parent.mkdir(parents=True)
        self.certs.mkdir()
        # The image was sealed a minute from now, so files made here are from
        # its build; the Mac's own files are dated later where that matters.
        self.sealed = int(time.time()) + 60
        seal = self.root / 'usr/lib/aurora/image-format'
        write(seal, 'aurora-btrfs-v1\n')
        os.utime(seal, (self.sealed, self.sealed))
        self.tool('vstp', 'exit 0')
        self.tool('make-ssl-cert', 'exit 9')
        self.tool('getent', 'exit 2')
        # Stands in for make-ssl-cert in its mount namespace; $6 is the
        # staging directory. The real one runs in the container test.
        self.tool('unshare', f'name=mac; {MADE} -keyout "$6/private/ssl-cert-snakeoil.key" '
                  '-out "$6/certs/ssl-cert-snakeoil.pem" 2>/dev/null')

    def tool(self, name, body):
        write(self.bin / name, f'#!/bin/bash\n{body}\n', 0o755)

    def pair(self, key=None, cert=None):
        subprocess.run(['bash', '-c', f'name=builder; {MADE} -keyout "$1" -out "$2"', '-',
                        str(key or self.key), str(cert or self.cert)], check=True, stderr=subprocess.DEVNULL)
        (key or self.key).chmod(0o640)

    def image(self):
        write(self.brlapi, '0123456789abcdef0123456789abcdef\n', 0o640)
        self.pair()
        os.symlink(self.cert.name, self.certs / '01234567.0')

    def date(self, when, *paths):
        for path in paths:
            os.utime(path, (when, when))

    def run_script(self, path=None):
        result = subprocess.run(['bash', str(SCRIPT)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                env={'AURORA_KEYS_ROOT': str(self.root),
                                     'AURORA_KEYS_PATH': str(path or f'{self.bin}:/usr/sbin:/usr/bin:/sbin:/bin')})
        self.assertNotIn('PRIVATE KEY', result.stdout)
        if self.brlapi.is_file():
            self.assertNotIn(self.brlapi.read_text().strip(), result.stdout)
        return result

    def contents(self):
        return [path.read_text() if path.exists() else None for path in (self.brlapi, self.key, self.cert)]

    def assert_pair(self):
        public = [subprocess.check_output(['openssl', *arguments]) for arguments in (
            ('pkey', '-in', self.key, '-pubout'), ('x509', '-in', self.cert, '-noout', '-pubkey'))]
        self.assertEqual(*public)
        name = subprocess.check_output(['openssl', 'x509', '-in', self.cert, '-noout', '-hash'], text=True).strip()
        links = [path.name for path in self.certs.iterdir() if path.is_symlink()]
        self.assertEqual(links, [f'{name}.0'])
        self.assertFalse((self.key.parent / '.aurora-new').exists())

    def test_keys_of_the_image_build_are_made_again_once(self):
        self.image()
        before = self.contents()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout)
        after = self.contents()
        for old, new in zip(before, after):
            self.assertNotEqual(old, new)
        self.assertRegex(after[0], r'\A[0-9a-f]{32}\n\Z')
        self.assertEqual([path.stat().st_mode & 0o777 for path in (self.brlapi, self.key)], [0o640, 0o640])
        self.assert_pair()
        self.assertTrue(self.state.exists())
        self.assertEqual(result.stdout.count('made for this Mac'), 2)
        self.assertEqual(self.run_script().stdout, '')
        self.assertEqual(self.contents(), after)

    def test_keys_of_the_owner_stay(self):
        def later():
            self.date(self.sealed + 5, self.brlapi, self.key, self.cert)

        def earlier():
            self.date(self.sealed - DAY - 5, self.brlapi, self.key, self.cert)

        def apart():
            self.date(self.sealed + 5, self.brlapi)
            self.date(self.sealed - 600, self.cert)

        def other_certificate():
            self.date(self.sealed + 5, self.brlapi)
            self.pair(key=self.root / 'other.key')

        def linked():
            for path in (self.brlapi, self.key):
                path.rename(path.with_suffix('.own'))
                path.symlink_to(path.with_suffix('.own').name)

        def signed_by_another():
            self.date(self.sealed + 5, self.brlapi)
            self.pair(self.root / 'ca.key', self.root / 'ca.pem')
            request = subprocess.check_output(['openssl', 'req', '-new', '-key', self.key, '-subj', '/CN=own'])
            subprocess.run(['openssl', 'x509', '-req', '-CA', self.root / 'ca.pem', '-CAkey', self.root / 'ca.key',
                            '-set_serial', '1', '-out', self.cert], input=request, check=True,
                           stderr=subprocess.DEVNULL)

        for change in (later, earlier, apart, other_certificate, linked, signed_by_another):
            with self.subTest(change=change.__name__):
                self.setUp()
                self.image()
                change()
                before = self.contents()
                result = self.run_script()
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual(self.contents(), before)
                self.assertEqual(result.stdout.count(': kept'), 2, result.stdout)
                self.assertTrue(self.state.exists())

    def test_missing_keys_are_made_where_their_package_is_installed(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assert_pair()
        self.assertEqual(self.brlapi.stat().st_mode & 0o777, 0o640)

    def test_missing_keys_of_packages_that_are_not_installed_stay_missing(self):
        # A path with neither of the two packages, whatever this machine has.
        tools = self.root.parent / 'tools'
        tools.mkdir()
        for tool in ('stat', 'rm', 'mkdir', 'sync'):
            (tools / tool).symlink_to(shutil.which(tool))
        result = self.run_script(tools)
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertEqual(self.contents(), [None, None, None])

    def test_failure_leaves_the_keys_and_the_next_boot_tries_again(self):
        self.image()
        before = self.contents()
        working = (self.bin / 'unshare').read_text()
        self.tool('unshare', 'echo half > "$6/private/ssl-cert-snakeoil.key"; exit 1')
        self.tool('mcookie', 'printf half; exit 1')
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.contents(), before)
        self.assertFalse(self.state.exists())
        (self.bin / 'mcookie').unlink()
        write(self.bin / 'unshare', working, 0o755)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertNotIn(self.contents()[1], before)
        self.assert_pair()

    def test_interrupted_run_is_finished_at_the_next_boot(self):
        # The script dies just before or just after each of its renames.
        for number in (1, 2, 3):
            for command in ('kill -9 $PPID; exit 1', '/usr/bin/mv "$@"; kill -9 $PPID'):
                with self.subTest(number=number, command=command):
                    self.setUp()
                    self.image()
                    before = self.contents()
                    count = self.root / 'count'
                    self.tool('mv', f'echo >> {count}; if (( $(wc -l < {count}) == {number} )); then {command}; fi; '
                              '/usr/bin/mv "$@"')
                    self.assertNotEqual(self.run_script().returncode, 0)
                    # Every file is there and complete.
                    self.assertRegex(self.brlapi.read_text(), r'\A[0-9a-f]{32}\n\Z')
                    subprocess.run(['openssl', 'pkey', '-in', self.key, '-noout'], check=True)
                    subprocess.run(['openssl', 'x509', '-in', self.cert, '-noout'], check=True)
                    self.assertFalse(self.state.exists())
                    (self.bin / 'mv').unlink()
                    result = self.run_script()
                    self.assertEqual(result.returncode, 0, result.stdout)
                    for old, new in zip(before, self.contents()):
                        self.assertNotEqual(old, new)
                    self.assert_pair()

    def test_nothing_changes_without_an_aurora_image(self):
        self.image()
        before = self.contents()
        (self.root / 'usr/lib/aurora/image-format').unlink()
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.contents(), before)


class PackagingTests(unittest.TestCase):
    def test_unit_runs_once_before_the_services(self):
        unit = configparser.ConfigParser(interpolation=None, strict=False)
        unit.optionxform = str
        unit.read_string(UNIT.read_text())
        self.assertIn('ConditionPathExists=!/var/lib/aurora/install-keys-done', UNIT.read_text().splitlines())
        self.assertLessEqual({'brltty.service', 'sysinit.target'}, set(unit['Unit']['Before'].split()))
        self.assertEqual(unit['Unit']['DefaultDependencies'], 'no')
        self.assertIn('local-fs.target', unit['Unit']['After'].split())
        self.assertEqual(unit['Service']['Type'], 'oneshot')
        self.assertEqual(unit['Service']['ExecStart'], '/usr/lib/aurora/aurora-install-keys')
        self.assertNotIn('Install', unit)
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    def test_package_installs_the_unit_wanted_by_sysinit(self):
        recipe = (PACKAGE / 'PKGBUILD').read_text()
        self.assertIn('ln -s ../aurora-install-keys.service', recipe)
        self.assertIn('sysinit.target.wants/aurora-install-keys.service', recipe)

    def test_image_build_removes_the_keys(self):
        build = (ROOT / 'scripts/build-image').read_text()
        for name in ('brlapi.key',):
            self.assertRegex(build, rf'(?m)^(rm -f| ) .*{name}')


if __name__ == '__main__':
    unittest.main()
