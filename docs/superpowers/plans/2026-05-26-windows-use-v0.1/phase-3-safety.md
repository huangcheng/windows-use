# Phase 3 — Safety subsystem

Audit JSONL writer, policy guard (allowlist + forbidden + heuristics), HMAC approval token signing, abort-hotkey background thread. End state: tools can be wrapped in policy + audit at the dispatcher layer; the hotkey thread sets a process-wide abort flag observable from every primitive.

Refer to the parent index for conventions. Spec §6.

---

## Task 3.1: Audit log JSONL writer

**Files:**
- Create: `src/windows_use/safety/audit.py`
- Create: `tests/unit/test_safety_audit.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_safety_audit.py`:
```python
import json
from pathlib import Path

import pytest

from windows_use.safety.audit import AuditLog, AuditEntry


def _make_entry(**kw: object) -> AuditEntry:
    base: dict[str, object] = {
        "tool": "click",
        "params": {"x": 1, "y": 2},
        "target_window": None,
        "policy": {"allowlist_hit": True, "heuristics_tripped": []},
        "result": {"status": "ok"},
        "client_info": {"name": "test", "version": "0.0"},
        "request_id": "req-1",
    }
    base.update(kw)
    return AuditEntry(**base)  # type: ignore[arg-type]


def test_audit_writer_appends_jsonl(tmp_path: Path) -> None:
    log = AuditLog(dir=tmp_path, retention_days=30)
    log.write(_make_entry())
    log.write(_make_entry(tool="type", params={"text": "hi"}))
    files = list(tmp_path.glob("*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    parsed = [json.loads(l) for l in lines]
    assert parsed[0]["tool"] == "click"
    assert parsed[1]["tool"] == "type"
    assert "ts" in parsed[0]


def test_audit_writer_creates_dir(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "audit"
    log = AuditLog(dir=target, retention_days=30)
    log.write(_make_entry())
    assert target.exists()


def test_audit_retention_prunes_old(tmp_path: Path) -> None:
    log = AuditLog(dir=tmp_path, retention_days=1)
    old = tmp_path / "2020-01-01.jsonl"
    old.write_text("{}\n", encoding="utf-8")
    log.prune()
    assert not old.exists()


def test_audit_redacts_api_keys_in_params(tmp_path: Path) -> None:
    log = AuditLog(dir=tmp_path, retention_days=30)
    log.write(_make_entry(tool="x", params={"api_key": "sk-secret", "ok": 1}))
    line = (next(tmp_path.glob("*.jsonl"))).read_text(encoding="utf-8")
    assert "sk-secret" not in line
    assert "[REDACTED]" in line
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_safety_audit.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/safety/audit.py`:
```python
"""Append-only JSONL audit log + screenshot store (spec §6.4)."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_REDACT_KEYS = re.compile(r"^(api[_-]?key|authorization|token|secret|password)$", re.I)


@dataclass
class AuditEntry:
    tool: str
    params: dict[str, Any]
    target_window: dict[str, Any] | None
    policy: dict[str, Any]
    result: dict[str, Any]
    client_info: dict[str, Any]
    request_id: str
    screenshot_path: str | None = None
    model_used: str | None = None
    fallback_chain: list[dict[str, Any]] = field(default_factory=list)
    task_id: str | None = None
    ts: str = ""

    def __post_init__(self) -> None:
        if not self.ts:
            self.ts = datetime.now(timezone.utc).isoformat()


def _redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: ("[REDACTED]" if _REDACT_KEYS.match(k) else _redact(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(v) for v in obj]
    return obj


class AuditLog:
    def __init__(self, *, dir: Path, retention_days: int = 30) -> None:
        self.dir = Path(dir).expanduser()
        self.retention_days = retention_days
        self.dir.mkdir(parents=True, exist_ok=True)

    def _today_path(self) -> Path:
        return self.dir / f"{datetime.now(timezone.utc):%Y-%m-%d}.jsonl"

    def write(self, entry: AuditEntry) -> None:
        data = _redact(asdict(entry))
        line = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        path = self._today_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def prune(self) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.retention_days)
        removed = 0
        for p in self.dir.glob("*.jsonl"):
            try:
                day = datetime.strptime(p.stem, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if day < cutoff:
                p.unlink()
                removed += 1
        return removed
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_safety_audit.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/safety/audit.py tests/unit/test_safety_audit.py
git commit -m "feat(safety): JSONL audit log with rotation, retention, and key redaction"
```

