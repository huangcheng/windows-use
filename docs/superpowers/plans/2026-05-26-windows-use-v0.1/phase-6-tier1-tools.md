# Phase 6 — Tier 1 tool dispatchers

Thin MCP wrappers around the executor primitives. Each tool: validates parameters, calls `policy.evaluate(...)`, executes via `executor/*`, appends an audit entry, returns a structured result. UIA fast-path on `click` is added in Phase 7 once the locator exists; for now `click` calls `executor.input.click_at` directly.

Refer to the parent index for conventions. Spec §4.

---

## Task 6.1: Tool dispatch helper

**Files:**
- Modify: `src/windows_use/tools/_common.py` (add `dispatch()` helper)
- Create: `tests/unit/test_tool_dispatch.py`

The helper handles the boilerplate every tool repeats: abort-check, policy guard, audit write, exception mapping. Tools call it with a callable that does the actual work.

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tool_dispatch.py`:
```python
import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext, dispatch


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_dispatch_runs_handler_when_policy_ok(tmp_path) -> None:
    ctx = _ctx(tmp_path)
    called = {"n": 0}

    async def _work():  # type: ignore[no-untyped-def]
        called["n"] += 1
        return {"status": "ok", "x": 1}

    result = await dispatch(
        ctx, tool="click", params={"x": 1, "y": 2},
        target_window=None, work=_work,
    )
    assert result["status"] == "ok"
    assert called["n"] == 1


@pytest.mark.asyncio
async def test_dispatch_returns_aborted_when_flag_set(tmp_path) -> None:
    ctx = _ctx(tmp_path)
    ctx.abort.set("hotkey")

    async def _work():  # type: ignore[no-untyped-def]
        return {"status": "ok"}

    result = await dispatch(
        ctx, tool="click", params={"x": 1, "y": 2},
        target_window=None, work=_work,
    )
    assert result["status"] == "aborted_by_user"
    assert result["reason"] == "hotkey"


@pytest.mark.asyncio
async def test_dispatch_returns_policy_denied(tmp_path) -> None:
    pc = PolicyConfig(forbidden_processes=["notepad.exe"])
    ctx = DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=pc),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )

    async def _work():  # type: ignore[no-untyped-def]
        return {"status": "ok"}

    result = await dispatch(
        ctx, tool="click", params={"x": 1, "y": 2},
        target_window={"handle": 1, "process": "notepad.exe", "title": "x"},
        work=_work,
    )
    assert result["status"] == "policy_denied"


@pytest.mark.asyncio
async def test_dispatch_returns_needs_approval_with_token(tmp_path) -> None:
    pc = PolicyConfig(allowed_processes=["chrome.exe"])
    ctx = DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=pc),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )

    async def _work():  # type: ignore[no-untyped-def]
        return {"status": "ok"}

    result = await dispatch(
        ctx, tool="click", params={"x": 1, "y": 2},
        target_window={"handle": 1, "process": "notepad.exe", "title": "x"},
        work=_work,
    )
    assert result["status"] == "needs_approval"
    assert "approval_token" in result
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tool_dispatch.py -v`
Expected: ImportError.

- [ ] **Step 3: Append to `_common.py`**

```python


import uuid
from dataclasses import dataclass
from typing import Awaitable, Callable

from windows_use.safety.audit import AuditEntry, AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import Decision, PolicyGuard, TargetContext
from windows_use.safety.tokens import ApprovalScope, TokenSigner


@dataclass
class DispatchContext:
    audit: AuditLog
    policy: PolicyGuard
    abort: AbortFlag
    tokens: TokenSigner
    client_info: dict[str, Any] | None = None


