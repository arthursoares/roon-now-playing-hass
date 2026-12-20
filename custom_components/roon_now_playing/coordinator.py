"""DataUpdateCoordinator for Roon Now Playing."""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlparse

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import BACKGROUNDS, DOMAIN, FONTS, LAYOUTS

_LOGGER = logging.getLogger(__name__)

RECONNECT_INTERVAL = 5  # seconds
DISPLAY_OPTIONS_PATH = "/api/admin/display-options"
DISPLAY_OPTIONS_TIMEOUT = 10  # seconds
# Seconds to wait before each retry of a transient failure while connected.
DISPLAY_OPTIONS_RETRY_DELAYS = (5, 15, 30, 60, 60)
# DataUpdateCoordinator accepts config_entry from HA 2024.11; older cores reject it.
CONFIG_ENTRY_KWARG_MIN_VERSION = (2024, 11)


def _parse_options(value: Any) -> list[str] | None:
    """Return de-duplicated option strings, or None if the value is invalid."""
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item for item in value
    ):
        return None
    return list(dict.fromkeys(value))


class RoonNowPlayingCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator to manage WebSocket connection and data."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        kwargs: dict[str, Any] = {}
        if (MAJOR_VERSION, MINOR_VERSION) >= CONFIG_ENTRY_KWARG_MIN_VERSION:
            kwargs["config_entry"] = entry
        super().__init__(hass, _LOGGER, name=DOMAIN, **kwargs)
        self.entry = entry
        self.host: str = entry.data[CONF_HOST]
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ws_task: asyncio.Task | None = None
        self._clients: dict[str, dict[str, Any]] = {}
        self._zones: list[dict[str, str]] = []
        self._connected = False
        # Discovered from the server; fall back to bundled values for older servers.
        self._layouts: list[str] = list(LAYOUTS)
        self._fonts: list[str] = list(FONTS)
        self._backgrounds: list[str] = list(BACKGROUNDS)
        self._scenes: list[str] = []
        self._options_retry_task: asyncio.Task | None = None

    @property
    def layouts(self) -> list[str]:
        """Return available layouts."""
        return self._layouts

    @property
    def fonts(self) -> list[str]:
        """Return available fonts."""
        return self._fonts

    @property
    def backgrounds(self) -> list[str]:
        """Return available backgrounds."""
        return self._backgrounds

    @property
    def scenes(self) -> list[str]:
        """Return available visualizer scenes (empty when unsupported)."""
        return self._scenes

    @property
    def clients(self) -> dict[str, dict[str, Any]]:
        """Return current clients (only named ones)."""
        return {
            client_id: client
            for client_id, client in self._clients.items()
            if client.get("friendlyName")
        }

    @property
    def zones(self) -> list[dict[str, str]]:
        """Return available zones."""
        return self._zones

    async def async_start(self) -> None:
        """Start the WebSocket connection."""
        self._ws_task = asyncio.create_task(self._ws_loop())

    async def async_stop(self) -> None:
        """Stop the WebSocket connection."""
        self._cancel_options_retry()
        if self._ws_task:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
        if self._ws:
            await self._ws.close()

    async def _ws_loop(self) -> None:
        """Main WebSocket loop with reconnection."""
        session = async_get_clientsession(self.hass)

        while True:
            try:
                await self._connect_and_listen(session)
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                _LOGGER.warning("WebSocket connection failed: %s", err)
                self._connected = False
                self.async_set_updated_data(self._clients)
            except asyncio.CancelledError:
                break

            _LOGGER.info("Reconnecting in %s seconds...", RECONNECT_INTERVAL)
            await asyncio.sleep(RECONNECT_INTERVAL)

    async def _connect_and_listen(self, session: aiohttp.ClientSession) -> None:
        """Connect to WebSocket and listen for messages."""
        parsed = urlparse(self.host)
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        ws_url = f"{ws_scheme}://{parsed.netloc}/ws?admin=true"
        _LOGGER.info("Connecting to %s", ws_url)

        try:
            async with session.ws_connect(
                ws_url,
                timeout=aiohttp.ClientTimeout(total=30)
            ) as ws:
                self._ws = ws
                self._connected = True
                _LOGGER.info("WebSocket connected")

                self._cancel_options_retry()
                if await self._async_fetch_display_options(session):
                    self._options_retry_task = asyncio.create_task(
                        self._async_retry_display_options(session)
                    )
                self.async_set_updated_data(self._clients)

                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            await self._handle_message(msg.json())
                        except ValueError as err:
                            _LOGGER.warning("Failed to parse WebSocket message: %s", err)
                    elif msg.type == aiohttp.WSMsgType.ERROR:
                        _LOGGER.error("WebSocket error: %s", ws.exception())
                        break
                    elif msg.type == aiohttp.WSMsgType.CLOSED:
                        _LOGGER.info("WebSocket closed")
                        break
        finally:
            self._cancel_options_retry()

    def _cancel_options_retry(self) -> None:
        """Cancel any pending display options retry."""
        task, self._options_retry_task = self._options_retry_task, None
        if task and not task.done():
            task.cancel()

    async def _async_retry_display_options(
        self, session: aiohttp.ClientSession
    ) -> None:
        """Retry a transient display options failure with bounded backoff."""
        for delay in DISPLAY_OPTIONS_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if not await self._async_fetch_display_options(session):
                self.async_set_updated_data(self._clients)
                return
        _LOGGER.debug("Giving up on display options until the next reconnect")

    async def _async_fetch_display_options(
        self, session: aiohttp.ClientSession
    ) -> bool:
        """Discover layouts, fonts, backgrounds and scenes from the server.

        Unsupported servers (404, other 4xx, or a 200 that is not a JSON object)
        use the bundled fallbacks. Transient failures keep the last discovered
        values. Returns True only for a transient failure worth retrying.
        """
        url = f"{self.host}{DISPLAY_OPTIONS_PATH}"
        payload: Any = None
        try:
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=DISPLAY_OPTIONS_TIMEOUT)
            ) as response:
                status = response.status
                if status == 200:
                    try:
                        payload = await response.json()
                    except (aiohttp.ContentTypeError, ValueError):
                        payload = None  # e.g. an HTML page: unsupported
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            _LOGGER.debug("Could not fetch display options, keeping current: %s", err)
            return True

        if status >= 500 or status in (408, 429):
            _LOGGER.debug("Display options request returned %s, keeping current", status)
            return True

        if status == 200 and isinstance(payload, dict):
            self._set_display_options(payload)
        else:
            _LOGGER.debug("Display options unsupported (status %s), using defaults", status)
            self._set_display_options({})
        return False

    def _set_display_options(self, payload: dict[str, Any]) -> None:
        """Apply a display options payload, using fallbacks for invalid keys."""
        self._layouts = _parse_options(payload.get("layouts")) or list(LAYOUTS)
        self._fonts = _parse_options(payload.get("fonts")) or list(FONTS)
        self._backgrounds = _parse_options(payload.get("backgrounds")) or list(BACKGROUNDS)
        self._scenes = _parse_options(payload.get("scenes")) or []

    async def _handle_message(self, data: dict[str, Any]) -> None:
        """Handle incoming WebSocket message."""
        msg_type = data.get("type")

        if msg_type == "clients_list":
            # Full refresh of clients
            self._clients = {
                client["clientId"]: client
                for client in data.get("clients", [])
            }
            _LOGGER.debug("Received clients list: %d clients", len(self._clients))

        elif msg_type == "client_connected":
            # New client connected
            client = data.get("client", {})
            client_id = client.get("clientId")
            friendly_name = client.get("friendlyName")
            if client_id:
                # Remove old disconnected entries with same friendlyName
                if friendly_name:
                    old_ids = [
                        cid for cid, c in self._clients.items()
                        if c.get("friendlyName") == friendly_name and c.get("_disconnected")
                    ]
                    for old_id in old_ids:
                        del self._clients[old_id]
                self._clients[client_id] = client
                _LOGGER.debug("Client connected: %s", friendly_name or client_id)

        elif msg_type == "client_disconnected":
            # Client disconnected
            client_id = data.get("clientId")
            if client_id and client_id in self._clients:
                # Mark as disconnected but keep in dict for entity updates
                self._clients[client_id]["_disconnected"] = True
                _LOGGER.debug("Client disconnected: %s", client_id)

        elif msg_type == "client_updated":
            # Client settings changed
            client = data.get("client", {})
            client_id = client.get("clientId")
            if client_id:
                self._clients[client_id] = client
                _LOGGER.debug("Client updated: %s", client.get("friendlyName", client_id))

        elif msg_type == "zones":
            # Zone list updated
            self._zones = data.get("zones", [])
            _LOGGER.debug("Received zones: %d zones", len(self._zones))

        # Notify entities of update
        self.async_set_updated_data(self._clients)

    async def async_push_settings(
        self,
        client_id: str,
        layout: str | None = None,
        font: str | None = None,
        background: str | None = None,
        zone_id: str | None = None,
        scene: str | None = None,
    ) -> bool:
        """Push settings to a client via REST API."""
        session = async_get_clientsession(self.hass)
        url = f"{self.host}/api/admin/clients/{client_id}/push"

        payload: dict[str, Any] = {}
        if layout is not None:
            payload["layout"] = layout
        if font is not None:
            payload["font"] = font
        if background is not None:
            payload["background"] = background
        if zone_id is not None:
            payload["zoneId"] = zone_id
        if scene is not None:
            payload["scene"] = scene

        try:
            async with session.post(url, json=payload) as response:
                if response.status == 200:
                    _LOGGER.debug("Pushed settings to %s: %s", client_id, payload)
                    return True
                _LOGGER.error("Failed to push settings: %s", response.status)
                return False
        except aiohttp.ClientError as err:
            _LOGGER.error("Error pushing settings: %s", err)
            return False

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data - not used since we use WebSocket push."""
        return self._clients
