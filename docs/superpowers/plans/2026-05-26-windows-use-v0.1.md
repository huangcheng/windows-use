# windows-use v0.1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the v0.1 ship of the windows-use MCP server — a Windows desktop automation server exposing Tier 1 deterministic primitives plus Tier 2 vision-assisted helpers via Streamable HTTP MCP.

**Architecture:** Single Python process, HTTP-only on 127.0.0.1 with bearer-token auth and single-instance mutex. Layered modules: `executor` (Win32/SendInput/mss) → `safety` (audit/policy/abort) → `tools` (thin MCP dispatchers) → `server` (HTTP transport + lifecycle). `locator` (UIA + vision fallback) and `vision` (OpenAI-compatible provider with model fallback) plug in for Tier 2. Tier 3 `run_task` deferred to v0.2.

**Tech Stack:** Python 3.11+, `mcp` (official SDK, Streamable HTTP), `pywin32`, `uiautomation`, `mss`, `httpx`, `pydantic` v2, `typer`, `tomli-w`. Distributed via `uv tool install`.

**Reference spec:** `docs/superpowers/specs/2026-05-26-windows-use-design.md` (commit `67dd3c3`). All section references below (§N) point to this spec.

---

## Plan organization

The plan is split into **11 phases**, executed in order. This file contains Phase 0 (project scaffold) and a phase-by-phase task index. The full task content for each phase is in `docs/superpowers/plans/2026-05-26-windows-use-v0.1/phase-N.md`.

The split keeps each phase file under 600 lines and lets you (or a subagent) load only the phase being worked on. **Read this index first, then open the phase file when starting that phase.**

### Phase index

| Phase | File | Output at end of phase |
|-------|------|------------------------|
| 0 | inline below | `uv run pytest` runs an empty unit suite; CLI prints version |
| 1 | `phase-1-config.md` | Config loader: env + TOML + CLI merge, first-run writer |
| 2 | `phase-2-executor.md` | Executor primitives: DPI, capture, input, windows, idle |
| 3 | `phase-3-safety.md` | Audit JSONL, policy guard, approval tokens, abort hotkey |
| 4 | `phase-4-vision.md` | VisionProvider protocol, OpenAI-compatible impl, fallback executor |
| 5 | `phase-5-server.md` | MCP HTTP server: auth, mutex, `/healthz`, idle shutdown, lifecycle |
| 6 | `phase-6-tier1-tools.md` | All Tier 1 tools dispatched through MCP |
| 7 | `phase-7-locator.md` | UIA scoring + vision fallback pipeline + caches |
| 8 | `phase-8-tier2-tools.md` | All Tier 2 tools wired in |
| 9 | `phase-9-aux-and-cli.md` | Aux tools + `serve`, `mcp-stdio`, `status`, `stop`, `ensure-running` |
| 10 | `phase-10-corpus.md` | Score-calibration corpus + record/score helpers |
| 11 | `phase-11-release.md` | README, CI workflows, tag v0.1.0 |

### Cross-phase conventions

These rules apply to every task across every phase. Don't repeat them in the phase files; treat them as background.

**TDD loop per task:** (1) write failing test, (2) run to confirm failure, (3) implement minimum to pass, (4) run to confirm green, (5) commit. Each step is a checkbox.

**Test markers:**
- *unit* — default marker, no Windows API, no LLM. Lives in `tests/unit/`.
- *integration* — marked `@pytest.mark.integration`, requires Windows. Lives in `tests/integration/`. Auto-skipped off-Windows via `conftest.py`.
- *live* — marked `@pytest.mark.live`, requires `WINDOWS_USE_TEST_API_KEY`. Lives in `tests/live/`. Auto-skipped without credentials.

Run unit tests: `uv run pytest`
Run unit + integration: `uv run pytest -m 'not live'`
Run live too: `uv run pytest -m ''`

**Commit style:** Conventional Commits, scoped to the affected layer.
- `feat(executor): ...` `feat(safety): ...` `feat(tools): ...`
- `feat(server): ...` `feat(locator): ...` `feat(vision): ...`
- `test(...): ...` for test-only commits
- `chore(...): ...` for tooling
- `docs: ...` for spec / plan / README

**File-modification etiquette:** When a task modifies an existing file, reference the existing structure rather than rewriting it. Add new functions at the bottom of the module unless ordering matters for readability.

**Result envelope (every MCP tool returns one of these — see §4):**
```python
# Success
{"status": "ok", ...payload}
# Policy required user consent
{"status": "needs_approval", "reason": str, "preview": dict, "approval_token": str}
# Aborted by user hotkey/corner
{"status": "aborted_by_user", "reason": str, "partial": dict | None}
# Hard policy denial (no override)
{"status": "policy_denied", "reason": str}
# Tier 2 only: all providers failed
{"status": "model_unavailable", "attempted": list, "last_error": str}
# Generic error
{"status": "error", "code": str, "message": str, "retryable": bool}
```

Tasks reuse a shared helper `make_result(...)` introduced in Phase 5; until then they construct the dicts inline.

