# Phase 7 — Locator pipeline

UIA tree walking + element scoring, vision-grounded coord resolution, find-cache, and the orchestrator that picks between them. End state: `locator.find(description, region)` returns `{x, y, w, h, confidence, source}` where `source ∈ {"uia", "uia+vision", "vision"}`.

Refer to the parent index for conventions. Spec §5.

---

## Task 7.1: UIA tree walker + scoring

**Files:**
- Create: `src/windows_use/locator/uia.py`
- Create: `tests/fixtures/uia_trees/sample_notepad.json`
- Create: `tests/unit/test_locator_uia_scoring.py`

The unit tests use *recorded* UIA trees (JSON) as fixtures. The recording helper itself lives in Phase 10 (`tools/dev/record-uia.py`); for v1 we ship one hand-crafted fixture that exercises every scoring branch.

- [ ] **Step 1: Write the fixture**

`tests/fixtures/uia_trees/sample_notepad.json`:
```json
{
  "window_handle": 12345,
  "elements": [
    {"id": "e1", "name": "File", "automation_id": "FileMenuItem",
     "control_type": "MenuItem", "class_name": "MenuItem",
     "bounds": [10, 30, 50, 60], "enabled": true, "focusable": true,
     "patterns": ["Invoke"]},
    {"id": "e2", "name": "Save", "automation_id": "SaveButton",
     "control_type": "Button", "class_name": "Button",
     "bounds": [100, 60, 60, 30], "enabled": true, "focusable": true,
     "patterns": ["Invoke"]},
    {"id": "e3", "name": "Save", "automation_id": "SecondSave",
     "control_type": "Button", "class_name": "Button",
     "bounds": [200, 60, 60, 30], "enabled": false, "focusable": true,
     "patterns": []},
    {"id": "e4", "name": "Edit text area", "automation_id": "TextArea",
     "control_type": "Edit", "class_name": "Edit",
     "bounds": [0, 100, 800, 400], "enabled": true, "focusable": true,
     "patterns": ["Value"]}
  ]
}
```

- [ ] **Step 2: Write the failing unit tests**

`tests/unit/test_locator_uia_scoring.py`:
```python
import json
from pathlib import Path

import pytest

from windows_use.locator.uia import UiaCandidate, UiaTree, score_candidate


FIXTURE = Path(__file__).parents[1] / "fixtures" / "uia_trees" / "sample_notepad.json"


def _load_tree() -> UiaTree:
    return UiaTree.from_dict(json.loads(FIXTURE.read_text(encoding="utf-8")))


def test_exact_name_match_scores_one() -> None:
    tree = _load_tree()
    el = next(e for e in tree.elements if e.id == "e2")
    s = score_candidate(el, "Save")
    assert s >= 1.0


def test_case_insensitive_name() -> None:
    tree = _load_tree()
    el = next(e for e in tree.elements if e.id == "e2")
    s = score_candidate(el, "save")
    assert 0.80 <= s < 1.0


def test_disabled_element_penalized() -> None:
    tree = _load_tree()
    enabled = next(e for e in tree.elements if e.id == "e2")
    disabled = next(e for e in tree.elements if e.id == "e3")
    assert score_candidate(enabled, "Save") > score_candidate(disabled, "Save")


def test_find_best_returns_top_score() -> None:
    tree = _load_tree()
    best = tree.find_best("Save")
    assert best is not None
    assert best.element.id == "e2"
    assert best.score >= 0.7


def test_find_best_below_threshold_returns_none_when_strict() -> None:
    tree = _load_tree()
    best = tree.find_best("nonexistent description xyz")
    assert best is None or best.score < 0.4
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/unit/test_locator_uia_scoring.py -v`
Expected: ImportError.

- [ ] **Step 4: Implement**

