"""Low-RAM (<= 9 GiB) memory diet defaults in aurora-system-fixes."""
from pathlib import Path
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages/aurora-system-fixes'


def settings(path):
    return [line for line in path.read_text().splitlines() if line and not line.startswith('#')]


class Mem8GBDietTests(unittest.TestCase):
    def test_pkgbuild_sources_checksums_and_installs(self):
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        for name in (
            'mthp-8gb.conf',
            'journald-8gb.conf',
            'aurora-mem-8gb.service',
            'aurora-mem-8gb.conf',
            '50-aurora-mem-8gb',
            'aurora-indexer-8gb.conf',
        ):
            digest = hashlib.sha256((PKG / name).read_bytes()).hexdigest()
            self.assertIn(name, pkgbuild)
            self.assertIn(f"'{digest}'", pkgbuild)
        for path in (
            '$pkgdir/usr/lib/aurora/mthp-8gb.conf',
            '$pkgdir/usr/lib/aurora/journald-8gb.conf',
            '$pkgdir/usr/lib/systemd/system/aurora-mem-8gb.service',
            '$pkgdir/usr/lib/systemd/system/systemd-tmpfiles-setup.service.d/50-aurora-mem-8gb.conf',
            '$pkgdir/usr/lib/systemd/system/systemd-journald.service.d/50-aurora-mem-8gb.conf',
            '$pkgdir/usr/lib/systemd/system-environment-generators/50-aurora-mem-8gb',
            '$pkgdir/usr/lib/systemd/user-environment-generators/50-aurora-mem-8gb',
            '$pkgdir/usr/lib/systemd/user/$unit.d/50-aurora-mem-8gb.conf',
        ):
            self.assertIn(path, pkgbuild)

    def test_unit_and_dropin_contents(self):
        unit = settings(PKG / 'aurora-mem-8gb.service')
        self.assertIn('DefaultDependencies=no', unit)
        self.assertIn('Before=systemd-tmpfiles-setup.service systemd-journald.service', unit)
        self.assertIn('ConditionMemory=<=9G', unit)
        self.assertIn('ConditionPathExists=!/etc/aurora/no-mem-8gb', unit)
        self.assertEqual(settings(PKG / 'aurora-mem-8gb.conf'), ['[Unit]', 'Wants=aurora-mem-8gb.service'])
        self.assertEqual(settings(PKG / 'mthp-8gb.conf'), [
            'w- /sys/kernel/mm/transparent_hugepage/hugepages-32768kB/enabled - - - - madvise',
            'w- /sys/kernel/mm/transparent_hugepage/hugepages-2048kB/enabled - - - - madvise',
            'w- /sys/kernel/mm/transparent_hugepage/khugepaged/max_ptes_none - - - - 0',
        ])
        self.assertEqual(settings(PKG / 'journald-8gb.conf'), [
            '[Journal]',
            'RuntimeMaxUse=32M',
            'RuntimeMaxFileSize=8M',
        ])
        self.assertEqual(settings(PKG / 'aurora-indexer-8gb.conf'), [
            '[Unit]',
            'ConditionMemory=|>9G',
            'ConditionPathExists=|/etc/aurora/no-mem-8gb',
        ])

    def test_env_generator_behavior(self):
        gen = PKG / '50-aurora-mem-8gb'
        subprocess.run(['sh', '-n', str(gen)], check=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meminfo = root / 'meminfo'
            etc = root / 'etc'
            etc.mkdir()
            base_env = {
                'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                'AURORA_MEM_8GB_MEMINFO': str(meminfo),
                'AURORA_MEM_8GB_ETC': str(etc),
            }
            meminfo.write_text('MemTotal:        7651440 kB\n')
            res = subprocess.run([str(gen)], capture_output=True, text=True, env=base_env, check=True)
            self.assertEqual(res.stdout.splitlines(), [
                'GLIBC_TUNABLES=glibc.malloc.hugetlb=0:glibc.malloc.arena_max=2:glibc.malloc.trim_threshold=65536',
                'MALLOC_ARENA_MAX=2',
                'MALLOC_TRIM_THRESHOLD_=65536',
            ])
            meminfo.write_text('MemTotal:       16777216 kB\n')
            res = subprocess.run([str(gen)], capture_output=True, text=True, env=base_env, check=True)
            self.assertEqual(res.stdout, '')

    @unittest.skipUnless(shutil.which('systemd-analyze'), 'needs systemd-analyze')
    def test_service_verifies(self):
        res = subprocess.run(['systemd-analyze', 'verify', '--man=no', '--recursive-errors=no',
                              PKG / 'aurora-mem-8gb.service'],
                             capture_output=True, text=True, env={**os.environ, 'LC_ALL': 'C'})
        self.assertEqual((res.returncode, res.stderr), (0, ''))


if __name__ == '__main__':
    unittest.main()
