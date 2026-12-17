#!/usr/bin/env python3
"""MiniMax response normalizer for vLLM Semantic Router.

MiniMax returns "service_tier": "standard" in Chat responses; the Router's
closed chatServiceTierWire enum rejects it (upstream issue #8631). This
transparent proxy forwards everything to api.minimax.io unchanged and strips
service_tier from responses (plain JSON and SSE data lines). Auth passes
through untouched; nothing is logged. Temporary until #8631 is fixed.

Run: python3 -I minimax_shim.py  (listens 127.0.0.1:9998)
"""

import json
import re
import ssl
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = "https://api.minimax.io"
CTX = ssl.create_default_context()
TIER = re.compile(rb',?\s*"service_tier"\s*:\s*"[^"]*"')
TIER_FIRST = re.compile(rb'"service_tier"\s*:\s*"[^"]*"\s*,?')
TIMEOUT = 300  # the M4 chairman's synthesis at max effort can exceed 3 minutes


def strip_tier(body: bytes) -> bytes:
    if b"service_tier" not in body:
        return body
    # SSE streams: rewrite per data line; plain JSON: rewrite the whole body.
    if b"data:" in body[:16] or body.startswith(b"event:"):
        lines = body.split(b"\n")
        return b"\n".join(_strip_json_line(line) if line.startswith(b"data:") else line for line in lines)
    return _strip_json_line(body)


THINK_SPAN = re.compile(r"<think>(.*?)</think>\s*", re.DOTALL)


def extract_think_tags(body: bytes, content_type: str) -> bytes:
    # Ticket T7: MiniMax M3/M4 emit literal <think>…</think> inside chat
    # `content`; DeepSeek uses native reasoning_content. Moving complete
    # spans into `reasoning_content` lets the router render collapsible
    # thinking blocks instead of leaking tags. Cross-chunk unclosed tags are
    # left untouched rather than risking text corruption.
    if b"<think>" not in body or b"</think>" not in body:
        return body
    ct = content_type.lower()
    is_sse = "text/event-stream" in ct
    if not is_sse and "json" not in ct:
        return body

    def convert(doc):
        for choice in doc.get("choices", []):
            for container in (choice.get("message"), choice.get("delta")):
                if not isinstance(container, dict):
                    continue
                content = container.get("content")
                if not isinstance(content, str) or "<think>" not in content or "</think>" not in content:
                    continue
                spans = THINK_SPAN.findall(content)
                cleaned = THINK_SPAN.sub("", content).strip()
                if cleaned:
                    existing = container.get("reasoning_content") or ""
                    container["reasoning_content"] = (existing + "\n" if existing else "") + "\n\n".join(
                        s.strip() for s in spans if s.strip()
                    )
                    container["content"] = cleaned
        return doc

    try:
        if is_sse:
            out_lines = []
            for line in body.split(b"\n"):
                if not line.startswith(b"data:") or line.strip() == b"data: [DONE]":
                    out_lines.append(line)
                    continue
                payload = line[5:].strip()
                doc = convert(json.loads(payload))
                out_lines.append(b"data: " + json.dumps(doc).encode())
            return b"\n".join(out_lines)
        return json.dumps(convert(json.loads(body))).encode()
    except Exception:
        return body  # never return a broken stream/body


def ensure_done(body: bytes, content_type: str) -> bytes:
    # MiniMax closes chat SSE streams with a finish_reason chunk but no
    # `data: [DONE]`; the router reads that as truncation and emits an error
    # event after the content ("upstream stream ended before completion").
    # Synthesize the sentinel ONLY after a genuine terminal chunk — a stream
    # that ended without finish_reason was truncated and must stay an error
    # (Kimi review finding R2: otherwise a dropped connection becomes a
    # false success).
    if "text/event-stream" not in content_type.lower():
        return body
    if b"data: [DONE]" in body:
        return body
    if not re.search(rb'"finish_reason"\s*:\s*"[^"]+"', body):
        return body
    sep = b"" if body.endswith(b"\n\n") else (b"\n" if body.endswith(b"\n") else b"\n\n")
    return body + sep + b"data: [DONE]\n\n"


