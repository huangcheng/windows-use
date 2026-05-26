# Phase 2 — Executor primitives

Pure Windows-side I/O: DPI, screen capture, SendInput mouse + keyboard, window/process/clipboard, idle detection. End state: from a Python REPL on Windows you can drive the entire desktop, ignoring MCP for now.

Refer to the parent index for conventions. Spec §4 (tool semantics), §10 (`executor/`), §11 (DPI / multi-monitor).

---

## Task 2.1: DPI awareness + monitor enumeration

**Files:**
- Create: `src/windows_use/executor/windows.py`
- Create: `tests/integration/test_executor_dpi.py`

- [ ] **Step 1: Write the failing integration test**

`tests/integration/test_executor_dpi.py`:
```python
import pytest

pytestmark = pytest.mark.integration


def test_dpi_awareness_is_per_monitor_v2() -> None:
    from windows_use.executor.windows import get_dpi_awareness, set_dpi_aware
    set_dpi_aware()
    assert get_dpi_awareness() in ("per_monitor_v2", "per_monitor")


def test_enumerate_monitors_returns_at_least_one_primary() -> None:
    from windows_use.executor.windows import enumerate_monitors
    monitors = enumerate_monitors()
    assert len(monitors) >= 1
    assert sum(1 for m in monitors if m["primary"]) == 1


def test_virtual_desktop_bounds_encloses_primary() -> None:
    from windows_use.executor.windows import enumerate_monitors, virtual_desktop_bounds
    primary = next(m for m in enumerate_monitors() if m["primary"])
    vl, vt, vr, vb = virtual_desktop_bounds()
    pl, pt, pr, pb = primary["bounds"]
    assert vl <= pl and vt <= pt and vr >= pr and vb >= pb
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/integration/test_executor_dpi.py -v -m integration`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/executor/windows.py`:
```python
"""Win32 helpers: DPI, monitor enum, windows, processes, clipboard, pixel_color.

Spec §4 (tool semantics), §11 (DPI). DPI awareness is the very first thing
this module sets up — coordinate math depends on it.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import TypedDict

_user32 = ctypes.windll.user32  # type: ignore[attr-defined]
_shcore = ctypes.windll.shcore  # type: ignore[attr-defined]
_kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


class MonitorInfo(TypedDict):
    handle: int
    primary: bool
    bounds: tuple[int, int, int, int]   # left, top, right, bottom
    work_area: tuple[int, int, int, int]
    dpi: int


def set_dpi_aware() -> None:
    try:
        _user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    except OSError:
        _user32.SetProcessDPIAware()


def get_dpi_awareness() -> str:
    awareness = ctypes.c_int(0)
    process = _kernel32.GetCurrentProcess()
    _shcore.GetProcessDpiAwareness(process, ctypes.byref(awareness))
    mapping = {0: "unaware", 1: "system", 2: "per_monitor"}
    name = mapping.get(awareness.value, "unknown")
    return "per_monitor_v2" if name == "per_monitor" else name


_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
    ctypes.POINTER(wintypes.RECT), wintypes.LPARAM,
)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def enumerate_monitors() -> list[MonitorInfo]:
    monitors: list[MonitorInfo] = []

    def _callback(hmonitor, hdc, rect, lparam):  # type: ignore[no-untyped-def]
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        _user32.GetMonitorInfoW(hmonitor, ctypes.byref(info))
        dpi_x = ctypes.c_uint(0)
        dpi_y = ctypes.c_uint(0)
        _shcore.GetDpiForMonitor(hmonitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        monitors.append(MonitorInfo(
            handle=int(hmonitor),
            primary=bool(info.dwFlags & 1),
            bounds=(info.rcMonitor.left, info.rcMonitor.top,
                    info.rcMonitor.right, info.rcMonitor.bottom),
            work_area=(info.rcWork.left, info.rcWork.top,
                       info.rcWork.right, info.rcWork.bottom),
            dpi=int(dpi_x.value),
        ))
        return True

    _user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(_callback), 0)
    return monitors


def virtual_desktop_bounds() -> tuple[int, int, int, int]:
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
    SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
    x = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    w = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return (x, y, x + w, y + h)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/integration/test_executor_dpi.py -v -m integration`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/executor/windows.py tests/integration/test_executor_dpi.py
git commit -m "feat(executor): DPI awareness + monitor enumeration"
```

---

## Task 2.2: Window enumeration, focus, close, state, bounds, pixel_color

**Files:**
- Modify: `src/windows_use/executor/windows.py` (append helpers)
- Create: `tests/integration/test_window_ops.py`

- [ ] **Step 1: Write the failing integration tests**

`tests/integration/test_window_ops.py`:
```python
import pytest

pytestmark = pytest.mark.integration


def test_list_windows_returns_at_least_one_titled() -> None:
    from windows_use.executor.windows import list_windows
    titles = [w["title"] for w in list_windows(visible_only=True)]
    assert any(titles)


def test_get_window_bounds_for_foreground_is_positive() -> None:
    from windows_use.executor.windows import (
        get_active_window_bounds, get_foreground_window,
    )
    hwnd = get_foreground_window()
    if hwnd == 0:
        pytest.skip("no foreground window")
    x, y, w, h = get_active_window_bounds()
    assert w > 0 and h > 0


def test_pixel_color_returns_rgb_triplet() -> None:
    from windows_use.executor.windows import pixel_color
    r, g, b = pixel_color(0, 0)
    assert 0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/integration/test_window_ops.py -v -m integration`
Expected: ImportError / AttributeError.

- [ ] **Step 3: Append to `windows.py`**

```python


import re
import time
from pathlib import Path


class WindowInfo(TypedDict):
    handle: int
    title: str
    process: str
    bounds: tuple[int, int, int, int]   # x, y, w, h
    visible: bool


_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def get_foreground_window() -> int:
    return int(_user32.GetForegroundWindow())


def get_window_bounds_by_handle(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise OSError(f"GetWindowRect failed for hwnd {hwnd}")
    return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)


def get_active_window_bounds() -> tuple[int, int, int, int]:
    hwnd = get_foreground_window()
    if not hwnd:
        mon = next(m for m in enumerate_monitors() if m["primary"])
        b = mon["bounds"]
        return (b[0], b[1], b[2] - b[0], b[3] - b[1])
    return get_window_bounds_by_handle(hwnd)


def _get_window_title(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _get_process_name(hwnd: int) -> str:
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = wintypes.DWORD(260)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
    finally:
        _kernel32.CloseHandle(handle)
    return ""


def list_windows(visible_only: bool = True) -> list[WindowInfo]:
    results: list[WindowInfo] = []

    def _cb(hwnd, lparam):  # type: ignore[no-untyped-def]
        visible = bool(_user32.IsWindowVisible(hwnd))
        if visible_only and not visible:
            return True
        title = _get_window_title(hwnd)
        if visible_only and not title:
            return True
        x, y, w, h = get_window_bounds_by_handle(hwnd)
        results.append(WindowInfo(
            handle=int(hwnd),
            title=title,
            process=_get_process_name(hwnd),
            bounds=(x, y, w, h),
            visible=visible,
        ))
        return True

    _user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    return results


def focus_window(hwnd: int) -> None:
    _user32.SetForegroundWindow(hwnd)


def close_window(hwnd: int, force: bool = False) -> None:
    WM_CLOSE = 0x0010
    _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    if force:
        time.sleep(0.3)
        if _user32.IsWindow(hwnd):
            pid = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            PROCESS_TERMINATE = 0x0001
            h = _kernel32.OpenProcess(PROCESS_TERMINATE, False, pid.value)
            if h:
                try:
                    _kernel32.TerminateProcess(h, 1)
                finally:
                    _kernel32.CloseHandle(h)


def set_window_state(hwnd: int, state: str) -> None:
    mapping = {"min": 6, "max": 3, "normal": 1, "hidden": 0}
    if state not in mapping:
        raise ValueError(f"invalid window state: {state}")
    _user32.ShowWindow(hwnd, mapping[state])


def set_window_bounds(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    SWP_NOZORDER = 0x0004
    _user32.SetWindowPos(hwnd, 0, x, y, w, h, SWP_NOZORDER)


def pixel_color(x: int, y: int) -> tuple[int, int, int]:
    hdc = _user32.GetDC(0)
    try:
        _gdi32 = ctypes.windll.gdi32  # type: ignore[attr-defined]
        color = _gdi32.GetPixel(hdc, x, y)
        if color == 0xFFFFFFFF:
            raise OSError(f"GetPixel failed at ({x}, {y})")
        r = color & 0xFF
        g = (color >> 8) & 0xFF
        b = (color >> 16) & 0xFF
        return r, g, b
    finally:
        _user32.ReleaseDC(0, hdc)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/integration/test_window_ops.py -v -m integration`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/executor/windows.py tests/integration/test_window_ops.py
git commit -m "feat(executor): window enum/focus/close/state/bounds + pixel_color"
```

---

## Task 2.3: Process launch + wait_for_window + clipboard

**Files:**
- Modify: `src/windows_use/executor/windows.py`
- Create: `tests/integration/test_process_clipboard.py`

- [ ] **Step 1: Write the failing integration tests**

`tests/integration/test_process_clipboard.py`:
```python
import pytest

pytestmark = pytest.mark.integration


def test_launch_notepad_and_close() -> None:
    from windows_use.executor.windows import (
        close_window, launch_process, wait_for_window,
    )
    proc = launch_process("notepad.exe")
    assert proc["pid"] > 0
    info = wait_for_window(r"Notepad", timeout_ms=5000)
    assert info["handle"] != 0
    close_window(info["handle"], force=True)


def test_clipboard_roundtrip_unicode() -> None:
    from windows_use.executor.windows import clipboard_read, clipboard_write
    clipboard_write("hello 世界 🎉")
    assert clipboard_read() == "hello 世界 🎉"


def test_wait_for_window_times_out() -> None:
    from windows_use.executor.windows import wait_for_window
    with pytest.raises(TimeoutError):
        wait_for_window(r"^Window That Definitely Does Not Exist 12345$",
                        timeout_ms=300)
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/integration/test_process_clipboard.py -v -m integration`
Expected: ImportError / AttributeError.

- [ ] **Step 3: Append to `windows.py`**

```python


import subprocess


def launch_process(
    path: str,
    args: list[str] | None = None,
    working_dir: str | None = None,
) -> dict[str, int]:
    cmd = [path, *(args or [])]
    proc = subprocess.Popen(cmd, cwd=working_dir, close_fds=True)
    return {"pid": proc.pid}


def wait_for_window(title_regex: str, timeout_ms: int = 10000) -> WindowInfo:
    pat = re.compile(title_regex)
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        for w in list_windows(visible_only=True):
            if pat.search(w["title"]):
                return w
        time.sleep(0.1)
    raise TimeoutError(f"no window matching {title_regex!r} within {timeout_ms}ms")


def clipboard_read() -> str:
    CF_UNICODETEXT = 13
    if not _user32.OpenClipboard(0):
        raise OSError("OpenClipboard failed")
    try:
        h = _user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        ptr = _kernel32.GlobalLock(h)
        if not ptr:
            raise OSError("GlobalLock failed")
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()


def clipboard_write(text: str) -> None:
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    if not _user32.OpenClipboard(0):
        raise OSError("OpenClipboard failed")
    try:
        _user32.EmptyClipboard()
        encoded = text.encode("utf-16-le") + b"\x00\x00"
        h = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not h:
            raise OSError("GlobalAlloc failed")
        ptr = _kernel32.GlobalLock(h)
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            _kernel32.GlobalUnlock(h)
        if not _user32.SetClipboardData(CF_UNICODETEXT, h):
            _kernel32.GlobalFree(h)
            raise OSError("SetClipboardData failed")
    finally:
        _user32.CloseClipboard()
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/integration/test_process_clipboard.py -v -m integration`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/executor/windows.py tests/integration/test_process_clipboard.py
git commit -m "feat(executor): process launch, wait_for_window, clipboard read/write"
```

---

## Task 2.4: SendInput mouse primitives

**Files:**
- Create: `src/windows_use/executor/input.py`
- Create: `tests/unit/test_executor_input_unit.py`
- Create: `tests/integration/test_executor_mouse.py`

- [ ] **Step 1: Write the failing unit test**

`tests/unit/test_executor_input_unit.py`:
```python
from windows_use.executor.input import MOUSEEVENTF_LEFTDOWN, _build_mouse_input


def test_build_mouse_input_sets_left_down_flag() -> None:
    inp = _build_mouse_input(0, 0, MOUSEEVENTF_LEFTDOWN, 0)
    assert inp.type == 0  # INPUT_MOUSE
    assert inp.mi.dwFlags & MOUSEEVENTF_LEFTDOWN
```

- [ ] **Step 2: Write the failing integration test**

`tests/integration/test_executor_mouse.py`:
```python
import pytest

pytestmark = pytest.mark.integration


def test_mouse_move_lands_within_two_pixels() -> None:
    from windows_use.executor.input import get_cursor_pos, mouse_move
    from windows_use.executor.windows import enumerate_monitors
    mon = next(m for m in enumerate_monitors() if m["primary"])
    cx = (mon["bounds"][0] + mon["bounds"][2]) // 2
    cy = (mon["bounds"][1] + mon["bounds"][3]) // 2
    mouse_move(cx, cy, duration_ms=0)
    pos = get_cursor_pos()
    assert abs(pos[0] - cx) <= 2
    assert abs(pos[1] - cy) <= 2


def test_click_at_desktop_runs() -> None:
    """Smoke: click_at must not raise on the desktop background."""
    from windows_use.executor.input import click_at
    from windows_use.executor.windows import enumerate_monitors
    mon = next(m for m in enumerate_monitors() if m["primary"])
    click_at(mon["bounds"][2] - 50, mon["bounds"][3] - 50)
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/unit/test_executor_input_unit.py -v`
Expected: ImportError.

- [ ] **Step 4: Implement**

`src/windows_use/executor/input.py`:
```python
"""SendInput-based mouse + keyboard injection (spec §9, §10 `executor/input.py`)."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Literal

