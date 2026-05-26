# Phase 5 — MCP HTTP server scaffold

Bearer auth token + ACL, single-instance mutex + lock file + discovery JSON, Streamable HTTP server via the official `mcp` SDK, `/healthz` endpoint, idle-shutdown timer, lifecycle audit events, and a `ToolRegistry` that tools register themselves into. End state: `windows-use serve` starts a real MCP HTTP server with zero tools exposed but full lifecycle correctness.

Refer to the parent index for conventions. Spec §7.

---

## Task 5.1: Bearer token + discovery file + lock paths

**Files:**
- Create: `src/windows_use/server/auth.py`
- Create: `tests/unit/test_server_auth.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_server_auth.py`:
```python
from pathlib import Path

import pytest

from windows_use.server.auth import (
    generate_token, read_token, write_discovery_json, write_token,
)


def test_generate_token_is_256_bits_urlsafe() -> None:
    t = generate_token()
    assert len(t) >= 40  # ~43 chars for 256 bits base64-url
    assert all(c.isalnum() or c in "-_" for c in t)


def test_write_then_read_token(tmp_path: Path) -> None:
    path = tmp_path / "auth.token"
    token = generate_token()
    write_token(path, token)
    assert read_token(path) == token


def test_read_token_missing(tmp_path: Path) -> None:
    assert read_token(tmp_path / "missing") is None


def test_write_discovery_json(tmp_path: Path) -> None:
    import json
    path = tmp_path / "server.json"
    write_discovery_json(path, url="http://127.0.0.1:1234/mcp", pid=42, started_at="t")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["url"] == "http://127.0.0.1:1234/mcp"
    assert data["pid"] == 42
    assert data["started_at"] == "t"
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_server_auth.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/server/auth.py`:
```python
"""Bearer token generation + storage + discovery file (spec §7.2-7.3)."""
from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path


def generate_token() -> str:
    """256-bit token, url-safe base64, no padding."""
    return secrets.token_urlsafe(32)


def _restrict_user_only(path: Path) -> None:
    if sys.platform != "win32":
        path.chmod(0o600)
        return
    # On Windows, set ACL to current user only. Best-effort: defer to icacls.
    try:
        import ctypes
        # Easiest portable approach: set hidden + read-only via os.chmod, then
        # run icacls to grant only the current user. We avoid pywin32 here.
        os.system(f'icacls "{path}" /inheritance:r /grant:r "%USERNAME%":F > nul 2>&1')
    except Exception:
        pass


def write_token(path: Path, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    _restrict_user_only(path)


def read_token(path: Path) -> str | None:
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").strip()


def write_discovery_json(
    path: Path, *, url: str, pid: int, started_at: str,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"url": url, "pid": pid, "started_at": started_at}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_server_auth.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/server/auth.py tests/unit/test_server_auth.py
git commit -m "feat(server): bearer token gen, write/read, discovery json"
```

---

## Task 5.2: Single-instance mutex + lock file

**Files:**
- Create: `src/windows_use/server/lifecycle.py`
- Create: `tests/unit/test_server_lifecycle.py`
- Create: `tests/integration/test_server_mutex.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_server_lifecycle.py`:
```python
from pathlib import Path

from windows_use.server.lifecycle import LockFile, read_lock, write_lock


def test_write_then_read_lock(tmp_path: Path) -> None:
    path = tmp_path / "server.lock"
    write_lock(path, pid=12345, port=47823)
    lock = read_lock(path)
    assert lock == LockFile(pid=12345, port=47823, started_at=lock.started_at)


def test_read_missing_returns_none(tmp_path: Path) -> None:
    assert read_lock(tmp_path / "missing") is None
```

- [ ] **Step 2: Write the failing integration test**

`tests/integration/test_server_mutex.py`:
```python
import pytest

pytestmark = pytest.mark.integration


def test_named_mutex_second_acquire_fails() -> None:
    from windows_use.server.lifecycle import acquire_mutex
    handle1 = acquire_mutex("WindowsUse_Test_Mutex_A")
    assert handle1 is not None
    handle2 = acquire_mutex("WindowsUse_Test_Mutex_A")
    assert handle2 is None
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/unit/test_server_lifecycle.py -v`
Expected: ImportError.

- [ ] **Step 4: Implement**

`src/windows_use/server/lifecycle.py`:
```python
"""Single-instance mutex + lock file + discovery (spec §7.3)."""
from __future__ import annotations

import ctypes
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ERROR_ALREADY_EXISTS = 183


@dataclass(frozen=True)
class LockFile:
    pid: int
    port: int
    started_at: str


def write_lock(path: Path, *, pid: int, port: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": pid,
        "port": port,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def read_lock(path: Path) -> LockFile | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return LockFile(pid=int(data["pid"]), port=int(data["port"]),
                    started_at=str(data["started_at"]))


def remove_lock(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def acquire_mutex(name: str) -> int | None:
    """Acquire a Windows named mutex. Returns handle on success, None if taken.

    On non-Windows, returns a sentinel (1) so unit tests work.
    """
    if sys.platform != "win32":
        return 1
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.CreateMutexW(None, True, f"Global\\{name}")
    if not handle:
        return None
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


def release_mutex(handle: int) -> None:
    if sys.platform != "win32" or handle <= 1:
        return
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel32.ReleaseMutex(handle)
    kernel32.CloseHandle(handle)


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return pid != 0
    except OSError:
        return False
```

