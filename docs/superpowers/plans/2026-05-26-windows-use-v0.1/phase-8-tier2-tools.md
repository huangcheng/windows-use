# Phase 8 — Tier 2 tool dispatchers

`find`, `find_all`, `extract`, `assert`, `read_text`. Each tool composes the locator pipeline (for `find`/`find_all`) or runs a single vision call (for `extract`/`assert`/`read_text`). The dispatcher is the same `dispatch()` helper from Phase 6, with one new failure mode: `model_unavailable` when `call_with_fallback` raises `AllProvidersFailed`.

Refer to the parent index for conventions. Spec §4 (Tier 2 tools).

---

## Task 8.1: Locator factory + Tier 2 context

**Files:**
- Create: `src/windows_use/tools/tier2/_context.py`
- Create: `tests/unit/test_tier2_context.py`

A small factory that builds a `LocatorPipeline` from the runtime `Config` + `Providers`. Tier 2 tools take a `LocatorPipeline` parameter; this factory centralizes its construction.

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tier2_context.py`:
```python
from windows_use.config.schema import (
    Config, ProviderConfig, ServerConfig,
)
from windows_use.tools.tier2._context import build_locator_pipeline


def test_factory_returns_pipeline_with_required_callables() -> None:
    cfg = Config(
        server=ServerConfig(),
        providers=[ProviderConfig(name="openai", base_url="x",
                                  api_key="k", models=["gpt-4o"])],
        fallback=["openai/gpt-4o"],
    )
    pipeline = build_locator_pipeline(cfg=cfg)
    assert callable(pipeline.walk_window)
    assert callable(pipeline.capture)
    assert callable(pipeline.vision_ground)
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tier2_context.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/tier2/_context.py`:
```python
"""Builds a LocatorPipeline from the runtime Config."""
from __future__ import annotations

from typing import Any

from windows_use.config.schema import Config, ProviderConfig
from windows_use.locator.cache import FindCache
from windows_use.locator.pipeline import LocatorPipeline
from windows_use.locator.uia import walk_window
from windows_use.locator.vision import VisionGrounding
from windows_use.vision.fallback import call_with_fallback
from windows_use.vision.provider import ModelSpec, OpenAICompatibleProvider, VisionProvider


def _build_chain(cfg: Config) -> tuple[list[ModelSpec], dict[str, VisionProvider]]:
    by_name: dict[str, ProviderConfig] = {p.name: p for p in cfg.providers}
    chain: list[ModelSpec] = []
    for qualified in cfg.fallback:
        pname, model = qualified.split("/", 1)
        pc = by_name[pname]
        chain.append(ModelSpec(
            provider_name=pname, model=model,
            base_url=pc.base_url, api_key=pc.api_key,
        ))
    providers: dict[str, VisionProvider] = {
        p.name: OpenAICompatibleProvider(name=p.name, base_url=p.base_url, api_key=p.api_key)
        for p in cfg.providers
    }
    return chain, providers


def build_locator_pipeline(*, cfg: Config) -> LocatorPipeline:
    chain, providers = _build_chain(cfg)

    async def _ground(*, messages, schema, timeout_s):  # type: ignore[no-untyped-def]
        return await call_with_fallback(
            chain, lambda spec: providers[spec.provider_name],
            messages=messages, schema=schema, timeout_s=timeout_s,
        )

    def _capture(hwnd: int) -> tuple[bytes, int, int, tuple[int, int]]:
        from windows_use.executor.capture import RegionSpec, capture_region
        img = capture_region(RegionSpec(kind="window_handle", window_handle=hwnd))
        return img.png_bytes, img.w, img.h, img.origin

    vision = VisionGrounding(call_with_fallback=_ground)
    return LocatorPipeline(
        walk_window=walk_window,
        capture=_capture,
        vision_ground=vision.ground,
        cache=FindCache(ttl_seconds=2.0),
    )