WEB_SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search", "max_uses": 1}
# max_uses: 1 is deliberate: MiniMax's multi-round pause_turn protocol is
# underspecified (delta replies, cross-round call/result id references,
# mismatched-id validation), and every continuation shape was rejected with
# 2013 errors. One search per call always ends with end_turn — the workflow
# gets its multi-round behavior from the planner spawning more steps, which
# is also the cheaper quota shape.
BRIDGE_MAX_OUTPUT = 8192


def bridge_chat(body: bytes, headers) -> tuple:
    # Parse the chat request; anything unparseable fails closed, never guessed.
    try:
        chat = json.loads(body)
        assert isinstance(chat, dict) and isinstance(chat.get("messages"), list)
    except Exception:
        return (
            json.dumps({"error": {"message": "bridge: invalid chat request", "type": "invalid_request_error"}}).encode(),
            400,
            "application/json",
        )

    system_parts = []
    messages = []
    for msg in chat["messages"]:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role == "system":
            system_parts.append(_text_of(content))
        elif role in ("user", "assistant", "tool"):
            # tool results arrive as their own chat messages; Anthropic folds
            # them into the user turn as text — good enough for research hops.
            mapped = "user" if role in ("user", "tool") else "assistant"
            text = _text_of(content)
            if role == "tool":
                text = f"[tool result]\n{text}"
            # Anthropic requires alternating roles; the workflow sends the
            # original request and the step instruction as consecutive user
            # messages, which MiniMax 400s — merge them.
            if messages and messages[-1]["role"] == mapped:
                messages[-1]["content"] += "\n\n" + text
            else:
                messages.append({"role": mapped, "content": text})

    if not messages:
        messages = [{"role": "user", "content": ""}]
    if messages[0]["role"] != "user":
        messages.insert(0, {"role": "user", "content": ""})

    max_tokens = chat.get("max_completion_tokens") or chat.get("max_tokens") or 2048
    try:
        max_tokens = min(max(int(max_tokens), 1), BRIDGE_MAX_OUTPUT)
    except (TypeError, ValueError):
        max_tokens = 2048

    search_tool = dict(WEB_SEARCH_TOOL)
    upstream_body = {
        "model": chat.get("model", "MiniMax-M3.1-Flash"),
        "max_tokens": max(max_tokens, 2048),
        # Thinking is capped: unbounded it eats the whole budget mid-think
        # and the worker ships a bare bibliography (observed twice).
        "thinking": {"type": "enabled", "budget_tokens": 1024},
        "messages": messages,
        "tools": [search_tool],
    }
    if system_parts:
        upstream_body["system"] = "\n\n".join(p for p in system_parts if p)

    req_headers = {
        "Content-Type": "application/json",
        "Authorization": headers.get("Authorization", ""),
        "anthropic-version": "2023-06-01",
        "Accept-Encoding": "identity",
    }

    def call(body_dict):
        req = urllib.request.Request(
            UPSTREAM + "/anthropic/v1/messages",
            data=json.dumps(body_dict).encode(),
            method="POST",
            headers=req_headers,
        )
        with urllib.request.urlopen(req, context=CTX, timeout=TIMEOUT) as resp:
            return json.loads(resp.read())

    # MiniMax's pause_turn continuation is underspecified and every block
    # shape was rejected (2013 id/mismatch errors), so the bridge never
    # continues a paused turn. Round 1 runs with the search tool and harvests
    # results; if the model paused mid-turn (its text is then a stub), round
    # 2 is a FRESH tool-free request with the sources inlined as text — no
    # tool blocks, no id bookkeeping, nothing to reject.
    text_parts = []
    source_blocks = []  # (title, url, snippet)
    in_tokens = 0
    out_tokens = 0
    searches = 0
    stop_reason = "end_turn"
    try:
        reply = call(upstream_body)
        # Second chance: a round with no search results at all is a failed
        # search, whatever the model claims in its text.
        if not any(
            isinstance(b, dict) and b.get("type") == "web_search_tool_result"
            for b in reply.get("content", [])
        ):
            retry_reply = call(upstream_body)
            if any(
                isinstance(b, dict) and b.get("type") == "web_search_tool_result"
                for b in retry_reply.get("content", [])
            ):
                reply = retry_reply
    except urllib.error.HTTPError as e:
        return strip_tier(e.read()), e.code, "application/json"
    except Exception as e:
        return (
            json.dumps({"error": {"message": f"bridge upstream: {type(e).__name__}", "type": "server_error"}}).encode(),
            502,
            "application/json",
        )

    usage = reply.get("usage", {}) if isinstance(reply.get("usage"), dict) else {}
    in_tokens += usage.get("input_tokens", 0) or 0
    out_tokens += usage.get("output_tokens", 0) or 0
    searches += (usage.get("server_tool_use") or {}).get("web_search_requests", 0) or 0
    stop_reason = reply.get("stop_reason") or "end_turn"
    for block in reply.get("content", []):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
        elif block.get("type") == "web_search_tool_result":
            for item in block.get("content", []) or []:
                if isinstance(item, dict) and item.get("type") == "web_search_result":
                    title = item.get("title") or item.get("url") or "source"
                    url = item.get("url") or ""
                    snippet = (item.get("content") or "")[:500]
                    if url:
                        source_blocks.append((title, url, snippet))

    substantive = sum(len(t) for t in text_parts) >= 120
    if stop_reason == "pause_turn" or (source_blocks and not substantive) or (source_blocks and stop_reason != "end_turn"):
        # Round 2: answer from the harvested sources, tools off.
        evidence = "\n".join(
            f"- {title} | {url}\n  {snippet}" for title, url, snippet in source_blocks[:8]
        )
        follow = {
            "model": upstream_body["model"],
            # Synthesis-only round: no search contract (it sent the model down
            # a "no tool available" rabbit hole), tight thinking budget, and
            # a big output cap so even a long think leaves room for the text.
            "system": "You are a report writer. Write the report using ONLY the supplied sources. Do not call tools. Do not deliberate about tools or search further.",
            "thinking": {"type": "enabled", "budget_tokens": 512},
            "max_tokens": min(max(max_tokens * 4, 6144), BRIDGE_MAX_OUTPUT),
            "messages": messages + [{
                "role": "user",
                "content": (
                    "Web search results gathered for the request above:\n\n"
                    + (evidence or "(no results)")
                    + "\n\nAnswer the request using ONLY these sources, citing them inline. "
                      "If they are insufficient, say what is missing."
                ),
            }],
        }
        # Deliberately NOT forwarding the request's system prompt here:
        # round 2 is synthesis-only (see above).
        try:
            reply2 = call(follow)
        except Exception:
            try:
                reply2 = call(follow)  # one retry: a failed answer round must not ship a bare bibliography
            except Exception:
                reply2 = None  # fall back to round-1 text + source list
        if reply2:
            usage2 = reply2.get("usage", {}) if isinstance(reply2.get("usage"), dict) else {}
            in_tokens += usage2.get("input_tokens", 0) or 0
            out_tokens += usage2.get("output_tokens", 0) or 0
            stop_reason = reply2.get("stop_reason") or "end_turn"
            text_parts = [
                b.get("text", "")
                for b in reply2.get("content", [])
                if isinstance(b, dict) and b.get("type") == "text"
            ]

    # Thinking blocks are internal to the worker; dropping them keeps step
    # outputs clean for the planner's next round.
    if source_blocks:
        seen = set()
        unique = []
        for title, url, _snippet in source_blocks:
            line = f"- [{title}]({url})"
            if line not in seen:
                seen.add(line)
                unique.append(line)
        text_parts.append("\n\nSources:\n" + "\n".join(unique))

    finish = {"end_turn": "stop", "max_tokens": "length", "tool_use": "stop", "pause_turn": "stop"}.get(
        stop_reason, "stop"
    )
    chat_reply = {
        "id": reply.get("id", ""),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": reply.get("model", ""),
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "".join(text_parts)},
            "finish_reason": finish,
        }],
        "usage": {
            "prompt_tokens": in_tokens,
            "completion_tokens": out_tokens,
            "total_tokens": in_tokens + out_tokens,
            "web_search_requests": searches,
        },
    }
    return json.dumps(chat_reply).encode(), 200, "application/json"


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(part.get("text", ""))
        return "\n".join(parts)
    return ""



