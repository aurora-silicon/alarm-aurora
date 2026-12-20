"""Run the metadata planner against real Git path changes."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / '.github/workflows/packages.yml'


class PackageMatrixTests(unittest.TestCase):
    def test_move_and_quoted_path_select_every_affected_package(self):
        workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
        steps = workflow['jobs']['metadata']['steps']
        plan = next(step['run'] for step in steps if step.get('id') == 'plan')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args):
                return subprocess.check_output(['git', *args], cwd=root, text=True).strip()

            git('init', '-q')
            git('config', 'user.name', 'Test User')
            git('config', 'user.email', 'test@example.invalid')
            git('config', 'diff.renames', 'true')
            git('config', 'core.quotePath', 'true')
            packages = root / 'packages'
            for name in ('source', 'destination', 'translated', 'unchanged'):
                (packages / name).mkdir(parents=True)
                (packages / name / 'PKGBUILD').write_text(f'pkgname={name}\n')
            (packages / 'source/helper').write_text('helper\n')
            git('add', 'packages')
            git('commit', '-s', '-m', 'base')
            before = git('rev-parse', 'HEAD')
            (packages / 'source/helper').rename(packages / 'destination/helper')
            (packages / 'translated/café').write_text('translation\n')
            git('add', 'packages')
            git('commit', '-s', '-m', 'move helper and add translation')

            event = root / 'event.json'
            event.write_text(json.dumps({'before': before}))
            output = root / 'output'
            env = dict(os.environ, GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/main',
                       GITHUB_EVENT_PATH=str(event), GITHUB_SHA=git('rev-parse', 'HEAD'),
                       GITHUB_OUTPUT=str(output))
            subprocess.run(['bash', '-ec', plan], cwd=root, env=env, check=True)
            result = dict(line.split('=', 1) for line in output.read_text().splitlines())
            self.assertEqual(json.loads(result['packages']), ['destination', 'source', 'translated'])
