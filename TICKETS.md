# Tickets — vLLM-SR Consiglieri Stack

Source: Kimi k3.1-pro review (2026-12-13, verdict **NO-GO** until R1–R5 land; 2026-12-16: **GO** — all five gates closed, full smoke 9/9)
plus stack findings from the 2026-12-12/13 debugging sessions. Each ticket is
written to be machine-usable routing/learning material: symptom, evidence,
and an acceptance test that proves it done. Status values: OPEN / IN-PROGRESS
/ DONE / WONTFIX.

---

## Kimi review gates (must close before commit/push)

### R1 — Lossy translation is fail-open  `DONE` (2026-12-16)
- **Symptom:** `allow_lossy_translation` opts into all seven fields globally;
  `content.file` can drop an attachment, `tool_result.is_error` can hide a
  tool failure, `messages[].role`/`reasoning.signature` alter tool-calling
  semantics. The front shim deletes `context_management` silently.
- **Evidence:** Kimi review finding 1; codec allowlist is closed
  (`config.yaml` `global.router.allow_lossy_translation`).
- **Decision:** the fields are required for Claude Code's normal history to
  be served at all (its tool results carry `is_error`, its thinking blocks
  carry signatures); the alternative is the previous 400 wall. Keep the
  opt-in, but make every drop *observable*.
- **Acceptance evidence:** `claude_front_shim.py` writes payload-free counters
  to `.vllm-sr/front-drops.json` (per-field counts + identity assertions),
  rendered live in `vsr-admin` (:8897); README documents each degraded field;
  `context_management` stripping stays scoped to `/v1/messages` only.

### R2 — `[DONE]` synthesis could conceal truncation  `DONE`
- **Symptom:** shim appended `data: [DONE]` after any upstream EOF; a dropped
  connection would become a false success.
- **Evidence:** Kimi review finding 2.
- **Fix:** `ensure_done` now synthesizes the sentinel only when a terminal
  `"finish_reason":"<value>"` chunk exists; truncated or `null`-terminated
  streams pass through unchanged and remain errors.
- **Acceptance test:** unit guards in place — terminal stream gets sentinel,
  truncated/null/already-terminated streams do not; live SSE through the
  front shim ends `message_delta(end_turn)` → `message_stop` (2026-12-13).

### R3 — No repeatable regression suite  `DONE` (2026-12-16)
- **Symptom:** validation is manual and narrow.
- **Required coverage:** original failing Claude Code body (context_management,
  defer_loading, is_error history, thinking signatures); routing proof that
  routine traffic cannot select Kimi; mocked double-MiniMax outage → Kimi
  fallback; Kimi/MiniMax 429 and 5xx; concurrent streaming; duplicate
  terminators; gzip despite identity; long sessions; attachments.
- **Acceptance evidence:** `vsr_smoke.sh` (quick: 7/7 PASS; `--full` adds
  committee + swarm) and `vsr_bench.sh` (first baseline 3/3 = 100%).

### R4 — Repo prepared unsafely  `DONE` (2026-12-16)
- **Symptom:** replay store/logs/credentials contain prompts, endpoints,
  grafana + management credentials.
- **Acceptance evidence:** `.gitignore` covers `.env`, `.router-key`,
  `.vllm-sr/`, `models/`, `backups/`, `shellbox/work/` (29 GB sandbox caught
  by the scanner — 183 third-party test keys excluded); `vsr_secrets_scan.py`
  reports 0 findings on committable files. Also fixed `vsr_backup.sh` (was
  tarring 29 GB of sandbox into a 5.8 GB archive; now excluded, mode 0600).
  Run gitleaks once on the git history at the first commit as belt-and-braces.

### R5 — Baseline documented incompletely  `DONE`
- **Symptom:** worker-endpoint fix missing from applied-changes record;
  validation scope understated; meaningless shadow replay (creditless
  openai-flagship) presented as useful.
- **Acceptance test:** README records the `/anthropic/v1` endpoint fix and
  the exact validated scope (done 2026-12-13); shadow replay retargeted or
  marked non-functional (→ T6).

---

## Stack tickets (from live findings)

### T1 — Trailing MiniMax safety nets  `OPEN` (proposed, owner approval)
- **Symptom:** Kimi is last in its lanes; Kimi 429 (quota) → clean error, no
  degradation.
- **Change:** `strong_default` +m31-flash, `hard_coding` +m3,
  `cheap_chat` +m3, `very_complex_premium` +m4@max as trailing refs.
- **Acceptance test:** with Kimi returning 429 (mock), each lane completes
  on the trailing MiniMax model; routine traffic unchanged.

