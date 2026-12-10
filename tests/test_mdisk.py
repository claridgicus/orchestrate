"""mdisk: retention for orchestrate's leftovers (2026-12-08: /home hit 100%, lanes failed with ENOSPC)."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'
OLD = time.time() - 5 * 86400


def age(path, when=OLD):
    for root, dirs, files in os.walk(path, topdown=False):
        for n in dirs + files:
            os.utime(os.path.join(root, n), (when, when))
    os.utime(path, (when, when))


class DiskTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mdisk-')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.c = self.home / '.cache/orchestrate'
        (self.c / 'lanes').mkdir(parents=True)
        self.env = {**os.environ, 'HOME': str(self.home), 'MDISK_FS': str(self.home)}

    def mk(self, rel, files=('x.bin',), old=True):
        d = self.home / rel
        d.mkdir(parents=True, exist_ok=True)
        for f in files:
            (d / f).write_text('data\n')
        if old:
            age(d)
        return d

    def lane(self, slug, path):
        (self.c / 'lanes' / slug).write_text(f't1 - {path} task\n')

    def worktree(self, name):
        d = self.home / 'code' / name
        d.mkdir(parents=True)
        (d / '.git').write_text('gitdir: /elsewhere\n')
        return d

    def mdisk(self, *a, ok=True):
        p = subprocess.run([str(BIN / 'mdisk'), *a], env=self.env, capture_output=True, text=True, timeout=60)
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def test_clean_follows_the_rules(self):
        live = self.worktree('repo-live'); self.lane('live', live)
        closed = self.worktree('repo-closed')
        idle = self.worktree('repo-idle'); self.lane('idle', idle)
        parent = self.home / 'code' / 'repo'; (parent / '.git').mkdir(parents=True)
        t_live = self.mk('code/repo-live/target', old=False)              # registered, touched now: kept
        t_idle = self.mk('code/repo-idle/target')                         # registered, idle 5 days: goes
        t_closed = self.mk('code/repo-closed/crates/target')              # no lane, idle: goes
        t_parent = self.mk('code/repo/target')                            # a parent checkout's own: kept
        cache_closed = self.mk('.cache/gone-lane-target')                 # ~/.cache/<name>-target, no lane: goes
        cache_live = self.mk('.cache/view-rs/target-live', old=False)     # lane 'live', recent: kept
        lead_closed = self.mk('.cache/orchestrate/leads/repo/closed', files=('report.md', 'shot.png'))
        lead_live = self.mk('.cache/orchestrate/leads/repo/live')         # lane still registered: kept
        tmp_old = self.mk('.cache/orchestrate/tmp/tmp.old')
        tmp_new = self.mk('.cache/orchestrate/tmp/tmp.new', old=False)
        out = self.mdisk('clean').stdout
        for gone in (t_idle, t_closed, cache_closed, lead_closed, tmp_old):
            self.assertFalse(gone.exists(), f'{gone} should be gone\n{out}')
        for kept in (t_live, t_parent, cache_live, lead_live, tmp_new, closed, idle):
            self.assertTrue(kept.exists(), f'{kept} should be kept\n{out}')
        self.assertTrue((self.c / 'archive/leads/repo/closed/report.md').exists(), "the closed lane's report is kept")
        self.assertIn('freed', out)

    def test_dry_run_deletes_nothing(self):
        d = self.mk('.cache/orchestrate/tmp/tmp.old')
        out = self.mdisk('clean', '--dry-run').stdout
        self.assertTrue(d.exists())
        self.assertIn('would remove', out)

    def test_guard(self):
        self.mdisk('guard', '0')
        p = self.mdisk('guard', '999999999', ok=False)
        self.assertEqual(p.returncode, 28)
        self.assertIn('free on /home', p.stderr)


if __name__ == '__main__':
    unittest.main()