async def dispatch(
    ctx: DispatchContext,
    *,
    tool: str,
    params: dict[str, Any],
    target_window: dict[str, Any] | None,
    work: Callable[[], Awaitable[dict[str, Any]]],
    approval_token: str | None = None,
) -> dict[str, Any]:
    """Wrap a tool with abort-check + policy guard + audit. Returns final result dict."""
    if ctx.abort.is_set():
        reason = ctx.abort.reason() or "unknown"
        return aborted_by_user(reason=reason)

    target_ctx = TargetContext(tool=tool, params=params, target_window=target_window)
    decision = ctx.policy.evaluate(target_ctx)

    scope = ApprovalScope(
        tool=tool, params=params,
        target_window=int((target_window or {}).get("handle") or 0) or None,
    )

    if decision == Decision.POLICY_DENIED:
        result = policy_denied(reason=ctx.policy.reason(target_ctx))
    elif decision == Decision.NEEDS_APPROVAL:
        if approval_token and ctx.tokens.verify(approval_token, scope):
            try:
                result = await work()
            except Exception as e:
                result = error(code="executor_error", message=repr(e), retryable=False)
        else:
            token = ctx.tokens.sign(scope)
            result = needs_approval(
                reason=ctx.policy.reason(target_ctx),
                preview={"tool": tool, "params": params, "target_window": target_window},
                approval_token=token,
            )
    else:
        try:
            result = await work()
        except Exception as e:
            result = error(code="executor_error", message=repr(e), retryable=False)

    ctx.audit.write(AuditEntry(
        tool=tool,
        params=params,
        target_window=target_window,
        policy={"decision": decision.value, "reason": ctx.policy.reason(target_ctx)},
        result=result,
        client_info=ctx.client_info or {},
        request_id=str(uuid.uuid4()),
    ))
    return result
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tool_dispatch.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/_common.py tests/unit/test_tool_dispatch.py
git commit -m "feat(tools): dispatch helper (abort + policy + approval + audit)"
```

---

## Task 6.2: Pointer tools (click, double_click, right_click, mouse_*, drag, scroll)

**Files:**
- Create: `src/windows_use/tools/tier1/pointer.py`
- Create: `tests/unit/test_tools_pointer.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_pointer.py`:
```python
from unittest.mock import patch

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier1.pointer import (
    click, double_click, drag, mouse_down, mouse_move, mouse_up, right_click, scroll,
)


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_click_invokes_executor_with_coords(tmp_path) -> None:
    with patch("windows_use.tools.tier1.pointer.click_at") as m:
        result = await click(ctx=_ctx(tmp_path), x=10, y=20, button="left", count=1)
    m.assert_called_once_with(10, 20, button="left", count=1)
    assert result["status"] == "ok"
    assert result["source"] == "sendinput"


@pytest.mark.asyncio
async def test_double_click_passes_count_two(tmp_path) -> None:
    with patch("windows_use.tools.tier1.pointer.click_at") as m:
        await double_click(ctx=_ctx(tmp_path), x=1, y=2, button="left")
    m.assert_called_once_with(1, 2, button="left", count=2)


@pytest.mark.asyncio
async def test_right_click_uses_right_button(tmp_path) -> None:
    with patch("windows_use.tools.tier1.pointer.click_at") as m:
        await right_click(ctx=_ctx(tmp_path), x=1, y=2)
    m.assert_called_once_with(1, 2, button="right", count=1)


@pytest.mark.asyncio
async def test_mouse_move_invokes_executor(tmp_path) -> None:
    with patch("windows_use.tools.tier1.pointer.executor_mouse_move") as m:
        await mouse_move(ctx=_ctx(tmp_path), x=5, y=6, duration_ms=0)
    m.assert_called_once_with(5, 6, duration_ms=0)


@pytest.mark.asyncio
async def test_scroll_passes_dx_dy(tmp_path) -> None:
    with patch("windows_use.tools.tier1.pointer.scroll_at") as m:
        await scroll(ctx=_ctx(tmp_path), x=10, y=20, dx=0, dy=-3)
    m.assert_called_once_with(10, 20, dx=0, dy=-3)


@pytest.mark.asyncio
async def test_drag_passes_endpoints(tmp_path) -> None:
    with patch("windows_use.tools.tier1.pointer.executor_drag") as m:
        await drag(ctx=_ctx(tmp_path), x1=1, y1=2, x2=3, y2=4,
                   button="left", duration_ms=100)
    m.assert_called_once_with(1, 2, 3, 4, button="left", duration_ms=100)


@pytest.mark.asyncio
async def test_mouse_down_and_up(tmp_path) -> None:
    with patch("windows_use.tools.tier1.pointer.executor_mouse_down") as md, \
         patch("windows_use.tools.tier1.pointer.executor_mouse_up") as mu:
        await mouse_down(ctx=_ctx(tmp_path), button="right")
        await mouse_up(ctx=_ctx(tmp_path), button="right")
    md.assert_called_once_with(button="right")
    mu.assert_called_once_with(button="right")
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_pointer.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/tier1/pointer.py`:
```python
"""Tier 1 pointer tools (spec §4). UIA InvokePattern fast-path is added in Phase 7."""
from __future__ import annotations

import time
from typing import Literal

from windows_use.executor.input import (
    click_at, drag as executor_drag, mouse_down as executor_mouse_down,
    mouse_move as executor_mouse_move, mouse_up as executor_mouse_up,
    scroll_at,
)
from windows_use.tools._common import DispatchContext, dispatch, ok

Button = Literal["left", "right", "middle"]


