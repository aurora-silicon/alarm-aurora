import hashlib
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages/waydroid'


def field(function, key):
    text = (PKG / 'PKGBUILD').read_text()
    if function:
        body = re.search(rf'(?ms)^{re.escape(function)}\(\) \{{\n(.*?)^\}}', text)[1]
        assignment = re.search(rf'(?ms)^\s*{key}=\(.*?\)$', body)[0]
        script = 'source "$1"; ' + assignment.strip() + f'; printf "%s\\n" "${{{key}[@]}}"'
    else:
        script = f'source "$1"; printf "%s\\n" "${{{key}[@]}}"'
    out = subprocess.check_output(
        ['bash', '-c', script, 'field', str(PKG / 'PKGBUILD')],
        text=True,
    )
    return out.split('\n')[:-1]


class WaydroidPackageTests(unittest.TestCase):
    def test_pkgbuild_sources_and_digests_match_local_files(self):
        sources = field(None, 'source')
        digests = field(None, 'sha256sums')
        self.assertEqual(len(sources), len(digests))
        self.assertEqual(field(None, 'pkgname'), ['waydroid'])
        self.assertEqual(field(None, 'pkgver'), ['1.6.3'])
        self.assertEqual(field(None, 'arch'), ['any'])
        for entry, digest in zip(sources, digests):
            if '::' in entry:
                continue
            path = PKG / entry
            self.assertTrue(path.is_file(), f'missing source file {path}')
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(actual, digest, f'sha256 mismatch for {entry}')

    def test_runtime_depends_include_aurora_userpages_in_package(self):
        # aurora-userpages is in [aurora], not upstream ALARM repos, so it must
        # live inside package() rather than top-level depends().
        self.assertEqual(field(None, 'depends'), [''])
        runtime = field('package', 'depends')
        self.assertIn('aurora-userpages', runtime)
        self.assertIn('lxc', runtime)
        self.assertIn('python-gbinder>=1.3.0', runtime)
        self.assertIn('nftables', runtime)

    def test_patches_are_applied_with_zero_fuzz_and_unit_tested(self):
        text = (PKG / 'PKGBUILD').read_text()
        self.assertIn('patch -Np1 --fuzz=0', text)
        self.assertIn('python3 -I "$srcdir/test-waydroid.py"', text)
        self.assertIn('USE_NFTABLES=1', text)
        for patch in (
            '0001-gpu-map-apple-silicon-aurora-vulkan-drivers.patch',
            '0002-lxc-run-4k-containers-under-userpages.patch',
            '0003-images-support-system-vendor-overlays.patch',
            '0004-drivers-symlink-only-allocated-binderfs-nodes.patch',
        ):
            self.assertIn(patch, text)
            self.assertTrue((PKG / patch).is_file())


if __name__ == '__main__':
    unittest.main()
