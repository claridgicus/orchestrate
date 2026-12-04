"""mtrain's app mode (James 2026-12-03, mready for every project): an app repo's gate is its own ready checks."""
import os
import unittest

import test_hygiene
from test_hygiene import BIN


class TrainAppTest(test_hygiene.HygieneTest):
    def setUp(self):
        super().setUp()
        # an app repo: not manifold (no scripts/lint-any.ts on main), not a theme
        self.git('rm', '-q', 'scripts/lint-any.ts')
        self.git('commit', '-qm', 'not manifold')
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