def _target_window_for_coords(x: int, y: int) -> dict[str, object] | None:
    """Best-effort: which top-level window contains the coords? Used by policy."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        pt = wintypes.POINT(x, y)
        hwnd = user32.WindowFromPoint(pt)
        if not hwnd:
            return None
        from windows_use.executor.windows import (
            _get_process_name, _get_window_title, get_window_bounds_by_handle,
        )
        return {
            "handle": int(hwnd),
            "title": _get_window_title(hwnd),
            "process": _get_process_name(hwnd),
            "bounds": get_window_bounds_by_handle(hwnd),
        }
    except Exception:
        return None


async def click(
    *, ctx: DispatchContext, x: int, y: int,
    button: Button = "left", count: int = 1, approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        start = time.monotonic()
        click_at(x, y, button=button, count=count)
        took = int((time.monotonic() - start) * 1000)
        return ok(took_ms=took, source="sendinput")

    return await dispatch(
        ctx, tool="click", params={"x": x, "y": y, "button": button, "count": count},
        target_window=_target_window_for_coords(x, y),
        work=_work, approval_token=approval_token,
    )


async def double_click(
    *, ctx: DispatchContext, x: int, y: int,
    button: Button = "left", approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        start = time.monotonic()
        click_at(x, y, button=button, count=2)
        return ok(took_ms=int((time.monotonic() - start) * 1000))

    return await dispatch(
        ctx, tool="double_click",
        params={"x": x, "y": y, "button": button},
        target_window=_target_window_for_coords(x, y),
        work=_work, approval_token=approval_token,
    )


async def right_click(
    *, ctx: DispatchContext, x: int, y: int, approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        start = time.monotonic()
        click_at(x, y, button="right", count=1)
        return ok(took_ms=int((time.monotonic() - start) * 1000))

    return await dispatch(
        ctx, tool="right_click", params={"x": x, "y": y},
        target_window=_target_window_for_coords(x, y),
        work=_work, approval_token=approval_token,
    )


async def mouse_move(
    *, ctx: DispatchContext, x: int, y: int, duration_ms: int = 0,
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        executor_mouse_move(x, y, duration_ms=duration_ms)
        return ok()

    return await dispatch(
        ctx, tool="mouse_move",
        params={"x": x, "y": y, "duration_ms": duration_ms},
        target_window=_target_window_for_coords(x, y),
        work=_work, approval_token=approval_token,
    )


async def mouse_down(
    *, ctx: DispatchContext, button: Button = "left",
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        executor_mouse_down(button=button)
        return ok()

    return await dispatch(
        ctx, tool="mouse_down", params={"button": button},
        target_window=None, work=_work, approval_token=approval_token,
    )


async def mouse_up(
    *, ctx: DispatchContext, button: Button = "left",
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        executor_mouse_up(button=button)
        return ok()

    return await dispatch(
        ctx, tool="mouse_up", params={"button": button},
        target_window=None, work=_work, approval_token=approval_token,
    )


async def drag(
    *, ctx: DispatchContext, x1: int, y1: int, x2: int, y2: int,
    button: Button = "left", duration_ms: int = 300,
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        executor_drag(x1, y1, x2, y2, button=button, duration_ms=duration_ms)
        return ok()

    return await dispatch(
        ctx, tool="drag",
        params={"x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "button": button, "duration_ms": duration_ms},
        target_window=_target_window_for_coords(x1, y1),
        work=_work, approval_token=approval_token,
    )


async def scroll(
    *, ctx: DispatchContext, x: int, y: int, dx: int = 0, dy: int = -3,
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        scroll_at(x, y, dx=dx, dy=dy)
        return ok()

    return await dispatch(
        ctx, tool="scroll", params={"x": x, "y": y, "dx": dx, "dy": dy},
        target_window=_target_window_for_coords(x, y),
        work=_work, approval_token=approval_token,
    )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tools_pointer.py -v`
Expected: 7 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier1/pointer.py tests/unit/test_tools_pointer.py
git commit -m "feat(tools): tier1 pointer tools (click, drag, scroll, mouse_*)"
```

---

## Task 6.3: Keyboard tools (`type`, `key`)

**Files:**
- Create: `src/windows_use/tools/tier1/keyboard.py`
- Create: `tests/unit/test_tools_keyboard.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_keyboard.py`:
```python
from unittest.mock import patch

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier1.keyboard import key as tool_key
from windows_use.tools.tier1.keyboard import type_ as tool_type


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_type_invokes_executor(tmp_path) -> None:
    with patch("windows_use.tools.tier1.keyboard.type_text", return_value=5) as m:
        result = await tool_type(ctx=_ctx(tmp_path), text="hello")
    m.assert_called_once_with("hello", interval_ms=0)
    assert result["status"] == "ok"
    assert result["chars_typed"] == 5


@pytest.mark.asyncio
async def test_key_combo_invokes_executor(tmp_path) -> None:
    with patch("windows_use.tools.tier1.keyboard.key_combo") as m:
        result = await tool_key(ctx=_ctx(tmp_path), combo="ctrl+s")
    m.assert_called_once_with("ctrl+s")
    assert result["status"] == "ok"


@pytest.mark.asyncio
async def test_type_multiline_needs_approval_when_heuristic_on(tmp_path) -> None:
    ctx = DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig(warn_on_multiline_type=True)),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )
    with patch("windows_use.tools.tier1.keyboard.type_text") as m:
        result = await tool_type(ctx=ctx, text="line1\nline2")
    m.assert_not_called()
    assert result["status"] == "needs_approval"
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_keyboard.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/tier1/keyboard.py`:
```python
"""Tier 1 keyboard tools."""
from __future__ import annotations

from windows_use.executor.input import key_combo, type_text
from windows_use.executor.windows import get_active_window_bounds, get_foreground_window
from windows_use.tools._common import DispatchContext, dispatch, ok


def _foreground_window_info() -> dict[str, object] | None:
    try:
        hwnd = get_foreground_window()
        if not hwnd:
            return None
        from windows_use.executor.windows import (
            _get_process_name, _get_window_title, get_window_bounds_by_handle,
        )
        return {
            "handle": int(hwnd),
            "title": _get_window_title(hwnd),
            "process": _get_process_name(hwnd),
            "bounds": get_window_bounds_by_handle(hwnd),
        }
    except Exception:
        return None


async def type_(
    *, ctx: DispatchContext, text: str, interval_ms: int = 0,
    approval_token: str | None = None,
) -> dict[str, object]:
    """Type Unicode text via SendInput KEYEVENTF_UNICODE."""
    async def _work() -> dict[str, object]:
        n = type_text(text, interval_ms=interval_ms)
        return ok(chars_typed=n)

    return await dispatch(
        ctx, tool="type", params={"text": text, "interval_ms": interval_ms},
        target_window=_foreground_window_info(),
        work=_work, approval_token=approval_token,
    )


async def key(
    *, ctx: DispatchContext, combo: str,
    approval_token: str | None = None,
) -> dict[str, object]:
    """Send a key combo like 'ctrl+s'."""
    async def _work() -> dict[str, object]:
        key_combo(combo)
        return ok()

    return await dispatch(
        ctx, tool="key", params={"combo": combo},
        target_window=_foreground_window_info(),
        work=_work, approval_token=approval_token,
    )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tools_keyboard.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier1/keyboard.py tests/unit/test_tools_keyboard.py
git commit -m "feat(tools): tier1 keyboard (type, key) with multiline heuristic"
```

---

## Task 6.4: Capture tools (`screenshot`, `get_screen_info`, `pixel_color`)

**Files:**
- Create: `src/windows_use/tools/tier1/capture.py`
- Create: `tests/unit/test_tools_capture.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_capture.py`:
```python
import base64
from unittest.mock import MagicMock, patch

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier1.capture import (
    get_screen_info, pixel_color as tool_pixel_color, screenshot,
)


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_screenshot_returns_base64(tmp_path) -> None:
    fake = MagicMock(png_bytes=b"\x89PNGfake", w=100, h=50,
                     origin=(0, 0), monitor=0, dpi=96)
    with patch("windows_use.tools.tier1.capture.capture_region", return_value=fake):
        r = await screenshot(ctx=_ctx(tmp_path), region="primary")
    assert r["status"] == "ok"
    assert base64.b64decode(r["png_b64"]) == b"\x89PNGfake"
    assert r["w"] == 100 and r["h"] == 50


@pytest.mark.asyncio
async def test_get_screen_info_returns_monitors(tmp_path) -> None:
    with patch("windows_use.tools.tier1.capture.enumerate_monitors",
               return_value=[{"handle": 1, "primary": True,
                              "bounds": (0, 0, 100, 100),
                              "work_area": (0, 0, 100, 90),
                              "dpi": 96}]):
        r = await get_screen_info(ctx=_ctx(tmp_path))
    assert r["status"] == "ok"
    assert len(r["monitors"]) == 1
    assert r["primary"] is not None


@pytest.mark.asyncio
async def test_pixel_color_returns_rgb(tmp_path) -> None:
    with patch("windows_use.tools.tier1.capture.pixel_color", return_value=(10, 20, 30)):
        r = await tool_pixel_color(ctx=_ctx(tmp_path), x=1, y=2)
    assert r == {"status": "ok", "r": 10, "g": 20, "b": 30}
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_capture.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/tier1/capture.py`:
```python
"""Tier 1 capture tools."""
from __future__ import annotations

import base64
from typing import Any

from windows_use.executor.capture import RegionSpec, capture_region
from windows_use.executor.windows import (
    enumerate_monitors, pixel_color, virtual_desktop_bounds,
)
from windows_use.tools._common import DispatchContext, dispatch, ok


def _resolve_region(region: Any) -> RegionSpec:
    if region in ("active_window", "primary", "all"):
        return RegionSpec(kind=region)
    if isinstance(region, list) and len(region) == 4:
        return RegionSpec(kind="rect", rect=tuple(region))
    if isinstance(region, int):
        return RegionSpec(kind="window_handle", window_handle=region)
    raise ValueError(f"invalid region: {region!r}")


async def screenshot(
    *, ctx: DispatchContext, region: Any = "active_window",
) -> dict[str, object]:
    """Capture the screen. Read-only — bypasses policy guard."""
    async def _work() -> dict[str, object]:
        img = capture_region(_resolve_region(region))
        return ok(
            png_b64=base64.b64encode(img.png_bytes).decode("ascii"),
            w=img.w, h=img.h, monitor=img.monitor, dpi=img.dpi,
            origin=list(img.origin),
        )
    return await dispatch(
        ctx, tool="screenshot", params={"region": region},
        target_window=None, work=_work,
    )


async def get_screen_info(*, ctx: DispatchContext) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        monitors = enumerate_monitors()
        primary = next((m for m in monitors if m["primary"]), None)
        return ok(
            monitors=monitors,
            primary=primary,
            virtual_bounds=list(virtual_desktop_bounds()),
        )
    return await dispatch(
        ctx, tool="get_screen_info", params={},
        target_window=None, work=_work,
    )


async def pixel_color_tool(
    *, ctx: DispatchContext, x: int, y: int,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        r, g, b = pixel_color(x, y)
        return ok(r=r, g=g, b=b)
    return await dispatch(
        ctx, tool="pixel_color", params={"x": x, "y": y},
        target_window=None, work=_work,
    )


# Public alias so callers / tests can import `pixel_color` matching the MCP tool name.
pixel_color = pixel_color_tool
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tools_capture.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier1/capture.py tests/unit/test_tools_capture.py
git commit -m "feat(tools): tier1 capture (screenshot, get_screen_info, pixel_color)"
```

---

## Task 6.5: Process tools (`launch`, `wait_for_window`)

**Files:**
- Create: `src/windows_use/tools/tier1/process.py`
- Create: `tests/unit/test_tools_process.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_process.py`:
```python
from unittest.mock import patch

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier1.process import launch, wait_for_window


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_launch_returns_pid(tmp_path) -> None:
    with patch("windows_use.tools.tier1.process.launch_process",
               return_value={"pid": 4242}):
        r = await launch(ctx=_ctx(tmp_path), path="notepad.exe", wait_for_window=False)
    assert r["status"] == "ok"
    assert r["pid"] == 4242


@pytest.mark.asyncio
async def test_wait_for_window_returns_handle(tmp_path) -> None:
    fake = {"handle": 99, "title": "X", "process": "x.exe",
            "bounds": (0, 0, 10, 10), "visible": True}
    with patch("windows_use.tools.tier1.process.wait_for_window_exec",
               return_value=fake):
        r = await wait_for_window(ctx=_ctx(tmp_path), title_regex=r"X",
                                  timeout_ms=100)
    assert r["status"] == "ok"
    assert r["handle"] == 99


@pytest.mark.asyncio
async def test_wait_for_window_timeout(tmp_path) -> None:
    def _boom(*a, **kw):  # type: ignore[no-untyped-def]
        raise TimeoutError("nope")
    with patch("windows_use.tools.tier1.process.wait_for_window_exec",
               side_effect=_boom):
        r = await wait_for_window(ctx=_ctx(tmp_path), title_regex="x",
                                  timeout_ms=10)
    assert r["status"] == "error"
    assert r["code"] == "timeout"
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_process.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/tier1/process.py`:
```python
"""Tier 1 process tools."""
from __future__ import annotations

from windows_use.executor.windows import (
    launch_process, wait_for_window as wait_for_window_exec,
)
from windows_use.tools._common import DispatchContext, dispatch, error, ok


async def launch(
    *, ctx: DispatchContext, path: str, args: list[str] | None = None,
    working_dir: str | None = None, wait_for_window: bool = True,
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        proc = launch_process(path, args=args, working_dir=working_dir)
        handle = None
        if wait_for_window:
            import re
            from pathlib import Path
            stem = re.escape(Path(path).stem)
            try:
                info = wait_for_window_exec(stem, timeout_ms=10000)
                handle = info["handle"]
            except TimeoutError:
                handle = None
        return ok(pid=proc["pid"], window_handle=handle)

    return await dispatch(
        ctx, tool="launch",
        params={"path": path, "args": args or [], "working_dir": working_dir,
                "wait_for_window": wait_for_window},
        target_window=None, work=_work, approval_token=approval_token,
    )


async def wait_for_window(
    *, ctx: DispatchContext, title_regex: str, timeout_ms: int = 10000,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        try:
            info = wait_for_window_exec(title_regex, timeout_ms=timeout_ms)
            return ok(**info)
        except TimeoutError as e:
            return error(code="timeout", message=str(e), retryable=False)

    return await dispatch(
        ctx, tool="wait_for_window",
        params={"title_regex": title_regex, "timeout_ms": timeout_ms},
        target_window=None, work=_work,
    )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tools_process.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier1/process.py tests/unit/test_tools_process.py
git commit -m "feat(tools): tier1 process (launch, wait_for_window)"
```

---

## Task 6.6: Window tools (`list_windows`, `focus_window`, `close_window`, bounds, state)

**Files:**
- Create: `src/windows_use/tools/tier1/window.py`
- Create: `tests/unit/test_tools_window.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_window.py`:
```python
from unittest.mock import patch

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier1.window import (
    close_window, focus_window, get_window_bounds, list_windows,
    set_window_bounds, set_window_state,
)


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_list_windows_returns_array(tmp_path) -> None:
    with patch("windows_use.tools.tier1.window.list_windows_exec",
               return_value=[{"handle": 1, "title": "a", "process": "x.exe",
                              "bounds": (0, 0, 1, 1), "visible": True}]):
        r = await list_windows(ctx=_ctx(tmp_path), visible_only=True)
    assert r["status"] == "ok"
    assert len(r["windows"]) == 1


@pytest.mark.asyncio
async def test_focus_calls_executor(tmp_path) -> None:
    with patch("windows_use.tools.tier1.window.focus_window_exec") as m:
        r = await focus_window(ctx=_ctx(tmp_path), handle=42)
    m.assert_called_once_with(42)
    assert r["status"] == "ok"


@pytest.mark.asyncio
async def test_close_calls_executor(tmp_path) -> None:
    with patch("windows_use.tools.tier1.window.close_window_exec") as m:
        r = await close_window(ctx=_ctx(tmp_path), handle=42, force=True)
    m.assert_called_once_with(42, force=True)
    assert r["status"] == "ok"


@pytest.mark.asyncio
async def test_get_bounds_returns_dict(tmp_path) -> None:
    with patch("windows_use.tools.tier1.window.get_window_bounds_by_handle_exec",
               return_value=(1, 2, 3, 4)):
        r = await get_window_bounds(ctx=_ctx(tmp_path), handle=10)
    assert r == {"status": "ok", "x": 1, "y": 2, "w": 3, "h": 4}


@pytest.mark.asyncio
async def test_set_bounds_calls_executor(tmp_path) -> None:
    with patch("windows_use.tools.tier1.window.set_window_bounds_exec") as m:
        await set_window_bounds(ctx=_ctx(tmp_path), handle=10, x=1, y=2, w=3, h=4)
    m.assert_called_once_with(10, 1, 2, 3, 4)


@pytest.mark.asyncio
async def test_set_state_calls_executor(tmp_path) -> None:
    with patch("windows_use.tools.tier1.window.set_window_state_exec") as m:
        await set_window_state(ctx=_ctx(tmp_path), handle=10, state="min")
    m.assert_called_once_with(10, "min")
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_window.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/tier1/window.py`:
```python
"""Tier 1 window tools."""
from __future__ import annotations

from windows_use.executor.windows import (
    close_window as close_window_exec, focus_window as focus_window_exec,
    get_window_bounds_by_handle as get_window_bounds_by_handle_exec,
    list_windows as list_windows_exec,
    set_window_bounds as set_window_bounds_exec,
    set_window_state as set_window_state_exec,
)
from windows_use.tools._common import DispatchContext, dispatch, ok


async def list_windows(
    *, ctx: DispatchContext, visible_only: bool = True,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        return ok(windows=list_windows_exec(visible_only=visible_only))
    return await dispatch(
        ctx, tool="list_windows", params={"visible_only": visible_only},
        target_window=None, work=_work,
    )


async def focus_window(
    *, ctx: DispatchContext, handle: int, approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        focus_window_exec(handle)
        return ok()
    return await dispatch(
        ctx, tool="focus_window", params={"handle": handle},
        target_window={"handle": handle}, work=_work,
        approval_token=approval_token,
    )


async def close_window(
    *, ctx: DispatchContext, handle: int, force: bool = False,
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        close_window_exec(handle, force=force)
        return ok()
    return await dispatch(
        ctx, tool="close_window", params={"handle": handle, "force": force},
        target_window={"handle": handle}, work=_work,
        approval_token=approval_token,
    )


async def get_window_bounds(
    *, ctx: DispatchContext, handle: int,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        x, y, w, h = get_window_bounds_by_handle_exec(handle)
        return ok(x=x, y=y, w=w, h=h)
    return await dispatch(
        ctx, tool="get_window_bounds", params={"handle": handle},
        target_window=None, work=_work,
    )


async def set_window_bounds(
    *, ctx: DispatchContext, handle: int, x: int, y: int, w: int, h: int,
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        set_window_bounds_exec(handle, x, y, w, h)
        return ok()
    return await dispatch(
        ctx, tool="set_window_bounds",
        params={"handle": handle, "x": x, "y": y, "w": w, "h": h},
        target_window={"handle": handle}, work=_work,
        approval_token=approval_token,
    )


async def set_window_state(
    *, ctx: DispatchContext, handle: int, state: str,
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        set_window_state_exec(handle, state)
        return ok()
    return await dispatch(
        ctx, tool="set_window_state",
        params={"handle": handle, "state": state},
        target_window={"handle": handle}, work=_work,
        approval_token=approval_token,
    )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tools_window.py -v`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier1/window.py tests/unit/test_tools_window.py
git commit -m "feat(tools): tier1 window (list/focus/close/bounds/state)"
```

---

## Task 6.7: Clipboard + timing tools

**Files:**
- Create: `src/windows_use/tools/tier1/clipboard.py`
- Create: `src/windows_use/tools/tier1/timing.py`
- Create: `tests/unit/test_tools_clipboard_timing.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_clipboard_timing.py`:
```python
from unittest.mock import patch

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier1.clipboard import clipboard_read, clipboard_write
from windows_use.tools.tier1.timing import wait, wait_until_idle


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_clipboard_read(tmp_path) -> None:
    with patch("windows_use.tools.tier1.clipboard.clipboard_read_exec", return_value="hi"):
        r = await clipboard_read(ctx=_ctx(tmp_path))
    assert r == {"status": "ok", "text": "hi"}


@pytest.mark.asyncio
async def test_clipboard_write(tmp_path) -> None:
    with patch("windows_use.tools.tier1.clipboard.clipboard_write_exec") as m:
        r = await clipboard_write(ctx=_ctx(tmp_path), text="hi")
    m.assert_called_once_with("hi")
    assert r["status"] == "ok"


@pytest.mark.asyncio
async def test_wait_sleeps_for_ms(tmp_path) -> None:
    import time
    start = time.monotonic()
    r = await wait(ctx=_ctx(tmp_path), ms=50)
    elapsed = (time.monotonic() - start) * 1000
    assert elapsed >= 45
    assert r["status"] == "ok"


@pytest.mark.asyncio
async def test_wait_until_idle_returns_stable_ms(tmp_path) -> None:
    with patch("windows_use.tools.tier1.timing.wait_until_idle_exec", return_value=350):
        r = await wait_until_idle(ctx=_ctx(tmp_path), timeout_ms=3000)
    assert r == {"status": "ok", "idle_for_ms": 350}
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_clipboard_timing.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement clipboard.py**

`src/windows_use/tools/tier1/clipboard.py`:
```python
"""Tier 1 clipboard tools."""
from __future__ import annotations

from windows_use.executor.windows import (
    clipboard_read as clipboard_read_exec,
    clipboard_write as clipboard_write_exec,
)
from windows_use.tools._common import DispatchContext, dispatch, ok


async def clipboard_read(*, ctx: DispatchContext) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        return ok(text=clipboard_read_exec())
    return await dispatch(
        ctx, tool="clipboard_read", params={},
        target_window=None, work=_work,
    )


async def clipboard_write(
    *, ctx: DispatchContext, text: str, approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        clipboard_write_exec(text)
        return ok()
    return await dispatch(
        ctx, tool="clipboard_write", params={"text": text},
        target_window=None, work=_work, approval_token=approval_token,
    )
```

- [ ] **Step 4: Implement timing.py**

`src/windows_use/tools/tier1/timing.py`:
```python
"""Tier 1 timing tools."""
from __future__ import annotations

import asyncio

from windows_use.executor.idle import wait_until_idle as wait_until_idle_exec
from windows_use.tools._common import DispatchContext, dispatch, ok


async def wait(*, ctx: DispatchContext, ms: int) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        await asyncio.sleep(ms / 1000)
        return ok()
    return await dispatch(
        ctx, tool="wait", params={"ms": ms},
        target_window=None, work=_work,
    )


async def wait_until_idle(
    *, ctx: DispatchContext, timeout_ms: int = 3000,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        idle = wait_until_idle_exec(timeout_ms=timeout_ms)
        return ok(idle_for_ms=idle)
    return await dispatch(
        ctx, tool="wait_until_idle", params={"timeout_ms": timeout_ms},
        target_window=None, work=_work,
    )
```

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/unit/test_tools_clipboard_timing.py -v`
Expected: 4 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/tools/tier1/clipboard.py src/windows_use/tools/tier1/timing.py tests/unit/test_tools_clipboard_timing.py
git commit -m "feat(tools): tier1 clipboard + timing"
```

---

## Task 6.8: Register all Tier 1 tools with the registry

**Files:**
- Modify: `src/windows_use/tools/tier1/__init__.py`
- Create: `tests/unit/test_tier1_registration.py`

- [ ] **Step 1: Write the failing test**

`tests/unit/test_tier1_registration.py`:
```python
from windows_use.tools.registry import REGISTRY


def test_all_tier1_tools_registered() -> None:
    import windows_use.tools.tier1  # noqa: F401  triggers registration
    expected = {
        "click", "double_click", "right_click", "mouse_move", "mouse_down",
        "mouse_up", "drag", "scroll", "type", "key", "screenshot",
        "get_screen_info", "pixel_color", "launch", "wait_for_window",
        "list_windows", "focus_window", "close_window", "get_window_bounds",
        "set_window_bounds", "set_window_state", "clipboard_read",
        "clipboard_write", "wait", "wait_until_idle",
    }
    names = {spec.name for spec in REGISTRY.specs()}
    missing = expected - names
    assert not missing, f"missing registrations: {missing}"
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tier1_registration.py -v`
Expected: assertion failure with all 25 names missing.

- [ ] **Step 3: Wire registrations**

`src/windows_use/tools/tier1/__init__.py`:
```python
"""Tier 1 tool registration. Importing this module registers all tools."""
from __future__ import annotations

from windows_use.tools.registry import REGISTRY
from windows_use.tools.tier1 import (
    capture, clipboard, keyboard, pointer, process, timing, window,
)

# Pointer
REGISTRY.register(name="click", read_only=False, destructive=True,
                  description="Click at (x,y).")(pointer.click)
REGISTRY.register(name="double_click", read_only=False, destructive=True,
                  description="Double-click at (x,y).")(pointer.double_click)
REGISTRY.register(name="right_click", read_only=False, destructive=True,
                  description="Right-click at (x,y).")(pointer.right_click)
REGISTRY.register(name="mouse_move", read_only=False, destructive=True,
                  description="Move cursor to (x,y).")(pointer.mouse_move)
REGISTRY.register(name="mouse_down", read_only=False, destructive=True,
                  description="Press a mouse button.")(pointer.mouse_down)
REGISTRY.register(name="mouse_up", read_only=False, destructive=True,
                  description="Release a mouse button.")(pointer.mouse_up)
REGISTRY.register(name="drag", read_only=False, destructive=True,
                  description="Drag from (x1,y1) to (x2,y2).")(pointer.drag)
REGISTRY.register(name="scroll", read_only=False, destructive=True,
                  description="Scroll at (x,y).")(pointer.scroll)

# Keyboard
REGISTRY.register(name="type", read_only=False, destructive=True,
                  description="Type Unicode text.")(keyboard.type_)
REGISTRY.register(name="key", read_only=False, destructive=True,
                  description="Send a key combo like 'ctrl+s'.")(keyboard.key)

# Capture
REGISTRY.register(name="screenshot", read_only=True, destructive=False,
                  description="Capture a region of the screen.")(capture.screenshot)
REGISTRY.register(name="get_screen_info", read_only=True, destructive=False,
                  description="Monitor + virtual-desktop info.")(capture.get_screen_info)
REGISTRY.register(name="pixel_color", read_only=True, destructive=False,
                  description="RGB color at a pixel.")(capture.pixel_color)

# Process
REGISTRY.register(name="launch", read_only=False, destructive=True,
                  description="Launch a process.")(process.launch)
REGISTRY.register(name="wait_for_window", read_only=True, destructive=False,
                  description="Wait for a window matching a regex.")(process.wait_for_window)

# Window
REGISTRY.register(name="list_windows", read_only=True, destructive=False,
                  description="List top-level windows.")(window.list_windows)
REGISTRY.register(name="focus_window", read_only=False, destructive=True,
                  description="Bring a window to the foreground.")(window.focus_window)
REGISTRY.register(name="close_window", read_only=False, destructive=True,
                  description="Close (or force-terminate) a window.")(window.close_window)
REGISTRY.register(name="get_window_bounds", read_only=True, destructive=False,
                  description="Get a window's bounds.")(window.get_window_bounds)
REGISTRY.register(name="set_window_bounds", read_only=False, destructive=True,
                  description="Move/resize a window.")(window.set_window_bounds)
REGISTRY.register(name="set_window_state", read_only=False, destructive=True,
                  description="Min/max/normal/hidden.")(window.set_window_state)

# Clipboard
REGISTRY.register(name="clipboard_read", read_only=True, destructive=False,
                  description="Read clipboard text.")(clipboard.clipboard_read)
REGISTRY.register(name="clipboard_write", read_only=False, destructive=True,
                  description="Write clipboard text.")(clipboard.clipboard_write)

# Timing
REGISTRY.register(name="wait", read_only=True, destructive=False,
                  description="Sleep for N ms.")(timing.wait)
REGISTRY.register(name="wait_until_idle", read_only=True, destructive=False,
                  description="Wait until pixels stop changing.")(timing.wait_until_idle)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tier1_registration.py -v`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier1/__init__.py tests/unit/test_tier1_registration.py
git commit -m "feat(tools): register all tier1 tools with REGISTRY"
```

---

End of Phase 6. All 25 Tier 1 tools are testable in isolation and registered for MCP exposure.
