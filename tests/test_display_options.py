"""Display option discovery in the coordinator."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import aiohttp
import pytest

from custom_components.roon_now_playing.const import BACKGROUNDS, FONTS, LAYOUTS

from .helpers import (
    HOST,
    FakeResponse,
    FakeSession,
    FakeWs,
    OpenWs,
    html_response,
    make_coordinator,
    options_response,
    wait_for,
)


async def test_defaults_use_constants_before_discovery():
    coordinator = make_coordinator()
    assert coordinator.layouts == LAYOUTS
    assert coordinator.fonts == FONTS
    assert coordinator.backgrounds == BACKGROUNDS
    assert coordinator.scenes == []


async def test_discovers_future_values_from_endpoint():
    coordinator = make_coordinator()
    session = FakeSession(options_response())

    await coordinator._async_fetch_display_options(session)

    assert session.get_urls == [f"{HOST}/api/admin/display-options"]
    assert coordinator.layouts == ["detailed", "future-layout"]
    assert coordinator.fonts == ["system", "future-font"]
    assert coordinator.backgrounds == ["black", "future-bg"]
    assert coordinator.scenes == ["aurora", "terrain"]


@pytest.mark.parametrize("status", [404, 401, 500])
async def test_non_200_on_first_fetch_falls_back(status):
    coordinator = make_coordinator()
    await coordinator._async_fetch_display_options(FakeSession(FakeResponse(status)))
    assert coordinator.layouts == LAYOUTS
    assert coordinator.scenes == []


@pytest.mark.parametrize(
    "response",
    [
        FakeResponse(200, bad_json=True),
        FakeResponse(200, ["not", "a", "dict"]),
        FakeResponse(200, {}),
    ],
)
async def test_invalid_payload_falls_back(response):
    coordinator = make_coordinator()
    await coordinator._async_fetch_display_options(FakeSession(response))
    assert coordinator.layouts == LAYOUTS
    assert coordinator.fonts == FONTS
    assert coordinator.backgrounds == BACKGROUNDS
    assert coordinator.scenes == []


async def test_invalid_key_falls_back_per_key():
    coordinator = make_coordinator()
    session = FakeSession(
        options_response(layouts="detailed", fonts=[], backgrounds=["ok", 3, ""], scenes={"a": 1})
    )
    await coordinator._async_fetch_display_options(session)
    assert coordinator.layouts == LAYOUTS  # not a list
    assert coordinator.fonts == FONTS  # empty list
    assert coordinator.backgrounds == BACKGROUNDS  # contains non-strings
    assert coordinator.scenes == []


async def test_duplicates_removed_preserving_order():
    coordinator = make_coordinator()
    await coordinator._async_fetch_display_options(
        FakeSession(options_response(layouts=["b", "a", "b"]))
    )
    assert coordinator.layouts == ["b", "a"]


async def test_old_server_without_scenes_offers_none():
    coordinator = make_coordinator()
    await coordinator._async_fetch_display_options(
        FakeSession(options_response(scenes=[]))
    )
    assert coordinator.layouts == ["detailed", "future-layout"]
    assert coordinator.scenes == []


@pytest.mark.parametrize(
    "outcome",
    [
        aiohttp.ClientConnectionError("down"),
        asyncio.TimeoutError(),
        FakeResponse(503),
        FakeResponse(429),
    ],
)
async def test_transient_error_keeps_previous_discovery(outcome):
    coordinator = make_coordinator()
    await coordinator._async_fetch_display_options(FakeSession(options_response()))

    await coordinator._async_fetch_display_options(FakeSession(outcome))

    assert coordinator.layouts == ["detailed", "future-layout"]
    assert coordinator.scenes == ["aurora", "terrain"]


async def test_transient_error_does_not_raise_on_first_fetch():
    coordinator = make_coordinator()
    await coordinator._async_fetch_display_options(
        FakeSession(aiohttp.ClientConnectionError("down"))
    )
    assert coordinator.layouts == LAYOUTS


@pytest.mark.parametrize(
    "unsupported",
    [
        FakeResponse(404),
        FakeResponse(200, bad_json=True),
        html_response(),
        FakeResponse(200, ["list"]),
    ],
)
async def test_unsupported_after_discovery_resets_to_fallback(unsupported):
    """A server downgraded to a version without the endpoint stops offering scenes."""
    coordinator = make_coordinator()
    await coordinator._async_fetch_display_options(FakeSession(options_response()))
    await coordinator._async_fetch_display_options(FakeSession(unsupported))
    assert coordinator.layouts == LAYOUTS
    assert coordinator.scenes == []


async def test_options_fetched_on_every_connect_and_websocket_still_runs():
    coordinator = make_coordinator()
    session = FakeSession(
        options_response(),
        aiohttp.ClientConnectionError("down"),
        options_response(scenes=["new-scene"]),
    )
    zones_msg = {"type": "zones", "zones": [{"id": "z", "display_name": "Z"}]}
    session.ws_outcomes = [FakeWs(zones_msg), FakeWs(zones_msg), FakeWs(zones_msg)]

    await coordinator._connect_and_listen(session)
    assert coordinator.scenes == ["aurora", "terrain"]

    # Reconnect with the options request failing: WS is still processed.
    coordinator._zones = []
    await coordinator._connect_and_listen(session)
    assert coordinator.zones == [{"id": "z", "display_name": "Z"}]
    assert coordinator.scenes == ["aurora", "terrain"]

    await coordinator._connect_and_listen(session)
    assert coordinator.scenes == ["new-scene"]
    assert len(session.get_urls) == 3
    assert session.ws_connects == 3


async def test_discovery_notifies_listeners():
    coordinator = make_coordinator()
    calls: list[int] = []
    coordinator.async_add_listener(lambda: calls.append(1))
    session = FakeSession(options_response())
    session.ws_outcomes = [FakeWs()]
    await coordinator._connect_and_listen(session)
    assert calls  # entities can be added/updated once options arrive


async def test_push_settings_includes_scene():
    coordinator = make_coordinator()
    posted: dict = {}

    class Resp:
        status = 200

    class Ctx:
        async def __aenter__(self):
            return Resp()

        async def __aexit__(self, *_):
            return False

    class Session:
        def post(self, url, json):
            posted.update(url=url, json=json)
            return Ctx()

    with patch(
        "custom_components.roon_now_playing.coordinator.async_get_clientsession",
        return_value=Session(),
    ):
        assert await coordinator.async_push_settings("c1", scene="aurora")

    assert posted["url"] == f"{HOST}/api/admin/clients/c1/push"
    assert posted["json"] == {"scene": "aurora"}


@pytest.mark.parametrize(
    ("version", "expects_config_entry"),
    [
        ((2024, 1), False),
        ((2024, 10), False),
        ((2024, 11), True),
        ((2025, 1), True),
        ((2026, 2), True),
    ],
)
def test_config_entry_kwarg_only_on_supporting_core(version, expects_config_entry):
    """Cores before 2024.11 reject DataUpdateCoordinator(config_entry=...)."""
    from unittest.mock import MagicMock

    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

    from custom_components.roon_now_playing import coordinator as module

    entry = MagicMock()
    entry.data = {"host": HOST}
    hass = MagicMock()

    def strict_init(self, hass, logger, *, name, update_interval=None, **kwargs):
        # Mimic an old core that has no config_entry parameter.
        assert not (kwargs and not expects_config_entry), kwargs
        strict_init.kwargs = kwargs

    with (
        patch.object(module, "MAJOR_VERSION", version[0]),
        patch.object(module, "MINOR_VERSION", version[1]),
        patch.object(DataUpdateCoordinator, "__init__", strict_init),
    ):
        module.RoonNowPlayingCoordinator(hass, entry)

    if expects_config_entry:
        assert strict_init.kwargs == {"config_entry": entry}
    else:
        assert strict_init.kwargs == {}


# --- retry of transient failures while the websocket stays connected ---------


@pytest.fixture
def fast_retries():
    from custom_components.roon_now_playing import coordinator as module

    with patch.object(module, "DISPLAY_OPTIONS_RETRY_DELAYS", (0, 0, 0)):
        yield


def _connected_session(*get_outcomes):
    session = FakeSession(*get_outcomes)
    ws = OpenWs()
    session.ws_outcomes = [ws]
    return session, ws


async def test_transient_failure_retries_while_connected_and_notifies(fast_retries):
    coordinator = make_coordinator()
    calls: list[int] = []
    coordinator.async_add_listener(lambda: calls.append(1))
    session, ws = _connected_session(
        aiohttp.ClientConnectionError("down"), options_response()
    )

    listen = asyncio.create_task(coordinator._connect_and_listen(session))
    await wait_for(lambda: coordinator.scenes == ["aurora", "terrain"])

    assert not listen.done()  # websocket never dropped
    assert len(session.get_urls) == 2
    notified = len(calls)
    assert notified >= 2  # connect notification + recovery notification
    await wait_for(lambda: coordinator._options_retry_task is None or coordinator._options_retry_task.done())

    ws.disconnect()
    await listen
    assert coordinator._options_retry_task is None
    assert len(session.get_urls) == 2  # no further retries after recovery


async def test_retries_are_bounded(fast_retries):
    coordinator = make_coordinator()
    session, ws = _connected_session(FakeResponse(503))

    listen = asyncio.create_task(coordinator._connect_and_listen(session))
    await wait_for(lambda: len(session.get_urls) == 4)  # 1 attempt + 3 retries
    await wait_for(lambda: coordinator._options_retry_task.done())
    await asyncio.sleep(0)

    assert len(session.get_urls) == 4
    assert coordinator.layouts == LAYOUTS
    ws.disconnect()
    await listen


@pytest.mark.parametrize(
    "outcome",
    [FakeResponse(404), FakeResponse(401), html_response(), FakeResponse(200, ["x"])],
)
async def test_no_retry_for_unsupported_endpoint(fast_retries, outcome):
    coordinator = make_coordinator()
    session, ws = _connected_session(outcome)

    listen = asyncio.create_task(coordinator._connect_and_listen(session))
    await wait_for(lambda: len(session.get_urls) == 1)
    for _ in range(20):
        await asyncio.sleep(0)

    assert len(session.get_urls) == 1
    assert coordinator._options_retry_task is None
    ws.disconnect()
    await listen


async def test_retry_cancelled_when_websocket_disconnects():
    from custom_components.roon_now_playing import coordinator as module

    coordinator = make_coordinator()
    session, ws = _connected_session(aiohttp.ClientConnectionError("down"))

    with patch.object(module, "DISPLAY_OPTIONS_RETRY_DELAYS", (3600,)):
        listen = asyncio.create_task(coordinator._connect_and_listen(session))
        await wait_for(lambda: coordinator._options_retry_task is not None)
        retry = coordinator._options_retry_task
        assert not retry.done()

        ws.disconnect()
        await listen
        await wait_for(retry.done)

    assert retry.cancelled()
    assert coordinator._options_retry_task is None
    assert len(session.get_urls) == 1


async def test_retry_cancelled_on_stop():
    from custom_components.roon_now_playing import coordinator as module

    coordinator = make_coordinator()
    session, ws = _connected_session(aiohttp.ClientConnectionError("down"))

    with patch.object(module, "DISPLAY_OPTIONS_RETRY_DELAYS", (3600,)):
        coordinator._ws_task = asyncio.create_task(coordinator._connect_and_listen(session))
        await wait_for(lambda: coordinator._options_retry_task is not None)
        retry = coordinator._options_retry_task

        await coordinator.async_stop()

    assert retry.cancelled()
    assert coordinator._options_retry_task is None


async def test_reconnect_replaces_pending_retry():
    from custom_components.roon_now_playing import coordinator as module

    coordinator = make_coordinator()
    session = FakeSession(aiohttp.ClientConnectionError("down"))
    ws1, ws2 = OpenWs(), OpenWs()
    session.ws_outcomes = [ws1, ws2]

    with patch.object(module, "DISPLAY_OPTIONS_RETRY_DELAYS", (3600,)):
        first = asyncio.create_task(coordinator._connect_and_listen(session))
        await wait_for(lambda: coordinator._options_retry_task is not None)
        retry1 = coordinator._options_retry_task
        ws1.disconnect()
        await first
        await wait_for(retry1.done)

        second = asyncio.create_task(coordinator._connect_and_listen(session))
        await wait_for(lambda: coordinator._options_retry_task is not None)
        retry2 = coordinator._options_retry_task
        assert retry2 is not retry1 and not retry2.done()
        ws2.disconnect()
        await second
        await wait_for(retry2.done)

    assert retry1.cancelled() and retry2.cancelled()
