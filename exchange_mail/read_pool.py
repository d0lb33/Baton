"""Reuse HTTPS connections in the serialized MCP worker without retaining session cookies."""
from contextlib import contextmanager
from contextvars import ContextVar
import time

import requests

_adapters = ContextVar("read_adapters", default=None)


@contextmanager
def shared():
    cache = {}
    token = _adapters.set(cache)
    try:
        yield
    finally:
        _adapters.reset(token)
        for _, adapter in cache.values():
            adapter.close()


@contextmanager
def connection(binding):
    cache = _adapters.get()
    with requests.Session() as session:
        if cache is None:
            yield session
            return
        from . import profiles
        key = profiles.active, binding
        now = time.monotonic()
        for old, (used, adapter) in list(cache.items()):
            if now - used > 90:
                cache.pop(old)[1].close()
        entry = cache.pop(key, None)
        if entry:
            session.adapters["https://"].close()
            session.mount("https://", entry[1])
        try:
            yield session
        finally:
            cache[key] = time.monotonic(), session.adapters.pop("https://")
            if len(cache) > 8:
                cache.pop(next(iter(cache)))[1].close()
