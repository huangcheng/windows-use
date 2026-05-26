# Phase 1 — Configuration

Builds the config layer: pydantic schema, TOML + env + CLI merge, first-run default writer. End state: `load_config(...)` returns a fully-validated `Config` object that downstream phases consume.

Refer to the parent index for conventions (TDD loop, commit style, test markers). Spec §8.

---

## Task 1.1: Pydantic config schema

**Files:**
- Create: `src/windows_use/config/schema.py`
- Create: `tests/unit/test_config_schema.py`

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_config_schema.py`:
```python
import pytest
from pydantic import ValidationError

from windows_use.config.schema import Config, ProviderConfig


def test_default_config_is_valid() -> None:
    cfg = Config()
    assert cfg.server.port == 47823
    assert cfg.server.idle_shutdown_minutes == 30
    assert cfg.audit.retention_days == 30
    assert "lsass.exe" in cfg.policy.forbidden_processes


def test_provider_requires_name_url_key() -> None:
    with pytest.raises(ValidationError):
        ProviderConfig(name="x")  # type: ignore[call-arg]


def test_fallback_entry_must_match_known_provider() -> None:
    with pytest.raises(ValidationError) as exc:
        Config(
            providers=[
                ProviderConfig(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="k",
                    models=["gpt-4o"],
                )
            ],
            fallback=["openai/gpt-4o", "ghost/wat"],
        )
    assert "ghost/wat" in str(exc.value)


def test_log_level_validated() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"server": {"log_level": "trace"}})
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_config_schema.py -v`
Expected: ImportError on `Config`.

- [ ] **Step 3: Implement**

`src/windows_use/config/schema.py`:
```python
"""Pydantic models for the config tree (spec §8.2)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

LogLevel = Literal["debug", "info", "warn", "error"]
ScreenshotFormat = Literal["png", "webp"]


class ServerConfig(BaseModel):
    port: int = 47823
    idle_shutdown_minutes: int = 30
    log_level: LogLevel = "info"


class ProviderConfig(BaseModel):
    name: str
    base_url: str
    api_key: str
    models: list[str] = Field(default_factory=list)


class PolicyConfig(BaseModel):
    allowed_processes: list[str] = Field(default_factory=list)
    allowed_window_titles_regex: list[str] = Field(default_factory=list)
    forbidden_processes: list[str] = Field(
        default_factory=lambda: ["lsass.exe", "winlogon.exe"]
    )
    forbidden_window_titles_regex: list[str] = Field(
        default_factory=lambda: ["UAC", "Windows Security"]
    )
    warn_on_multiline_type: bool = True
    warn_on_long_drag: bool = True
    warn_on_high_speed_clicks: bool = True
    warn_on_unrecognized_window: bool = True


class AuditConfig(BaseModel):
    dir: str = "~/.windows-use/audit"
    retention_days: int = 30
    screenshot_format: ScreenshotFormat = "png"


class Config(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    providers: list[ProviderConfig] = Field(default_factory=list)
    fallback: list[str] = Field(default_factory=list)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)

    @model_validator(mode="after")
    def _fallback_entries_must_resolve(self) -> "Config":
        known = {f"{p.name}/{m}" for p in self.providers for m in p.models}
        unknown = [f for f in self.fallback if f not in known]
        if unknown:
            raise ValueError(
                f"fallback entries do not match any provider/model pair: {unknown}"
            )
        return self
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_config_schema.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/config/ tests/unit/test_config_schema.py
git commit -m "feat(config): pydantic schema with fallback cross-validation"
```

---

## Task 1.2: Config loader (TOML + env + CLI merge)

**Files:**
- Create: `src/windows_use/config/loader.py`
- Create: `tests/unit/test_config_loader.py`

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_config_loader.py`:
```python
from pathlib import Path

import pytest

from windows_use.config.loader import expand_env, load_config


def test_expand_env_substitutes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_KEY", "secret")
    assert expand_env("${MY_KEY}") == "secret"
    assert expand_env("prefix-${MY_KEY}-suffix") == "prefix-secret-suffix"


def test_expand_env_unknown_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UNSET_VAR", raising=False)
    with pytest.raises(KeyError):
        expand_env("${UNSET_VAR}")


def test_load_env_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WINDOWS_USE_PORT", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-abc")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-4o,gpt-4o-mini")
    cfg = load_config(config_path=None, cli_overrides={})
    assert len(cfg.providers) == 1
    assert cfg.providers[0].name == "openai"
    assert cfg.providers[0].api_key == "sk-abc"
    assert cfg.providers[0].models == ["gpt-4o", "gpt-4o-mini"]
    assert cfg.fallback == ["openai/gpt-4o", "openai/gpt-4o-mini"]


def test_load_toml_with_env_expansion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    cfg_file = tmp_path / "c.toml"
    cfg_file.write_text(
        """
[server]
port = 50000

[[providers]]
name = "openai"
base_url = "https://api.openai.com/v1"
api_key = "${OPENAI_API_KEY}"
models = ["gpt-4o"]

