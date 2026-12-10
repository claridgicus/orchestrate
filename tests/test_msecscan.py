"""msecscan: parsers, fingerprints, redaction, new/resolved/suppressed, reporting and scheduling, with fake scanners."""
import json
import os
from importlib.machinery import SourceFileLoader
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

BIN = Path(__file__).resolve().parents[1] / 'bin'
SECRET = 'AKIAIOSFODNN7EXAMPLESECRETVALUE1234567890abcd'

GITLEAKS = [{'RuleID': 'aws-access-token', 'Description': 'AWS access token', 'File': 'config/prod.env', 'StartLine': 3,
             'Commit': 'abc123def4567890', 'Author': 'dev', 'Secret': SECRET, 'Match': f'AWS_KEY={SECRET}'}]
OSV = {'results': [{'source': {'path': '/src/package-lock.json'}, 'packages': [{
    'package': {'name': 'lodash', 'version': '4.17.15'},
    'vulnerabilities': [{'id': 'GHSA-p6mc-m468-83gw', 'summary': 'Prototype pollution', 'aliases': ['CVE-2020-8203']}],
    'groups': [{'ids': ['GHSA-p6mc-m468-83gw'], 'max_severity': '9.8'}]}]}]}
SEMGREP = {'results': [{'check_id': 'javascript.lang.security.audit.sqli', 'path': 'src/db.ts', 'start': {'line': 42},
                        'extra': {'severity': 'ERROR', 'message': 'SQL built from user input', 'lines': f'db.query("SELECT * FROM t WHERE id=" + id) // token={SECRET}'}}]}
TRIVY = {'Results': [{'Target': 'Dockerfile', 'Misconfigurations': [{'ID': 'DS002', 'Title': 'Image user should not be root',
                                                                     'Severity': 'HIGH', 'Message': 'Specify a USER',
                                                                     'CauseMetadata': {'StartLine': 1, 'Resource': ''}}]}]}


def load():
    return SourceFileLoader('msecscan', str(BIN / 'msecscan')).load_module()