`src/windows_use/locator/uia.py`:
```python
"""UIA tree representation + scoring (spec §5 stage 1).

Two consumers:
  - Unit tests: `UiaTree.from_dict(...)` loads recorded fixtures.
  - Runtime: `walk_focused_window(...)` walks the live UIA tree (Windows only).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Scoring weights (spec §5). Initial hypotheses — tuned in Phase 10.
W_EXACT_NAME = 1.00
W_CI_NAME = 0.85
W_NAME_TOKENS = 0.70
W_AUTOMATION_ID = 0.60
W_CONTROL_TYPE = 0.30
W_CLASS_FUZZY = 0.20
W_ENABLED_FOCUSABLE = 0.10
W_HIDDEN_PENALTY = -0.50


@dataclass(frozen=True)
class UiaElement:
    id: str
    name: str
    automation_id: str
    control_type: str
    class_name: str
    bounds: tuple[int, int, int, int]
    enabled: bool
    focusable: bool
    patterns: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class UiaCandidate:
    element: UiaElement
    score: float


@dataclass(frozen=True)
class UiaTree:
    window_handle: int
    elements: list[UiaElement]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UiaTree":
        return cls(
            window_handle=int(data["window_handle"]),
            elements=[
                UiaElement(
                    id=e["id"],
                    name=e.get("name", ""),
                    automation_id=e.get("automation_id", ""),
                    control_type=e.get("control_type", ""),
                    class_name=e.get("class_name", ""),
                    bounds=tuple(e["bounds"]),  # type: ignore[arg-type]
                    enabled=bool(e.get("enabled", True)),
                    focusable=bool(e.get("focusable", False)),
                    patterns=list(e.get("patterns", [])),
                )
                for e in data["elements"]
            ],
        )

    def find_best(self, description: str) -> UiaCandidate | None:
        scored = [
            UiaCandidate(element=e, score=score_candidate(e, description))
            for e in self.elements
        ]
        if not scored:
            return None
        scored.sort(key=lambda c: c.score, reverse=True)
        return scored[0]


_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _tokens(s: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(s)}


def score_candidate(el: UiaElement, description: str) -> float:
    """Score an element against a textual description (spec §5)."""
    score = 0.0
    desc = description.strip()
    desc_lower = desc.lower()
    desc_tokens = _tokens(desc)

    if el.name == desc:
        score += W_EXACT_NAME
    elif el.name.lower() == desc_lower:
        score += W_CI_NAME
    else:
        name_tokens = _tokens(el.name)
        if desc_tokens and desc_tokens.issubset(name_tokens):
            score += W_NAME_TOKENS

    if el.automation_id and any(t in el.automation_id.lower() for t in desc_tokens):
        score += W_AUTOMATION_ID

    if el.control_type.lower() in desc_tokens or any(
        ct in desc_lower for ct in (el.control_type.lower(),)
    ):
        score += W_CONTROL_TYPE

    if el.class_name and any(t in el.class_name.lower() for t in desc_tokens):
        score += W_CLASS_FUZZY

    if el.enabled and el.focusable:
        score += W_ENABLED_FOCUSABLE

    x, y, w, h = el.bounds
    if w <= 0 or h <= 0:
        score += W_HIDDEN_PENALTY

    return score


def center(el: UiaElement) -> tuple[int, int]:
    x, y, w, h = el.bounds
    return (x + w // 2, y + h // 2)
```

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/unit/test_locator_uia_scoring.py -v`
Expected: 5 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/locator/uia.py tests/fixtures/uia_trees/ tests/unit/test_locator_uia_scoring.py
git commit -m "feat(locator): UIA tree model + scoring + fixture"
```

---

## Task 7.2: Live UIA tree walking (integration only)

**Files:**
- Modify: `src/windows_use/locator/uia.py` (append `walk_focused_window`)
- Create: `tests/integration/test_uia_live_walk.py`

- [ ] **Step 1: Write the failing integration test**

`tests/integration/test_uia_live_walk.py`:
```python
import pytest

pytestmark = pytest.mark.integration


def test_walk_focused_window_returns_some_elements() -> None:
    """Launch Notepad, walk its UIA tree, assert at least one element."""
    from windows_use.executor.windows import (
        close_window, focus_window, launch_process, wait_for_window,
    )
    from windows_use.locator.uia import walk_window

    launch_process("notepad.exe")
    win = wait_for_window(r"Notepad", timeout_ms=5000)
    try:
        focus_window(win["handle"])
        import time as _t
        _t.sleep(0.5)
        tree = walk_window(win["handle"])
        assert tree.window_handle == int(win["handle"])
        assert len(tree.elements) > 0
    finally:
        close_window(win["handle"], force=True)
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/integration/test_uia_live_walk.py -v -m integration`
Expected: AttributeError on `walk_window`.

