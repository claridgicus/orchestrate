"""mjob claims its lane record atomically before making anything (webapp 2026-12-07: a webapp lane 'changelog'
overwrote mail-app's lane record: slugs are global and nothing checked a brand-new lane's slug)."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'


class MjobBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mjob-claim-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / 'home'
        (self.home / '.cache/orchestrate/lanes').mkdir(parents=True)
        self.fake = self.root / 'bin'
        self.fake.mkdir()
        # herdr-app/hc fail: mjob gets past the claim, then can't start a worker.
        for name in ('herdr-app', 'hc', 'mevent', 'mlead'):
            (self.fake / name).write_text('#!/bin/sh\nexit 1\n')
            (self.fake / name).chmod(0o755)
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home),
                    'PATH': f'{self.fake}:{BIN}:/usr/bin:/bin', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1',
                    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
        origin = self.root / 'origin.git'
        self.repo = self.root / 'code' / 'webapp'
        self.git('init', '-q', '--bare', '-b', 'main', str(origin), cwd=self.root)
        self.git('init', '-q', '-b', 'main', str(self.repo), cwd=self.root)
        self.git('commit', '-q', '--allow-empty', '-m', 'chore: init', cwd=self.repo)
        self.git('remote', 'add', 'origin', str(origin), cwd=self.repo)
        self.git('push', '-q', 'origin', 'main', cwd=self.repo)
        self.git('remote', 'set-head', 'origin', 'main', cwd=self.repo)

    def git(self, *a, cwd):
        subprocess.run(['git', *a], cwd=cwd, env=self.env, check=True, capture_output=True)

    def mjob(self, slug):
        return subprocess.run([str(BIN / 'mjob'), '--repo', str(self.repo), '--type', 'docs', 'task-x', slug],
                              env=self.env, capture_output=True, text=True, timeout=120)


class MjobClaimTest(MjobBase):
    def test_a_slug_another_repos_lane_holds_becomes_repo_prefixed_and_the_other_is_left_alone(self):
        # acme-integration 2026-12-11: every orchestrator opened a 'ci-pool' lane at once.
        rec = self.home / '.cache/orchestrate/lanes/changelog'
        rec.write_text('t2xg - /home/x/code/mail-app-changelog changelog-page\n')
        p = self.mjob('changelog')
        self.assertIn("slug 'changelog' belongs to another repo's lane (/home/x/code/mail-app-changelog); this lane is 'webapp-changelog'", p.stderr)
        self.assertEqual(rec.read_text(), 't2xg - /home/x/code/mail-app-changelog changelog-page\n')
        self.assertFalse((self.home / '.cache/orchestrate/lanes/webapp-changelog').exists(),
                         'the fake herdr cannot start a worker, so the new claim is released')

    def test_this_repos_own_lane_still_refuses(self):
        lane = self.root / 'code' / 'webapp-mine'
        (self.home / '.cache/orchestrate/lanes/mine').write_text(f't1 - {lane} task\n')
        p = self.mjob('mine')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("lane 'mine' is already registered", p.stderr)

    def test_a_failed_launch_releases_its_claim(self):
        p = self.mjob('fresh-slug')
        self.assertNotEqual(p.returncode, 0, 'the fake herdr-app cannot start a worker')
        self.assertFalse((self.home / '.cache/orchestrate/lanes/fresh-slug').exists(), p.stdout + p.stderr)


# A herdr that works: hc run --bg answers with a terminal, herdr-app tab.new with a tab. Both log their arguments.
FAKE_HC = r'''#!/usr/bin/env python3
import json, os, sys
open(os.environ['FAKE_LOG'], 'a').write('hc ' + json.dumps(sys.argv[1:]) + '\n')
if sys.argv[1] == 'run':
    print(json.dumps({'address': 't77', 'state': 'live'}))
'''
FAKE_APP = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ['FAKE_LOG'], 'a').write('app ' + json.dumps(a) + '\n')
if a[0] == 'ls': print(json.dumps({'spaces': []}))
elif a[0] == 'status': print('{}')
elif a[:2] == ['do', 'space.new']: print(json.dumps({'space': 'sp1'}))
elif a[:2] == ['do', 'tab.new']: print(json.dumps({'space': 'sp1', 'tab': 'tb1', 'terminal': 't88'}))
'''


class MjobHeadlessTest(MjobBase):
    """Lanes start headless (2026-12-07: tab.new jumps the window; launching lanes flicked it through every new
    tab): `hc run --bg`, no tab, the record's tab is '-'. MLANE_TABS=tab (or ~/.config/orchestrate/lane-tabs) keeps
    the old mtab path."""
    def setUp(self):
        super().setUp()
        for name, text in (('hc', FAKE_HC), ('herdr-app', FAKE_APP)):
            (self.fake / name).write_text(text)
            (self.fake / name).chmod(0o755)
        self.log = self.root / 'calls.log'
        self.env['FAKE_LOG'] = str(self.log)
        self.env.pop('MLANE_TABS', None)

    def calls(self, who):
        return [json.loads(l.split(' ', 1)[1]) for l in self.log.read_text().splitlines() if l.startswith(who + ' ')]

    def test_headless_by_default(self):
        p = self.mjob('quiet-lane')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rec = (self.home / '.cache/orchestrate/lanes/quiet-lane').read_text().split()
        self.assertEqual(rec[:2], ['t77', '-'])
        runs = [a for a in self.calls('hc') if a[0] == 'run']
        self.assertEqual(len(runs), 1)
        run = runs[0]
        for flag in ('--bg', '--no-parent', '--keep'):
            self.assertIn(flag, run)
        self.assertEqual(run[run.index('--name') + 1], 'quiet-lane')
        self.assertIn('orchestrate.repo=webapp', run)
        self.assertEqual(run[run.index('--cwd') + 1], str(self.root / 'code' / 'webapp-quiet-lane'))
        self.assertIn('bash', run[run.index('--'):])
        self.assertFalse([a for a in self.calls('app') if a[:2] in (['do', 'tab.new'], ['do', 'space.new'])],
                         'a headless lane never makes a tab')

    def test_lanes_go_to_the_lanes_dir(self):
        # 2026-12-10 (/home kept filling): ~/.config/orchestrate/lanes-dir names where lanes go.
        lanes = self.root / 'data-lanes'
        conf = self.home / '.config/orchestrate'
        conf.mkdir(parents=True, exist_ok=True)
        (conf / 'lanes-dir').write_text(f'# where lanes go\n{lanes}\n')
        p = self.mjob('far-lane')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rec = (self.home / '.cache/orchestrate/lanes/far-lane').read_text().split()
        self.assertEqual(rec[2], str(lanes / 'webapp-far-lane'))
        self.assertTrue((lanes / 'webapp-far-lane' / '.git').exists(), 'the worktree is in the lanes dir')

    def test_tab_mode_keeps_the_mtab_path(self):
        self.env['MLANE_TABS'] = 'tab'
        p = self.mjob('tab-lane')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.home / '.cache/orchestrate/lanes/tab-lane').read_text().split()[:2], ['t88', 'tb1'])
        self.assertTrue([a for a in self.calls('app') if a[:2] == ['do', 'tab.new']])
        self.assertFalse([a for a in self.calls('hc') if a[0] == 'run'])

    def test_tab_mode_from_the_config_file(self):
        conf = self.home / '.config/orchestrate'
        conf.mkdir(parents=True)
        (conf / 'lane-tabs').write_text('tab\n')
        p = self.mjob('conf-lane')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.home / '.cache/orchestrate/lanes/conf-lane').read_text().split()[1], 'tb1')


if __name__ == '__main__':
    unittest.main()
