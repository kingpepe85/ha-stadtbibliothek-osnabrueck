"""Sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import Loan
from .coordinator import LibraryConfigEntry, LibraryCoordinator
from .entity import LibraryEntity


def _due(coordinator: LibraryCoordinator) -> list[Loan]:
    limit = dt_util.now().date() + timedelta(days=coordinator.lead_days)
    return [loan for loan in coordinator.data.loans if loan.due_date <= limit]


def _not_renewable(coordinator: LibraryCoordinator) -> list[Loan]:
    return [loan for loan in coordinator.data.loans if not loan.renewable and not loan.renewed_today]


def _next_due(coordinator: LibraryCoordinator) -> date | None:
    dates = [loan.due_date for loan in coordinator.data.loans]
    return min(dates) if dates else None


def _short(loans: list[Loan]) -> list[dict[str, Any]]:
    return [
        {
            "title": loan.title,
            "due_date": loan.due_date.isoformat(),
            "renewals_left": loan.renewals_left,
            "renewable": loan.renewable,
        }
        for loan in sorted(loans, key=lambda item: (item.due_date, item.title))
    ]


@dataclass(frozen=True, kw_only=True)
class LibrarySensorDescription(SensorEntityDescription):
    value_fn: Callable[[LibraryCoordinator], Any]
    attrs_fn: Callable[[LibraryCoordinator], dict[str, Any]] = lambda c: {}


SENSORS: tuple[LibrarySensorDescription, ...] = (
    LibrarySensorDescription(
        key="next_due",
        device_class=SensorDeviceClass.DATE,
        value_fn=_next_due,
        attrs_fn=lambda c: {
            "titles": [
                loan.title for loan in c.data.loans if loan.due_date == _next_due(c)
            ]
        },
    ),
    LibrarySensorDescription(
        key="loans",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="Medien",
        value_fn=lambda c: len(c.data.loans),
        attrs_fn=lambda c: {"loans": [loan.as_dict() for loan in c.data.loans]},
    ),
    LibrarySensorDescription(
        key="due",
        native_unit_of_measurement="Medien",
        value_fn=lambda c: len(_due(c)),
        attrs_fn=lambda c: {"lead_days": c.lead_days, "loans": _short(_due(c))},
    ),
    LibrarySensorDescription(
        key="not_renewable",
        native_unit_of_measurement="Medien",
        value_fn=lambda c: len(_not_renewable(c)),
        attrs_fn=lambda c: {"loans": _short(_not_renewable(c))},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LibraryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [LibrarySensor(coordinator, d) for d in SENSORS]
    entities.append(LastRenewSensor(coordinator))
    async_add_entities(entities)


class LibrarySensor(LibraryEntity, SensorEntity):
    entity_description: LibrarySensorDescription
    # The full loan list would bloat the recorder on every refresh.
    _unrecorded_attributes = frozenset({"loans", "titles"})

    def __init__(self, coordinator: LibraryCoordinator, description: LibrarySensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.entity_description.attrs_fn(self.coordinator)


class LastRenewSensor(LibraryEntity, SensorEntity):
    """When the integration last ran a renewal, with its outcome."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _unrecorded_attributes = frozenset({"renewed", "failed", "not_renewable"})

    def __init__(self, coordinator: LibraryCoordinator) -> None:
        super().__init__(coordinator, "last_renew")

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.last_renew_at

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        result = self.coordinator.last_renew
        return result.as_dict() if result else {}
