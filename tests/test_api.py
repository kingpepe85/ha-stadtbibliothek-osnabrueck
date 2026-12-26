"""Tests for the portal client (no Home Assistant needed)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))

# Load api.py directly so the tests do not import Home Assistant.
_spec = importlib.util.spec_from_file_location(
    "library_api", ROOT / "custom_components/stadtbibliothek_osnabrueck/api.py"
)
api = importlib.util.module_from_spec(_spec)
sys.modules["library_api"] = api
_spec.loader.exec_module(api)

from fake_portal import CARD, PASSWORD, FakeLoan, PortalState, make_app, overview_html  # noqa: E402

TODAY = date.today()


def d(days: int) -> date:
    return TODAY + timedelta(days=days)


def sample_loans() -> list[FakeLoan]:
    return [
        FakeLoan("id-hugo", "Hugo, der Fisch", d(11), 2),
        FakeLoan("id-abc", "A bis Z", d(2), 4),
        FakeLoan("id-schnee", "Der Schneemann", d(2), 1),
        FakeLoan("id-ueber", "Überfälliges Buch", d(-1), 3),
        FakeLoan("id-reise", "Reiselieder", d(1), 0),
        FakeLoan("id-vorm", "Vorgemerkt", d(3), 2, reserved=True),
        FakeLoan("id-spaet", "Mama Muh", d(4), 2),
    ]


# -- pure parsing ------------------------------------------------------------

def test_parse_date():
    assert api.parse_date("12.12.26") == date(2026, 12, 12)
    assert api.parse_date("x 03.01.2027 y") == date(2027, 1, 3)
    assert api.parse_date("kein Datum") is None


def test_parse_loans_fields():
    loans = api.parse_loans(overview_html(PortalState(sample_loans())))
    assert len(loans) == 7
    by_id = {loan.record_id: loan for loan in loans}
    assert by_id["id-hugo"].title == "Hugo, der Fisch"
    assert by_id["id-hugo"].renewals_left == 2
    assert by_id["id-hugo"].checkbox_value == "check0"
    assert by_id["id-reise"].renewable is False
    assert by_id["id-ueber"].overdue is True
    assert by_id["id-abc"].due_date == d(2)


def test_parse_loans_refuses_partial_page():
    state = PortalState(sample_loans(), hide_pager_total=True)
    with pytest.raises(api.LibraryParseError):
        api.parse_loans(overview_html(state))


def test_no_loans_table_means_no_loans():
    assert api.parse_loans("<html><body><a>Abmelden</a></body></html>") == []


def test_select_due_includes_boundary_and_overdue():
    loans = api.parse_loans(overview_html(PortalState(sample_loans())))
    due = {loan.record_id for loan in api.select_due(loans, TODAY, 3)}
    assert due == {"id-abc", "id-schnee", "id-ueber", "id-reise", "id-vorm"}


def test_renew_message():
    assert api.parse_renew_message("<p>Folgende (11) Medien wurden verlängert.</p>")[0] == 11
    assert api.parse_renew_message("<p>Alle (3) Medien wurden verlängert</p>")[0] == 3
    assert api.parse_renew_message("<p>nichts</p>") == (None, None)


# -- full flow against the fake portal ---------------------------------------

async def _client(state: PortalState, password: str = PASSWORD):
    server = TestServer(make_app(state))
    await server.start_server()
    session = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
    client = api.LibraryClient(session, CARD, password, base_url=str(server.make_url("")))
    client.pause_page = client.pause_login = client.pause_renew = (0, 0)
    return server, session, client


async def test_login_and_read():
    state = PortalState(sample_loans())
    server, session, client = await _client(state)
    try:
        loans = await client.async_get_loans()
        assert len(loans) == 7
    finally:
        await session.close()
        await server.close()


async def test_wrong_password():
    state = PortalState(sample_loans())
    server, session, client = await _client(state, password="falsch")
    try:
        with pytest.raises(api.LibraryAuthError):
            await client.async_validate()
    finally:
        await session.close()
        await server.close()


async def test_renew_due():
    state = PortalState(sample_loans())
    server, session, client = await _client(state)
    try:
        result = await client.async_renew_due(TODAY, 3)
    finally:
        await session.close()
        await server.close()

    # Each due row's own "Verlängern" was clicked once, each time on the
    # page the previous click returned (older page versions expire).
    assert result.method == "link"
    assert state.renew_posts == []
    rows = [wu.split("loansTable:")[1].split(":")[0] for wu in state.renew_gets]
    assert rows == ["1", "2", "3", "5"]

    renewed = {item["record_id"]: item for item in result.renewed}
    assert set(renewed) == {"id-abc", "id-schnee", "id-ueber"}
    assert renewed["id-schnee"]["last_renewal_used"] is True
    assert renewed["id-abc"]["last_renewal_used"] is False
    # The portal shows "Heute verlängert" without a count: count before minus one.
    assert renewed["id-abc"]["renewals_left"] == 3
    assert renewed["id-schnee"]["renewals_left"] == 0
    assert renewed["id-abc"]["renewed_today"] is True
    assert renewed["id-abc"]["due_date"] == (TODAY + timedelta(days=24)).isoformat()
    assert renewed["id-abc"]["old_due_date"] == d(2).isoformat()
    assert "Heute verlängert" in renewed["id-abc"]["status"]
    assert [item["record_id"] for item in result.failed] == ["id-vorm"]
    assert [item["record_id"] for item in result.not_renewable] == ["id-reise"]
    assert "Folgende (1) Medien wurden verlängert" in result.portal_message
    assert "Vorgemerkt: Vorgemerkt" in result.portal_message
    # Mama Muh (due in 4 days) and Hugo stay untouched.
    assert state.loans[6].due == d(4) and state.loans[0].due == d(11)


async def test_renew_by_form_without_row_links():
    state = PortalState(sample_loans(), row_links=False)
    server, session, client = await _client(state)
    try:
        result = await client.async_renew_due(TODAY, 3)
    finally:
        await session.close()
        await server.close()
    assert result.method == "form"
    post = state.renew_posts[0]
    sent = sorted(v for k, v in post if k == "loansCheckboxGroup")
    assert sent == ["check1", "check2", "check3", "check5"]
    assert ("renewLoansSubmit", "Entleihungen verlängern") in post
    assert not any(k == "loansCheckboxGroup:selectAll" for k, _ in post)
    assert ("loansSortBySelect", "RENEWAL") in post
    assert {item["record_id"] for item in result.renewed} == {"id-abc", "id-schnee", "id-ueber"}
    assert result.portal_message.startswith("Folgende (3)")


def test_row_renew_url():
    loans = api.parse_loans(overview_html(PortalState(sample_loans())))
    by_id = {loan.record_id: loan for loan in loans}
    url = by_id["id-abc"].renew_url
    assert url.startswith("/protected/my-account/overview?p_p_id=loansWicket_WAR_arenaportlet&p_p_lifecycle=1&")
    assert "&amp;" not in url
    assert by_id["id-reise"].renew_url is None  # button disabled
    assert "renew_url" not in by_id["id-abc"].as_dict()


def test_disabled_submitter_is_sent():
    form = api.BeautifulSoup(
        '<form><input type="submit" name="go" value="Los" disabled="disabled">'
        '<input type="text" name="t" value="x" disabled="disabled"></form>',
        "html.parser",
    ).form
    assert api.serialize_form(form, submitter="go") == [("go", "Los")]


async def test_failed_renew_keeps_debug_pages(caplog):
    state = PortalState([FakeLoan("id-vorm", "Vorgemerkt", d(0), 2, reserved=True)])
    server, session, client = await _client(state)
    try:
        result = await client.async_renew_due(TODAY, 0)
    finally:
        await session.close()
        await server.close()
    assert [item["record_id"] for item in result.failed] == ["id-vorm"]
    assert set(result.debug_pages) == {"overview", "renew_response", "overview_after"}
    assert "debug_pages" not in result.as_dict()
    assert "Verlängerung ohne Wirkung für Vorgemerkt" in caplog.text
    assert "window.location.href" in caplog.text  # the row's button is in the diagnosis


async def test_nothing_due_sends_nothing():
    state = PortalState([FakeLoan("id-x", "Später", d(10), 2)])
    server, session, client = await _client(state)
    try:
        result = await client.async_renew_due(TODAY, 3)
    finally:
        await session.close()
        await server.close()
    assert result.nothing_due
    assert state.renew_posts == []


async def test_session_is_reused():
    state = PortalState(sample_loans())
    server, session, client = await _client(state)
    try:
        await client.async_get_loans()
        await client.async_get_loans()
        result = await client.async_renew_due(TODAY, 3)
    finally:
        await session.close()
        await server.close()
    assert state.login_posts == 1
    assert len(result.loans) == 7
    assert "loans" not in result.as_dict()


async def test_rate_limit():
    state = PortalState(sample_loans(), max_logins=0)
    server, session, client = await _client(state)
    client.retry_delays = ()
    try:
        with pytest.raises(api.LibraryRateLimitError) as info:
            await client.async_get_loans()
    finally:
        await session.close()
        await server.close()
    assert info.value.retry_after == 600


async def test_transient_429_is_retried():
    state = PortalState(sample_loans(), flaky_logins=2)
    server, session, client = await _client(state)
    client.retry_delays = (0, 0, 0)
    client.max_retry_wait = 0
    try:
        result = await client.async_renew_due(TODAY, 3)
    finally:
        await session.close()
        await server.close()
    assert state.login_posts == 3
    assert {item["record_id"] for item in result.renewed} == {"id-abc", "id-schnee", "id-ueber"}
    assert len(state.renew_gets) == 4


async def test_gives_up_after_retries():
    state = PortalState(sample_loans(), flaky_logins=10)
    server, session, client = await _client(state)
    client.retry_delays = (0, 0)
    client.max_retry_wait = 0
    try:
        with pytest.raises(api.LibraryRateLimitError):
            await client.async_renew_due(TODAY, 3)
    finally:
        await session.close()
        await server.close()
    assert state.login_posts == 3
    assert state.renew_posts == [] and state.renew_gets == []


async def test_pauses_between_requests(monkeypatch):
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    state = PortalState(sample_loans())
    server, session, client = await _client(state)
    client.pause_page, client.pause_login, client.pause_renew = (2, 4), (5, 10), (3, 6)
    monkeypatch.setattr(api.asyncio, "sleep", fake_sleep)
    try:
        await client.async_renew_due(TODAY, 3)
    finally:
        monkeypatch.undo()
        await session.close()
        await server.close()
    # before login, before sending the login form, after login, before each
    # of the 4 row clicks, before verify
    assert len(waits) == 8
    assert 5 <= waits[1] <= 10
    assert all(3 <= w <= 6 for w in waits[3:7])
    assert all(w >= 2 for w in waits)


@pytest.mark.parametrize(
    ("message", "rejected"),
    [
        ("", False),
        ("Es ist ein Fehler aufgetreten", False),
        ("Das eingegebene Passwort ist falsch.", True),
    ],
)
async def test_refused_login_reason(message, rejected):
    state = PortalState(sample_loans(), login_message=message)
    server, session, client = await _client(state, password="falsch")
    try:
        with pytest.raises(api.LibraryAuthError) as err:
            await client.async_get_loans()
        assert err.value.credentials_rejected is rejected
        assert message in str(err.value)
    finally:
        await session.close()
        await server.close()