def chain_and_providers(cfg: Config) -> tuple[list[ModelSpec], dict[str, VisionProvider]]:
    """Re-exported for extract/assert/read_text which don't need a LocatorPipeline."""
    return _build_chain(cfg)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tier2_context.py -v`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier2/_context.py tests/unit/test_tier2_context.py
git commit -m "feat(tools): tier2 context factory (locator + provider chain)"
```

---

## Task 8.2: `find` and `find_all`

**Files:**
- Create: `src/windows_use/tools/tier2/find.py`
- Create: `tests/unit/test_tools_find.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_find.py`:
```python
from unittest.mock import AsyncMock, MagicMock

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.locator.pipeline import FindResult
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier2.find import find, find_all
from windows_use.vision.provider import AllProvidersFailed


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_find_returns_pipeline_result(tmp_path) -> None:
    pipeline = MagicMock()
    pipeline.find = AsyncMock(return_value=FindResult(
        x=10, y=20, w=30, h=40, confidence=0.9, source="uia",
    ))
    r = await find(
        ctx=_ctx(tmp_path), pipeline=pipeline,
        active_window=lambda: 99,
        description="Save",
    )
    assert r["status"] == "ok"
    assert r["x"] == 10 and r["source"] == "uia"
    pipeline.find.assert_called_once()


@pytest.mark.asyncio
async def test_find_not_found_returns_error(tmp_path) -> None:
    pipeline = MagicMock()
    pipeline.find = AsyncMock(return_value=None)
    r = await find(
        ctx=_ctx(tmp_path), pipeline=pipeline,
        active_window=lambda: 99, description="Save",
    )
    assert r["status"] == "error"
    assert r["code"] == "element_not_found"


@pytest.mark.asyncio
async def test_find_model_unavailable(tmp_path) -> None:
    pipeline = MagicMock()
    pipeline.find = AsyncMock(side_effect=AllProvidersFailed(
        attempts=[{"model": "openai/gpt-4o", "error": "boom"}]
    ))
    r = await find(
        ctx=_ctx(tmp_path), pipeline=pipeline,
        active_window=lambda: 99, description="Save",
    )
    assert r["status"] == "model_unavailable"
    assert r["attempted"][0]["model"] == "openai/gpt-4o"


@pytest.mark.asyncio
async def test_find_all_returns_list(tmp_path) -> None:
    pipeline = MagicMock()
    # find_all calls into a list-returning method; here we test the tool just
    # delegates to a sequence-producing function and packages the result.
    pipeline.find_all = AsyncMock(return_value=[
        FindResult(x=1, y=2, w=3, h=4, confidence=0.9, source="uia"),
        FindResult(x=10, y=20, w=30, h=40, confidence=0.8, source="vision"),
    ])
    r = await find_all(
        ctx=_ctx(tmp_path), pipeline=pipeline,
        active_window=lambda: 99, description="Save",
    )
    assert r["status"] == "ok"
    assert len(r["matches"]) == 2
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_find.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/tier2/find.py`:
```python
"""Tier 2 `find` and `find_all` tools."""
from __future__ import annotations

from typing import Any, Callable

from windows_use.locator.pipeline import LocatorPipeline
from windows_use.tools._common import DispatchContext, dispatch, error, ok
from windows_use.vision.provider import AllProvidersFailed


async def find(
    *, ctx: DispatchContext, pipeline: LocatorPipeline,
    active_window: Callable[[], int],
    description: str,
    region: Any = None,
) -> dict[str, Any]:
    """Find a single UI element matching `description`. Region is optional override."""
    async def _work() -> dict[str, Any]:
        hwnd = active_window() if region is None else region
        try:
            result = await pipeline.find(description=description, window_handle=int(hwnd))
        except AllProvidersFailed as e:
            return {
                "status": "model_unavailable",
                "attempted": e.attempts,
                "last_error": e.attempts[-1].get("error", "") if e.attempts else "",
            }
        if result is None:
            return error(code="element_not_found",
                         message=f"could not locate {description!r}",
                         retryable=False)
        return ok(
            x=result.x, y=result.y, w=result.w, h=result.h,
            confidence=result.confidence, source=result.source,
            model_used=result.model_used,
        )

    return await dispatch(
        ctx, tool="find",
        params={"description": description, "region": region},
        target_window=None, work=_work,
    )


async def find_all(
    *, ctx: DispatchContext, pipeline: LocatorPipeline,
    active_window: Callable[[], int],
    description: str, region: Any = None,
) -> dict[str, Any]:
    """Find all UI elements matching `description`.

    For v0.1 `find_all` is a thin wrapper that asks the pipeline for multiple
    candidates. The pipeline only exposes single-best `find()`; we delegate
    to the underlying UIA tree and return all candidates above 0.4 plus the
    vision single-best as a fallback augmentation.
    """
    async def _work() -> dict[str, Any]:
        hwnd = active_window() if region is None else region
        tree = pipeline.walk_window(int(hwnd))
        candidates = []
        for el in tree.elements:
            from windows_use.locator.uia import center, score_candidate
            s = score_candidate(el, description)
            if s >= 0.4:
                cx, cy = center(el)
                bx, by, bw, bh = el.bounds
                candidates.append({
                    "x": cx, "y": cy, "w": bw, "h": bh,
                    "confidence": s,
                    "source": "uia",
                })
        if candidates:
            candidates.sort(key=lambda d: d["confidence"], reverse=True)
            return ok(matches=candidates)

        # No UIA candidates; ask vision pipeline (single hit).
        try:
            single = await pipeline.find(description=description,
                                         window_handle=int(hwnd))
        except AllProvidersFailed as e:
            return {
                "status": "model_unavailable",
                "attempted": e.attempts,
                "last_error": e.attempts[-1].get("error", "") if e.attempts else "",
            }
        if single is None:
            return ok(matches=[])
        return ok(matches=[{
            "x": single.x, "y": single.y, "w": single.w, "h": single.h,
            "confidence": single.confidence, "source": single.source,
        }])

    return await dispatch(
        ctx, tool="find_all",
        params={"description": description, "region": region},
        target_window=None, work=_work,
    )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tools_find.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier2/find.py tests/unit/test_tools_find.py
git commit -m "feat(tools): tier2 find + find_all"
```

