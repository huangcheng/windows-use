---
title: windows-use — Design Spec
date: 2026-05-26
status: Draft (pending user review)
version_target: v0.1
---

# windows-use — Design Spec

A Windows desktop automation MCP server. Drives the user's live Windows session
on behalf of an AI agent through a tiered tool surface: deterministic primitives
for vision-capable clients, and vision-assisted helpers for vision-blind ones.

Conceptually a sibling of midscene (browser/mobile UI automation by web-infra-dev)
and OpenAI's Computer Use — but Windows-native and exposed via the Model Context
Protocol so any MCP-capable agent can drive it.

---

## 1. Goals and non-goals

### Goals

- **Be the Windows execution layer for AI agents.** The calling agent (Claude
  Desktop, Codex CLI, Cursor, pi-mono, custom scripts) decides what to do; this
  server reliably does it on Windows.
- **Work with any vision-capable LLM**, configured by the user. No hard
  dependency on a specific provider.
- **Work with vision-blind agents too.** Tier 2 tools hide screenshots behind a
  text-only contract so CLI agents that can't paste images still benefit.
- **Be safe to point at the user's primary desktop.** Out-of-band abort,
  per-action policy, signed approval handoff to the calling agent.
- **Be installable with one command.** `uv tool install windows-use` and add one
  line to an MCP host config.
- **Be observable.** Every action is auditable to disk; the audit log is itself
  an MCP tool the agent can query.

### Non-goals (v1)

- **No cross-platform support.** Windows-only by design. macOS / Linux ports
  are conceivable but would replace UIA with Accessibility API / AT-SPI and are
  out of scope.
- **No internal agent loop in v1.** `run_task(goal)` (Tier 3) is **deferred to
  v0.2** — see §13.
- **No CUA-native protocol translation in v1.** OpenAI's `computer-use-preview`
  and Anthropic's `computer_*` tools have churning action formats; v1 uses a
  generic JSON-schema vision path that works with every model including CUA
  ones. Native CUA bindings deferred to v0.3.
- **No anti-cheat / DRM game support.** DirectInput-only paths and HID hooks
  block `SendInput` injection; documented but not fought.
- **No remote control.** Server binds 127.0.0.1 only and is not configurable to
  other addresses. Users wanting remote operation should layer Tailscale / RDP
  / a separate auth proxy in front, not flip a flag here.
- **No telemetry.** Audit log is local-only, never phones home.

### Threat model (explicit)

The server **trusts the calling agent**. The protections in §6 stop *runaway
loops* and *misfired actions*. They do not stop an adversarial / prompt-injected
agent. Defense-in-depth for that is the responsibility of the host application
and the user's broader OS controls (separate Windows account, Sandbox, etc.) —
same trust model as midscene and the two Computer Use products.

---

## 2. Primary use case

**AI agent control plane.** Long-running agentic workflows where the LLM is the
operator and the server is the executor. The calling agent's planning loop sees
the screen (or asks the server to see it for them) and emits actions; the
server performs them on Windows and returns structured results.

Concrete example: a user asks their MCP-host agent "open Notepad, type a haiku
about debugging, save it as `haiku.txt` on the desktop." The agent decomposes
this into a sequence of MCP tool calls; the server launches `notepad.exe`,
waits for the window, types the text, sends Ctrl+S, finds the filename input
in the Save dialog, types the filename, and confirms.

---

## 3. Architecture overview

A single Python process — the **MCP HTTP server** — bound to `127.0.0.1` with
bearer-token auth. Internally, four subsystems:

```
┌─────────────────────────── MCP HTTP Server (Streamable HTTP) ─────────────┐
│                                                                            │
│   MCP Tools Layer  (thin dispatchers, structured returns)                  │
│   ├─ Tier 1: screenshot, click, type, key, scroll, drag, launch, ...      │
│   └─ Tier 2: find, find_all, extract, assert, read_text                    │
│       (Tier 3 run_task — deferred to v0.2, see §13)                        │
│           │                                                                │
│           ▼                                                                │
│   ┌──────────────────┐   ┌──────────────────┐   ┌──────────────────┐     │
│   │  Locator         │   │  Executor        │   │  Vision Provider │     │
│   │  (UIA → vision)  │   │  (Win32 / UIA /  │   │  (OpenAI-compat, │     │
│   │  uiautomation +  │   │   SendInput /    │   │   fallback chain)│     │
│   │  fallback vision │   │   mss)           │   │                  │     │
│   └────────┬─────────┘   └────────┬─────────┘   └────────┬─────────┘     │
│            │                      │                      │                 │
│            └──────────────┬───────┴──────────────────────┘                 │
│                           ▼                                                │
│   ┌──────────────────────────────────────────────────────────────┐       │
│   │  Safety: abort hotkey · policy guard · approval tokens ·     │       │
│   │          audit log                                            │       │
│   └──────────────────────────────────────────────────────────────┘       │
│                                                                            │
└────────────────────────────────────────────────────────────────────────────┘
                                  ▲    │
                                  │    ▼
                          ┌────────────────────┐
                          │  Windows session   │
                          │  (Win32 + UIA)     │
                          └────────────────────┘
```

### Data flow — Tier 1 click

