"""mtrain's landing lock and time limits: the repo's own lock by default, the machine-wide one with
~/.config/orchestrate/<repo>/merge-lock-shared; a bounded wait for it (exit 75) and a whole-train deadline (exit 3)."""
import fcntl
import os
import subprocess
import signal
import time
import unittest
from pathlib import Path

import test_mtrain_app
from test_hygiene import BIN

ROOT = Path(__file__).resolve().parents[1]


class TrainLockTest(test_mtrain_app.TrainAppTest):
    def setUp(self):
        super().setUp()
        (self.conf / 'checks').write_text('good: sh ok.sh\n')
        self.cache = self.home / '.cache/orchestrate'
        self.cache.mkdir(parents=True, exist_ok=True)

    def opt_in(self):
        pass                                # per-repo is the default (2026-12-05)

    def share(self):
        (self.conf / 'merge-lock-shared').write_text('')

    def hold(self, name):
        f = open(self.cache / name, 'w')
        self.addCleanup(f.close)
        fcntl.flock(f, fcntl.LOCK_EX)
        return f

    def lock_path(self, where):
        return self.call(BIN / 'mtrain', '--lock-path', where).stdout.strip()

    def test_lock_path_is_machine_wide_when_the_repo_shares_it(self):
        self.share()
        self.assertEqual(self.lock_path(self.repo), str(self.cache / 'mtrain.lock'))

    def test_lock_path_is_the_repos_own_with_the_flag_from_any_worktree(self):
        self.opt_in()
        lane = self.lane()
        for where in (self.repo, lane):
            self.assertEqual(self.lock_path(where), str(self.cache / 'mtrain.repo.lock'))

    def test_a_sharing_repos_train_waits_for_the_machine_wide_lock(self):
        self.share()
        held = self.hold('mtrain.lock')
        p = subprocess.Popen([str(BIN / 'mtrain'), str(self.lane())], env=self.env, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            time.sleep(2)
            self.assertIsNone(p.poll(), 'the train ran while another held the machine-wide lock')
        finally:
            fcntl.flock(held, fcntl.LOCK_UN)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, out + err)
        self.assertIn('waiting up to 90 min', out)
        self.assertIn('would push', out)

    def test_with_the_flag_another_repos_train_does_not_hold_it_up(self):
        self.opt_in()
        self.hold('mtrain.lock')            # a train of a repo still on the machine-wide lock
        self.hold('mtrain.other.lock')      # a train of another opted-in repo
        p = self.call(BIN / 'mtrain', self.lane())
        self.assertNotIn('waiting up to', p.stdout)
        self.assertIn('would push', p.stdout)

    def test_with_the_flag_the_repos_own_trains_still_queue(self):
        self.opt_in()
        held = self.hold('mtrain.repo.lock')
        p = subprocess.Popen([str(BIN / 'mtrain'), str(self.lane())], env=self.env, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            time.sleep(2)
            self.assertIsNone(p.poll(), "the train ran while another of the repo's trains held its lock")
        finally:
            fcntl.flock(held, fcntl.LOCK_UN)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, out + err)
        self.assertIn('would push', out)


    def raw(self, *cmd):
        return subprocess.run([str(c) for c in cmd], env=self.env, capture_output=True, text=True, timeout=30)

    def started(self, cmd, **kw):
        p = subprocess.Popen([str(c) for c in cmd], env=self.env, text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, **kw)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p

    def test_land_sh_takes_the_same_lock_as_mtrain(self):
        # example-app's land.sh looks the lock up through `mtrain --lock-path` (a pinned <worktree>@<sha> too).
        lane = self.lane()
        sha = self.git('rev-parse', 'HEAD', path=lane).stdout.strip()
        self.env['ORCH_BIN'] = str(BIN)
        self.env.pop('LAND_LOCK', None)
        for shared, name in ((False, 'mtrain.repo.lock'), (True, 'mtrain.lock')):
            with self.subTest(shared=shared):
                if shared:
                    self.share()
                held = self.hold(name)
                p = self.started(['bash', ROOT / 'config/example-app/land.sh', f'{lane}@{sha}'], cwd=self.repo,
                                 start_new_session=True)
                time.sleep(2)
                self.assertIsNone(p.poll(), 'land.sh went past the landing lock another train held')
                os.killpg(p.pid, signal.SIGKILL)   # its flock child too, which holds the pipes
                out, err = p.communicate(timeout=10)
                self.assertIn('another landing (mtrain or land.sh) is running; waiting for it', out, err)
                held.close()

    def test_mheavy_lends_the_landing_block_only_while_no_train_lock_is_held(self):
        probe = ['bash', '-c', f'eval "$(sed -n \'/^train_idle() {{/,/^}}/p\' {BIN / "mrun"})"; train_idle']
        self.assertEqual(self.raw(*probe).returncode, 0)
        (self.cache / 'mtrain.lock').write_text('')
        self.assertEqual(self.raw(*probe).returncode, 0, 'an unheld lock file means no train')
        for name in ('mtrain.lock', 'mtrain.other.lock'):
            with self.subTest(name=name):
                held = self.hold(name)
                self.assertNotEqual(self.raw(*probe).returncode, 0, f'{name} is held: a train runs')
                held.close()

    def test_app_steps_time_out_only_once_they_have_the_landing_block(self):
        # Another repo's train may hold the landing block for a step (merge-lock-per-repo): the wait for it must not
        # count against an install's or a gate's own time limit, so the timeout runs inside mheavy, never around it.
        self.opt_in()
        self.env['MREMOTE_75'] = '1'
        self.script('bun', '#!/bin/sh\nexit 0\n')
        (self.repo / 'bun.lock').write_text('{}\n')
        self.git('add', '-A'); self.git('commit', '-qm', 'lockfile'); self.git('push', '-q', 'origin', 'HEAD:main')
        real = subprocess.run(['sh', '-c', 'command -v timeout'], capture_output=True, text=True).stdout.strip()
        self.script('timeout', f'#!/bin/sh\necho "timeout $*" >> "$HOME/timeout.log"\nexec {real} "$@"\n')
        p = self.call(BIN / 'mtrain', self.lane())
        self.assertIn('would push', p.stdout)
        heavy = (self.home / 'mheavy.log').read_text()
        self.assertIn('mheavy timeout 900 bun install', heavy)
        self.assertIn('mheavy timeout 3600 ', heavy)
        wrapped = [l for l in (self.home / 'timeout.log').read_text().splitlines() if ' mheavy ' in f' {l} ']
        self.assertEqual(wrapped, [], 'a timeout wraps mheavy, so its landing-block wait counts against it')

    def test_an_app_train_waits_for_the_landing_block_another_train_holds(self):
        # The real mheavy: the step waits for the block (no timeout running), then the train lands.
        self.opt_in()
        self.env['MREMOTE_75'] = '1'
        (self.fake / 'mheavy').unlink()
        heavy = self.home / '.cache/atlas-heavy'
        heavy.mkdir(parents=True)
        block = open(heavy / 'landing', 'w')
        self.addCleanup(block.close)
        fcntl.flock(block, fcntl.LOCK_EX)
        p = self.started([BIN / 'mtrain', self.lane()])
        try:
            time.sleep(3)
            self.assertIsNone(p.poll(), 'the gate ran while another train held the landing block')
        finally:
            fcntl.flock(block, fcntl.LOCK_UN)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, out + err)
        self.assertIn('would push', out)

    def test_a_train_gives_up_on_a_lock_held_past_its_wait_and_names_the_holder(self):
        held = self.hold('mtrain.repo.lock')
        (self.cache / 'mtrain.repo.lock.holder').write_text('4242 2026-12-05T10:00:00+10:00 /some/lane\n')
        self.env['MTRAIN_LOCK_WAIT_SEC'] = '2'
        p = self.call(BIN / 'mtrain', self.lane(), ok=False)
        self.assertEqual(p.returncode, 75, p.stdout + p.stderr)
        self.assertIn('4242', p.stderr)
        self.assertIn('nothing done', p.stderr)
        self.assertNotIn('would push', p.stdout)
        held.close()

    def test_a_train_records_itself_as_the_holder(self):
        lane = self.lane()
        p = self.call(BIN / 'mtrain', lane)
        self.assertIn('would push', p.stdout)
        self.assertIn(str(lane), (self.cache / 'mtrain.repo.lock.holder').read_text())

    def test_a_train_past_its_deadline_lands_nothing(self):
        self.env['MTRAIN_MAX_SEC'] = '0'
        p = self.call(BIN / 'mtrain', self.lane(), ok=False)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn('nothing landed', p.stderr)
        self.assertNotIn('would push', p.stdout)

    def test_step_timeouts_are_cut_to_the_trains_time_left(self):
        self.env['MREMOTE_75'] = '1'
        self.env['MTRAIN_MAX_SEC'] = '600'
        p = self.call(BIN / 'mtrain', self.lane())
        heavy = (self.home / 'mheavy.log').read_text()
        self.assertRegex(heavy, r'mheavy timeout (5[0-9]{2}|600) ', 'the gate kept its full hour inside a 10-minute train')
        self.assertNotIn('timeout 3600', heavy)


for _name in dir(test_mtrain_app.TrainAppTest):
    if _name.startswith('test_'):
        setattr(TrainLockTest, _name, None)


if __name__ == '__main__':
    unittest.main()
