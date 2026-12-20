"""Select entities backed by discovered options."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from custom_components.roon_now_playing import select as select_mod
from custom_components.roon_now_playing.const import DOMAIN, LAYOUTS
from custom_components.roon_now_playing.select import (
    SELECT_TYPES,
    RoonNowPlayingSelect,
)

from .helpers import make_coordinator

CLIENT = {
    "clientId": "c1",
    "friendlyName": "Kitchen",
    "layout": "detailed",
    "font": "system",
    "background": "black",
    "zoneName": "Living",
    "scene": "aurora",
}


def _description(key):
    return next(d for d in SELECT_TYPES if d.key == key)


def _coordinator(**client_overrides):
    coordinator = make_coordinator()
    coordinator._clients = {"c1": {**CLIENT, **client_overrides}}
    coordinator._zones = [{"id": "z1", "display_name": "Living"}]
    coordinator.async_push_settings = AsyncMock(return_value=True)
    return coordinator


def test_existing_select_keys_preserved():
    keys = [d.key for d in SELECT_TYPES]
    assert keys[:4] == ["layout", "font", "background", "zone"]
    assert "scene" in keys


def test_options_follow_discovery_and_fallback():
    coordinator = _coordinator()
    layout = RoonNowPlayingSelect(coordinator, "Kitchen", _description("layout"))
    assert layout.options == LAYOUTS
    coordinator._layouts = ["detailed", "future-layout"]
    assert layout.options == ["detailed", "future-layout"]


def test_zone_options_and_push_unchanged():
    coordinator = _coordinator()
    zone = RoonNowPlayingSelect(coordinator, "Kitchen", _description("zone"))
    assert zone.options == ["Living"]
    assert zone.current_option == "Living"
    assert zone._attr_unique_id == "kitchen_zone"


async def test_zone_push_unchanged():
    coordinator = _coordinator()
    zone = RoonNowPlayingSelect(coordinator, "Kitchen", _description("zone"))
    await zone.async_select_option("Living")
    coordinator.async_push_settings.assert_awaited_once_with("c1", zone_id="z1")


def test_scene_entity_reads_client_scene_and_labels():
    coordinator = _coordinator()
    coordinator._scenes = ["aurora", "terrain"]
    scene = RoonNowPlayingSelect(coordinator, "Kitchen", _description("scene"))
    assert _description("scene").name == "Visualizer scene"
    assert scene.options == ["aurora", "terrain"]
    assert scene.current_option == "aurora"
    assert scene.available
    assert scene._attr_unique_id == "kitchen_scene"


async def test_scene_select_pushes_scene():
    coordinator = _coordinator()
    coordinator._scenes = ["aurora", "terrain"]
    scene = RoonNowPlayingSelect(coordinator, "Kitchen", _description("scene"))
    await scene.async_select_option("terrain")
    coordinator.async_push_settings.assert_awaited_once_with("c1", scene="terrain")


def test_scene_unavailable_when_unsupported():
    coordinator = _coordinator()
    scene = RoonNowPlayingSelect(coordinator, "Kitchen", _description("scene"))
    assert coordinator.scenes == []
    assert not scene.available
    # Other selects stay available.
    layout = RoonNowPlayingSelect(coordinator, "Kitchen", _description("layout"))
    assert layout.available


def test_current_value_missing_from_discovered_options_is_kept_selectable():
    coordinator = _coordinator(layout="legacy-layout")
    coordinator._layouts = ["detailed"]
    layout = RoonNowPlayingSelect(coordinator, "Kitchen", _description("layout"))
    assert layout.current_option == "legacy-layout"
    assert "legacy-layout" in layout.options


async def _setup(coordinator):
    hass = MagicMock()
    entry = MagicMock()
    entry.entry_id = "e1"
    hass.data = {DOMAIN: {"e1": coordinator}}
    added: list[RoonNowPlayingSelect] = []
    await select_mod.async_setup_entry(hass, entry, lambda ents: added.extend(ents))
    return added


async def test_scene_entity_not_created_when_unsupported():
    coordinator = _coordinator()
    added = await _setup(coordinator)
    assert sorted(e.entity_description.key for e in added) == [
        "background",
        "font",
        "layout",
        "zone",
    ]


async def test_scene_entity_created_when_scenes_discovered_later_without_duplicates():
    coordinator = _coordinator()
    added = await _setup(coordinator)
    count = len(added)

    coordinator._scenes = ["aurora"]
    coordinator.async_set_updated_data(coordinator._clients)
    scene_entities = [e for e in added if e.entity_description.key == "scene"]
    assert len(scene_entities) == 1
    assert len(added) == count + 1

    coordinator.async_set_updated_data(coordinator._clients)
    assert len(added) == count + 1


async def test_scene_entity_created_at_setup_when_supported():
    coordinator = _coordinator()
    coordinator._scenes = ["aurora"]
    added = await _setup(coordinator)
    assert len(added) == len(SELECT_TYPES)