- [ ] **Step 3: Append to `uia.py`**

```python


def walk_window(hwnd: int, *, max_depth: int = 5, max_elements: int = 500) -> UiaTree:
    """Walk the UIA tree rooted at the given window. Windows-only."""
    import uiautomation as auto  # type: ignore[import-not-found]

    root = auto.ControlFromHandle(hwnd)
    if root is None:
        return UiaTree(window_handle=hwnd, elements=[])

    elements: list[UiaElement] = []

    def _patterns(ctrl: Any) -> list[str]:
        names: list[str] = []
        for attr in ("GetInvokePattern", "GetTogglePattern", "GetValuePattern",
                     "GetSelectionItemPattern", "GetExpandCollapsePattern"):
            if hasattr(ctrl, attr):
                try:
                    p = getattr(ctrl, attr)()
                    if p is not None:
                        names.append(attr.replace("Get", "").replace("Pattern", ""))
                except Exception:
                    pass
        return names

    def _visit(ctrl: Any, depth: int) -> None:
        if len(elements) >= max_elements or depth > max_depth:
            return
        try:
            rect = ctrl.BoundingRectangle
            bounds = (rect.left, rect.top,
                      rect.right - rect.left, rect.bottom - rect.top)
        except Exception:
            bounds = (0, 0, 0, 0)
        try:
            elements.append(UiaElement(
                id=str(id(ctrl)),
                name=ctrl.Name or "",
                automation_id=ctrl.AutomationId or "",
                control_type=ctrl.ControlTypeName or "",
                class_name=ctrl.ClassName or "",
                bounds=bounds,
                enabled=bool(ctrl.IsEnabled),
                focusable=bool(getattr(ctrl, "IsKeyboardFocusable", False)),
                patterns=_patterns(ctrl),
            ))
        except Exception:
            return
        for child in ctrl.GetChildren():
            _visit(child, depth + 1)

    _visit(root, 0)
    return UiaTree(window_handle=hwnd, elements=elements)


def element_at_point(hwnd: int, x: int, y: int) -> UiaElement | None:
    """For the click() UIA fast-path: find a UIA element at virtual-desktop (x,y)."""
    import uiautomation as auto  # type: ignore[import-not-found]

    ctrl = auto.ControlFromPoint(x, y)
    if ctrl is None:
        return None
    try:
        rect = ctrl.BoundingRectangle
        bounds = (rect.left, rect.top,
                  rect.right - rect.left, rect.bottom - rect.top)
    except Exception:
        bounds = (0, 0, 0, 0)
    return UiaElement(
        id=str(id(ctrl)),
        name=ctrl.Name or "",
        automation_id=ctrl.AutomationId or "",
        control_type=ctrl.ControlTypeName or "",
        class_name=ctrl.ClassName or "",
        bounds=bounds,
        enabled=bool(ctrl.IsEnabled),
        focusable=bool(getattr(ctrl, "IsKeyboardFocusable", False)),
        patterns=["Invoke"] if hasattr(ctrl, "GetInvokePattern") else [],
    )


def invoke_element_by_id(hwnd: int, element_id: str) -> bool:
    """Find the element again (by repeating the walk) and call InvokePattern.

    Returns True on success. Used by the click() UIA fast-path.
    """
    import uiautomation as auto  # type: ignore[import-not-found]

    root = auto.ControlFromHandle(hwnd)
    if root is None:
        return False
    queue = [root]
    while queue:
        ctrl = queue.pop()
        if str(id(ctrl)) == element_id:
            try:
                pattern = ctrl.GetInvokePattern()
                if pattern is None:
                    return False
                pattern.Invoke()
                return True
            except Exception:
                return False
        queue.extend(ctrl.GetChildren())
    return False
```

- [ ] **Step 4: Commit**

```bash
git add src/windows_use/locator/uia.py tests/integration/test_uia_live_walk.py
git commit -m "feat(locator): live UIA tree walker + element-by-point"
```

---

