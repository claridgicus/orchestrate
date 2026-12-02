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
        self.env = {**os.environ, 'HOME': str(self.home), 'PATH': f'{fake}:{BIN}:/usr/bin:/bin',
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