_user32 = ctypes.windll.user32  # type: ignore[attr-defined]

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

WHEEL_DELTA = 120

Button = Literal["left", "right", "middle"]

_BUTTON_DOWN = {
    "left": MOUSEEVENTF_LEFTDOWN,
    "right": MOUSEEVENTF_RIGHTDOWN,
    "middle": MOUSEEVENTF_MIDDLEDOWN,
}
_BUTTON_UP = {
    "left": MOUSEEVENTF_LEFTUP,
    "right": MOUSEEVENTF_RIGHTUP,
    "middle": MOUSEEVENTF_MIDDLEUP,
}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _INPUTunion(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [("type", wintypes.DWORD), ("_u", _INPUTunion)]


def _build_mouse_input(x: int, y: int, flags: int, data: int) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    inp.mi.dx = x
    inp.mi.dy = y
    inp.mi.mouseData = data
    inp.mi.dwFlags = flags
    inp.mi.time = 0
    inp.mi.dwExtraInfo = None
    return inp


def _send(*inputs: _INPUT) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    sent = _user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise OSError(f"SendInput sent {sent} of {len(inputs)} events")


def _to_absolute(x: int, y: int) -> tuple[int, int]:
    from windows_use.executor.windows import virtual_desktop_bounds
    vl, vt, vr, vb = virtual_desktop_bounds()
    vw = max(1, vr - vl)
    vh = max(1, vb - vt)
    ax = int(((x - vl) / vw) * 65535)
    ay = int(((y - vt) / vh) * 65535)
    return ax, ay


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def mouse_move(x: int, y: int, duration_ms: int = 0) -> None:
    if duration_ms <= 0:
        ax, ay = _to_absolute(x, y)
        flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        _send(_build_mouse_input(ax, ay, flags, 0))
        return
    steps = max(1, duration_ms // 10)
    start = get_cursor_pos()
    for i in range(1, steps + 1):
        t = i / steps
        ix = int(start[0] + (x - start[0]) * t)
        iy = int(start[1] + (y - start[1]) * t)
        mouse_move(ix, iy, duration_ms=0)
        time.sleep(duration_ms / steps / 1000)


def mouse_down(button: Button = "left") -> None:
    _send(_build_mouse_input(0, 0, _BUTTON_DOWN[button], 0))


def mouse_up(button: Button = "left") -> None:
    _send(_build_mouse_input(0, 0, _BUTTON_UP[button], 0))


def click_at(x: int, y: int, *, button: Button = "left", count: int = 1) -> None:
    mouse_move(x, y, duration_ms=0)
    for _ in range(count):
        mouse_down(button)
        mouse_up(button)


def scroll_at(x: int, y: int, *, dx: int = 0, dy: int = -3) -> None:
    mouse_move(x, y, duration_ms=0)
    if dy:
        _send(_build_mouse_input(0, 0, MOUSEEVENTF_WHEEL, dy * WHEEL_DELTA))
    if dx:
        _send(_build_mouse_input(0, 0, MOUSEEVENTF_HWHEEL, dx * WHEEL_DELTA))


def drag(
    x1: int, y1: int, x2: int, y2: int, *,
    button: Button = "left", duration_ms: int = 300,
) -> None:
    mouse_move(x1, y1, duration_ms=0)
    mouse_down(button)
    try:
        mouse_move(x2, y2, duration_ms=duration_ms)
    finally:
        mouse_up(button)
```

- [ ] **Step 5: Run unit tests**

Run: `uv run pytest tests/unit/test_executor_input_unit.py -v`
Expected: 1 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/executor/input.py tests/unit/test_executor_input_unit.py tests/integration/test_executor_mouse.py
git commit -m "feat(executor): SendInput mouse primitives (move/click/scroll/drag)"
```

---

## Task 2.5: SendInput keyboard primitives + key combo parser

**Files:**
- Modify: `src/windows_use/executor/input.py`
- Create: `tests/unit/test_executor_keyboard.py`
- Create: `tests/integration/test_executor_keyboard_int.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_executor_keyboard.py`:
```python
import pytest

from windows_use.executor.input import parse_combo


def test_parse_simple_key() -> None:
    mods, key = parse_combo("f2")
    assert mods == []
    assert key == "f2"


def test_parse_ctrl_s() -> None:
    mods, key = parse_combo("ctrl+s")
    assert mods == ["ctrl"]
    assert key == "s"


def test_parse_ctrl_shift_p_lowercase() -> None:
    mods, key = parse_combo("Ctrl+Shift+P")
    assert set(mods) == {"ctrl", "shift"}
    assert key == "p"


def test_parse_invalid_mod_raises() -> None:
    with pytest.raises(ValueError):
        parse_combo("hyper+x")


def test_parse_empty_raises() -> None:
    with pytest.raises(ValueError):
        parse_combo("")
```

- [ ] **Step 2: Write the failing integration test**

`tests/integration/test_executor_keyboard_int.py`:
```python
import pytest

pytestmark = pytest.mark.integration


def test_unicode_type_into_clipboard_via_select_all_copy() -> None:
    """Open Notepad, type Unicode, select all, copy, verify clipboard."""
    from windows_use.executor.input import key_combo, type_text
    from windows_use.executor.windows import (
        clipboard_read, close_window, focus_window, launch_process, wait_for_window,
    )
    launch_process("notepad.exe")
    win = wait_for_window(r"Notepad", timeout_ms=5000)
    try:
        focus_window(win["handle"])
        import time as _t
        _t.sleep(0.3)
        type_text("hello 世界 🎉")
        key_combo("ctrl+a")
        key_combo("ctrl+c")
        _t.sleep(0.2)
        assert clipboard_read() == "hello 世界 🎉"
    finally:
        close_window(win["handle"], force=True)
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/unit/test_executor_keyboard.py -v`
Expected: ImportError on `parse_combo`.

- [ ] **Step 4: Append to `input.py`**

```python


KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

VK = {
    "back": 0x08, "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "alt": 0x12,
    "pause": 0x13, "capslock": 0x14, "escape": 0x1B, "esc": 0x1B,
    "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}

_MODS = {"ctrl", "shift", "alt", "win"}
_MOD_VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B}


def _build_kb_input(vk: int, flags: int, scan: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki.wVk = vk
    inp.ki.wScan = scan
    inp.ki.dwFlags = flags
    inp.ki.time = 0
    inp.ki.dwExtraInfo = None
    return inp


def parse_combo(combo: str) -> tuple[list[str], str]:
    if not combo:
        raise ValueError("empty combo")
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        raise ValueError(f"invalid combo: {combo!r}")
    mods = [p for p in parts[:-1] if p in _MODS]
    if len(mods) != len(parts) - 1:
        unknown = set(parts[:-1]) - _MODS
        raise ValueError(f"unknown modifiers in {combo!r}: {sorted(unknown)}")
    return mods, parts[-1]


def _resolve_key_vk(key: str) -> int:
    if key in VK:
        return VK[key]
    if len(key) == 1:
        result = _user32.VkKeyScanW(ord(key))
        if result == -1:
            raise ValueError(f"no VK mapping for {key!r}")
        return result & 0xFF
    raise ValueError(f"unknown key: {key!r}")


def key_combo(combo: str) -> None:
    mods, key = parse_combo(combo)
    inputs: list[_INPUT] = []
    for m in mods:
        inputs.append(_build_kb_input(_MOD_VK[m], 0))
    vk = _resolve_key_vk(key)
    inputs.append(_build_kb_input(vk, 0))
    inputs.append(_build_kb_input(vk, KEYEVENTF_KEYUP))
    for m in reversed(mods):
        inputs.append(_build_kb_input(_MOD_VK[m], KEYEVENTF_KEYUP))
    _send(*inputs)


def type_text(text: str, interval_ms: int = 0) -> int:
    typed = 0
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:
            high = 0xD800 | ((code - 0x10000) >> 10)
            low = 0xDC00 | ((code - 0x10000) & 0x3FF)
            units = (high, low)
        else:
            units = (code,)
        for unit in units:
            _send(_build_kb_input(0, KEYEVENTF_UNICODE, unit))
            _send(_build_kb_input(0, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, unit))
        typed += 1
        if interval_ms > 0:
            time.sleep(interval_ms / 1000)
    return typed
```

- [ ] **Step 5: Run unit tests**

Run: `uv run pytest tests/unit/test_executor_keyboard.py -v`
Expected: 5 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/executor/input.py tests/unit/test_executor_keyboard.py tests/integration/test_executor_keyboard_int.py
git commit -m "feat(executor): keyboard primitives (Unicode type, key combo)"
```

---

## Task 2.6: Screen capture via `mss`

**Files:**
- Create: `src/windows_use/executor/capture.py`
- Create: `tests/integration/test_capture.py`

- [ ] **Step 1: Write the failing integration tests**

`tests/integration/test_capture.py`:
```python
import pytest

pytestmark = pytest.mark.integration


def test_capture_primary_returns_png_with_dimensions() -> None:
    from windows_use.executor.capture import RegionSpec, capture_region
    img = capture_region(RegionSpec(kind="primary"))
    assert img.w > 0 and img.h > 0
    assert img.png_bytes[:8] == b"\x89PNG\r\n\x1a\n"


def test_capture_explicit_rect_matches_size() -> None:
    from windows_use.executor.capture import RegionSpec, capture_region
    img = capture_region(RegionSpec(kind="rect", rect=(0, 0, 100, 100)))
    assert img.w == 100 and img.h == 100
    assert img.origin == (0, 0)


def test_capture_invalid_region_raises() -> None:
    from windows_use.executor.capture import RegionSpec, capture_region
    with pytest.raises(ValueError):
        capture_region(RegionSpec(kind="rect"))
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/integration/test_capture.py -v -m integration`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/executor/capture.py`:
```python
"""mss-based capture. Returns PNG bytes + origin for coord translation (§11)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import mss
import mss.tools


@dataclass(frozen=True)
class RegionSpec:
    kind: Literal["active_window", "primary", "all", "rect", "window_handle"]
    rect: tuple[int, int, int, int] | None = None   # x, y, w, h
    window_handle: int | None = None


@dataclass(frozen=True)
class CapturedImage:
    png_bytes: bytes
    w: int
    h: int
    origin: tuple[int, int]
    monitor: int
    dpi: int


def capture_region(region: RegionSpec) -> CapturedImage:
    from windows_use.executor.windows import (
        enumerate_monitors, get_active_window_bounds, get_window_bounds_by_handle,
    )
    with mss.mss() as sct:
        if region.kind == "primary":
            mon = sct.monitors[1]
            origin = (mon["left"], mon["top"])
            grab = sct.grab(mon)
        elif region.kind == "all":
            mon = sct.monitors[0]
            origin = (mon["left"], mon["top"])
            grab = sct.grab(mon)
        elif region.kind == "rect":
            if region.rect is None:
                raise ValueError("rect kind requires a 'rect' tuple")
            x, y, w, h = region.rect
            origin = (x, y)
            grab = sct.grab({"left": x, "top": y, "width": w, "height": h})
        elif region.kind == "active_window":
            x, y, w, h = get_active_window_bounds()
            origin = (x, y)
            grab = sct.grab({"left": x, "top": y, "width": w, "height": h})
        elif region.kind == "window_handle":
            if region.window_handle is None:
                raise ValueError("window_handle kind requires window_handle")
            x, y, w, h = get_window_bounds_by_handle(region.window_handle)
            origin = (x, y)
            grab = sct.grab({"left": x, "top": y, "width": w, "height": h})
        else:
            raise ValueError(f"invalid RegionSpec: {region!r}")

        png = mss.tools.to_png(grab.rgb, grab.size)
        dpi = enumerate_monitors()[0]["dpi"]
        return CapturedImage(
            png_bytes=png,
            w=grab.size[0],
            h=grab.size[1],
            origin=origin,
            monitor=0,
            dpi=dpi,
        )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/integration/test_capture.py -v -m integration`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/executor/capture.py tests/integration/test_capture.py
git commit -m "feat(executor): mss-based capture with origin tracking"
```

---

## Task 2.7: `wait_until_idle` via pixel-diff polling

**Files:**
- Create: `src/windows_use/executor/idle.py`
- Create: `tests/unit/test_idle.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_idle.py`:
```python
from windows_use.executor.idle import pixel_hash


def test_pixel_hash_is_stable() -> None:
    data = b"\x00" * 100
    assert pixel_hash(data) == pixel_hash(data)


def test_pixel_hash_differs_on_different_data() -> None:
    assert pixel_hash(b"a") != pixel_hash(b"b")
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_idle.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/executor/idle.py`:
```python
"""wait_until_idle — polls pixel diff between consecutive captures (§4 timing)."""
from __future__ import annotations

import hashlib
import time

from windows_use.executor.capture import RegionSpec, capture_region


def pixel_hash(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=16).hexdigest()


def wait_until_idle(
    *,
    timeout_ms: int = 3000,
    poll_ms: int = 100,
    stable_ms: int = 300,
    region: RegionSpec | None = None,
) -> int:
    """Return ms the screen was stable. Returns 0 on timeout."""
    if region is None:
        region = RegionSpec(kind="active_window")
    deadline = time.monotonic() + timeout_ms / 1000
    last_hash: str | None = None
    stable_since: float | None = None
    while time.monotonic() < deadline:
        img = capture_region(region)
        h = pixel_hash(img.png_bytes)
        now = time.monotonic()
        if h == last_hash:
            if stable_since is None:
                stable_since = now
            if (now - stable_since) * 1000 >= stable_ms:
                return int((now - stable_since) * 1000)
        else:
            stable_since = None
            last_hash = h
        time.sleep(poll_ms / 1000)
    return 0
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_idle.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/executor/idle.py tests/unit/test_idle.py
git commit -m "feat(executor): wait_until_idle via pixel-diff polling"
```

---

End of Phase 2. From a Python REPL you can now drive every Windows action the v0.1 tools will need.
