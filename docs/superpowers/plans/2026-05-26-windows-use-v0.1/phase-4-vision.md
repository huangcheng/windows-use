# Phase 4 — Vision provider + fallback executor

OpenAI-compatible vision provider, message types, JSON-schema-enforced responses, per-call fallback chain with 429 backoff. End state: `call_with_fallback(...)` runs an async chat completion against the configured model chain, returns `(ChatResponse, model_used, attempts)`, and surfaces typed errors so the locator can branch on them.

Refer to the parent index for conventions. Spec §8.4 (provider adapter), §8.5 (fallback executor).

---

## Task 4.1: Provider Protocol + message types + errors

**Files:**
- Create: `src/windows_use/vision/provider.py`
- Create: `tests/unit/test_vision_types.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_vision_types.py`:
```python
import pytest

from windows_use.vision.provider import (
    AllProvidersFailed, ChatResponse, MalformedResponse, Message, ModelSpec,
    SchemaMismatch, image_message,
)


def test_modelspec_repr() -> None:
    spec = ModelSpec(provider_name="openai", model="gpt-4o", base_url="x", api_key="y")
    assert spec.qualified == "openai/gpt-4o"


def test_image_message_builds_data_url() -> None:
    msg = image_message(text="find Save", image_png=b"\x89PNGfake")
    assert msg["role"] == "user"
    assert isinstance(msg["content"], list)
    text_part = msg["content"][0]
    image_part = msg["content"][1]
    assert text_part["type"] == "text"
    assert text_part["text"] == "find Save"
    assert image_part["type"] == "image_url"
    assert image_part["image_url"]["url"].startswith("data:image/png;base64,")


def test_chat_response_dataclass() -> None:
    resp = ChatResponse(content='{"x":1}', raw={"id": "x"}, usage={"total_tokens": 12})
    assert resp.content == '{"x":1}'
    assert resp.usage["total_tokens"] == 12


def test_errors_inherit_from_value_error() -> None:
    assert issubclass(MalformedResponse, ValueError)
    assert issubclass(SchemaMismatch, ValueError)


def test_all_providers_failed_holds_attempts() -> None:
    err = AllProvidersFailed(attempts=[{"model": "x", "error": "boom"}])
    assert "boom" in str(err)
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_vision_types.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/vision/provider.py`:
```python
"""Vision provider abstraction: types + Protocol + OpenAI-compatible impl.

Spec §8.4. The Protocol is intentionally narrow: chat(model, messages, schema, timeout).
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, Protocol


Message = dict[str, Any]


@dataclass(frozen=True)
class ModelSpec:
    provider_name: str
    model: str
    base_url: str
    api_key: str

    @property
    def qualified(self) -> str:
        return f"{self.provider_name}/{self.model}"


@dataclass
class ChatResponse:
    content: str
    raw: dict[str, Any]
    usage: dict[str, Any] = field(default_factory=dict)


class MalformedResponse(ValueError):
    """Response could not be parsed as JSON or lacked expected fields."""


class SchemaMismatch(ValueError):
    """JSON parsed but did not satisfy the expected schema."""


class Http429(Exception):
    """Rate-limited; eligible for one backoff retry per fallback executor."""


class Http5xx(Exception):
    """Provider 5xx; move to next model immediately."""


class AllProvidersFailed(Exception):
    def __init__(self, attempts: list[dict[str, Any]]) -> None:
        self.attempts = attempts
        super().__init__(f"all providers failed: {attempts}")


def image_message(*, text: str, image_png: bytes) -> Message:
    b64 = base64.b64encode(image_png).decode("ascii")
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ],
    }


class VisionProvider(Protocol):
    name: str
    base_url: str
    api_key: str

    async def chat(
        self,
        *,
        model: str,
        messages: list[Message],
        response_schema: dict[str, Any] | None,
        timeout_s: float,
    ) -> ChatResponse:
        ...
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_vision_types.py -v`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/vision/provider.py tests/unit/test_vision_types.py
git commit -m "feat(vision): provider Protocol + message types + error hierarchy"
```

---

## Task 4.2: `OpenAICompatibleProvider` implementation

**Files:**
- Modify: `src/windows_use/vision/provider.py` (append impl)
- Create: `tests/unit/test_openai_compat_provider.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_openai_compat_provider.py`:
```python
import json
from typing import Any

import httpx
import pytest

from windows_use.vision.provider import (
    Http429, Http5xx, MalformedResponse, OpenAICompatibleProvider,
)