---

## Task 8.3: `extract`

**Files:**
- Create: `src/windows_use/tools/tier2/extract.py`
- Create: `tests/unit/test_tools_extract.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_extract.py`:
```python
from unittest.mock import AsyncMock

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier2.extract import (
    coerce_value, extract,
)


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


def test_coerce_text() -> None:
    assert coerce_value("hello", format="text") == "hello"


def test_coerce_number() -> None:
    assert coerce_value("42", format="number") == 42
    assert coerce_value("3.14", format="number") == 3.14


def test_coerce_bool() -> None:
    assert coerce_value("true", format="bool") is True
    assert coerce_value("no", format="bool") is False


def test_coerce_json() -> None:
    out = coerce_value('{"k":1}', format="json")
    assert out == {"k": 1}


@pytest.mark.asyncio
async def test_extract_calls_vision_and_coerces(tmp_path) -> None:
    fake_call = AsyncMock(return_value=(
        type("R", (), {"content": "42"}),
        type("M", (), {"qualified": "openai/gpt-4o"}),
        [],
    ))
    r = await extract(
        ctx=_ctx(tmp_path), call_with_fallback=fake_call,
        capture_region=lambda: (b"png", 100, 100, (0, 0)),
        question="What is 6 times 7?", format="number",
    )
    assert r["status"] == "ok"
    assert r["value"] == 42
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_extract.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/tools/tier2/extract.py`:
```python
"""Tier 2 `extract` — ask the vision model a question about a region."""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Literal

from windows_use.tools._common import DispatchContext, dispatch, error, ok
from windows_use.vision.provider import AllProvidersFailed, image_message

Format = Literal["text", "json", "number", "bool"]


def coerce_value(raw: str, *, format: Format) -> Any:
    raw = raw.strip().strip("`").strip()
    if format == "text":
        return raw
    if format == "number":
        if "." in raw or "e" in raw.lower():
            return float(raw)
        return int(raw)
    if format == "bool":
        return raw.lower() in ("true", "yes", "y", "1", "on")
    if format == "json":
        # Strip code-fence if present
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.startswith("json"):
                raw = raw[4:]
        return json.loads(raw)
    raise ValueError(f"unknown format: {format!r}")


