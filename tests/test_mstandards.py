"""mstandards: weekly read-only standards visits that propose lint rules (fake agents; real git, real mevent)."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'

PROPOSALS = {'proposals': [
    {'id': 'no-comments', 'title': 'Ban comments in source', 'rule': 'no // or /* */ in src', 'value': 'high',
     'linter': 'script: lint-comments', 'violations': 12, 'measured': 'grep -c //', 'autofix': False, 'ratchet': 12,
     'replaces': [{'file': 'CLAUDE.md', 'line': 3, 'text': 'Never write comments'}], 'config': 'sketch'},
    {'id': 'no-console', 'title': 'No console.log', 'rule': 'no console.log', 'value': 'medium',
     'linter': 'biome noConsole', 'violations': 0, 'measured': 'grep', 'autofix': True, 'ratchet': None},
    {'id': 'typed-errors', 'title': 'Typed errors', 'rule': 'no throw of strings', 'value': 'low',
     'linter': 'eslint no-throw-literal', 'violations': 3, 'measured': 'grep', 'autofix': False, 'ratchet': 3},
]}


class StandardsTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix='mstandards-test-')
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.home = self.root / 'home'
        self.code = self.home / 'code'
        self.fake = self.root / 'fake'
        self.fake.mkdir()
        self.fx = self.root / 'fx'
        self.fx.mkdir()
        (self.home / '.config/orchestrate/app').mkdir(parents=True)
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home), 'MSTANDARDS_CODE': str(self.code),
                    'PATH': f'{self.fake}:{BIN}:/usr/bin:/bin', 'FX': str(self.fx), 'GIT_CONFIG_GLOBAL': '/dev/null',
                    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
        self.env.pop('CLAUDECODE', None)
        self.env.pop('MSTANDARDS_AGENT', None)
        g = lambda *a: subprocess.run(['git', *map(str, a)], env=self.env, check=True, capture_output=True)
        origin = self.root / 'origin.git'
        g('init', '-q', '--bare', '-b', 'main', origin)
        work = self.root / 'work'
        g('clone', '-q', origin, work)
        (work / 'CLAUDE.md').write_text('# rules\n\nNever write comments.\n')
        (work / 'biome.json').write_text('{"linter": {"enabled": true}}\n')
        (work / 'src').mkdir()
        (work / 'src/a.ts').write_text('// a comment\nexport const a = 1\n')
        g('-C', work, 'add', '-A'); g('-C', work, 'commit', '-qm', 'base'); g('-C', work, 'push', '-q', 'origin', 'HEAD:main')
        g('clone', '-q', origin, self.code / 'app')
        g('-C', self.code / 'app', 'remote', 'set-head', 'origin', 'main')
        self.work, self.g = work, g
        self.agent('claude', PROPOSALS)
        self.agent('codex', PROPOSALS)

    def agent(self, name, props, fail=None):
        # writes proposals to the path named in the brief; records its argv
        body = (f'#!/bin/sh\necho "$@" > "$FX/{name}.args"\n'
                + (f'echo "{fail}" >&2; exit 1\n' if fail else
                   f'out=$(echo "$@" | grep -o "/[^ ]*proposals.json" | head -1)\n'
                   f"cat > \"$out\" <<'J'\n{json.dumps(props)}\nJ\necho \"STANDARDS-DONE $out\"\n"))
        f = self.fake / name
        f.write_text(body)
        f.chmod(0o755)

    def run_(self, *a, ok=True):
        p = subprocess.run([str(BIN / 'mstandards'), *a], env=self.env, capture_output=True, text=True, timeout=120)
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def std(self):
        return self.home / '.cache/orchestrate/standards/app'

    def test_a_visit_writes_ranked_proposals_and_tells_orch(self):
        p = self.run_('app')
        self.assertIn('3 proposal(s)', p.stdout)
        report = sorted(self.std().glob('*.md'))[-1].read_text()
        self.assertLess(report.index('no-comments'), report.index('no-console'))      # high before medium
        self.assertLess(report.index('no-console'), report.index('typed-errors'))
        self.assertIn('Replaces prose:** CLAUDE.md:3', report)
        ctx = sorted(self.std().glob('run-*/context.md'))[-1].read_text()
        self.assertIn('Never write comments', ctx)                                       # prose read
        self.assertIn('biome.json', ctx)                                                 # lint setup read
        args = (self.fx / 'claude.args').read_text()
        for flag in ('--restricted', 'claude-sonnet-5-5', 'dontAsk'):
            self.assertIn(flag, args)
        self.assertIn('WebFetch', args[args.index('--disallowedTools'):])
        self.assertIn('Edit(', args)                                                      # the run folder, by an Edit rule
        self.assertNotIn('Write(', args)
        bus = (self.home / '.cache/orchestrate/events/app.log').read_text()
        self.assertIn('from=mstandards to=orch NOTE mstandards: 3 coding-standards proposal(s) for app', bus)
        self.assertEqual(subprocess.run(['git', '-C', self.code / 'app', 'status', '--porcelain'], capture_output=True,
                                        text=True).stdout, '')                           # the repo untouched

    def test_decided_proposals_are_never_proposed_again(self):
        self.run_('app')
        self.run_('decide', 'app', 'no-comments', 'reject', 'we use doc comments')
        self.run_('decide', 'app', 'no-console', 'accept')
        st = json.loads((self.std() / 'state.json').read_text())
        self.assertEqual(st['proposals']['no-comments']['status'], 'rejected')
        time.sleep(1.1)
        p = self.run_('app')
        self.assertIn('1 proposal(s)', p.stdout)
        ctx = sorted(self.std().glob('run-*/context.md'))[-1].read_text()
        self.assertIn('no-comments [rejected]', ctx)                                     # the agent is told

    def test_dry_run_calls_no_agent_and_sends_nothing(self):
        p = self.run_('app', '--dry-run')
        self.assertIn('no agent run', p.stdout)
        self.assertFalse((self.fx / 'claude.args').exists())
        self.assertFalse((self.home / '.cache/orchestrate/events/app.log').exists())

    def test_quota_is_a_skip_and_codex_is_supported(self):
        (self.home / '.config/orchestrate/app/standards').write_text('agent=codex\n')
        self.agent('codex', None, fail='You have hit your usage limit')
        p = self.run_('app')
        self.assertIn('skipped: quota', p.stdout)
        self.assertIn('exec -C', (self.fx / 'codex.args').read_text())
        st = json.loads((self.std() / 'state.json').read_text())
        self.assertNotIn('last_visit', st)
        self.assertNotIn('app', self.run_('due').stdout.split())                         # waits out the quota

    def test_due_is_weekly_skips_unchanged_and_honours_off(self):
        self.assertEqual(self.run_('due').stdout.split(), ['app'])
        self.run_('app')
        self.assertEqual(self.run_('due').stdout.strip(), 'nothing due')                 # visited now
        st = json.loads((self.std() / 'state.json').read_text())
        st['last_visit'] -= 8 * 86400
        (self.std() / 'state.json').write_text(json.dumps(st))
        self.assertEqual(self.run_('due').stdout.strip(), 'nothing due')                 # a week on, but no new commits
        (self.work / 'b.ts').write_text('export const b = 2\n')
        self.g('-C', self.work, 'add', '-A'); self.g('-C', self.work, 'commit', '-qm', 'b')
        self.g('-C', self.work, 'push', '-q', 'origin', 'HEAD:main')
        self.g('-C', self.code / 'app', 'fetch', '-q', 'origin')
        self.assertEqual(self.run_('due').stdout.split(), ['app'])
        (self.home / '.config/orchestrate/app/standards').write_text('off\n')
        self.assertEqual(self.run_('due').stdout.strip(), 'nothing due')


if __name__ == '__main__':
    unittest.main()
