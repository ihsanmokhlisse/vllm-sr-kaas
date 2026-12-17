#!/usr/bin/env python3
"""KaaS platform admin UI — the companion console (upstream dashboard owns
router internals; this owns the platform layer).

Pages:
  /           overview: router health, lanes, knowledge backends, learning
              status, bench trend, links
  /backends   GET: backends table · POST: add a backend to knowledge.yaml
  /learn      POST: run vsr-learn.sh now (background)
  /bench      POST: run vsr-bench.sh (quick) in background
Listens 127.0.0.1:8897. No secrets rendered, ever.
"""
import datetime
import html
import json
import os
import subprocess
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STACK = os.path.expanduser("~/vllm-sr-stack")
KB = os.path.join(STACK, "knowledge.yaml")
REPLAY = os.path.join(STACK, ".vllm-sr", "router-replay.jsonl")
BENCH_HIST = os.path.join(STACK, ".vllm-sr", "bench-history.jsonl")
LEARN_LOG = os.path.join(STACK, ".vllm-sr", "learn-history.log")
DROPS = os.path.join(STACK, ".vllm-sr", "front-drops.json")
ROUTER = "http://127.0.0.1:8899"

CSS = """
:root{--brand-50:oklch(97.5% .014 246);--brand-100:oklch(94.5% .032 246);
--brand-600:oklch(56.5% .195 255);--brand-700:oklch(49% .175 257);
--background:oklch(98.4% .0015 250);--surface:oklch(100% 0 0);
--foreground:oklch(20% .008 262);--muted-foreground:oklch(52% .012 262);
--border:oklch(91.5% .004 255);--radius:.625rem}
*{box-sizing:border-box}
body{font-family:"Geist Variable","Geist",ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;
background:var(--background);color:var(--foreground);margin:0;font-size:14px}
main{max-width:1100px;margin:0 auto;padding:24px}
h1{font-size:20px;font-weight:600;margin:0 0 4px}
.sub{color:var(--muted-foreground);margin-bottom:24px}
h2{font-size:14px;font-weight:600;color:var(--muted-foreground);text-transform:uppercase;
letter-spacing:.04em;margin:28px 0 10px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:16px}
table{border-collapse:collapse;width:100%;font-size:13px}
td,th{border-bottom:1px solid var(--border);padding:8px 10px;text-align:left}
th{color:var(--muted-foreground);font-weight:500;font-size:12px}
input,select{background:var(--surface);color:var(--foreground);border:1px solid var(--border);
border-radius:calc(var(--radius) - 2px);padding:7px 10px;margin:2px;font:inherit;font-size:13px}
input:focus{outline:2px solid var(--brand-100);border-color:var(--brand-600)}
button{background:var(--brand-600);color:#fff;border:0;border-radius:calc(var(--radius) - 2px);
padding:8px 16px;font:inherit;font-size:13px;font-weight:500;cursor:pointer}
button:hover{background:var(--brand-700)}
a{color:var(--brand-600);text-decoration:none} a:hover{text-decoration:underline}
code{background:var(--brand-50);border-radius:4px;padding:2px 6px;
font-family:"Geist Mono Variable","Geist Mono",ui-monospace,"SF Mono",Menlo,monospace;font-size:12px}
.ok{color:oklch(55% .17 145);font-weight:600}.bad{color:oklch(58% .22 27);font-weight:600}
.warn{color:oklch(60% .15 75);font-weight:600}
.pill{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:500}
.pill.live{background:oklch(94% .06 145);color:oklch(45% .15 145)}
.pill.planned{background:var(--brand-50);color:var(--brand-700)}
"""

def read_backends():
    try:
        text = open(KB, encoding="utf-8").read()
    except OSError:
        return []
    backends, cur = [], None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("- name:"):
            if cur: backends.append(cur)
            cur = {"name": s.split(":", 1)[1].strip()}
        elif cur and ":" in s and not s.startswith("#"):
            k, _, v = s.partition(":")
            cur[k.strip()] = v.split("#", 1)[0].strip()
    if cur: backends.append(cur)
    return backends

