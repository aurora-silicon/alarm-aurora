# SPDX-License-Identifier: MIT
"""speakerguardd-v2 post_upgrade must restart a running supervisor synchronously."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SpeakerguarddUpgradeTests(unittest.TestCase):
    def test_speakerguardd_v2_install_restarts_synchronously(self):
        install = (ROOT / 'packages/speakerguardd-v2/speakerguardd-v2.install').read_text()
        self.assertNotIn('--no-block', install)
        self.assertIn('systemctl try-restart speakerguardd-v2.service', install)


if __name__ == '__main__':
    unittest.main()