class Units(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.m = load()

    def write(self, name, obj):
        f = self.d / name; f.write_text(json.dumps(obj)); return f

    def test_parsers_normalise_and_never_keep_secrets(self):
        m = self.m
        found = (m.parse_gitleaks(self.write('g.json', GITLEAKS)) + m.parse_osv(self.write('o.json', OSV))
                 + m.parse_semgrep(self.write('s.json', SEMGREP)) + m.parse_trivy(self.write('t.json', TRIVY)))
        self.assertEqual([f['tool'] for f in found], ['gitleaks', 'osv', 'semgrep', 'trivy'])
        self.assertEqual([f['severity'] for f in found], ['high', 'critical', 'high', 'high'])
        self.assertNotIn(SECRET, json.dumps(found))
        self.assertEqual(found[2]['line'], 42)
        self.assertEqual(found[1]['file'], 'package-lock.json')                     # the container's /src/ dropped

    def test_fingerprint_ignores_line_numbers_and_follows_the_snippet(self):
        m = self.m
        a = m.parse_semgrep(self.write('a.json', SEMGREP))[0]
        moved = json.loads(json.dumps(SEMGREP)); moved['results'][0]['start']['line'] = 99
        self.assertEqual(a['fingerprint'], m.parse_semgrep(self.write('b.json', moved))[0]['fingerprint'])
        changed = json.loads(json.dumps(SEMGREP)); changed['results'][0]['extra']['lines'] = 'db.query(other)'
        self.assertNotEqual(a['fingerprint'], m.parse_semgrep(self.write('c.json', changed))[0]['fingerprint'])

    def test_deepsec_and_skill_formats(self):
        m = self.m
        ds = [{'title': '[CRITICAL] Account takeover', 'severity': 'CRITICAL', 'description': 'd',
               'metadata': {'filePath': 'a.ts', 'lineNumbers': [48, 82], 'severity': 'CRITICAL', 'vulnSlug': 'csrf'}}]
        self.assertEqual(m.parse_deepsec(self.write('ds.json', ds))[0]['severity'], 'critical')
        run = self.d / 'run-1'; run.mkdir()
        (run / 'findings.json').write_text(json.dumps([
            {'title': 'IDOR on /orders', 'severity': 'high', 'verdict': 'confirmed', 'fingerprint': 'abc',
             'evidence': [{'file': 'src/orders.ts', 'line': 10, 'description': 'x'}]},
            {'title': 'refuted', 'severity': 'high', 'verdict': 'rejected', 'fingerprint': 'def'}]))
        sk = m.parse_skill(run)
        self.assertEqual([(f['title'], f['file'], f['line']) for f in sk], [('IDOR on /orders', 'src/orders.ts', 10)])

    def test_mask(self):
        self.assertNotIn(SECRET, self.m.mask(f'password = "{SECRET}"'))
        self.assertIn('<redacted', self.m.mask('-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----'))


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        r = Path(self.tmp.name)
        self.home, self.code, self.fake = r / 'home', r / 'code', r / 'fake'
        for d in (self.home, self.code, self.fake):
            d.mkdir()
        self.env = {**os.environ, 'HOME': str(self.home), 'TMPDIR': str(self.home), 'ORCHESTRATE_TMPDIR': str(self.home), 'MSECSCAN_CODE': str(self.code), 'MSECSCAN_TOOLS': str(self.fake),
                    'PATH': f'{self.fake}:/usr/bin:/bin', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_AUTHOR_NAME': 't',
                    'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
                    'MSECSCAN_GITLEAKS': str(self.fake / 'gitleaks'), 'MSECSCAN_SKILL': str(r / 'skill'),
                    'MSECSCAN_AUDITS': str(r / 'audits')}
        self.env.pop('CLAUDECODE', None)
        g = lambda *a: subprocess.run(['git', *map(str, a)], env=self.env, check=True, capture_output=True)
        g('init', '-q', '--bare', '-b', 'main', r / 'origin.git')
        g('clone', '-q', r / 'origin.git', self.code / 'app')
        (self.code / 'app' / 'a.txt').write_text('x')
        g('-C', self.code / 'app', 'add', '.'); g('-C', self.code / 'app', 'commit', '-qm', 'a')
        g('-C', self.code / 'app', 'push', '-q', 'origin', 'HEAD:main'); g('-C', self.code / 'app', 'remote', 'set-head', 'origin', 'main')
        (self.home / '.config/orchestrate/app').mkdir(parents=True)
        (self.home / '.claude.json').write_text(json.dumps({'projects': {str(self.code / 'app'): {'mcpServers': {
            'brainz': {'type': 'http', 'url': 'https://brainz.example/mcp'}}}}}))
        (self.home / '.cache/orchestrate').mkdir(parents=True)
        self.fx = r / 'fx'; self.fx.mkdir()
        self.set_findings(GITLEAKS, OSV, SEMGREP, TRIVY)
        self.script('mheavy', '#!/bin/sh\nexec "$@"\n')
        self.script('gitleaks', '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = --report-path ] && cp "$FX/gitleaks.json" "$2"; shift; done\n')
        self.script('mremote', '#!/bin/sh\necho "$MREMOTE_NO_INSTALL $MREMOTE_PULL" > "$FX/mremote.env"\nmkdir -p .secscan-out\n'
                               'for t in osv semgrep trivy; do cp "$FX/$t.json" .secscan-out/; done\n'
                               'printf "osv 1\\nsemgrep 0\\ntrivy 0\\n" > .secscan-out/rc\n')
        self.script('mevent', '#!/bin/sh\necho "$@" >> "$FX/mevent.log"\n')
        self.script('claude', '#!/bin/sh\necho "$@" > "$FX/claude.args"\necho "TASKS: T-1, T-2"\n')
        self.env['FX'] = str(self.fx)

    def script(self, name, text):
        (self.fake / name).write_text(text); (self.fake / name).chmod(0o755)

    def set_findings(self, gl, osv, sg, tv):
        for n, o in (('gitleaks', gl), ('osv', osv), ('semgrep', sg), ('trivy', tv)):
            (self.fx / f'{n}.json').write_text(json.dumps(o))

    def run_(self, *a):
        return subprocess.run([str(BIN / 'msecscan'), *a], env=self.env, capture_output=True, text=True, timeout=120)

    def sec(self):
        return self.home / '.cache/orchestrate/secscan/app'

    def test_fast_scan_reports_new_once_redacted_pages_critical_and_notes_resolved(self):
        p = self.run_('app', '--fast')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('4 new (1 critical, 3 high)', p.stdout)
        self.assertEqual((self.fx / 'mremote.env').read_text().split(), ['1', '.secscan-out'])   # no installs, pulled back
        note = (self.fx / 'mevent.log').read_text()
        self.assertIn('app msecscan orch NOTE', note)
        self.assertIn('T-1, T-2', note)
        self.assertTrue((self.sec() / 'page.pending').exists())
        self.assertIn('lodash', (self.sec() / 'page.pending').read_text())
        req = json.loads(next(self.sec().glob('runs/*/brainz-request.json')).read_text())
        self.assertEqual(len(req['tasks']), 4)
        for f in self.sec().rglob('*'):                                   # the secret value is nowhere
            if f.is_file():
                self.assertNotIn(SECRET, f.read_text(errors='replace'), f)
        self.assertNotIn(SECRET, note)
        tree = self.sec() / 'app-secscan'
        self.assertFalse((tree / '.secscan-out').exists())                # the scan tree is cleaned
        # second run, same findings: nothing new, no note
        (self.fx / 'mevent.log').unlink()
        p = self.run_('app', '--fast')
        self.assertIn('0 new', p.stdout)
        self.assertFalse((self.fx / 'mevent.log').exists())
        # the trivy finding is fixed, a semgrep one is suppressed: resolved noted, the suppressed one never reported
        st = json.loads((self.sec() / 'state.json').read_text())
        sem = next(fp for fp, s in st['seen'].items() if s['tool'] == 'semgrep')
        self.run_('suppress', 'app', sem, 'accepted: parameterised upstream')
        new_sem = json.loads(json.dumps(SEMGREP)); new_sem['results'][0]['extra']['lines'] = 'other'
        self.set_findings(GITLEAKS, OSV, new_sem, {'Results': []})
        p = self.run_('app', '--fast')
        self.assertIn('1 new', p.stdout)                                  # the changed semgrep snippet
        self.assertIn('2 resolved', p.stdout)                             # trivy gone, old semgrep gone

    def test_status_and_due(self):
        self.assertIn('fast due: app', self.run_('due').stdout)
        self.run_('app', '--fast')
        self.assertIn('fast due: none', self.run_('due').stdout)
        self.assertIn('app', self.run_('status').stdout)

    def test_deep_alternates_and_quota_is_not_a_finding(self):
        self.env['MSECSCAN_AGENT'] = 'claude'                  # this test drives the Claude path
        skill = Path(self.env['MSECSCAN_SKILL']); skill.mkdir()
        ws = self.code / 'app' / '.deepsec' / 'node_modules' / '.bin'; ws.mkdir(parents=True)
        (ws / 'deepsec').write_text('#!/bin/sh\necho "$1" >> "$FX/deepsec.calls"\n[ "$1" = export ] && echo \'[]\'\nexit 0\n')
        (ws / 'deepsec').chmod(0o755)
        p = self.run_('app', '--deep')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.fx / 'deepsec.calls').read_text().split(), ['scan', 'process', 'export'])
        st = json.loads((self.sec() / 'state.json').read_text())
        self.assertEqual(st['last_deep_kind'], 'deepsec')
        # next deep run is the skill; Claude out of quota: skipped, not a finding, not marked done
        self.script('claude', '#!/bin/sh\necho "Claude usage limit reached" >&2\nexit 1\n')
        p = self.run_('app', '--deep')
        self.assertIn('skipped: quota', p.stdout)
        st2 = json.loads((self.sec() / 'state.json').read_text())
        self.assertEqual(st2['last_deep_kind'], 'deepsec')
        self.assertEqual(st2['skipped'][-1]['why'], 'quota')
        # the skill writes its ledger: findings parsed from it
        self.script('claude', '#!/bin/sh\nrd=$(echo "$@" | grep -o "Output directory: [^ ]*" | cut -d" " -f3); mkdir -p "$rd"\n'
                              'echo \'[{"title":"IDOR","severity":"high","verdict":"confirmed","fingerprint":"f1",'
                              '"evidence":[{"file":"src/o.ts","line":3}]}]\' > "$rd/findings.json"\necho "AUDIT-DONE $rd"\n')
        p = self.run_('app', '--deep')
        self.assertIn('1 new (1 high)', p.stdout)
        self.assertEqual(json.loads((self.sec() / 'state.json').read_text())['last_deep_kind'], 'skill')


    def test_codex_runs_the_skill_audit_by_default(self):
        # 2026-12-04: audits use codex. Its run folder is its workspace; a quota message is a skip.
        self.env.pop('MSECSCAN_AGENT', None)
        skill = Path(self.env['MSECSCAN_SKILL']); skill.mkdir(exist_ok=True); (skill / 'SKILL.md').write_text('# audit\n')
        st = self.sec(); st.mkdir(parents=True, exist_ok=True)
        (st / 'state.json').write_text(json.dumps({'seen': {}, 'last_deep_kind': 'deepsec'}))
        self.script('codex', '#!/bin/sh\necho "$@" > "$FX/codex.args"\necho "You have hit your usage limit" >&2\nexit 1\n')
        p = self.run_('app', '--deep')
        args = (self.fx / 'codex.args').read_text()
        self.assertIn('exec -C', args)
        self.assertIn('-s workspace-write', args)
        self.assertIn('skipped: quota', p.stdout)
        self.script('codex', '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = -C ] && rd=$2; shift; done; mkdir -p "$rd"\n'
                             'echo \'[{"title":"SSRF","severity":"high","verdict":"confirmed","fingerprint":"c1",'
                             '"evidence":[{"file":"src/f.ts","line":9}]}]\' > "$rd/findings.json"\n')
        p = self.run_('app', '--deep')
        self.assertIn('1 new (1 high)', p.stdout)


if __name__ == '__main__':
    unittest.main()
