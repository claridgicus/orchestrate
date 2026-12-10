"""mrun (and its mheavy shim): where a heavy command runs. AWS first (mremote) for checks, cargo by any path and builds
(with their outputs pulled back); the Mac (mhost) when AWS can't take one; this machine only for the intentionally-local
set or MRUN_LOCAL_OK=1 (2026-12-06). Real git and real mrun; mremote, mhost, mmac-ready and the tools are faked."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'

REMOTE = '''#!/bin/bash
[ "$1" = -- ] && shift
echo "$*|${MREMOTE_PULL:-}|${MREMOTE_GPU:-0}" >> "$HOME/mremote.log"
echo "${MREMOTE_VARIANT-unset}|${MREMOTE_ARCH-unset}" >> "$HOME/mremote-env.log"
[ -n "${FAKE_USAGE:-}" ] && trap 'echo "mremote: usage peak-mem 5.1G/15.4G cpu-p95 63% variant ${MREMOTE_VARIANT:-light} arch ${MREMOTE_ARCH:-x86_64} type c7i.2xlarge" >&2' EXIT
case "${FAKE_REMOTE:-ok}" in
  75) echo "mremote: AWS unavailable: no capacity (test)" >&2; exit 75 ;;
  ran75) echo "mremote: running on i-1 (c7i.4xlarge): $*" >&2; exit 75 ;;
  ondemand) echo "mremote: launched on-demand i-2 for lane" >&2; echo "mremote: running on i-2 (c7i.4xlarge): $*" >&2; exit 0 ;;
  *) echo "mremote: running on i-1 (c7i.4xlarge): $*" >&2; echo remote-out; [[ " $* " == *" bun test"* ]] && echo "Ran 1 tests across 1 files. [1.00ms]" >&2; exit "${FAKE_REMOTE_RC:-0}" ;;
esac
'''
HOST = '''#!/bin/bash
[ "$1" = -- ] && shift
echo "$*|${MHOST_SYNC_BACK:-0}" >> "$HOME/mhost.log"
[ -z "${FAKE_HOST_NOSUMMARY:-}" ] && [[ " $* " == *" bun test"* ]] && echo "Ran 1 tests across 1 files. [1.00ms]" >&2
exit "${FAKE_HOST_RC:-0}"
'''
TOOL = ('#!/bin/bash\necho "$(basename "$0") $*" >> "$HOME/local.log"\n'
        '[ "$(basename "$0") $1" = "bun test" ] && { echo "bun test v1.3.0"; echo " 1 pass" >&2; echo "Ran 1 tests across 1 files. [1.00ms]" >&2; }\n'
        'exit "${FAKE_LOCAL_RC:-0}"\n')


class MrunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mrun-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.home = root / 'home'; self.home.mkdir()
        self.fake = root / 'bin'; self.fake.mkdir()
        self.env = {'HOME': str(self.home), 'TMPDIR': str(self.home), 'PATH': f'{self.fake}:{BIN}:/usr/bin:/bin',
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0',
                    'LANG': 'C.UTF-8'}
        for name, body in (('mremote', REMOTE), ('mhost', HOST), ('bun', TOOL), ('cargo', TOOL), ('npx', TOOL),
                           ('docker', TOOL), ('mmac-ready', HOST)):
            self.script(name, body)
        origin = root / 'origin.git'
        self.run_ok('git', 'init', '-q', '--bare', '-b', 'main', str(origin), cwd=root)
        self.repo = root / 'lane-x'
        self.run_ok('git', 'init', '-q', '-b', 'main', str(self.repo), cwd=root)
        (self.repo / 'package.json').write_text('{}\n')
        (self.repo / 'web').mkdir()
        (self.repo / 'web/package.json').write_text('{}\n')
        (self.repo / '.gitignore').write_text('dist/\n.svelte-kit/\n')
        for args in (('add', '-A'), ('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'init'),
                     ('remote', 'add', 'origin', str(origin)), ('push', '-q', 'origin', 'main'), ('fetch', '-q', 'origin')):
            self.run_ok('git', *args, cwd=self.repo)

    def script(self, name, body):
        p = self.fake / name; p.write_text(body); p.chmod(0o755)

    def run_ok(self, *args, cwd):
        subprocess.run(args, cwd=cwd, env=self.env, check=True, capture_output=True)

    def hosts(self):
        (self.home / '.config/orchestrate').mkdir(parents=True, exist_ok=True)
        (self.home / '.config/orchestrate/hosts').write_text('mac t@mac 8 4 30\n')

    def mrun(self, *cmd, tool='mrun', **env):
        return subprocess.run([str(BIN / tool), *cmd], cwd=self.repo, env={**self.env, **env}, text=True,
                              capture_output=True, timeout=60)

    def where(self, *cmd, **env):
        return self.mrun('--where', *cmd, **env).stdout.split('\t')

    def read(self, name):
        f = self.home / name
        return f.read_text() if f.exists() else ''

    def decisions(self):
        return [l.split('\t') for l in self.read('.cache/orchestrate/mheavy-decisions.log').splitlines()]

    # ── route_for, table-driven ──
    def test_route_for_decisions(self):
        cargo = str(self.home / '.cargo/bin/cargo')
        rustup = '/home/someone/.rustup/toolchains/stable-x86_64-unknown-linux-gnu/bin/cargo'
        table = [
            (('bun', 'run', 'build'), {}, 'aws', 'build; pulls back:'),
            (('vite', 'build'), {}, 'aws', 'build'),
            (('npx', 'ng', 'build'), {}, 'aws', 'build'),
            (('tsc', '-b'), {}, 'aws', 'build'),
            (('cargo', 'build', '--release'), {}, 'aws', 'cargo build; pulls back: nothing'),
            (('bun', 'test'), {}, 'aws', 'check'),
            (('timeout', '600', 'bun', 'run', 'typecheck'), {}, 'aws', 'check'),
            (('tsc', '--noEmit'), {}, 'aws', 'check'),
            ((cargo, 'clippy', '--workspace'), {}, 'aws', 'check'),
            ((rustup, 'test'), {}, 'aws', 'check'),
            (('cargo', '+stable', 'check'), {}, 'aws', 'check'),
            (('bun', 'install'), {}, 'local', 'local-only'),
            (('git', 'commit', '-m', 'x'), {}, 'local', 'local-only'),
            (('docker', 'build', '.'), {}, 'local', 'local-only'),
            (('./stack', 'up', '-d'), {}, 'local', 'local-only'),
            (('npx', 'playwright', 'test'), {}, 'local', 'local-only'),
            (('bun', 'run', 'db:migrate'), {}, 'local', 'local-only'),
            (('bun', 'test'), {'DATABASE_URL': 'postgres://u@localhost:5432/x'}, 'local', 'local-service'),
            (('biome', 'check', '--write'), {}, 'local', 'writes-files'),
            (('bun', 'test'), {'MREMOTE': '0'}, 'local', 'mremote-off'),
            (('bun', 'scripts/capture.ts'), {'MREMOTE_GPU': '1'}, 'aws-gpu', 'gpu'),
            (('bun', 'run', 'build'), {'MHEAVY_LANDING': '1'}, 'local', 'landing'),
            (('bun', 'run', 'lint'), {'MHEAVY_READY_CHECK': '1'}, 'refused', 'MHEAVY_READY_CHECK'),
            (('bun', 'run', 'typecheck'), {'MHEAVY_READY_CHECK': '1'}, 'aws', 'ready check'),
        ]
        for cmd, env, route, why in table:
            with self.subTest(cmd=cmd, env=env):
                out = self.where(*cmd, **env)
                self.assertEqual(out[0], route, out)
                self.assertIn(why, out[2])
        self.assertEqual(self.where('--gpu', 'bun', 'scripts/shots.ts')[0], 'aws-gpu')
        self.assertEqual(self.read('mremote.log'), '', '--where runs nothing')
        self.assertEqual(self.read('local.log'), '')

    def test_where_names_the_fallback(self):
        self.assertIn('if AWS is out: fail', self.where('bun', 'test')[-1])
        self.assertIn('if AWS is out: local', self.where('bun', 'test', MRUN_LOCAL_OK='1')[-1])
        self.hosts()
        self.assertIn('if AWS is out: mac', self.where('bun', 'run', 'build')[-1])

    # ── execution ──
    def test_build_goes_to_aws_and_pulls_its_ignored_output_dirs(self):
        p = self.mrun('bun', 'run', 'build')
        self.assertEqual(p.returncode, 0, p.stderr)
        cmd, pull, gpu = self.read('mremote.log').strip().split('|')
        self.assertEqual(cmd, 'bun run build')
        self.assertEqual(set(pull.split()), {'dist', '.svelte-kit', 'web/dist', 'web/.svelte-kit'})
        self.assertEqual(self.read('local.log'), '')
        self.assertEqual(self.decisions()[-1][2], 'aws')

    def test_explicit_pull_for_a_cargo_build(self):
        self.mrun('cargo', 'build', '--release', MRUN_PULL='target/release/app')
        self.assertTrue(self.read('mremote.log').startswith('cargo build --release|target/release/app|'))
        self.mrun('cargo', 'build', MHEAVY_PULL='target/debug/app')
        self.assertIn('cargo build|target/debug/app|', self.read('mremote.log'))

    def test_cargo_by_full_path_goes_to_aws(self):
        cargo = str(self.home / '.cargo/bin/cargo')
        p = self.mrun(cargo, 'clippy', '--workspace', '--', '-D', 'warnings')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'{cargo} clippy --workspace', self.read('mremote.log'))
        self.assertEqual(self.read('local.log'), '')

    def test_aws_75_tries_the_mac_then_fails_without_running_here(self):
        self.hosts()
        p = self.mrun('bun', 'run', 'build', FAKE_REMOTE='75', FAKE_HOST_RC='75')
        self.assertEqual(p.returncode, 75, p.stderr)
        self.assertIn('bun run build|1', self.read('mhost.log'))
        self.assertIn('mrun: AWS unavailable (no capacity (test))', p.stderr)
        self.assertIn('and no fallback; set MRUN_LOCAL_OK=1 to run here', p.stderr)
        self.assertEqual(self.read('local.log'), '', 'ran on this machine')
        self.assertEqual(self.decisions()[-1][2], 'none')

    def test_aws_75_then_the_mac_runs_it(self):
        self.hosts()
        p = self.mrun('bun', 'test', FAKE_REMOTE='75', FAKE_HOST_RC='3')
        self.assertEqual(p.returncode, 3)
        self.assertEqual(self.read('local.log'), '')
        self.assertEqual(self.decisions()[-1][2], 'mac')
        self.assertIn('aws-75: no capacity (test)', self.decisions()[-1][5])

    def test_aws_75_with_no_mac_fails(self):
        p = self.mrun('bun', 'test', FAKE_REMOTE='75')
        self.assertEqual(p.returncode, 75)
        self.assertEqual(self.read('local.log'), '')
        self.assertEqual(self.read('mhost.log'), '')

    def test_local_ok_runs_here_after_aws_75(self):
        for name in ('MRUN_LOCAL_OK', 'MHEAVY_LOCAL_OK'):
            with self.subTest(name=name):
                p = self.mrun('bun', 'test', FAKE_REMOTE='75', **{name: '1'})
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn('bun test', self.read('local.log'))
                self.assertEqual(self.decisions()[-1][2], 'local-forced')
                (self.home / 'local.log').unlink()

    def test_a_job_that_ran_on_aws_and_exited_75_is_not_rerun(self):
        p = self.mrun('bun', 'test', FAKE_REMOTE='ran75', MRUN_LOCAL_OK='1')
        self.assertEqual(p.returncode, 75)
        self.assertEqual(self.read('local.log'), '')
        self.assertEqual(self.decisions()[-1][2], 'aws')

    def test_on_demand_is_logged(self):
        self.mrun('bun', 'test', FAKE_REMOTE='ondemand')
        self.assertEqual(self.decisions()[-1][2], 'aws-ondemand')

    def test_install_stays_local_pinned(self):
        p = self.mrun('bun', 'install')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.read('mremote.log'), '')
        self.assertIn('bun install', self.read('local.log'))
        self.assertEqual(self.decisions()[-1][2], 'local')

    def test_decision_log_line(self):
        self.mrun('bun', 'run', 'typecheck', FAKE_REMOTE_RC='2')
        when, lane, where, secs, rc, why, cmd, *rest = self.decisions()[-1]
        self.assertEqual(rest, ['light', 'x86_64', '-', '-', '-'], 'no usage line: what mrun asked for, then "-"')
        self.assertRegex(when, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d')
        self.assertEqual(lane, 'lane-x/lane-x')
        self.assertEqual((where, rc, why, cmd), ('aws', 'rc=2', 'check', 'bun run typecheck'))
        self.assertRegex(secs, r'^\d+s$')
        long = 'x' * 300
        self.mrun('bun', 'install', long)
        self.assertEqual(len(self.decisions()[-1][6]), 120)
        self.assertEqual(self.decisions()[-1][7:], ['-'] * 5, 'a local run has no variant')

    def test_decision_log_rotates_at_5mb(self):
        log = self.home / '.cache/orchestrate/mheavy-decisions.log'
        log.parent.mkdir(parents=True)
        log.write_text('x' * (5 * 1024 * 1024 + 10))
        self.mrun('bun', 'install')
        self.assertTrue((log.parent / 'mheavy-decisions.log.1').exists())
        self.assertEqual(len(log.read_text().splitlines()), 1)

    def test_mheavy_is_a_shim_for_mrun(self):
        p = self.mrun('bun', 'run', 'build', tool='mheavy')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('bun run build|', self.read('mremote.log'))
        p = self.mrun('--where', 'bun', 'install', tool='mheavy')
        self.assertTrue(p.stdout.startswith('local\t'))
        p = self.mrun('bun', 'test', tool='mheavy', FAKE_REMOTE='75', MHEAVY_LOCAL_OK='1')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('bun test', self.read('local.log'))

    def test_ready_check_after_aws_75_fails_without_a_mac(self):
        p = self.mrun('bun', 'run', 'typecheck', MHEAVY_READY_CHECK='1', MMAC_READY='0', FAKE_REMOTE='75')
        self.assertEqual(p.returncode, 75, p.stderr)
        self.assertEqual(self.read('local.log'), '')
        p = self.mrun('bun', 'run', 'typecheck', MHEAVY_READY_CHECK='1', FAKE_REMOTE='75', FAKE_HOST_RC='0')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('bun run typecheck', self.read('mhost.log'), 'mmac-ready ran it')
        self.assertEqual(self.read('local.log'), '')

    def test_mremote_0_means_this_machine_not_the_mac(self):
        # search-app 2026-12-07: MREMOTE=0 went to the Mac; it needed MHOST=0 too.
        self.hosts()
        self.assertEqual(self.where('bun', 'test', MREMOTE='0')[0], 'local')
        self.assertEqual(self.where('bun', 'test', MREMOTE='0', MHOST='1')[0], 'mac', 'MHOST=1 still asks for the Mac')
        p = self.mrun('bun', 'test', MREMOTE='0')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.read('mhost.log'), '')
        self.assertIn('bun test', self.read('local.log'))

    def test_a_local_run_keeps_its_stderr(self):
        # search-app 2026-12-07: a bare `exec … 2>/dev/null` in run_here silenced the step's stderr (bun's results).
        p = self.mrun('bun', 'test', MREMOTE='0')
        self.assertIn('1 pass', p.stdout + p.stderr)
        self.assertIn('Ran 1 tests across 1 files', p.stdout + p.stderr)

    def test_bun_test_without_its_summary_is_not_a_pass(self):
        # search-app 2026-12-07: on the Mac bun test exited 0 in 0 s printing only its header.
        self.hosts()
        p = self.mrun('bun', 'test', MREMOTE='0', MHOST='1', FAKE_HOST_NOSUMMARY='1')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('without its summary', p.stderr)
        p = self.mrun('bun', 'test', MREMOTE='0', MHOST='1')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_commits_and_installs_take_a_quick_slot_not_a_block(self):
        # acme-integration 2026-12-10: a commit waited ~2 h behind long jobs in the two 8-core blocks.
        import fcntl
        d = self.home / '.cache/atlas-heavy'; d.mkdir(parents=True, exist_ok=True)
        held = []
        for name in ('slot0', 'slot1', 'landing'):
            f = open(d / name, 'w'); fcntl.flock(f, fcntl.LOCK_EX); held.append(f)
        self.addCleanup(lambda: [f.close() for f in held])
        for cmd in (('git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--allow-empty', '-qm', 'chore: x'),
                    ('bun', 'install', '--frozen-lockfile')):
            with self.subTest(cmd=cmd):
                p = self.mrun(*cmd, MREMOTE='0')
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('bun install', self.read('local.log'))
        log = (self.home / '.cache/orchestrate/mheavy-decisions.log').read_text()
        self.assertEqual(log.count('quick slot'), 2, log)

    def test_a_stale_mac_gate_flag_is_ignored(self):
        self.hosts()
        flag = self.home / '.cache/atlas-heavy/mac-gate.running'
        flag.parent.mkdir(parents=True)
        flag.write_text('')
        self.mrun('svelte-kit', 'sync', MHOST='1', MREMOTE='0')
        self.assertEqual(self.read('mhost.log'), '', 'a fresh flag keeps lanes off the Mac')
        self.assertEqual(self.where('bun', 'test', MREMOTE='0', MHOST='1')[0], 'local')
        old = time.time() - 3600 - 700
        os.utime(flag, (old, old))
        self.assertEqual(self.where('bun', 'test', MREMOTE='0', MHOST='1')[0], 'mac')
        mtrain = subprocess.run(['pgrep', '-f', '(^|/)mtrain( |$)'], capture_output=True).returncode == 0
        if not mtrain:
            self.assertFalse(flag.exists(), 'a stale flag with no mtrain running is removed')

    # ── variants (2026-12-09, the mremote variants plan) ──
    def ready_script(self, body):
        f = self.home / 'ld' / 'mready-checks.sh'
        f.parent.mkdir(exist_ok=True)
        f.write_text('#!/bin/bash\n' + body + '\n'); f.chmod(0o755)
        return str(f)

    def arch_default(self, arch):
        (self.home / '.config/orchestrate').mkdir(parents=True, exist_ok=True)
        (self.home / '.config/orchestrate/remote-arch-default').write_text(arch + '\n')

    def test_route_for_variants(self):
        cargo = str(self.home / '.cargo/bin/cargo')
        with_cargo = self.ready_script('check rust ./cargo.sh clippy --workspace')
        self.arch_default('arm64')
        table = [
            (('bun', 'test'), {}, 'aws', 'light/arm64'),
            (('tsc', '--noEmit'), {}, 'aws', 'light/arm64'),
            ((cargo, 'clippy', '--workspace'), {}, 'aws', 'heavy/arm64'),
            (('env', 'RUST_LOG=info', 'timeout', '900', 'cargo', 'test'), {}, 'aws', 'heavy/arm64'),
            (('taskset', '-c', '8-15', 'docker', 'compose', 'up'), {}, 'local', '-'),
            (('./gradlew', 'assembleDebug'), {}, 'local', '-'),
            (('./gradlew', 'assembleDebug'), {'MRUN_GRADLE_REMOTE': '1'}, 'aws', 'heavy/x86_64'),
            (('bun', 'run', 'build'), {}, 'aws', 'heavy/arm64'),
            (('bun', 'scripts/coverage-gate.ts'), {}, 'aws', 'heavy/arm64'),
            (('bun', 'test', '--coverage'), {}, 'aws', 'heavy/arm64'),
            (('bun', 'run', 'test', '--shard=1/4'), {}, 'aws', 'heavy/arm64'),
            (('timeout', '1800', with_cargo), {}, 'aws', 'heavy/arm64'),
            (('docker', 'compose', 'up', '-d'), {}, 'local', '-'),
            (('./stack', 'up', '-d'), {}, 'local', '-'),
            (('--docker', 'docker', 'compose', 'up', '-d'), {}, 'aws', 'docker/x86_64'),
            (('--docker', './stack up -d && bun test'), {}, 'aws', 'docker/x86_64'),
            (('--heavy', 'bun', 'test'), {}, 'aws', 'heavy/arm64'),
            (('bun', 'test'), {'MRUN_VARIANT': 'heavy'}, 'aws', 'heavy/arm64'),
            (('cargo', 'test'), {'MRUN_VARIANT': 'light'}, 'aws', 'light/arm64'),
            (('bun', 'install'), {}, 'local', '-'),
            (('bun', 'scripts/capture.ts'), {'MREMOTE_GPU': '1'}, 'aws-gpu', 'gpu'),
            (('cargo', 'test'), {'MREMOTE_VARIANTS': '0'}, 'aws', '-'),
            (('./gradlew', 'assembleDebug'), {'MREMOTE_VARIANTS': '0'}, 'local', '-'),
            (('--docker', 'docker', 'compose', 'up'), {'MREMOTE_VARIANTS': '0'}, 'local', '-'),
        ]
        for cmd, env, route, va in table:
            with self.subTest(cmd=cmd, env=env):
                out = self.where(*cmd, **env)
                self.assertEqual((out[0], out[1]), (route, va), out)
        no_cargo = self.ready_script('check types bun run typecheck')
        self.assertEqual(self.where('timeout', '1800', no_cargo)[1], 'light/arm64')
        self.assertEqual(self.where(no_cargo, MHEAVY_READY_CHECK='1')[1], 'light/arm64')
        self.assertIn('mrun --docker', self.where('docker', 'compose', 'up')[2], 'the local reason names the opt-in')
        self.assertEqual(self.read('mremote.log'), '', '--where runs nothing')

    def test_arch_is_x86_by_default_and_per_repo_overrides(self):
        self.assertEqual(self.where('bun', 'test')[1], 'light/x86_64')
        conf = self.home / '.config/orchestrate/lane-x'
        conf.mkdir(parents=True)
        (conf / 'remote-arch').write_text('arm64\n')
        self.assertEqual(self.where('bun', 'test')[1], 'light/arm64')
        self.assertEqual(self.where('./gradlew', 'assembleDebug', MRUN_GRADLE_REMOTE='1')[1], 'heavy/x86_64', 'Android stays x86')
        self.assertEqual(self.where('--docker', 'docker', 'compose', 'up')[1], 'docker/x86_64')
        self.arch_default('arm64')
        (conf / 'remote-arch').write_text('x86_64\n')
        self.assertEqual(self.where('bun', 'test')[1], 'light/x86_64', 'the repo pin beats the global default')

    def test_variant_and_arch_reach_mremote(self):
        self.mrun('cargo', 'clippy')
        self.mrun('bun', 'test')
        self.assertEqual(self.read('mremote-env.log').splitlines(), ['heavy|x86_64', 'light|x86_64'])

    def test_variants_0_sets_no_variant_env(self):
        p = self.mrun('cargo', 'clippy', MREMOTE_VARIANTS='0')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.read('mremote-env.log').splitlines(), ['unset|unset'])
        self.assertEqual(self.decisions()[-1][7:], ['-'] * 5)

    def test_gpu_keeps_mremote_gpu_and_no_variant(self):
        self.mrun('--gpu', 'bun', 'scripts/shots.ts')
        self.assertTrue(self.read('mremote.log').strip().endswith('|1'))
        self.assertEqual(self.read('mremote-env.log').splitlines(), ['unset|unset'])

    def test_docker_runs_its_string_through_bash_on_aws(self):
        p = self.mrun('--docker', './stack up -d && bun test')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.read('mremote.log').startswith('bash -c ./stack up -d && bun test|'), self.read('mremote.log'))
        self.assertEqual(self.read('mremote-env.log').splitlines(), ['docker|x86_64'])
        self.assertEqual(self.read('local.log'), '')
        self.assertEqual(self.decisions()[-1][7:9], ['docker', 'x86_64'])

    def test_usage_line_lands_in_the_decision_log(self):
        p = self.mrun('cargo', 'build', FAKE_USAGE='1')
        self.assertEqual(p.returncode, 0, p.stderr)
        row = self.decisions()[-1]
        self.assertEqual(len(row), 12, row)
        self.assertEqual(row[2], 'aws')
        self.assertEqual(row[7:], ['heavy', 'x86_64', 'c7i.2xlarge', '5.1G/15.4G', '63%'])

    def test_aws_75_logs_no_variant(self):
        self.mrun('bun', 'test', FAKE_REMOTE='75', MRUN_LOCAL_OK='1')
        self.assertEqual(self.decisions()[-1][2], 'local-forced')
        self.assertEqual(self.decisions()[-1][7:], ['-'] * 5)


if __name__ == '__main__':
    unittest.main()
