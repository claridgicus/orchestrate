"""mtrain's app mode (2026-12-03, mready for every project): an app repo's gate is its own ready checks."""
import os
import unittest

import test_hygiene
from test_hygiene import BIN


class TrainAppTest(test_hygiene.HygieneTest):
    def setUp(self):
        super().setUp()
        # an app repo: not atlas (no scripts/lint-any.ts on main), not a theme
        self.git('rm', '-q', 'scripts/lint-any.ts')
        self.env['MISATLAS'] = '0'
        self.git('commit', '-qm', 'not atlas')
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.conf = self.home / '.config/orchestrate/repo'
        self.conf.mkdir(parents=True)
        # mremote: run the shipped script here (AWS); MREMOTE_75=1 makes it unavailable
        self.script('mremote', '#!/bin/sh\necho "mremote $*" >> "$HOME/mremote.log"\n[ "$MREMOTE_75" = 1 ] && exit 75\nshift; exec "$@"\n')
        self.script('mheavy', '#!/bin/sh\necho "mheavy $*" >> "$HOME/mheavy.log"\nexec "$@"\n')
        self.script('mmain-red', '#!/bin/sh\necho green; exit 0\n')
        self.env.update({'MREMOTE_BIN': str(self.fake / 'mremote'), 'MTRAIN_DRY_PUSH': '1', 'MTRAIN_NO_REVIEW': '1',
                         'MTRAIN_ALLOW_ON_RED': '1'})
        (self.repo / 'ok.sh').write_text('exit 0\n')
        (self.repo / 'bad.sh').write_text('echo "error: nope"; exit 1\n')
        self.git('add', '-A'); self.git('commit', '-qm', 'scripts'); self.git('push', '-q', 'origin', 'HEAD:main')

    def train(self, ok=True):
        return self.call(BIN / 'mtrain', self.lane(), ok=ok)

    def test_the_checks_are_the_gate_on_aws(self):
        (self.conf / 'checks').write_text('good: sh ok.sh\n')
        p = self.train()
        self.assertIn('app gate', p.stdout)
        self.assertIn('would push', p.stdout)
        self.assertIn('mready-checks.sh', (self.home / 'mremote.log').read_text())
        self.assertFalse((self.home / 'mheavy.log').exists() and 'bun install' in (self.home / 'mheavy.log').read_text())

    def test_a_failing_check_pushes_nothing_and_is_not_bisected(self):
        (self.conf / 'checks').write_text('good: sh ok.sh\nbroken: sh bad.sh\n')
        p = self.train(ok=False)
        self.assertIn('app gate FAILED, nothing pushed', p.stderr)
        self.assertNotIn('would push', p.stdout)
        self.assertNotIn('re-running the gate once without', p.stdout + p.stderr)   # the bisect's own line

    def test_aws_unavailable_runs_here_on_the_landing_block(self):
        (self.conf / 'checks').write_text('good: sh ok.sh\n')
        self.env['MREMOTE_75'] = '1'
        p = self.train()
        self.assertIn('runs here', p.stdout)
        self.assertIn('would push', p.stdout)
        self.assertIn('mready-checks.sh', (self.home / 'mheavy.log').read_text())

    def test_the_local_install_skips_workspace_members_and_hidden_folders(self):
        # webapp 2026-12-06: npm ci in a bun workspace member (stray package-lock.json) failed EUSAGE
        self.env['MREMOTE_75'] = '1'
        (self.conf / 'checks').write_text('good: sh ok.sh\n')
        self.script('bun', '#!/bin/sh\nexit 0\n')
        self.script('npm', '#!/bin/sh\necho "npm $* in $PWD" >> "$HOME/npm.log"\nexit 1\n')
        (self.repo / 'package.json').write_text('{"name":"r","workspaces":["packages/*"]}\n')
        (self.repo / 'bun.lock').write_text('{}\n')
        for d in ('packages/tester', '.opencode'):
            (self.repo / d).mkdir(parents=True)
            (self.repo / d / 'package-lock.json').write_text('{}\n')
        (self.repo / 'tools/own').mkdir(parents=True)
        (self.repo / 'tools/own/package-lock.json').write_text('{}\n')
        self.git('add', '-A'); self.git('commit', '-qm', 'workspace'); self.git('push', '-q', 'origin', 'HEAD:main')
        p = self.call(BIN / 'mtrain', self.lane(), ok=False)   # npm fails, so tools/own (a separate project) fails the install
        npm = (self.home / 'npm.log').read_text()
        self.assertIn('tools/own', npm)
        self.assertNotIn('packages/tester', npm)
        self.assertNotIn('.opencode', npm)
        self.assertIn('mtrain: install failed in tools/own', p.stdout + p.stderr)
        self.assertIn('bun install', (self.home / 'mheavy.log').read_text())

    def test_a_landed_train_removes_its_temp_files_and_a_failed_one_keeps_them(self):
        # 2026-12-06: /tmp is RAM here; a train's logs stayed for 10 days. TMPDIR is the test home.
        temps = lambda: sorted(p.name for p in self.home.glob('tmp.*'))
        (self.conf / 'checks').write_text('bad: sh bad.sh\n')
        self.env.update({'MTRAIN_DRY_PUSH': '0', 'MTRAIN_PR': '0', 'MTRAIN_SIGNOFF': '0', 'ORCHESTRATE_LAND': '1'})
        self.call(BIN / 'mtrain', self.lane('failing'), ok=False)
        kept = temps()
        self.assertTrue(kept, 'a failed train keeps its logs')
        (self.conf / 'checks').write_text('good: sh ok.sh\n')
        p = self.call(BIN / 'mtrain', self.lane('landing'))
        self.assertIn('pushed', p.stdout)
        self.assertEqual(temps(), kept, "the landed train's temp files were left behind")

    def test_a_landed_train_publishes_the_changelog(self):
        # 2026-12-07: the merge orchestrator keeps the website changelog; mtrain does it after its push.
        (self.conf / 'checks').write_text('good: sh ok.sh\n')
        (self.conf / 'changelog').write_text('file: CHANGELOG.md\n')
        self.env.update({'MTRAIN_DRY_PUSH': '0', 'MTRAIN_PR': '0', 'MTRAIN_SIGNOFF': '0', 'ORCHESTRATE_LAND': '1',
                         'MCHANGELOG_TASKSET': ''})
        wt = self.lane('badges')
        self.git('commit', '-q', '--amend', '-m', 'feat(app): show recipients as badges', path=wt)
        p = self.call(BIN / 'mtrain', wt)
        self.assertIn('mtrain: changelog: mchangelog: pushed', p.stdout)
        self.git('fetch', '-q', 'origin')
        self.assertTrue(self.git('log', '-1', '--format=%s', 'origin/main').stdout.startswith('docs(changelog): '))
        self.assertIn('- Show recipients as badges', self.git('show', 'origin/main:CHANGELOG.md').stdout)

    def test_no_checks_means_the_reviews_are_the_gate(self):
        (self.conf / 'checks').write_text('none\n')
        p = self.train()
        self.assertIn('has no checks', p.stdout)
        self.assertIn('would push', p.stdout)

    def test_the_verdict_is_read_again_at_landing(self):
        # The gate passes, but by then the lane's cached review reads P1 (2026-12-04: a verdict that failed open must not
        # survive to the push): nothing is pushed.
        (self.repo / 'flip.sh').write_text(
            'f="$HOME/.cache/orchestrate/review-feature.md"\n'
            'sed -i "s/^VERDICT: CLEAN$/codex\\n- [P1] found late\\nVERDICT: FINDINGS/" "$f"\n')
        self.git('add', '-A'); self.git('commit', '-qm', 'flip'); self.git('push', '-q', 'origin', 'HEAD:main')
        (self.conf / 'checks').write_text('flip: sh flip.sh\n')
        self.env['MTRAIN_NO_REVIEW'] = '0'
        p = self.train(ok=False)
        self.assertIn("feature's review reads P1 at landing", p.stderr)
        self.assertNotIn('would push', p.stdout)

    def test_a_clean_verdict_still_lands(self):
        (self.conf / 'checks').write_text('good: sh ok.sh\n')
        self.env['MTRAIN_NO_REVIEW'] = '0'
        p = self.train()
        self.assertIn('would push', p.stdout)

    def test_a_repo_on_another_branch_is_refused(self):
        self.git('push', '-q', 'origin', 'HEAD:master')
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/master')
        self.git('fetch', '-q', 'origin')
        p = self.call(BIN / 'mtrain', self.lane(), ok=False)
        self.assertIn('lands on master, not main', p.stderr)


for _name in dir(test_hygiene.HygieneTest):
    if _name.startswith('test_'):
        setattr(TrainAppTest, _name, None)


if __name__ == '__main__':
    unittest.main()
