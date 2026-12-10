"""A repo whose lanes land through another remote (search-app 2026-12-06: origin is a stale GitHub mirror, the trunk is
gitlab/master): mlandref names it, and the receipt, review, git-flow and sweep tools follow it."""
import json
import subprocess
import unittest

import test_hygiene
from test_hygiene import BIN


class LandRefTest(test_hygiene.HygieneTest):
    def setUp(self):
        super().setUp()
        self.gitlab = self.root / 'gitlab.git'
        self.call('git', 'init', '--bare', str(self.gitlab))
        self.git('remote', 'add', 'gitlab', str(self.gitlab))
        self.git('push', '-q', 'gitlab', 'HEAD:refs/heads/master')
        self.git('fetch', '-q', 'gitlab')
        self.conf = self.home / '.config/orchestrate/repo'
        self.conf.mkdir(parents=True)

    def landref(self, *a, where=None):
        return self.call(BIN / 'mlandref', *a, where or self.repo).stdout.strip()

    def on_gitlab(self):
        (self.conf / 'land-ref').write_text('gitlab/master\n')

    def test_default_is_origins_default_branch(self):
        self.assertEqual(self.landref(), 'origin/main')

    def test_config_file_then_git_config_win(self):
        self.on_gitlab()
        lane = self.lane()
        self.assertEqual(self.landref(where=lane), 'gitlab/master')
        self.assertEqual(self.landref('--remote'), 'gitlab')
        self.assertEqual(self.landref('--branch'), 'master')
        self.git('config', 'orchestrate.landRef', 'origin/main')
        self.assertEqual(self.landref(where=lane), 'origin/main', 'git config overrides the file')

    def merged_on_gitlab(self, lane):
        # The MR merged on GitLab: a merge commit origin never sees.
        self.git('fetch', '-q', 'gitlab')
        tmp = self.root / 'gl-merge'
        self.git('worktree', 'add', '-q', '--detach', str(tmp), 'gitlab/master')
        self.git('merge', '-q', '--no-ff', '-m', 'Merge branch into master', 'feature', path=tmp)
        self.git('push', '-q', 'gitlab', 'HEAD:refs/heads/master', path=tmp)
        merge = self.git('rev-parse', 'HEAD', path=tmp).stdout.strip()
        self.git('worktree', 'remove', '--force', str(tmp))
        return merge

    def test_record_accepts_the_landing_remote_and_defaults_to_it(self):
        self.on_gitlab()
        lane = self.lane()
        merge = self.merged_on_gitlab(lane)
        p = self.hygiene('record', lane, '--source', 'HEAD', '--landed', merge)
        self.assertIn('landing RECORDED', p.stdout)
        receipt = json.loads(self.hygiene('receipt', lane).stdout)
        self.assertEqual(receipt['target'], 'gitlab/master')
        self.hygiene('verify', lane)

    def test_record_refuses_a_remote_the_repo_lacks_and_head(self):
        lane = self.lane()
        for t in ('nowhere/master', 'gitlab/HEAD', 'master'):
            with self.subTest(target=t):
                p = self.hygiene('record', lane, '--source', 'HEAD', '--landed', 'HEAD', '--target', t, ok=False)
                self.assertIn('explicit <remote>/<branch>', p.stdout + p.stderr)

    def test_adopt_uses_the_landing_ref(self):
        self.on_gitlab()
        lane = self.lane()
        self.merged_on_gitlab(lane)
        p = self.hygiene('adopt', lane)
        self.assertIn('landing ADOPTED', p.stdout)
        self.assertIn('gitlab/master', p.stdout)

    def test_mgitflow_skips_github_pr_checks_when_landing_elsewhere(self):
        self.on_gitlab()
        self.git('remote', 'set-url', 'origin', 'git@github.com:x/repo.git')
        self.git('remote', 'set-url', '--push', 'origin', str(self.remote))
        lane = self.root / 'fix-thing'
        self.git('worktree', 'add', '-q', '-b', 'fix/thing', str(lane), 'gitlab/master')
        (lane / 'f').write_text('x\n'); self.git('add', 'f', path=lane); self.git('commit', '-qm', 'fix: thing', path=lane)
        self.script('gh', '#!/bin/sh\necho "gh $*" >> "$HOME/gh.log"\nexit 1\n')
        self.env['MGITFLOW_GH'] = str(self.fake / 'gh')
        p = subprocess.run([str(BIN / 'mgitflow'), 'check', str(lane)], env=self.env, capture_output=True, text=True,
                           timeout=30)
        self.assertFalse((self.home / 'gh.log').exists(), 'mgitflow asked GitHub about a lane that lands on GitLab')
        self.assertNotIn('no open PR', p.stdout)


for _name in dir(test_hygiene.HygieneTest):
    if _name.startswith('test_'):
        setattr(LandRefTest, _name, None)


if __name__ == '__main__':
    unittest.main()
