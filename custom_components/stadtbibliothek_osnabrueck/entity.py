"""Base entity."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import DEFAULT_BASE_URL
from .const import CONF_CARD_NUMBER, DOMAIN
from .coordinator import LibraryCoordinator


class LibraryEntity(CoordinatorEntity[LibraryCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: LibraryCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
            name="Stadtbibliothek Osnabrück",
            manufacturer="Stadtbibliothek Osnabrück",
            model=f"Ausweis {entry.data[CONF_CARD_NUMBER]}",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=f"{DEFAULT_BASE_URL}/protected/my-account/overview",
        )

    @property
    def available(self) -> bool:
        """Keep showing the last known loans when a refresh fails.

        Due dates change only when someone renews, so hours-old data is still
        right, and automations that read these entities keep working.
        """
        return self.coordinator.data is not None
