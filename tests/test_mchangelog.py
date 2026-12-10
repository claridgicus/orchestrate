"""mchangelog: the website changelog from Conventional Commits (2026-12-07). Real git, local remotes."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'
DAY = '2026-12-07'


class ChangelogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mchangelog-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.env = {**os.environ, 'HOME': str(self.home), 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1',
                    'GIT_TERMINAL_PROMPT': '0', 'MCHANGELOG_DATE': DAY, 'MCHANGELOG_TASKSET': '',
                    'PATH': f'{BIN}:/usr/bin:/bin'}
        self.env.pop('ORCHESTRATE_LAND', None)
        self.remote = self.root / 'origin.git'
        self.repo = self.root / 'site'
        self.call('git', 'init', '-q', '--bare', '-b', 'main', str(self.remote))
        self.call('git', 'init', '-q', '-b', 'main', str(self.repo))
        self.git('config', 'user.email', 't@example.com')
        self.git('config', 'user.name', 'T')
        self.commit('chore: initial')
        self.git('remote', 'add', 'origin', str(self.remote))
        self.git('push', '-q', '-u', 'origin', 'main')
        self.git('remote', 'set-head', 'origin', 'main')
        self.conf = self.home / '.config/orchestrate/site'
        self.conf.mkdir(parents=True)

    def call(self, *cmd, ok=True, cwd=None, env=None):
        p = subprocess.run([str(c) for c in cmd], env={**self.env, **(env or {})}, capture_output=True, text=True,
                           timeout=60, cwd=cwd)
        if ok is True:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        elif ok is False:
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def git(self, *a, path=None):
        return self.call('git', '-C', path or self.repo, *a)

    def commit(self, msg, path=None):
        self.git('commit', '-q', '--allow-empty', '-m', msg, path=path)
        return self.git('rev-parse', 'HEAD', path=path).stdout.strip()

    def mc(self, *a, ok=True):
        return self.call(BIN / 'mchangelog', *a, ok=ok)

    def configure(self, text='file: CHANGELOG.md\n'):
        (self.conf / 'changelog').write_text(text)

    def history(self):
        self.commit('feat(app): show recipients as badges.')
        self.commit('fix(relay): retry the hub call once (#12)')
        self.commit('docs: the readme')
        self.commit('test: more cases')
        self.commit('chore(deps): bump')
        self.commit('perf: open {big} <threads> faster')
        self.commit('refactor!: drop the v1 routes')
        self.commit('feat: saved drafts\n\nWhat it does.\n\nPR: #7')
        self.commit('fix(api): accept empty bodies\n\nBREAKING CHANGE: null is no longer accepted')
        self.commit('docs(changelog): 2026-12-06 3 change(s)')
        self.commit('style: format')
        self.commit('revert: feat: something')
        self.commit('a subject nobody wrote conventionally')

    # ---- entries
    def test_entries_groups_skips_and_breaking(self):
        base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.history()
        side = self.root / 'side'
        self.git('worktree', 'add', '-q', '-b', 'side', str(side), 'HEAD')
        self.commit('feat: only on the side branch', path=side)
        self.git('merge', '-q', '--no-ff', '-m', 'Merge branch side', 'side')
        out = self.mc('entries', self.repo, base, 'HEAD').stdout
        self.assertEqual(out, 'Added\n'
                              '- Saved drafts (#7)\n'
                              '- Show recipients as badges\n'
                              'Fixed\n'
                              '- Breaking: Accept empty bodies\n'
                              '- Retry the hub call once (#12)\n'
                              'Improved\n'
                              '- Open {big} <threads> faster\n'
                              'Changed\n'
                              '- Breaking: Drop the v1 routes\n')
        self.assertNotIn('side branch', out, 'first-parent only: the merged branch\'s own commits are not listed')

    def test_entries_from_root_and_nothing(self):
        self.commit('feat: first thing')
        self.assertIn('- First thing', self.mc('entries', self.repo, 'root', 'HEAD').stdout)
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        self.commit('chore: tidy')
        self.assertEqual(self.mc('entries', self.repo, head, 'HEAD').stdout, 'nothing user-facing\n')

    # ---- update
    def test_no_config_does_nothing(self):
        p = self.mc('update', self.repo)
        self.assertIn('no changelog configured', p.stdout)
        self.assertFalse((self.repo / 'CHANGELOG.md').exists())
        self.assertIn('nothing to publish', self.mc('publish', self.repo).stdout)

    def test_update_creates_file_with_title_and_marker(self):
        self.configure('file: site/src/routes/changelog/+page.md\ntitle: What\'s new\n')
        self.history()
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        self.mc('update', self.repo)
        text = (self.repo / 'site/src/routes/changelog/+page.md').read_text()
        self.assertTrue(text.startswith("# What's new\n\n<!-- mchangelog: " + head + ' -->\n\n## 2026-12-07\n\n### Added\n\n'), text)
        self.assertIn('- Saved drafts (#7)\n- Show recipients as badges\n', text)
        self.assertIn('- **Breaking:** Accept empty bodies\n', text)
        self.assertIn('- Open &#123;big&#125; &lt;threads> faster\n', text, 'escaped for an mdsvex page')
        self.assertIn('### Changed\n\n- **Breaking:** Drop the v1 routes\n', text)
        self.assertNotIn('readme', text.lower())

    def test_update_merges_into_todays_section_and_moves_marker(self):
        self.configure()
        self.commit('feat: one')
        self.mc('update', self.repo)
        self.git('add', 'CHANGELOG.md')
        self.commit('docs(changelog): 2026-12-07 1 change(s)')
        self.commit('fix: two')
        self.commit('feat: three')
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        self.mc('update', self.repo)
        text = (self.repo / 'CHANGELOG.md').read_text()
        self.assertEqual(text.count('## 2026-12-07'), 1, text)
        self.assertIn('### Added\n\n- Three\n- One\n\n### Fixed\n\n- Two\n', text)
        self.assertIn(f'<!-- mchangelog: {head} -->', text)
        self.assertEqual(text.count('<!-- mchangelog'), 1)
        # an older day stays below a new one
        self.git('add', 'CHANGELOG.md')
        self.commit('docs(changelog): 2026-12-07 2 change(s)')
        self.commit('feat: four')
        self.call(BIN / 'mchangelog', 'update', self.repo, env={'MCHANGELOG_DATE': '2026-12-08'})
        text = (self.repo / 'CHANGELOG.md').read_text()
        self.assertLess(text.index('## 2026-12-08'), text.index('## 2026-12-07'))
        self.assertIn('## 2026-12-08\n\n### Added\n\n- Four\n\n## 2026-12-07', text)

    def test_update_existing_file_without_marker_goes_above_first_section(self):
        self.configure()
        (self.repo / 'CHANGELOG.md').write_text('---\ntitle: Changelog\n---\n\n# Changelog\n\nIntro.\n\n## 2026-11-01\n\n- Old\n')
        self.git('add', '.')
        self.commit('docs: start the changelog')
        self.commit('feat: new thing')
        self.mc('update', self.repo)
        text = (self.repo / 'CHANGELOG.md').read_text()
        self.assertTrue(text.startswith('---\ntitle: Changelog\n---\n\n# Changelog\n\nIntro.\n\n<!-- mchangelog: '), text)
        self.assertLess(text.index('- New thing'), text.index('## 2026-11-01'))

    def test_nothing_user_facing_only_moves_the_marker(self):
        self.configure()
        self.commit('feat: one')
        self.mc('update', self.repo)
        self.git('add', 'CHANGELOG.md')
        self.commit('docs(changelog): 2026-12-07 1 change(s)')
        before = (self.repo / 'CHANGELOG.md').read_text()
        self.commit('chore: tidy')
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        p = self.mc('update', self.repo)
        self.assertIn('nothing user-facing', p.stdout)
        after = (self.repo / 'CHANGELOG.md').read_text()
        self.assertIn(f'<!-- mchangelog: {head} -->', after)
        self.assertEqual(after.replace(head, 'X'), before.replace(before.split('mchangelog: ')[1][:40], 'X'))

    def test_update_refuses_a_dirty_checkout(self):
        self.configure()
        (self.repo / 'stray').write_text('x')
        self.assertIn('uncommitted', self.mc('update', self.repo, ok=False).stderr)

    def test_json_format(self):
        self.configure('file: src/lib/changelog.json\nformat: json\ntitle: Changelog\n')
        self.commit('feat(app): one (#3)')
        self.mc('update', self.repo)
        self.git('add', '.')
        self.commit('docs(changelog): 2026-12-07 1 change(s)')
        self.commit('fix!: two')
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        self.mc('update', self.repo)
        data = json.loads((self.repo / 'src/lib/changelog.json').read_text())
        self.assertEqual(data['mchangelog'], head)
        self.assertEqual(len(data['days']), 1)
        day = data['days'][0]
        self.assertEqual(day['date'], DAY)
        self.assertEqual([(i['text'], i['pr']) for i in day['added']], [('One', 3)])
        self.assertEqual([(i['text'], i['breaking']) for i in day['fixed']], [('Two', True)])

    # ---- publish
    def guard(self):
        """An mguard-like pre-push hook: pushes to main need ORCHESTRATE_LAND=1."""
        hook = self.repo / '.git/hooks/pre-push'
        hook.write_text('#!/bin/sh\nwhile read l ls r rs; do\n'
                        '  [ "$r" = refs/heads/main ] && [ "$ORCHESTRATE_LAND" != 1 ] && { echo "guard: refused" >&2; exit 1; }\n'
                        'done\nexit 0\n')
        hook.chmod(0o755)

    def push_main(self):
        self.call('git', '-C', self.repo, 'push', '-q', 'origin', 'HEAD:main', env={'ORCHESTRATE_LAND': '1'})

    def worktrees(self):
        return self.git('worktree', 'list', '--porcelain').stdout.count('worktree ')

    def test_publish_commits_and_pushes_with_the_land_flag(self):
        self.configure()
        self.guard()
        self.commit('feat: landed lane (#5)')
        self.push_main()
        p = self.mc('publish', self.repo)
        self.git('fetch', '-q', 'origin')
        sha = self.git('rev-parse', 'origin/main').stdout.strip()
        self.assertIn(f'pushed {sha}', p.stdout)
        self.assertEqual(self.git('log', '-1', '--format=%s', 'origin/main').stdout.strip(),
                         'docs(changelog): 2026-12-07 1 change(s)')
        text = self.git('show', 'origin/main:CHANGELOG.md').stdout
        self.assertIn('- Landed lane (#5)', text)
        self.assertIn('[skip ci]', self.git('log', '-1', '--format=%B', 'origin/main').stdout,
                      'skip-ci defaults to yes (2026-12-07)')
        self.assertEqual(self.worktrees(), 1, 'the temporary worktree is removed')
        # again with nothing new: nothing pushed
        p = self.mc('publish', self.repo)
        self.git('fetch', '-q', 'origin')
        self.assertEqual(self.git('rev-parse', 'origin/main').stdout.strip(), sha)
        self.assertEqual(self.worktrees(), 1)

    def test_publish_skip_ci_no_leaves_the_commit_deployable(self):
        self.configure('file: CHANGELOG.md\nskip-ci: no\n')
        self.guard()
        self.commit('fix: a landed fix')
        self.push_main()
        self.mc('publish', self.repo)
        self.git('fetch', '-q', 'origin')
        self.assertNotIn('[skip ci]', self.git('log', '-1', '--format=%B', 'origin/main').stdout)

    def test_publish_nothing_user_facing_pushes_nothing(self):
        self.configure()
        self.commit('chore: tidy')
        self.push_main()
        before = self.git('rev-parse', 'origin/main').stdout.strip()
        p = self.mc('publish', self.repo)
        self.assertIn('nothing user-facing', p.stdout)
        self.git('fetch', '-q', 'origin')
        self.assertEqual(self.git('rev-parse', 'origin/main').stdout.strip(), before)

    def test_publish_retries_once_on_a_non_fast_forward(self):
        self.configure()
        self.guard()
        self.commit('feat: first (#1)')
        self.push_main()
        # Another landing reaches origin between publish's fetch and its push: a pre-push hook that, the first time,
        # pushes a racing commit to origin from a second clone.
        other = self.root / 'other'
        self.call('git', 'clone', '-q', str(self.remote), str(other))
        self.git('config', 'user.email', 't@example.com', path=other)
        self.git('config', 'user.name', 'T', path=other)
        self.commit('fix: racing landing (#2)', path=other)
        flag = self.root / 'raced'
        hook = self.repo / '.git/hooks/pre-push'
        hook.write_text(f'#!/bin/sh\ncat >/dev/null\n[ "$ORCHESTRATE_LAND" = 1 ] || exit 1\n'
                        f'if [ ! -e {flag} ]; then touch {flag}; '
                        f'env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE git -C {other} push -q origin HEAD:main; fi\nexit 0\n')
        hook.chmod(0o755)
        p = self.mc('publish', self.repo)
        self.assertIn('refetching and redoing once', p.stdout)
        self.git('fetch', '-q', 'origin')
        log = self.git('log', '--first-parent', '--format=%s', 'origin/main').stdout.splitlines()
        self.assertEqual(log[:2], ['docs(changelog): 2026-12-07 2 change(s)', 'fix: racing landing (#2)'])
        text = self.git('show', 'origin/main:CHANGELOG.md').stdout
        self.assertIn('- Racing landing (#2)', text)
        self.assertIn('- First (#1)', text)
        self.assertEqual(self.worktrees(), 1)

    def test_publish_refuses_a_landing_remote_other_than_origin(self):
        self.configure()
        (self.conf / 'land-ref').write_text('gitlab/master\n')
        self.commit('feat: something')
        p = self.mc('publish', self.repo, ok=None)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn('lands on gitlab/master, not origin', p.stderr)
        self.assertIn('merge requests', p.stderr)
        self.assertEqual(self.worktrees(), 1)

    # ---- cmd mode (webapp 2026-12-07: the repo drafts its own changelog; orch launches one lane per train)
    def cmd_repo(self, script=True):
        self.configure('cmd: bun run changelog:draft\n')
        scripts = {'changelog:draft': 'bun scripts/changelog.ts'} if script else {'build': 'x'}
        (self.repo / 'package.json').write_text(json.dumps({'name': 'site', 'scripts': scripts}))
        self.git('add', '.')
        self.commit('chore: package.json')
        self.push_main()
        return self.git('rev-parse', 'HEAD').stdout.strip()

    def events(self):
        log = self.home / '.cache/orchestrate/events/site.log'
        return [ln for ln in log.read_text().splitlines() if 'CHANGELOG-DUE' in ln] if log.exists() else []

    def test_cmd_feat_in_range_sends_one_event_with_the_range(self):
        frm = self.cmd_repo()
        self.commit('feat(app): badges (#4)')
        self.commit('fix: a bug')
        self.commit('feat!: new routes')
        self.push_main()
        to = self.git('rev-parse', 'HEAD').stdout.strip()
        p = self.mc('publish', self.repo, '--from', frm, '--to', to)
        self.assertIn('asked orch for a changelog lane', p.stdout)
        ev = self.events()
        self.assertEqual(len(ev), 1, ev)
        self.assertIn(f'from=merge to=orch NOTE CHANGELOG-DUE {frm} {to}: 2 feat commit(s)', ev[0])
        self.assertIn('feat(app): badges (#4)', ev[0])
        self.assertIn(f"'bun run changelog:draft --from {frm} --to {to}'", ev[0])
        self.assertIn('mjob --type docs --size 1, base origin/main', ev[0])
        self.assertFalse((self.repo / 'CHANGELOG.md').exists())
        self.assertEqual(self.git('rev-parse', 'origin/main').stdout.strip(), to, 'cmd mode pushes nothing')
        # the same range again: nothing more
        p = self.mc('publish', self.repo, '--from', frm, '--to', to)
        self.assertIn('already requested', p.stdout)
        self.assertEqual(len(self.events()), 1)
        # the next train: --from defaults to the last range's end
        self.commit('feat: later')
        self.push_main()
        self.mc('publish', self.repo)
        ev = self.events()
        self.assertEqual(len(ev), 2)
        self.assertIn(f'CHANGELOG-DUE {to} ', ev[1])

    def test_cmd_no_feat_sends_nothing(self):
        frm = self.cmd_repo()
        self.commit('fix: a bug')
        self.commit('chore: tidy')
        self.push_main()
        p = self.mc('publish', self.repo, '--from', frm, '--to', 'HEAD')
        self.assertIn('no feat commits', p.stdout)
        self.assertEqual(self.events(), [])

    def test_cmd_missing_script_is_skipped(self):
        frm = self.cmd_repo(script=False)
        self.commit('feat: something')
        self.push_main()
        p = self.mc('publish', self.repo, '--from', frm, '--to', 'HEAD')
        self.assertIn('changelog command missing: skipped', p.stdout)
        self.assertEqual(self.events(), [])
        self.assertFalse((self.home / '.cache/orchestrate/changelog/site.last').exists(), 'not recorded: asked later')


if __name__ == '__main__':
    unittest.main()
