"""mpanel-close and msweep's orphan panels, against a fake herdr (hc + herdr-app) that models keep."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'

FAKE_HC = r'''#!/usr/bin/env python3
import json, os, sys
f = os.environ['FAKE_HERDR']; s = json.load(open(f)); a = sys.argv[1:]
def save(): json.dump(s, open(f, 'w'))
if a[0] == 'get':
    t = s.get(a[1])
    if not t: sys.exit(1)
    print(json.dumps({**t, 'address': a[1]}))
elif a[0] == 'ls':
    print(json.dumps({'terminals': [{'address': k, 'cwd': v.get('cwd', '/'), 'where': v['labels'].get('where', ''),
                                     'state': v['state'], 'agent': v.get('agent', 'claude-code'),
                                     'status': v.get('status')} for k, v in s.items()]}))
elif a[0] == 'keep':
    s[a[1]]['keep'] = a[2:] != ['--off']; save()
elif a[0] == 'kill':
    t = s.get(a[1])
    if t:
        if t.get('keep'): t['agent'] = 'zsh'           # keep: the program is replaced by a shell, panel stays
        else: t['state'] = 'finished'
        save()
elif a[0] == 'rm':
    if a[1] in s and s[a[1]]['state'] != 'live': del s[a[1]]; save()
elif a[0] == 'run':                                    # hc run --bg: a new pane-less terminal
    open(f + '.runs', 'a').write(json.dumps(a) + '\n')
    t = 'n%d' % (len(s) + 1)
    labels = dict(a[i + 1].split('=', 1) for i, x in enumerate(a) if x == '--label')
    s[t] = {'state': 'live', 'keep': '--keep' in a, 'agent': 'claude-code', 'status': 'working', 'labels': labels,
            'cwd': a[a.index('--cwd') + 1] if '--cwd' in a else '/'}
    save(); print(json.dumps({'address': t, 'state': 'live'}))
elif a[0] == 'label':
    s[a[1]]['labels'].update(dict(x.split('=', 1) for x in a[2:])); save()
'''

FAKE_APP = r'''#!/usr/bin/env python3
import json, os, sys
f = os.environ['FAKE_HERDR']; s = json.load(open(f)); a = sys.argv[1:]
open(os.environ['FAKE_HERDR'] + '.calls', 'a').write(' '.join(a) + '\n')
if os.environ.get('FAKE_TAB_FAIL'): sys.exit(1)
if a[:2] == ['do', 'tab.close']:
    tab = a[a.index('--id') + 1]
    for k in [k for k, v in s.items() if v['labels'].get('herdr.tab') == tab]: del s[k]
    json.dump(s, open(f, 'w'))
elif a[0] == 'ls':                                     # space "repo" (spR); a terminal with a herdr.tab has a pane
    tabs = {}
    for k, v in s.items():
        if v['state'] == 'live' and v['labels'].get('herdr.tab'):
            tabs.setdefault(v['labels']['herdr.tab'], []).append(
                {'terminal': k, 'pane': 'p-' + k, 'status': v.get('status'), 'sub_agents': []})
    print(json.dumps({'spaces': [{'id': 'spR', 'name': 'repo', 'machine': None,
                                  'tabs': [{'id': t, 'name': t, 'terminals': ts} for t, ts in tabs.items()]}]}))
elif a[:2] == ['do', 'terminal.keep']:                 # a pane as a new tab (in the focused space)
    t = a[a.index('--terminal') + 1]
    s[t]['labels'].update({'herdr.tab': 'tbK', 'herdr.space': 'spR'}); s[t]['keep'] = True
    json.dump(s, open(f, 'w')); print(json.dumps({'pending': True, 'terminal': t, 'tab': 'tbK'}))
'''


class PanelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mpanel-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.home = root / 'home'
        self.cache = self.home / '.cache/orchestrate'
        for d in ('lanes', 'leads', 'events', 'merge/repo', 'leads/repo/old-lane', 'leads/repo/live-lane'):
            (self.cache / d).mkdir(parents=True, exist_ok=True)
        (self.home / 'code').mkdir()
        fake = root / 'bin'
        fake.mkdir()
        for name, text in (('hc', FAKE_HC), ('herdr-app', FAKE_APP),
                           ('mpane', '#!/bin/sh\n[ "$1" = agents ] && printf "%s\\n" "$MOCK_AGENTS"; exit 0\n')):
            (fake / name).write_text(text)
            (fake / name).chmod(0o755)
        self.state = root / 'herdr.json'
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home), 'PATH': f'{fake}:{BIN}:/usr/bin:/bin',
                    'FAKE_HERDR': str(self.state), 'MOCK_AGENTS': ''}
        self.env.pop('FAKE_TAB_FAIL', None)

    def herdr(self, **terms):
        self.state.write_text(json.dumps({k: {'state': 'live', 'keep': True, 'agent': 'claude-code', 'status': 'idle',
                                              **v} for k, v in terms.items()}))

    def terms(self):
        return json.loads(self.state.read_text())

    def close(self, *a, ok=True):
        p = subprocess.run([str(BIN / 'mpanel-close'), *a], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p

    def test_own_tab_is_closed(self):
        self.herdr(t1={'labels': {'herdr.tab': 'tabA', 'where': 'repo / lane'}},
                   t2={'labels': {'herdr.tab': 'tabB', 'where': 'repo / other'}})
        self.close('t1', 'tabA')
        self.assertNotIn('t1', self.terms())
        self.assertIn('t2', self.terms())

    def test_tab_from_the_terminals_label_and_a_failed_tab_close_still_ends_it(self):
        self.herdr(t1={'labels': {'herdr.tab': 'tabA', 'where': 'repo / lane'}})
        self.env['FAKE_TAB_FAIL'] = '1'
        out = self.close('t1').stdout
        self.assertIn('keep off', out)
        self.assertNotIn('t1', self.terms())                   # not a shell left behind by keep

    def test_a_shared_tab_is_left_open(self):
        self.herdr(old={'labels': {'herdr.tab': 'tabM', 'where': 'repo / merge'}},
                   new={'labels': {'herdr.tab': 'tabM', 'where': 'repo / merge'}})
        out = self.close('old').stdout
        self.assertIn('shared with new', out)
        self.assertNotIn('old', self.terms())
        self.assertEqual(self.terms()['new']['state'], 'live')
        self.assertFalse(Path(str(self.state) + '.calls').exists())   # tab.close never called

    def app_calls(self):
        p = Path(str(self.state) + '.calls')
        return p.read_text().splitlines() if p.exists() else []

    def test_a_headless_terminal_is_ended_without_any_tab_close(self):
        # 2026-12-07: lanes run with no pane (mtab); the record's tab is '-'
        self.herdr(t1={'labels': {'where': 'repo / lane'}})
        out = self.close('t1', '-').stdout
        self.assertIn('keep off', out)
        self.assertNotIn('t1', self.terms())
        self.assertFalse([c for c in self.app_calls() if 'tab.close' in c])

    def test_a_headless_terminal_given_a_tab_later_has_that_tab_closed(self):
        self.herdr(t1={'labels': {'herdr.tab': 'tbK', 'where': 'repo / lane'}})   # mopen gave it one
        self.close('t1', '-')
        self.assertNotIn('t1', self.terms())
        self.assertIn('do tab.close --id tbK --confirmed true', self.app_calls())

    def lane(self, term='t1', tab='-'):
        wt = self.home / 'code/repo-lane'
        wt.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', 'init', '-q', str(wt)], check=True)
        (self.cache / 'lanes/lane').write_text(f'{term} {tab} {wt} task-x\n')
        return wt

    def test_mresume_a_headless_lane(self):
        wt = self.lane()
        proj = self.home / '.claude/projects' / str(wt).replace('/', '-').replace('.', '-')
        proj.mkdir(parents=True)
        (proj / 'abc-123.jsonl').write_text('{}\n')
        self.herdr(t1={'cwd': str(wt), 'agent': 'zsh', 'labels': {'where': 'repo / lane'}})
        p = subprocess.run([str(BIN / 'mresume'), 'lane'], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rec = (self.cache / 'lanes/lane').read_text().split()
        self.assertEqual(rec[1], '-')
        self.assertNotIn('t1', self.terms())                      # the old terminal ended, no tab to close
        self.assertEqual(self.terms()[rec[0]]['state'], 'live')
        run = json.loads(Path(str(self.state) + '.runs').read_text().splitlines()[0])
        self.assertIn('--resume abc-123', run[-1])
        self.assertFalse([c for c in self.app_calls() if 'tab.' in c])

    def mopen(self, *a, ok=True):
        p = subprocess.run([str(BIN / 'mopen'), *a], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout

    def test_mopen_gives_the_lanes_doer_a_tab_in_its_repos_space(self):
        self.lane()
        self.herdr(t1={'labels': {}}, t2={'labels': {}})
        out = self.mopen('lane')
        calls = self.app_calls()
        self.assertIn('do space.select --id spR', calls)
        self.assertIn('do terminal.keep --terminal t1 --place tab', calls)
        self.assertLess(calls.index('do space.select --id spR'), calls.index('do terminal.keep --terminal t1 --place tab'))
        self.assertIn('do tab.rename --id tbK --name lane', calls)
        self.assertIn('tab tbK in space repo', out)
        self.assertNotIn('herdr.tab', self.terms()['t2']['labels'])

    def test_mopen_a_lane_manager_and_one_already_open(self):
        (self.cache / 'leads/lane').write_text('t3 - repo\n')
        self.herdr(t3={'labels': {}}, t4={'labels': {'herdr.tab': 'tbX'}})
        self.mopen('lead:lane')
        self.assertIn('do terminal.keep --terminal t3 --place tab', self.app_calls())
        out = self.mopen('t4')
        self.assertIn('already has a pane', out)
        self.assertFalse([c for c in self.app_calls() if 'terminal.keep --terminal t4' in c])
        self.mopen('t9', ok=False)                                # not a live terminal

    def test_mpane_agents_lists_the_teams_headless_terminals(self):
        # the orchestrator's only view of a headless lane (mlanes, mwatchdog, mlead, mmerge all read it)
        wt = self.lane()
        (self.cache / 'merge/repo/terminal').write_text('t5 -\n')
        self.herdr(t1={'cwd': str(wt), 'status': 'blocked', 'labels': {}},
                   t5={'cwd': str(self.cache / 'merge/repo'), 'status': 'error', 'labels': {}},
                   t6={'cwd': '/x', 'status': 'working', 'labels': {'herdr.tab': 'tb6'}},     # has a pane
                   t7={'cwd': '/y', 'status': 'working', 'labels': {}})                       # someone's helper
        p = subprocess.run([str(BIN / 'mpane'), 'agents'], env=self.env, capture_output=True, text=True, timeout=60)
        rows = {r.split('\t')[0]: r.split('\t')[1:] for r in p.stdout.splitlines()}
        self.assertEqual(rows.get('t1'), ['blocked', str(wt)], p.stdout + p.stderr)
        self.assertEqual(rows.get('t5'), ['error', str(self.cache / 'merge/repo')])
        self.assertEqual(rows.get('t6'), ['working', '/x'])
        self.assertNotIn('t7', rows)

    def test_already_gone_is_fine(self):
        self.herdr()
        self.close('t9')

    def test_msweep_closes_orphan_panels_only(self):
        (self.cache / 'merge/repo/terminal').write_text('mNew tab\n')
        (self.cache / 'leads/live-lane').write_text('l2 tabL2 repo\n')
        (self.home / 'code/repo-live-lane').mkdir()
        (self.cache / 'lanes/live-lane').write_text(f'd2 tabD2 {self.home}/code/repo-live-lane task\n')
        lab = lambda tab, where: {'herdr.tab': tab, 'where': where}
        self.herdr(
            mOld={'cwd': str(self.cache / 'merge/repo'), 'agent': 'zsh', 'labels': lab('tM', 'repo / merge')},
            mNew={'cwd': str(self.cache / 'merge/repo'), 'status': 'working', 'labels': lab('tM', 'repo / merge')},
            l1={'cwd': str(self.cache / 'leads/repo/old-lane'), 'status': 'done', 'labels': lab('tL1', 'repo / lead·old')},
            l2={'cwd': str(self.cache / 'leads/repo/live-lane'), 'status': 'done', 'labels': lab('tL2', 'repo / lead·live')},
            busy={'cwd': str(self.home / 'code/repo-gone-busy'), 'status': 'working', 'labels': lab('tB', 'repo / busy')},
            gone={'cwd': str(self.home / 'code/repo-gone'), 'agent': 'zsh', 'labels': lab('tG', 'repo / gone')},
            mine={'cwd': str(self.home / 'code/repo-mine'), 'agent': 'zsh', 'labels': lab('tY', 'repo / mine')})
        (self.home / 'code/repo').mkdir()
        (self.home / 'code/repo-mine').mkdir()                 # a worktree that still exists: never touched
        self.env['MOCK_AGENTS'] = 'x\tidle\t/x'
        dry = subprocess.run([str(BIN / 'msweep'), 'repo', '--dry-run'], env=self.env, capture_output=True, text=True)
        self.assertEqual(len(self.terms()), 7, dry.stdout)
        subprocess.run([str(BIN / 'msweep'), 'repo'], env=self.env, capture_output=True, text=True, timeout=120)
        left = set(self.terms())
        self.assertEqual(left, {'mNew', 'l2', 'busy', 'mine'}, dry.stdout)


if __name__ == '__main__':
    unittest.main()
