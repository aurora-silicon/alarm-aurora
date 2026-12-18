from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import unittest

from check_builder import check


class BuilderTests(unittest.TestCase):
    def test_builder_identity(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            recipe = root / 'PKGBUILD'
            recipe.write_bytes(b'pkgver=620.85.02\n')
            digest = hashlib.sha256(recipe.read_bytes()).hexdigest()
            common = 'pkgname = nvidia-utils\npkgbase = nvidia-utils\npkgver = 620.85.02-1\n'
            package = common + 'arch = aarch64\n'
            build = common + f'pkgarch = aarch64\npkgbuild_sha256sum = {digest}\n'
            (root / '.PKGINFO').write_text(package)
            (root / '.BUILDINFO').write_text(build)
            check(root, recipe)
            for label, invalid in [
                ('wrong arch', build.replace('aarch64', 'x86_64')),
                ('wrong split', build.replace('pkgname = nvidia-utils', 'pkgname = opencl-nvidia')),
                ('wrong version', build.replace('-1', '-2')),
                ('missing digest', common + 'pkgarch = aarch64\n'),
                ('duplicate digest', build + f'pkgbuild_sha256sum = {digest}\n'),
            ]:
                with self.subTest(case=label), self.assertRaises(SystemExit):
                    (root / '.BUILDINFO').write_text(invalid)
                    check(root, recipe)
            (root / '.BUILDINFO').write_text(build)
            recipe.write_bytes(recipe.read_bytes() + b'\n')
            with self.assertRaises(SystemExit):
                check(root, recipe)


if __name__ == '__main__':
    unittest.main()
