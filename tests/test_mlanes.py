"""mlanes READY detection against a real Git lane; only herdr (mpane) is faked."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / 'bin'


class MlanesReadyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mlanes-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.home = root / 'home'
        self.home.mkdir()
        fake = root / 'bin'
        fake.mkdir()
        # mpane agents: MOCK_AGENTS; mpane read: a settled screen; send is a no-op.
        (fake / 'mpane').write_text('#!/bin/sh\ncase "$1" in agents) printf "%s\\n" "$MOCK_AGENTS" ;; '
                                    'read) echo "done" ;; esac\nexit 0\n')
        (fake / 'mpane').chmod(0o755)
        self.env = {**os.environ, 'HOME': str(self.home), 'PATH': f'{fake}:{BIN}:/usr/bin:/bin',
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                    'MLANES_STATE': str(root / 'state')}
        self.env.pop('HERDR_PANE_ID', None)
        remote, repo = root / 'origin.git', root / 'mail-app'
        self.git('init', '-q', '--bare', '-b', 'main', str(remote))
        self.git('clone', '-q', str(remote), str(repo))
        self.git('-C', str(repo), '-c', 'user.name=T', '-c', 'user.email=t@e', 'commit', '-q', '--allow-empty', '-m', 'base')
        self.git('-C', str(repo), 'push', '-q', 'origin', 'HEAD:main')
        self.git('-C', str(repo), 'fetch', '-q')
        # A mail-app lane: worktree ~/code/mail-app-<slug> on a typed branch feat/<slug>, registry and marker by slug.
        self.wt = root / 'mail-app-dock-labels'
        self.git('-C', str(repo), 'worktree', 'add', '-q', '-b', 'feat/dock-labels', str(self.wt), 'origin/main')
        (self.wt / 'dock.ts').write_text('labels\n')
        self.git('-C', str(self.wt), 'add', '.')
        self.git('-C', str(self.wt), '-c', 'user.name=T', '-c', 'user.email=t@e', 'commit', '-q', '-m', 'dock labels')
        self.head = self.git('-C', str(self.wt), 'rev-parse', 'HEAD').strip()
        cache = self.home / '.cache/orchestrate'
        (cache / 'lanes').mkdir(parents=True)
        (cache / 'lanes/dock-labels').write_text(f't2cs tab1 {self.wt} dock-hover-labels\n')
        (cache / 'ready').mkdir()
        (cache / 'ready/dock-labels').write_text(f'{self.head} origin/main\n')

    def git(self, *args):
        return subprocess.run(['git', *args], env=self.env, check=True, capture_output=True, text=True).stdout

    def mlanes(self, status):
        env = {**self.env, 'MOCK_AGENTS': f't2cs\t{status}\t{self.wt}'}
        p = subprocess.run([str(BIN / 'mlanes'), '--once', '--repo-prefix', 'mail-app-', '--branch', 'dock-labels'],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_ready_fires_while_the_doer_reads_working(self):
        # mail-app dock-labels 2026-12-05: every doer keeps its minbox inbox running in the background, so herdr reads
        # it `working` for good; READY was gated on `!= working` and never came for 1bfba341, 397f6549 or 7d1e85fc.
        out = self.mlanes('working')
        self.assertIn(f'READY dock-labels {self.head[:8]}', out)
        self.assertNotIn('READY', self.mlanes('working'))   # once per (branch, sha)

    def test_ready_fires_for_an_idle_doer(self):
        self.assertIn(f'READY dock-labels {self.head[:8]}', self.mlanes('idle'))

    def test_no_ready_for_a_dirty_tree_or_a_stale_marker(self):
        (self.wt / 'dock.ts').write_text('editing for new findings\n')
        self.assertNotIn('READY', self.mlanes('working'))
        self.git('-C', str(self.wt), 'checkout', '-q', '--', 'dock.ts')
        self.git('-C', str(self.wt), '-c', 'user.name=T', '-c', 'user.email=t@e', 'commit', '-q', '--allow-empty', '-m', 'fixup')
        self.assertNotIn('READY', self.mlanes('idle'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