CallFn = Callable[..., Awaitable[tuple[Any, Any, list[dict[str, Any]]]]]


async def extract(
    *, ctx: DispatchContext,
    call_with_fallback: CallFn,
    capture_region: Callable[[], tuple[bytes, int, int, tuple[int, int]]],
    question: str, format: Format = "text", region: Any = None,
) -> dict[str, Any]:
    async def _work() -> dict[str, Any]:
        png, w, h, _origin = capture_region()
        messages = [
            {"role": "system",
             "content": "Answer the user's question about the screenshot. "
                        "Respond ONLY with the answer in the requested format. "
                        "No prose."},
            image_message(
                text=f"Question: {question}\nFormat: {format}",
                image_png=png,
            ),
        ]
        try:
            resp, model, _attempts = await call_with_fallback(
                messages=messages, schema=None, timeout_s=30,
            )
        except AllProvidersFailed as e:
            return {
                "status": "model_unavailable",
                "attempted": e.attempts,
                "last_error": e.attempts[-1].get("error", "") if e.attempts else "",
            }
        try:
            value = coerce_value(resp.content, format=format)
        except (ValueError, json.JSONDecodeError) as e:
            return error(code="coercion_failed",
                         message=f"could not coerce {resp.content!r} to {format}: {e!r}",
                         retryable=False)
        return ok(value=value, model_used=getattr(model, "qualified", None))

    return await dispatch(
        ctx, tool="extract",
        params={"question": question, "format": format, "region": region},
        target_window=None, work=_work,
    )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_tools_extract.py -v`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/tools/tier2/extract.py tests/unit/test_tools_extract.py
git commit -m "feat(tools): tier2 extract with text/json/number/bool coercion"
```

---

## Task 8.4: `assert_` and `read_text`

**Files:**
- Create: `src/windows_use/tools/tier2/assert_.py`
- Create: `src/windows_use/tools/tier2/read_text.py`
- Create: `tests/unit/test_tools_assert_read.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_tools_assert_read.py`:
```python
from unittest.mock import AsyncMock

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier2.assert_ import assert_ as tool_assert
from windows_use.tools.tier2.read_text import read_text


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_assert_true(tmp_path) -> None:
    call = AsyncMock(return_value=(
        type("R", (), {"content": '{"ok": true, "reason": "Save button visible"}'}),
        type("M", (), {"qualified": "x/y"}), [],
    ))
    r = await tool_assert(
        ctx=_ctx(tmp_path), call_with_fallback=call,
        capture_region=lambda: (b"png", 100, 100, (0, 0)),
        condition="The Save button is visible",
    )
    assert r["status"] == "ok"
    assert r["ok"] is True


@pytest.mark.asyncio
async def test_assert_false(tmp_path) -> None:
    call = AsyncMock(return_value=(
        type("R", (), {"content": '{"ok": false, "reason": "no such element"}'}),
        type("M", (), {"qualified": "x/y"}), [],
    ))
    r = await tool_assert(
        ctx=_ctx(tmp_path), call_with_fallback=call,
        capture_region=lambda: (b"png", 100, 100, (0, 0)),
        condition="A wombat is on screen",
    )
    assert r["status"] == "ok"
    assert r["ok"] is False


@pytest.mark.asyncio
async def test_read_text_uia_first(tmp_path) -> None:
    """When UIA returns non-empty text, vision is NOT called."""
    call = AsyncMock()
    r = await read_text(
        ctx=_ctx(tmp_path), call_with_fallback=call,
        capture_region=lambda: (b"png", 100, 100, (0, 0)),
        gather_uia_text=lambda: "hello world",
    )
    call.assert_not_called()
    assert r == {"status": "ok", "text": "hello world", "source": "uia"}


@pytest.mark.asyncio
async def test_read_text_falls_back_to_vision(tmp_path) -> None:
    call = AsyncMock(return_value=(
        type("R", (), {"content": "transcribed words"}),
        type("M", (), {"qualified": "x/y"}), [],
    ))
    r = await read_text(
        ctx=_ctx(tmp_path), call_with_fallback=call,
        capture_region=lambda: (b"png", 100, 100, (0, 0)),
        gather_uia_text=lambda: "",
    )
    call.assert_called_once()
    assert r["text"] == "transcribed words"
    assert r["source"] == "vision"
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tools_assert_read.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement `assert_.py`**

`src/windows_use/tools/tier2/assert_.py`:
```python
"""Tier 2 `assert` — true/false assertion about a region via vision."""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from windows_use.tools._common import DispatchContext, dispatch, error, ok
from windows_use.vision.provider import AllProvidersFailed, image_message

