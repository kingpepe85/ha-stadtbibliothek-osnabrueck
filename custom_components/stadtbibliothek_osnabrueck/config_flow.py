"""Config flow."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import LibraryAuthError, LibraryClient, LibraryConnectionError, LibraryError
from .const import CONF_CARD_NUMBER, CONF_LEAD_DAYS, DEFAULT_LEAD_DAYS, DOMAIN

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CARD_NUMBER): TextSelector(),
        vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
    }
)


class LibraryConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a library account."""

    VERSION = 1

    async def _validate(self, card_number: str, password: str) -> str | None:
        # A private session: the client clears its cookie jar before each login.
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar()) as session:
            client = LibraryClient(session, card_number, password)
            try:
                await client.async_validate()
            except LibraryAuthError:
                return "invalid_auth"
            except LibraryConnectionError:
                return "cannot_connect"
            except LibraryError:
                return "unknown"
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            card = user_input[CONF_CARD_NUMBER].strip()
            await self.async_set_unique_id(card)
            self._abort_if_unique_id_configured()
            error = await self._validate(card, user_input[CONF_PASSWORD])
            if error is None:
                return self.async_create_entry(
                    title=f"Ausweis {card}",
                    data={CONF_CARD_NUMBER: card, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                    options={CONF_LEAD_DAYS: DEFAULT_LEAD_DAYS},
                )
            errors["base"] = error
        return self.async_show_form(step_id="user", data_schema=USER_SCHEMA, errors=errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            error = await self._validate(entry.data[CONF_CARD_NUMBER], user_input[CONF_PASSWORD])
            if error is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            description_placeholders={"card_number": entry.data[CONF_CARD_NUMBER]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return LibraryOptionsFlow()


class LibraryOptionsFlow(OptionsFlow):
    """Lead time for 'due'."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_LEAD_DAYS: int(user_input[CONF_LEAD_DAYS])}
            )
        current = self.config_entry.options.get(CONF_LEAD_DAYS, DEFAULT_LEAD_DAYS)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_LEAD_DAYS, default=current): NumberSelector(
                        NumberSelectorConfig(min=0, max=14, step=1, mode=NumberSelectorMode.BOX)
                    )
                }
            ),
        )
