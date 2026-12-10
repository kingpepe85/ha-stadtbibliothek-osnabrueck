"""Stadtbibliothek Osnabrück: show and renew loans."""

from __future__ import annotations

import aiohttp
import voluptuous as vol

from homeassistant.const import CONF_PASSWORD, Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .api import LibraryClient, LibraryError
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    CONF_CARD_NUMBER,
    CONF_LEAD_DAYS,
    DOMAIN,
    SERVICE_RENEW_DUE,
)
from .coordinator import LibraryConfigEntry, LibraryCoordinator

PLATFORMS = [Platform.BUTTON, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

RENEW_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(CONF_LEAD_DAYS): vol.All(vol.Coerce(int), vol.Range(min=0, max=14)),
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the service once for all entries."""

    async def _renew_due(call: ServiceCall) -> ServiceResponse:
        entries: list[LibraryConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
        entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
        if entry_id:
            entries = [entry for entry in entries if entry.entry_id == entry_id]
        if not entries:
            raise ServiceValidationError("Kein geladenes Bibliothekskonto gefunden")

        results = {}
        for entry in entries:
            try:
                result = await entry.runtime_data.async_renew_due(call.data.get(CONF_LEAD_DAYS))
            except LibraryError as err:
                raise HomeAssistantError(f"Verlängern fehlgeschlagen: {err}") from err
            results[entry.entry_id] = result.as_dict()

        if len(results) == 1:
            return next(iter(results.values()))
        return {"accounts": results}

    hass.services.async_register(
        DOMAIN,
        SERVICE_RENEW_DUE,
        _renew_due,
        schema=RENEW_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LibraryConfigEntry) -> bool:
    # A private session with its own cookie jar: the client clears the jar
    # before each login, which must not touch other integrations' cookies.
    session = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar())
    entry.async_on_unload(session.close)
    client = LibraryClient(session, entry.data[CONF_CARD_NUMBER], entry.data[CONF_PASSWORD])
    coordinator = LibraryCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: LibraryConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LibraryConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