CallFn = Callable[..., Awaitable[tuple[Any, Any, list[dict[str, Any]]]]]


async def assert_(
    *, ctx: DispatchContext, call_with_fallback: CallFn,
    capture_region: Callable[[], tuple[bytes, int, int, tuple[int, int]]],
    condition: str, region: Any = None,
) -> dict[str, Any]:
    async def _work() -> dict[str, Any]:
        png, w, h, _origin = capture_region()
        messages = [
            {"role": "system",
             "content": ("Determine whether the stated condition is true given the "
                         "screenshot. Respond ONLY with JSON: "
                         '{"ok": bool, "reason": "..."}.')},
            image_message(text=f"Condition: {condition}", image_png=png),
        ]
        try:
            resp, model, _attempts = await call_with_fallback(
                messages=messages, schema={"type": "json_object"}, timeout_s=30,
            )
        except AllProvidersFailed as e:
            return {
                "status": "model_unavailable",
                "attempted": e.attempts,
                "last_error": e.attempts[-1].get("error", "") if e.attempts else "",
            }
        try:
            data = json.loads(resp.content)
            return ok(
                ok=bool(data["ok"]),
                reason=str(data.get("reason", "")),
                model_used=getattr(model, "qualified", None),
            )
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            return error(code="malformed_response",
                         message=f"{resp.content!r}: {e!r}", retryable=True)

    return await dispatch(
        ctx, tool="assert",
        params={"condition": condition, "region": region},
        target_window=None, work=_work,
    )
