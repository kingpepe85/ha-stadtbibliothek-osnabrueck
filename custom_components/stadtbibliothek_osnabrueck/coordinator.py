"""Data update coordinator."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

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
# The portal sometimes refuses a login although the password is right. Only
# this many refusals in a row count as a wrong password.
MAX_LOGIN_FAILURES = 3
DEBUG_DIR = "stadtbibliothek_osnabrueck_debug"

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

    # Kept outside the coordinator: every setup retry creates a new one.
    @property
    def _login_failures(self) -> dict[str, int]:
        return self.hass.data.setdefault(DOMAIN, {})

    def _needs_reauth(self, err: LibraryAuthError) -> bool:
        """Count a refused login; True once the password must be wrong."""
        entry_id = self.config_entry.entry_id
        failures = self._login_failures.get(entry_id, 0) + 1
        if err.credentials_rejected or failures >= MAX_LOGIN_FAILURES:
            self._login_failures.pop(entry_id, None)
            return True
        self._login_failures[entry_id] = failures
        return False

    def _login_ok(self) -> None:
        self._login_failures.pop(self.config_entry.entry_id, None)

    async def _async_update_data(self) -> LibraryData:
        try:
            loans = await self.client.async_get_loans()
        except LibraryAuthError as err:
            if self._needs_reauth(err):
                raise ConfigEntryAuthFailed(str(err)) from err
            raise UpdateFailed(str(err), retry_after=RETRY_AFTER_ERROR) from err
        except LibraryRateLimitError as err:
            raise UpdateFailed(str(err), retry_after=err.retry_after) from err
        except LibraryError as err:
            raise UpdateFailed(str(err), retry_after=RETRY_AFTER_ERROR) from err
        self._login_ok()
        return LibraryData(loans=loans)

    async def async_renew_due(self, lead_days: int | None = None) -> RenewResult:
        """Renew due loans, refresh the entities and fire an event."""
        days = self.lead_days if lead_days is None else lead_days
        try:
            result = await self.client.async_renew_due(dt_util.now().date(), days)
        except LibraryAuthError as err:
            if self._needs_reauth(err):
                self.config_entry.async_start_reauth(self.hass)
            raise
        self._login_ok()
        if result.failed and result.debug_pages:
            await self._async_save_debug_pages(result.debug_pages)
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

    async def _async_save_debug_pages(self, pages: dict[str, str]) -> None:
        """Keep the portal's pages of a failed run for troubleshooting.

        They contain the loans and the patron's name, so they stay in the
        Home Assistant config folder and are overwritten by the next failure.
        """
        folder = Path(self.hass.config.path(DEBUG_DIR))
        stamp = dt_util.now().strftime("%Y%m%d-%H%M%S")

        def _write() -> None:
            folder.mkdir(exist_ok=True)
            for old in folder.glob("*.html"):
                old.unlink()
            for name, html in pages.items():
                (folder / f"{stamp}_{name}.html").write_text(html, encoding="utf-8")

        try:
            await self.hass.async_add_executor_job(_write)
        except OSError as err:
            _LOGGER.warning("Diagnose-Seiten nicht gespeichert: %s", err)
            return
        _LOGGER.warning("Portal-Seiten des fehlgeschlagenen Laufs gespeichert in %s", folder)
