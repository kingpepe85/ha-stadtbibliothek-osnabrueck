"""Home Assistant tests: config flow, entities, button and service.

Run with pytest-homeassistant-custom-component:
    pytest tests/ha -p pytest_homeassistant_custom_component
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestServer

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

sys.path.insert(0, str(Path(__file__).parents[1]))
from fake_portal import CARD, PASSWORD, FakeLoan, PortalState, make_app  # noqa: E402

from custom_components.stadtbibliothek_osnabrueck.const import (  # noqa: E402
    CONF_CARD_NUMBER,
    DOMAIN,
)

TODAY = date.today()


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def portal(socket_enabled):
    state = PortalState(
        [
            FakeLoan("id-a", "A bis Z", TODAY + timedelta(days=2), 4),
            FakeLoan("id-b", "Reiselieder", TODAY + timedelta(days=30), 0),
            FakeLoan("id-c", "Hugo", TODAY + timedelta(days=11), 2),
        ]
    )
    server = TestServer(make_app(state), host="localhost")
    await server.start_server()
    base = f"http://localhost:{server.port}"
    with (
        patch("custom_components.stadtbibliothek_osnabrueck.api.DEFAULT_BASE_URL", base),
        patch("custom_components.stadtbibliothek_osnabrueck.api.LibraryClient.retry_delays", ()),
        patch("custom_components.stadtbibliothek_osnabrueck.api.LibraryClient.pause_page", (0, 0)),
        patch("custom_components.stadtbibliothek_osnabrueck.api.LibraryClient.pause_login", (0, 0)),
        patch("custom_components.stadtbibliothek_osnabrueck.api.LibraryClient.pause_renew", (0, 0)),
    ):
        yield state
    await server.close()


async def _setup(hass: HomeAssistant) -> config_entries.ConfigEntry:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CARD_NUMBER: CARD, CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    return result["result"]


async def test_flow_invalid_auth(hass: HomeAssistant, portal) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CARD_NUMBER: CARD, CONF_PASSWORD: "falsch"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_entities_and_renew(hass: HomeAssistant, portal) -> None:
    entry = await _setup(hass)
    assert entry.state is config_entries.ConfigEntryState.LOADED

    states = {s.entity_id: s for s in hass.states.async_all()}
    loans = next(s for e, s in states.items() if e.startswith("sensor.") and e.endswith("_loans"))
    assert loans.state == "3"
    due = next(s for e, s in states.items() if e == "sensor.stadtbibliothek_osnabruck_due_items")
    assert due.state == "1"
    nxt = next(s for e, s in states.items() if e.endswith("_next_due_date"))
    assert nxt.state == (TODAY + timedelta(days=2)).isoformat()

    events = []
    hass.bus.async_listen(f"{DOMAIN}_renewed", lambda e: events.append(e))
    response = await hass.services.async_call(
        DOMAIN, "renew_due", {}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    assert [item["record_id"] for item in response["renewed"]] == ["id-a"]
    assert len(events) == 1

    button = next(e for e in states if e.startswith("button.") and e.endswith("_renew_due_items"))
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await hass.async_block_till_done()
    # Second run: nothing due any more, nothing clicked.
    assert len(portal.renew_gets) == 1 and portal.renew_posts == []
    # Flow check, setup and both runs: one login for the flow, one for the entry.
    assert portal.login_posts == 2
    assert hass.states.get("sensor.stadtbibliothek_osnabruck_loans").state == "3"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_entities_keep_last_data_on_error(hass: HomeAssistant, portal) -> None:
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    portal.sessions.clear()          # session expired ...
    portal.max_logins = portal.login_posts  # ... and the portal refuses new logins
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success is False
    state = hass.states.get("sensor.stadtbibliothek_osnabruck_loans")
    assert state.state == "3"


async def test_failed_renew_saves_debug_pages(hass: HomeAssistant, portal) -> None:
    portal.loans[0].reserved = True
    entry = await _setup(hass)
    response = await hass.services.async_call(
        DOMAIN, "renew_due", {}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    assert [item["record_id"] for item in response["failed"]] == ["id-a"]
    folder = Path(hass.config.path("stadtbibliothek_osnabrueck_debug"))
    names = sorted(p.name.split("_", 1)[1] for p in folder.glob("*.html"))
    assert names == ["overview.html", "overview_after.html", "renew_response.html"]
    assert await hass.config_entries.async_unload(entry.entry_id)


def _reauth_flows(hass: HomeAssistant) -> list:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_REAUTH
    ]


async def _refused_refresh(hass: HomeAssistant, portal, coordinator) -> None:
    portal.sessions.clear()
    portal.ignored_logins = 1
    await coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_single_refused_login_recovers(hass: HomeAssistant, portal) -> None:
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    # Never three in a row: each success starts the count again.
    for _ in range(2):
        for _ in range(2):
            await _refused_refresh(hass, portal, coordinator)
            assert coordinator.last_update_success is False
            assert not _reauth_flows(hass)
        # The next poll is scheduled, half an hour ahead.
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=31))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert coordinator.last_update_success is True
    assert not _reauth_flows(hass)


async def test_three_refused_logins_ask_for_password(hass: HomeAssistant, portal) -> None:
    entry = await _setup(hass)
    for expected in (0, 0, 1):
        await _refused_refresh(hass, portal, entry.runtime_data)
        assert len(_reauth_flows(hass)) == expected


async def test_named_wrong_password_asks_at_once(hass: HomeAssistant, portal) -> None:
    entry = await _setup(hass)
    portal.sessions.clear()
    portal.login_message = "Das eingegebene Passwort ist falsch."
    entry.runtime_data.client._password = "falsch"
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(_reauth_flows(hass)) == 1


async def test_refused_logins_count_across_setup_retries(hass: HomeAssistant, portal) -> None:
    entry = await _setup(hass)
    portal.ignored_logins = 3
    for expected in (0, 0, 1):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert len(_reauth_flows(hass)) == expected
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR


async def test_refused_login_while_renewing(hass: HomeAssistant, portal) -> None:
    await _setup(hass)
    for expected in (0, 0, 1):
        portal.sessions.clear()
        portal.ignored_logins = 1
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                DOMAIN, "renew_due", {}, blocking=True, return_response=True
            )
        await hass.async_block_till_done()
        assert len(_reauth_flows(hass)) == expected
