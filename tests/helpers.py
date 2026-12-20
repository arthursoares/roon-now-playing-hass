"""Shared fakes for coordinator and select tests."""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import aiohttp

from custom_components.roon_now_playing.coordinator import RoonNowPlayingCoordinator

HOST = "http://roon.local:3000"


class FakeResponse:
    """Minimal aiohttp response."""

    def __init__(self, status: int = 200, payload: Any = None, bad_json: bool = False):
        self.status = status
        self._payload = payload
        self._bad_json = bad_json

    async def json(self, **_kwargs: Any) -> Any:
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


class _Ctx:
    def __init__(self, outcome: Any):
        self._outcome = outcome

    async def __aenter__(self) -> Any:
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome

    async def __aexit__(self, *_exc: Any) -> bool:
        return False


class FakeSession:
    """Session whose GET outcomes are queued; the last outcome repeats."""

    def __init__(self, *get_outcomes: Any):
        self.get_outcomes = list(get_outcomes)
        self.get_urls: list[str] = []
        self.ws_outcomes: list[Any] = []
        self.ws_connects = 0

    def get(self, url: str, **_kwargs: Any) -> _Ctx:
        self.get_urls.append(url)
        outcome = self.get_outcomes.pop(0) if len(self.get_outcomes) > 1 else self.get_outcomes[0]
        return _Ctx(outcome)

    def ws_connect(self, *_args: Any, **_kwargs: Any) -> _Ctx:
        self.ws_connects += 1
        return _Ctx(self.ws_outcomes.pop(0))


class FakeMsg:
    type = aiohttp.WSMsgType.TEXT

    def __init__(self, data: dict[str, Any]):
        self._data = data

    def json(self) -> dict[str, Any]:
        return self._data


class FakeWs:
    """Async-iterable websocket yielding the given messages then closing."""

    def __init__(self, *messages: dict[str, Any]):
        self._messages = [FakeMsg(m) for m in messages]

    def __aiter__(self) -> "FakeWs":
        return self

    async def __anext__(self) -> FakeMsg:
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)

    async def close(self) -> None:
        return None


def make_coordinator() -> RoonNowPlayingCoordinator:
    entry = MagicMock()
    entry.data = {"host": HOST}
    return RoonNowPlayingCoordinator(MagicMock(), entry)


def options_response(**overrides: Any) -> FakeResponse:
    payload = {
        "layouts": ["detailed", "future-layout"],
        "fonts": ["system", "future-font"],
        "backgrounds": ["black", "future-bg"],
        "scenes": ["aurora", "terrain"],
    }
    payload.update(overrides)
    return FakeResponse(200, payload)


class OpenWs(FakeWs):
    """Websocket that stays connected until `disconnect()` is called."""

    def __init__(self, *messages: dict[str, Any]):
        super().__init__(*messages)
        self._closed = asyncio.Event()

    def disconnect(self) -> None:
        self._closed.set()

    async def __anext__(self) -> FakeMsg:
        if self._messages:
            return self._messages.pop(0)
        await self._closed.wait()
        raise StopAsyncIteration


def html_response() -> FakeResponse:
    """A 200 response whose body is not JSON (e.g. an SPA fallback page)."""
    response = FakeResponse(200)

    async def _json(**_kwargs: Any) -> Any:
        raise aiohttp.ContentTypeError(MagicMock(), (), message="text/html")

    response.json = _json  # type: ignore[method-assign]
    return response


async def wait_for(predicate: Any, attempts: int = 200) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")
