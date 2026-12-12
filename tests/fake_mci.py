#!/usr/bin/env python3
"""Stateful stand-ins for `gh api` (Actions runs, jobs, JIT runners) and `aws ec2` for mci (tests/test_mci.py).

Usage: fake_mci.py gh <args…> | fake_mci.py aws <args…>. State lives in $FAKEMCI: github.json (repo → private, runs,
jobs per run, runners), instances.json (id → state, tags, type, market, launched, userdata), config.json (what to
fail), calls.log (one line per call: the argv only; user-data arrives through a pipe and is kept in instances.json).
"""
import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path

D = Path(os.environ['FAKEMCI'])


def load(name, default):
    f = D / name
    return json.loads(f.read_text()) if f.exists() else default


def save(name, data):
    (D / name).write_text(json.dumps(data, indent=1))


def opt(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def gh(args):
    """`gh api -i [-H 'If-None-Match: E'] path` answers with headers (ETag: a hash of the body; X-Ratelimit-Remaining
    from config 'remaining', default 4000) and a 304 (exit 1, as gh does) when the ETag still matches."""
    assert args[0] == 'api', args
    if '-i' not in args:
        return gh_plain(args)
    inm = opt(args, '-H', '')
    path = [a for a in args[1:] if not a.startswith('-') and a != inm][0]
    out = io.StringIO()
    real = sys.stdout
    sys.stdout = out
    try:
        rc = gh_plain(['api', path])
    finally:
        sys.stdout = real
    body = out.getvalue()
    etag = '"' + hashlib.sha1(body.encode()).hexdigest() + '"'
    rem = load('config.json', {}).get('remaining', 4000)
    with open(D / 'responses.log', 'a') as f:
        if rc == 0 and inm.replace('W/', '') == f'If-None-Match: {etag}':
            f.write(f'304 {path}\n')
            print(f'HTTP/2.0 304 Not Modified\r\nEtag: {etag}\r\nX-Ratelimit-Remaining: {rem}\r\n\r\n', end='')
            print('gh: HTTP 304', file=sys.stderr)
            return 1
        f.write(f'{200 if rc == 0 else 404} {path}\n')
    if rc != 0:
        print('HTTP/2.0 404 Not Found\r\n\r\n{"message": "Not Found"}', end='')
        return 1
    print(f'HTTP/2.0 200 OK\r\nEtag: W/{etag}\r\nX-Ratelimit-Remaining: {rem}\r\n\r\n{body}', end='')
    return 0


def gh_plain(args):
    method = opt(args, '-X', 'GET')
    path = [a for a in args[1:] if not a.startswith('-') and a != method][0]
    path, _, query = path.partition('?')
    g = load('github.json', {})
    conf = load('config.json', {})
    if path == 'repos/actions/runner/releases/latest':
        print(json.dumps({'tag_name': 'v2.339.0', 'body': '- actions-runner-linux-x64-2.339.0.tar.gz <!-- BEGIN SHA linux-x64 -->'
                          + 'ab' * 32 + '<!-- END SHA linux-x64 -->', 'assets': []}))
        return 0
    m = re.match(r'repos/([^/]+/[^/]+)(/.*)?$', path)
    repo, rest = m.group(1), m.group(2) or ''
    r = g.get(repo)
    if r is None:
        print('gh: Not Found (HTTP 404)', file=sys.stderr)
        return 1
    if rest == '':
        print(json.dumps({'private': r.get('private', True)}))
        return 0
    if rest == '/actions/runs':
        print(json.dumps({'workflow_runs': r.get('runs', [])}))
        return 0
    m = re.match(r'/actions/runs/(\d+)/jobs$', rest)
    if m:
        print(json.dumps({'jobs': r.get('jobs', {}).get(m.group(1), [])}))
        return 0
    m = re.match(r'/actions/jobs/(\d+)$', rest)
    if m:
        for js in r.get('jobs', {}).values():
            for j in js:
                if str(j['id']) == m.group(1):
                    print(json.dumps(j))
                    return 0
        return 1
    if rest == '/actions/runners/generate-jitconfig' and method == 'POST':
        if conf.get('jit_fail'):
            print('gh: Resource not accessible by integration (HTTP 403)', file=sys.stderr)
            return 1
        body = json.loads(sys.stdin.read())
        n = g.setdefault('_next_runner', 1)
        g['_next_runner'] = n + 1
        runner = {'id': n, 'name': body['name'], 'status': 'offline', 'busy': False, 'labels': body['labels'],
                  'group': body['runner_group_id']}
        r.setdefault('runners', []).append(runner)
        save('github.json', g)
        print(json.dumps({'runner': runner, 'encoded_jit_config': f'JITSECRET{n:04d}abcdef'}))
        return 0
    if rest == '/actions/runners':
        print(json.dumps({'total_count': len(r.get('runners', [])), 'runners': r.get('runners', [])}))
        return 0
    m = re.match(r'/actions/runners/(\d+)$', rest)
    if m and method == 'DELETE':
        r['runners'] = [x for x in r.get('runners', []) if str(x['id']) != m.group(1)]
        g.setdefault('_deleted', []).append(int(m.group(1)))
        save('github.json', g)
        return 0
    print(f'gh: unknown {method} {path}', file=sys.stderr)
    return 1


def aws(args):
    insts = load('instances.json', {})
    conf = load('config.json', {})
    svc, op = args[0], args[1]
    assert svc == 'ec2', args
    if op == 'describe-instances':
        ids = opt(args, '--instance-ids')
        if ids:
            print(insts.get(ids, {}).get('state', 'terminated'))
            return 0
        f = ' '.join(args)
        pm = re.search(r'Name=tag:Purpose,Values=(\S+)', f)
        res = []
        for iid, x in insts.items():
            if x['state'] not in ('pending', 'running'):
                continue
            if pm and x['tags'].get('Purpose') != pm.group(1):
                continue
            i = {'InstanceId': iid, 'State': {'Name': x['state']}, 'InstanceType': x['type'],
                 'LaunchTime': x.get('launched', '2026-12-11T00:00:00+00:00'),
                 'Tags': [{'Key': k, 'Value': v} for k, v in x['tags'].items()],
                 'CpuOptions': {'CoreCount': x.get('vcpu', 4) // 2, 'ThreadsPerCore': 2}}
            if x.get('market') == 'spot':
                i['InstanceLifecycle'] = 'spot'
                i['SpotInstanceRequestId'] = f'sir-{iid}'
            res.append(i)
        print(json.dumps({'Reservations': [{'Instances': res}]}))
        return 0
    if op == 'run-instances':
        spot = '--instance-market-options' in args
        if (spot and conf.get('spot_fail')) or (not spot and conf.get('ondemand_fail')):
            print('An error occurred (InsufficientInstanceCapacity) when calling the RunInstances operation', file=sys.stderr)
            return 254
        ud = opt(args, '--user-data')
        assert ud.startswith('file:///dev/fd/'), ud   # through a pipe, never a file on disk
        userdata = open(ud[len('file://'):]).read()
        spec = opt(args, '--tag-specifications')
        tags = dict(re.findall(r'\{Key=([^,]*),Value=([^}]*)\}', spec))
        iid = f'i-{len(insts) + 100:04d}'
        insts[iid] = {'state': 'running', 'tags': tags, 'type': opt(args, '--instance-type'),
                      'market': 'spot' if spot else 'ondemand', 'image': opt(args, '--image-id'),
                      'userdata': userdata, 'profile': opt(args, '--iam-instance-profile'),
                      'shutdown': opt(args, '--instance-initiated-shutdown-behavior'),
                      'disk': json.loads(opt(args, '--block-device-mappings'))[0]['Ebs']['VolumeSize'],
                      'launched': conf.get('launch_time', '2099-01-01T00:00:00+00:00')}
        save('instances.json', insts)
        print(iid)
        return 0
    if op == 'terminate-instances':
        iid = opt(args, '--instance-ids')
        insts[iid]['state'] = 'terminated'
        save('instances.json', insts)
        return 0
    if op == 'describe-images':
        ami = conf.get('ami')
        print(ami['state'] if ami and opt(args, '--image-ids') == ami['id'] else 'None')
        return 0
    return 0


def main(argv):
    with open(D / 'calls.log', 'a') as f:
        f.write(' '.join(argv) + '\n')
    return gh(argv[1:]) if argv[0] == 'gh' else aws([a for a in argv[1:]])


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