---

## Task 3.2: HMAC approval token sign/verify

**Files:**
- Create: `src/windows_use/safety/tokens.py`
- Create: `tests/unit/test_safety_tokens.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_safety_tokens.py`:
```python
import time

import pytest

from windows_use.safety.tokens import ApprovalScope, TokenSigner


def _scope() -> ApprovalScope:
    return ApprovalScope(tool="click", params={"x": 1, "y": 2}, target_window=42)


def test_token_roundtrip() -> None:
    signer = TokenSigner(secret=b"k", ttl_seconds=60)
    token = signer.sign(_scope())
    assert signer.verify(token, _scope()) is True


def test_token_rejects_param_mutation() -> None:
    signer = TokenSigner(secret=b"k", ttl_seconds=60)
    token = signer.sign(_scope())
    mutated = ApprovalScope(tool="click", params={"x": 1, "y": 99}, target_window=42)
    assert signer.verify(token, mutated) is False


def test_token_rejects_different_secret() -> None:
    sa = TokenSigner(secret=b"a", ttl_seconds=60)
    sb = TokenSigner(secret=b"b", ttl_seconds=60)
    token = sa.sign(_scope())
    assert sb.verify(token, _scope()) is False


def test_token_expires() -> None:
    signer = TokenSigner(secret=b"k", ttl_seconds=0)
    token = signer.sign(_scope())
    time.sleep(0.05)
    assert signer.verify(token, _scope()) is False


def test_token_single_use() -> None:
    signer = TokenSigner(secret=b"k", ttl_seconds=60)
    token = signer.sign(_scope())
    assert signer.verify(token, _scope()) is True
    assert signer.verify(token, _scope()) is False  # already consumed
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_safety_tokens.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/safety/tokens.py`:
```python
"""HMAC-signed, single-use, scoped approval tokens (spec §6.3)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ApprovalScope:
    tool: str
    params: dict[str, Any]
    target_window: int | None

    def canonical(self) -> bytes:
        payload = {
            "tool": self.tool,
            "params": self.params,
            "target_window": self.target_window,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64dec(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


class TokenSigner:
    """One signer per server-start; secret rotates on every cold boot."""

    def __init__(self, *, secret: bytes | None = None, ttl_seconds: int = 300) -> None:
        self.secret = secret or secrets.token_bytes(32)
        self.ttl_seconds = ttl_seconds
        self._used: set[str] = set()

    def sign(self, scope: ApprovalScope) -> str:
        nonce = _b64(secrets.token_bytes(12))
        issued = int(time.time())
        meta = json.dumps(
            {"n": nonce, "t": issued},
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        digest = hmac.new(self.secret, scope.canonical() + meta, hashlib.sha256).digest()
        return f"{_b64(meta)}.{_b64(digest)}"

    def verify(self, token: str, scope: ApprovalScope) -> bool:
        try:
            meta_b64, sig_b64 = token.split(".", 1)
            meta_raw = _b64dec(meta_b64)
            meta = json.loads(meta_raw.decode("utf-8"))
            sig = _b64dec(sig_b64)
        except (ValueError, json.JSONDecodeError):
            return False
        expected = hmac.new(self.secret, scope.canonical() + meta_raw, hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            return False
        if int(time.time()) - int(meta["t"]) > self.ttl_seconds:
            return False
        nonce = str(meta["n"])
        if nonce in self._used:
            return False
        self._used.add(nonce)
        return True
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_safety_tokens.py -v`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/safety/tokens.py tests/unit/test_safety_tokens.py
git commit -m "feat(safety): HMAC approval tokens (scoped, single-use, TTL)"
```

---

## Task 3.3: Policy guard

**Files:**
- Create: `src/windows_use/safety/policy.py`
- Create: `tests/unit/test_safety_policy.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_safety_policy.py`:
```python
from windows_use.config.schema import PolicyConfig
from windows_use.safety.policy import (
    Decision, PolicyGuard, TargetContext, evaluate_heuristics,
)