def append_backend(form):
    entry = f"""
  - name: {form['name']}
    type: {form.get('type', 'qdrant')}
    host: {form['host']}
    port: {form['port']}
    collection: {form['collection']}
    role: domain-knowledge
    domains: [{form.get('domains', '')}]
    status: planned
"""
    with open(KB, "a", encoding="utf-8") as f:
        f.write(entry)

def router_health():
    try:
        with urllib.request.urlopen(ROUTER + "/health", timeout=4) as r:
            return f'<span class="ok">UP ({r.status})</span>'
    except Exception as e:
        return f'<span class="bad">DOWN ({type(e).__name__})</span>'

def today_stats():
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    count, fails = 0, 0
    try:
        with open(REPLAY, encoding="utf-8", errors="replace") as f:
            for line in f:
                if f'"{today}' in line:
                    count += 1
                    if '"lifecycle_state": "failed"' in line or '"lifecycle_state":"failed"' in line:
                        fails += 1
    except OSError:
        pass
    return count, fails

def bench_trend():
    rows = []
    try:
        with open(BENCH_HIST, encoding="utf-8") as f:
            for line in f:
                try: rows.append(json.loads(line))
                except Exception: pass
    except OSError:
        return "<i>no bench runs yet</i>"
    if not rows:
        return "<i>no bench runs yet</i>"
    out = ["<table><tr><th>when (UTC)</th><th>suite</th><th>score</th></tr>"]
    for r in rows[-7:][::-1]:
        out.append(f"<tr><td>{html.escape(r.get('ts',''))}</td><td>{r.get('suite')}</td>"
                   f"<td><b>{r.get('score')}%</b> ({r.get('pass')}/{r.get('total')})</td></tr>")
    out.append("</table>")
    return "".join(out)

def learn_history():
    try:
        lines = open(LEARN_LOG, encoding="utf-8").read().strip().splitlines()
        return "<br>".join(html.escape(x) for x in lines[-5:]) or "<i>none</i>"
    except OSError:
        return "<i>no learn runs yet</i>"

def drop_counters():
    try:
        d = json.load(open(DROPS, encoding="utf-8"))
    except Exception:
        return "<i>no drops recorded yet</i>"
    rows = "".join(
        f"<tr><td><code>{html.escape(k)}</code></td><td>{int(v)}</td></tr>"
        for k, v in sorted((d.get("dropped") or {}).items())
    ) or "<tr><td colspan='2'>none</td></tr>"
    return (f"<table><tr><th>dropped field (lossy translation)</th><th>requests</th></tr>{rows}"
            f"<tr><td>identity asserted (<code>metadata.user_id</code>)</td><td>{int(d.get('identity_asserted', 0))}</td></tr></table>")

