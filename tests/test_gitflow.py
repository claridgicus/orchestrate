"""GitHub flow for lanes (James 2026-12-03): mslug, mgitflow, and mtrain landing one squashed commit per lane, through
its PR when it has one. Real Git; `gh` faked (GitHub's squash merge done on the origin by the fake)."""
import json
import os
import subprocess
import unittest

import test_hygiene
import test_mtrain_app
from test_hygiene import BIN

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, tempfile
state_f = os.environ['FAKE_GH_STATE']; st = json.load(open(state_f)); a = sys.argv[1:]
open(state_f + '.calls', 'a').write(' '.join(a) + '\n')
def save(): json.dump(st, open(state_f, 'w'))
def git(*x, cwd=None):
    env = {**os.environ, 'GIT_AUTHOR_NAME': 'GitHub', 'GIT_AUTHOR_EMAIL': 'gh@x', 'GIT_COMMITTER_NAME': 'GitHub', 'GIT_COMMITTER_EMAIL': 'gh@x'}
    p = subprocess.run(['git', *x], cwd=cwd, capture_output=True, text=True, env=env)
    if p.returncode: sys.stderr.write(f'fake gh: git {x}: {p.stderr}'); raise SystemExit(1)
    return p.stdout.strip()
origin = st['origin']
def by(key):
    for b, pr in st['prs'].items():
        if key in (b, str(pr['number'])): return b, pr
    return None, None
def head_of(b):
    out = git('--git-dir', origin, 'for-each-ref', '--format=%(objectname)', f'refs/heads/{b}')
    return out or None
if a[:2] == ['pr', 'view']:
    b, pr = by(a[2])
    if not pr: sys.exit(1)
    d = {**pr, 'headRefOid': head_of(b) or pr.get('headRefOid', ''), 'mergeCommit': {'oid': pr.get('merged')}}
    if '-q' in a: print(d['mergeCommit']['oid']); sys.exit(0)
    print(json.dumps(d))
elif a[:2] == ['pr', 'merge']:
    b, pr = by(a[2]); sha = a[a.index('--match-head-commit') + 1]
    if not pr or pr['state'] != 'OPEN' or head_of(b) != sha or pr.get('fail_merge'): sys.exit(1)
    subj = a[a.index('--subject') + 1]; body = a[a.index('--body') + 1]
    w = tempfile.mkdtemp()
    git('clone', '-q', origin, w)
    git('checkout', '-q', '-B', 'main', 'origin/main', cwd=w)
    git('merge', '--squash', f'origin/{b}', cwd=w)
    git('-c', 'user.name=GitHub', '-c', 'user.email=gh@x', 'commit', '-q', '--allow-empty', '-m', subj, '-m', body, cwd=w)
    git('push', '-q', 'origin', 'HEAD:main', cwd=w)
    pr.update(state='MERGED', merged=git('rev-parse', 'HEAD', cwd=w)); save()
elif a[:2] == ['pr', 'close']:
    b, pr = by(a[2]); pr['state'] = 'CLOSED'; save()
