"""mchecks: a repo's ready checks (config or detected), and the self-contained script mready ships to AWS."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / 'bin'


class ChecksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mchecks-test-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / 'home'
        (self.home / '.config/orchestrate/app').mkdir(parents=True)
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home), 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                    'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@t'}
        self.origin = self.root / 'origin.git'
        self.repo = self.root / 'app'
        self.run_('git', 'init', '-q', '--bare', '-b', 'main', self.origin)
        self.run_('git', 'clone', '-q', self.origin, self.repo)
        self.conf = self.home / '.config/orchestrate/app/checks'

    def run_(self, *a, ok=True, cwd=None):
        p = subprocess.run([str(x) for x in a], env=self.env, capture_output=True, text=True, cwd=cwd, timeout=60)
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def commit(self, files, msg='c', push=False):
        for k, v in files.items():
            f = self.repo / k
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(v)
        self.run_('git', '-C', self.repo, 'add', '-A')
        self.run_('git', '-C', self.repo, 'commit', '-qm', msg)
        if push:
            self.run_('git', '-C', self.repo, 'push', '-q', 'origin', 'HEAD:main')
            self.run_('git', '-C', self.repo, 'fetch', '-q', 'origin')

    def checks(self, *a, ok=True):
        return self.run_(BIN / 'mchecks', *a, ok=ok)

    def rows(self):
        return [l.split('\t') for l in self.checks('list', self.repo).stdout.splitlines()]

    # what the checks are

    def test_the_checks_file_with_flags_comments_and_none(self):
        self.commit({'x': '1'})
        self.conf.write_text('# comment\n\ntypecheck: bun run check   [baseline]\nimage: docker build . [local]\nunit: bun test\n')
        self.assertEqual(self.rows(), [['typecheck', 'baseline', 'bun run check'], ['image', 'local', 'docker build .'],
                                       ['unit', '', 'bun test']])
        self.conf.write_text('# nothing to run here\nnone\n')
        self.assertEqual(self.rows(), [])
        self.conf.write_text('no colon here\n')
        self.checks('list', self.repo, ok=False)

    def test_detected_from_the_tree(self):
        pj = lambda s: json.dumps({'scripts': s})
        self.commit({'bun.lock': '', 'package.json': pj({'typecheck': 'tsc', 'lint': 'biome check --write .', 'test': 'vitest run'}),
                     'pkgs/a/package-lock.json': '', 'pkgs/a/package.json': pj({'check': 'tsc --noEmit', 'test': 'x'}),
                     'pkgs/b/package.json': pj({'test': 'y'}),                       # no lockfile of its own: the root's
                     'node_modules/z/bun.lock': '', 'node_modules/z/package.json': pj({'test': 'z'}),
                     'Cargo.toml': '[workspace]\n'})
        self.assertEqual(self.rows(), [
            ['typecheck', '', 'bun run typecheck'],                                  # lint --write is skipped
            ['test', '', 'bun run test'],
            ['pkgs/a check', '', 'cd pkgs/a && npm run --silent check'],             # check wins over the rest
            ['cargo test', '', 'cargo test --workspace --locked']])

    # the script

    def script(self, which='remote'):
        logd = self.root / 'logs'
        logd.mkdir(exist_ok=True)
        s = logd / f'mready-{which}.sh'
        s.write_text(self.checks('script', self.repo, 'origin/main', logd, which).stdout)
        s.chmod(0o755)
        return self.run_(s, ok=False), logd

    def test_script_runs_each_check_and_reports(self):
        self.commit({'ok.sh': 'exit 0\n', 'bad.sh': 'echo "error: broken thing"; exit 3\n'}, push=True)
        self.conf.write_text('good: sh ok.sh\nbroken: sh bad.sh\nimage: sh ok.sh [local]\n')
        p, logd = self.script()
        self.assertEqual(p.returncode, 1)
        self.assertIn('✓ good', p.stdout)
        self.assertIn('✗ broken: exit 3', p.stdout)
        self.assertNotIn('image', p.stdout)                                         # local checks aren't shipped
        self.assertIn('error: broken thing', (logd / 'check-2.log').read_text())
        p, _ = self.script('local')
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn('✓ image', p.stdout)
        self.assertIn('mchecks: 1 check(s), all passed', p.stdout)

    def test_baseline_passes_known_failures_and_fails_new_ones(self):
        tc = 'tc.sh'
        self.commit({tc: 'cat errors.txt; [ ! -s errors.txt ]\n', 'errors.txt': 'src/a.test.ts(12,5): error TS2345: old\n'}, push=True)
        self.conf.write_text('typecheck: sh tc.sh [baseline]\nstrict: sh tc.sh\n')
        # the same error as main, on another line: passes the baseline check, fails the plain one
        self.commit({'errors.txt': 'src/a.test.ts(40,7): error TS2345: old\n'})
        p, _ = self.script()
        self.assertIn('✓ typecheck (only failures origin/main has too)', p.stdout)
        self.assertIn('✗ strict', p.stdout)
        # a new error: fails, and says which
        self.commit({'errors.txt': 'src/a.test.ts(40,7): error TS2345: old\nsrc/b.ts(1,1): error TS2322: new one\n'})
        p, _ = self.script()
        self.assertIn('✗ typecheck', p.stdout)
        self.assertIn('error TSN: new one', p.stdout)
        # a failure with no error lines can't be compared: a failure
        self.commit({tc: 'exit 1\n'})
        p, _ = self.script()
        self.assertIn('✗ typecheck', p.stdout)
        self.assertIn('no error lines to compare', p.stdout)

    def test_baseline_ignores_passing_tests_named_after_failures(self):
        t = 'test.sh'
        self.commit({t: 'cat out.txt; grep -q "^(fail)" out.txt && exit 1; exit 0\n',
                     'out.txt': '(fail) known broken on main\n'}, push=True)
        self.conf.write_text('test: sh test.sh [baseline]\n')
        # the lane adds a PASSING test whose title says "failed": not a new error line
        self.commit({'out.txt': '(fail) known broken on main\n(pass) retries after a failed attach and refuses errors\n'})
        p, _ = self.script()
        self.assertIn('✓ test (only failures origin/main has too)', p.stdout)

    def test_baseline_reruns_before_counting_a_flaky_failure(self):
        # The lane's run fails one extra test the first time only (flaky): the second run of both sides clears it.
        t = 'test.sh'
        self.commit({t: 'n=$(cat .runs 2>/dev/null || echo 0); echo $((n+1)) > .runs\n'
                        'echo "(fail) known broken on main"\n'
                        '[ "$n" = 0 ] && [ -f lane.txt ] && echo "(fail) flaky photo hash test"\n'
                        'exit 1\n', '.gitignore': '.runs\n'}, push=True)
        self.conf.write_text('test: sh test.sh [baseline]\n')
        self.commit({'lane.txt': 'x\n'})
        p, _ = self.script()
        self.assertIn('running both once more', p.stdout)
        self.assertIn('✓ test (only failures origin/main has too)', p.stdout)

    def test_each_ws_runs_affected_workspaces_with_their_own_timeout(self):
        # search-app 2026-12-06: a whole-repo test hit the hour; only the lane's workspaces and their dependents run.
        (self.repo / 'package.json').write_text('{"name":"root","workspaces":["pkgs/*"]}\n')
        (self.repo / 'bun.lock').write_text('{}\n')
        for name, pj in (('a', '{"name":"a","scripts":{"test":"sleep 30"}}'),
                         ('b', '{"name":"b","dependencies":{"a":"workspace:*"},"scripts":{"test":"echo b-ran"}}'),
                         ('c', '{"name":"c","scripts":{"test":"echo c-ran; exit 1"}}')):
            (self.repo / 'pkgs' / name).mkdir(parents=True)
            (self.repo / 'pkgs' / name / 'package.json').write_text(pj + '\n')
        (self.repo / 'view').mkdir()
        (self.repo / 'view/x').write_text('1\n')
        self.run_('git', '-C', self.repo, 'add', '-A'); self.run_('git', '-C', self.repo, 'commit', '-qm', 'workspaces')
        base = self.run_('git', '-C', self.repo, 'rev-parse', 'HEAD').stdout.strip()
        self.run_('git', '-C', self.repo, 'checkout', '-qb', 'lane')
        (self.repo / 'pkgs/a/note').write_text('x\n')
        self.run_('git', '-C', self.repo, 'add', '-A'); self.run_('git', '-C', self.repo, 'commit', '-qm', 'touch a')
        self.conf.write_text('test: each_ws 2 test\nview: if_changed view -- echo VIEW-RAN\npkgs: if_changed pkgs/b pkgs/a -- echo PKGS-RAN\n')
        logd = self.root / 'logs'; logd.mkdir()
        s = self.run_(BIN / 'mchecks', 'script', self.repo, base, logd).stdout
        (logd / 'run.sh').write_text(s)
        p = self.run_('bash', logd / 'run.sh', ok=False)
        log = '\n'.join(f.read_text() for f in sorted(logd.glob('check-*.log')))
        self.assertIn('✗ pkgs/a: test timed out after 2s', log)
        self.assertIn('b-ran', log)
        self.assertNotIn('c-ran', log)
        self.assertIn('nothing under view changed: skipped', log)
        self.assertNotIn('VIEW-RAN', log)
        self.assertIn('PKGS-RAN', log)
        self.assertIn('✗ test', p.stdout)
        self.assertIn('✓ view', p.stdout)

    def test_each_ws_overrides_and_skips_from_ws_scripts(self):
        # search-app 2026-12-07: storefront/cart's test needs a display (Cypress); one admin-ui test hangs.
        (self.repo / 'package.json').write_text('{"name":"root","workspaces":["pkgs/*"]}\n')
        (self.repo / 'bun.lock').write_text('{}\n')
        for name, pj in (('a', '{"name":"a","scripts":{"test":"echo a-default-ran; exit 1"}}'),
                         ('b', '{"name":"b","scripts":{"test":"echo b-ran"}}'),
                         ('c', '{"name":"c","scripts":{"test":"echo c-should-be-skipped; exit 1"}}')):
            (self.repo / 'pkgs' / name).mkdir(parents=True)
            (self.repo / 'pkgs' / name / 'package.json').write_text(pj + '\n')
        self.run_('git', '-C', self.repo, 'add', '-A'); self.run_('git', '-C', self.repo, 'commit', '-qm', 'ws')
        base = self.run_('git', '-C', self.repo, 'rev-parse', 'HEAD').stdout.strip()
        for n in 'abc':
            (self.repo / 'pkgs' / n / 'note').write_text('x\n')
        self.run_('git', '-C', self.repo, 'add', '-A'); self.run_('git', '-C', self.repo, 'commit', '-qm', 'touch')
        self.conf.write_text('test: each_ws 30 test\n')
        (self.conf.parent / 'ws-scripts').write_text("# overrides\ntest pkgs/a: echo a-override-ran in $(basename $PWD)\ntest pkgs/c: -\n")
        logd = self.root / 'logs'; logd.mkdir()
        (logd / 'run.sh').write_text(self.run_(BIN / 'mchecks', 'script', self.repo, base, logd).stdout)
        p = self.run_('bash', logd / 'run.sh', ok=False)
        log = (logd / 'check-1.log').read_text()
        self.assertIn('a-override-ran in a', log)
        self.assertNotIn('a-default-ran', log)
        self.assertIn('b-ran', log)
        self.assertIn('pkgs/c: test skipped (ws-scripts)', log)
        self.assertNotIn('c-should-be-skipped', log)
        self.assertIn('✓ test', p.stdout, log)

    def test_script_is_self_contained_for_shipping(self):
        self.commit({'ok.sh': 'exit 0\n'}, push=True)
        self.conf.write_text('good: sh ok.sh\n')
        out = self.checks('script', self.repo, 'origin/main', self.root / 'logs').stdout
        self.assertNotIn(str(BIN), out)                                              # no tool of this machine
        self.assertNotIn(str(self.home), out)                                        # mremote would refuse it


if __name__ == '__main__':
    unittest.main()
