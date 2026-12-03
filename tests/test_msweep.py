"""msweep and mhygiene adopt: real Git, faked panes (James 2026-12-02: lanes were never closed)."""
import json
import os
import time
import unittest
from pathlib import Path

import test_hygiene
from test_hygiene import BIN

DAY = 86400


class SweepTest(test_hygiene.HygieneTest):
    def setUp(self):
        super().setUp()
        # `mpane agents` lists MOCK_AGENTS; `mpane ready <t>` passes only for terminals in MOCK_READY.
        self.script('mpane', '#!/bin/sh\nif [ "$1" = ready ]; then case " $MOCK_READY " in *" $2 "*) exit 0;; esac; '
                             'echo "turn in progress"; exit 1; fi\nprintf "%s\\n" "$MOCK_AGENTS"\n')
        self.env['MOCK_READY'] = ''
        # hc: reads answer like herdr (no panels listed; a terminal reads finished); anything else is a close
        self.script('hc', '#!/bin/sh\ncase "$1" in ls) echo \'{"terminals":[]}\'; exit 0;; '
                          'get) echo \'{"state":"finished"}\'; exit 0;; esac\necho called >> "$HOME/closed"\n')
        self.cache = self.home / '.cache/orchestrate'
        self.records = self.cache / 'lanes'
        self.records.mkdir(parents=True)
        # lanes live beside the parent checkout, named <repo>-<branch>
        self.events = self.cache / 'events/repo.log'

    def register(self, wt, branch, term='t1', age_days=2):
        f = self.records / branch
        f.write_text(f'{term} tab-{branch} {wt} task-{branch}\n')
        old = time.time() - age_days * DAY
        os.utime(f, (old, old))
        return f

    def add_lane(self, branch, commit=True, days_ago=0):
        wt = self.root / f'repo-{branch}'
        self.git('worktree', 'add', '-b', branch, str(wt), 'origin/main')
        if commit:
            (wt / branch).write_text('change\n')
            self.git('add', branch, path=wt)
            date = f'@{int(time.time() - days_ago * DAY)} +0000'
            self.env['GIT_COMMITTER_DATE'] = self.env['GIT_AUTHOR_DATE'] = date
            self.git('commit', '-m', branch, path=wt)
            self.env.pop('GIT_COMMITTER_DATE'); self.env.pop('GIT_AUTHOR_DATE')
        return wt

    def land_by_cherry_pick(self, wt):
        source = self.git('rev-parse', 'HEAD', path=wt).stdout.strip()
        train = self.root / f'train-{wt.name}'
        self.git('worktree', 'add', '--detach', str(train), 'origin/main')
        self.git('commit', '--allow-empty', '-m', 'intervening', path=train)
        self.git('cherry-pick', source, path=train)
        self.git('push', 'origin', 'HEAD:main', path=train)
        self.git('worktree', 'remove', str(train))
        return source

    def agents(self, *rows):
        self.env['MOCK_AGENTS'] = '\n'.join(f'{t}\t{s}\t{p}' for t, s, p in rows)

    def sweep(self, *args, ok=True):
        return self.call(BIN / 'msweep', *args, ok=ok)

    def sent(self):
        return self.events.read_text() if self.events.exists() else ''

    # gone worktrees

    def test_gone_worktree_record_terminal_tab_and_manager_are_cleaned(self):
        wt = self.add_lane('gone')
        rec = self.register(wt, 'gone')
        self.git('worktree', 'remove', '--force', str(wt))
        leads = self.cache / 'leads'; leads.mkdir()
        (leads / 'gone').write_text('t9 tabL repo\n')
        self.agents(('t1', 'idle', str(wt)), ('t9', 'idle', '/x'))
        out = self.sweep('repo').stdout
        self.assertIn('closed', out)
        self.assertFalse(rec.exists())
        self.assertFalse((leads / 'gone').exists())
        self.assertTrue((self.home / 'closed').exists())                       # hc kill / tab.close called
        self.git('show-ref', '--verify', 'refs/heads/gone')                     # the branch is kept

    def test_quiet_manager_of_a_removed_lane_is_closed_but_one_waiting_for_live_is_kept(self):
        leads = self.cache / 'leads'; leads.mkdir()
        (leads / 'waiting').write_text('t8 tabW repo\n')
        (leads / 'quiet').write_text('t9 tabQ repo\n')
        self.agents(('t8', 'idle', '/x'), ('t9', 'idle', '/y'))
        self.call(BIN / 'mevent', 'send', 'repo', 'merge', 'lead:waiting', 'LANDED', 'abc')
        self.sweep('repo')
        self.assertTrue((leads / 'waiting').exists())
        self.assertFalse((leads / 'quiet').exists())

    def test_gone_worktree_with_a_doer_mid_turn_is_kept(self):
        wt = self.add_lane('busy')
        rec = self.register(wt, 'busy')
        self.git('worktree', 'remove', '--force', str(wt))
        self.agents(('t1', 'working', str(wt)))
        out = self.sweep('repo').stdout
        self.assertIn('held', out)
        self.assertTrue(rec.exists())
        self.assertFalse((self.home / 'closed').exists())

    # landed with a receipt

    def test_receipt_lane_with_a_doer_on_its_own_watches_is_closed(self):
        wt = self.add_lane('landed')
        source = self.land_by_cherry_pick(wt)
        self.git('fetch', 'origin')
        self.hygiene('record', wt, '--source', source, '--landed', 'origin/main')
        rec = self.register(wt, 'landed')
        self.agents(('t1', 'working', str(wt)))
        self.sweep('repo')
        self.assertTrue(wt.exists(), 'mid-turn doer: kept')
        self.env['MOCK_READY'] = 't1'
        self.sweep('repo')
        self.assertFalse(wt.exists())
        self.assertFalse(rec.exists())

    def test_receipt_lane_whose_doer_is_gone_is_closed_unless_someone_else_is_in_it(self):
        wt = self.add_lane('orphan')
        source = self.land_by_cherry_pick(wt)
        self.git('fetch', 'origin')
        self.hygiene('record', wt, '--source', source, '--landed', 'origin/main')
        self.register(wt, 'orphan')
        self.agents(('t5', 'idle', str(wt / 'sub')))                             # another agent inside the lane
        self.sweep('repo')
        self.assertTrue(wt.exists())
        self.agents()                                                           # no panes visible at all
        self.sweep('repo')
        self.assertTrue(wt.exists())
        self.agents(('t5', 'idle', '/elsewhere'))
        self.sweep('repo')
        self.assertFalse(wt.exists())

    def test_receipt_lane_with_new_work_is_held_and_reported(self):
        wt = self.add_lane('more')
        source = self.land_by_cherry_pick(wt)
        self.git('fetch', 'origin')
        self.hygiene('record', wt, '--source', source, '--landed', 'origin/main')
        self.git('commit', '--allow-empty', '-m', 'after landing', path=wt)
        self.register(wt, 'more')
        self.agents(('t1', 'idle', str(wt)))
        out = self.sweep('repo').stdout
        self.assertIn('held', out)
        self.assertTrue(wt.exists())
        self.assertIn('more: landed but not closed', self.sent())

    # landed without a receipt

    def test_landed_outside_the_train_is_adopted_and_closed(self):
        wt = self.add_lane('picked')
        self.land_by_cherry_pick(wt)
        rec = self.register(wt, 'picked')
        self.agents(('t1', 'idle', str(wt)))
        out = self.sweep('repo').stdout
        self.assertIn('landed outside the train', out)
        self.assertFalse(wt.exists())
        self.assertFalse(rec.exists())

    def test_young_lane_is_never_adopted(self):
        wt = self.add_lane('young')
        self.land_by_cherry_pick(wt)
        self.register(wt, 'young', age_days=0.1)
        self.agents(('t1', 'idle', str(wt)))
        self.sweep('repo')
        self.assertTrue(wt.exists())

    def test_lane_without_commits_is_never_adopted(self):
        wt = self.add_lane('empty', commit=False)
        self.register(wt, 'empty', age_days=3)
        self.agents(('t1', 'idle', str(wt)))
        self.sweep('repo')
        self.assertTrue(wt.exists())
        self.assertEqual(self.sent(), '')                                       # not old enough to report

    def test_landed_but_dirty_is_held_and_files_kept(self):
        wt = self.add_lane('dirty')
        self.land_by_cherry_pick(wt)
        (wt / 'notes.txt').write_text('precious')
        self.register(wt, 'dirty')
        self.agents(('t1', 'idle', str(wt)))
        out = self.sweep('repo').stdout
        self.assertIn('uncommitted files: notes.txt', out)
        self.assertEqual((wt / 'notes.txt').read_text(), 'precious')
        self.assertIn('dirty: landed', self.sent())

    def test_managed_or_queued_lanes_are_left_to_their_owners(self):
        wt = self.add_lane('managed')
        self.land_by_cherry_pick(wt)
        self.register(wt, 'managed')
        (self.cache / 'leads').mkdir()
        (self.cache / 'leads/managed').write_text('t9 tabL repo\n')
        self.agents(('t1', 'idle', str(wt)), ('t9', 'idle', '/x'))
        self.sweep('repo')
        self.assertTrue(wt.exists())
        (self.cache / 'leads/managed').unlink()
        q = self.cache / 'merge-queue/repo'; q.mkdir(parents=True); (q / 'managed').write_text('x\n')
        self.sweep('repo')
        self.assertTrue(wt.exists())

    def test_adopt_refuses_unlanded_commits(self):
        wt = self.add_lane('unlanded')
        self.hygiene('adopt', wt, ok=False)

    # abandoned

    def test_abandoned_lane_is_reported_once_and_never_removed(self):
        wt = self.add_lane('stale', days_ago=10)
        self.register(wt, 'stale', age_days=10)
        self.agents(('t1', 'idle', str(wt)))
        out = self.sweep('repo').stdout
        self.assertIn('abandoned', out)
        self.assertTrue(wt.exists())
        self.assertEqual(self.sent().count('ABANDONED? stale'), 1)
        self.sweep('repo')
        self.assertEqual(self.sent().count('ABANDONED? stale'), 1)               # once a day

    def test_dry_run_changes_nothing(self):
        wt = self.add_lane('picked')
        self.land_by_cherry_pick(wt)
        rec = self.register(wt, 'picked')
        gone = self.add_lane('gone')
        grec = self.register(gone, 'gone')
        self.git('worktree', 'remove', '--force', str(gone))
        self.agents(('t1', 'idle', str(wt)))
        out = self.sweep('repo', '--dry-run').stdout
        self.assertIn('would', out)
        self.assertTrue(wt.exists() and rec.exists() and grec.exists())
        self.assertFalse((self.home / 'closed').exists())
        self.assertEqual(self.sent(), '')

    def test_other_repos_are_left_alone(self):
        wt = self.add_lane('picked')
        self.land_by_cherry_pick(wt)
        self.register(wt, 'picked')
        self.agents(('t1', 'idle', str(wt)))
        self.sweep('another-repo')
        self.assertTrue(wt.exists())

    # archive

    def test_archive_pushes_leftovers_then_removes_the_lane(self):
        wt = self.add_lane('shelve', days_ago=10)
        (wt / 'wip.txt').write_text('half done')
        rec = self.register(wt, 'shelve')
        self.agents(('t1', 'idle', str(wt)))
        self.sweep('archive', 'shelve')
        self.assertFalse(wt.exists())
        self.assertFalse(rec.exists())
        files = self.call('git', '--git-dir', self.remote, 'ls-tree', '--name-only', 'archive/shelve').stdout
        self.assertIn('wip.txt', files)
        self.assertIn('shelve', files)
        self.git('show-ref', '--verify', 'refs/heads/shelve', ok=False)

    def test_archive_refuses_a_busy_doer(self):
        wt = self.add_lane('busy')
        self.register(wt, 'busy')
        self.agents(('t1', 'working', str(wt)))
        self.sweep('archive', 'busy', ok=False)
        self.assertTrue(wt.exists())


# Only the sweep's own tests run here; the inherited hygiene tests run in test_hygiene.
for _name in dir(test_hygiene.HygieneTest):
    if _name.startswith('test_'):
        setattr(SweepTest, _name, None)


if __name__ == '__main__':
    unittest.main()
