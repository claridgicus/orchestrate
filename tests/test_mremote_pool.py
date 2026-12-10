"""mremote's pool, shipping and fallbacks (2026-12-06), against a stateful fake of EC2/SSM/S3 (fake_aws_ec2.py) whose
send-command really runs the shipped work script on the instance's own folder: pool reuse across lanes, warm lane
dirs kept under a disk budget, thin bundles, on-demand instead of local, the baked image, and MREMOTE_PULL."""
import base64
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from test_hygiene import BIN

TESTS = Path(__file__).resolve().parent


class MremotePoolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mremote-pool-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.fake = self.root / 'bin'
        self.aws = self.root / 'aws'
        for d in (self.home / '.config/orchestrate', self.fake, self.aws / 'bucket'):
            d.mkdir(parents=True)
        (self.home / '.config/orchestrate/mremote.env').write_text('MREMOTE_BUCKET=b\nMREMOTE_PROFILE_NAME=p\nMREMOTE_SG=sg\n')
        (self.fake / 'aws').write_text(f'#!/bin/sh\nexec python3 {TESTS / "fake_aws_ec2.py"} "$@"\n')
        (self.fake / 'aws').chmod(0o755)
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'FAKEAWS': str(self.aws),
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0',
                    'PATH': f'{self.fake}:{BIN}:/usr/bin:/bin', 'MREMOTE_BUN': '1.0.0'}
        for name in ('MREMOTE_FLEET', 'MREMOTE_REV', 'MREMOTE_HISTORY', 'ATLAS_DEPLOYED_SHA', 'MREMOTE_PULL',
                     'MREMOTE_AMI', 'MREMOTE_GPU'):
            self.env.pop(name, None)
        # A repo with origin/main, and lanes as worktrees under ~/code (a lane is alive while its folder is).
        self.origin = self.root / 'origin.git'
        self.repo = self.home / 'code/repo'
        self.git('init', '-q', '--bare', str(self.origin), cwd=self.root)
        self.git('init', '-q', '-b', 'main', str(self.repo), cwd=self.root)
        self.git('config', 'user.email', 't@e')
        self.git('config', 'user.name', 'T')
        (self.repo / 'f').write_text('one\n')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'one')
        self.git('remote', 'add', 'origin', str(self.origin))
        self.git('push', '-q', '-u', 'origin', 'main')
        self.git('remote', 'set-head', 'origin', 'main')

    def git(self, *args, cwd=None):
        p = subprocess.run(['git', *args], cwd=cwd or self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def lane(self, name):
        wt = self.home / 'code' / name
        self.git('worktree', 'add', '-q', '-b', name, str(wt))
        return wt

    def commit(self, wt, text):
        (wt / 'f').write_text(text)
        self.git('commit', '-q', '-am', text.strip(), cwd=wt)

    def conf(self, **kw):
        c = self.read('config.json', {})
        c.update(kw)
        (self.aws / 'config.json').write_text(json.dumps(c))

    def read(self, name, default=None):
        f = self.aws / name
        return json.loads(f.read_text()) if f.exists() else default

    def instances(self, **inst):
        (self.aws / 'instances.json').write_text(json.dumps(inst))

    def pool_instance(self, lane, used_ago_min, state='stopped'):
        return {'state': state, 'tags': {'Purpose': 'orchestrate-heavy', 'Pool': '1', 'Lane': lane,
                                         'Used': str(int(time.time()) - used_ago_min * 60)}}

    def uploads(self, suffix):
        f = self.aws / 'uploads.log'
        return [line for line in (f.read_text().split() if f.exists() else []) if line.endswith(suffix)]

    def mremote(self, wt, *cmd, rc=0, **env):
        p = subprocess.run([str(BIN / 'mremote'), '--', *(cmd or ('cat', 'f'))], cwd=wt, env={**self.env, **env},
                           capture_output=True, text=True, timeout=120)
        if rc is not None:
            self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
        return p

    def work(self, iid, lane):
        return self.aws / 'inst' / iid / 'work' / lane

    # --- incremental shipping -----------------------------------------------------------------------------------
    def test_later_runs_ship_only_what_changed_and_end_at_the_head(self):
        a = self.lane('lane-a')
        self.assertEqual(self.mremote(a).stdout, 'one\n')
        self.assertEqual(len(self.uploads('.bundle')), 1)
        self.assertEqual(self.uploads('.thin.bundle'), [])
        iid = (self.home / '.cache/orchestrate/remote/lane-a.light-x86_64.id').read_text().strip()
        self.commit(a, 'two\n')
        p = self.mremote(a)
        self.assertEqual(p.stdout, 'two\n')
        self.assertEqual(len(self.uploads('.thin.bundle')), 1, p.stderr)
        self.assertNotIn('full bundle', p.stderr)
        self.assertEqual(self.git('rev-parse', 'HEAD^{tree}', cwd=self.work(iid, 'lane-a')), self.git('rev-parse', 'HEAD^{tree}', cwd=a))
        # The same head again: nothing goes up.
        n = len(self.uploads('.bundle'))
        p = self.mremote(a)
        self.assertEqual(len(self.uploads('.bundle')), n)
        self.assertIn('nothing to ship', p.stderr)
        # MREMOTE_REV: exactly that commit, even shipped thin against a later head.
        p = self.mremote(a, MREMOTE_REV='HEAD~1')
        self.assertEqual(p.stdout, 'one\n')
        self.assertNotIn('full bundle', p.stderr)
        # A new base (origin/main moved): still thin, and the instance's origin/main is the new base's tree.
        self.git('push', '-q', 'origin', 'lane-a:main', cwd=a)
        self.git('fetch', '-q', 'origin', cwd=a)
        self.commit(a, 'three\n')
        p = self.mremote(a, 'sh', '-c', 'git show origin/main:f; cat f')
        self.assertEqual(p.stdout, 'two\nthree\n')
        self.assertNotIn('full bundle', p.stderr)

    def test_an_instance_without_the_last_head_gets_the_full_bundle(self):
        a = self.lane('lane-a')
        self.mremote(a)
        iid = (self.home / '.cache/orchestrate/remote/lane-a.light-x86_64.id').read_text().strip()
        subprocess.run(['rm', '-rf', str(self.work(iid, 'lane-a'))], check=True)
        self.commit(a, 'two\n')
        p = self.mremote(a)
        self.assertEqual(p.stdout, 'two\n')
        self.assertIn('shipping the full bundle', p.stderr)
        self.assertNotIn('NEED-FULL', p.stdout + p.stderr)
        self.assertEqual(len(self.uploads('.thin.bundle')), 1)
        self.assertEqual(len([u for u in self.uploads('.bundle') if not u.endswith('.thin.bundle')]), 2)

    # --- the pool -----------------------------------------------------------------------------------------------
    def test_a_lane_reclaims_another_lanes_pool_instance_unused_for_the_reclaim_time(self):
        self.lane('lane-a')
        b = self.lane('lane-b')
        self.instances(**{'i-a': self.pool_instance('lane-a', 30)}, **{f'i-p{n}': self.pool_instance(f'lane-a', 1, 'running') for n in range(7)})
        p = self.mremote(b, MREMOTE_VARIANTS='0')
        self.assertIn('claimed pool i-a for lane-b (from lane-a)', p.stderr)
        self.assertEqual(self.read('instances.json')['i-a']['tags']['Lane'], 'lane-b')
        self.assertNotIn('run-instances', (self.aws / 'calls.log').read_text())

    def test_a_recently_used_pool_instance_is_left_to_its_lane(self):
        self.lane('lane-a')
        b = self.lane('lane-b')
        self.instances(**{'i-a': self.pool_instance('lane-a', 5)})
        p = self.mremote(b, MREMOTE_POOL_SIZE='1', MREMOTE_VARIANTS='0')
        self.assertEqual(self.read('instances.json')['i-a']['tags']['Lane'], 'lane-a')
        self.assertIn('launched spot overflow', p.stderr)

    def test_lane_dirs_stay_on_an_instance_until_the_disk_runs_short(self):
        a = self.lane('lane-a')
        b = self.lane('lane-b')
        self.mremote(a)
        iid = (self.home / '.cache/orchestrate/remote/lane-a.light-x86_64.id').read_text().strip()
        # lane-a's instance goes back to the pool, unused for 30 minutes; lane-b takes it, lane-a's dir stays.
        inst = self.read('instances.json')
        inst[iid].update(state='stopped')
        inst[iid]['tags']['Used'] = str(int(time.time()) - 1800)
        (self.aws / 'instances.json').write_text(json.dumps(inst))
        self.mremote(b)
        self.assertTrue(self.work(iid, 'lane-a').is_dir())
        self.assertTrue(self.work(iid, 'lane-b').is_dir())
        # With less free disk than MREMOTE_WORK_FREE_GB, the least recently used lane's dir goes; the running one stays.
        p = self.mremote(b, MREMOTE_WORK_FREE_GB='100000000')
        self.assertFalse(self.work(iid, 'lane-a').exists())
        self.assertTrue(self.work(iid, 'lane-b').is_dir())
        self.assertIn('evicted', p.stderr)

    # --- on-demand rather than local ----------------------------------------------------------------------------
    def test_on_demand_when_spot_has_no_capacity(self):
        a = self.lane('lane-a')
        self.conf(spot_fail=True)
        p = self.mremote(a, MREMOTE_POOL_SIZE='0', MREMOTE_VARIANTS='0')
        self.assertIn('launched on-demand overflow', p.stderr)
        inst = list(self.read('instances.json').values())[0]
        self.assertEqual((inst['spot'], inst['tags']['Pool'], inst['shutdown']), (False, '0', 'terminate'))

    def test_an_instance_that_dies_under_the_run_is_replaced_by_on_demand_once(self):
        a = self.lane('lane-a')
        self.conf(send=[{'die': True}])
        p = self.mremote(a, MREMOTE_POOL_SIZE='0')
        self.assertEqual(p.stdout, 'one\n')
        self.assertIn('running it again on an on-demand instance', p.stderr)
        self.assertFalse(list(self.read('instances.json').values())[-1]['spot'])
        self.conf(send=[{'die': True}, {'die': True}])
        p = self.mremote(a, rc=75, MREMOTE_POOL_SIZE='0')
        self.assertIn('mremote: AWS unavailable: the run\'s instance died twice', p.stderr)

    def test_unusable_aws_exits_75_with_one_reason(self):
        a = self.lane('lane-a')
        self.conf(sts_fail=True)
        p = self.mremote(a, rc=75)
        self.assertTrue(p.stderr.strip().splitlines()[-1].startswith('mremote: AWS unavailable: no working credentials'), p.stderr)
        self.assertEqual(self.uploads('.bundle'), [])

    # --- the image ----------------------------------------------------------------------------------------------
    def test_the_baked_image_is_booted_when_available(self):
        a = self.lane('lane-a')
        self.conf(ami={'id': 'ami-baked', 'state': 'available', 'size': 120})
        self.mremote(a, MREMOTE_AMI='ami-baked')
        inst = list(self.read('instances.json').values())[0]
        self.assertEqual((inst['image'], inst['disk']), ('ami-baked', 120))

    def test_a_missing_baked_image_falls_back_to_stock(self):
        a = self.lane('lane-a')
        p = self.mremote(a, MREMOTE_AMI='ami-gone')
        self.assertIn('MREMOTE_AMI ami-gone is not available', p.stderr)
        inst = list(self.read('instances.json').values())[0]
        self.assertTrue(inst['image'].startswith('resolve:ssm:'))
        self.assertEqual(inst['disk'], 40)   # a light instance

    # --- build outputs ------------------------------------------------------------------------------------------
    def test_pull_brings_directories_back_replacing_stale_ones(self):
        a = self.lane('lane-a')
        (a / 'dist').mkdir()
        (a / 'dist/stale.js').write_text('old')
        (a / '.gitignore').write_text('dist/\ntarget/\n')
        build = 'mkdir -p dist target/release && echo new > dist/app.js && echo bin > target/release/tool'
        p = self.mremote(a, 'sh', '-c', build, MREMOTE_PULL='dist/ target/release/tool missing')
        self.assertIn('pulled back: dist target/release/tool', p.stderr)
        self.assertEqual((a / 'dist/app.js').read_text(), 'new\n')
        self.assertFalse((a / 'dist/stale.js').exists())
        self.assertEqual((a / 'target/release/tool').read_text(), 'bin\n')

    def test_pull_over_the_size_limit_is_refused(self):
        a = self.lane('lane-a')
        p = self.mremote(a, 'sh', '-c', 'mkdir -p out && head -c 2000000 /dev/zero > out/big', MREMOTE_PULL='out', MREMOTE_PULL_MAX_MB='1')
        self.assertIn('not pulling back MREMOTE_PULL: 2 MB is over MREMOTE_PULL_MAX_MB=1', p.stderr)
        self.assertFalse((a / 'out').exists())

    def test_pull_refuses_paths_outside_the_worktree(self):
        a = self.lane('lane-a')
        for bad in ('../x', '/etc', 'a/../../b', '.', 'dist/*'):
            p = self.mremote(a, rc=2, MREMOTE_PULL=bad)
            self.assertIn('must be relative to the worktree root', p.stderr)

    # --- variants (2026-12-09) ----------------------------------------------------------------------------------
    def vinstance(self, variant='light', arch='x86_64', state='stopped', lane='', used_ago_min=60, spot=True, fallback=None,
                  itype='c7i.2xlarge'):
        tags = {'Purpose': 'orchestrate-heavy', 'Pool': '1', 'Variant': variant, 'Arch': arch, 'Lane': lane,
                'Used': str(int(time.time()) - used_ago_min * 60)}
        if fallback:
            tags['Fallback'] = fallback
        return {'state': state, 'tags': tags, 'spot': spot, 'type': itype, 'sir': 'sir-x' if spot else None,
                'market': {'MarketType': 'spot', 'SpotOptions': {'SpotInstanceType': 'persistent'}} if spot else {}}

    def launched(self):
        return [line for line in (self.aws / 'calls.log').read_text().splitlines() if line.startswith('ec2 run-instances')]

    def env_file(self, extra):
        (self.home / '.config/orchestrate/mremote.env').write_text('MREMOTE_BUCKET=b\nMREMOTE_PROFILE_NAME=p\nMREMOTE_SG=sg\n' + extra)

    def test_each_variant_launches_its_type_disk_and_tags_as_persistent_spot_that_stops(self):
        a = self.lane('lane-a')
        self.env_file('MREMOTE_HEAVY_DISK_GB=90\n')
        want = {('light', 'x86_64'): ('c7i.2xlarge', 40), ('heavy', 'x86_64'): ('c7i.4xlarge', 90),
                ('docker', 'x86_64'): ('m7i.2xlarge', 100), ('light', 'arm64'): ('c8g.2xlarge', 40),
                ('heavy', 'arm64'): ('c8g.4xlarge', 90)}
        for (v, arch), (itype, disk) in want.items():
            p = self.mremote(a, MREMOTE_VARIANT=v, MREMOTE_ARCH=arch)
            iid = (self.home / f'.cache/orchestrate/remote/lane-a.{v}-{arch}.id').read_text().strip()
            inst = self.read('instances.json')[iid]
            self.assertEqual((inst['type'], inst['disk'], inst['shutdown']), (itype, disk, 'stop'), p.stderr)
            self.assertEqual(inst['market'], {'MarketType': 'spot', 'SpotOptions': {'SpotInstanceType': 'persistent', 'InstanceInterruptionBehavior': 'stop'}})
            self.assertEqual({k: inst['tags'][k] for k in ('Purpose', 'Variant', 'Arch', 'Pool')},
                             {'Purpose': 'orchestrate-heavy', 'Variant': v, 'Arch': arch, 'Pool': '1'})
            self.assertEqual(inst['image'].endswith('-arm64'), arch == 'arm64')
            # The idle watchdog stops it after 3 minutes; only the docker variant keeps its images and volumes.
            self.assertIn('IDLE_MIN=3 HARD_MIN=60 PRUNE=%d' % (v != 'docker'), inst['userdata'])
            self.assertIn('shutdown -h now', inst['userdata'])
            self.assertIn('docker-compose-linux-$(uname -m)', inst['userdata'])
        self.assertEqual(len(self.launched()), 5)   # one per variant/arch: none reused another's
        p = self.mremote(a, rc=2, MREMOTE_VARIANT='docker', MREMOTE_ARCH='arm64')
        self.assertIn('the docker variant is x86_64 only', p.stderr)
        p = self.mremote(a, rc=2, MREMOTE_VARIANT='huge')
        self.assertIn('must be light, heavy or docker', p.stderr)

    def test_variant_overrides_from_mremote_env(self):
        a = self.lane('lane-a')
        self.env_file('MREMOTE_LIGHT_TYPE=c7i.xlarge\nMREMOTE_LIGHT_DISK_GB=30\nMREMOTE_AMI_ARM64=ami-arm\n')
        self.conf(ami={'id': 'ami-arm', 'state': 'available', 'size': 20})
        self.mremote(a)
        self.mremote(a, MREMOTE_ARCH='arm64')
        x86, arm = self.read('instances.json').values()
        self.assertEqual((x86['type'], x86['disk'], x86['image'][:12]), ('c7i.xlarge', 30, 'resolve:ssm:'))
        self.assertEqual((arm['type'], arm['image']), ('c8g.2xlarge', 'ami-arm'))

    def test_a_lane_restarts_its_own_stopped_instance_then_another_idle_one_never_legacy(self):
        a = self.lane('lane-a')
        self.mremote(a)
        iid = (self.home / '.cache/orchestrate/remote/lane-a.light-x86_64.id').read_text().strip()
        inst = self.read('instances.json')
        inst[iid]['state'] = 'stopped'
        (self.aws / 'instances.json').write_text(json.dumps(inst))
        self.mremote(a)
        self.assertEqual(self.read('instances.json')[iid]['state'], 'running')
        self.assertEqual(len(self.launched()), 1)
        # Another lane: an idle stopped light/x86_64 one is started; legacy, other variants and arm64 are never taken.
        b = self.lane('lane-b')
        legacy = self.pool_instance('', 600)
        legacy['tags']['Variant'] = 'legacy'
        self.instances(**{'i-legacy': legacy, 'i-old': self.pool_instance('', 600),
                          'i-heavy': self.vinstance('heavy', itype='c7i.4xlarge'),
                          'i-arm': self.vinstance(arch='arm64', itype='c8g.2xlarge'), 'i-light': self.vinstance()})
        p = self.mremote(b)
        self.assertIn('claimed light/x86_64 i-light for lane-b', p.stderr)
        self.assertEqual({k: v['state'] for k, v in self.read('instances.json').items()},
                         {'i-legacy': 'stopped', 'i-old': 'stopped', 'i-heavy': 'stopped', 'i-arm': 'stopped', 'i-light': 'running'})
        # Only legacy and other variants stopped: a new one is launched rather than taking them.
        c = self.lane('lane-c')
        p = self.mremote(c)
        self.assertIn('launched spot light/x86_64', p.stderr)
        self.assertEqual(self.read('instances.json')['i-legacy']['state'], 'stopped')

    def test_a_stopped_instance_that_will_not_start_gives_way_to_a_new_spot_one(self):
        a = self.lane('lane-a')
        self.instances(**{'i-light': self.vinstance()})
        self.conf(start_fail_ids=['i-light'])
        p = self.mremote(a)
        self.assertIn('i-light did not start', p.stderr)
        self.assertIn('launched spot light/x86_64', p.stderr)

    def test_on_demand_fallback_when_spot_has_no_capacity_capped_fleet_wide(self):
        a = self.lane('lane-a')
        self.conf(spot_fail=True)
        # A stopped on-demand fallback of the variant/arch is started before a new on-demand one is launched.
        self.instances(**{'i-fb': self.vinstance('heavy', spot=False, fallback='ondemand', itype='c7i.4xlarge'),
                          'i-fb-light': self.vinstance(spot=False, fallback='ondemand')})
        p = self.mremote(a, MREMOTE_VARIANT='heavy')
        self.assertIn('claimed heavy/x86_64 i-fb for lane-a', p.stderr)
        self.assertTrue(all('--instance-market-options' in line for line in self.launched()))
        # None stopped: a new on-demand one, tagged as a fallback, that also stops when idle.
        self.instances()
        p = self.mremote(a, MREMOTE_VARIANT='heavy')
        inst = list(self.read('instances.json').values())[-1]
        self.assertIn('launched ondemand heavy/x86_64', p.stderr)
        self.assertEqual((inst['spot'], inst['shutdown'], inst['tags']['Fallback']), (False, 'stop', 'ondemand'))
        # At MREMOTE_ONDEMAND_MAX running on-demand instances (any variant, legacy too): none more; it waits, then 75.
        b = self.lane('lane-b')
        self.instances(**{'i-od': self.pool_instance('x', 1, 'running')})
        p = self.mremote(b, rc=75, MREMOTE_ONDEMAND_MAX='1', MREMOTE_CAP_WAIT_MIN='0')
        self.assertIn('on-demand cap of 1 running', p.stderr)
        self.assertIn('mremote: AWS unavailable:', p.stderr)
        self.assertEqual(len(self.read('instances.json')), 1)

    def test_at_the_variant_max_a_stopped_one_of_a_busy_lane_is_taken_else_it_waits(self):
        self.lane('lane-a')
        b = self.lane('lane-b')
        self.instances(**{'i-a': self.vinstance(lane='lane-a', used_ago_min=1),
                          'i-r': self.vinstance(state='running', lane='lane-a')})
        p = self.mremote(b, MREMOTE_LIGHT_MAX='2')
        self.assertIn('claimed light/x86_64 i-a for lane-b (from lane-a)', p.stderr)
        c = self.lane('lane-c')
        p = self.mremote(c, rc=75, MREMOTE_LIGHT_MAX='2', MREMOTE_CAP_WAIT_MIN='0')
        self.assertIn('light is at its max of 2 instances', p.stderr)

    def test_gc_terminates_stopped_instances_beyond_the_warm_pool_cancelling_spot_requests_first(self):
        old = 48 * 60
        self.instances(**{'i-keep': self.vinstance(used_ago_min=30), 'i-old1': self.vinstance(used_ago_min=old),
                          'i-old2': self.vinstance(used_ago_min=old + 10), 'i-recent': self.vinstance(used_ago_min=60),
                          'i-run': self.vinstance(state='running', used_ago_min=old),
                          'i-fb1': self.vinstance('heavy', spot=False, fallback='ondemand', used_ago_min=old),
                          'i-fb2': self.vinstance('heavy', spot=False, fallback='ondemand', used_ago_min=old),
                          'i-fb3': self.vinstance('heavy', spot=False, fallback='ondemand', used_ago_min=old + 10),
                          'i-legacy': self.pool_instance('', old)})
        inst = self.read('instances.json')
        inst['i-old1']['sir'], inst['i-old2']['sir'] = 'sir-1', 'sir-2'
        (self.aws / 'instances.json').write_text(json.dumps(inst))
        p = subprocess.run([str(BIN / 'mremote'), '--gc'], cwd=self.root, env={**self.env, 'MREMOTE_LIGHT_POOL': '2'},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        inst = self.read('instances.json')
        self.assertEqual({k: v['state'] for k, v in inst.items()},
                         {'i-keep': 'stopped', 'i-old1': 'terminated', 'i-old2': 'terminated', 'i-recent': 'stopped',
                          'i-run': 'running', 'i-fb1': 'stopped', 'i-fb2': 'stopped', 'i-fb3': 'terminated',
                          'i-legacy': 'stopped'}, p.stderr)
        self.assertFalse(any(v.get('relaunches') for v in inst.values()))
        self.assertEqual(sorted(self.read('cancelled.json')), ['sir-1', 'sir-2'])
        calls = (self.aws / 'calls.log').read_text().splitlines()
        for sir, iid in (('sir-1', 'i-old1'), ('sir-2', 'i-old2')):
            self.assertLess(calls.index(f'ec2 cancel-spot-instance-requests --spot-instance-request-ids {sir}'),
                            calls.index(f'ec2 terminate-instances --instance-ids {iid}'))
        self.assertEqual(inst['i-legacy']['tags']['Variant'], 'legacy')   # untagged: legacy from now on

    def test_gc_holds_pools_to_size_within_an_hour_and_retires_legacy(self):
        # 2026-12-10 (t35): overflow kept stopped for 24 h piled up 2.8 TB of EBS. Now: beyond the warm pool, gone
        # after 60 min stopped; arm64 pools are 0 until a repo passes its arm pilot; stopped legacy instances terminate.
        legacy = self.vinstance(used_ago_min=10); legacy['tags']['Variant'] = 'legacy'
        self.instances(**{'i-keep': self.vinstance(used_ago_min=5), 'i-over': self.vinstance(used_ago_min=90),
                          'i-fresh': self.vinstance(used_ago_min=20),
                          'i-arm': self.vinstance(arch='arm64', used_ago_min=90), 'i-legacy': legacy})
        p = subprocess.run([str(BIN / 'mremote'), '--gc'], cwd=self.root, env={**self.env, 'MREMOTE_LIGHT_POOL': '1'},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        st = {k: v['state'] for k, v in self.read('instances.json').items()}
        self.assertEqual(st, {'i-keep': 'stopped', 'i-over': 'terminated', 'i-fresh': 'stopped',
                              'i-arm': 'terminated', 'i-legacy': 'terminated'}, p.stderr)

    def test_variants_off_is_the_single_c7i_4xlarge_pool(self):
        a = self.lane('lane-a')
        self.instances(**{'i-light': self.vinstance()})
        p = self.mremote(a, MREMOTE_VARIANTS='0')
        inst = self.read('instances.json')
        self.assertEqual(inst['i-light']['state'], 'stopped')
        new = [v for k, v in inst.items() if k != 'i-light'][0]
        self.assertEqual((new['type'], new['disk'], new['spot'], new['tags']['Pool'], new['tags'].get('Variant')),
                         ('c7i.4xlarge', 80, False, '1', None))
        self.assertIn('IDLE_MIN=5 HARD_MIN=60 PRUNE=1', new['userdata'])
        self.assertTrue((self.home / '.cache/orchestrate/remote/lane-a.id').exists())
        self.assertIn('launched pool', p.stderr)
        self.assertRegex(p.stderr.strip().splitlines()[-1], r'^mremote: usage .* variant legacy arch x86_64 type c7i\.4xlarge$')

    def test_every_run_ends_with_the_usage_line(self):
        a = self.lane('lane-a')
        p = self.mremote(a, 'sh', '-c', 'echo out; echo err >&2; exit 3', rc=3, MREMOTE_VARIANT='heavy')
        lines = p.stderr.strip().splitlines()
        self.assertRegex(lines[-1], r'^mremote: usage peak-mem \d+\.\d/\d+\.\d cpu-p95 \d+% variant heavy arch x86_64 type c7i\.4xlarge$')
        self.assertIn('err', lines)
        self.assertNotIn('MREMOTE-USAGE', p.stdout + p.stderr)
        self.assertEqual(p.stdout, 'out\n')
        # The run script writes the instance's settings and, with variants on, upgrades an older watchdog.
        run = self.read('cmd-1.params.json')['commands'][0]
        script = base64.b64decode(re.search(r'echo (\S+) \| base64 -d', run).group(1)).decode()
        self.assertIn("printf 'IDLE_MIN=%s\\nHARD_MIN=%s\\nPRUNE=%s\\n' 3 60 1 > /etc/mremote.env", script)
        self.assertIn('mremote-watchdog v2', script)
        self.assertIn('growpart', script)


if __name__ == '__main__':
    unittest.main()