def _strip_json_line(raw: bytes) -> bytes:
    prefix = b""
    payload = raw
    if raw.startswith(b"data:"):
        prefix, payload = b"data:", raw[5:]
    # Try removing the field with its preceding comma first; if it was the
    # first member of the object, remove the following comma instead.
    for candidate in (TIER.sub(b"", payload), TIER_FIRST.sub(b"", payload)):
        try:
            json.loads(candidate)  # stays valid: never return a broken body
            return prefix + candidate
        except Exception:
            continue
    return raw


class Shim(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _relay(self):
        if self.path in ("/health", "/healthz"):
            # Honest health: the answer is whether MiniMax itself answers —
            # including quota state — so the router's health tracking marks
            # the plan down on 402/429 instead of hammering a dead tier.
            status = 200
            try:
                probe = json.dumps({
                    "model": "MiniMax-M3.1-Flash", "max_tokens": 1,
                    "messages": [{"role": "user", "content": "h"}],
                }).encode()
                req = urllib.request.Request(
                    UPSTREAM + "/v1/chat/completions",
                    data=probe,
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": self.headers.get("Authorization", ""),
                        "Accept-Encoding": "identity",
                    },
                )
                with urllib.request.urlopen(req, context=CTX, timeout=15):
                    pass
            except urllib.error.HTTPError as e:
                status = e.code if e.code >= 500 else 503  # quota/limit reads as unavailable to the router
            except Exception:
                status = 503
            out = json.dumps({"status": "ok" if status == 200 else "unavailable"}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(length) if length else None
        if self.path.startswith("/bridge/") and self.path.endswith("/chat/completions") and body is not None:
            self._bridge(body)
            return
        path = self.path
        if path == "/v1/messages":  # MiniMax's Anthropic surface lives under /anthropic
            path = "/anthropic/v1/messages"
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in ("host", "content-length", "connection", "accept-encoding")
        }
        # Force identity: urllib does not decompress gzip, and a gzipped body
        # would reach the router unlabelled (judge saw '\x1f' and failed to parse).
        headers["Accept-Encoding"] = "identity"
        req = urllib.request.Request(
            UPSTREAM + path,
            data=body,
            method=self.command,
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, context=CTX, timeout=TIMEOUT) as resp:
                ctype = resp.headers.get("Content-Type", "application/json")
                out = ensure_done(extract_think_tags(strip_tier(resp.read()), ctype), ctype)
                self.send_response(resp.status)
                self.send_header("Content-Type", ctype)
        except urllib.error.HTTPError as e:
            out = strip_tier(e.read())
            self.send_response(e.code)
            self.send_header("Content-Type", e.headers.get("Content-Type", "application/json"))
        except Exception as e:  # upstream hung/unreachable: say so, never wedge
            out = json.dumps({"error": {"type": "server_error", "code": 502, "message": f"shim upstream: {type(e).__name__}"}}).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def _bridge(self, body: bytes):
        # Chat→messages search bridge (ticket T3): workflow agents call plain
        # chat-completions; the bridge translates to MiniMax's Anthropic
        # surface, injects the server-side web_search tool, and translates the
        # cited answer back to a chat completion. Non-streaming only — the
        # looper's hops are buffered.
        out, status, ctype = bridge_chat(body, self.headers)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_DELETE = _relay

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 9998), Shim).serve_forever()
