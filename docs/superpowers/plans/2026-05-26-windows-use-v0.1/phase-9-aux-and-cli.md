# Phase 9 — Auxiliary tools + CLI

Three aux tools (`get_audit_log`, `get_config`, `health_check`) and the five CLI commands (`serve`, `mcp-stdio`, `status`, `stop`, `ensure-running`). End state: `uv run windows-use serve` boots the full HTTP server with all tools registered; `uv run windows-use mcp-stdio` auto-spawns the server and pumps frames.

Refer to the parent index for conventions. Spec §7.4, §7.6.

---

## Task 9.1: `get_audit_log` aux tool

**Files:**
- Create: `src/windows_use/tools/auxiliary/audit_log.py`
- Create: `tests/unit/test_aux_audit_log.py`

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_aux_audit_log.py`:
```python
import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditEntry, AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.auxiliary.audit_log import get_audit_log


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_get_audit_log_returns_recent_entries(tmp_path) -> None:
    ctx = _ctx(tmp_path)
    for i in range(3):
        ctx.audit.write(AuditEntry(
            tool=f"t{i}", params={}, target_window=None,
            policy={}, result={"status": "ok"},
            client_info={}, request_id=f"r{i}",
        ))
    r = await get_audit_log(ctx=ctx, limit=10)
    assert r["status"] == "ok"
    assert len(r["entries"]) == 3
    assert r["entries"][0]["tool"] == "t2"  # newest first


@pytest.mark.asyncio
async def test_get_audit_log_respects_limit(tmp_path) -> None:
    ctx = _ctx(tmp_path)
    for i in range(5):
        ctx.audit.write(AuditEntry(
            tool=f"t{i}", params={}, target_window=None,
            policy={}, result={"status": "ok"},
            client_info={}, request_id=f"r{i}",
        ))
    r = await get_audit_log(ctx=ctx, limit=2)
    assert len(r["entries"]) == 2


@pytest.mark.asyncio
async def test_get_audit_log_filters_by_tool(tmp_path) -> None:
    ctx = _ctx(tmp_path)
    ctx.audit.write(AuditEntry(
        tool="click", params={}, target_window=None,
        policy={}, result={"status": "ok"},
        client_info={}, request_id="r1",
    ))
    ctx.audit.write(AuditEntry(
        tool="type", params={}, target_window=None,
        policy={}, result={"status": "ok"},
        client_info={}, request_id="r2",
    ))
    r = await get_audit_log(ctx=ctx, limit=10, tool="click")
    assert all(e["tool"] == "click" for e in r["entries"])
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_aux_audit_log.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/auxiliary/audit_log.py`:
```python
"""Aux tool: get_audit_log (spec §4)."""
from __future__ import annotations

import json

from windows_use.tools._common import DispatchContext, dispatch, ok


