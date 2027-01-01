"""aurora-firstboot: the prompt for the disk password follows a layout that has no console keymap."""
from pathlib import Path
import re
import unittest

PACKAGE = Path(__file__).resolve().parents[1] / 'packages/aurora-firstboot'


class DiskPromptKeyboard(unittest.TestCase):
    def test_the_package_applies_the_keyboard_patch(self):
        recipe = (PACKAGE / 'PKGBUILD').read_text()
        self.assertRegex(recipe, r'(?m)^  patch -d "aurora-platform-\$_commit" -Np1 -i "\$srcdir/disk-prompt-keyboard.patch"$')
        patch = (PACKAGE / 'disk-prompt-keyboard.patch').read_text()
        # localed drops KEYMAP for 53 of 98 layouts, so KEYMAP alone says nothing.
        self.assertIn('+  for key in KEYMAP XKBMODEL XKBLAYOUT XKBVARIANT XKBOPTIONS; do', patch)
        files = set(re.findall(r'(?m)^\+\+\+ b/(.*)$', patch))
        self.assertEqual(files, {'libexec/aurora-firstboot', 'libexec/aurora-initrd-root',
                                 'systemd/aurora-initrd-keymap.path', 'systemd/aurora-initrd-keymap.service'})


if __name__ == '__main__':
    unittest.main()