def _ok_response(content: str = '{"hello":"world"}') -> dict[str, Any]:
    return {
        "id": "x",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


@pytest.mark.asyncio
async def test_chat_returns_content() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_response())
    transport = httpx.MockTransport(handler)
    provider = OpenAICompatibleProvider(
        name="openai", base_url="https://api.openai.com/v1",
        api_key="sk-test", transport=transport,
    )
    resp = await provider.chat(
        model="gpt-4o", messages=[{"role": "user", "content": "hi"}],
        response_schema=None, timeout_s=5,
    )
    assert resp.content == '{"hello":"world"}'
    assert resp.usage["total_tokens"] == 2


@pytest.mark.asyncio
async def test_chat_raises_on_429() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate"})
    transport = httpx.MockTransport(handler)
    provider = OpenAICompatibleProvider(
        name="openai", base_url="x", api_key="k", transport=transport,
    )
    with pytest.raises(Http429):
        await provider.chat(model="m", messages=[], response_schema=None, timeout_s=1)


@pytest.mark.asyncio
async def test_chat_raises_on_500() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})
    transport = httpx.MockTransport(handler)
    provider = OpenAICompatibleProvider(
        name="openai", base_url="x", api_key="k", transport=transport,
    )
    with pytest.raises(Http5xx):
        await provider.chat(model="m", messages=[], response_schema=None, timeout_s=1)


@pytest.mark.asyncio
async def test_chat_raises_malformed_on_unexpected_shape() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})
    transport = httpx.MockTransport(handler)
    provider = OpenAICompatibleProvider(
        name="openai", base_url="x", api_key="k", transport=transport,
    )
    with pytest.raises(MalformedResponse):
        await provider.chat(model="m", messages=[], response_schema=None, timeout_s=1)
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_openai_compat_provider.py -v`
Expected: ImportError.

- [ ] **Step 3: Append to `provider.py`**

```python


import httpx


class OpenAICompatibleProvider:
    """Single concrete provider for v1 — talks to anything that speaks the
    OpenAI chat-completions API shape (OpenAI, Azure, Ollama, vLLM, LM Studio,
    Qwen via DashScope, DeepSeek, Together). See spec §8.4.
    """

    name: str
    base_url: str
    api_key: str

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._transport = transport

    async def chat(
        self,
        *,
        model: str,
        messages: list[Message],
        response_schema: dict[str, Any] | None,
        timeout_s: float,
    ) -> ChatResponse:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0,
        }
        if response_schema is not None:
            body["response_format"] = {"type": "json_object"}

        async with httpx.AsyncClient(transport=self._transport, timeout=timeout_s) as client:
            try:
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    json=body,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
            except httpx.TimeoutException as e:
                raise TimeoutError(str(e)) from e
            except httpx.HTTPError as e:
                raise Http5xx(str(e)) from e

        if resp.status_code == 429:
            raise Http429(resp.text)
        if 500 <= resp.status_code < 600:
            raise Http5xx(f"{resp.status_code}: {resp.text}")
        if resp.status_code >= 400:
            raise MalformedResponse(f"{resp.status_code}: {resp.text}")

        data = resp.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise MalformedResponse(f"unexpected response shape: {data}") from e

        return ChatResponse(content=content, raw=data, usage=data.get("usage", {}))
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_openai_compat_provider.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/vision/provider.py tests/unit/test_openai_compat_provider.py
git commit -m "feat(vision): OpenAICompatibleProvider over httpx"
```

---

## Task 4.3: Fallback executor

**Files:**
- Create: `src/windows_use/vision/fallback.py`
- Create: `tests/unit/test_vision_fallback.py`

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_vision_fallback.py`:
```python
import asyncio
from typing import Any

import pytest

from windows_use.vision.fallback import call_with_fallback
from windows_use.vision.provider import (
    AllProvidersFailed, ChatResponse, Http429, Http5xx, MalformedResponse, ModelSpec,
)


class FakeProvider:
    def __init__(self, *, name: str, base_url: str, api_key: str,
                 responses: list[Any]) -> None:
        self.name = name
        self.base_url = base_url
        self.api_key = api_key
        self._responses = responses
        self.calls = 0

    async def chat(self, *, model, messages, response_schema, timeout_s):  # type: ignore[no-untyped-def]
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.mark.asyncio
async def test_first_model_succeeds() -> None:
    p = FakeProvider(name="a", base_url="x", api_key="k",
                     responses=[ChatResponse(content="ok", raw={}, usage={})])
    chain = [ModelSpec("a", "m1", "x", "k")]
    resp, used, attempts = await call_with_fallback(
        chain, lambda spec: p, messages=[], schema=None, timeout_s=1,
    )
    assert resp.content == "ok"
    assert used.model == "m1"
    assert attempts == []


@pytest.mark.asyncio
async def test_429_retries_then_succeeds() -> None:
    p = FakeProvider(name="a", base_url="x", api_key="k",
                     responses=[Http429("rate"),
                                ChatResponse(content="ok", raw={}, usage={})])
    chain = [ModelSpec("a", "m1", "x", "k")]
    resp, used, attempts = await call_with_fallback(
        chain, lambda spec: p, messages=[], schema=None, timeout_s=1,
        backoff_base_seconds=0.0,
    )
    assert resp.content == "ok"
    assert used.model == "m1"
    assert p.calls == 2


@pytest.mark.asyncio
async def test_first_model_5xx_falls_through() -> None:
    p1 = FakeProvider(name="a", base_url="x", api_key="k",
                      responses=[Http5xx("boom")])
    p2 = FakeProvider(name="b", base_url="y", api_key="k",
                      responses=[ChatResponse(content="ok", raw={}, usage={})])
    chain = [ModelSpec("a", "m1", "x", "k"), ModelSpec("b", "m2", "y", "k")]
    providers = {"a": p1, "b": p2}

    resp, used, attempts = await call_with_fallback(
        chain, lambda spec: providers[spec.provider_name],
        messages=[], schema=None, timeout_s=1,
    )
    assert resp.content == "ok"
    assert used.model == "m2"
    assert len(attempts) == 1
    assert attempts[0]["model"] == "a/m1"


@pytest.mark.asyncio
async def test_all_fail_raises() -> None:
    p1 = FakeProvider(name="a", base_url="x", api_key="k",
                      responses=[Http5xx("boom")])
    p2 = FakeProvider(name="b", base_url="y", api_key="k",
                      responses=[MalformedResponse("nope")])
    chain = [ModelSpec("a", "m1", "x", "k"), ModelSpec("b", "m2", "y", "k")]
    providers = {"a": p1, "b": p2}

    with pytest.raises(AllProvidersFailed) as exc:
        await call_with_fallback(
            chain, lambda spec: providers[spec.provider_name],
            messages=[], schema=None, timeout_s=1,
        )
    assert len(exc.value.attempts) == 2
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/unit/test_vision_fallback.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement**

`src/windows_use/vision/fallback.py`:
```python
"""Per-call provider fallback executor (spec §8.5)."""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from windows_use.vision.provider import (
    AllProvidersFailed, ChatResponse, Http429, Http5xx, MalformedResponse, ModelSpec,
    SchemaMismatch, VisionProvider,
)