- [ ] **Step 5: Run unit tests**

Run: `uv run pytest tests/unit/test_server_lifecycle.py -v`
Expected: 2 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/server/lifecycle.py tests/unit/test_server_lifecycle.py tests/integration/test_server_mutex.py
git commit -m "feat(server): single-instance mutex + lock file helpers"
```

---

## Task 5.3: ToolRegistry + shared result helpers

**Files:**
- Create: `src/windows_use/tools/_common.py`
- Create: `src/windows_use/tools/registry.py`
- Create: `tests/unit/test_tools_registry.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_registry.py`:
```python
import pytest

from windows_use.tools._common import ok, error, needs_approval, policy_denied
from windows_use.tools.registry import ToolRegistry, ToolSpec


def test_ok_payload() -> None:
    assert ok(took_ms=10) == {"status": "ok", "took_ms": 10}


def test_error_payload() -> None:
    r = error(code="boom", message="x", retryable=False)
    assert r == {"status": "error", "code": "boom", "message": "x", "retryable": False}


def test_needs_approval_payload() -> None:
    r = needs_approval(reason="x", preview={"a": 1}, approval_token="tok")
    assert r["status"] == "needs_approval"
    assert r["approval_token"] == "tok"


def test_policy_denied_payload() -> None:
    assert policy_denied(reason="x") == {"status": "policy_denied", "reason": "x"}


def test_registry_register_and_list() -> None:
    reg = ToolRegistry()

    @reg.register(name="ping", read_only=True, destructive=False)
    async def _ping(**_kw: object) -> dict[str, object]:
        return ok()

    names = [s.name for s in reg.specs()]
    assert "ping" in names


def test_registry_duplicate_rejected() -> None:
    reg = ToolRegistry()

    @reg.register(name="x", read_only=True, destructive=False)
    async def _a(**_kw: object) -> dict[str, object]:
        return ok()

    with pytest.raises(ValueError):
        @reg.register(name="x", read_only=True, destructive=False)
        async def _b(**_kw: object) -> dict[str, object]:
            return ok()
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_registry.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement `_common.py`**

`src/windows_use/tools/_common.py`:
```python
"""Result envelope helpers (spec §4)."""
from __future__ import annotations

from typing import Any


def ok(**payload: Any) -> dict[str, Any]:
    return {"status": "ok", **payload}


def error(*, code: str, message: str, retryable: bool = False) -> dict[str, Any]:
    return {"status": "error", "code": code, "message": message, "retryable": retryable}


def needs_approval(
    *, reason: str, preview: dict[str, Any], approval_token: str,
) -> dict[str, Any]:
    return {
        "status": "needs_approval",
        "reason": reason,
        "preview": preview,
        "approval_token": approval_token,
    }


def policy_denied(*, reason: str) -> dict[str, Any]:
    return {"status": "policy_denied", "reason": reason}


def aborted_by_user(*, reason: str, partial: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"status": "aborted_by_user", "reason": reason, "partial": partial}


def model_unavailable(
    *, attempted: list[dict[str, Any]], last_error: str,
) -> dict[str, Any]:
    return {
        "status": "model_unavailable",
        "attempted": attempted,
        "last_error": last_error,
    }
```

- [ ] **Step 4: Implement `registry.py`**

`src/windows_use/tools/registry.py`:
```python
"""Tool registry: tools self-register via decorators; server collects them."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

Handler = Callable[..., Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    handler: Handler
    read_only: bool
    destructive: bool
    description: str = ""


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        *,
        name: str,
        read_only: bool,
        destructive: bool,
        description: str = "",
    ) -> Callable[[Handler], Handler]:
        def _decorate(fn: Handler) -> Handler:
            if name in self._tools:
                raise ValueError(f"tool already registered: {name}")
            self._tools[name] = ToolSpec(
                name=name, handler=fn, read_only=read_only,
                destructive=destructive, description=description or (fn.__doc__ or "").strip(),
            )
            return fn
        return _decorate

    def specs(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)


# A single process-wide registry. Tools register at import time.
REGISTRY = ToolRegistry()
```

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/unit/test_tools_registry.py -v`
Expected: 6 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/tools/_common.py src/windows_use/tools/registry.py tests/unit/test_tools_registry.py
git commit -m "feat(tools): result envelope helpers + registry"
```

---

## Task 5.4: MCP HTTP app skeleton

**Files:**
- Create: `src/windows_use/server/app.py`
- Create: `tests/integration/test_server_app.py`

- [ ] **Step 1: Write the failing integration test**