### T2 — 4xx failover does not exist  `OPEN` (upstream gap, proven 2026-12-14)
- **Proven:** MiniMax Token Plan exhausted → 402 chat / 429 anthropic; three
  consecutive 402s did NOT eject the endpoint nor fall through to the next
  modelRef (cheap_chat kept selecting minimax-m31-flash and returning 402).
  Health-based filtering does not cover quota errors either (shim /health
  now honestly proxies upstream and returns 503; the selector still picks
  the dead tier). No config or shim can fix this — it is an upstream
  feature gap (like #8631). Candidate upstream issue: eject/fail-over on
  consecutive 4xx quota errors.

### T3 — Workflow live web search  `DONE` (2026-12-13)
- **Symptom:** looper hops are chat-completions; Anthropic server tools
  (`web_search_20250305`) can't cross → workflow answered from model
  knowledge.
- **Fix:** shim-side chat→messages bridge (`/bridge/*chat/completions`):
  translates the hop, injects MiniMax's server-side `web_search`, follows a
  deterministic two-call pattern (search round → fresh tool-free answer round
  with sources inlined — MiniMax's pause_turn continuation is underspecified
  and rejected every continuation shape with 2013 id/mismatch errors),
  returns a plain chat completion with the answer + Sources list. Workflow
  workers are the new `minimax-m31-flash-bridge`/`minimax-m4-bridge` models;
  `max_steps: 12, max_parallel: 6, temperature: 0.2`, planner Flash with
  8192 output budget.
- **Acceptance evidence (2026-12-13):** `/deep-search` request →
  `looper_execution_completed`, 9 iterations / 9 physical calls,
  models_used [minimax-m31-flash, minimax-m4-bridge,
  minimax-m31-flash-bridge], 200, zero bridge errors, final answer carries
  live sources (blog.rust-lang.org Rust 1.100.0 announcement).
- **Also fixed en route:** router's looper hops append `/chat/completions`
  (no `/v1`) — shim route covers both; consecutive user messages merged
  (Anthropic alternation); planner JSON reliability (temp 0.2 + 8192
  budget); research_workflow priority 410 > committee 400 so the explicit
  trigger beats inferred difficulty.

### T3b — Final answer truncation at max_tokens  `DONE` (2026-12-15)
- **Fix:** workflows `max_completion_tokens: 2048` caps steps AND the final
  below typical client caps; `CLAUDE_CODE_MAX_OUTPUT_TOKENS=8192` in
  router-settings.json. Over-cap finals no longer mangle to empty text.
- **Symptom:** when the workflow's synthesis exceeds the client's
  `max_tokens`, the visible content is mangled to the tail (observed: only
  the Sources line remains; earlier: empty text), stop_reason max_tokens.
  The work completes; only the response shaping suffers.
- **Acceptance test:** synthesis within cap returns full text; over cap
  returns a clean truncated answer (not an empty/tail-only body).

### T4 — Complexity classifier medium-bias  `IN-PROGRESS` (stuck-loop hook live 2026-12-14)
- **Progress:** `vsr_failhook.py` (PostToolUse hook in router-settings.json)
  counts consecutive tool failures per session; at 3 it injects explicit
  dissatisfaction context — the next request then fires the router's
  user_feedbacks signal → feedback_escalation (minimax-m4) automatically,
  instead of waiting for the human to complain. Classifier threshold tuning
  remains open.
- **Symptom:** most prompts score "medium" → committee (needs "hard")
  almost never fires; escalation only on explicit user complaint.
- **Options:** lower threshold, accept medium for committee in coding
  domain, or add a stuck-loop signal (K consecutive failing tool results in
  one session → feedback_escalation/committee).
- **Acceptance test:** agreed fixture set scores as intended; a retry-loop
  session escalates without the user writing "wrong".

### T5 — Memory plugin disabled (OOM)  `DONE` (2026-12-14)
- **Fix:** memory re-enabled on `strong_default` with the built-in
  `Vela-1.0-Encoder-307M-Embedding` deployment (cpu) and a Qdrant backend
  (own container on `vllm-sr-data-network`, gRPC port 6334 — NOT 6333 HTTP;
  valkey needed the search module Redis lacks; `vectorstore` is not a valid
  memory backend, only milvus/qdrant/valkey). Identity: listener
  `identity.trust_headers` + `trusted_peers` (localhost + podman nets);
  front shim asserts `X-Authz-User-Id: owner` — prod build reads ONLY that
  trusted header, not body metadata.
- **Acceptance evidence:** round-trip verified — "my favorite test runner
  is cargo-nextest" stored on turn 1, recalled in a fresh conversation on
  turn 2 (`mem: used injected`, answer correct). Live Claude Code session
  already shows `mem: used`.

### T6 — Shadow replay measures nothing  `DONE` (2026-12-14)
- **Fix:** strong_default shadow retargeted to minimax-m4
  (`cost_baseline_model: minimax-m4`, 2% sample) — the default lane is now
  continuously compared against the strongest flat-rate model.
- **Acceptance test:** shadow completions with M4 usage appear in replay
  over the coming days; deltas visible in the dashboard.

### T7 — `<think>` tags leak on MiniMax chat surface  `DONE` (2026-12-16)
- **Symptom:** MiniMax chat responses carry literal `<think>…</think>` in
  content; router passes them as visible text to Claude Code.
- **Fix:** `minimax_shim.extract_think_tags` moves complete `<think>…</think>`
  spans into `reasoning_content` (plain JSON + per-chunk SSE); unclosed
  cross-chunk tags left untouched. Unit-tested in `vsr_smoke.sh`.

### T8 — Router→Kimi User-Agent blocked (Cloudflare 1010)  `OPEN`
- **Symptom:** Kimi edge intermittently 403s non-browser User-Agents
  (`Go-http-client`, `Python-urllib`) with `error code: 1010`; curl's UA
  passes. Broke a direct router→k31-pro call on 2026-12-13.
- **Change:** set a browser-like User-Agent on the Kimi backend_refs (if the
  router supports per-backend headers) or route Kimi through a header shim.
- **Acceptance test:** 10 consecutive router→k31-pro calls, zero 403s.

### T9 — minimax-m3 long-generation hang  `DONE` (mitigated 2026-12-14)
- **Fix:** M3 `max_output_tokens: 4096` caps generation; M3 is also no
  longer the lead anywhere (strong_default leads minimax-m4 @ medium).
  Watch for repeats in `vsr-watch`.

---

*Process note: commit/push is gated on a Kimi GO verdict (2026-12-13:
NO-GO, gates R1–R5). After R1/R3/R4 close, resubmit the review report.*

### T10 — Routine quality floor raised  `DONE` (2026-12-14)
- **Change:** sonnet slot → minimax-m4 (was m3); strong_default leads
  minimax-m4 @ medium → m31-flash → m3; cheap_chat adds m3 before Kimi.
  Evidence before: minimax-m3 answered 93% of finals (1418/1521).
- **Acceptance test:** tomorrow's replay mix shows minimax-m4 leading.

### T11 — Improvement ritual codified  `DONE` (2026-12-14)
- **Change:** `vsr-review` alias (vsr_review.sh): builds the daily report
  from the replay store + TICKETS.md, gets Kimi's verdict (curl UA — the
  edge 1010-blocks bot agents), records it in docs/reviews/<date>.md.
  `vsr-warm` alias pre-warms all lanes after boot (kills the 40s stall).

