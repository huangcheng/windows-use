# Phase 11 — Release prep

README, CI workflows (unit on every push; integration on Windows runners), and tag `v0.1.0`. This phase assumes Phase 10's score-calibration corpus is collected and the harness reports ≥ 95% top-1 accuracy (spec §12.6).

Refer to the parent index for conventions.

---

## Task 11.1: README

**Files:**
- Create: `README.md`

The user's instructions in the parent system prompt say to avoid creating documentation files unless asked. The spec explicitly requires a README so that `pyproject.toml`'s `readme = "README.md"` resolves, and so the `uv tool install` workflow shows useful text. This is the one README in v0.1.

- [ ] **Step 1: Write the README**

`README.md`:
```markdown
# windows-use

Windows desktop automation MCP server. Drives the user's live Windows session
on behalf of an AI agent through:

- **Tier 1** — deterministic primitives (`click`, `type`, `screenshot`,
  `launch`, `wait_for_window`, ...). No LLM required.
- **Tier 2** — vision-assisted helpers (`find`, `extract`, `assert`, `read_text`).
  Uses a user-configured OpenAI-compatible vision model with fallback chain.

Tier 3 (`run_task` agent loop) is planned for v0.2.

Conceptually a Windows-native sibling of [midscene](https://github.com/web-infra-dev/midscene)
and the OpenAI / Anthropic Computer Use products, exposed via MCP so any
MCP-capable agent (Claude Desktop, Codex CLI, Cursor, custom scripts) can
drive it.

## Install

```
uv tool install windows-use
```

## Configure

Zero-config mode reads OpenAI-compatible env vars:

```
OPENAI_API_KEY=sk-...
OPENAI_BASE_URL=https://api.openai.com/v1   # optional
OPENAI_MODEL=gpt-4o,gpt-4o-mini             # comma-separated fallback chain
```

Multi-provider setup uses `~/.windows-use/config.toml` — the file is created
on first run with documented defaults.

## Start the server

```
windows-use serve              # foreground; ctrl-C to stop
windows-use serve --detach     # detach and return when listening
windows-use status             # show running pid/port/discovery
windows-use stop               # SIGTERM the running server
windows-use mcp-stdio          # stdio shim that auto-spawns the HTTP server
```

The HTTP server binds **127.0.0.1 only** and requires a bearer token
written to `%LOCALAPPDATA%\windows-use\auth.token` (user-only ACL).
Discovery JSON at `%LOCALAPPDATA%\windows-use\server.json`.

## Use from an MCP client

Stdio (Claude Desktop, Cursor, others):

```jsonc
// claude_desktop_config.json
{
  "mcpServers": {
    "windows-use": {
      "command": "windows-use",
      "args": ["mcp-stdio"]
    }
  }
}
```

HTTP-aware clients: read `server.json` for the URL and `auth.token` for the
bearer token.

## Safety model

- **Abort hotkey**: move mouse to top-left corner, or `Ctrl+Alt+Esc`.
  Halts any in-flight tool call and blocks further calls until the next
  one explicitly passes `acknowledge_abort=true`.
- **Policy guard**: allowlist / forbidden list / heuristics
  (multi-line `type`, long drag, etc.) — violations return
  `needs_approval` with a signed approval token; the calling agent
  surfaces it to its user. The server **never opens user-facing UI**.
- **Audit log**: append-only JSONL at `~/.windows-use/audit/`, with
  daily rotation and 30-day retention. Queryable via `get_audit_log`.

See `docs/superpowers/specs/2026-05-26-windows-use-design.md` for the full
design.

## License

MIT.
```

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: README"
```

---

## Task 11.2: CI — unit tests on every push

**Files:**
- Create: `.github/workflows/ci-windows.yml`

Run unit tests on every push/PR. Integration tests run on Windows runners
on PRs targeting `main`. Live tests are off CI entirely (require credentials).

- [ ] **Step 1: Write the workflow**

`.github/workflows/ci-windows.yml`:
```yaml
name: CI

on:
  push:
    branches: [main]
  pull_request:
    branches: [main]

jobs:
  unit:
    name: Unit tests
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          python-version: "3.11"
      - run: uv sync --extra dev
      - run: uv run ruff check src tests
      - run: uv run pyright src
      - run: uv run pytest tests/unit -v

  integration:
    name: Integration (Windows)
    runs-on: windows-latest
    needs: unit
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          python-version: "3.11"
      - run: uv sync --extra dev
      - run: uv run pytest tests/integration -v -m integration
```

- [ ] **Step 2: Commit**

```bash
git add .github/workflows/ci-windows.yml
git commit -m "ci: unit on ubuntu, integration on windows-latest"
```

---

## Task 11.3: CI — release workflow

**Files:**
- Create: `.github/workflows/release.yml`

Tag-triggered build + publish to PyPI via `uv publish`.

- [ ] **Step 1: Write the workflow**

`.github/workflows/release.yml`:
```yaml
name: Release

on:
  push:
    tags:
      - "v*"

jobs:
  release:
    runs-on: ubuntu-latest
    environment: pypi
    permissions:
      id-token: write   # for trusted publishing
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          python-version: "3.11"
      - run: uv build
      - run: uv publish
```

- [ ] **Step 2: Commit**

```bash
git add .github/workflows/release.yml
git commit -m "ci: tag-triggered PyPI release workflow"
```

---

## Task 11.4: Bump version and tag

**Files:**
- Modify: `pyproject.toml` (version)
- Modify: `src/windows_use/__init__.py` (version)

- [ ] **Step 1: Confirm release readiness**

Run: `uv run pytest tests/unit -v`
Expected: all green.

Run: `uv run pytest tests/integration -v -m integration` (on Windows host)
Expected: all green.

Run: `uv run python tools/dev/score-tune.py`
Expected: top-1 accuracy ≥ 95%.

If any of the above fail, do not tag. Fix and re-verify.

- [ ] **Step 2: Bump version to 0.1.0**

In `pyproject.toml`:
```toml
version = "0.1.0"
```

In `src/windows_use/__init__.py`:
```python
__version__ = "0.1.0"
```

- [ ] **Step 3: Update the smoke test**

Modify `tests/unit/test_smoke.py`:
```python
from windows_use import __version__


def test_version_is_set() -> None:
    assert __version__ == "0.1.0"
```

Run: `uv run pytest tests/unit/test_smoke.py -v`
Expected: 1 passed.

- [ ] **Step 4: Commit and tag**

```bash
git add pyproject.toml src/windows_use/__init__.py tests/unit/test_smoke.py
git commit -m "release: v0.1.0"
git tag -a v0.1.0 -m "windows-use v0.1.0 — Tier 1 + Tier 2 ship"
```

- [ ] **Step 5: Push** (only after user approval — destructive on shared remote)

```bash
git push origin main
git push origin v0.1.0
```

The release workflow takes over from `git push origin v0.1.0`.

---

End of Phase 11. v0.1.0 is live on PyPI and `uv tool install windows-use`
works for end users.
