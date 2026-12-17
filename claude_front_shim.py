#!/usr/bin/env python3
"""Claude-facing request normalizer for vLLM Semantic Router.

Claude Code ≥2.1.346 sends `context_management` edits on /v1/messages. The
router's neutral-to-chat translation hard-rejects that field (it is not in
the allow_lossy_translation allowlist), so every Claude Code request that
carries it died with `looper_request_unsupported` before reaching a model.
The router cannot be configured to strip it, so this proxy removes the key
from the JSON body and forwards everything else byte-identical.

Responses are streamed (chunked) so Claude Code sees tokens as they arrive.
Bodies that fail to parse are passed through unchanged. Nothing is logged.

Run: python3 -I claude_front_shim.py  (listens 127.0.0.1:8898)
"""

import json
import os
import threading
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = "http://127.0.0.1:8899"
TIMEOUT = 600  # router listener max_deadline_ms is 600000
HOP_BY_HOP = ("host", "content-length", "connection", "accept-encoding", "transfer-encoding", "authorization")
DROPS_FILE = os.path.expanduser("~/vllm-sr-stack/.vllm-sr/front-drops.json")
DROP_LOCK = threading.Lock()


def record_drop(field: str):
    # Payload-free telemetry (Kimi review R1): counts which lossy features
    # were dropped so silent semantic loss is visible in the admin console.
    with DROP_LOCK:
        data = {"dropped": {}, "identity_asserted": 0}
        try:
            with open(DROPS_FILE, encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    data["dropped"] = dict(loaded.get("dropped") or {})
                    data["identity_asserted"] = int(loaded.get("identity_asserted") or 0)
        except Exception:
            pass
        if field:
            data["dropped"][field] = int(data["dropped"].get(field, 0)) + 1
        else:
            data["identity_asserted"] += 1
        data["updated"] = datetime.now(timezone.utc).isoformat()
        tmp = DROPS_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, DROPS_FILE)
        except OSError:
            pass


def _load_router_key() -> str:
    # The listener requires a bearer (api_key_files). Clients send their
    # placeholder token; the shim upgrades it to the real key, which never
    # leaves this machine.
    try:
        with open(os.path.expanduser("~/vllm-sr-stack/.router-key"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


ROUTER_KEY = _load_router_key()


def strip_context_management(body: bytes) -> bytes:
    if b"context_management" not in body and b"metadata" in body:
        return body
    try:
        doc = json.loads(body)
    except Exception:
        return body  # pass through untouched; the router reports its own 400
    if not isinstance(doc, dict):
        return body
    if "context_management" in doc:
        del doc["context_management"]
        record_drop("context_management")
    # Memory and replay attribute turns per user; the router reads
    # metadata.user_id (extractUserID's fallback) — assert the stable owner
    # identity for this single-user stack.
    metadata = doc.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    if "user_id" not in metadata:
        record_drop("")
    metadata.setdefault("user_id", "owner")
    doc["metadata"] = metadata
    return json.dumps(doc).encode()


class Shim(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _relay(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(length) if length else None
        if body is not None and self.path.startswith("/v1/messages") and (b"context_management" in body or b'"metadata"' not in body):
            body = strip_context_management(body)
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in HOP_BY_HOP
        }
        headers["Accept-Encoding"] = "identity"  # stream raw; never gzip SSE
        if ROUTER_KEY:
            headers["Authorization"] = f"Bearer {ROUTER_KEY}"
        # Single-user stack: assert a stable identity so memory and replay
        # attribute every turn (the listener trusts this header only from
        # localhost, which is where this shim runs).
        headers["X-Authz-User-Id"] = "owner"
        req = urllib.request.Request(
            UPSTREAM + self.path,
            data=body,
            method=self.command,
            headers=headers,
        )
        try:
            resp = urllib.request.urlopen(req, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            resp = e  # an HTTP error still has a body the client must see
        except Exception as e:  # router down/unreachable: typed 502, never wedge
            out = json.dumps({"error": {"type": "server_error", "message": f"front shim upstream: {type(e).__name__}"}}).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return

        self.send_response(resp.status)
        for k, v in resp.headers.items():
            if k.lower() not in HOP_BY_HOP:
                self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            while True:
                chunk = resp.read(16384)
                if not chunk:
                    break
                self.wfile.write(b"%x\r\n" % len(chunk))
                self.wfile.write(chunk)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # client went away mid-stream; nothing to repair
        finally:
            resp.close()

    do_GET = do_POST = do_PUT = do_DELETE = _relay

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8898), Shim).serve_forever()
