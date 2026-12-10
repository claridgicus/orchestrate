#!/usr/bin/env python3
"""A stateful stand-in for the `aws` CLI, enough of EC2, SSM and S3 for mremote (tests/test_mremote_pool.py).

State lives in $FAKEAWS: instances.json (id → state and tags), config.json (what to fail, the queued send-command
outcomes), calls.log (one line per call), bucket/ (S3), inst/<id>/ (each instance's disk: work/ and tmp/).
send-command runs the shipped work script for real on the instance's disk (/work and /tmp rewritten), so what the
instance ends up with is what mremote's script really does.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

D = Path(os.environ['FAKEAWS'])
BUCKET = D / 'bucket'


def load(name, default):
    f = D / name
    return json.loads(f.read_text()) if f.exists() else default


def save(name, data):
    (D / name).write_text(json.dumps(data, indent=1))


def opt(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def s3path(url):
    return BUCKET / url.split('/', 3)[3]


def main(argv):
    args = []
    i = 0
    while i < len(argv):
        if argv[i] in ('--profile', '--region'):
            i += 2
            continue
        args.append(argv[i])
        i += 1
    with open(D / 'calls.log', 'a') as f:
        f.write(' '.join(args) + '\n')
    conf = load('config.json', {})
    insts = load('instances.json', {})
    svc, op = args[0], args[1] if len(args) > 1 else ''

    if svc == 'sts':
        if conf.get('sts_fail'):
            print('Unable to locate credentials', file=sys.stderr)
            return 255
        print('123456789012')
        return 0
    if svc == 's3api' and op == 'head-bucket':
        return 254 if conf.get('bucket_fail') else 0
    if svc == 's3api' and op == 'head-object':
        return 0 if (BUCKET / opt(args, '--key')).exists() else 254
    if svc == 's3' and op == 'cp':
        pos = [a for a in args[2:] if not a.startswith('--')]
        src, dst = pos[0], pos[1]
        if src.startswith('s3://'):
            src = s3path(src)
            if not Path(src).exists():
                return 1
        if dst == '-':
            sys.stdout.write(Path(src).read_text())
            return 0
        if dst.startswith('s3://'):
            dst = s3path(dst)
            with open(D / 'uploads.log', 'a') as f:
                f.write(str(Path(dst).relative_to(BUCKET)) + '\n')
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        return 0

    if svc == 'ec2':
        if op == 'describe-instances':
            ids = opt(args, '--instance-ids')
            if ids:
                x = insts.get(ids, {})
                q = opt(args, '--query', '')
                if 'InstanceType' in q:
                    print(x.get('type', 'None'))
                elif 'SpotInstanceRequestId' in q:
                    print(x.get('sir', 'None'))
                else:
                    print(x.get('state', 'terminated'))
                return 0
            purpose = re.search(r'Name=tag:Purpose,Values=(\S+)', ' '.join(args)).group(1)
            for iid, x in insts.items():
                if x['state'] == 'terminated' or x['tags'].get('Purpose') != purpose:
                    continue
                t = x['tags']
                print('\t'.join([iid, x['state'], t.get('Pool', 'None'), t.get('Lane') or 'None',   # the query drops an empty Lane
                                 x.get('launched', '2026-12-06T00:00:00+00:00'), t.get('Used', 'None'),
                                 t.get('Variant', 'None'), t.get('Arch', 'None'), 'spot' if x.get('spot') else 'None',
                                 t.get('Fallback', 'None'), x.get('type', 'None')]))
            return 0
        if op == 'create-tags':
            iid = opt(args, '--resources')
            tags = args[args.index('--tags') + 1:]
            for t in tags:
                m = re.match(r'Key=([^,]*),Value=(.*)', t)
                if m:
                    insts[iid]['tags'][m.group(1)] = m.group(2)
            save('instances.json', insts)
            return 0
        if op in ('start-instances', 'stop-instances', 'terminate-instances'):
            iid = opt(args, '--instance-ids')
            if op == 'start-instances' and (conf.get('start_fail') or iid in conf.get('start_fail_ids', [])):
                print('InsufficientInstanceCapacity', file=sys.stderr)
                return 254
            if op == 'terminate-instances' and insts[iid].get('sir') and insts[iid].get('market', {}).get('SpotOptions', {}).get('SpotInstanceType') == 'persistent' \
                    and insts[iid]['sir'] not in load('cancelled.json', []):
                insts[iid]['relaunches'] = True   # a persistent request whose instance went: EC2 would launch another
            insts[iid]['state'] = {'start-instances': 'running', 'stop-instances': 'stopped',
                                   'terminate-instances': 'terminated'}[op]
            save('instances.json', insts)
            return 0
        if op == 'wait':
            return 0
        if op == 'describe-images':
            ami = conf.get('ami')
            if ami and opt(args, '--image-ids') == ami['id']:
                print(f"{ami['state']}\t{ami['size']}")
            else:
                print('None\tNone')
            return 0
        if op == 'cancel-spot-instance-requests':
            c = load('cancelled.json', [])
            c.append(opt(args, '--spot-instance-request-ids'))
            save('cancelled.json', c)
            return 0
        if op == 'describe-spot-instance-requests':
            sir = opt(args, '--spot-instance-request-ids')
            print(next((x.get('market', {}).get('SpotOptions', {}).get('SpotInstanceType', 'one-time')
                        for x in insts.values() if x.get('sir') == sir), 'None'))
            return 0
        if op == 'run-instances':
            spot = '--instance-market-options' in args
            if (spot and conf.get('spot_fail')) or (not spot and conf.get('ondemand_fail')):
                print('An error occurred (InsufficientInstanceCapacity) when calling the RunInstances operation', file=sys.stderr)
                return 254
            spec = opt(args, '--tag-specifications')
            tags = dict(re.findall(r'\{Key=([^,]*),Value=([^}]*)\}', spec))
            iid = f'i-{len(insts) + 100}'
            insts[iid] = {'state': 'running', 'tags': tags, 'spot': spot, 'image': opt(args, '--image-id'),
                          'market': json.loads(opt(args, '--instance-market-options', '{}')),
                          'sir': f'sir-{iid}' if spot else None,
                          'userdata': Path(opt(args, '--user-data')[len('file://'):]).read_text(),
                          'type': opt(args, '--instance-type'),
                          'disk': json.loads(opt(args, '--block-device-mappings'))[0]['Ebs']['VolumeSize'],
                          'shutdown': opt(args, '--instance-initiated-shutdown-behavior')}
            save('instances.json', insts)
            print(iid)
            return 0
        return 0

    if svc == 'ssm':
        if op == 'describe-instance-information':
            iid = re.search(r'Values=(\S+)', opt(args, '--filters')).group(1)
            print('Online' if insts.get(iid, {}).get('state') == 'running' else 'None')
            return 0
        if op == 'send-command':
            iid = opt(args, '--instance-ids')
            if insts.get(iid, {}).get('state') != 'running':
                print('InvalidInstanceId: not in a valid state', file=sys.stderr)
                return 254
            queue = conf.get('send', [])
            outcome = queue.pop(0) if queue else {}
            conf['send'] = queue
            save('config.json', conf)
            cmds = load('commands.json', {})
            cid = f'cmd-{len(cmds) + 1}'
            params = json.loads(opt(args, '--parameters'))
            (D / f'{cid}.params.json').write_text(json.dumps(params))
            prefix = opt(args, '--output-s3-key-prefix')
            if outcome.get('die'):
                insts[iid]['state'] = 'stopped'
                save('instances.json', insts)
                cmds[cid] = {'status': 'Failed', 'rc': '-1'}
                save('commands.json', cmds)
                print(cid)
                return 0
            run = base64.b64decode(re.search(r'echo (\S+) \| base64 -d', params['commands'][0]).group(1)).decode()
            work = base64.b64decode(re.search(r'echo (\S+) \| base64 -d > /tmp/mremote-work.sh', run).group(1)).decode()
            disk = D / 'inst' / iid
            (disk / 'work').mkdir(parents=True, exist_ok=True)
            (disk / 'tmp').mkdir(parents=True, exist_ok=True)
            work = work.replace('/tmp/', str(disk / 'tmp') + '/').replace('/work', str(disk / 'work'))
            (D / f'{cid}.work.sh').write_text(work)
            p = subprocess.run(['bash', str(D / f'{cid}.work.sh')], capture_output=True, text=True,
                               cwd=str(disk), env={**os.environ, 'HOME': str(disk)})
            out = BUCKET / prefix / cid / iid / 'awsrunShellScript/0.awsrunShellScript'
            out.mkdir(parents=True, exist_ok=True)
            (out / 'stdout').write_text(p.stdout)
            (out / 'stderr').write_text(p.stderr)
            cmds[cid] = {'status': 'Success' if p.returncode == 0 else 'Failed', 'rc': str(p.returncode)}
            save('commands.json', cmds)
            print(cid)
            return 0
        if op == 'get-command-invocation':
            c = load('commands.json', {})[opt(args, '--command-id')]
            print(c['status'] if opt(args, '--query') == 'Status' else c['rc'])
            return 0
        return 0
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
