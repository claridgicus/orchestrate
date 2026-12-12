"""mrun-guard: in a lane, heavy commands run raw are refused (2026-12-07: hard block after the box overloaded)."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'

DENY = ['bun test', 'bun run typecheck', 'npx tsc --noEmit', 'cd app && bun run build',
        'timeout 900 ~/.cargo/bin/cargo clippy --workspace', './gradlew assembleDebug', 'npm run test:unit',
        'taskset -c 8-15 bun run lint', 'vite build', 'bunx vitest run', 'cargo +stable test -p core']
ALLOW = ['mrun bun test', 'cd app && mrun bun run build', 'mready --no-rebase', 'mheavy bun run typecheck',
         'bun install', 'git commit -m "feat: x"', 'bun run dev', 'vite dev --port 5173', 'cargo --version',
         'grep -r "bun test" docs', 'echo build', 'bun test --help']


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mrun-guard-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.lanes = root / 'lanes'
        self.lanes.mkdir()
        self.lane = root / 'code' / 'repo-feature'
        (self.lane / 'app').mkdir(parents=True)
        (self.lanes / 'feature').write_text(f't1 - {self.lane} task-1\n')
        self.parent = root / 'code' / 'repo'
        self.parent.mkdir()

    def decision(self, cmd, cwd, **env):
        p = subprocess.run([str(BIN / 'mrun-guard')], input=json.dumps({'tool_name': 'Bash', 'tool_input': {'command': cmd},
                           'cwd': str(cwd)}), capture_output=True, text=True, timeout=10,
                           env={**os.environ, 'MRUN_GUARD_LANES': str(self.lanes), **env})
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)['hookSpecificOutput'] if p.stdout.strip() else None

    def test_heavy_commands_in_a_lane_are_refused_with_the_mrun_line(self):
        for c in DENY:
            with self.subTest(c=c):
                d = self.decision(c, self.lane / 'app')
                self.assertIsNotNone(d, c)
                self.assertEqual(d['permissionDecision'], 'deny')
                self.assertIn('mrun', d['permissionDecisionReason'])

    def test_wrapped_and_light_commands_pass(self):
        for c in ALLOW:
            with self.subTest(c=c):
                self.assertIsNone(self.decision(c, self.lane), c)

    def test_outside_a_lane_nothing_is_checked(self):
        self.assertIsNone(self.decision('bun test', self.parent))

    def test_off_switch(self):
        self.assertIsNone(self.decision('bun test', self.lane, MRUN_GUARD_OFF='1'))


if __name__ == '__main__':
    unittest.main()