```
Client → tool.click(x,y) → safety.check_policy(window) → executor.input.click
                                                       → audit.record
                                                       → return {status:"ok",...}
```

### Data flow — Tier 2 find

```
Client → tool.find(desc)
       → locator.stage1_uia(desc)         (50–200 ms, no LLM)
       → if uia_score >= 0.7  : return uia result
       → else                 : locator.stage2_vision(desc, screenshot)
                                  → vision.provider.call_with_fallback(...)
                                  → parse {x,y,w,h,confidence}
                                  → return vision result
```

---

## 4. Tool surface

All tools return a structured result. Errors are never raw exceptions across
the MCP boundary — they are normal results discriminated by `status`:

```
{ "status": "ok",                ...payload }
{ "status": "needs_approval",    reason, preview, approval_token }
{ "status": "aborted_by_user",   reason, partial? }
{ "status": "policy_denied",     reason }                       # no override
{ "status": "model_unavailable", attempted, last_error }        # Tier 2 only
{ "status": "error",             code, message, retryable }
```

Every tool carries MCP standard annotations (`readOnlyHint`, `destructiveHint`,
`openWorldHint`) so well-behaved hosts gate them at protocol level.

### Tier 1 — Deterministic primitives (no LLM)

#### Pointer / keyboard

| Tool | Signature | Notes |
|------|-----------|-------|
| `click` | `(x, y, button="left", count=1) -> {ok, took_ms, source}` | `source`: `"uia"` if a UIA InvokePattern was used, else `"sendinput"` |
| `double_click` | `(x, y, button="left") -> {ok, took_ms}` | |
| `right_click` | `(x, y) -> {ok, took_ms}` | |
| `mouse_move` | `(x, y, duration_ms=0) -> {ok}` | `duration_ms=0` teleports |
| `mouse_down` | `(button="left") -> {ok}` | |
| `mouse_up` | `(button="left") -> {ok}` | |
| `drag` | `(x1, y1, x2, y2, button="left", duration_ms=300) -> {ok}` | |
| `scroll` | `(x, y, dx=0, dy=-3) -> {ok}` | wheel ticks |
| `type` | `(text, interval_ms=0) -> {ok, chars_typed}` | Unicode via `KEYEVENTF_UNICODE` |
| `key` | `(combo) -> {ok}` | `"ctrl+s"`, `"alt+f4"`, `"f2"`, etc. |

`click` has a subtle optimization (§5): when the coords fall on a UIA element
that exposes `InvokePattern` and the caller didn't pass `force_pixel_click=true`,
the server calls `element.Invoke()` instead of moving the mouse and clicking.
This works on minimized / off-screen / occluded elements and is faster.

#### Screen capture

| Tool | Signature | Notes |
|------|-----------|-------|
| `screenshot` | `(region="active_window") -> {png_b64, w, h, monitor, dpi, origin}` | `region`: `"active_window"` \| `"primary"` \| `"all"` \| `[x,y,w,h]` \| window handle |
| `get_screen_info` | `() -> {monitors:[...], primary, virtual_bounds}` | |
| `pixel_color` | `(x, y) -> {r, g, b}` | |

#### Window / process lifecycle

| Tool | Signature |
|------|-----------|
| `launch` | `(path, args=[], working_dir=None, wait_for_window=True) -> {pid, window_handle?}` |
| `wait_for_window` | `(title_regex, timeout_ms=10000) -> {handle, title, bounds}` |
| `list_windows` | `(visible_only=True) -> [{handle, title, process, bounds, visible}]` |
| `focus_window` | `(handle) -> {ok}` |
| `close_window` | `(handle, force=False) -> {ok}` |
| `get_window_bounds` | `(handle) -> {x, y, w, h, monitor}` |
| `set_window_bounds` | `(handle, x, y, w, h) -> {ok}` |
| `set_window_state` | `(handle, state) -> {ok}` — state ∈ `"min"`\|`"max"`\|`"normal"`\|`"hidden"` |

#### Clipboard

| Tool | Signature |
|------|-----------|
| `clipboard_read` | `() -> {text}` |
| `clipboard_write` | `(text) -> {ok}` |

#### Timing

| Tool | Signature |
|------|-----------|
| `wait` | `(ms) -> {ok}` |
| `wait_until_idle` | `(timeout_ms=3000) -> {ok, idle_for_ms}` — polls pixel diff between captures |

### Tier 2 — One vision call per tool

| Tool | Signature |
|------|-----------|
| `find` | `(description, region=None) -> {x, y, w, h, confidence, source}` |
| `find_all` | `(description, region=None) -> [{x, y, w, h, confidence, source}]` |
| `extract` | `(question, region=None, format="text") -> {value}` — `format` ∈ `"text"`\|`"json"`\|`"number"`\|`"bool"` |
| `assert` | `(condition, region=None) -> {ok: bool, reason: string}` |
| `read_text` | `(region=None) -> {text}` — UIA tree dump first; if empty, vision OCR |

`source` field in find results: `"uia"`, `"uia+vision"` (UIA candidate verified
by a yes/no vision call), or `"vision"`.

### Auxiliary

