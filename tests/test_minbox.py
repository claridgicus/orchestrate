"""minbox: bus events reach a session through its own messaging socket (a fake session socket here)."""
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'


class FakeSession:
    """A Claude Code messaging socket: records each connection's lines."""
    def __init__(self, path):
        self.path, self.got = path, []
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(path)
        self.srv.listen(8)
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            data = b''
            while chunk := c.recv(65536):
                data += chunk
            self.got.append([json.loads(l) for l in data.decode().splitlines() if l.strip()])
            c.close()

    def close(self):
        self.srv.close()
        os.unlink(self.path)


class InboxTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix='minbox-test-')
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.sock = str(self.root / 's.sock')
        self.sess = FakeSession(self.sock)
        self.env = {**os.environ, 'HOME': str(self.root), 'CLAUDE_CODE_MESSAGING_SOCKET': self.sock,
                    'CLAUDE_CODE_MESSAGING_TOKEN': 'child-tok'}

    def wait(self, n, t=10):
        end = time.time() + t
        while len(self.sess.got) < n and time.time() < end:
            time.sleep(0.1)
        return self.sess.got

    def test_bus_events_arrive_through_the_sessions_own_socket(self):
        p = subprocess.Popen([str(BIN / 'minbox'), 'repo', 'merge'], env=self.env)
        self.addCleanup(p.kill)
        got = self.wait(1)
        self.assertEqual(got[0][0], {'type': 'auth', 'token': 'child-tok'})
        self.assertIn('inbox for repo/merge is live', got[0][1]['message']['content'])
        self.assertEqual(subprocess.run([str(BIN / 'minbox'), 'live', 'repo', 'merge'], env=self.env).returncode, 0)
        time.sleep(1)  # the watch has started at the log's end
        subprocess.run([str(BIN / 'mevent'), 'send', 'repo', 'orch', 'merge', 'QUEUED', 'cart abc'], env=self.env, check=True)
        subprocess.run([str(BIN / 'mevent'), 'send', 'repo', 'orch', 'lead:x', 'NOTE', 'not for merge'], env=self.env, check=True)
        got = self.wait(2)
        body = got[1][1]['message']['content']
        self.assertIn('[bus repo]', body)
        self.assertIn('from=orch to=merge QUEUED cart abc', body)
        time.sleep(1.5)
        self.assertEqual(len(self.sess.got), 2)                        # the lead:x event isn't merge's
        # the session ends: the inbox goes with it at the next event
        self.sess.close()
        subprocess.run([str(BIN / 'mevent'), 'send', 'repo', 'orch', 'merge', 'NOTE', 'after'], env=self.env, check=True)
        p.wait(timeout=40)
        self.assertNotEqual(subprocess.run([str(BIN / 'minbox'), 'live', 'repo', 'merge'], env=self.env).returncode, 0)

    def test_refuses_without_the_sessions_env(self):
        env = {k: v for k, v in self.env.items() if not k.startswith('CLAUDE_CODE_MESSAGING')}
        p = subprocess.run([str(BIN / 'minbox'), 'repo', 'orch'], env=env, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("session's own shell", p.stderr)


if __name__ == '__main__':
    unittest.main()
