"""mretro: phases from the bus, overrun judgement, scan and the retro run (Claude faked)."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'
H = 3600


def ts(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.localtime(t))


class RetroTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mretro-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.cache = self.home / '.cache/orchestrate'
        (self.cache / 'events').mkdir(parents=True)
        self.fake = self.root / 'bin'
        self.fake.mkdir()
        # a fake claude: records its arguments, answers with a retro unless FAKE_CLAUDE_FAIL
        (self.fake / 'claude').write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$HOME/claude-args"\n'
                                          '[ -n "$FAKE_CLAUDE_FAIL" ] && { echo "no summary here"; exit 0; }\n'
                                          'printf "# Retro\\nbody\\nSUMMARY: 30h vs 12h; approval waited 20h; batch approvals\\n"\n')
        (self.fake / 'claude').chmod(0o755)
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home), 'PATH': f'{self.fake}:{BIN}:/usr/bin:/bin'}
        self.env.pop('CLAUDECODE', None)
        self.now = time.time()

    def call(self, *args, ok=True):
        p = subprocess.run([str(BIN / 'mretro'), *args], env=self.env, capture_output=True, text=True, timeout=60)
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def lane(self, repo, branch, start, build=2, approval=1, queue=1, deploy=0.5, drops=0):
        t = start
        lines = [f'{ts(t)} from=lead:{branch} to=orch STATUS started']
        t += build * H; lines.append(f'{ts(t)} from=lead:{branch} to=orch APPROVE-ME ready — report.md')
        for _ in range(drops):
            lines.append(f'{ts(t)} from=merge to=lead:{branch} DROPPED gate failed')
        t += approval * H; lines.append(f'{ts(t)} from=orch to=merge QUEUED {branch} abc123 the user approved')
        t += queue * H; lines.append(f'{ts(t)} from=merge to=lead:{branch} LANDED abc123')
        t += deploy * H; lines.append(f'{ts(t)} from=merge to=lead:{branch} LIVE abc123 deployed')
        with open(self.cache / f'events/{repo}.log', 'a') as f:
            f.write('\n'.join(lines) + '\n')
        return t

    def test_phases_are_split_from_the_bus(self):
        self.lane('repo', 'feat', self.now - 10 * H, build=3, approval=2, queue=1, deploy=0.5, drops=1)
        out = self.call('phases', 'repo', 'feat').stdout
        self.assertIn('| build | 3.0', out)
        self.assertIn('| approval | 2.0', out)
        self.assertIn('| queue | 1.0', out)
        self.assertIn('| deploy | 0.5', out)
        self.assertIn('| **total** | 6.5', out)
        self.assertIn('Drops 1', out)

    def test_a_size_sets_the_limit(self):
        self.lane('repo', 'feat', self.now - 10 * H, build=3, approval=2, queue=1, deploy=0.5)
        self.call('meta', 'feat', 'repo', 'task-1', '4')
        meta = json.loads((self.cache / 'lane-meta/feat.json').read_text())
        meta['launched'] = self.now - 10 * H
        (self.cache / 'lane-meta/feat.json').write_text(json.dumps(meta))
        out = self.call('phases', 'repo', 'feat').stdout
        self.assertIn('size 4h', out)
        self.assertTrue(out.strip().endswith('overran'))
        self.call('size', 'feat', '8h')
        self.assertTrue(self.call('phases', 'repo', 'feat').stdout.strip().endswith('within'))
        for bad in ('S', '3', '12', '16h'):
            self.assertNotEqual(self.call('size', 'feat', bad, ok=False).returncode, 0)

    def test_without_a_size_history_decides(self):
        for i in range(8):
            self.lane('repo', f'past{i}', self.now - 100 * H, build=1, approval=1, queue=1, deploy=1)
        self.lane('repo', 'slow', self.now - 50 * H, build=20, approval=10, queue=5, deploy=1)
        self.lane('repo', 'quick', self.now - 50 * H, build=1, approval=1, queue=1, deploy=0.5)
        self.assertTrue(self.call('phases', 'repo', 'slow').stdout.strip().endswith('overran'))
        self.assertTrue(self.call('phases', 'repo', 'quick').stdout.strip().endswith('within'))

    def test_scan_runs_retros_for_overruns_once_and_reports_to_orch(self):
        for i in range(8):
            self.lane('repo', f'past{i}', self.now - 200 * H, build=1, approval=1, queue=1, deploy=1)
        self.lane('repo', 'slow', self.now - 40 * H, build=20, approval=10, queue=5, deploy=1)
        dry = self.call('scan', '--dry-run').stdout
        self.assertIn('overran   repo/slow', dry)
        self.assertNotIn('past', dry)                             # LIVE before the first scan's lookback
        self.assertFalse((self.cache / 'retros/repo/slow.md').exists())
        self.call('scan')
        report = (self.cache / 'retros/repo/slow.md').read_text()
        self.assertIn('SUMMARY: 30h vs 12h', report)
        evidence = (self.cache / 'retros/repo/slow.evidence.md').read_text()
        self.assertIn('| build | 20.0', evidence)
        self.assertIn('QUEUED slow', evidence)
        args = (self.home / 'claude-args').read_text().split('\n')
        for flag in ('--restricted', '--strict-mcp-config', 'dontAsk', '--no-session-persistence'):
            self.assertIn(flag, args)
        self.assertIn('Edit', args[args.index('--disallowedTools'):])
        bus = (self.cache / 'events/repo.log').read_text()
        self.assertIn('from=mretro to=orch NOTE retro slow: 30h vs 12h', bus)
        (self.home / 'claude-args').unlink()
        self.call('scan')
        self.assertFalse((self.home / 'claude-args').exists())   # never twice

    def test_a_failed_retro_is_retried_then_given_up(self):
        self.lane('repo', 'slow', self.now - 40 * H, build=20, approval=10, queue=5, deploy=1)
        self.call('size', 'slow', '1')
        self.env['FAKE_CLAUDE_FAIL'] = '1'
        for _ in range(4):
            self.call('scan')
        self.assertTrue((self.cache / 'retros/repo/slow.failed').exists())
        self.assertFalse((self.cache / 'retros/repo/slow.md').exists())
        state = json.loads((self.cache / 'retros/state.json').read_text())
        self.assertEqual(state['lanes']['repo/slow']['tries'], 3)
        self.assertNotIn('from=mretro', (self.cache / 'events/repo.log').read_text())

    def test_lanes_not_live_are_left(self):
        with open(self.cache / 'events/repo.log', 'a') as f:
            f.write(f'{ts(self.now - 50 * H)} from=lead:wip to=orch STATUS started\n')
        self.call('size', 'wip', '1')
        self.assertNotIn('wip', self.call('scan', '--dry-run').stdout)
        self.assertIn('not LIVE yet', self.call('phases', 'repo', 'wip').stdout)


if __name__ == '__main__':
    unittest.main()