def active_alerts():
    alerts = []
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    kimi = 0
    fails = 0
    total = 0
    try:
        with open(REPLAY, encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.startswith('{"id"'):
                    pass
                if f'"{today}' not in line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                total += 1
                sel = str((r.get("route_diagnostics") or {}).get("selected_model") or "")
                if any(k in sel for k in ("k31", "kimi")):
                    kimi += 1
                if r.get("lifecycle_state") == "failed":
                    fails += 1
    except OSError:
        pass
    if kimi > 3:
        alerts.append(("KimiQuotaBurn", f"{kimi} Kimi finals today (&gt;3 tripwire)", "bad"))
    if total >= 20 and fails / total > 0.15:
        alerts.append(("RouteFailureSpike", f"{fails}/{total} failed today (&gt;15%)", "bad"))
    try:
        shim_status = urllib.request.urlopen("http://127.0.0.1:9998/health", timeout=10).status
        if shim_status != 200:
            alerts.append(("MiniMaxWindow", "MiniMax shim 503: 5-hour plan window exhausted — DeepSeek &amp; Kimi carry traffic", "warn"))
    except Exception as e:
        if "HTTPError" in type(e).__name__:
            alerts.append(("MiniMaxWindow", "MiniMax shim 503: 5-hour plan window exhausted — DeepSeek &amp; Kimi carry traffic", "warn"))
        else:
            alerts.append(("MiniMaxDown", f"shim unreachable ({type(e).__name__})", "bad"))
    if not alerts:
        return '<span class="pill live">all clear</span>'
    return "".join(f"<p><span class='pill' style='background:oklch(94% .06 75);color:oklch(45% .15 75)'>{n}</span> {m}</p>" for n, m, _ in alerts)

def page(body):
    return (f"<html><head><title>KaaS platform</title><style>{CSS}</style></head>"
            f"<body><main>{body}</main></body></html>")

def overview():
    count, fails = today_stats()
    b_rows = "".join(
        f"<tr><td><b>{html.escape(b.get('name',''))}</b></td><td>{b.get('type','')}</td>"
        f"<td>{html.escape(b.get('host',''))}:{b.get('port','')}</td>"
        f"<td><code>{b.get('collection','')}</code></td><td>{b.get('role','')}</td>"
        f"<td><span class='pill {b.get('status','')}'>{b.get('status','')}</span></td></tr>"
        for b in read_backends())
    return page(f"""
<h1>KaaS platform</h1>
<div class="sub">companion console · upstream dashboard owns router internals</div>
<h2>Router</h2>
<div class="card">health: {router_health()} &nbsp;·&nbsp; requests today: <b>{count}</b>
 &nbsp;·&nbsp; failed: <b class="{'bad' if fails else 'ok'}">{fails}</b>
 &nbsp;·&nbsp; <a href="http://127.0.0.1:8700">router dashboard :8700</a> &nbsp;·&nbsp; <a href="http://127.0.0.1:3000">grafana :3000</a></div>
<h2>Knowledge backends</h2>
<div class="card"><table><tr><th>name</th><th>type</th><th>endpoint</th><th>collection</th><th>role</th><th>status</th></tr>{b_rows}</table>
<p class="sub" style="margin:10px 0">registry: <code>knowledge.yaml</code> — the remote RAG server later is a host edit here, nothing else changes.</p>
<form method="post" action="/backends">
 <input name="name" placeholder="kb-legal" required>
 <input name="host" placeholder="vllm-sr-qdrant or rag.example.com" required>
 <input name="port" value="6334" size="5">
 <input name="collection" placeholder="kb-legal" required>
 <input name="domains" placeholder="legal, contracts">
 <button>Add backend</button>
</form></div>
<h2>Learning pipeline</h2>
<div class="card">{learn_history()}
<form method="post" action="/learn"><button>Run learn now</button></form></div>
<h2>Alerts &amp; lossy-translation telemetry</h2>
<div class="card">{active_alerts()}
<hr style="border:0;border-top:1px solid var(--border);margin:14px 0">
<p class="sub" style="margin:0 0 8px">Payload-free counters of fields stripped by the front shim (gate R1):</p>
{drop_counters()}</div>
<h2>Bench trend — is quality up or down?</h2>
<div class="card">{bench_trend()}
<form method="post" action="/bench"><button>Run quick bench</button></form></div>
""")

class Admin(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/backends"):
            self._send(200, overview())
        else:
            self._send(404, page("<h1>404</h1>"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(length).decode()).items()}
        if self.path == "/backends":
            if form.get("name") and form.get("host"):
                append_backend(form)
            self._send(303, "", "/backends")
        elif self.path == "/learn":
            threading.Thread(target=subprocess.run, args=(["bash", os.path.join(STACK, "vsr_learn.sh")],),
                             kwargs={"capture_output": True}, daemon=True).start()
            self._send(303, "", "/")
        elif self.path == "/bench":
            threading.Thread(target=subprocess.run, args=(["bash", os.path.join(STACK, "vsr_bench.sh")],),
                             kwargs={"capture_output": True}, daemon=True).start()
            self._send(303, "", "/")
        else:
            self._send(404, page("<h1>404</h1>"))

    def _send(self, code, body, location=None):
        payload = body.encode()
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def log_message(self, *args):
        pass

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8897), Admin).serve_forever()