async def get_audit_log(
    *, ctx: DispatchContext, limit: int = 100,
    since: str | None = None, tool: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        entries: list[dict[str, object]] = []
        for path in sorted(ctx.audit.dir.glob("*.jsonl"), reverse=True):
            for line in reversed(path.read_text(encoding="utf-8").splitlines()):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if since and obj.get("ts", "") < since:
                    continue
                if tool and obj.get("tool") != tool:
                    continue
                entries.append(obj)
                if len(entries) >= limit:
                    return ok(entries=entries)
        return ok(entries=entries)
    return await dispatch(
        ctx, tool="get_audit_log",
        params={"limit": limit, "since": since, "tool": tool},
        target_window=None, work=_work,
    )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_aux_audit_log.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/auxiliary/audit_log.py tests/unit/test_aux_audit_log.py
git commit -m "feat(tools): aux get_audit_log"
```

---

## Task 9.2: `get_config` + `health_check` aux tools

**Files:**
- Create: `src/windows_use/tools/auxiliary/config.py`
- Create: `src/windows_use/tools/auxiliary/health.py`
- Create: `tests/unit/test_aux_config_health.py`

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_aux_config_health.py`:
```python
from unittest.mock import AsyncMock

import pytest

from windows_use.config.schema import Config, PolicyConfig, ProviderConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.auxiliary.config import get_config
from windows_use.tools.auxiliary.health import health_check


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_get_config_redacts_api_keys(tmp_path) -> None:
    cfg = Config(
        providers=[ProviderConfig(name="openai", base_url="x",
                                  api_key="sk-secret", models=["gpt-4o"])],
        fallback=["openai/gpt-4o"],
    )
    r = await get_config(ctx=_ctx(tmp_path), cfg=cfg)
    assert r["status"] == "ok"
    assert r["providers"][0]["api_key"] == "[REDACTED]"


@pytest.mark.asyncio
async def test_health_check_reports_each_model(tmp_path) -> None:
    async def _ping(model: str) -> tuple[bool, int]:
        return (model.startswith("openai"), 12)
    r = await health_check(
        ctx=_ctx(tmp_path),
        models=["openai/gpt-4o", "ollama/q"],
        ping=_ping,
    )
    assert r["status"] == "ok"
    assert any(m["name"] == "openai/gpt-4o" and m["ok"] for m in r["vision_models"])
    assert any(m["name"] == "ollama/q" and not m["ok"] for m in r["vision_models"])
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_aux_config_health.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement `config.py`**

`src/windows_use/tools/auxiliary/config.py`:
```python
"""Aux tool: get_config (spec §4). API keys are redacted."""
from __future__ import annotations

from windows_use.config.schema import Config
from windows_use.tools._common import DispatchContext, dispatch, ok


async def get_config(*, ctx: DispatchContext, cfg: Config) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        data = cfg.model_dump()
        for p in data.get("providers", []):
            if "api_key" in p:
                p["api_key"] = "[REDACTED]"
        return ok(**data)
    return await dispatch(
        ctx, tool="get_config", params={},
        target_window=None, work=_work,
    )
```

- [ ] **Step 4: Implement `health.py`**

`src/windows_use/tools/auxiliary/health.py`:
```python
"""Aux tool: health_check (spec §4). Pings each configured model."""
from __future__ import annotations

import sys
from typing import Awaitable, Callable

from windows_use.tools._common import DispatchContext, dispatch, ok

PingFn = Callable[[str], Awaitable[tuple[bool, int]]]


async def health_check(
    *, ctx: DispatchContext, models: list[str], ping: PingFn,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        results = []
        for m in models:
            try:
                ok_, latency_ms = await ping(m)
            except Exception as e:
                ok_, latency_ms = False, -1
            results.append({"name": m, "ok": ok_, "latency_ms": latency_ms})
        return ok(
            executor=(sys.platform == "win32"),
            uia=(sys.platform == "win32"),
            vision_models=results,
        )
    return await dispatch(
        ctx, tool="health_check", params={},
        target_window=None, work=_work,
    )
```

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/unit/test_aux_config_health.py -v`
Expected: 2 passed.

- [ ] **Step 6: Register the aux tools — modify `build_app` in `server/app.py`**

After the Tier 2 registration block, add:
```python
    from windows_use.tools.auxiliary.audit_log import get_audit_log
    from windows_use.tools.auxiliary.config import get_config as get_config_tool
    from windows_use.tools.auxiliary.health import health_check as health_check_tool

    async def _get_audit_log_bound(**kw):  # type: ignore[no-untyped-def]
        return await get_audit_log(ctx=dispatch_ctx, **kw)

    async def _get_config_bound(**kw):  # type: ignore[no-untyped-def]
        return await get_config_tool(ctx=dispatch_ctx, cfg=cfg, **kw)

    async def _ping(model: str) -> tuple[bool, int]:
        import time
        try:
            pname, model_name = model.split("/", 1)
            provider = providers[pname]
            t0 = time.monotonic()
            await provider.chat(
                model=model_name,
                messages=[{"role": "user", "content": "ping"}],
                response_schema=None, timeout_s=5,
            )
            return (True, int((time.monotonic() - t0) * 1000))
        except Exception:
            return (False, -1)

    async def _health_check_bound(**kw):  # type: ignore[no-untyped-def]
        return await health_check_tool(
            ctx=dispatch_ctx, models=cfg.fallback, ping=_ping, **kw,
        )

    REGISTRY.register(name="get_audit_log", read_only=True, destructive=False,
                      description="Read recent audit-log entries.")(_get_audit_log_bound)
    REGISTRY.register(name="get_config", read_only=True, destructive=False,
                      description="Return current config (api_keys redacted).")(_get_config_bound)
    REGISTRY.register(name="health_check", read_only=True, destructive=False,
                      description="Ping each configured model.")(_health_check_bound)
```

- [ ] **Step 7: Commit**

```bash
git add src/windows_use/tools/auxiliary/ src/windows_use/server/app.py tests/unit/test_aux_config_health.py
git commit -m "feat(tools): aux get_config + health_check; register all aux tools"
```

---

## Task 9.3: `serve` and `ensure-running` CLI commands

**Files:**
- Modify: `src/windows_use/cli.py`
- Create: `src/windows_use/server/run.py`
- Create: `tests/integration/test_cli_serve.py`

- [ ] **Step 1: Write the failing integration test**

`tests/integration/test_cli_serve.py`:
```python
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration


def test_serve_then_status_then_stop(tmp_path: Path) -> None:
    env = {**__import__("os").environ,
           "LOCALAPPDATA": str(tmp_path / "appdata"),
           "OPENAI_API_KEY": "ignored-for-this-test",
           "WINDOWS_USE_PORT": "47900"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "windows_use", "serve"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        # Wait for server.json to appear
        sj = Path(env["LOCALAPPDATA"]) / "windows-use" / "server.json"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not sj.exists():
            time.sleep(0.1)
        assert sj.exists()

        out = subprocess.run(
            [sys.executable, "-m", "windows_use", "status"],
            env=env, capture_output=True, text=True,
        )
        assert "PID" in out.stdout or "port" in out.stdout.lower()
    finally:
        subprocess.run(
            [sys.executable, "-m", "windows_use", "stop"],
            env=env, capture_output=True, text=True,
        )
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/integration/test_cli_serve.py -v -m integration`
Expected: command-not-found / no `serve` command.

- [ ] **Step 3: Implement the run helper**

`src/windows_use/server/run.py`:
```python
"""Boot the windows-use HTTP server (spec §7)."""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

import uvicorn

from windows_use.config.loader import ensure_default_config, load_config
from windows_use.config.paths import (
    config_path, lock_file_path, server_json_path, token_file_path,
)
from windows_use.server.app import build_app
from windows_use.server.auth import generate_token, write_discovery_json, write_token
from windows_use.server.lifecycle import (
    acquire_mutex, release_mutex, remove_lock, write_lock,
)


MUTEX_NAME = "WindowsUse_Server_Mutex"


def run_server(*, port: int) -> int:
    """Blocking: acquire mutex, start the ASGI server. Returns exit code."""
    mutex_handle = acquire_mutex(MUTEX_NAME)
    if mutex_handle is None:
        print(f"windows-use is already running. See {server_json_path()}", file=sys.stderr)
        return 1

    ensure_default_config(config_path())
    cfg = load_config(
        config_path=config_path() if config_path().exists() else None,
        cli_overrides={"server.port": port} if port else {},
    )

    # DPI awareness must be set early, before any window enum or capture.
    if sys.platform == "win32":
        from windows_use.executor.windows import set_dpi_aware
        set_dpi_aware()

    # Pre-import Tier 1 to trigger REGISTRY registration.
    import windows_use.tools.tier1  # noqa: F401

    app, ctx = build_app(cfg=cfg)
    ctx.hotkey.start()

    token = generate_token()
    write_token(token_file_path(), token)
    write_lock(lock_file_path(), pid=__import__("os").getpid(), port=cfg.server.port)
    write_discovery_json(
        server_json_path(),
        url=f"http://127.0.0.1:{cfg.server.port}/mcp",
        pid=__import__("os").getpid(),
        started_at=datetime.now(timezone.utc).isoformat(),
    )

    try:
        config = uvicorn.Config(
            app=app, host="127.0.0.1", port=cfg.server.port,
            log_level=cfg.server.log_level, access_log=False,
        )
        server = uvicorn.Server(config)
        asyncio.run(server.serve())
        return 0
    finally:
        ctx.hotkey.stop()
        remove_lock(lock_file_path())
        try:
            server_json_path().unlink()
        except FileNotFoundError:
            pass
        release_mutex(mutex_handle)
```

- [ ] **Step 4: Modify the CLI**

`src/windows_use/cli.py` (full replacement):
```python
"""windows-use CLI entrypoint."""
from __future__ import annotations

import sys

import typer

from windows_use import __version__

app = typer.Typer(help="windows-use MCP server", no_args_is_help=True)


@app.command()
def version() -> None:
    """Print the version and exit."""
    typer.echo(__version__)


@app.command()
def serve(
    port: int = typer.Option(0, "--port", help="Override server port (0 = config)"),
    detach: bool = typer.Option(False, "--detach", help="Detach and return immediately"),
) -> None:
    """Run the HTTP MCP server."""
    if detach:
        import subprocess
        subprocess.Popen(
            [sys.executable, "-m", "windows_use", "serve", "--port", str(port)],
            close_fds=True,
            creationflags=getattr(__import__("subprocess"), "DETACHED_PROCESS", 0),
        )
        raise typer.Exit(0)
    from windows_use.server.run import run_server
    raise typer.Exit(run_server(port=port))


@app.command(name="ensure-running")
def ensure_running() -> None:
    """Spawn the server if not already running. Exit 0 once /healthz answers."""
    import time
    import urllib.request

    from windows_use.config.paths import server_json_path
    from windows_use.server.lifecycle import is_pid_alive, read_lock
    from windows_use.config.paths import lock_file_path

    lock = read_lock(lock_file_path())
    if lock is not None and is_pid_alive(lock.pid):
        typer.echo(server_json_path().read_text(encoding="utf-8"))
        raise typer.Exit(0)

    # Spawn detached
    import subprocess
    subprocess.Popen(
        [sys.executable, "-m", "windows_use", "serve"],
        close_fds=True,
        creationflags=getattr(__import__("subprocess"), "DETACHED_PROCESS", 0),
    )

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if server_json_path().exists():
            import json
            disc = json.loads(server_json_path().read_text(encoding="utf-8"))
            try:
                urllib.request.urlopen(disc["url"].replace("/mcp", "/healthz"),
                                        timeout=1).read()
                typer.echo(server_json_path().read_text(encoding="utf-8"))
                raise typer.Exit(0)
            except Exception:
                pass
        time.sleep(0.2)
    typer.echo("timed out waiting for server", err=True)
    raise typer.Exit(1)


@app.command()
def status() -> None:
    """Show running-server status."""
    from windows_use.config.paths import lock_file_path, server_json_path
    from windows_use.server.lifecycle import is_pid_alive, read_lock

    lock = read_lock(lock_file_path())
    if lock is None or not is_pid_alive(lock.pid):
        typer.echo("windows-use: not running")
        raise typer.Exit(1)
    typer.echo(f"windows-use: running")
    typer.echo(f"  PID: {lock.pid}")
    typer.echo(f"  port: {lock.port}")
    typer.echo(f"  started_at: {lock.started_at}")
    if server_json_path().exists():
        typer.echo(server_json_path().read_text(encoding="utf-8"))


@app.command()
def stop() -> None:
    """Stop the running server."""
    from windows_use.config.paths import lock_file_path, token_file_path
    from windows_use.server.lifecycle import is_pid_alive, read_lock
    lock = read_lock(lock_file_path())
    if lock is None or not is_pid_alive(lock.pid):
        typer.echo("not running")
        raise typer.Exit(0)
    import os
    import signal
    try:
        os.kill(lock.pid, signal.SIGTERM)
        typer.echo(f"sent SIGTERM to PID {lock.pid}")
    except OSError as e:
        typer.echo(f"failed: {e}", err=True)
        raise typer.Exit(1)


@app.command(name="mcp-stdio")
def mcp_stdio() -> None:
    """Stdio MCP shim that auto-spawns the HTTP server (spec §7.4)."""
    from windows_use.server.shim import run_stdio_shim
    raise typer.Exit(run_stdio_shim())


if __name__ == "__main__":
    app()
```

- [ ] **Step 5: Add `uvicorn` to `pyproject.toml` dependencies**

Modify `pyproject.toml`:
```toml
dependencies = [
    "mcp>=1.2.0",
    "pywin32>=306; sys_platform == 'win32'",
    "uiautomation>=2.0.18; sys_platform == 'win32'",
    "mss>=9.0.1",
    "httpx>=0.27.0",
    "pydantic>=2.7.0",
    "typer>=0.12.0",
    "tomli-w>=1.0.0",
    "uvicorn>=0.30.0",
]
```

Run: `uv sync --extra dev`

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/cli.py src/windows_use/server/run.py pyproject.toml tests/integration/test_cli_serve.py
git commit -m "feat(cli): serve/detach/ensure-running/status/stop commands"
```

---

## Task 9.4: `mcp-stdio` shim

**Files:**
- Create: `src/windows_use/server/shim.py`
- Create: `tests/integration/test_stdio_shim.py`

The shim is a stdio process that:
1. Checks whether the HTTP server is running; spawns it if not.
2. Reads `auth.token` and `server.json` to learn how to reach it.
3. Pumps MCP JSON-RPC frames between stdin/stdout and the HTTP server's `/mcp` endpoint.

The MCP Python SDK provides a stdio server primitive but not an HTTP↔stdio pumper. We implement a minimal one.

- [ ] **Step 1: Write the failing integration test**

`tests/integration/test_stdio_shim.py`:
```python
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration


def test_shim_spawns_server_and_pumps_initialize(tmp_path: Path) -> None:
    env = {**__import__("os").environ,
           "LOCALAPPDATA": str(tmp_path / "appdata"),
           "OPENAI_API_KEY": "ignored",
           "WINDOWS_USE_PORT": "47901"}
    shim = subprocess.Popen(
        [sys.executable, "-m", "windows_use", "mcp-stdio"],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    try:
        # Send an MCP initialize request
        init = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0.0"},
            },
        }) + "\n"
        shim.stdin.write(init)
        shim.stdin.flush()
        # Read one line back
        line = shim.stdout.readline()
        resp = json.loads(line)
        assert resp["id"] == 1
        assert "result" in resp
    finally:
        shim.terminate()
        try:
            shim.wait(timeout=5)
        except subprocess.TimeoutExpired:
            shim.kill()
        subprocess.run(
            [sys.executable, "-m", "windows_use", "stop"],
            env=env, capture_output=True,
        )
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/integration/test_stdio_shim.py -v -m integration`
Expected: ImportError on `run_stdio_shim`.

- [ ] **Step 3: Implement**

`src/windows_use/server/shim.py`:
```python
"""stdio ↔ HTTP MCP pump (spec §7.4)."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import httpx

from windows_use.config.paths import lock_file_path, server_json_path, token_file_path
from windows_use.server.auth import read_token
from windows_use.server.lifecycle import is_pid_alive, read_lock


def _ensure_server() -> None:
    lock = read_lock(lock_file_path())
    if lock is not None and is_pid_alive(lock.pid):
        return
    subprocess.Popen(
        [sys.executable, "-m", "windows_use", "serve"],
        close_fds=True,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not server_json_path().exists():
            time.sleep(0.1)
            continue
        try:
            disc = json.loads(server_json_path().read_text(encoding="utf-8"))
            urllib.request.urlopen(
                disc["url"].replace("/mcp", "/healthz"), timeout=1,
            ).read()
            return
        except (urllib.error.URLError, OSError):
            time.sleep(0.1)
    raise TimeoutError("server failed to start within 10s")


async def _pump(url: str, token: str) -> None:
    """Read JSON-RPC lines from stdin, POST each to /mcp, write reply to stdout."""
    async with httpx.AsyncClient(timeout=None) as client:
        loop = asyncio.get_event_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                return
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            try:
                r = await client.post(
                    url, json=payload,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json, text/event-stream",
                    },
                )
            except httpx.HTTPError as e:
                err = {
                    "jsonrpc": "2.0", "id": payload.get("id"),
                    "error": {"code": -32603, "message": f"transport: {e!r}"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue
            if r.status_code != 200:
                err = {
                    "jsonrpc": "2.0", "id": payload.get("id"),
                    "error": {"code": -32603, "message": f"http {r.status_code}: {r.text}"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue
            sys.stdout.write(r.text.rstrip("\n") + "\n")
            sys.stdout.flush()


def run_stdio_shim() -> int:
    _ensure_server()
    disc = json.loads(server_json_path().read_text(encoding="utf-8"))
    token = read_token(token_file_path()) or ""
    asyncio.run(_pump(disc["url"], token))
    return 0
```

- [ ] **Step 4: Commit**

```bash
git add src/windows_use/server/shim.py tests/integration/test_stdio_shim.py
git commit -m "feat(server): stdio mcp shim with auto-spawn"
```

---

End of Phase 9. Both transports work; all aux tools are registered. The product can boot, stay alive, accept tool calls, audit them, and shut down cleanly.