def _ctx(**kw: object) -> TargetContext:
    base: dict[str, object] = {
        "tool": "click",
        "params": {"x": 1, "y": 2},
        "target_window": {"handle": 1, "title": "Notepad", "process": "notepad.exe"},
    }
    base.update(kw)
    return TargetContext(**base)  # type: ignore[arg-type]


def test_forbidden_process_is_policy_denied() -> None:
    cfg = PolicyConfig(forbidden_processes=["notepad.exe"])
    guard = PolicyGuard(config=cfg)
    decision = guard.evaluate(_ctx())
    assert decision == Decision.POLICY_DENIED


def test_allowlist_match_executes() -> None:
    cfg = PolicyConfig(allowed_processes=["notepad.exe"])
    guard = PolicyGuard(config=cfg)
    assert guard.evaluate(_ctx()) == Decision.EXECUTE


def test_allowlist_miss_needs_approval() -> None:
    cfg = PolicyConfig(allowed_processes=["chrome.exe"])
    guard = PolicyGuard(config=cfg)
    assert guard.evaluate(_ctx()) == Decision.NEEDS_APPROVAL


def test_empty_allowlist_means_unrestricted() -> None:
    cfg = PolicyConfig()
    guard = PolicyGuard(config=cfg)
    assert guard.evaluate(_ctx()) == Decision.EXECUTE


def test_heuristic_multiline_type_needs_approval() -> None:
    cfg = PolicyConfig(warn_on_multiline_type=True)
    guard = PolicyGuard(config=cfg)
    ctx = _ctx(tool="type", params={"text": "a\nb"})
    assert guard.evaluate(ctx) == Decision.NEEDS_APPROVAL


def test_heuristic_long_drag_needs_approval() -> None:
    tripped = evaluate_heuristics(
        tool="drag",
        params={"x1": 0, "y1": 0, "x2": 800, "y2": 0},
        config=PolicyConfig(),
    )
    assert "long_drag" in tripped
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_safety_policy.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/safety/policy.py`:
```python
"""Policy guard: allowlist + forbidden + heuristics (spec §6.2)."""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from typing import Any

from windows_use.config.schema import PolicyConfig


class Decision(enum.Enum):
    EXECUTE = "execute"
    NEEDS_APPROVAL = "needs_approval"
    POLICY_DENIED = "policy_denied"


@dataclass(frozen=True)
class TargetContext:
    tool: str
    params: dict[str, Any]
    target_window: dict[str, Any] | None


def evaluate_heuristics(
    *, tool: str, params: dict[str, Any], config: PolicyConfig,
) -> list[str]:
    tripped: list[str] = []
    if config.warn_on_multiline_type and tool == "type":
        text = str(params.get("text", ""))
        if "\n" in text or "\r" in text:
            tripped.append("multiline_type")
    if config.warn_on_long_drag and tool == "drag":
        x1, y1 = int(params.get("x1", 0)), int(params.get("y1", 0))
        x2, y2 = int(params.get("x2", 0)), int(params.get("y2", 0))
        if (x2 - x1) ** 2 + (y2 - y1) ** 2 > 500 ** 2:
            tripped.append("long_drag")
    return tripped


class PolicyGuard:
    def __init__(self, *, config: PolicyConfig) -> None:
        self.config = config
        self._forbidden_proc = {p.lower() for p in config.forbidden_processes}
        self._allowed_proc = {p.lower() for p in config.allowed_processes}
        self._forbidden_title = [re.compile(r) for r in config.forbidden_window_titles_regex]
        self._allowed_title = [re.compile(r) for r in config.allowed_window_titles_regex]

    def evaluate(self, ctx: TargetContext) -> Decision:
        win = ctx.target_window or {}
        proc = str(win.get("process", "")).lower()
        title = str(win.get("title", ""))

        if proc in self._forbidden_proc:
            return Decision.POLICY_DENIED
        if any(p.search(title) for p in self._forbidden_title):
            return Decision.POLICY_DENIED

        allowlist_active = bool(self._allowed_proc or self._allowed_title)
        in_allowlist = (
            proc in self._allowed_proc
            or any(p.search(title) for p in self._allowed_title)
        )
        if allowlist_active and not in_allowlist:
            return Decision.NEEDS_APPROVAL

        if evaluate_heuristics(tool=ctx.tool, params=ctx.params, config=self.config):
            return Decision.NEEDS_APPROVAL

        return Decision.EXECUTE

    def reason(self, ctx: TargetContext) -> str:
        win = ctx.target_window or {}
        proc = str(win.get("process", "")).lower()
        title = str(win.get("title", ""))
        if proc in self._forbidden_proc:
            return f"process {proc!r} is forbidden"
        if any(p.search(title) for p in self._forbidden_title):
            return f"window title matches forbidden pattern"
        if self._allowed_proc or self._allowed_title:
            return "target window is not in the allowlist"
        tripped = evaluate_heuristics(tool=ctx.tool, params=ctx.params, config=self.config)
        if tripped:
            return f"heuristic tripped: {','.join(tripped)}"
        return "ok"
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_safety_policy.py -v`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/safety/policy.py tests/unit/test_safety_policy.py
git commit -m "feat(safety): policy guard (allowlist + forbidden + heuristics)"
```