```

- [ ] **Step 4: Implement `read_text.py`**

`src/windows_use/tools/tier2/read_text.py`:
```python
"""Tier 2 `read_text` — UIA text dump first, vision OCR fallback."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from windows_use.tools._common import DispatchContext, dispatch, ok
from windows_use.vision.provider import AllProvidersFailed, image_message

CallFn = Callable[..., Awaitable[tuple[Any, Any, list[dict[str, Any]]]]]


async def read_text(
    *, ctx: DispatchContext, call_with_fallback: CallFn,
    capture_region: Callable[[], tuple[bytes, int, int, tuple[int, int]]],
    gather_uia_text: Callable[[], str],
    region: Any = None,
) -> dict[str, Any]:
    async def _work() -> dict[str, Any]:
        text = gather_uia_text()
        if text:
            return ok(text=text, source="uia")
        png, _w, _h, _origin = capture_region()
        messages = [
            {"role": "system",
             "content": ("Transcribe all visible text from the screenshot. "
                         "Preserve line breaks. No commentary.")},
            image_message(text="Transcribe.", image_png=png),
        ]
        try:
            resp, model, _attempts = await call_with_fallback(
                messages=messages, schema=None, timeout_s=30,
            )
        except AllProvidersFailed as e:
            return {
                "status": "model_unavailable",
                "attempted": e.attempts,
                "last_error": e.attempts[-1].get("error", "") if e.attempts else "",
            }
        return ok(text=resp.content.strip(), source="vision",
                  model_used=getattr(model, "qualified", None))

    return await dispatch(
        ctx, tool="read_text", params={"region": region},
        target_window=None, work=_work,
    )
```

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/unit/test_tools_assert_read.py -v`
Expected: 4 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/tools/tier2/assert_.py src/windows_use/tools/tier2/read_text.py tests/unit/test_tools_assert_read.py
git commit -m "feat(tools): tier2 assert + read_text"
```

---

## Task 8.5: Register Tier 2 tools

**Files:**
- Modify: `src/windows_use/tools/tier2/__init__.py`
- Modify: `src/windows_use/server/app.py` (build pipeline + close over Tier 2 deps)
- Create: `tests/unit/test_tier2_registration.py`

The Tier 2 registration needs runtime dependencies (`pipeline`, `call_with_fallback`, `capture_region`, `active_window`). We register **thin closures** that capture the server-wide deps and present a positional-arg-only signature to the MCP layer.

- [ ] **Step 1: Write the failing test**

`tests/unit/test_tier2_registration.py`:
```python
import windows_use.tools.tier2  # noqa: F401  triggers registration

from windows_use.tools.registry import REGISTRY


def test_all_tier2_tools_registered() -> None:
    expected = {"find", "find_all", "extract", "assert", "read_text"}
    names = {s.name for s in REGISTRY.specs()}
    assert expected.issubset(names)
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_tier2_registration.py -v`
Expected: assertion failure.

- [ ] **Step 3: Implement Tier 2 registration**

`src/windows_use/tools/tier2/__init__.py`:
```python
"""Tier 2 tool registration.

Tier 2 tools require runtime dependencies (LocatorPipeline, call_with_fallback,
capture_region, active_window). The server constructs these and calls
`register_tier2()` once at startup with them bound; the handlers wrapped
into the REGISTRY only need MCP-shaped kwargs (the deps are captured in
closures).
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from windows_use.locator.pipeline import LocatorPipeline
from windows_use.tools._common import DispatchContext
from windows_use.tools.registry import REGISTRY
from windows_use.tools.tier2 import assert_, extract, find, read_text


def register_tier2(
    *, ctx: DispatchContext,
    pipeline: LocatorPipeline,
    call_with_fallback: Callable[..., Awaitable[Any]],
    active_window: Callable[[], int],
    capture_region: Callable[[], tuple[bytes, int, int, tuple[int, int]]],
    gather_uia_text: Callable[[], str],
) -> None:
    """Bind runtime deps and register Tier 2 tools."""

    async def _find(*, description: str, region: Any = None) -> dict[str, Any]:
        return await find.find(
            ctx=ctx, pipeline=pipeline, active_window=active_window,
            description=description, region=region,
        )

    async def _find_all(*, description: str, region: Any = None) -> dict[str, Any]:
        return await find.find_all(
            ctx=ctx, pipeline=pipeline, active_window=active_window,
            description=description, region=region,
        )

    async def _extract(
        *, question: str, format: str = "text", region: Any = None,
    ) -> dict[str, Any]:
        return await extract.extract(
            ctx=ctx, call_with_fallback=call_with_fallback,
            capture_region=capture_region,
            question=question, format=format, region=region,
        )

    async def _assert(
        *, condition: str, region: Any = None,
    ) -> dict[str, Any]:
        return await assert_.assert_(
            ctx=ctx, call_with_fallback=call_with_fallback,
            capture_region=capture_region,
            condition=condition, region=region,
        )

    async def _read_text(*, region: Any = None) -> dict[str, Any]:
        return await read_text.read_text(
            ctx=ctx, call_with_fallback=call_with_fallback,
            capture_region=capture_region,
            gather_uia_text=gather_uia_text, region=region,
        )

    REGISTRY.register(name="find", read_only=True, destructive=False,
                      description="Locate a UI element by description.")(_find)
    REGISTRY.register(name="find_all", read_only=True, destructive=False,
                      description="Locate all UI elements matching a description.")(_find_all)
    REGISTRY.register(name="extract", read_only=True, destructive=False,
                      description="Extract a value from the screen via vision.")(_extract)
    REGISTRY.register(name="assert", read_only=True, destructive=False,
                      description="Assert a condition about the screen.")(_assert)
    REGISTRY.register(name="read_text", read_only=True, destructive=False,
                      description="Read all visible text in a region.")(_read_text)
