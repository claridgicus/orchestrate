"""mci (2026-12-11): one-job JIT GitHub Actions runners on EC2, against stateful fakes of `gh api` and `aws ec2`
(fake_mci.py): dispatch serves each queued orchestrate-ci job once, ignores other labels, refuses public repos, keeps
to the cap, maps size labels to types; gc terminates expired and finished instances and deletes leftover offline ci-*
runners; a JIT config never reaches a log, a state file or argv."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from test_hygiene import BIN

TESTS = Path(__file__).resolve().parent
REPO = 'example-org/pilot'


def job(jid, labels, status='queued', run=1):
    return {'id': jid, 'run_id': run, 'name': f'job{jid}', 'status': status, 'labels': labels,
            'created_at': '2026-12-11T00:00:00Z'}


CI = ['self-hosted', 'linux', 'x64', 'orchestrate-ci']


class MciTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mci-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.fake = self.root / 'bin'
        self.state = self.root / 'fake'
        for d in (self.home / '.config/orchestrate', self.fake, self.state):
            d.mkdir(parents=True)
        (self.home / '.config/orchestrate/mremote.env').write_text('MREMOTE_SG=sg-1\nMREMOTE_PROFILE_NAME=orchestrate-heavy\n')
        (self.home / '.config/orchestrate/ci-repos').write_text(f'{REPO}\n')
        for tool in ('gh', 'aws'):
            (self.fake / tool).write_text(f'#!/bin/sh\nexec python3 {TESTS / "fake_mci.py"} {tool} "$@"\n')
            (self.fake / tool).chmod(0o755)
        self.github({REPO: {'private': True, 'runs': [], 'jobs': {}}})

    def github(self, g=None):
        f = self.state / 'github.json'
        if g is not None:
            f.write_text(json.dumps(g))
        return json.loads(f.read_text())

    def conf(self, **kw):
        (self.state / 'config.json').write_text(json.dumps(kw))

    def queue(self, *jobs, repo=REPO, run_status='queued'):
        g = self.github()
        g[repo]['runs'] = [{'id': 1, 'status': run_status}]
        g[repo]['jobs'] = {'1': list(jobs)}
        self.github(g)

    def insts(self):
        f = self.state / 'instances.json'
        return json.loads(f.read_text()) if f.exists() else {}

    def mci(self, *args, **env):
        e = {'HOME': str(self.home), 'PATH': f'{self.fake}:/usr/bin:/bin', 'FAKEMCI': str(self.state), **env}
        return subprocess.run([str(BIN / 'mci'), *args], capture_output=True, text=True, env=e, timeout=60)

    def live(self):
        return {i: x for i, x in self.insts().items() if x['state'] == 'running'}

    # --- dispatch ----------------------------------------------------------------------------------------------------

    def test_dispatch_launches_one_instance_per_queued_job_never_twice(self):
        self.queue(job(11, CI), job(12, CI), job(13, ['ubuntu-latest']), job(14, CI, status='in_progress'))
        p = self.mci('dispatch')
        self.assertEqual(p.returncode, 0, p.stderr)
        live = self.live()
        self.assertEqual(sorted(x['tags']['Job'] for x in live.values()), ['11', '12'])
        for x in live.values():
            self.assertEqual(x['tags']['Purpose'], 'orchestrate-ci')
            self.assertEqual(x['type'], 'c7i.xlarge')
            self.assertEqual(x['market'], 'spot')
            self.assertEqual(x['shutdown'], 'terminate')
            self.assertEqual(x['disk'], 60)
            self.assertIsNone(x['profile'], 'a CI runner must not get an instance profile')
            self.assertIn('shutdown -h +360', x['userdata'])
            self.assertIn('--jitconfig', x['userdata'])
        runners = self.github()[REPO]['runners']
        self.assertEqual(sorted(r['name'] for r in runners), ['ci-11', 'ci-12'])
        self.assertEqual(runners[0]['labels'], CI)
        self.assertEqual(runners[0]['group'], 1)
        # A second pass (the jobs still queued while the instances boot): nothing new.
        p = self.mci('dispatch')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.insts()), 2)
        self.assertEqual(len(self.github()[REPO]['runners']), 2)

    def test_queued_job_of_an_in_progress_run_is_served(self):
        self.queue(job(21, CI), run_status='in_progress')
        self.mci('dispatch')
        self.assertEqual([x['tags']['Job'] for x in self.live().values()], ['21'])

    def test_public_repo_is_refused(self):
        g = self.github()
        g[REPO]['private'] = False
        self.github(g)
        self.queue(job(31, CI))
        p = self.mci('dispatch')
        self.assertEqual(self.insts(), {})
        self.assertIn('refusing example-org/pilot: it is public', p.stderr)
        self.assertNotIn('runners', self.github()[REPO])

    def test_cap_is_respected(self):
        self.queue(job(41, CI), job(42, CI), job(43, CI))
        p = self.mci('dispatch', MCI_MAX_INSTANCES='2')
        self.assertEqual(len(self.live()), 2)
        self.assertIn('at the cap of 2', p.stderr)
        self.assertEqual(len(self.github()[REPO]['runners']), 2, 'no JIT runner for the job that waits')

    def test_vcpu_headroom_for_the_other_fleet(self):
        # 512 spot quota: someone else's spot instances use 480 vCPU; 480 + 4 + 32 reserve > 512 → on-demand.
        insts = {'i-mercury': {'state': 'running', 'tags': {'Purpose': 'mercury-ci'}, 'type': 'c7i.4xlarge',
                               'market': 'spot', 'vcpu': 480}}
        (self.state / 'instances.json').write_text(json.dumps(insts))
        self.queue(job(45, CI))
        self.mci('dispatch')
        mine = [x for x in self.live().values() if x['tags'].get('Purpose') == 'orchestrate-ci']
        self.assertEqual([x['market'] for x in mine], ['ondemand'])
        self.assertEqual(self.insts()['i-mercury']['state'], 'running')

    def test_size_labels_map_to_types(self):
        self.queue(job(51, CI), job(52, ['self-hosted', 'linux', 'x64', 'orchestrate-ci-large']),
                   job(53, ['self-hosted', 'linux', 'x64', 'orchestrate-ci-xl']), job(54, ['orchestrate-ci-large']))
        self.mci('dispatch')
        types = {x['tags']['Job']: x['type'] for x in self.live().values()}
        self.assertEqual(types, {'51': 'c7i.xlarge', '52': 'c7i.2xlarge', '53': 'c7i.4xlarge', '54': 'c7i.2xlarge'})
        labels = {r['name']: r['labels'] for r in self.github()[REPO]['runners']}
        self.assertEqual(labels['ci-53'], ['self-hosted', 'linux', 'x64', 'orchestrate-ci-xl'])

    def test_labels_mci_does_not_provide_are_not_served(self):
        self.queue(job(55, CI + ['gpu']))
        p = self.mci('dispatch')
        self.assertEqual(self.insts(), {})
        self.assertIn('asks for labels mci does not provide (gpu)', p.stderr)

    def test_spot_without_capacity_falls_back_to_on_demand(self):
        self.conf(spot_fail=True)
        self.queue(job(61, CI))
        self.mci('dispatch')
        self.assertEqual([(x['market'], x['type']) for x in self.live().values()], [('ondemand', 'c7i.xlarge')])

    def test_no_capacity_at_all_deletes_the_runner_and_retries_later(self):
        self.conf(spot_fail=True, ondemand_fail=True)
        self.queue(job(62, CI))
        p = self.mci('dispatch')
        self.assertEqual(self.insts(), {})
        self.assertEqual(self.github()[REPO].get('runners'), [])
        self.assertIn('no instance', p.stderr)

    def test_served_job_still_queued_with_its_instance_gone_is_served_again(self):
        self.queue(job(71, CI))
        self.mci('dispatch')
        (iid, _), = self.live().items()
        insts = self.insts()
        insts[iid]['state'] = 'terminated'   # a spot reclaim before the runner took the job
        (self.state / 'instances.json').write_text(json.dumps(insts))
        sf = self.home / '.cache/orchestrate/ci/jobs/example-org__pilot/71.json'
        st = json.loads(sf.read_text())
        st['at'] -= 11 * 60
        sf.write_text(json.dumps(st))
        p = self.mci('dispatch')
        self.assertIn('serving it again', p.stderr)
        self.assertEqual([r['name'] for r in self.github()[REPO]['runners']], ['ci-71-r2'])
        self.assertEqual(len(self.live()), 1)

    def test_jit_config_never_reaches_logs_state_or_argv(self):
        self.queue(job(81, CI), job(82, CI))
        p = self.mci('dispatch')
        self.mci('status')
        self.mci('gc')
        secrets = [x['userdata'].split("JIT='")[1].split("'")[0] for x in self.insts().values()]
        self.assertEqual(len(secrets), 2)
        self.assertTrue(all(s.startswith('JITSECRET') for s in secrets))
        self.assertNotIn('JITSECRET', p.stdout + p.stderr)
        self.assertNotIn('JITSECRET', (self.state / 'calls.log').read_text(), 'never on a command line')
        for f in (self.home / '.cache').rglob('*'):
            if f.is_file():
                self.assertNotIn('JITSECRET', f.read_text(errors='replace'), f)

    # --- -ondemand labels ---------------------------------------------------------------------------------------------

    def test_ondemand_labels_launch_on_demand_only(self):
        self.queue(job(101, ['self-hosted', 'linux', 'x64', 'orchestrate-ci-large-ondemand']),
                   job(102, ['self-hosted', 'linux', 'x64', 'orchestrate-ci-ondemand']), job(103, CI))
        p = self.mci('dispatch')
        self.assertEqual(p.returncode, 0, p.stderr)
        got = {x['tags']['Job']: (x['type'], x['market']) for x in self.live().values()}
        self.assertEqual(got, {'101': ('c7i.2xlarge', 'ondemand'), '102': ('c7i.xlarge', 'ondemand'),
                               '103': ('c7i.xlarge', 'spot')})
        labels = {r['name']: r['labels'] for r in self.github()[REPO]['runners']}
        self.assertEqual(labels['ci-101'], ['self-hosted', 'linux', 'x64', 'orchestrate-ci-large-ondemand'])
        self.assertNotIn('--instance-market-options', ''.join(
            l for l in (self.state / 'calls.log').read_text().splitlines() if 'ci-pilot-101' in l))

    def test_ondemand_label_never_falls_back_to_spot(self):
        self.conf(ondemand_fail=True)
        self.queue(job(104, ['orchestrate-ci-xl-ondemand']))
        p = self.mci('dispatch')
        self.assertEqual(self.insts(), {})
        self.assertIn('no instance', p.stderr)
        self.assertNotIn('--instance-market-options', (self.state / 'calls.log').read_text())

    # --- GitHub API budget -------------------------------------------------------------------------------------------

    def responses(self):
        f = self.state / 'responses.log'
        lines = f.read_text().splitlines() if f.exists() else []
        f.unlink(missing_ok=True)
        return lines

    def test_unchanged_lists_are_304s_and_their_stored_answer_is_used(self):
        self.queue(job(111, CI))
        self.mci('dispatch', MCI_MAX_INSTANCES='0')    # seen, but at the cap: not served yet
        self.assertEqual(self.insts(), {})
        first = self.responses()
        self.assertTrue(first and all(l.startswith('200 ') for l in first), first)
        p = self.mci('dispatch')                         # nothing changed on GitHub: 304s, served from the stored jobs
        self.assertEqual(p.returncode, 0, p.stderr)
        second = self.responses()
        self.assertEqual(sorted(l.split()[0] for l in second), ['304', '304'], second)
        self.assertEqual([x['tags']['Job'] for x in self.live().values()], ['111'])
        etags = json.loads((self.home / '.cache/orchestrate/ci/etags.json').read_text())
        self.assertIn(f'repos/{REPO}/actions/runs?per_page=50', etags)
        calls = json.loads((self.home / '.cache/orchestrate/ci/apicalls.json').read_text())
        self.assertGreaterEqual(sum(h['notmod'] for h in calls.values()), 2)
        self.assertIn('304 free', self.mci('status').stdout)

    def test_a_quiet_repo_is_polled_every_60_s(self):
        self.mci('dispatch')
        self.assertTrue(self.responses())
        pf = self.home / '.cache/orchestrate/ci/poll.json'
        poll = json.loads(pf.read_text())
        poll[REPO].update(changed_at=time.time() - 11 * 60, polled_at=time.time() - 10, active=False)
        pf.write_text(json.dumps(poll))
        self.mci('dispatch')
        self.assertEqual(self.responses(), [], 'unchanged for 10 min and polled 10 s ago: skipped')
        etags = json.loads((self.home / '.cache/orchestrate/ci/etags.json').read_text())
        self.assertIn(f'repos/{REPO}/actions/runs?per_page=50', etags, 'its ETag is kept while it is skipped')
        poll = json.loads(pf.read_text())
        poll[REPO]['polled_at'] = time.time() - 70
        pf.write_text(json.dumps(poll))
        self.mci('dispatch')
        self.assertEqual([l.split()[0] for l in self.responses()], ['304'])
        # A repo with an active run is never backed off.
        poll = json.loads(pf.read_text())
        poll[REPO].update(changed_at=time.time() - 11 * 60, polled_at=time.time() - 10, active=True)
        pf.write_text(json.dumps(poll))
        self.mci('dispatch')
        self.assertTrue(self.responses())

    def test_a_low_rate_limit_slows_every_pass_to_60_s_and_logs_once(self):
        self.conf(remaining=500)
        self.queue(job(121, CI))
        self.mci('dispatch')                             # learns the limit is low (and serves the job)
        self.assertEqual(len(self.live()), 1)
        self.responses()
        p = self.mci('dispatch')
        self.assertIn('GitHub rate limit low (500 left', p.stderr)
        self.assertEqual(self.responses(), [], 'within 60 s of the last pass: no calls')
        p = self.mci('dispatch')
        self.assertNotIn('rate limit low', p.stderr, 'logged once')
        rf = self.home / '.cache/orchestrate/ci/ratelimit.json'
        rl = json.loads(rf.read_text())
        rl['pass_at'] -= 61
        rf.write_text(json.dumps(rl))
        self.mci('dispatch')
        self.assertTrue(self.responses(), 'a pass again after 60 s')

    # --- gc ----------------------------------------------------------------------------------------------------------

    def put_instances(self, insts):
        (self.state / 'instances.json').write_text(json.dumps(insts))

    def test_gc_terminates_expired_and_finished_instances_and_deletes_offline_runners(self):
        old = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() - 400 * 60))
        mid = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() - 30 * 60))
        new = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() - 60))
        tags = lambda j, r: {'Purpose': 'orchestrate-ci', 'Repo': REPO, 'Job': str(j), 'Runner': r}
        self.put_instances({
            'i-expired': {'state': 'running', 'tags': tags(1, 'ci-1'), 'type': 'c7i.xlarge', 'launched': old},
            'i-done': {'state': 'running', 'tags': tags(2, 'ci-2'), 'type': 'c7i.xlarge', 'launched': mid},
            'i-busy': {'state': 'running', 'tags': tags(3, 'ci-3'), 'type': 'c7i.xlarge', 'launched': mid},
            'i-booting': {'state': 'running', 'tags': tags(4, 'ci-4'), 'type': 'c7i.xlarge', 'launched': new},
            'i-finished-idle': {'state': 'running', 'tags': tags(5, 'ci-5'), 'type': 'c7i.xlarge', 'launched': mid},
            'i-mercury': {'state': 'running', 'tags': {'Purpose': 'mercury-ci'}, 'type': 'c7i.xlarge', 'launched': old},
        })
        g = self.github()
        g[REPO]['runners'] = [
            {'id': 1, 'name': 'ci-1', 'status': 'online', 'busy': True},
            {'id': 3, 'name': 'ci-3', 'status': 'online', 'busy': True},
            {'id': 4, 'name': 'ci-4', 'status': 'offline', 'busy': False},          # its instance is still booting
            {'id': 5, 'name': 'ci-5', 'status': 'online', 'busy': False},
            {'id': 9, 'name': 'ci-999', 'status': 'offline', 'busy': False},        # left over: no instance
            {'id': 10, 'name': 'ea-runner-1', 'status': 'offline', 'busy': False},  # not ours
        ]
        g[REPO]['jobs'] = {'1': [job(5, CI, status='completed')]}
        self.github(g)
        p = self.mci('gc')
        self.assertEqual(p.returncode, 0, p.stderr)
        st = {i: x['state'] for i, x in self.insts().items()}
        self.assertEqual(st, {'i-expired': 'terminated', 'i-done': 'terminated', 'i-busy': 'running',
                              'i-booting': 'running', 'i-finished-idle': 'terminated', 'i-mercury': 'running'})
        names = sorted(r['name'] for r in self.github()[REPO]['runners'])
        self.assertEqual(names, ['ci-1', 'ci-3', 'ci-4', 'ci-5', 'ea-runner-1'])

    def test_gc_terminates_an_instance_whose_runner_never_came_online(self):
        mid = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() - 30 * 60))
        self.put_instances({'i-stuck': {'state': 'running', 'type': 'c7i.xlarge', 'launched': mid,
                                        'tags': {'Purpose': 'orchestrate-ci', 'Repo': REPO, 'Job': '6', 'Runner': 'ci-6'}}})
        g = self.github()
        g[REPO]['runners'] = [{'id': 6, 'name': 'ci-6', 'status': 'offline', 'busy': False}]
        self.github(g)
        self.mci('gc')
        self.assertEqual(self.insts()['i-stuck']['state'], 'terminated')
        self.assertEqual(self.github()[REPO]['runners'], [], 'its registration goes too')

    # --- status / timer ----------------------------------------------------------------------------------------------

    def test_status_lists_queued_jobs_instances_and_minutes(self):
        self.queue(job(91, CI))
        self.mci('dispatch')
        p = self.mci('status')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('job 91', p.stdout)
        self.assertIn('served by i-', p.stdout)
        self.assertIn('live CI instances (1/12)', p.stdout)
        self.assertIn('today (UTC): 1 instances', p.stdout)

    def test_install_timer_writes_units_and_enables(self):
        (self.fake / 'systemctl').write_text(f'#!/bin/sh\necho "$@" >> {self.state}/systemctl.log\n')
        (self.fake / 'systemctl').chmod(0o755)
        p = self.mci('install-timer', MCI_BIN='/x/mci')
        self.assertEqual(p.returncode, 0, p.stderr)
        unit = (self.home / '.config/systemd/user/mci.service').read_text()
        self.assertIn('ExecStart=/x/mci dispatch', unit)
        self.assertIn('OnUnitActiveSec=20s', (self.home / '.config/systemd/user/mci.timer').read_text())
        self.assertIn('--user enable --now mci.timer', (self.state / 'systemctl.log').read_text())


if __name__ == '__main__':
    unittest.main()
