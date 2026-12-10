"""mstaging: the merge orchestrator's staging checkout follows origin's staging branch, and never loses work."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'


class StagingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mstaging-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.home = root / 'home'
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home), 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1',
                    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
                    'GIT_COMMITTER_EMAIL': 't@t'}
        self.origin = root / 'origin.git'
        self.work = root / 'work'
        self.parent = self.home / 'code/repo'
        self.git('init', '-q', '--bare', '-b', 'main', self.origin)
        self.git('clone', '-q', self.origin, self.work)
        self.commit('base')
        self.git('-C', self.work, 'push', '-q', 'origin', 'HEAD:main', 'HEAD:staging')
        self.git('clone', '-q', self.origin, self.parent)
        self.dir = self.home / '.cache/orchestrate/merge/repo/staging'

    def git(self, *a):
        return subprocess.run(['git', *map(str, a)], env=self.env, capture_output=True, text=True, check=True).stdout

    def commit(self, name, branch=None):
        (self.work / name).write_text(name)
        self.git('-C', self.work, 'add', name)
        self.git('-C', self.work, 'commit', '-qm', name)
        if branch:
            self.git('-C', self.work, 'push', '-q', 'origin', f'HEAD:{branch}')
        return self.git('-C', self.work, 'rev-parse', 'HEAD').strip()

    def run_(self, *a):
        return subprocess.run([str(BIN / 'mstaging'), 'repo', *a], env=self.env, capture_output=True, text=True)

    def head(self):
        return self.git('-C', self.dir, 'rev-parse', 'HEAD').strip()

    def test_created_then_follows_staging(self):
        self.assertIn('created', self.run_().stdout)
        self.assertTrue((self.dir / 'base').exists())
        tip = self.commit('feature', branch='staging')
        self.assertIn('updated', self.run_().stdout)
        self.assertEqual(self.head(), tip)
        self.assertIn('current', self.run_().stdout)
        self.assertEqual(self.git('-C', self.parent, 'branch', '--show-current').strip(), 'main')  # parent untouched

    def test_local_changes_are_never_overwritten(self):
        self.run_()
        before = self.head()
        (self.dir / 'wip').write_text('merge orchestrator work')
        self.commit('feature', branch='staging')
        p = self.run_()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('local changes', p.stderr)
        self.assertEqual(self.head(), before)
        self.assertEqual((self.dir / 'wip').read_text(), 'merge orchestrator work')

    def test_develop_or_configured_branch_and_none(self):
        self.git('-C', self.work, 'push', '-q', 'origin', ':staging')
        self.assertIn('no staging branch', self.run_().stdout)
        self.assertEqual(self.run_('--path').stdout, '')
        tip = self.commit('dev', branch='develop')
        self.run_()
        self.assertEqual(self.head(), tip)
        conf = self.home / '.config/orchestrate/repo'
        conf.mkdir(parents=True)
        (conf / 'staging-branch').write_text('main\n')
        self.run_()
        self.assertEqual(self.head(), self.git('-C', self.parent, 'rev-parse', 'origin/main').strip())


if __name__ == '__main__':
    unittest.main()