## Task 7.3: Find cache

**Files:**
- Create: `src/windows_use/locator/cache.py`
- Create: `tests/unit/test_locator_cache.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_locator_cache.py`:
```python
import time

import pytest

from windows_use.locator.cache import FindCache


def test_set_then_get() -> None:
    cache = FindCache(ttl_seconds=60)
    cache.set(window_handle=1, description="Save", value={"x": 10, "y": 20})
    assert cache.get(window_handle=1, description="Save") == {"x": 10, "y": 20}


def test_miss_returns_none() -> None:
    cache = FindCache(ttl_seconds=60)
    assert cache.get(window_handle=1, description="Save") is None


def test_expires_after_ttl() -> None:
    cache = FindCache(ttl_seconds=0.05)
    cache.set(window_handle=1, description="Save", value={"x": 1})
    time.sleep(0.1)
    assert cache.get(window_handle=1, description="Save") is None


def test_per_window_isolated() -> None:
    cache = FindCache(ttl_seconds=60)
    cache.set(window_handle=1, description="Save", value={"x": 1})
    assert cache.get(window_handle=2, description="Save") is None
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_locator_cache.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/locator/cache.py`:
```python
"""TTL-based find cache (spec §5)."""
from __future__ import annotations

import time
from typing import Any


class FindCache:
    """Per-(window, description) cache with TTL. Single-process, not thread-safe."""

    def __init__(self, *, ttl_seconds: float = 2.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._store: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}

    def get(self, *, window_handle: int, description: str) -> dict[str, Any] | None:
        key = (window_handle, description)
        entry = self._store.get(key)
        if entry is None:
            return None
        ts, value = entry
        if time.monotonic() - ts > self.ttl_seconds:
            del self._store[key]
            return None
        return value

    def set(
        self, *, window_handle: int, description: str, value: dict[str, Any],
    ) -> None:
        self._store[(window_handle, description)] = (time.monotonic(), value)

    def invalidate_window(self, window_handle: int) -> None:
        self._store = {
            k: v for k, v in self._store.items() if k[0] != window_handle
        }
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_locator_cache.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/locator/cache.py tests/unit/test_locator_cache.py
git commit -m "feat(locator): TTL find cache"
```

---

## Task 7.4: Vision grounding stage

