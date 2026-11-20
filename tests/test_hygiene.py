"""Real Git regression tests; only pane/compute tools are faked, all remotes are local."""
import fcntl
import json
import os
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
        self.env = {**os.environ, 'HOME': str(self.home), 'GIT_CONFIG_NOSYSTEM': '1',
                    'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0',
                    'PATH': f'{self.fake}:{BIN}:/usr/bin:/bin',
                    'ORCHESTRATE_OWNER': 't0', 'MTRAIN_GATE_LOCAL': '1',
                    'MTRAIN_NO_REVIEW': '0'}
        self.script('mpane', '#!/bin/sh\nprintf "%s\\n" "$MOCK_AGENTS"\n')
        self.script('hc', '#!/bin/sh\necho called >> "$HOME/closed"\n')
        self.script('herdr-app', '#!/bin/sh\necho called >> "$HOME/closed"\n')
        self.script('taskset', '#!/bin/sh\nshift 2\nexec "$@"\n')
        self.script('mheavy', '#!/bin/sh\nif [ "$FAIL_GATE" = 1 ] && [ "$*" = "bun run gate:merge" ]; then exit 1; fi\nexit 0\n')
        self.script('mreview', '''#!/bin/sh
mkdir -p "$HOME/.cache/orchestrate"
branch=$(git -C "$1" branch --show-current)
sha=$(git -C "$1" rev-parse HEAD)
printf 'VERDICT: CLEAN\nREVIEWED-SHA %s\n' "$sha" > "$HOME/.cache/orchestrate/review-$branch.md"
''')
        self.call('git', 'init', '--bare', str(self.remote))
        self.call('git', 'init', '-b', 'main', str(self.repo))
        self.git('config', 'user.email', 'test@example.com')
        self.git('config', 'user.name', 'Test')
        (self.repo / 'infra/alchemy').mkdir(parents=True)
        (self.repo / 'infra/alchemy/package.json').write_text('{}')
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
        for rows in ('', f't2\tworking\t{self.repo}',
                     f't0\tworking\t{self.repo}\nt2\tidle\t{self.repo}'):
            with self.subTest(rows=rows):
                self.env['MOCK_AGENTS'] = rows
                self.hygiene('sync', ok=False)
                self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), self.base)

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
printf 'VERDICT: CLEAN\nREVIEWED-SHA %s\n' "$sha" > "$HOME/.cache/orchestrate/review-feature.md"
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


if __name__ == '__main__':
    unittest.main(verbosity=2)