ResolveProvider = Callable[[ModelSpec], VisionProvider]


async def call_with_fallback(
    chain: list[ModelSpec],
    resolve: ResolveProvider,
    *,
    messages: list[dict[str, Any]],
    schema: dict[str, Any] | None,
    timeout_s: float,
    backoff_base_seconds: float = 2.0,
) -> tuple[ChatResponse, ModelSpec, list[dict[str, Any]]]:
    """Try each model in order; one 429 backoff retry per model.

    Returns (response, model_used, attempts_made_before_success).
    Raises AllProvidersFailed if every model errored.
    """
    attempts: list[dict[str, Any]] = []
    for spec in chain:
        provider = resolve(spec)
        try:
            resp = await provider.chat(
                model=spec.model, messages=messages,
                response_schema=schema, timeout_s=timeout_s,
            )
            return resp, spec, attempts
        except Http429 as e:
            await asyncio.sleep(backoff_base_seconds * (2 ** len(attempts)))
            try:
                resp = await provider.chat(
                    model=spec.model, messages=messages,
                    response_schema=schema, timeout_s=timeout_s,
                )
                return resp, spec, attempts
            except Exception as inner:
                attempts.append({"model": spec.qualified, "error": f"429-then-{inner!r}"})
        except (Http5xx, TimeoutError, MalformedResponse, SchemaMismatch) as e:
            attempts.append({"model": spec.qualified, "error": repr(e)})
    raise AllProvidersFailed(attempts)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/unit/test_vision_fallback.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/windows_use/vision/fallback.py tests/unit/test_vision_fallback.py
git commit -m "feat(vision): per-call fallback executor with 429 backoff"
```

---

End of Phase 4. The vision subsystem is wireable: given a `Config`, the server can build a chain of `ModelSpec` + a `resolve` that returns the configured provider, and `call_with_fallback` drives the chain.
