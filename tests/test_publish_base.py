"""publish.yml compares with a named base, and with the newest snapshot otherwise."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / '.github/workflows/publish.yml'


class PublishBaseTests(unittest.TestCase):
    def compared_with(self, **inputs):
        """The snapshot whose database the version check downloads."""
        jobs = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)['jobs']
        step = next(s for s in jobs['collect']['steps'] if s.get('id') == 'versions')
        # Only the named input counts: the plan's own choice is the newest snapshot.
        self.assertEqual(step['env']['BASE_RELEASE'], '${{ inputs.base-release }}')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'scripts').mkdir()
            (root / 'bin').mkdir()
            retry = root / 'scripts/gh-retry'
            retry.write_text('#!/bin/bash\nif [[ $1 == release && $2 == list ]]; then echo testing-20261225.3; '
                             'else echo "$3" > "$GITHUB_WORKSPACE/asked"; fi\n')
            python = root / 'bin/python3'
            python.write_text('#!/bin/bash\necho 1 > changes.txt\n')
            for tool in (retry, python):
                tool.chmod(0o755)
            env = dict(os.environ, PATH=f'{root}/bin:{os.environ["PATH"]}', GITHUB_WORKSPACE=tmp,
                       GITHUB_REPOSITORY='aurora-silicon/alarm-aurora', GITHUB_OUTPUT=str(root / 'output'),
                       GITHUB_STEP_SUMMARY=str(root / 'summary'), ALLOW_DOWNGRADE='false', BUILD_RUN='',
                       BASE_RELEASE='')
            env.update(inputs)
            subprocess.run(['bash', '-c', step['run']], cwd=root, env=env, check=True, capture_output=True)
            self.assertEqual((root / 'output').read_text(), 'status=changed\n')
            return (root / 'asked').read_text().strip()

    def test_newest_snapshot_by_default(self):
        self.assertEqual(self.compared_with(), 'testing-20261225.3')

    def test_named_base(self):
        self.assertEqual(self.compared_with(BASE_RELEASE='testing-20261224.11'), 'testing-20261224.11')

    def test_no_large_releases_rest_page(self):
        self.assertNotIn('releases?per_page=100', WORKFLOW.read_text())


if __name__ == '__main__':
    unittest.main()