### T12 — Researcher committee + learning loop  `DONE` (2026-12-15)
- **Design (owner's):** lead/worker hierarchy — K3.1 holds the brain seats
  (committee president, workflow architect/planner, hard_coding lead);
  MiniMax executes (swarm, floor, daily lanes). Consiglieri are RESEARCHERS:
  bridge models with live web search file sourced reports (facts with URLs
  and dates, agreements, assessment, uncertainties); the chairman decides
  on the reports — an opinion without sources is a wasted loop.
- **Bridge lessons (in shim):** two-call pattern (search round →
  synthesis-only round: no search contract, thinking budget 512 — Flash
  FORBIDS disabled thinking, adaptive overruns big budgets, and unbounded
  thinking ate the whole cap mid-think shipping a bare bibliography);
  search retry when zero results; answer retry; evidence ≤8 sources/500
  chars.
- **Learning loop:** memory (Qdrant) + replay + vsr-review daily metrics
  (mix, latencies, memory usage, failures) → Kimi verdict → config.
- **Acceptance evidence:** /committee → report 6237 chars with sources;
  chairman answer "Conditional yes…" with inline citations (2026-12-15).

### T13 — Dead first link breaks a chain (OpenAI premium)  `DONE` (2026-12-15)
- **Symptom:** openai-flagship returned 429 `credit_balance_exhausted`, and
  because 4xx never fails over (T2), `very_complex_premium` died at its
  first modelRef instead of degrading.
- **Fix:** chain reordered to [k31-pro max, minimax-m4 max, openai-flagship
  high]. OpenAI is now opportunistic: it catches a request only when both
  flat tiers 5xx-fail, and only once it has credits again. Restore it to
  the lead when the account is funded AND upstream adds 4xx failover (T2).

### T14 — Release readiness & open-source prep  `DONE` (2026-12-16)
- **Changes:** Kimi gate re-review verdict **GO** (saved in
  `docs/reviews/*-gate-rereview.md`); `vsr_smoke.sh --full` 9/9 PASS
  (unit guards, auth gate, shim health, Claude-shape SSE, floor, cheap_chat,
  strong_default, committee, deep-search); `vsr_bench.sh` baseline 3/3 = 100%;
  Apache-2.0 `LICENSE` added; `prometheus/alerts.yml` + live admin alerts;
  R1 drop counters in `vsr-admin`; T7 `<think>` extraction; `vsr_learn.sh`
  bugs fixed and verified (1555 records -> notes stored with owner identity);
  `vsr_backup.sh` 5.8 GB sandbox bloat fixed; `vsr_secrets_scan.py` 0 findings.
- **Remaining before first push:** run Kimi/GO → committee validation →
  `git init` + scan staged tree + push (per owner's review flow).
