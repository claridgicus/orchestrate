"""mcommit-msg: Conventional Commits for every commit on this machine (2026-12-07), as a global config-based
commit-msg hook that runs beside a repo's own hooks (core.hooksPath/.githooks included)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'


class CommitMsgTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mcommit-msg-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.gitconfig = self.root / 'gitconfig'
        self.gitconfig.write_text('')
        self.env = {**os.environ, 'HOME': str(self.root), 'GIT_CONFIG_GLOBAL': str(self.gitconfig),
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
                    'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
        self.env.pop('MCOMMIT_ALLOW', None)
        self.env['MCOMMIT_ROOTS'] = str(self.root)
        self.run_(BIN / 'mcommit-msg', 'install')
        self.repo = self.root / 'r'
        self.run_('git', 'init', '-q', str(self.repo))

    def run_(self, *a, ok=True, **kw):
        p = subprocess.run([str(x) for x in a], env=self.env, capture_output=True, text=True, timeout=30, **kw)
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def commit(self, msg, **env):
        return subprocess.run(['git', '-C', str(self.repo), 'commit', '-q', '--allow-empty', '-m', msg],
                              env={**self.env, **env}, capture_output=True, text=True, timeout=30)

    def test_conventional_and_git_made_messages_pass(self):
        for m in ('feat(app): show recipients as badges', 'fix: retry once', 'feat(api)!: drop v1',
                  'chore(train): regenerate docs', "Merge branch 'main' into x", 'Revert "feat: x"',
                  'fixup! feat: x', 'docs(relay/hub): explain the lease'):
            with self.subTest(m=m):
                self.assertEqual(self.commit(m).returncode, 0, m)

    def test_other_messages_are_refused_with_the_format(self):
        for m in ('mtrain: per-repo locks', 'Fix the bug', 'feat:no space', 'feat(a,b): comma scope', 'WIP'):
            with self.subTest(m=m):
                p = self.commit(m)
                self.assertNotEqual(p.returncode, 0, m)
                self.assertIn('Conventional Commits', p.stderr)
        self.assertEqual(self.commit('Fix the bug', MCOMMIT_ALLOW='1').returncode, 0, 'MCOMMIT_ALLOW lets one through')

    def test_runs_beside_a_repos_own_githooks(self):
        hooks = self.repo / '.githooks'
        hooks.mkdir()
        (hooks / 'commit-msg').write_text('#!/bin/sh\necho repo-hook >> "$HOME/repo-hook.log"\n')
        (hooks / 'commit-msg').chmod(0o755)
        self.run_('git', '-C', self.repo, 'config', 'core.hooksPath', '.githooks')
        self.assertNotEqual(self.commit('not conventional').returncode, 0)
        self.assertEqual(self.commit('feat: with a repo hook').returncode, 0)
        self.assertTrue((self.root / 'repo-hook.log').exists(), "the repo's own hook still runs")

    def test_repos_outside_the_roots_are_left_alone(self):
        self.env['MCOMMIT_ROOTS'] = str(self.root / 'elsewhere')
        self.assertEqual(self.commit('fixture commit').returncode, 0)

    def test_lint_and_uninstall(self):
        self.run_(BIN / 'mcommit-msg', 'lint', 'feat(x): y')
        self.run_(BIN / 'mcommit-msg', 'lint', 'nope', ok=False)
        self.run_(BIN / 'mcommit-msg', 'uninstall')
        self.assertEqual(self.commit('anything goes again').returncode, 0)


if __name__ == '__main__':
    unittest.main()
