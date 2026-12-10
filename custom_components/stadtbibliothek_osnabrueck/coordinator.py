"""Data update coordinator."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    LibraryAuthError,
    LibraryClient,
    LibraryError,
    LibraryRateLimitError,
    Loan,
    RenewResult,
)
from .const import CONF_LEAD_DAYS, DEFAULT_LEAD_DAYS, DOMAIN, EVENT_RENEWED, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

RETRY_AFTER_ERROR = 30 * 60

type LibraryConfigEntry = ConfigEntry[LibraryCoordinator]


@dataclass
class LibraryData:
    loans: list[Loan]


class LibraryCoordinator(DataUpdateCoordinator[LibraryData]):
    """Fetches the loans and runs renewals."""

    config_entry: LibraryConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: LibraryConfigEntry, client: LibraryClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self.last_renew: RenewResult | None = None
        self.last_renew_at = None

    @property
    def lead_days(self) -> int:
        return int(self.config_entry.options.get(CONF_LEAD_DAYS, DEFAULT_LEAD_DAYS))

    async def _async_update_data(self) -> LibraryData:
        try:
            loans = await self.client.async_get_loans()
        except LibraryAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except LibraryRateLimitError as err:
            raise UpdateFailed(str(err), retry_after=err.retry_after) from err
        except LibraryError as err:
            raise UpdateFailed(str(err), retry_after=RETRY_AFTER_ERROR) from err
        return LibraryData(loans=loans)

    async def async_renew_due(self, lead_days: int | None = None) -> RenewResult:
        """Renew due loans, refresh the entities and fire an event."""
        days = self.lead_days if lead_days is None else lead_days
        try:
            result = await self.client.async_renew_due(dt_util.now().date(), days)
        except LibraryAuthError:
            self.config_entry.async_start_reauth(self.hass)
            raise
        self.last_renew = result
        self.last_renew_at = dt_util.now()
        self.hass.bus.async_fire(
            EVENT_RENEWED,
            {"config_entry_id": self.config_entry.entry_id, **result.as_dict()},
        )
        # The run already read the loans; reuse them instead of another login.
        if result.loans:
            self.async_set_updated_data(LibraryData(loans=result.loans))
        else:
            self.async_update_listeners()
        return result