fallback = ["openai/gpt-4o"]
""",
        encoding="utf-8",
    )
    cfg = load_config(config_path=cfg_file, cli_overrides={})
    assert cfg.server.port == 50000
    assert cfg.providers[0].api_key == "sk-from-env"


def test_cli_overrides_win(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    cfg = load_config(config_path=None, cli_overrides={"server.port": 12345})
    assert cfg.server.port == 12345


def test_windows_use_port_env_applies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("WINDOWS_USE_PORT", "55555")
    cfg = load_config(config_path=None, cli_overrides={})
    assert cfg.server.port == 55555
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_config_loader.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/config/loader.py`:
```python
"""Config loading: defaults → TOML → env vars → CLI overrides. (Spec §8.)"""
from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from windows_use.config.schema import Config

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def expand_env(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in os.environ:
            raise KeyError(f"environment variable not set: {name}")
        return os.environ[name]
    return _ENV_PATTERN.sub(replace, value)


def _expand_in_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return expand_env(obj) if "${" in obj else obj
    if isinstance(obj, dict):
        return {k: _expand_in_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_expand_in_obj(v) for v in obj]
    return obj


def _config_from_env() -> dict[str, Any]:
    """Build a partial config dict from OPENAI_* env vars (spec §8.3)."""
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return {}
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    models = [m.strip() for m in os.environ.get("OPENAI_MODEL", "gpt-4o").split(",") if m.strip()]
    return {
        "providers": [
            {"name": "openai", "base_url": base_url, "api_key": api_key, "models": models}
        ],
        "fallback": [f"openai/{m}" for m in models],
    }


def _apply_cli(data: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Apply dotted-key overrides like {'server.port': 1234}."""
    for dotted, value in overrides.items():
        parts = dotted.split(".")
        target = data
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = value
    return data


def load_config(
    *,
    config_path: Path | None,
    cli_overrides: dict[str, Any],
) -> Config:
    """Merge defaults → TOML file → env vars → CLI overrides."""
    data: dict[str, Any] = {}

    if config_path is not None:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
        data = _expand_in_obj(raw)

    if not data.get("providers"):
        env_cfg = _config_from_env()
        for key, value in env_cfg.items():
            data.setdefault(key, value)

    if "WINDOWS_USE_PORT" in os.environ:
        data.setdefault("server", {})["port"] = int(os.environ["WINDOWS_USE_PORT"])
    if "WINDOWS_USE_LOG_LEVEL" in os.environ:
        data.setdefault("server", {})["log_level"] = os.environ["WINDOWS_USE_LOG_LEVEL"]

    data = _apply_cli(data, cli_overrides)
    return Config.model_validate(data)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_config_loader.py -v`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/config/loader.py tests/unit/test_config_loader.py
git commit -m "feat(config): TOML + env + CLI merge with env-var expansion"
```

---

## Task 1.3: First-run default config writer + path helpers

**Files:**
- Create: `src/windows_use/config/paths.py`
- Modify: `src/windows_use/config/loader.py` (add `ensure_default_config`)
- Create: `tests/unit/test_config_firstrun.py`

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_config_firstrun.py`:
```python
from pathlib import Path

import tomllib

from windows_use.config.loader import ensure_default_config
from windows_use.config.paths import (
    audit_dir, config_path, local_app_data, lock_file_path, server_json_path,
    token_file_path,
)


def test_creates_default_when_missing(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    created = ensure_default_config(target)
    assert created is True
    assert target.exists()
    parsed = tomllib.loads(target.read_text(encoding="utf-8"))
    assert "server" in parsed
    assert "policy" in parsed


def test_no_overwrite_if_exists(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    target.write_text("custom = true", encoding="utf-8")
    created = ensure_default_config(target)
    assert created is False
    assert target.read_text(encoding="utf-8") == "custom = true"


def test_path_helpers_return_absolute_paths() -> None:
    for p in (config_path(), local_app_data(), lock_file_path(),
              server_json_path(), token_file_path(), audit_dir()):
        assert p.is_absolute()
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_config_firstrun.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement paths helper**

`src/windows_use/config/paths.py`:
```python
"""Filesystem paths used by windows-use. Single source of truth (spec §7, §8)."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def local_app_data() -> Path:
    """Returns %LOCALAPPDATA%\\windows-use on Windows, ~/.local/share/windows-use elsewhere."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "windows-use"
    return Path.home() / ".local" / "share" / "windows-use"


def user_home_config_dir() -> Path:
    """~/.windows-use — for config.toml and audit log."""
    return Path.home() / ".windows-use"


def config_path() -> Path:
    return user_home_config_dir() / "config.toml"


def token_file_path() -> Path:
    return local_app_data() / "auth.token"


def server_json_path() -> Path:
    return local_app_data() / "server.json"


def lock_file_path() -> Path:
    return local_app_data() / "server.lock"


def audit_dir() -> Path:
    return user_home_config_dir() / "audit"
```

- [ ] **Step 4: Append `ensure_default_config` to `loader.py`**

```python


DEFAULT_CONFIG_TOML = """\
# windows-use configuration (spec §8.2)
# Environment variables OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL also work.

[server]
port = 47823
idle_shutdown_minutes = 30
log_level = "info"

# [[providers]]
# name = "openai"
# base_url = "https://api.openai.com/v1"
# api_key = "${OPENAI_API_KEY}"
# models = ["gpt-4o", "gpt-4o-mini"]
#
# fallback = ["openai/gpt-4o", "openai/gpt-4o-mini"]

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
screenshot_format = "png"
"""


def ensure_default_config(path: Path) -> bool:
    """Create default config at `path` if missing. Returns True if created."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
    return True
```

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/unit/test_config_firstrun.py -v`
Expected: 3 passed.

- [ ] **Step 6: Commit**

```bash
git add src/windows_use/config/loader.py src/windows_use/config/paths.py tests/unit/test_config_firstrun.py
git commit -m "feat(config): first-run default writer + paths module"
```

---

End of Phase 1. At this point `from windows_use.config.loader import load_config` returns a validated `Config` from any combination of TOML + env + CLI. Path helpers expose the canonical filesystem locations used by every later phase.
