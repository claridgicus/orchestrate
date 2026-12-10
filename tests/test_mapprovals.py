"""mapprovals: approval requests still waiting on the user, read from the event bus."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'


def ts(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.localtime(t))


class ApprovalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mapprovals-test-')
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.cache = self.home / '.cache/orchestrate'
        for d in ('events', 'lanes', 'leads'):
            (self.cache / d).mkdir(parents=True)
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home)}
        self.now = time.time()

    def bus(self, repo, *lines):
        with open(self.cache / f'events/{repo}.log', 'a') as f:
            for ago_min, rest in lines:
                f.write(f'{ts(self.now - ago_min * 60)} {rest}\n')

    def lane(self, branch):
        (self.cache / 'lanes' / branch).write_text('t1 tab /x task\n')

    def run_(self, *args):
        return subprocess.run([str(BIN / 'mapprovals'), *args], env=self.env, capture_output=True, text=True,
                              timeout=30).stdout

    def test_waiting_requests_are_listed_answered_ones_are_not(self):
        for b in ('waiting', 'queued', 'dropped', 'answered', 'gone'):
            if b != 'gone':
                self.lane(b)
        self.bus('repo',
                 (300, 'from=lead:waiting to=orch APPROVE-ME waiting: fixes the cart — report.md'),
                 (300, 'from=lead:queued to=orch APPROVE-ME queued one'),
                 (200, 'from=orch to=merge QUEUED queued abc the user approved'),
                 (300, 'from=lead:dropped to=orch APPROVE-ME dropped one'),
                 (100, 'from=merge to=lead:dropped DROPPED gate'),
                 (300, 'from=lead:answered to=orch APPROVE-ME answered one'),
                 (100, 'from=orch to=lead:answered ANSWER the user wants a screenshot first'),
                 (300, 'from=lead:gone to=orch APPROVE-ME a lane cleaned up since'))
        out = self.run_()
        self.assertIn('repo/waiting: waiting: fixes the cart', out)
        for b in ('queued', 'dropped', 'answered', 'gone'):
            self.assertNotIn(f'repo/{b}:', out)

    def test_a_new_request_after_an_answer_waits_again(self):
        self.lane('again')
        self.bus('repo',
                 (500, 'from=lead:again to=orch APPROVE-ME first'),
                 (400, 'from=orch to=merge QUEUED again abc'),
                 (30, 'from=lead:again to=orch APPROVE-ME second, after a refix'))
        self.assertIn('repo/again: second, after a refix', self.run_())

    def test_older_and_tsv_for_the_watchdog(self):
        self.lane('old')
        self.lane('new')
        self.bus('repo', (60, 'from=lead:old to=orch APPROVE-ME old one'),
                 (5, 'from=lead:new to=orch APPROVE-ME new one'))
        rows = [r.split('\t') for r in self.run_('--tsv', '--older', '15').splitlines()]
        self.assertEqual([r[1:3] for r in rows], [['repo', 'old']])
        self.assertGreaterEqual(int(rows[0][0]), 3500)
        self.assertIn('nothing waiting on the user', self.run_('other-repo'))


if __name__ == '__main__':
    unittest.main()
