"""Select platform for Roon Now Playing."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import RoonNowPlayingCoordinator


@dataclass(frozen=True)
class RoonNowPlayingSelectDescription(SelectEntityDescription):
    """Describe a Roon Now Playing select entity."""

    options_key: str | None = None  # Coordinator attribute holding the options


SELECT_TYPES: tuple[RoonNowPlayingSelectDescription, ...] = (
    RoonNowPlayingSelectDescription(
        key="layout",
        name="Layout",
        icon="mdi:page-layout-body",
        options_key="layouts",
    ),
    RoonNowPlayingSelectDescription(
        key="font",
        name="Font",
        icon="mdi:format-font",
        options_key="fonts",
    ),
    RoonNowPlayingSelectDescription(
        key="background",
        name="Background",
        icon="mdi:palette",
        options_key="backgrounds",
    ),
    RoonNowPlayingSelectDescription(
        key="zone",
        name="Zone",
        icon="mdi:speaker",
        options_key="zones",  # Dynamic from coordinator
    ),
    RoonNowPlayingSelectDescription(
        key="scene",
        name="Visualizer scene",
        icon="mdi:chart-bell-curve",
        options_key="scenes",  # Only available on servers that support scenes
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up select entities from a config entry."""
    coordinator: RoonNowPlayingCoordinator = hass.data[DOMAIN][entry.entry_id]

    # Track which (friendly name, select key) entities exist (prevents duplicates on reconnect)
    tracked: set[tuple[str, str]] = set()

    @callback
    def async_add_new_entities() -> None:
        """Add entities for new named clients."""
        new_entities = []

        for client_id, client in coordinator.clients.items():
            friendly_name = client.get("friendlyName")
            if not friendly_name:
                continue
            for description in SELECT_TYPES:
                if description.key == "scene" and not coordinator.scenes:
                    continue  # Server does not support visualizer scenes
                if (friendly_name, description.key) in tracked:
                    continue
                tracked.add((friendly_name, description.key))
                new_entities.append(
                    RoonNowPlayingSelect(coordinator, friendly_name, description)
                )

        if new_entities:
            async_add_entities(new_entities)

    # Add initial entities
    async_add_new_entities()

    # Listen for new clients
    entry.async_on_unload(
        coordinator.async_add_listener(async_add_new_entities)
    )


class RoonNowPlayingSelect(
    CoordinatorEntity[RoonNowPlayingCoordinator], SelectEntity
):
    """Select entity for Roon Now Playing settings."""

    entity_description: RoonNowPlayingSelectDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RoonNowPlayingCoordinator,
        friendly_name: str,
        description: RoonNowPlayingSelectDescription,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._friendly_name = friendly_name
        self.entity_description = description
        # Use friendly_name for unique_id to survive reconnects with new client_id
        self._attr_unique_id = f"{friendly_name.lower().replace(' ', '_')}_{description.key}"

    @property
    def _client(self) -> dict | None:
        """Return the client data by friendly name (prefers connected clients)."""
        matching_clients = [
            client for client in self.coordinator._clients.values()
            if client.get("friendlyName") == self._friendly_name
        ]
        if not matching_clients:
            return None
        # Prefer connected clients over disconnected ones
        for client in matching_clients:
            if not client.get("_disconnected", False):
                return client
        # All are disconnected, return the first one
        return matching_clients[0]

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._friendly_name)},
            name=self._friendly_name,
            manufacturer="Roon Now Playing",
            model="Display Screen",
        )

    @property
    def options(self) -> list[str]:
        """Return available options."""
        key = self.entity_description.options_key
        if key == "zones":
            return [zone["display_name"] for zone in self.coordinator.zones]
        if not key:
            return []

        options = list(getattr(self.coordinator, key))
        # Keep a value the server no longer lists selectable so state stays valid.
        current = self.current_option
        if current and current not in options:
            options.append(current)
        return options

    @property
    def current_option(self) -> str | None:
        """Return current selected option."""
        client = self._client
        if not client:
            return None

        key = self.entity_description.key
        if key == "zone":
            return client.get("zoneName")
        return client.get(key)

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        client = self._client
        if not client:
            return False
        if self.entity_description.key == "scene" and not self.coordinator.scenes:
            return False
        return not client.get("_disconnected", False)

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        client = self._client
        if not client:
            return

        client_id = client.get("clientId")
        if not client_id:
            return

        key = self.entity_description.key

        if key == "layout":
            await self.coordinator.async_push_settings(
                client_id, layout=option
            )
        elif key == "font":
            await self.coordinator.async_push_settings(
                client_id, font=option
            )
        elif key == "background":
            await self.coordinator.async_push_settings(
                client_id, background=option
            )
        elif key == "scene":
            await self.coordinator.async_push_settings(
                client_id, scene=option
            )
        elif key == "zone":
            # Find zone ID from name
            zone_id = None
            for zone in self.coordinator.zones:
                if zone["display_name"] == option:
                    zone_id = zone["id"]
                    break
            if zone_id:
                await self.coordinator.async_push_settings(
                    client_id, zone_id=zone_id
                )
