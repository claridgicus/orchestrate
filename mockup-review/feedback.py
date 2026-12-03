"""Mockup feedback API: append-only JSONL store. Executes nothing from input."""
import json, os, re, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PATH = os.environ.get("FEEDBACK_FILE", "/data/feedback.jsonl")
PREFIX = "/mockups/_review/api"
MAX_BODY = 16 * 1024
MOCKUP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.html$")
TASK_RE = re.compile(r"^[a-z0-9-]{1,200}$")
VOTES = {"approve", "reject", "changes", "option", None}
LOCK = threading.Lock()

def entries():
    try:
        with open(PATH, encoding="utf-8") as f:
            for line in f:
                try:
                    yield json.loads(line)
                except ValueError:
                    pass
    except FileNotFoundError:
        return

def clean_text(v, cap):
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ValueError("expected a string")
    v = v.replace("\x00", "").strip()
    if len(v) > cap:
        raise ValueError(f"longer than {cap} characters")
    return v

class H(BaseHTTPRequestHandler):
    server_version = "mockup-feedback"

    def send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == PREFIX + "/feedback":
            t = (q.get("taskId") or [""])[0]
            if t:
                if not TASK_RE.match(t):
                    return self.send(400, {"error": "taskId must match [a-z0-9-]{1,200}"})
                return self.send(200, {"taskId": t, "entries": [e for e in entries() if e.get("taskId") == t]})
            m = (q.get("mockup") or [""])[0]
            if not MOCKUP_RE.match(m):
                return self.send(400, {"error": "give a taskId, or a mockup .html file name"})
            return self.send(200, {"mockup": m, "entries": [e for e in entries() if e.get("mockup") == m]})
        if u.path == PREFIX + "/summary":
            by = "taskId" if (q.get("by") or [""])[0] == "task" else "mockup"
            s = {}
            for e in entries():
                if not e.get(by):
                    continue
                r = s.setdefault(e[by], {"count": 0, "comments": 0, "lastVote": None, "lastOption": None, "lastTs": None, "urls": []})
                r["count"] += 1
                if e.get("url") and e["url"] not in r["urls"]:
                    r["urls"].append(e["url"])
                if e.get("comment"):
                    r["comments"] += 1
                if e.get("vote"):
                    r["lastVote"], r["lastOption"] = e["vote"], e.get("option") or None
                r["lastTs"] = e.get("ts")
            return self.send(200, s)
        if u.path == PREFIX + "/health":
            return self.send(200, {"ok": True})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if urlparse(self.path).path != PREFIX + "/feedback":
            return self.send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n <= 0 or n > MAX_BODY:
            return self.send(413 if n > MAX_BODY else 400, {"error": f"body must be 1..{MAX_BODY} bytes"})
        try:
            d = json.loads(self.rfile.read(n))
            if not isinstance(d, dict):
                raise ValueError("expected an object")
            t = d.get("taskId") or None
            m = d.get("mockup") or None
            if t is not None and (not isinstance(t, str) or not TASK_RE.match(t)):
                raise ValueError("taskId must match [a-z0-9-]{1,200}")
            if m is not None and (not isinstance(m, str) or not MOCKUP_RE.match(m)):
                raise ValueError("mockup must be a .html file name")
            if not t and not m:
                raise ValueError("give a taskId or a mockup")
            url = clean_text(d.get("url"), 500)
            if url and not (url.startswith("/") or url.startswith("https://") or url.startswith("http://")):
                raise ValueError("url must be a path or an http(s) URL")
            vote = d.get("vote") or None
            if vote not in VOTES:
                raise ValueError("vote must be approve, reject, changes, option or empty")
            option = clean_text(d.get("option"), 80)
            comment = clean_text(d.get("comment"), 4000)
            if vote == "option" and not option:
                raise ValueError("option needs a label")
            if vote != "option":
                option = ""
            if not vote and not comment:
                raise ValueError("give a vote or a comment")
        except ValueError as e:
            return self.send(400, {"error": str(e)})
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if t:
            entry["taskId"] = t
        if m or not t:
            entry["mockup"] = m
        if url:
            entry["url"] = url
        entry.update({"vote": vote, "option": option or None, "comment": comment or None})
        with LOCK, open(PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.send(201, entry)

    def log_message(self, fmt, *args):
        pass

ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