`tests/integration/test_server_app.py`:
```python
"""Smoke-tests that build and tear down the MCP HTTP server without hitting Windows APIs."""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_healthz_returns_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from windows_use.config.schema import Config
    from windows_use.server.app import build_app
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = Config()
    app, ctx = build_app(cfg=cfg)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["ok"] is True
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/integration/test_server_app.py -v -m integration`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/server/app.py`:
```python
"""MCP HTTP server entrypoint. Uses the official `mcp` SDK (Streamable HTTP).

Spec §7. The MCP SDK's Streamable HTTP transport is mounted at /mcp; we
add a tiny non-MCP /healthz for lifecycle probes (auto-spawn shim, etc.).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from mcp.server.fastmcp import FastMCP

from windows_use.config.schema import Config
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag, HotkeyWatcher
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools.registry import REGISTRY


@dataclass
class ServerContext:
    cfg: Config
    audit: AuditLog
    policy: PolicyGuard
    abort: AbortFlag
    hotkey: HotkeyWatcher
    tokens: TokenSigner
    started_at: str


def build_app(*, cfg: Config) -> tuple[object, ServerContext]:
    """Construct the FastMCP app and the runtime context. Pure function — no I/O."""
    from pathlib import Path

    audit = AuditLog(
        dir=Path(cfg.audit.dir).expanduser(),
        retention_days=cfg.audit.retention_days,
    )
    abort = AbortFlag()
    ctx = ServerContext(
        cfg=cfg,
        audit=audit,
        policy=PolicyGuard(config=cfg.policy),
        abort=abort,
        hotkey=HotkeyWatcher(flag=abort),
        tokens=TokenSigner(ttl_seconds=300),
        started_at=datetime.now(timezone.utc).isoformat(),
    )

    mcp = FastMCP("windows-use")

    # Register all tools currently in REGISTRY (will be empty until Phase 6).
    for spec in REGISTRY.specs():
        mcp.add_tool(
            spec.handler,
            name=spec.name,
            description=spec.description or "",
        )

    # FastMCP's streamable_http_app returns a Starlette app we can mount routes on.
    asgi = mcp.streamable_http_app()

    # Bolt on /healthz at the Starlette level.
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def _healthz(request):  # type: ignore[no-untyped-def]
        return JSONResponse({"ok": True, "started_at": ctx.started_at})

    asgi.router.routes.append(Route("/healthz", _healthz, methods=["GET"]))
    return asgi, ctx
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/integration/test_server_app.py -v -m integration`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/server/app.py tests/integration/test_server_app.py
git commit -m "feat(server): MCP HTTP app via FastMCP with /healthz"
```

---

## Task 5.5: Idle-shutdown timer

**Files:**
- Modify: `src/windows_use/server/app.py` (wire in connection counter + idle timer)
- Create: `tests/unit/test_idle_shutdown.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_idle_shutdown.py`:
```python
import asyncio

import pytest

from windows_use.server.idle import IdleShutdown


@pytest.mark.asyncio
async def test_idle_fires_when_no_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    fired = asyncio.Event()
    async def _on_idle() -> None:
        fired.set()
    idle = IdleShutdown(timeout_seconds=0.05, on_idle=_on_idle)
    idle.connection_started()
    idle.connection_ended()  # no active connections → start timer
    await asyncio.wait_for(fired.wait(), timeout=1)


@pytest.mark.asyncio
async def test_new_connection_cancels_timer() -> None:
    fired = asyncio.Event()
    async def _on_idle() -> None:
        fired.set()
    idle = IdleShutdown(timeout_seconds=0.2, on_idle=_on_idle)
    idle.connection_started()
    idle.connection_ended()
    await asyncio.sleep(0.05)
    idle.connection_started()  # cancel timer
    await asyncio.sleep(0.3)
    assert not fired.is_set()


@pytest.mark.asyncio
async def test_zero_timeout_disables() -> None:
    fired = asyncio.Event()
    async def _on_idle() -> None:
        fired.set()
    idle = IdleShutdown(timeout_seconds=0, on_idle=_on_idle)
    idle.connection_started()
    idle.connection_ended()
    await asyncio.sleep(0.05)
    assert not fired.is_set()
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_idle_shutdown.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/server/idle.py`:
```python
"""Idle-shutdown timer (spec §7.5)."""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable


class IdleShutdown:
    def __init__(
        self,
        *,
        timeout_seconds: float,
        on_idle: Callable[[], Awaitable[None]],
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.on_idle = on_idle
        self._active = 0
        self._task: asyncio.Task[None] | None = None

    def connection_started(self) -> None:
        self._active += 1
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def connection_ended(self) -> None:
        self._active = max(0, self._active - 1)
        if self._active == 0 and self.timeout_seconds > 0:
            self._task = asyncio.create_task(self._fire_later())

    async def _fire_later(self) -> None:
        try:
            await asyncio.sleep(self.timeout_seconds)
            await self.on_idle()
        except asyncio.CancelledError:
            pass
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_idle_shutdown.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/server/idle.py tests/unit/test_idle_shutdown.py
git commit -m "feat(server): idle-shutdown timer with connection counter"
```

---

End of Phase 5. The server can boot, accept (zero) MCP tool calls, expose `/healthz`, sign approval tokens, write audit entries, and shut down when idle. Phase 6 hangs Tier 1 tools off the registry.