| Tool | Signature |
|------|-----------|
| `get_audit_log` | `(since=None, limit=100, task_id=None) -> [{ts, tool, params, result, screenshot?, ...}]` |
| `get_config` | `() -> {providers, fallback, allowlist, policy, ...}` — API keys redacted |
| `health_check` | `() -> {executor, uia, vision_models:[{name, ok, latency_ms}]}` |

### Annotation summary

| Hint | Tools |
|------|-------|
| `readOnlyHint` | `screenshot`, `get_screen_info`, `pixel_color`, `clipboard_read`, `list_windows`, `get_window_bounds`, `find`, `find_all`, `extract`, `assert`, `read_text`, `wait`, `wait_until_idle`, `wait_for_window`, `get_audit_log`, `get_config`, `health_check` |
| `destructiveHint` | every input-touching tool: `click`, `double_click`, `right_click`, `mouse_*`, `drag`, `scroll`, `type`, `key`, `clipboard_write`, `launch`, `close_window`, `focus_window`, `set_window_*` |
| `openWorldHint` | every tool (acts on the user's live desktop) |

---

## 5. Locator pipeline

`find(description, region)` is the load-bearing primitive that every Tier 2 path
depends on. Two stages, deterministic-first.

### Stage 1 — UIA tree walk (50–200 ms, no LLM)

1. Resolve scope from `region`:
   - `None` → focused window's UIA root
   - window handle → that window's root
   - `[x,y,w,h]` → all elements whose bounds overlap the rect
2. BFS the tree. Score each element vs the description:

| Signal | Weight |
|--------|-------:|
| Exact `Name` match (case-sensitive) | +1.00 |
| Case-insensitive `Name` match | +0.85 |
| `Name` contains all description tokens (any order) | +0.70 |
| `AutomationId` matches a token | +0.60 |
| `LocalizedControlType` matches (`"button"`, `"edit"`, …) | +0.30 |
| `ClassName` fuzzy match | +0.20 |
| `IsEnabled && IsKeyboardFocusable` | +0.10 |
| Off-screen / not visible | −0.50 |

3. Pick the top-scoring candidate:
   - score ≥ 0.7 → return immediately, `source = "uia"`
   - 0.4 ≤ score < 0.7 → keep as candidate, also run Stage 2 for verification
   - score < 0.4 → discard, go to Stage 2

**Note on scoring weights**: these are initial hypotheses. A v1 deliverable
(§9) is the *score-calibration corpus* — 20–30 captured screens across Outlook,
Excel, Edge, VS Code, Slack, Photoshop, system dialogs, web apps. Weights are
tuned against the corpus and reported as accuracy-per-element-type before
tagging v0.1.

### Stage 2 — Vision grounding (1–3 s, costs tokens)

1. Capture the region (active window if `region=None`).
2. **Verifier path** — if Stage 1 returned a low-confidence candidate, draw a
   faint rectangle on it and ask the model: "Is this the `<description>`?"
   Cheap (~100 output tokens). If yes, return the UIA candidate with
   `source = "uia+vision"`.
3. **Cold path** — otherwise send screenshot + prompt with strict JSON schema.
   Parse `{found, x, y, w, h, confidence}`. Translate coords (see §11 — DPI /
   multi-monitor). If `found && confidence ≥ 0.6` → return with
   `source = "vision"`. Else → `{status: "error", code: "element_not_found",
   attempted: ["uia", "vision"]}`.

### Caching

- **UIA tree cache** — per-window, invalidated on focus change or after
  `wait_until_idle` reports stability. Mainly useful for tight loops.
- **Find cache** — `(window_handle, description) → (element_id, score, ts)`,
  TTL 2 s. Avoids repeated `find("Save") → click → find("Save") → click`
  paying twice.
- **No screenshot caching** — stale pixels lead to clicks on the wrong thing.

### Localization

UIA `Name` properties are localized. `find("the Save button")` will not match
"Speichern" on German Windows via Stage 1; it falls through to Stage 2 and the
vision LLM resolves it. Performance asymmetry is accepted; users may write
their descriptions in their UI language to keep Stage 1 fast.

---

## 6. Safety subsystem

Three independent mechanisms, layered. Server policy is **strict by default,
fail closed, no server-owned UI on the user's desktop**.

### 6.1 Abort hotkey (out-of-band kill switch)

Background thread (`safety/hotkey.py`) polls every 50 ms:

- Mouse to top-left corner (`x < 5 && y < 5` for 200 ms continuously) — the
  pyautogui "failsafe corner" convention
- Global hotkey `Ctrl+Alt+Esc` registered via `RegisterHotKey` (pywin32)

Either signal sets a process-wide `abort_flag`. Every destructive Tier 1
primitive checks the flag before executing and between sub-steps of waitable
operations (`type` between key events, `drag` between interpolated mouse
positions). On trip, in-flight calls return:

```
{ "status": "aborted_by_user",
  "reason": "corner_failsafe" | "hotkey",
  "partial": { ... what was done so far ... } }
```

**Reset**: server clears `abort_flag` only on the next tool call that explicitly
passes `acknowledge_abort=true`. Forces the agent to surface the abort to its
user before continuing — silent retries after an abort are blocked.

This is the **only direct user → server channel**. Everything else routes
through the agent.

### 6.2 Policy guard

Synchronous check before any destructive primitive runs. Reads from `config.policy`:

```toml
[policy]
allowed_processes = []                           # empty = unrestricted
allowed_window_titles_regex = []
forbidden_processes = ["lsass.exe", "winlogon.exe"]
forbidden_window_titles_regex = ["UAC", "Windows Security"]
warn_on_multiline_type = true
warn_on_long_drag = true                          # > 500 px
warn_on_high_speed_clicks = true                  # > 5 clicks/sec sustained
warn_on_unrecognized_window = true
warn_on_focus_change_mid_task = true              # for Tier 3 (v0.2)
```

Decision matrix:

| Situation | Result |
|-----------|--------|
| Process is forbidden | `policy_denied` — **no approval token** can override |
| Process is on allowlist (or allowlist empty) and no heuristic tripped | execute |
| Process not on allowlist | `needs_approval` with `approval_token` |
| Heuristic tripped (multi-line type, long drag, etc.) | `needs_approval` with `approval_token` |
| Focus changed since the action was planned (Tier 3) | `needs_approval` with `reason: "focus_changed"` |

### 6.3 Approval token

When a tool returns `needs_approval`, the result includes:

```json
{
  "status": "needs_approval",
  "reason": "process_not_in_allowlist",
  "preview": { "tool": "click", "params": {...}, "target_window": {...} },
  "approval_token": "01HX...base64..."
}
```

Token is HMAC-signed (server secret rotates per server start) over
`(tool, params, target_window_handle, ts)`. Single-use. 5-minute TTL. The agent
surfaces this through its own user channel (Claude Desktop dialog, CLI prompt,
etc.); if the user approves, the agent retries the tool call with
`approval_token=<value>` as an extra parameter. Server validates the token
matches the exact params + window + recency before executing.

**The server never opens its own UI on the user's desktop** — no toasts, no
dialogs, no countdowns. The agent owns the user relationship.

### 6.4 Audit log

Append-only JSONL at `~/.windows-use/audit/YYYY-MM-DD.jsonl`. One entry per
tool invocation:

```json
{
  "ts": "2026-05-26T13:45:02.123Z",
  "request_id": "01HX...",
  "client_info": { "name": "claude-desktop", "version": "..." },
  "tool": "click",
  "params": { "x": 612, "y": 384 },
  "target_window": { "handle": "0x...", "title": "Untitled - Notepad",
                     "process": "notepad.exe" },
  "policy": { "allowlist_hit": true, "heuristics_tripped": [] },
  "result": { "status": "ok", "took_ms": 18 },
  "screenshot_path": null,
  "model_used": null,
  "fallback_chain": []
}
```

Screenshots from `screenshot()` calls and (in v0.2) `run_task` are stored
separately under `~/.windows-use/audit/shots/YYYY-MM-DD/` and referenced by path.
Retention default: 30 days, configurable.

`get_audit_log(...)` is a Tier-1 read-only MCP tool — the agent can surface
"here's what I just did" to its user without leaving the conversation.

### 6.5 Lifecycle events also logged

`server_start` (version + config hash + providers), `server_stop`,
`client_connect` / `client_disconnect` (name + version), `abort_triggered`.

---

## 7. Transport & lifecycle

### 7.1 Transport

**MCP transport: Streamable HTTP** (current MCP spec; replaces the older
HTTP+SSE pair). Implemented via the official Python `mcp` package.

Bind:
```
host = "127.0.0.1"   # hard-coded, NOT configurable to non-loopback
port = 47823         # default; configurable; auto-finds next free port if taken
```

Hard-coded loopback is deliberate. Anyone needing remote control should put a
real auth layer in front (Tailscale, RDP, a proxy with SSO) — flipping a
config flag is the wrong UX for that.

### 7.2 Authentication

Loopback is not trust-free on multi-user Windows. On first run the server
generates a 256-bit token and writes it to:

```
%LOCALAPPDATA%\windows-use\auth.token
```

File ACL is restricted to the current user (via `icacls` / `SetSecurityInfo`).
Every MCP request must carry `Authorization: Bearer <token>`. Clients
discover the token by reading the same file — only same-user processes have
read access.

CORS: disabled. The server is not a browser API.

### 7.3 Lifecycle: single live instance

At most one server process at a time, enforced by:

1. **Named mutex** `Global\WindowsUse_Server_Mutex` (CreateMutex via pywin32).
   The first process to acquire it with `INITIAL_OWNER=true` wins; others see
   `ERROR_ALREADY_EXISTS` and exit cleanly.
2. **Lock file** `%LOCALAPPDATA%\windows-use\server.lock` containing PID, port,
   and start timestamp.
3. **Discovery file** `%LOCALAPPDATA%\windows-use\server.json`:
   ```json
   { "url": "http://127.0.0.1:47823/mcp", "pid": 12345, "started_at": "..." }
   ```

### 7.4 Four ways to start the server

All converge on the same long-lived HTTP process:

```
1. Manual foreground:  windows-use serve
2. Manual detached:    windows-use serve --detach
3. User autostart:     shortcut to (2) in shell:startup / Task Scheduler
4. Agent-driven shim:  windows-use mcp-stdio
```

**Path 4 is the zero-touch first-run path.** Many MCP hosts launch a stdio
subprocess rather than dialing an HTTP URL. The `mcp-stdio` command is a thin
shim that:

```
mcp-stdio
   │
   ▼
1. Check mutex + PID lock → server running?
2. If not: spawn `windows-use serve --detach` and wait for /healthz
3. Read token + URL from server.json
4. Pump MCP frames stdio ↔ HTTP (Streamable HTTP) for the parent process
```

Result: an MCP host with only stdio support drops `windows-use mcp-stdio` into
its config and it Just Works.

### 7.5 Idle shutdown

```toml
[server]
idle_shutdown_minutes = 30
```

When the last MCP client disconnects, a timer starts. If no client connects
before it fires, the server logs `server_stop_idle`, releases the mutex,
deletes `server.json`, and exits cleanly. Setting `idle_shutdown_minutes = 0`
disables the timer ("daemon mode" for power users).

### 7.6 CLI commands

```
windows-use serve [--port N] [--detach] [--config PATH] [--log-level LEVEL]
windows-use mcp-stdio                  # stdio shim with auto-spawn
windows-use ensure-running             # spawn if needed; print URL; exit 0
windows-use status                     # PID, port, uptime, idle countdown
windows-use stop                       # POST /admin/shutdown w/ token
windows-use install-service            # v0.2 — register a Windows service
```

### 7.7 Race conditions

Two agents launch `mcp-stdio` simultaneously, server cold:

1. Both shims see "not running"
2. Both spawn `serve --detach`
3. Mutex acquisition is **inside** the server process. First one wins; second
   sees `ERROR_ALREADY_EXISTS`, exits.
4. Both shims then poll `/healthz` (10 s timeout), read the same `server.json`,
   proceed.

---

## 8. Configuration

### 8.1 Sources & precedence

In order (later overrides earlier):

```
1. Built-in defaults
2. ~/.windows-use/config.toml          (created on first run with documented defaults)
3. Environment variables               (see 8.3)
4. CLI flags
```

### 8.2 Config schema (annotated, with defaults)

```toml
[server]
port = 47823
idle_shutdown_minutes = 30
log_level = "info"          # "debug" | "info" | "warn" | "error"

[[providers]]
name     = "openai"
base_url = "https://api.openai.com/v1"
api_key  = "${OPENAI_API_KEY}"          # env-var expansion supported
models   = ["gpt-4o", "gpt-4o-mini"]

[[providers]]
name     = "ollama"
base_url = "http://127.0.0.1:11434/v1"
api_key  = "ollama"
models   = ["qwen2.5-vl:7b"]

# Flattened fallback order; defaults to declaration order.
fallback = [
  "openai/gpt-4o",
  "openai/gpt-4o-mini",
  "ollama/qwen2.5-vl:7b",
]

[policy]
allowed_processes = []
allowed_window_titles_regex = []
forbidden_processes = ["lsass.exe", "winlogon.exe"]
forbidden_window_titles_regex = ["UAC", "Windows Security"]
warn_on_multiline_type = true
warn_on_long_drag = true
warn_on_high_speed_clicks = true
warn_on_unrecognized_window = true

[audit]
dir = "~/.windows-use/audit"
retention_days = 30
screenshot_format = "png"     # "png" | "webp"
```

### 8.3 Environment variables

| Variable | Purpose |
|----------|---------|
| `OPENAI_BASE_URL` | Zero-config provider URL (default: `https://api.openai.com/v1`) |
| `OPENAI_API_KEY` | Zero-config API key |
| `OPENAI_MODEL` | Comma-separated fallback chain (e.g., `gpt-4o,gpt-4o-mini`) |
| `WINDOWS_USE_CONFIG` | Override config file path |
| `WINDOWS_USE_PORT` | Override server port |
| `WINDOWS_USE_LOG_LEVEL` | `debug` \| `info` \| `warn` \| `error` |
| `WINDOWS_USE_TEST_API_KEY` | (test suite only) credential for live tests |

**Env-only mode** is fully functional: with just `OPENAI_API_KEY` set, the
server starts with `gpt-4o` as the single model, no config file required.

### 8.4 Provider adapter

```python
class VisionProvider(Protocol):
    name: str
    base_url: str
    api_key: str

    async def chat(
        self,
        model: str,
        messages: list[Message],
        response_schema: dict | None,
        timeout_s: float,
    ) -> ChatResponse:
        """
        Raises: TimeoutError, HTTPError, MalformedResponse, SchemaMismatch
        """
```

One concrete impl for v1: `OpenAICompatibleProvider`. Covers OpenAI, Azure
OpenAI, Ollama, vLLM, LM Studio, DeepSeek, Together, DashScope (Qwen),
GLM-via-compat-endpoint. Anthropic users go via LiteLLM proxy.

### 8.5 Fallback executor

```python
async def call_with_fallback(
    fallback_chain: list[ModelSpec],
    messages, schema, timeout_s,
) -> tuple[ChatResponse, ModelUsed, list[Attempt]]:
    attempts = []
    for spec in fallback_chain:
        try:
            resp = await spec.provider.chat(spec.model, messages, schema, timeout_s)
            return resp, spec, attempts
        except Http429:
            await sleep(2 ** len(attempts))   # one backoff retry
            try:
                resp = await spec.provider.chat(spec.model, messages, schema, timeout_s)
                return resp, spec, attempts
            except Exception as e:
                attempts.append(Attempt(spec, f"429-then-{e}"))
        except (TimeoutError, Http5xx, MalformedResponse, SchemaMismatch) as e:
            attempts.append(Attempt(spec, str(e)))
    raise AllProvidersFailed(attempts)
```

Per-turn semantics: every Tier 2 call walks the full chain. Turn N may need
fallback model #2 while turn N+1 succeeds with #1.

---

## 9. Tech stack & dependencies

### Runtime

```
python              >= 3.11
mcp[server]         official MCP Python SDK, Streamable HTTP support
pywin32             Win32 APIs: process, window, clipboard, DPI, RegisterHotKey,
                    named mutex
uiautomation        UIA tree walking (yinkaisheng's package)
mss                 fast multi-monitor screen capture
httpx               async HTTP for vision provider calls
pydantic            config schema + structured tool I/O
typer               CLI (`windows-use serve`, `mcp-stdio`, …)
tomli-w             writing the default config file on first run
                    (stdlib tomllib for reading)
```

`SendInput` mouse/keyboard injection is implemented in-tree via ctypes
(`executor/input.py`, ~150 lines). **Not using `pyautogui` or `pynput`** for
input — see §14 for rationale.

### Build / package

```
uv                  packaging & install
ruff                lint
pyright             type-check (strict on src/, lenient on tests/)
pytest              tests
pytest-asyncio      async test support
```

### Why not AutoIt

Originally considered. Replaced with the pure-Python stack above because:

- One install command (`uv tool install windows-use`) instead of two (uv +
  AutoIt v3 download)
- Direct error handling (Python exceptions, not COM HRESULTs)
- Easier testing (clean Python boundaries to mock)
- `uiautomation.Element.Click()` (UIA `InvokePattern`) works on minimized /
  off-screen / occluded elements — AutoIt's `MouseClick` requires the target
  to be visible and reachable
- Smaller footprint, no separate runtime

### Why not `pyautogui` / `pynput` for input

- `SendInput` with `KEYEVENTF_UNICODE` types any character without
  keyboard-layout games; `pyautogui.typewrite` chokes on non-ASCII
- `SendInput` works against DirectInput / some UWP apps that `pynput`'s
  scancode path can't reach
- Modifier-combo timing is reliable; `pyautogui.hotkey` has known bugs with
  some `ctrl+shift+...` sequences
- Input injection is security-sensitive; ~150 lines of in-tree ctypes is
  easier to audit than a transitive dependency

---

## 10. Project structure

```
windows-use/
├── pyproject.toml                  # uv-managed, declares `windows-use` script
├── README.md
├── LICENSE
├── src/
│   └── windows_use/
│       ├── __init__.py
│       ├── __main__.py             # `python -m windows_use` → CLI
│       ├── cli.py                  # serve, mcp-stdio, status, stop, ensure-running
│       │
│       ├── server/                 # HTTP MCP server
│       │   ├── app.py              # Streamable HTTP entrypoint via mcp SDK
│       │   ├── auth.py             # bearer token gen + verification
│       │   ├── lifecycle.py        # mutex, lock file, idle shutdown, /healthz
│       │   └── shim.py             # stdio → HTTP pump for `mcp-stdio`
│       │
│       ├── tools/                  # ONE file per MCP tool; thin dispatchers
│       │   ├── tier1/
│       │   │   ├── click.py
│       │   │   ├── type_.py
│       │   │   ├── key.py
│       │   │   ├── screenshot.py
│       │   │   ├── launch.py
│       │   │   ├── window.py       # list/focus/close/bounds/state
│       │   │   ├── clipboard.py
│       │   │   └── timing.py       # wait, wait_until_idle, wait_for_window
│       │   ├── tier2/
│       │   │   ├── find.py            # find + find_all
│       │   │   ├── extract.py
│       │   │   ├── assert_.py
│       │   │   └── read_text.py
│       │   └── aux/
│       │       ├── audit_log.py       # get_audit_log
│       │       ├── config.py          # get_config
│       │       └── health.py          # health_check
│       │
│       ├── locator/                # core IP — §5
│       │   ├── pipeline.py
│       │   ├── uia.py              # tree walk + scoring (weights here)
│       │   ├── vision.py           # screenshot → JSON coords via provider
│       │   └── cache.py
│       │
│       ├── executor/               # Windows-side execution
│       │   ├── input.py            # SendInput wrapper (ctypes)
│       │   ├── windows.py          # process / window / clipboard / DPI
│       │   └── capture.py          # mss-based screen capture
│       │
│       ├── vision/                 # provider abstraction
│       │   ├── provider.py         # Protocol + OpenAICompatibleProvider
│       │   └── fallback.py         # call_with_fallback
│       │
│       ├── safety/
│       │   ├── policy.py           # allowlist + heuristics + token signing
│       │   ├── hotkey.py           # corner-watch + Ctrl+Alt+Esc background thread
│       │   └── audit.py            # JSONL writer + screenshot store
│       │
│       └── config/
│           ├── loader.py           # TOML + env + CLI merge
│           └── schema.py           # pydantic models for the config tree
│
├── tests/
│   ├── unit/                       # platform-agnostic, no Windows API, no LLM
│   ├── integration/                # Windows-only, real APIs, no LLM
│   ├── live/                       # gated (pytest -m live); needs real LLM keys
│   └── fixtures/
│       ├── screenshots/            # UIA scoring corpus
│       ├── uia_trees/              # recorded UIA snapshots (JSON)
│       └── vision_responses/       # canned LLM responses per fixture
│
├── tools/dev/
│   ├── record-uia.py               # capture UIA tree of a target window
│   ├── record-vision.py            # capture LLM response for a (screenshot, prompt) pair
│   └── score-tune.py               # report find() accuracy against the corpus
│
├── docs/
│   └── superpowers/specs/2026-05-26-windows-use-design.md   ← this file
│
└── .github/workflows/
    ├── ci-windows.yml              # unit + integration on Windows runners
    └── release.yml                 # tag → uv publish to PyPI
```

### Module boundaries

- `tools/*` are *thin*: validate, dispatch to `executor` / `locator`, return
  structured response. No business logic.
- `locator/*` knows nothing about MCP — pure "description → coords."
- `executor/*` knows nothing about LLMs — pure "coords → Windows action."
- `vision/*` knows nothing about Windows — pure "prompt + image → JSON."
- `safety/*` is called by tools, never by the lower layers.

Each module is independently testable. This is the foundation of the TDD
approach in §11.

---

## 11. Coordinate space, DPI, multi-monitor

The server locks itself to `PER_MONITOR_AWARE_V2` at startup via
`SetProcessDpiAwarenessContext`. Without this, coordinate math silently breaks
on mixed-DPI multi-monitor setups (laptop + external 4K is the canonical case).

`screenshot()` returns `{png_b64, w, h, monitor, dpi, origin}`. `origin =
(x, y)` is the captured region's top-left in **virtual desktop coordinates**.
Vision-returned coords are interpreted relative to that origin and translated
back to virtual coords before any click. The server verifies the target
monitor's DPI hasn't changed since capture; if it has (rare: hotplug),
returns `{status: "error", code: "dpi_changed"}`.

Virtual desktops (Win+Ctrl+arrow) are handled best-effort: capture only on
the desktop hosting the focused window. Cross-desktop targeting is undefined
behavior — logged as a warning, not an error.

### UAC-elevated targets

If the server is not elevated and the target window is, `SendInput` silently
no-ops (Windows UIPI). The server detects this case (window's elevation level
queried via `GetTokenInformation`) and returns
`{status: "policy_denied", reason: "target_elevated_server_not"}` so the agent
doesn't loop forever clicking nothing.

---

## 12. Testing strategy (TDD)

Three layers, gated by the previous. Every tool starts as a failing test
against its public signature; implementation follows.

### 12.1 Unit (no Windows API, no LLM)

Target: **90%+ coverage**. Runs on any platform in seconds.

| Test file | Covers |
|-----------|--------|
| `test_config.py` | TOML/env/CLI merge precedence, env-var expansion, validation errors |
| `test_fallback.py` | `call_with_fallback` with mocked providers — verifies chain advances on each error type, retries 429 once, returns `AllProvidersFailed` last |
| `test_policy.py` | allowlist, forbidden list, heuristic triggers, token sign/verify, replay rejection |
| `test_audit.py` | JSONL append, daily rotation, retention pruning, redaction of API keys |
| `test_uia_scoring.py` | Recorded UIA trees + descriptions → assert top match |
| `test_locator_pipeline.py` | Mocked UIA + vision → asserts correct stage selection |
| `test_action_schema.py` | (v0.2 prep) action-envelope parsing, with tests skipped in v1 |

### 12.2 Integration (Windows-only, real APIs, no LLM)

Target: **every Tier 1 tool tested against at least one real app**. Always-present Windows apps only — `notepad.exe`, `calc.exe`, `mspaint.exe`, `cmd.exe`. Runs on
`windows-latest` GitHub runners and locally before merge.

| Test | Validates |
|------|-----------|
| `test_click_notepad.py` | launch Notepad, find File menu, click, assert dropdown open |
| `test_type_unicode.py` | type `"héllo 你好 🎉"`, clipboard-read, assert exact |
| `test_window_lifecycle.py` | launch → wait_for_window → focus → close |
| `test_find_real_apps.py` | UIA-only `find()` on Notepad, Calculator, Edge |
| `test_screenshot_dpi.py` | Capture under mocked DPI scale factors |
| `test_hotkey_abort.py` | Simulate corner-touch, verify `abort_flag` and tool returns `aborted_by_user` |
| `test_single_instance.py` | Start two `serve` processes; second exits cleanly |
| `test_stdio_shim_autospawn.py` | `mcp-stdio` cold start → server spawns → frames pumped |
| `test_idle_shutdown.py` | Disconnect last client → server exits within timer |

### 12.3 Live (gated, needs real LLM credentials)

Run only with `pytest -m live`. Skipped cleanly when `WINDOWS_USE_TEST_API_KEY`
is absent.

| Test | Validates |
|------|-----------|
| `test_find_with_vision.py` | For each fixture screenshot, `find()` a known element; assert coords within ±20 px of ground truth |
| `test_extract_with_vision.py` | Fixture screenshots with known answers; assert `extract()` match |
| `test_fallback_live.py` | Point first provider at broken URL; verify chain advances |

### 12.4 TDD loop per tool

```
1. Write the test against the public tool signature                   (red)
2. Implement the tool stub that returns the right shape               (red, structurally)
3. Wire to the underlying executor/locator/vision module              (green)
4. Add edge cases: invalid params, policy denial, abort mid-action,
   model_unavailable                                                  (red → green)
5. Refactor                                                           (green stays green)
```

### 12.5 Fixture management

- **Screenshot corpus** — `tests/fixtures/screenshots/`, ~30 PNGs spanning
  Office, Edge, VS Code, Slack, Photoshop, system dialogs, web apps.
- **UIA trees** — recorded once via `tools/dev/record-uia.py`, stored as JSON
  next to the PNG.
- **Vision responses** — recorded once per `(screenshot, prompt)` via
  `tools/dev/record-vision.py`, played back deterministically in unit tests.
- When provider output for a fixture changes (model update, schema change),
  re-record explicitly — never auto-update — so corpus shifts are PR-reviewed.

### 12.6 Score-calibration deliverable

Before tagging v0.1: run `tools/dev/score-tune.py` against the corpus, tune
the §5 scoring weights, commit the updated weights and a per-element-type
accuracy report under `docs/`. UIA scoring weights are *not* final until this
exercise lands.

### 12.7 Non-goals for the test suite

- No anti-cheat / DRM games in the integration set.
- No real Outlook / Excel / Slack login flows (fragile across CI).
- No multi-monitor in CI — covered in the manual pre-release checklist.

---

## 13. Versioning & scope

### v0.1 (this spec — initial ship)

- All of §3 architecture
- All of §4 Tier 1 + Tier 2 tools
- §5 locator pipeline
- §6 safety subsystem in full
- §7 transport + lifecycle + four start paths + idle shutdown
- §8 config (env + TOML + CLI)
- §10 project structure
- §11 DPI / multi-monitor handling
- §12 testing strategy at all three layers
- Score-calibration corpus tuned and committed

### v0.2 (next iteration)

- **Tier 3 `run_task` agent loop** — generic JSON-schema action envelope,
  per-turn fallback, pause/resume via approval token, disk-backed task state,
  `budget_seconds` + `max_steps` + `budget_usd`.
- `windows-use install-service` — register as a real Windows service.
- PyInstaller-bundled single-exe distribution for non-Python users.

### v0.3 and beyond

- **CUA-native protocol translation** — detect `gpt-4o-computer-use-preview` /
  `claude-*-computer-use-*` and use their native action formats instead of the
  generic JSON schema.
- Cross-platform port (macOS Accessibility API, Linux AT-SPI) — would require
  rewriting `executor/*` and `locator/uia.py`.

### Out of scope, permanently

- Remote / non-loopback binding
- Anti-cheat / DRM game support
- Telemetry / phone-home

---

## 14. Open risks & mitigations

| Risk | Mitigation |
|------|------------|
| UIA scoring weights wrong for real apps | Score-calibration corpus (§12.6) gates v0.1 release |
| Vision token cost surprises users | Document per-call cost ranges in README; in v0.2, `budget_usd` parameter for Tier 3 |
| Provider API churn (especially CUA-native) | v1 uses generic JSON-schema — works across all providers; CUA-native deferred to v0.3 when APIs stabilize |
| `SendInput` blocked by UAC elevation | Detected & returned as `policy_denied`; documented limitation |
| Anti-cheat / DRM games | Documented as unsupported |
| Token compromise | Token regenerates on cold server start; `windows-use stop` then restart for recovery; no in-flight rotation |
| Long-tail multi-monitor bugs | Manual pre-release checklist; users can report with `get_screen_info` output for triage |
| `mcp-stdio` shim race conditions | Mutex inside server process — handled (§7.7) |

---

## 15. Glossary

- **MCP** — Model Context Protocol; JSON-RPC-over-transport for AI agents to
  invoke tools.
- **Streamable HTTP** — current MCP HTTP transport (replaces older HTTP+SSE
  pair).
- **UIA** — UI Automation, Microsoft's Windows accessibility API. Exposes a
  tree of programmatic UI elements.
- **CUA** — Computer Use Agent. OpenAI's `computer-use-preview` and Anthropic's
  `computer_*` tools — vision models specifically trained to emit grounded
  desktop actions.
- **Tier 1 / Tier 2 / Tier 3** — this spec's terms. Tier 1 = no LLM needed;
  Tier 2 = one LLM call per tool, hides screenshots from clients; Tier 3 =
  full agent loop inside server (v0.2).
- **`needs_approval`** — structured tool result indicating policy requires
  user consent before the action runs. Includes a signed `approval_token` the
  agent presents on retry.
- **Allowlist** — set of process names / window-title regexes the server may
  act on without `needs_approval`.
- **Score-calibration corpus** — curated set of screenshots + UIA trees used
  to tune the §5 locator scoring weights.

---

*End of design spec. Next step: writing-plans skill produces the implementation
plan from this document.*