**Module boundaries (don't violate):**
- `tools/*` are thin dispatchers — no business logic.
- `locator/*` knows nothing about MCP — pure "description → coords."
- `executor/*` knows nothing about LLMs — pure "coords → Windows action."
- `vision/*` knows nothing about Windows — pure "prompt + image → JSON."
- `safety/*` is called by tools, never by lower layers.

---

## Phase 0 — Project scaffold

### Task 0.1: `pyproject.toml`

**Files:**
- Create: `pyproject.toml`

- [ ] **Step 1: Write the file**

```toml
[project]
name = "windows-use"
version = "0.1.0.dev0"
description = "Windows desktop automation MCP server"
readme = "README.md"
requires-python = ">=3.11"
license = { text = "MIT" }
authors = [{ name = "windows-use contributors" }]
dependencies = [
    "mcp>=1.2.0",
    "pywin32>=306; sys_platform == 'win32'",
    "uiautomation>=2.0.18; sys_platform == 'win32'",
    "mss>=9.0.1",
    "httpx>=0.27.0",
    "pydantic>=2.7.0",
    "typer>=0.12.0",
    "tomli-w>=1.0.0",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.0.0",
    "pytest-asyncio>=0.23.0",
    "ruff>=0.5.0",
    "pyright>=1.1.370",
]

[project.scripts]
windows-use = "windows_use.cli:app"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/windows_use"]

[tool.pytest.ini_options]
testpaths = ["tests"]
asyncio_mode = "auto"
markers = [
    "integration: requires Windows APIs",
    "live: requires real LLM credentials (WINDOWS_USE_TEST_API_KEY)",
]
addopts = "-m 'not integration and not live'"

[tool.ruff]
line-length = 100
target-version = "py311"

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "RUF"]

[tool.pyright]
include = ["src"]
pythonVersion = "3.11"
typeCheckingMode = "strict"
```

- [ ] **Step 2: Resolve the venv**

Run: `uv sync --extra dev`
Expected: completes without error; creates `.venv/`.

- [ ] **Step 3: Commit**

```bash
git add pyproject.toml
git commit -m "build: pyproject.toml with deps and tooling config"
```

### Task 0.2: Source-tree skeleton

**Files:**
- Create: `src/windows_use/__init__.py`
- Create: `src/windows_use/__main__.py`
- Create: `src/windows_use/cli.py`
- Create: empty `__init__.py` files in every subpackage

- [ ] **Step 1: Create directories and empty `__init__.py` files**

Run (PowerShell or bash with mkdir -p):
```powershell
$dirs = @(
  "src/windows_use/server",
  "src/windows_use/tools/tier1",
  "src/windows_use/tools/tier2",
  "src/windows_use/tools/auxiliary",
  "src/windows_use/locator",
  "src/windows_use/executor",
  "src/windows_use/vision",
  "src/windows_use/safety",
  "src/windows_use/config",
  "tests/unit",
  "tests/integration",
  "tests/live",
  "tests/fixtures/screenshots",
  "tests/fixtures/uia_trees",
  "tests/fixtures/vision_responses",
  "tools/dev"
)
foreach ($d in $dirs) {
  New-Item -ItemType Directory -Force -Path $d | Out-Null
  if ($d -like "src/*") { New-Item -ItemType File -Force -Path "$d/__init__.py" | Out-Null }
}
```

- [ ] **Step 2: Root package init**

`src/windows_use/__init__.py`:
```python
__version__ = "0.1.0.dev0"
```

- [ ] **Step 3: CLI stub**

`src/windows_use/cli.py`:
```python
"""windows-use CLI entrypoint."""
from __future__ import annotations

import typer

app = typer.Typer(help="windows-use MCP server")


@app.command()
def version() -> None:
    """Print the version and exit."""
    from windows_use import __version__
    typer.echo(__version__)


if __name__ == "__main__":
    app()
```

- [ ] **Step 4: `__main__.py`**

`src/windows_use/__main__.py`:
```python
from windows_use.cli import app

if __name__ == "__main__":
    app()
```

- [ ] **Step 5: Verify**

Run: `uv run python -m windows_use version`
Expected output: `0.1.0.dev0`

- [ ] **Step 6: Commit**

```bash
git add src/
git commit -m "feat: package skeleton with version CLI"
```

### Task 0.3: Test harness

**Files:**
- Create: `tests/conftest.py`
- Create: `tests/unit/test_smoke.py`

- [ ] **Step 1: `conftest.py`**

`tests/conftest.py`:
```python
"""Top-level pytest fixtures. Per-marker auto-skip lives here."""
from __future__ import annotations

import os
import sys

import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Auto-skip integration tests off Windows; live tests without credentials."""
    skip_non_windows = pytest.mark.skip(reason="integration tests require Windows")
    skip_no_creds = pytest.mark.skip(reason="WINDOWS_USE_TEST_API_KEY not set")

    for item in items:
        if "integration" in item.keywords and sys.platform != "win32":
            item.add_marker(skip_non_windows)
        if "live" in item.keywords and not os.environ.get("WINDOWS_USE_TEST_API_KEY"):
            item.add_marker(skip_no_creds)
```

- [ ] **Step 2: Smoke test**

`tests/unit/test_smoke.py`:
```python
from windows_use import __version__


def test_version_is_set() -> None:
    assert __version__ == "0.1.0.dev0"
```

- [ ] **Step 3: Run**

Run: `uv run pytest tests/unit/test_smoke.py -v`
Expected: 1 passed.

- [ ] **Step 4: Commit**

```bash
git add tests/
git commit -m "test: pytest harness with marker auto-skip + smoke test"
```

---

End of Phase 0. The plan continues in the per-phase files listed in the index above.
