"""glab-locked: concurrent glab calls past the token's expiry refresh it exactly once (search-app 2026-12-07: parallel
refreshes with one rotating refresh token got the OAuth grant revoked)."""
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'

# A fake glab that, like the real one, refreshes when the token has expired: slowly, counting each refresh, then
# writing a new expiry 2 h out.
FAKE = r'''#!/bin/bash
cfg=$GLAB_CONFIG_DIR/config.yml
v=$(sed -n 's/^[[:space:]]*oauth2_expiry_date:[[:space:]]*//p' "$cfg" | tr -d '"')
if [ "$(date -d "$v" +%s)" -le "$(date +%s)" ]; then
  sleep 0.5
  echo refresh >> "$GLAB_CONFIG_DIR/refreshes"
  sed -i "s/oauth2_expiry_date: .*/oauth2_expiry_date: \"$(date -d '+2 hours' +%Y-%m-%dT%H:%M:%S%:z)\"/" "$cfg"
fi
echo "ran $*" >> "$GLAB_CONFIG_DIR/calls"
'''


class GlabLockedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='glab-locked-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfgdir = self.root / 'glab-cli'
        self.cfgdir.mkdir()
        real = self.root / 'glab-real'
        real.write_text(FAKE)
        real.chmod(0o755)
        self.env = {**os.environ, 'HOME': str(self.root), 'GLAB_REAL': str(real), 'GLAB_CONFIG_DIR': str(self.cfgdir),
                    'GLAB_REFRESH_LOCK': str(self.root / 'refresh.lock')}

    def expires(self, delta):
        t = (datetime.now().astimezone() + delta).isoformat(timespec='seconds')
        (self.cfgdir / 'config.yml').write_text(
            f'hosts:\n    gitlab.com:\n        is_oauth2: "true"\n        oauth2_expiry_date: "{t}"\n')

    def refreshes(self):
        f = self.cfgdir / 'refreshes'
        return len(f.read_text().splitlines()) if f.exists() else 0

    def burst(self, tool, n=10):
        ps = [subprocess.Popen([str(tool), 'mr', 'list', str(i)], env=self.env) for i in range(n)]
        for p in ps:
            self.assertEqual(p.wait(timeout=60), 0)
        return len((self.cfgdir / 'calls').read_text().splitlines())

    def test_unwrapped_parallel_calls_refresh_many_times(self):
        # The race this fixes: the fake alone, ten at once past expiry.
        self.expires(timedelta(seconds=-5))
        self.burst(self.env['GLAB_REAL'])
        self.assertGreater(self.refreshes(), 1)

    def test_parallel_calls_past_expiry_refresh_once(self):
        self.expires(timedelta(seconds=-5))
        calls = self.burst(BIN / 'glab-locked')
        self.assertEqual(self.refreshes(), 1)
        self.assertEqual(calls, 10 + 1, 'every call ran, plus the one refresh call')

    def test_killing_the_caller_mid_refresh_still_saves_the_new_token(self):
        # search-app 2026-12-08: a caller killed between GitLab rotating the token and glab saving it left a spent
        # refresh token on disk. The refresh now runs in its own session and finishes regardless.
        import signal
        self.expires(timedelta(seconds=-5))
        p = subprocess.Popen([str(BIN / 'glab-locked'), 'mr', 'list'], env=self.env, start_new_session=True)
        time.sleep(0.2)                      # the fake refresh takes 0.5 s
        os.killpg(p.pid, signal.SIGKILL)     # the caller's whole process group, as a tool timeout would
        p.wait(timeout=10)
        for _ in range(40):
            if self.refreshes():
                break
            time.sleep(0.1)
        time.sleep(0.3)
        self.assertEqual(self.refreshes(), 1, 'the refresh finished although its caller was killed')
        v = [l for l in (self.cfgdir / 'config.yml').read_text().splitlines() if 'oauth2_expiry_date' in l][0]
        self.assertGreater(datetime.fromisoformat(v.split(': ', 1)[1].strip('"')), datetime.now().astimezone(),
                           'the new expiry was saved')

    def test_near_expiry_counts_as_due_and_fresh_tokens_pass_straight_through(self):
        self.expires(timedelta(hours=1))
        self.burst(BIN / 'glab-locked', n=3)
        self.assertEqual(self.refreshes(), 0)
        self.assertFalse((self.root / 'refresh.lock').exists(), 'a fresh token never takes the lock')

    def test_no_oauth_token_runs_straight_through(self):
        (self.cfgdir / 'config.yml').write_text('hosts:\n    gitlab.com:\n        token: x\n')
        self.assertEqual(self.burst(BIN / 'glab-locked', n=2), 2)


if __name__ == '__main__':
    unittest.main()
