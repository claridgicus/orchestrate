"""mguard: the local guard for main (2026-12-03: no paid GitHub branch protection)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mguard-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home), 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1',
                    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
        self.env.pop('ORCHESTRATE_LAND', None)
        self.origin = self.root / 'origin.git'
        self.repo = self.home / 'code/repo'
        self.run_('git', 'init', '-q', '--bare', '-b', 'main', self.origin)
        self.run_('git', 'clone', '-q', self.origin, self.repo)
        self.commit('base')
        self.run_('git', '-C', self.repo, 'push', '-q', 'origin', 'HEAD:main')
        self.run_('git', '-C', self.repo, 'remote', 'set-head', 'origin', 'main')

    def run_(self, *a, ok=True, env=None):
        p = subprocess.run([str(x) for x in a], env={**self.env, **(env or {})}, capture_output=True, text=True)
        if ok: self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        else: self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def commit(self, name, path=None):
        d = path or self.repo
        (d / name).write_text(name)
        self.run_('git', '-C', d, 'add', name)
        self.run_('git', '-C', d, 'commit', '-qm', name)

    def push(self, *a, ok=True, land=False, path=None):
        return self.run_('git', '-C', path or self.repo, 'push', '-q', 'origin', *a, ok=ok,
                         env={'ORCHESTRATE_LAND': '1'} if land else None)

    def guard(self, *a, ok=True):
        return self.run_(BIN / 'mguard', *a, ok=ok)

    def test_pushes_to_main_need_the_landing_flag_branches_do_not(self):
        self.guard('install', self.repo)
        self.commit('two')
        p = self.push('HEAD:main', ok=False)
        self.assertIn('refusing to push to origin/main', p.stderr)
        self.push('HEAD:refs/heads/feat/cart')                           # a lane's own branch
        self.push('HEAD:main', land=True)                                 # the merge train
        self.push(':main', ok=False)                                      # deleting main is a push to main too

    def test_a_worktree_shares_the_guard(self):
        self.guard('install', self.repo)
        wt = self.root / 'repo-cart'
        self.run_('git', '-C', self.repo, 'worktree', 'add', '-q', '-b', 'feat/cart', wt)
        self.commit('cart', path=wt)
        self.push('HEAD:main', ok=False, path=wt)
        self.push('HEAD:refs/heads/feat/cart', path=wt)

    def test_an_existing_pre_push_keeps_running_after_the_guard(self):
        hooks = self.repo / '.git/hooks'
        (hooks / 'pre-push').write_text(f'#!/bin/sh\necho ran >> "{self.root}/theirs"\n[ -e "{self.root}/block" ] && exit 1\nexit 0\n')
        (hooks / 'pre-push').chmod(0o755)
        self.assertIn('runs after the guard', self.guard('install', self.repo).stdout)
        self.push('HEAD:refs/heads/feat/a')
        self.assertTrue((self.root / 'theirs').exists())
        (self.root / 'block').write_text('')
        self.push('HEAD:refs/heads/feat/b', ok=False)                    # their refusal still counts
        self.guard('install', self.repo)                                  # idempotent: no double chaining
        self.guard('uninstall', self.repo)
        self.assertIn('theirs', (hooks / 'pre-push').read_text())

    def test_a_hook_manager_is_left_alone_and_reported(self):
        self.run_('git', '-C', self.repo, 'config', 'core.hooksPath', '.husky')
        p = self.guard('install', self.repo, ok=False)
        self.assertIn('core.hooksPath', p.stdout + p.stderr)
        self.assertIn('NOT guarded', self.guard('status').stdout)

    def test_hooks_path_naming_its_own_hooks_dir_is_plain(self):
        self.run_('git', '-C', self.repo, 'config', 'core.hooksPath', str(self.repo / '.git/hooks'))
        self.guard('install', self.repo)
        self.commit('two')
        self.push('HEAD:main', ok=False)

    def test_no_origin_head_guards_main_and_master(self):
        self.run_('git', '-C', self.repo, 'remote', 'set-head', 'origin', '-d')
        self.guard('install', self.repo)
        self.commit('two')
        self.push('HEAD:main', ok=False)
        self.push('HEAD:master', ok=False)
        self.push('HEAD:refs/heads/fix/x')

    def test_status_lists_parents(self):
        other = self.home / 'code/other'
        self.run_('git', 'init', '-q', other)
        self.guard('install', self.repo)
        out = self.guard('status').stdout
        self.assertRegex(out, r'repo +guarded')
        self.assertRegex(out, r'other +NOT guarded: no mguard hook')


if __name__ == '__main__':
    unittest.main()
