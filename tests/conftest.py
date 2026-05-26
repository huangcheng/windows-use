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