'''


class GitFlowTest(test_mtrain_app.TrainAppTest):
    def setUp(self):
        super().setUp()
        (self.conf / 'checks').write_text('good: sh ok.sh\n')
        self.env['MTRAIN_DRY_PUSH'] = '0'
        self.state = self.root / 'gh.json'
        self.state.write_text(json.dumps({'origin': str(self.remote), 'prs': {}}))
        self.script('gh', FAKE_GH)
        self.env.update({'FAKE_GH_STATE': str(self.state), 'MGITFLOW_GH': str(self.fake / 'gh')})

    def github(self):
        """Make origin look like GitHub (its URL names github.com) so mgitflow asks gh for PRs."""
        (self.root / 'github.com').symlink_to(self.root)
        url = str(self.root / 'github.com' / self.remote.name)
        self.git('remote', 'set-url', 'origin', url)
        st = json.loads(self.state.read_text()); st['origin'] = url; self.state.write_text(json.dumps(st))

    def typed_lane(self, slug, *subjects, kind='feat', pr=None):
        wt = self.root / f'repo-{slug}'
        gb = f'{kind}/{slug}'
        self.git('worktree', 'add', '-q', '--no-track', '-b', gb, str(wt), 'origin/main')
        for k, subj in enumerate(subjects):
            (wt / f'{slug}{k}.txt').write_text(subj + '\n')
            self.git('add', '-A', path=wt)
            self.git('commit', '-qm', subj, path=wt)
        self.git('push', '-q', '-u', 'origin', gb, path=wt)
        self.env['MOCK_AGENTS'] += f'\nt-{slug}\tidle\t{wt}'
        if pr:
            st = json.loads(self.state.read_text())
            st['prs'][gb] = {'number': pr, 'title': subjects[0], 'body': f'Why: {slug}.\n\nTask: task-{slug}',
                             'isDraft': False, 'state': 'OPEN', 'url': f'https://x/pull/{pr}'}
            self.state.write_text(json.dumps(st))
        return wt

    def gitflow(self, *a, ok=True, cwd=None):
        return self.call(BIN / 'mgitflow', *a, ok=ok, cwd=cwd)

    def main_log(self, n):
        self.git('fetch', '-q', 'origin')
        return self.git('log', '--format=%s', f'-{n}', 'origin/main').stdout.splitlines()

    # mslug

    def test_mslug_keys_a_lane_on_its_slug(self):
        for branch, slug in (('feat/cart', 'cart'), ('fix/a-b', 'a-b'), ('cart', 'cart'), ('feature/x', 'feature-x')):
            self.assertEqual(self.call(BIN / 'mslug', branch).stdout.strip(), slug)

    # mgitflow check

    def test_check_passes_a_conventional_pushed_self_tracking_lane(self):
        wt = self.typed_lane('cart', 'feat(cart): totals', 'fixup! feat(cart): totals')
        out = self.gitflow('check', wt).stdout
        self.assertIn('✓ branch feat/cart', out)
        self.assertIn('✓ conventional commits', out)
        self.assertIn('✓ tracks origin/feat/cart', out)
        self.assertIn('✓ HEAD pushed', out)
        self.assertIn('· no PR', out)

    def test_check_fails_a_typed_lane_that_breaks_the_rules(self):
        wt = self.typed_lane('cart', 'added a cart')
        (wt / 'more.txt').write_text('x')
        self.git('add', '-A', path=wt); self.git('commit', '-qm', 'feat: more', path=wt)   # not pushed
        out = self.gitflow('check', wt, ok=False).stdout
        self.assertIn('✗ commit subjects not conventional', out)
        self.assertIn('✗ HEAD not pushed', out)

    def test_check_only_warns_a_lane_from_before_github_flow(self):
        wt = self.lane('oldlane')
        out = self.gitflow('check', wt).stdout
        self.assertIn('⚠ branch oldlane is not <type>/<slug>', out)
        self.assertNotIn('✗', out)

    def test_check_wants_an_open_pr_at_head_on_github(self):
        self.github()
        wt = self.typed_lane('cart', 'feat(cart): totals')
        self.assertIn('✗ no open PR for feat/cart', self.gitflow('check', wt, ok=False).stdout)
        self.typed_lane('shoes', 'feat: shoes', pr=7)
        self.assertIn('✓ PR #7 at HEAD', self.gitflow('check', self.root / 'repo-shoes').stdout)

    def test_message_is_the_pr_title_and_body_or_the_commits(self):
        wt = self.typed_lane('cart', 'feat(cart): totals', 'fix: review P1 on totals', 'fixup! feat(cart): totals')
        msg = self.gitflow('message', wt, '--base', 'origin/main').stdout
        self.assertEqual(msg.split('\n')[0], 'feat(cart): totals')
        self.assertIn('- fix: review P1 on totals', msg)
        self.assertNotIn('fixup!', msg)
        self.github()
        wt2 = self.typed_lane('shoes', 'feat: shoes', pr=9)
        msg = self.gitflow('message', wt2, '--base', 'origin/main').stdout
        self.assertIn('Why: shoes.', msg)
        self.assertIn('PR: #9', msg)

    # mtrain

    def test_a_train_without_prs_lands_one_squashed_commit_per_lane(self):
        a = self.typed_lane('cart', 'feat(cart): totals', 'fix: review round 2', 'fixup! feat(cart): totals')
        b = self.typed_lane('shoes', 'fix(shoes): sizes', kind='fix')
        p = self.call(BIN / 'mtrain', a, b)
        self.assertIn('squashed push', p.stdout)
        self.assertEqual(self.main_log(2), ['fix(shoes): sizes', 'feat(cart): totals'])
        for f in ('cart0.txt', 'cart1.txt', 'cart2.txt', 'shoes0.txt'):
            self.git('cat-file', '-e', f'origin/main:{f}')

    def test_a_train_with_prs_lands_through_them_squashed_and_deletes_the_branches(self):
        self.github()
        a = self.typed_lane('cart', 'feat(cart): totals', 'fix: review P1', pr=11)
        b = self.typed_lane('shoes', 'fix(shoes): sizes', kind='fix', pr=12)
        p = self.call(BIN / 'mtrain', a, b)
        self.assertIn('via PRs #11 #12', p.stdout)
        self.assertEqual(self.main_log(2), ['fix(shoes): sizes (#12)', 'feat(cart): totals (#11)'])
        st = json.loads(self.state.read_text())
        self.assertEqual({v['state'] for v in st['prs'].values()}, {'MERGED'})
        heads = self.git('ls-remote', '--heads', 'origin').stdout
        self.assertNotIn('feat/cart', heads); self.assertNotIn('fix/shoes', heads)
        # the receipts name the squash commits GitHub made
        receipt = json.loads(self.call(BIN / 'mhygiene', 'receipt', a).stdout)
        self.assertEqual(receipt['landed'], st['prs']['feat/cart']['merged'])

    def test_a_pr_behind_the_gated_head_sends_the_train_by_push_and_closes_the_pr(self):
        self.github()
        a = self.typed_lane('cart', 'feat(cart): totals', pr=11)
        (a / 'late.txt').write_text('x'); self.git('add', '-A', path=a); self.git('commit', '-qm', 'feat: late', path=a)
        # not pushed: the PR's head isn't the commit the gate saw
        p = self.call(BIN / 'mtrain', a)
        self.assertIn("PR head isn't the gated commit", p.stdout)
        self.assertIn('squashed push', p.stdout)
        self.assertEqual(json.loads(self.state.read_text())['prs']['feat/cart']['state'], 'CLOSED')

    def test_a_failed_merge_part_way_keeps_the_receipts_of_the_lanes_that_landed(self):
        self.github()
        a = self.typed_lane('cart', 'feat(cart): totals', pr=11)
        b = self.typed_lane('shoes', 'fix(shoes): sizes', kind='fix', pr=12)
        st = json.loads(self.state.read_text()); st['prs']['fix/shoes']['fail_merge'] = True; self.state.write_text(json.dumps(st))
        p = self.call(BIN / 'mtrain', a, b, ok=False)
        self.assertIn('PARTIAL', p.stderr)
        self.call(BIN / 'mhygiene', 'receipt', a)                  # cart landed and has its receipt
        self.call(BIN / 'mhygiene', 'receipt', b, ok=False)        # shoes didn't


    # cleanup

    def register(self, wt, slug, term):
        d = self.home / '.cache/orchestrate/lanes'; d.mkdir(parents=True, exist_ok=True)
        (d / slug).write_text(f'{term} tab-{slug} {wt} task-{slug}\n')
        return d / slug

    def test_msweep_closes_a_lane_whose_pr_merged_and_drops_its_branch(self):
        self.github()
        wt = self.typed_lane('cart', 'feat(cart): totals', 'fix: review P1', pr=21)
        head = self.git('rev-parse', 'HEAD', path=wt).stdout.strip()
        self.call(self.fake / 'gh', 'pr', 'merge', '21', '--squash', '--match-head-commit', head,
                  '--subject', 'feat(cart): totals (#21)', '--body', 'x')
        rec = self.register(wt, 'cart', 't-cart')
        self.call(BIN / 'msweep', 'repo')
        self.assertFalse(wt.exists())
        self.assertFalse(rec.exists())
        self.assertNotIn('feat/cart', self.git('ls-remote', '--heads', 'origin').stdout)

    def test_a_lane_whose_pr_is_open_keeps_its_branch(self):
        self.github()
        wt = self.typed_lane('cart', 'feat(cart): totals', pr=22)
        self.register(wt, 'cart', 't-cart')
        self.call(BIN / 'msweep', 'repo')
        self.assertTrue(wt.exists())
        self.assertIn('feat/cart', self.git('ls-remote', '--heads', 'origin').stdout)

for _name in dir(test_mtrain_app.TrainAppTest):
    if _name.startswith('test_'):
        setattr(GitFlowTest, _name, None)


if __name__ == '__main__':
    unittest.main()