---

## Task 3.4: Abort hotkey background thread

**Files:**
- Create: `src/windows_use/safety/hotkey.py`
- Create: `tests/unit/test_safety_hotkey.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_safety_hotkey.py`:
```python
from windows_use.safety.hotkey import AbortFlag


def test_initial_flag_is_clear() -> None:
    flag = AbortFlag()
    assert flag.is_set() is False
    assert flag.reason() is None


def test_set_then_check() -> None:
    flag = AbortFlag()
    flag.set("corner_failsafe")
    assert flag.is_set() is True
    assert flag.reason() == "corner_failsafe"


def test_acknowledge_clears_flag() -> None:
    flag = AbortFlag()
    flag.set("hotkey")
    flag.acknowledge()
    assert flag.is_set() is False
    assert flag.reason() is None
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_safety_hotkey.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/safety/hotkey.py`:
```python
"""Abort hotkey watcher (spec §6.1).

The watcher thread is started by the server; the AbortFlag is the
process-wide singleton tools check before doing anything destructive.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Literal

Reason = Literal["corner_failsafe", "hotkey"]


class AbortFlag:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reason: Reason | None = None

    def is_set(self) -> bool:
        with self._lock:
            return self._reason is not None

    def reason(self) -> Reason | None:
        with self._lock:
            return self._reason

    def set(self, reason: Reason) -> None:
        with self._lock:
            self._reason = reason

    def acknowledge(self) -> None:
        with self._lock:
            self._reason = None


class HotkeyWatcher:
    """Polls cursor position + Ctrl+Alt+Esc state; trips AbortFlag on either."""

    CORNER_THRESHOLD_PX = 5
    CORNER_HOLD_MS = 200
    POLL_INTERVAL_MS = 50

    def __init__(self, *, flag: AbortFlag) -> None:
        self.flag = flag
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if sys.platform != "win32":
            return  # silently no-op on non-Windows test machines
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="hotkey-watcher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
            self._thread = None

    def _run(self) -> None:
        from windows_use.executor.input import get_cursor_pos
        import ctypes
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        VK_CTRL, VK_ALT, VK_ESC = 0x11, 0x12, 0x1B
        corner_since: float | None = None
        while not self._stop.is_set():
            x, y = get_cursor_pos()
            now = time.monotonic()
            if x < self.CORNER_THRESHOLD_PX and y < self.CORNER_THRESHOLD_PX:
                if corner_since is None:
                    corner_since = now
                elif (now - corner_since) * 1000 >= self.CORNER_HOLD_MS:
                    self.flag.set("corner_failsafe")
                    corner_since = None
            else:
                corner_since = None

            def _pressed(vk: int) -> bool:
                return bool(user32.GetAsyncKeyState(vk) & 0x8000)

            if _pressed(VK_CTRL) and _pressed(VK_ALT) and _pressed(VK_ESC):
                self.flag.set("hotkey")

            time.sleep(self.POLL_INTERVAL_MS / 1000)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_safety_hotkey.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/safety/hotkey.py tests/unit/test_safety_hotkey.py
git commit -m "feat(safety): abort hotkey thread + AbortFlag singleton"
```

---

End of Phase 3. The safety layer is independently usable: any tool dispatcher can ask the guard for a `Decision`, mint or verify approval tokens, append audit entries, and check the abort flag before executing.
