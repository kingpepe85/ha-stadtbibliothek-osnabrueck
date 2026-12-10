"""Buttons."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import LibraryError
from .coordinator import LibraryConfigEntry, LibraryCoordinator
from .entity import LibraryEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LibraryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities([RefreshButton(coordinator), RenewDueButton(coordinator)])


class RefreshButton(LibraryEntity, ButtonEntity):
    def __init__(self, coordinator: LibraryCoordinator) -> None:
        super().__init__(coordinator, "refresh")

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


class RenewDueButton(LibraryEntity, ButtonEntity):
    def __init__(self, coordinator: LibraryCoordinator) -> None:
        super().__init__(coordinator, "renew_due")

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_renew_due()
        except LibraryError as err:
            raise HomeAssistantError(f"Verlängern fehlgeschlagen: {err}") from err