```

The Tier 2 test imports `windows_use.tools.tier2` which triggers the module-load but **NOT** the registration (since registration needs runtime deps). For the registration test, call `register_tier2(...)` with mocks:

Update the test:
```python
from unittest.mock import AsyncMock, MagicMock

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.registry import REGISTRY
from windows_use.tools.tier2 import register_tier2


def test_register_tier2_adds_all_names(tmp_path) -> None:
    ctx = DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )
    # Snapshot to allow re-runs (REGISTRY is process-global).
    existing = {s.name for s in REGISTRY.specs()}
    try:
        register_tier2(
            ctx=ctx, pipeline=MagicMock(),
            call_with_fallback=AsyncMock(),
            active_window=lambda: 0,
            capture_region=lambda: (b"", 1, 1, (0, 0)),
            gather_uia_text=lambda: "",
        )
    except ValueError:
        pytest.skip("already registered; idempotent re-registration unsupported")
    names = {s.name for s in REGISTRY.specs()}
    assert {"find", "find_all", "extract", "assert", "read_text"}.issubset(names - existing | names)
```

- [ ] **Step 4: Wire Tier 2 into `build_app`**

In `src/windows_use/server/app.py`, after the Tier 1 registration loop:
```python
    # Tier 2 needs runtime deps; build them now.
    from windows_use.executor.capture import RegionSpec, capture_region as capture_exec
    from windows_use.executor.windows import get_foreground_window
    from windows_use.locator.uia import walk_window
    from windows_use.tools._common import DispatchContext
    from windows_use.tools.tier2 import register_tier2
    from windows_use.tools.tier2._context import build_locator_pipeline, chain_and_providers

    dispatch_ctx = DispatchContext(
        audit=ctx.audit, policy=ctx.policy,
        abort=ctx.abort, tokens=ctx.tokens,
    )
    pipeline = build_locator_pipeline(cfg=cfg)
    chain, providers = chain_and_providers(cfg)

    async def _call_with_fallback(*, messages, schema, timeout_s):  # type: ignore[no-untyped-def]
        from windows_use.vision.fallback import call_with_fallback
        return await call_with_fallback(
            chain, lambda spec: providers[spec.provider_name],
            messages=messages, schema=schema, timeout_s=timeout_s,
        )

    def _active_window() -> int:
        return int(get_foreground_window())

    def _capture_focused() -> tuple[bytes, int, int, tuple[int, int]]:
        img = capture_exec(RegionSpec(kind="active_window"))
        return img.png_bytes, img.w, img.h, img.origin

    def _gather_uia_text() -> str:
        hwnd = _active_window()
        if not hwnd:
            return ""
        tree = walk_window(hwnd)
        return "\n".join(el.name for el in tree.elements if el.name).strip()

    # Only register Tier 2 if at least one provider is configured.
    if cfg.providers:
        register_tier2(
            ctx=dispatch_ctx, pipeline=pipeline,
            call_with_fallback=_call_with_fallback,
            active_window=_active_window,
            capture_region=_capture_focused,
            gather_uia_text=_gather_uia_text,
        )
```

- [ ] **Step 5: Run the registration test**

Run: `uv run pytest tests/unit/test_tier2_registration.py -v`
Expected: 1 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/tools/tier2/__init__.py src/windows_use/server/app.py tests/unit/test_tier2_registration.py
git commit -m "feat(tools): wire tier2 registration through build_app"
```

---

End of Phase 8. All 30 v0.1 tools are reachable through the MCP server.
