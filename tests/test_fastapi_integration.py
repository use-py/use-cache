"""
Tests for the FastAPI integration.

This is the first real coverage for ``use_cache.integrations.fastapi``. The
tests drive the module-level ``cache`` decorator end to end through
``fastapi.testclient.TestClient`` so the decorator's signature rewriting,
request/response injection and in-memory backend round-trip are all exercised.

The whole module skips when the optional ``fastapi`` extra (and the ``httpx``
client that ``starlette``'s TestClient needs) is not installed, so the core
test suite still runs without the extra.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

# Skip the whole module gracefully when the fastapi extra is missing.
fastapi = pytest.importorskip("fastapi")
# starlette's TestClient needs an httpx client; importorskip keeps the suite
# green when only the core dependencies are installed.
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from use_cache.backends.inmemory import InMemoryBackend  # noqa: E402
from use_cache.coders import JsonCoder  # noqa: E402
from use_cache.integrations.fastapi import cache  # noqa: E402
from use_cache.manager import CacheManager  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_cache():
    """Reset the global manager and the shared in-memory store around each test."""
    CacheManager.reset()
    InMemoryBackend._store.clear()
    yield
    CacheManager.reset()
    InMemoryBackend._store.clear()


def _init_manager() -> None:
    CacheManager.init(
        backend=InMemoryBackend(),
        coder=JsonCoder,
        prefix="fastapi-test:",
        expire=60,
    )


def _build_app():
    """Build a tiny app with a cached async route that counts its executions."""
    app = fastapi.FastAPI()
    calls = {"count": 0}

    @app.get("/items")
    @cache(expire=60)
    async def items():
        calls["count"] += 1
        return {"count": calls["count"], "value": "ok"}

    return app, calls


def test_cache_decorator_attaches_and_route_responds():
    """The decorator can wrap an async route and the app answers normally."""
    _init_manager()
    app, calls = _build_app()

    with TestClient(app) as client:
        response = client.get("/items")

    assert response.status_code == 200
    assert response.json() == {"count": 1, "value": "ok"}
    assert calls["count"] == 1


def test_repeated_request_is_served_from_cache():
    """
    A second identical request hits the in-memory cache instead of re-running
    the endpoint.

    This asserts the *current* behavior: when ``CacheManager`` is initialized,
    the first call is a MISS and the second is a HIT, and the endpoint body
    runs only once.
    """
    _init_manager()
    app, calls = _build_app()

    with TestClient(app) as client:
        first = client.get("/items")
        second = client.get("/items")

    assert first.json() == {"count": 1, "value": "ok"}
    assert first.headers["X-Cache-Status"] == "MISS"

    # Same body as the first response, and the endpoint did not run again.
    assert second.json() == {"count": 1, "value": "ok"}
    assert second.headers["X-Cache-Status"] == "HIT"
    assert calls["count"] == 1


def test_without_manager_init_requests_are_not_cached():
    """
    Known behavior, tracked as a follow-up (not fixed here): if
    ``CacheManager.init()`` was never called, ``_uncacheable()`` returns True
    and every request bypasses the cache silently.

    The endpoint therefore runs on every call, no ``X-Cache-Status`` header is
    set, and no error is raised. Fixing this (raising, or auto-initializing) is
    a separate decision and is deliberately out of scope for this test suite.
    """
    app, calls = _build_app()

    with TestClient(app) as client:
        first = client.get("/items")
        second = client.get("/items")

    assert first.json() == {"count": 1, "value": "ok"}
    assert second.json() == {"count": 2, "value": "ok"}
    assert "X-Cache-Status" not in second.headers
    assert calls["count"] == 2