**Files:**
- Create: `src/windows_use/locator/vision.py`
- Create: `tests/unit/test_locator_vision.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_locator_vision.py`:
```python
import pytest

from windows_use.locator.vision import (
    VisionGrounding, parse_grounding_response, translate_coords,
)


def test_parse_valid_json() -> None:
    parsed = parse_grounding_response('{"found": true, "x": 10, "y": 20, "w": 30, "h": 40, "confidence": 0.9}')
    assert parsed.found
    assert parsed.x == 10
    assert parsed.w == 30
    assert parsed.confidence == 0.9


def test_parse_invalid_json_returns_not_found() -> None:
    parsed = parse_grounding_response("not json at all")
    assert not parsed.found


def test_parse_extracts_json_from_prose() -> None:
    """Some models wrap JSON in markdown code fences."""
    body = "```json\n{\"found\": true, \"x\": 1, \"y\": 2, \"w\": 3, \"h\": 4, \"confidence\": 0.8}\n```"
    parsed = parse_grounding_response(body)
    assert parsed.found


def test_translate_coords_applies_origin() -> None:
    out = translate_coords(x=10, y=20, w=5, h=5, origin=(100, 200))
    assert out == (110, 220, 5, 5)
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_locator_vision.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/locator/vision.py`:
```python
"""Vision grounding stage (spec §5 stage 2).

Stateless functions that take a screenshot + description and resolve coords
via the configured vision provider. The pipeline (Task 7.5) wires this to
call_with_fallback.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass


GROUNDING_SYSTEM_PROMPT = (
    "You are a UI grounding assistant. Given a screenshot of a window and a "
    "textual description of an element, locate the element and respond with a "
    "single JSON object. Coordinates are top-left-origin pixels relative to "
    "the captured image. Do not include any text outside the JSON."
)


@dataclass(frozen=True)
class GroundingResult:
    found: bool
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    confidence: float = 0.0


_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_JSON_OBJ = re.compile(r"\{[^{}]*\}", re.DOTALL)


def build_grounding_prompt(*, description: str, image_w: int, image_h: int) -> str:
    return (
        f"Find: '{description}'.\n"
        f"Image size: {image_w}x{image_h}.\n"
        "Respond ONLY with JSON: "
        '{"found": bool, "x": int, "y": int, "w": int, "h": int, "confidence": float}.\n'
        "Coordinates are TOP-LEFT of the element's bounding box."
    )


def parse_grounding_response(text: str) -> GroundingResult:
    """Extract the JSON object from the response text and normalize fields."""
    body = text.strip()
    # Try fenced code first
    m = _FENCE.search(body)
    if m:
        body = m.group(1)
    else:
        m = _JSON_OBJ.search(body)
        if m:
            body = m.group(0)
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return GroundingResult(found=False)
    if not data.get("found"):
        return GroundingResult(found=False)
    try:
        return GroundingResult(
            found=True,
            x=int(data["x"]), y=int(data["y"]),
            w=int(data["w"]), h=int(data["h"]),
            confidence=float(data.get("confidence", 0.0)),
        )
    except (KeyError, TypeError, ValueError):
        return GroundingResult(found=False)


def translate_coords(
    *, x: int, y: int, w: int, h: int, origin: tuple[int, int],
) -> tuple[int, int, int, int]:
    """Translate model-space coords (relative to capture) to virtual-desktop coords."""
    ox, oy = origin
    return (x + ox, y + oy, w, h)


@dataclass
class VisionGrounding:
    """Provider+model+fallback wrapper used by the pipeline."""
    call_with_fallback: object  # callable; type-erased to avoid circular import

    async def ground(
        self, *, description: str, image_png: bytes, image_w: int, image_h: int,
        origin: tuple[int, int], timeout_s: float = 30,
    ) -> tuple[GroundingResult, str | None, list[dict[str, object]]]:
        """Returns (result_translated_to_virtual_coords, model_used, attempts)."""
        from windows_use.vision.provider import image_message

        messages = [
            {"role": "system", "content": GROUNDING_SYSTEM_PROMPT},
            image_message(
                text=build_grounding_prompt(
                    description=description, image_w=image_w, image_h=image_h,
                ),
                image_png=image_png,
            ),
        ]
        resp, model_used, attempts = await self.call_with_fallback(  # type: ignore[misc]
            messages=messages, schema={"type": "json_object"}, timeout_s=timeout_s,
        )
        parsed = parse_grounding_response(resp.content)
        if not parsed.found:
            return parsed, model_used.qualified if model_used else None, attempts
        tx, ty, tw, th = translate_coords(
            x=parsed.x, y=parsed.y, w=parsed.w, h=parsed.h, origin=origin,
        )
        return (
            GroundingResult(found=True, x=tx, y=ty, w=tw, h=th,
                            confidence=parsed.confidence),
            model_used.qualified if model_used else None,
            attempts,
        )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_locator_vision.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/locator/vision.py tests/unit/test_locator_vision.py
git commit -m "feat(locator): vision grounding (prompt build, response parse, coord translate)"
```

---

## Task 7.5: Pipeline orchestrator

**Files:**
- Create: `src/windows_use/locator/pipeline.py`
- Create: `tests/unit/test_locator_pipeline.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_locator_pipeline.py`:
```python
from unittest.mock import AsyncMock

import pytest

from windows_use.locator.pipeline import LocatorPipeline, FindResult
from windows_use.locator.uia import UiaCandidate, UiaElement, UiaTree


def _el(name: str = "Save", bounds=(100, 50, 60, 30)) -> UiaElement:
    return UiaElement(
        id="x", name=name, automation_id="", control_type="Button",
        class_name="", bounds=bounds, enabled=True, focusable=True,
        patterns=["Invoke"],
    )


@pytest.mark.asyncio
async def test_uia_high_score_returns_immediately() -> None:
    tree = UiaTree(window_handle=1, elements=[_el("Save")])
    pipeline = LocatorPipeline(
        walk_window=lambda h: tree,
        capture=lambda h: (b"", 100, 100, (0, 0)),
        vision_ground=AsyncMock(),
        cache=None,
    )
    result = await pipeline.find(description="Save", window_handle=1)
    assert isinstance(result, FindResult)
    assert result.source == "uia"
    assert result.x == 130  # center of (100,50,60,30)


@pytest.mark.asyncio
async def test_uia_low_score_falls_back_to_vision() -> None:
    tree = UiaTree(window_handle=1, elements=[_el("Open")])  # no Save
    from windows_use.locator.vision import GroundingResult
    vision = AsyncMock(return_value=(
        GroundingResult(found=True, x=200, y=80, w=20, h=10, confidence=0.9),
        "openai/gpt-4o", []
    ))
    pipeline = LocatorPipeline(
        walk_window=lambda h: tree,
        capture=lambda h: (b"png", 800, 600, (0, 0)),
        vision_ground=vision,
        cache=None,
    )
    result = await pipeline.find(description="Save", window_handle=1)
    assert result.source == "vision"
    assert result.x == 210  # center of (200,80,20,10) = (200+10, 80+5)


@pytest.mark.asyncio
async def test_vision_failure_returns_not_found() -> None:
    tree = UiaTree(window_handle=1, elements=[])
    from windows_use.locator.vision import GroundingResult
    vision = AsyncMock(return_value=(GroundingResult(found=False), None, []))
    pipeline = LocatorPipeline(
        walk_window=lambda h: tree,
        capture=lambda h: (b"png", 800, 600, (0, 0)),
        vision_ground=vision,
        cache=None,
    )
    result = await pipeline.find(description="Save", window_handle=1)
    assert result is None
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_locator_pipeline.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/locator/pipeline.py`:
```python
"""Stage 1 (UIA) → Stage 2 (vision) orchestrator (spec §5)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from windows_use.locator.cache import FindCache
from windows_use.locator.uia import UiaTree, center
from windows_use.locator.vision import GroundingResult


UIA_RETURN_THRESHOLD = 0.7
UIA_VERIFY_THRESHOLD = 0.4

WalkWindow = Callable[[int], UiaTree]
Capture = Callable[[int], tuple[bytes, int, int, tuple[int, int]]]
VisionGroundFn = Callable[..., Awaitable[tuple[GroundingResult, str | None, list[dict[str, Any]]]]]


@dataclass(frozen=True)
class FindResult:
    x: int
    y: int
    w: int
    h: int
    confidence: float
    source: str   # "uia" | "uia+vision" | "vision"
    model_used: str | None = None


@dataclass
class LocatorPipeline:
    walk_window: WalkWindow
    capture: Capture
    vision_ground: VisionGroundFn
    cache: FindCache | None = None

    async def find(
        self, *, description: str, window_handle: int,
    ) -> FindResult | None:
        if self.cache is not None:
            cached = self.cache.get(window_handle=window_handle, description=description)
            if cached is not None:
                return FindResult(**cached)

        tree = self.walk_window(window_handle)
        best = tree.find_best(description)

        if best is not None and best.score >= UIA_RETURN_THRESHOLD:
            cx, cy = center(best.element)
            bx, by, bw, bh = best.element.bounds
            result = FindResult(
                x=cx, y=cy, w=bw, h=bh, confidence=best.score, source="uia",
            )
            self._cache_set(window_handle, description, result)
            return result

        # Stage 2 — vision
        image_png, image_w, image_h, origin = self.capture(window_handle)
        ground, model_used, _attempts = await self.vision_ground(
            description=description, image_png=image_png,
            image_w=image_w, image_h=image_h, origin=origin,
        )
        if not ground.found:
            return None

        # Verifier path: if uia candidate exists between thresholds AND vision agrees
        # within tolerance, mark "uia+vision". Otherwise pure "vision".
        if best is not None and UIA_VERIFY_THRESHOLD <= best.score < UIA_RETURN_THRESHOLD:
            ucx, ucy = center(best.element)
            if abs(ucx - (ground.x + ground.w // 2)) <= 50 \
               and abs(ucy - (ground.y + ground.h // 2)) <= 50:
                bx, by, bw, bh = best.element.bounds
                result = FindResult(
                    x=ucx, y=ucy, w=bw, h=bh,
                    confidence=max(best.score, ground.confidence),
                    source="uia+vision", model_used=model_used,
                )
                self._cache_set(window_handle, description, result)
                return result

        cx = ground.x + ground.w // 2
        cy = ground.y + ground.h // 2
        result = FindResult(
            x=cx, y=cy, w=ground.w, h=ground.h,
            confidence=ground.confidence, source="vision",
            model_used=model_used,
        )
        self._cache_set(window_handle, description, result)
        return result

    def _cache_set(self, hwnd: int, desc: str, r: FindResult) -> None:
        if self.cache is None:
            return
        self.cache.set(
            window_handle=hwnd, description=desc,
            value={"x": r.x, "y": r.y, "w": r.w, "h": r.h,
                   "confidence": r.confidence, "source": r.source,
                   "model_used": r.model_used},
        )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_locator_pipeline.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/locator/pipeline.py tests/unit/test_locator_pipeline.py
git commit -m "feat(locator): UIA→vision pipeline with verifier path"
```

---

## Task 7.6: UIA InvokePattern fast-path in `click`

**Files:**
- Modify: `src/windows_use/tools/tier1/pointer.py` (extend `click` only)
- Create: `tests/unit/test_click_uia_fastpath.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_click_uia_fastpath.py`:
```python
from unittest.mock import MagicMock, patch

import pytest

from windows_use.config.schema import PolicyConfig
from windows_use.safety.audit import AuditLog
from windows_use.safety.hotkey import AbortFlag
from windows_use.safety.policy import PolicyGuard
from windows_use.safety.tokens import TokenSigner
from windows_use.tools._common import DispatchContext
from windows_use.tools.tier1.pointer import click


def _ctx(tmp_path) -> DispatchContext:
    return DispatchContext(
        audit=AuditLog(dir=tmp_path, retention_days=30),
        policy=PolicyGuard(config=PolicyConfig()),
        abort=AbortFlag(),
        tokens=TokenSigner(secret=b"k", ttl_seconds=60),
    )


@pytest.mark.asyncio
async def test_click_uses_uia_when_invokable(tmp_path) -> None:
    fake_el = MagicMock()
    fake_el.patterns = ["Invoke"]
    fake_el.id = "x"
    with patch("windows_use.tools.tier1.pointer.element_at_point",
               return_value=fake_el), \
         patch("windows_use.tools.tier1.pointer.invoke_element_by_id",
               return_value=True), \
         patch("windows_use.tools.tier1.pointer.click_at") as click_at_mock, \
         patch("windows_use.tools.tier1.pointer._target_window_for_coords",
               return_value=None):
        r = await click(ctx=_ctx(tmp_path), x=10, y=20)
    assert r["status"] == "ok"
    assert r["source"] == "uia"
    click_at_mock.assert_not_called()


@pytest.mark.asyncio
async def test_click_falls_back_to_sendinput_without_invoke(tmp_path) -> None:
    fake_el = MagicMock()
    fake_el.patterns = []
    fake_el.id = "x"
    with patch("windows_use.tools.tier1.pointer.element_at_point",
               return_value=fake_el), \
         patch("windows_use.tools.tier1.pointer.click_at") as click_at_mock, \
         patch("windows_use.tools.tier1.pointer._target_window_for_coords",
               return_value=None):
        r = await click(ctx=_ctx(tmp_path), x=10, y=20)
    assert r["status"] == "ok"
    assert r["source"] == "sendinput"
    click_at_mock.assert_called_once_with(10, 20, button="left", count=1)


@pytest.mark.asyncio
async def test_click_force_pixel_skips_uia(tmp_path) -> None:
    fake_el = MagicMock()
    fake_el.patterns = ["Invoke"]
    fake_el.id = "x"
    with patch("windows_use.tools.tier1.pointer.element_at_point",
               return_value=fake_el), \
         patch("windows_use.tools.tier1.pointer.click_at") as click_at_mock, \
         patch("windows_use.tools.tier1.pointer._target_window_for_coords",
               return_value=None):
        r = await click(ctx=_ctx(tmp_path), x=10, y=20, force_pixel_click=True)
    assert r["source"] == "sendinput"
    click_at_mock.assert_called_once()
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_click_uia_fastpath.py -v`
Expected: failures — `click` doesn't yet accept `force_pixel_click` or check UIA.

- [ ] **Step 3: Modify `click` in `pointer.py`**

Replace the existing `click` definition:
```python
async def click(
    *, ctx: DispatchContext, x: int, y: int,
    button: Button = "left", count: int = 1,
    force_pixel_click: bool = False,
    approval_token: str | None = None,
) -> dict[str, object]:
    async def _work() -> dict[str, object]:
        start = time.monotonic()
        if not force_pixel_click and button == "left" and count == 1:
            from windows_use.locator.uia import element_at_point, invoke_element_by_id
            try:
                el = element_at_point(0, x, y)
            except Exception:
                el = None
            if el is not None and "Invoke" in el.patterns:
                target_hwnd = (_target_window_for_coords(x, y) or {}).get("handle", 0)
                if target_hwnd and invoke_element_by_id(int(target_hwnd), el.id):
                    return ok(
                        took_ms=int((time.monotonic() - start) * 1000),
                        source="uia",
                    )
        click_at(x, y, button=button, count=count)
        return ok(
            took_ms=int((time.monotonic() - start) * 1000),
            source="sendinput",
        )

    return await dispatch(
        ctx, tool="click",
        params={"x": x, "y": y, "button": button, "count": count,
                "force_pixel_click": force_pixel_click},
        target_window=_target_window_for_coords(x, y),
        work=_work, approval_token=approval_token,
    )
```

(Update the `element_at_point` signature in `uia.py` if needed: the test patches at the `pointer` module's import path, so the import line at the top of the function — `from windows_use.locator.uia import element_at_point, invoke_element_by_id` — must be present.)

Update Phase 7.2's `element_at_point` signature reference: the function takes `(hwnd, x, y)` in `uia.py` but here we don't yet know the hwnd. Adjust the imports:

Replace the function call sequence above with:
```python
            try:
                hwnd = 0
                tw = _target_window_for_coords(x, y)
                if tw is not None:
                    hwnd = int(tw["handle"])
                el = element_at_point(hwnd, x, y)
            except Exception:
                el = None
```

- [ ] **Step 4: Update `element_at_point` to ignore `hwnd` since it uses `ControlFromPoint`**

Modify `walk_window` is fine. `element_at_point` already ignores hwnd in the body (only uses x, y for `ControlFromPoint`). Keep the signature as-is.

- [ ] **Step 5: Re-run tests**

Run: `uv run pytest tests/unit/test_click_uia_fastpath.py tests/unit/test_tools_pointer.py -v`
Expected: all pass. (The Phase 6 mock-based test for `click` still passes because it patches `click_at` and doesn't patch `element_at_point` — when `element_at_point` returns `None` or raises, click falls through to `click_at`. Update the Phase 6 test so it patches `element_at_point` to return `None` as well — see step 6.)

- [ ] **Step 6: Patch the Phase 6 `test_click_invokes_executor_with_coords` to also stub UIA**

Re-open `tests/unit/test_tools_pointer.py` and modify the first test:
```python
@pytest.mark.asyncio
async def test_click_invokes_executor_with_coords(tmp_path) -> None:
    with patch("windows_use.tools.tier1.pointer.click_at") as m, \
         patch("windows_use.tools.tier1.pointer.element_at_point",
               return_value=None):
        result = await click(ctx=_ctx(tmp_path), x=10, y=20, button="left", count=1)
    m.assert_called_once_with(10, 20, button="left", count=1)
    assert result["status"] == "ok"
    assert result["source"] == "sendinput"
```

Re-run unit tests:
Run: `uv run pytest tests/unit/test_tools_pointer.py tests/unit/test_click_uia_fastpath.py -v`
Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add src/windows_use/tools/tier1/pointer.py tests/unit/test_click_uia_fastpath.py tests/unit/test_tools_pointer.py
git commit -m "feat(tools): UIA InvokePattern fast-path in click()"
```

---

End of Phase 7. The locator works end-to-end given a vision provider; the `click` tool now uses UIA invocation when available. Phase 8 wires the locator to the Tier 2 tools.
