"""Real Git regression tests; only pane/compute tools are faked, all remotes are local."""
import fcntl
import json
import base64
import os
import re
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / 'bin'


class HygieneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='orchestrate-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.remote = self.root / 'origin.git'
        self.fake = self.root / 'bin'
        self.fake.mkdir()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home), 'GIT_CONFIG_NOSYSTEM': '1',
                    'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0',
                    'PATH': f'{self.fake}:{BIN}:/usr/bin:/bin',
                    'ORCHESTRATE_OWNER': 't0', 'MTRAIN_GATE_LOCAL': '1',
                    'MTRAIN_NO_REVIEW': '0'}
        # The deployed-commit resolution reads these; the developer's own must not leak into a test.
        for name in ('GH_TOKEN', 'GITHUB_TOKEN', 'GITHUB_REPOSITORY', 'ATLAS_DEPLOYED_SHA', 'MREMOTE_FLEET',
                     'MREMOTE_REV', 'MREMOTE_HISTORY'):
            self.env.pop(name, None)
        # `mpane state` answers MOCK_STATE (default unknown: nothing proves an exited doer); every other verb the agents.
        self.script('mpane', '#!/bin/sh\nif [ "$1" = state ]; then echo "${MOCK_STATE:-unknown}"; exit 0; fi\n'
                             'printf "%s\\n" "$MOCK_AGENTS"\n')
        self.script('hc', '#!/bin/sh\necho called >> "$HOME/closed"\n')
        self.script('herdr-app', '#!/bin/sh\necho called >> "$HOME/closed"\n')
        self.script('taskset', '#!/bin/sh\nshift 2\nexec "$@"\n')
        self.script('mheavy', '#!/bin/sh\nif [ "$FAIL_GATE" = 1 ] && [ "$*" = "bun run gate:merge" ]; then exit 1; fi\nexit 0\n')
        self.script('mreview', '''#!/bin/sh
mkdir -p "$HOME/.cache/orchestrate"
branch=$(git -C "$1" branch --show-current)
sha=$(git -C "$1" rev-parse HEAD)
printf 'VERDICT: CLEAN\nREVIEWED-SHA %s\nREVIEW-DONE now\n' "$sha" > "$HOME/.cache/orchestrate/review-$branch.md"
''')
        self.call('git', 'init', '--bare', str(self.remote))
        self.call('git', 'init', '-b', 'main', str(self.repo))
        self.git('config', 'user.email', 'test@example.com')
        self.git('config', 'user.name', 'Test')
        (self.repo / 'infra/alchemy').mkdir(parents=True)
        (self.repo / 'infra/alchemy/package.json').write_text('{}')
        (self.repo / 'scripts').mkdir(exist_ok=True)
        (self.repo / 'scripts/lint-any.ts').write_text('// atlas: mtrain\'s atlas path (not the app gate)\n')
        self.env['MISATLAS'] = '1'   # atlas by identity (misatlas); the fixture repo isn't named atlas
        (self.repo / 'base').write_text('base\n')
        self.git('add', '.')
        self.git('commit', '-m', 'base')
        self.git('remote', 'add', 'origin', str(self.remote))
        self.git('push', '-u', 'origin', 'main')
        self.git('remote', 'set-head', 'origin', 'main')
        self.base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.env['MOCK_AGENTS'] = f't0\tworking\t{self.repo}'

    def script(self, name, text):
        f = self.fake / name
        f.write_text(text)
        f.chmod(0o755)

    def call(self, *cmd, ok=True, **kwargs):
        p = subprocess.run([str(c) for c in cmd], env=self.env, capture_output=True,
                           text=True, timeout=30, **kwargs)
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        else:
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def git(self, *args, path=None, **kwargs):
        return self.call('git', '-C', path or self.repo, *args, **kwargs)

    def hygiene(self, action, path=None, *args, **kwargs):
        return self.call(BIN / 'mhygiene', action, path or self.repo, *args, **kwargs)

    def lane(self, name='feature'):
        wt = self.root / name
        self.git('worktree', 'add', '-b', name, str(wt), 'origin/main')
        (wt / name).write_text('change\n')
        self.git('add', name, path=wt)
        self.git('commit', '-m', name, path=wt)
        self.env['MOCK_AGENTS'] += f'\nt1\tidle\t{wt}'
        return wt

    def advance(self):
        wt = self.lane('upstream-change')
        self.git('push', 'origin', 'HEAD:main', path=wt)
        return self.git('rev-parse', 'HEAD', path=wt).stdout.strip()

    def landed(self):
        wt = self.lane()
        source = self.git('rev-parse', 'HEAD', path=wt).stdout.strip()
        train = self.root / 'train'
        self.git('worktree', 'add', '-b', 'train', str(train), 'origin/main')
        self.git('commit', '--allow-empty', '-m', 'intervening', path=train)
        self.git('cherry-pick', source, path=train)
        landed = self.git('rev-parse', 'HEAD', path=train).stdout.strip()
        self.assertNotEqual(source, landed)
        self.git('push', 'origin', 'HEAD:main', path=train)
        self.hygiene('record', wt, '--source', source, '--landed', landed)
        return wt, source, landed

    def test_sync_fast_forwards_and_is_repeatable(self):
        target = self.advance()
        self.hygiene('sync')
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), target)
        self.hygiene('sync')

    def test_sync_preserves_tracked_and_untracked_changes(self):
        self.advance()
        for filename in ('base', 'untracked'):
            with self.subTest(filename=filename):
                f = self.repo / filename
                old = f.read_text() if f.exists() else None
                f.write_text('precious\n')
                self.hygiene('sync', ok=False)
                self.assertEqual(f.read_text(), 'precious\n')
                self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), self.base)
                f.write_text(old) if old is not None else f.unlink()

    def test_sync_refuses_diverged_parent(self):
        self.advance()
        self.git('commit', '--allow-empty', '-m', 'local')
        head = self.git('rev-parse', 'HEAD').stdout
        self.hygiene('sync', ok=False)
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout, head)

    def test_sync_requires_expected_branch_and_upstream(self):
        self.advance()
        self.git('checkout', '-b', 'wrong')
        self.hygiene('sync', ok=False)
        self.git('checkout', 'main')
        self.git('branch', '--unset-upstream')
        self.hygiene('sync', ok=False)

    def test_explicit_parent_branch(self):
        self.git('checkout', '-b', 'staging')
        self.git('push', '-u', 'origin', 'staging')
        self.git('config', 'orchestrate.parentBranch', 'staging')
        self.hygiene('sync')

    def test_sync_requires_observed_owner_and_exclusive_parent(self):
        self.advance()
        # unknown owner, owner not in the parent, another session busy in it (working or blocked): refused
        for rows in ('', f't2\tworking\t{self.repo}',
                     f't0\tworking\t{self.repo}\nt2\tworking\t{self.repo}',
                     f't0\tworking\t{self.repo}\nt2\tblocked\t{self.repo / "sub"}'):
            with self.subTest(rows=rows):
                self.env['MOCK_AGENTS'] = rows
                self.hygiene('sync', ok=False)
                self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), self.base)

    def test_sync_ignores_an_idle_session_in_the_parent_and_finds_a_registered_owner(self):
        target = self.advance()
        # 2026-12-03: an idle or finished session in a clean parent loses nothing to a fast-forward, and an
        # orchestrator that registered itself needs no ORCHESTRATE_OWNER.
        self.env['ORCHESTRATE_OWNER'] = ''
        reg = self.home / '.cache/orchestrate/orch' / self.repo.name
        reg.mkdir(parents=True)
        (reg / 'terminal').write_text('t0\n')
        self.env['MOCK_AGENTS'] = f't0\tworking\t{self.repo / "sub"}\nt2\tidle\t{self.repo}\nt3\tdone\t{self.repo}'
        self.hygiene('sync')
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), target)

    def test_sync_refuses_unfinished_operation(self):
        self.advance()
        (self.repo / '.git/CHERRY_PICK_HEAD').write_text(self.base)
        self.hygiene('sync', ok=False)

    def test_sync_fetch_failure(self):
        self.git('remote', 'set-url', 'origin', str(self.root / 'missing'))
        self.hygiene('sync', ok=False)

    def test_repository_lock(self):
        directory = self.repo / '.git/orchestrate'
        directory.mkdir()
        with (directory / 'hygiene.lock').open('w') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.hygiene('sync', ok=False)

    def test_cherry_pick_receipt_allows_cleanup_without_advancing_parent(self):
        wt, source, landed = self.landed()
        self.hygiene('remove', wt, '--terminal', 't1')
        self.assertFalse(wt.exists())
        self.git('show-ref', '--verify', 'refs/heads/feature', ok=False)
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), self.base)

    def test_cleanup_preserves_new_commit(self):
        wt, _, _ = self.landed()
        self.git('commit', '--allow-empty', '-m', 'new work', path=wt)
        self.hygiene('remove', wt, '--terminal', 't1', ok=False)
        self.assertTrue(wt.exists())

    def test_cleanup_preserves_untracked_files(self):
        wt, _, _ = self.landed()
        (wt / 'unsaved').write_text('precious')
        self.hygiene('remove', wt, '--terminal', 't1', ok=False)
        self.assertEqual((wt / 'unsaved').read_text(), 'precious')

    def test_cleanup_refuses_active_or_unknown_worker(self):
        wt, _, _ = self.landed()
        for rows in ('', f't1\tworking\t{wt}'):
            self.env['MOCK_AGENTS'] = rows
            self.hygiene('remove', wt, '--terminal', 't1', ok=False)
            self.assertTrue(wt.exists())

    def test_cleanup_requires_receipt_and_remote_ancestry(self):
        wt = self.lane()
        self.hygiene('verify', wt, ok=False)
        source = self.git('rev-parse', 'HEAD', path=wt).stdout.strip()
        self.hygiene('record', wt, '--source', source, '--landed', source, ok=False)
        self.git('push', 'origin', 'HEAD:main', path=wt)
        self.hygiene('record', wt, '--source', source, '--landed', source)
        self.git('push', '--force', 'origin', f'{self.base}:main')
        self.hygiene('remove', wt, '--terminal', 't1', ok=False)
        self.assertTrue(wt.exists())

    def test_mdone_closes_only_after_successful_removal(self):
        wt, _, _ = self.landed()
        records = self.home / '.cache/orchestrate/lanes'
        records.mkdir(parents=True)
        (records / 'feature').write_text(f't1 tab1 {wt} task\n')
        (wt / 'unsaved').write_text('precious')
        self.call(BIN / 'mdone', 'feature', ok=False)
        self.assertFalse((self.home / 'closed').exists())
        self.assertTrue((records / 'feature').exists())
        (wt / 'unsaved').unlink()
        self.call(BIN / 'mdone', 'feature')
        self.assertFalse(wt.exists())
        self.assertTrue((self.home / 'closed').exists())
        self.assertFalse((records / 'feature').exists())
        self.call(BIN / 'mdone', 'feature')

    def mdone_lane(self):
        wt, _, _ = self.landed()
        records = self.home / '.cache/orchestrate/lanes'
        records.mkdir(parents=True)
        (records / 'feature').write_text(f't1 tab1 {wt} task\n')
        return wt, records / 'feature'

    def test_mdone_removes_landed_lane_whose_doer_exited_to_a_shell(self):
        # mail-app 2026-12-07: the doer's Claude had exited (pane back at a shell prompt), so `mpane agents` no longer
        # listed it and mdone refused for good. A shell can't be mid-work.
        wt, record = self.mdone_lane()
        self.env['MOCK_AGENTS'] = f't0\tworking\t{self.repo}'
        self.env['MOCK_STATE'] = 'shell'
        self.call(BIN / 'mdone', 'feature')
        self.assertFalse(wt.exists())
        self.assertFalse(record.exists())
        self.assertTrue((self.home / 'closed').exists())

    def test_mdone_removes_landed_lane_whose_doer_pane_is_gone(self):
        wt, record = self.mdone_lane()
        self.env['MOCK_AGENTS'] = f't0\tworking\t{self.repo}'
        self.env['MOCK_STATE'] = 'gone'
        self.call(BIN / 'mdone', 'feature')
        self.assertFalse(wt.exists())
        self.assertFalse(record.exists())

    def test_mdone_still_refuses_working_blocked_or_unproven_doer(self):
        wt, record = self.mdone_lane()
        cases = [(f't0\tworking\t{self.repo}\nt1\tworking\t{wt}', 'shell'),
                 (f't0\tworking\t{self.repo}\nt1\tblocked\t{wt}', 'gone'),
                 (f't0\tworking\t{self.repo}', 'agent'),
                 (f't0\tworking\t{self.repo}', 'unknown'),
                 # exited doer, but another session works inside the lane
                 (f't0\tworking\t{self.repo}\nt2\tworking\t{wt}', 'shell')]
        for rows, state in cases:
            self.env['MOCK_AGENTS'] = rows
            self.env['MOCK_STATE'] = state
            self.call(BIN / 'mdone', 'feature', ok=False)
            self.assertTrue(wt.exists())
            self.assertTrue(record.exists())
        self.assertFalse((self.home / 'closed').exists())

    def test_mdone_exited_doer_still_needs_a_clean_tree(self):
        wt, record = self.mdone_lane()
        self.env['MOCK_STATE'] = 'shell'
        self.env['MOCK_AGENTS'] = f't0\tworking\t{self.repo}'
        (wt / 'unsaved').write_text('precious')
        self.call(BIN / 'mdone', 'feature', ok=False)
        self.assertEqual((wt / 'unsaved').read_text(), 'precious')
        self.assertTrue(record.exists())

    def test_train_lands_records_syncs_and_removes_only_its_scratch(self):
        wt = self.lane()
        old_train = self.root / 'repo-train'
        self.git('worktree', 'add', '-b', 'old-train', str(old_train))
        (old_train / 'precious').write_text('keep')
        self.call(BIN / 'mtrain', wt)
        self.hygiene('verify', wt)
        self.assertEqual((old_train / 'precious').read_text(), 'keep')
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout,
                         self.git('rev-parse', 'origin/main').stdout)
        self.assertEqual(list(self.root.glob('repo-train-*')), [])

    def test_failed_train_retains_recovery_worktree_and_pushes_nothing(self):
        wt = self.lane()
        self.env['FAIL_GATE'] = '1'
        self.call(BIN / 'mtrain', wt, ok=False)
        self.assertEqual(self.git('rev-parse', 'origin/main').stdout.strip(), self.base)
        self.assertEqual(len(list(self.root.glob('repo-train-*'))), 1)
        self.hygiene('verify', wt, ok=False)

    def test_train_does_not_land_untracked_lane(self):
        wt = self.lane()
        (wt / 'unsaved').write_text('precious')
        self.call(BIN / 'mtrain', wt, ok=False)
        self.assertEqual(self.git('rev-parse', 'origin/main').stdout.strip(), self.base)

    def test_remote_bare_clone_cleanup_validates_transported_receipt(self):
        wt, source, _ = self.landed()
        data = self.hygiene('receipt', wt).stdout
        mirror = self.root / 'mirror.git'
        remote_wt = self.root / 'remote-feature'
        self.call('git', 'clone', '--bare', str(self.remote), str(mirror))
        self.call('git', f'--git-dir={mirror}', 'fetch', str(self.repo), 'feature:feature')
        self.call('git', f'--git-dir={mirror}', 'worktree', 'add', str(remote_wt), 'feature')
        (remote_wt / 'unsaved').write_text('keep')
        self.hygiene('remove', remote_wt, '--receipt-stdin', input=data, ok=False)
        self.assertTrue(remote_wt.exists())
        (remote_wt / 'unsaved').unlink()
        self.hygiene('remove', remote_wt, '--receipt-stdin', input=data)
        self.assertFalse(remote_wt.exists())

    def test_mland_conflict_aborts_and_preserves_source(self):
        wt = self.lane()
        (wt / 'base').write_text('lane side\n')
        self.git('commit', '-am', 'lane base edit', path=wt)
        source = self.git('rev-parse', 'HEAD', path=wt).stdout
        upstream = self.lane('upstream')
        (upstream / 'base').write_text('upstream side\n')
        self.git('commit', '-am', 'upstream base edit', path=upstream)
        self.git('push', 'origin', 'HEAD:main', path=upstream)
        self.call(BIN / 'mland', wt, ok=False)
        self.hygiene('clean', wt)
        self.assertEqual(self.git('rev-parse', 'HEAD', path=wt).stdout, source)

    def test_mland_lands_records_and_syncs(self):
        wt = self.lane()
        self.call(BIN / 'mland', wt)
        self.hygiene('verify', wt)
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout,
                         self.git('rev-parse', 'origin/main').stdout)

    def test_train_rejects_head_changed_after_review(self):
        wt = self.lane()
        self.script('mreview', '''#!/bin/sh
mkdir -p "$HOME/.cache/orchestrate"
sha=$(git -C "$1" rev-parse HEAD)
printf 'VERDICT: CLEAN\nREVIEWED-SHA %s\nREVIEW-DONE now\n' "$sha" > "$HOME/.cache/orchestrate/review-feature.md"
git -C "$1" commit --allow-empty -m 'changed during review' >/dev/null
''')
        self.call(BIN / 'mtrain', wt, ok=False)
        self.assertEqual(self.git('rev-parse', 'origin/main').stdout.strip(), self.base)

    def test_cleanup_refuses_second_writer_in_lane(self):
        wt, _, _ = self.landed()
        self.env['MOCK_AGENTS'] += f'\nt2\tworking\t{wt}'
        self.hygiene('remove', wt, '--terminal', 't1', ok=False)
        self.assertTrue(wt.exists())

    def test_review_stopping_rule_and_invalidated_review(self):
        wt = self.lane()
        sha = self.git('rev-parse', 'HEAD', path=wt).stdout.strip()
        cache = self.home / '.cache/orchestrate'
        cache.mkdir(parents=True)
        review = cache / 'review-feature.md'
        for severity, allowed in [('P2', True), ('P1', False), ('P0', False)]:
            review.write_text(f'codex\n[{severity}] Finding\nVERDICT: FINDINGS\nREVIEWED-SHA {sha}\n')
            self.hygiene('reviewed', wt, ok=allowed)
        self.assertTrue(list((cache / 'followups').glob('feature-*.md')))
        review.write_text(f'VERDICT: CLEAN\nREVIEWED-SHA {sha}\nVERDICT: ERROR\n')
        self.hygiene('reviewed', wt, ok=False)

    def test_train_refuses_foreign_repository(self):
        wt = self.lane()
        other = self.root / 'other'
        self.call('git', 'clone', '-b', 'main', str(self.remote), str(other))
        self.call(BIN / 'mtrain', wt, other, ok=False)
        self.assertEqual(list(self.root.glob('repo-train-*')), [])


    # The merge gate's N-1 step (2026-12-01): mtrain hands the gate the deployed commit, or stops the train.
    FAKE_READER = """export const githubApi = (repo: string, token: string) => ({ repo, token });
export const deployRuns = (api: unknown) => api;
export const githubJobLog = (repo: string, token: string) => ({ repo, token });
export const liveReleasesBefore = async (_api: unknown, _runs: unknown, _own: unknown, _log: unknown) => [process.env["FAKE_DEPLOYED"]!];
"""

    def n1_lane(self, reader):
        wt = self.root / 'n1'
        self.git('worktree', 'add', '-b', 'n1', str(wt), 'origin/main')
        (wt / 'scripts').mkdir(exist_ok=True)
        (wt / 'scripts/migration-n1.ts').write_text('// the N-1 step\n')
        if reader is not None:
            (wt / 'infra/alchemy/src').mkdir(parents=True)
            (wt / 'infra/alchemy/src/deploy-target.ts').write_text(reader)
        self.git('add', '.', path=wt)
        self.git('commit', '-m', 'n1', path=wt)
        return wt

    def gate_recording_env(self):
        self.env['MTRAIN_GATE_CMD'] = str(self.fake / 'gate')
        self.script('gate', '#!/bin/sh\necho "deployed=${ATLAS_DEPLOYED_SHA:-}" > "$HOME/gate-env"\n')

    def test_train_without_n1_step_hands_no_deployed_commit(self):
        self.gate_recording_env()
        self.call(BIN / 'mtrain', self.lane())
        self.assertEqual((self.home / 'gate-env').read_text(), 'deployed=\n')

    def test_train_with_n1_step_and_no_reader_stops_before_the_gate(self):
        self.gate_recording_env()
        p = self.call(BIN / 'mtrain', self.n1_lane(None), ok=False)
        self.assertIn('cannot be resolved', p.stderr)
        self.assertFalse((self.home / 'gate-env').exists())
        self.assertEqual(self.git('rev-parse', 'origin/main').stdout.strip(), self.base)

    def test_train_with_n1_step_and_no_token_stops_before_the_gate(self):
        self.gate_recording_env()
        self.script('gh', '#!/bin/sh\nexit 1\n')
        p = self.call(BIN / 'mtrain', self.n1_lane(self.FAKE_READER), ok=False)
        self.assertIn('no GH_TOKEN', p.stderr)
        self.assertFalse((self.home / 'gate-env').exists())

    def test_train_with_n1_step_hands_the_gate_the_readers_answer(self):
        self.gate_recording_env()
        bun = shutil.which('bun')
        if bun is None:
            self.skipTest('bun is not installed')
        self.env.update({'GH_TOKEN': 't', 'GITHUB_REPOSITORY': 'o/r', 'FAKE_DEPLOYED': self.base,
                         'PATH': self.env['PATH'] + ':' + os.path.dirname(bun)})
        self.call(BIN / 'mtrain', self.n1_lane(self.FAKE_READER))
        self.assertEqual((self.home / 'gate-env').read_text(), f'deployed={self.base}\n')

    def test_train_with_n1_step_refuses_a_deployed_commit_it_cannot_have(self):
        self.gate_recording_env()
        self.env['ATLAS_DEPLOYED_SHA'] = 'f' * 40
        p = self.call(BIN / 'mtrain', self.n1_lane(None), ok=False)
        self.assertIn('cannot fetch', p.stderr)
        self.assertFalse((self.home / 'gate-env').exists())

    def test_mremote_refuses_a_gate_whose_deployed_commit_cannot_be_resolved(self):
        wt = self.n1_lane(None)
        self.env.update({'MREMOTE_HISTORY': '1', 'MREMOTE_REV': 'HEAD'})
        (self.home / '.config/orchestrate').mkdir(parents=True)
        (self.home / '.config/orchestrate/mremote.env').write_text('')
        self.script('aws', '#!/bin/sh\necho i-1\n')
        self.script('flock', '#!/bin/sh\nexit 0\n')
        p = subprocess.run([str(BIN / 'mremote'), '--', 'true'], cwd=wt, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("N-1 step and the deployed commit cannot be resolved", p.stderr)


    # mremote's success path, against a stubbed AWS: what it uploads and the script it sends the instance.
    def fake_aws(self):
        bucket = self.root / 'bucket'
        bucket.mkdir()
        (self.home / '.config/orchestrate').mkdir(parents=True)
        (self.home / '.config/orchestrate/mremote.env').write_text('MREMOTE_BUCKET=b\nMREMOTE_PROFILE_NAME=p\nMREMOTE_SG=sg\n')
        self.script('aws', f"""#!/bin/bash
args="$*"
case "$args" in
  *"ec2 describe-instances"*"--instance-ids"*) echo running ;;
  *"ec2 describe-instances"*) printf 'i-1\\trunning\\t1\\t%s\\t2026-01-01T00:00:00Z\\n' "$MOCK_LANE" ;;
  *"describe-instance-information"*) echo Online ;;
  *"s3api head-object"*) exit 1 ;;
  *"s3 cp"*)
    pos=(); while [ $# -gt 0 ]; do case "$1" in --profile|--region) shift 2 ;; --*|s3|cp) shift ;; *) pos+=("$1"); shift ;; esac; done
    src=${{pos[0]}}; dst=${{pos[1]}}
    [ "$dst" = - ] && exit 0
    case "$src" in s3://*) src="{bucket}/${{src#s3://b/}}" ;; esac
    case "$dst" in s3://*) dst="{bucket}/${{dst#s3://b/}}" ;; esac
    mkdir -p "$(dirname "$dst")"; cp "$src" "$dst" ;;
  *"send-command"*)
    while [ $# -gt 0 ]; do [ "$1" = --parameters ] && printf '%s' "$2" > "{bucket}/params.json"; shift; done; echo cmd-1 ;;
  *"get-command-invocation"*"ResponseCode"*) echo 0 ;;
  *"get-command-invocation"*) echo Success ;;
  *) : ;;
esac
""")
        return bucket

    def remote_work_script(self, bucket):
        command = json.loads((bucket / 'params.json').read_text())['commands'][0]
        run = base64.b64decode(re.search(r'echo (\S+) \| base64 -d', command).group(1)).decode()
        work = base64.b64decode(re.search(r'echo (\S+) \| base64 -d > /tmp/mremote-work.sh', run).group(1)).decode()
        self.call('bash', '-n', '-c', work)
        return work

    def mremote(self, wt, **env):
        # The single pool (MREMOTE_VARIANTS=0): its stub lists the lane's own instance without variant tags.
        self.env.update({'MOCK_LANE': wt.name, 'MREMOTE_HISTORY': '1', 'MREMOTE_REV': 'HEAD', 'MREMOTE_VARIANTS': '0', **env})
        state = self.home / '.cache/orchestrate/remote'
        state.mkdir(parents=True, exist_ok=True)
        (state / f'{wt.name}.id').write_text('i-1\n')  # the lane's own (stubbed) instance
        return subprocess.run([str(BIN / 'mremote'), '--', 'true'], cwd=wt, env=self.env, capture_output=True, text=True, timeout=60)

    def test_mremote_ships_the_deployed_commit_and_exports_it(self):
        bucket = self.fake_aws()
        wt = self.n1_lane(None)
        p = self.mremote(wt, ATLAS_DEPLOYED_SHA=self.base)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        work = self.remote_work_script(bucket)
        self.assertIn(f'export ATLAS_DEPLOYED_SHA={self.base}', work)
        packs = list((bucket / 'bundles').glob('*-deployed-*.pack'))
        bundles = list((bucket / 'bundles').glob('*.bundle'))
        self.assertEqual((len(packs), len(bundles)), (1, 1))
        # What the instance does with them, run as shipped: the bundle fetched, then the generated block (the pack
        # indexed, the commit grafted shallow and checked whole, the variable exported).
        inst = self.root / 'instance'
        self.call('git', 'init', '-q', str(inst))
        self.call('git', '-C', inst, 'fetch', '-q', bundles[0], f'+refs/mremote/{wt.name}/head:refs/mremote/head')
        block = work[work.index('aws s3 cp --quiet s3://b/bundles/'):work.index('# mremote: install')]
        out = self.call('bash', '-c', 'set -o pipefail\n' + block + 'echo "deployed=$ATLAS_DEPLOYED_SHA"', cwd=inst).stdout
        self.assertIn(f'deployed={self.base}', out)
        self.assertEqual((inst / '.git/shallow').read_text(), self.base + '\n')
        self.assertEqual(self.call('git', '-C', inst, 'rev-parse', f'refs/mremote/deployed/{self.base}').stdout.strip(), self.base)
        self.assertEqual(self.call('git', '-C', inst, 'show', f'{self.base}:base').stdout, 'base\n')

    def test_mremote_gate_without_n1_step_ships_and_exports_nothing(self):
        bucket = self.fake_aws()
        wt = self.lane()
        p = self.mremote(wt)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn('ATLAS_DEPLOYED_SHA', self.remote_work_script(bucket))
        self.assertEqual(list((bucket / 'bundles').glob('*-deployed-*.pack')), [])


    # mmac-gate (the default gate path): the deployed commits pushed to the Mac and passed into the gate's container.
    def fake_mac(self):
        mac = self.root / 'mac.git'
        self.call('git', 'init', '--bare', '-q', str(mac))
        calls = self.root / 'ssh-calls'
        calls.mkdir()
        # git push over ssh:// lands in the local bare repo; every other ssh call is recorded (stdin too).
        self.script('fake-git-ssh', f'#!/bin/sh\nshift\nexec git-receive-pack {mac}\n')
        self.env['GIT_SSH_COMMAND'] = str(self.fake / 'fake-git-ssh')
        self.script('ssh', f"""#!/bin/bash
cmd="${{@: -1}}"
n=$(ls {calls} | wc -l); printf '%s' "$cmd" > {calls}/$n.cmd
case "$cmd" in
  *"df -g"*) echo 100 ;;
  *"cat > ~/mheavy/run-gate.sh"*) cat > {calls}/run-gate.sh ;;
  *) : ;;
esac
""")
        return mac, calls

    def test_mmac_gate_pushes_and_passes_the_deployed_commit(self):
        mac, calls = self.fake_mac()
        wt = self.lane()
        self.env['ATLAS_DEPLOYED_SHA'] = self.base
        self.call(BIN / 'mmac-gate', wt)
        self.assertEqual(self.call('git', '-C', mac, 'rev-parse', f'refs/mac-gate/deployed/{self.base}').stdout.strip(), self.base)
        runner = (calls / 'run-gate.sh').read_text()
        self.call('bash', '-n', '-c', runner)
        self.assertIn('${deployed:+-e ATLAS_DEPLOYED_SHA="$deployed"}', runner)
        run = [c.read_text() for c in calls.glob('*.cmd') if 'run-gate.sh' in c.read_text() and 'cat >' not in c.read_text()]
        self.assertEqual(len(run), 1)
        self.assertTrue(run[0].endswith(f"'{self.base}'"), run[0])

    def test_mmac_gate_without_deployed_commit_passes_none(self):
        mac, calls = self.fake_mac()
        self.call(BIN / 'mmac-gate', self.lane())
        self.assertEqual(self.call('git', '-C', mac, 'for-each-ref', 'refs/mac-gate/').stdout, '')
        run = [c.read_text() for c in calls.glob('*.cmd') if 'run-gate.sh' in c.read_text() and 'cat >' not in c.read_text()]
        self.assertTrue(run[0].endswith("''"), run[0])

    def test_mmac_gate_refuses_a_malformed_deployed_commit(self):
        self.fake_mac()
        self.env['ATLAS_DEPLOYED_SHA'] = 'main; rm -rf ~'
        p = self.call(BIN / 'mmac-gate', self.lane(), ok=False)
        self.assertEqual(p.returncode, 2, p.stderr)


class PaneStateTest(unittest.TestCase):
    """`mpane state`: what mdone may take as a finished doer, against a fake hc/herdr-app."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mpane-state-')
        self.addCleanup(self.tmp.cleanup)
        fake = Path(self.tmp.name)
        for name, body in (('hc', 'if [ -n "$HC_GET" ]; then echo "$HC_GET"; exit 0; fi\n'
                                  'echo "$HC_ERR" >&2; exit 3\n'),
                           ('herdr-app', '[ -n "$APP_LS" ] || exit 1\necho "$APP_LS"\n')):
            (fake / name).write_text('#!/bin/sh\n' + body)
            (fake / name).chmod(0o755)
        self.env = {**os.environ, 'PATH': f'{fake}:/usr/bin:/bin', 'HOME': self.tmp.name}

    def state(self, hc_get='', hc_err='', app_ls=''):
        env = {**self.env, 'HC_GET': hc_get, 'HC_ERR': hc_err, 'APP_LS': app_ls}
        p = subprocess.run([str(BIN / 'mpane'), 'state', 't9'], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_states(self):
        live = lambda status, fg: json.dumps({'state': 'live', 'status': status, 'exit_code': None,
                                              'foreground': {'name': fg}})
        self.assertEqual(self.state(live(None, 'bash')), 'shell')
        self.assertEqual(self.state(live(None, 'zsh')), 'shell')
        self.assertEqual(self.state(live('idle', 'claude')), 'agent')
        self.assertEqual(self.state(live(None, 'claude')), 'unknown')   # starting up, or anything else running
        self.assertEqual(self.state(live(None, 'cargo')), 'unknown')
        self.assertEqual(self.state(json.dumps({'state': 'exited', 'status': None, 'exit_code': 0})), 'gone')
        missing = json.dumps({'error': {'kind': 'not_found', 'message': 'no terminal "t9"'}})
        empty = json.dumps({'spaces': [{'tabs': [{'terminals': [{'terminal': 't1'}]}]}]})
        listed = json.dumps({'spaces': [{'tabs': [{'terminals': [{'terminal': 't9'}]}]}]})
        self.assertEqual(self.state(hc_err=missing, app_ls=empty), 'gone')
        # another machine's terminal (mjob --on): this hc can't see it, herdr-app can
        self.assertEqual(self.state(hc_err=missing, app_ls=listed), 'unknown')
        self.assertEqual(self.state(hc_err=missing), 'unknown')              # herdr-app unreachable
        self.assertEqual(self.state(hc_err='connection refused'), 'unknown')  # hc down


if __name__ == '__main__':
    unittest.main(verbosity=2)
