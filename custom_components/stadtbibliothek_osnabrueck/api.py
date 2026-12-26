"""Client for the Axiell Arena patron portal of Stadtbibliothek Osnabrück.

This module has no Home Assistant imports, so the parsing and the
login/renew flow can be tested on their own.

The portal is a Liferay site with Apache Wicket portlets. Everything we need
is rendered on the server: the login is a plain HTML form, the loans table is
part of the overview page and renewing is a plain form POST. The form action
URLs carry a Wicket page version and a CSRF token (p_auth), so they are read
fresh from the page right before each POST.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup, Tag

_LOGGER = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://stadtbibliothek.osnabrueck.de"
START_PATH = "/startseite"
OVERVIEW_PATH = "/protected/my-account/overview"

RENEW_SUBMIT_NAME = "renewLoansSubmit"
LOAN_CHECKBOX_NAME = "loansCheckboxGroup"

_DATE_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{2,4})")
_RENEWALS_LEFT_RE = re.compile(r"Verbleibende Verlängerungen\s*(\d+)")
_PAGER_RE = re.compile(r"(\d+)\s*-\s*(\d+)\s+Medien von\s+(\d+)")
_RENEWED_COUNT_RE = re.compile(r"Folgende\s*\((\d+)\)\s*Medien wurden verlängert")
_ALL_RENEWED_RE = re.compile(r"Alle\s*\((\d+)\)\s*Medien wurden verlängert")
# "Das Passwort ist falsch", "Ungültige Ausweisnummer" and the like.
_CREDENTIALS_RE = re.compile(r"passwor|kennwort|ausweis|benutzer", re.IGNORECASE)
_REJECTED_RE = re.compile(r"falsch|ungültig|inkorrekt|nicht korrekt", re.IGNORECASE)
# Wicket 1.4 renders a Link on an <input> as an onclick that sets the location.
_LOCATION_RE = re.compile(r"location\.href\s*=\s*'([^']+)'")

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=45)
DEFAULT_RETRY_AFTER = 15 * 60
HEADERS = {
    "User-Agent": "HomeAssistant-StadtbibliothekOsnabrueck/0.1",
    "Accept-Language": "de-DE,de;q=0.9",
}


class LibraryError(Exception):
    """Base error."""


class LibraryAuthError(LibraryError):
    """The portal did not log us in.

    credentials_rejected is True only when the portal names the card number
    or password as the reason. Otherwise it may just be a short outage.
    """

    def __init__(self, message: str, credentials_rejected: bool = False) -> None:
        super().__init__(message)
        self.credentials_rejected = credentials_rejected


class LibraryConnectionError(LibraryError):
    """The portal could not be reached."""


class LibraryRateLimitError(LibraryConnectionError):
    """The portal answered 429 (too many requests)."""

    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LibraryParseError(LibraryError):
    """The page did not look as expected. Nothing was changed."""


@dataclass
class Loan:
    """One borrowed item."""

    record_id: str
    title: str
    due_date: date
    renewals_left: int | None
    renewable: bool
    renewed_today: bool
    overdue: bool
    status: str
    checkbox_value: str | None = None
    # The row's own "Verlängern" link (renews just this item).
    renew_url: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serializable form for state attributes and service responses."""
        data = asdict(self)
        data["due_date"] = self.due_date.isoformat()
        data.pop("checkbox_value", None)
        data.pop("renew_url", None)
        return data


@dataclass
class RenewResult:
    """Outcome of a renew run."""

    checked_at: str
    lead_days: int
    renewed: list[dict[str, Any]] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)
    not_renewable: list[dict[str, Any]] = field(default_factory=list)
    portal_message: str | None = None
    # How the renew was sent: "link" (each row's own button) or "form".
    method: str | None = None
    # The loans as read after the run, so callers need no extra login.
    loans: list[Loan] = field(default_factory=list, repr=False)
    # Raw pages of the run, kept for troubleshooting when something failed.
    debug_pages: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def nothing_due(self) -> bool:
        return not (self.renewed or self.failed or self.not_renewable)

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("loans", None)
        data.pop("debug_pages", None)
        data["nothing_due"] = self.nothing_due
        return data


# --------------------------------------------------------------------------
# Parsing helpers (pure functions)
# --------------------------------------------------------------------------


def parse_date(text: str) -> date | None:
    """Parse 'TT.MM.JJ' or 'TT.MM.JJJJ'."""
    match = _DATE_RE.search(text or "")
    if not match:
        return None
    day, month, year = (int(x) for x in match.groups())
    if year < 100:
        year += 2000
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _text(node: Tag | None) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def is_logged_in(html: str) -> bool:
    """The header shows 'Abmelden' only for a logged-in patron."""
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.find_all(["a", "button"]):
        if _text(link) == "Abmelden":
            return True
    return False


def find_login_form(soup: BeautifulSoup) -> Tag | None:
    password = soup.find("input", attrs={"type": "password"})
    if password is None:
        return None
    return password.find_parent("form")


def find_renew_form(soup: BeautifulSoup) -> Tag | None:
    button = soup.find("input", attrs={"name": RENEW_SUBMIT_NAME})
    if button is None:
        return None
    return button.find_parent("form")


def serialize_form(
    form: Tag,
    *,
    values: dict[str, str] | None = None,
    checked: dict[str, set[str]] | None = None,
    submitter: str | None = None,
) -> list[tuple[str, str]]:
    """Build the POST body the way a browser would.

    values:    overrides for text, password and hidden fields
    checked:   for these checkbox names, exactly these values are sent;
               other checkboxes keep their 'checked' attribute
    submitter: name of the submit button that was 'clicked'; no other
               submit button is sent
    """
    values = values or {}
    checked = checked or {}
    data: list[tuple[str, str]] = []
    for element in form.find_all(["input", "select", "textarea", "button"]):
        name = element.get("name")
        if not name:
            continue
        # The portal ships the renew button disabled and enables it with
        # JavaScript once a row is ticked, so the submitter counts anyway.
        if element.has_attr("disabled") and name != submitter:
            continue
        tag = element.name
        if tag == "input":
            kind = (element.get("type") or "text").lower()
            if kind in ("submit", "image", "button", "reset"):
                if kind == "submit" and name == submitter:
                    data.append((name, element.get("value", "")))
                continue
            if kind in ("checkbox", "radio"):
                value = element.get("value", "on")
                if name in checked:
                    if value in checked[name]:
                        data.append((name, value))
                elif element.has_attr("checked"):
                    data.append((name, value))
                continue
            if kind == "file":
                continue
            data.append((name, values.get(name, element.get("value", ""))))
        elif tag == "select":
            option = element.find("option", selected=True) or element.find("option")
            if option is not None:
                data.append((name, option.get("value", _text(option))))
        elif tag == "textarea":
            data.append((name, values.get(name, element.get_text())))
        elif tag == "button":
            if name == submitter:
                data.append((name, element.get("value", "")))
    return data


def find_row_renew_url(row: Tag) -> str | None:
    """URL behind the row's own "Verlängern" button, if it is usable."""
    for element in row.find_all(["input", "button", "a"]):
        label = element.get("value") or _text(element)
        if label.strip() != "Verlängern" or element.has_attr("disabled"):
            continue
        match = _LOCATION_RE.search(element.get("onclick") or "")
        if match:
            return match.group(1).replace("&amp;", "&")
        href = element.get("href")
        if href and not href.startswith(("#", "javascript:")):
            return href
    return None


def parse_loans(html: str) -> list[Loan]:
    """Parse the loans table on the account overview.

    Raises LibraryParseError if the table is there but incomplete, so that a
    renew run never acts on half-read data. An overview without a loans
    table means there are no loans.
    """
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="arena-renewal-table")
    if table is None:
        if find_renew_form(soup) is not None:
            raise LibraryParseError("Formular gefunden, aber keine Entleihungstabelle")
        return []

    loans: list[Loan] = []
    rows = [row for row in table.find_all("tr") if row.find("td", class_="arena-renewal-loan")]
    for row in rows:
        classes = row.get("class") or []
        # The portal mixes td and th (the checkbox cell is a th), so cells
        # are found by class only.
        loan_cell = row.find(class_="arena-renewal-loan")
        date_cell = row.find(class_="arena-renewal-date")
        status_cell = row.find(class_="arena-renewal-status")

        title = _text(loan_cell.find(class_="arena-record-title"))
        record_id = _text(loan_cell.find(class_="arena-record-id"))
        date_value = date_cell.find(class_="arena-renewal-date-value") if date_cell else None
        due = parse_date(_text(date_value) or _text(date_cell))
        if not title or due is None:
            raise LibraryParseError(f"Zeile ohne Titel oder Datum: {title or '?'}")

        status = _text(status_cell)
        left_match = _RENEWALS_LEFT_RE.search(status)
        renewals_left = int(left_match.group(1)) if left_match else None

        checkbox = row.find("input", attrs={"type": "checkbox", "name": LOAN_CHECKBOX_NAME})
        checkbox_value = checkbox.get("value") if checkbox is not None else None
        checkbox_usable = checkbox is not None and not checkbox.has_attr("disabled")

        not_renewable_text = "Nicht verlängerbar" in status
        renewable = (
            checkbox_usable
            and not not_renewable_text
            and "arena-renewal-false" not in classes
            and (renewals_left is None or renewals_left > 0)
        )

        loans.append(
            Loan(
                record_id=record_id or title,
                title=title,
                due_date=due,
                renewals_left=renewals_left,
                renewable=renewable,
                renewed_today="Heute verlängert" in status,
                overdue="arena-loan-overdue-true" in classes,
                status=status,
                checkbox_value=checkbox_value,
                renew_url=find_row_renew_url(row),
            )
        )

    # The overview pages its results. A renew only acts on the visible page,
    # so all loans must be on it.
    pager = _PAGER_RE.search(_text(soup.find(class_="arena-new-paging-current")) or "")
    if pager:
        first, last, total = (int(x) for x in pager.groups())
        if first != 1 or last != total or len(loans) != total:
            raise LibraryParseError(
                f"Nicht alle Medien auf einer Seite ({first}-{last} von {total}, "
                f"{len(loans)} gelesen). Bitte im Portal 'Anzeigen: Alle' wählen."
            )

    seen: set[str] = set()
    for loan in loans:
        if loan.checkbox_value is None:
            continue
        if loan.checkbox_value in seen:
            raise LibraryParseError("Doppelte Checkbox-Werte in der Tabelle")
        seen.add(loan.checkbox_value)
    return loans


def describe_renew_markup(html: str, response_html: str) -> str:
    """Short excerpt of what matters for the renew, for the log.

    The renew controls of the form and of the first row, no loan list.
    """
    soup = BeautifulSoup(html, "html.parser")
    lines: list[str] = []
    button = soup.find(attrs={"name": RENEW_SUBMIT_NAME})
    lines.append(f"Button: {str(button)[:600] if button is not None else 'nicht gefunden'}")
    form = button.find_parent("form") if button is not None else None
    if form is not None:
        attrs = " ".join(f'{k}="{v}"' for k, v in form.attrs.items())
        lines.append(f"Formular: <form {attrs[:800]}>")
    table = soup.find("table", class_="arena-renewal-table")
    row = None
    if table is not None:
        row = next((r for r in table.find_all("tr") if r.find("td", class_="arena-renewal-loan")), None)
    if row is not None:
        lines.append(f"Zeile: <tr class=\"{' '.join(row.get('class') or [])}\">")
        for element in row.find_all(["input", "button"]):
            lines.append(f"  Element: {str(element)[:1500]}")
    scripts = [tag.get_text() for tag in soup.find_all("script")]
    for text in scripts:
        index = text.find(RENEW_SUBMIT_NAME)
        if index < 0 and button is not None and button.get("id"):
            index = text.find(button["id"])
        if index >= 0:
            lines.append(f"Skript: {text[max(0, index - 700): index + 400]!r}")
    answer = _text(BeautifulSoup(response_html, "html.parser"))
    index = answer.find("Meine Entleihungen")
    lines.append(f"Antwort ({len(response_html)} Zeichen): {answer[max(0, index - 300): index + 500]!r}")
    return "\n".join(lines)


def extract_feedback(html: str) -> list[str]:
    """Messages the portal shows above the table (Wicket feedback, alerts)."""
    soup = BeautifulSoup(html, "html.parser")
    messages: list[str] = []
    selectors = (
        "[class*=feedbackPanel] li",
        "[class*=arena-feedback]",
        "[class*=portlet-msg]",
        ".alert-error, .alert-danger, .alert-warning, .alert-success, .alert-info",
    )
    for selector in selectors:
        for node in soup.select(selector):
            if node.find_parent("table", class_="arena-renewal-table"):
                continue
            text = _text(node)
            if text and text not in messages and not any(text in m for m in messages):
                messages.append(text)
    return messages[:10]


def credentials_rejected(messages: list[str]) -> bool:
    """Whether the portal says that card number or password are wrong."""
    return any(_CREDENTIALS_RE.search(m) and _REJECTED_RE.search(m) for m in messages)


def parse_renew_message(html: str) -> tuple[int | None, str | None]:
    """Read 'Folgende (N) Medien wurden verlängert' from the result page."""
    text = _text(BeautifulSoup(html, "html.parser"))
    for regex in (_RENEWED_COUNT_RE, _ALL_RENEWED_RE):
        match = regex.search(text)
        if match:
            return int(match.group(1)), match.group(0)
    return None, None


def select_due(loans: list[Loan], today: date, lead_days: int) -> list[Loan]:
    """Loans that are overdue or due within lead_days (today included)."""
    limit = today + timedelta(days=lead_days)
    return [loan for loan in loans if loan.due_date <= limit]


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


class LibraryClient:
    """Logs in, reads the loans and renews due items."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        card_number: str,
        password: str,
        base_url: str | None = None,
    ) -> None:
        self._session = session
        self._card_number = card_number.strip()
        self._password = password
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._lock = asyncio.Lock()

    # The portal sometimes answers a single request with 429 or 5xx and is
    # fine a few seconds later. Reading (and logging in) is retried after
    # these waits; the renew POST itself is never repeated.
    retry_delays: tuple[float, ...] = (20, 60, 120)
    max_retry_wait: float = 180

    # Pauses in seconds (min, max), so the portal sees the pace of a person
    # clicking through it, not a burst of requests. A login form that is
    # sent a split second after the page loaded looks like a bot.
    pause_page: tuple[float, float] = (2, 4)
    pause_login: tuple[float, float] = (5, 10)
    pause_renew: tuple[float, float] = (3, 6)

    async def _pause(self, bounds: tuple[float, float]) -> None:
        low, high = bounds
        if high > 0:
            await asyncio.sleep(random.uniform(low, high))

    async def _with_retry(self, func, *args):
        attempt = 0
        while True:
            try:
                return await func(*args)
            except LibraryConnectionError as err:
                if attempt >= len(self.retry_delays):
                    raise
                wait = self.retry_delays[attempt]
                if isinstance(err, LibraryRateLimitError):
                    wait = max(wait, min(err.retry_after, self.max_retry_wait))
                attempt += 1
                _LOGGER.info(
                    "Portal antwortet mit %s, neuer Versuch %s in %s s", err, attempt, wait
                )
                await asyncio.sleep(wait)

    # -- HTTP ---------------------------------------------------------------

    async def _request(
        self, method: str, url: str, headers: dict[str, str] | None = None, **kwargs: Any
    ) -> tuple[str, str]:
        try:
            async with self._session.request(
                method,
                url,
                headers={**HEADERS, **(headers or {})},
                timeout=REQUEST_TIMEOUT,
                allow_redirects=True,
                **kwargs,
            ) as response:
                if response.status == 429:
                    retry = response.headers.get("Retry-After", "")
                    retry_after = float(retry) if retry.isdigit() else DEFAULT_RETRY_AFTER
                    raise LibraryRateLimitError(f"HTTP 429 von {url}", retry_after)
                if response.status >= 500:
                    raise LibraryConnectionError(f"HTTP {response.status} von {url}")
                if response.status >= 400:
                    raise LibraryParseError(f"HTTP {response.status} von {url}")
                return await response.text(), str(response.url)
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise LibraryConnectionError(str(err)) from err

    # -- Flow -----------------------------------------------------------------

    async def _login(self) -> str:
        """Fresh login. Returns the overview HTML."""
        self._session.cookie_jar.clear()
        html, url = await self._request("GET", self._base_url + START_PATH)
        soup = BeautifulSoup(html, "html.parser")
        form = find_login_form(soup)
        if form is None:
            raise LibraryParseError("Login-Formular nicht gefunden")

        password_input = form.find("input", attrs={"type": "password"})
        text_inputs = [
            el
            for el in form.find_all("input")
            if (el.get("type") or "text").lower() == "text" and el.get("name")
        ]
        user_input = next(
            (el for el in text_inputs if "username" in el["name"].lower()),
            text_inputs[0] if text_inputs else None,
        )
        if user_input is None or not password_input.get("name"):
            raise LibraryParseError("Felder im Login-Formular nicht gefunden")

        data = serialize_form(
            form,
            values={
                user_input["name"]: self._card_number,
                password_input["name"]: self._password,
            },
        )
        action = urljoin(url, form.get("action") or url)
        await self._pause(self.pause_login)
        response_html, _ = await self._request("POST", action, data=data)

        await self._pause(self.pause_page)
        overview, _ = await self._request("GET", self._base_url + OVERVIEW_PATH)
        if not is_logged_in(overview):
            messages = extract_feedback(response_html)
            detail = f": {' | '.join(messages)}" if messages else " (ohne Meldung des Portals)"
            raise LibraryAuthError(
                f"Anmeldung fehlgeschlagen{detail}", credentials_rejected(messages)
            )
        return overview

    async def _overview(self) -> str:
        """Overview HTML, logging in only when the session has expired.

        The portal rate-limits logins (HTTP 429), so an existing session
        is reused whenever it is still valid.
        """
        html, _ = await self._request("GET", self._base_url + OVERVIEW_PATH)
        if is_logged_in(html):
            return html
        await self._pause(self.pause_page)
        return await self._login()

    async def async_validate(self) -> None:
        """Check the credentials."""
        async with self._lock:
            await self._login()

    async def async_get_loans(self) -> list[Loan]:
        async with self._lock:
            return parse_loans(await self._with_retry(self._overview))

    async def _renew_by_links(
        self, overview: str, to_renew: list[Loan], result: RenewResult
    ) -> str:
        """Click each row's own "Verlängern", one after the other.

        Every click gives a new page version, so the next link is always
        taken from the page the previous click returned.
        """
        current = overview
        messages: list[str] = []
        response_html = ""
        for index, loan in enumerate(to_renew):
            if index:
                fresh = {item.record_id: item for item in parse_loans(current)}.get(loan.record_id)
                url = fresh.renew_url if fresh is not None else None
            else:
                url = loan.renew_url
            if not url:
                messages.append(f"{loan.title}: kein Verlängern-Link")
                continue
            await self._pause(self.pause_renew)
            response_html, _ = await self._request(
                "GET", urljoin(self._base_url + OVERVIEW_PATH, url)
            )
            _, message = parse_renew_message(response_html)
            for text in [message, *extract_feedback(response_html)]:
                if text and text not in messages:
                    messages.append(text)
            if "arena-renewal-table" in response_html:
                current = response_html
            else:
                await self._pause(self.pause_page)
                current, _ = await self._with_retry(
                    self._request, "GET", self._base_url + OVERVIEW_PATH
                )
        result.portal_message = " | ".join(messages) or None
        return response_html

    async def _renew_by_form(self, overview: str, to_renew: list[Loan]) -> str:
        """Tick the rows and press "Entleihungen verlängern"."""
        soup = BeautifulSoup(overview, "html.parser")
        form = find_renew_form(soup)
        if form is None:
            raise LibraryParseError("Verlängern-Formular nicht gefunden")

        # Every value we send must belong to exactly one checkbox in this
        # very form, i.e. to the row we parsed it from.
        wanted = {loan.checkbox_value for loan in to_renew}
        if None in wanted:
            raise LibraryParseError("Zeile ohne Checkbox")
        present = [
            el.get("value")
            for el in form.find_all("input", attrs={"type": "checkbox", "name": LOAN_CHECKBOX_NAME})
        ]
        for value in wanted:
            if present.count(value) != 1:
                raise LibraryParseError(f"Checkbox {value} nicht eindeutig")

        data = serialize_form(
            form,
            checked={
                LOAN_CHECKBOX_NAME: wanted,
                f"{LOAN_CHECKBOX_NAME}:selectAll": set(),
            },
            submitter=RENEW_SUBMIT_NAME,
        )
        action = urljoin(self._base_url + OVERVIEW_PATH, form.get("action") or "")
        await self._pause(self.pause_renew)
        response_html, _ = await self._request("POST", action, data=data)
        return response_html

    async def async_renew_due(self, today: date, lead_days: int) -> RenewResult:
        """Renew everything overdue or due within lead_days, then verify."""
        async with self._lock:
            result = RenewResult(checked_at=today.isoformat(), lead_days=lead_days)
            overview = await self._with_retry(self._overview)
            loans = parse_loans(overview)
            result.loans = loans
            due = select_due(loans, today, lead_days)

            to_renew = [
                loan for loan in due if loan.renewable and (loan.renew_url or loan.checkbox_value)
            ]
            result.not_renewable = [
                loan.as_dict() for loan in due if loan not in to_renew
            ]
            if not to_renew:
                return result

            overview_url = self._base_url + OVERVIEW_PATH
            if all(loan.renew_url for loan in to_renew):
                result.method = "link"
                response_html = await self._renew_by_links(overview, to_renew, result)
            else:
                result.method = "form"
                response_html = await self._renew_by_form(overview, to_renew)
                _, renew_message = parse_renew_message(response_html)
                feedback = extract_feedback(response_html)
                result.portal_message = renew_message or (" | ".join(feedback) or None)
            result.debug_pages = {"overview": overview, "renew_response": response_html}

            # Verify against a fresh overview.
            await self._pause(self.pause_page)
            after, _ = await self._with_retry(self._request, "GET", overview_url)
            result.debug_pages["overview_after"] = after
            after_loans = parse_loans(after)
            result.loans = after_loans
            after_by_id = {loan.record_id: loan for loan in after_loans}
            for loan in to_renew:
                new = after_by_id.get(loan.record_id)
                if new is not None and new.due_date > loan.due_date:
                    # State after the renew ("Heute verlängert"). Right after
                    # a renew the portal shows no count, so it is the count
                    # before minus one.
                    entry = new.as_dict()
                    entry["old_due_date"] = loan.due_date.isoformat()
                    if new.renewals_left is None and loan.renewals_left is not None:
                        entry["renewals_left"] = max(loan.renewals_left - 1, 0)
                    entry["last_renewal_used"] = entry["renewals_left"] == 0
                    result.renewed.append(entry)
                else:
                    entry = loan.as_dict()
                    entry["reason"] = new.status if new is not None else "nicht mehr in der Liste"
                    result.failed.append(entry)
            if result.failed:
                _LOGGER.warning(
                    "Verlängerung ohne Wirkung für %s (Weg: %s, Meldung des Portals: %s)",
                    ", ".join(entry["title"] for entry in result.failed),
                    result.method,
                    result.portal_message or "keine",
                )
                _LOGGER.warning(
                    "Diagnose zum Verlängern:\n%s",
                    describe_renew_markup(overview, response_html),
                )
            else:
                result.debug_pages = {}
            _LOGGER.info(
                "Verlängert: %s, fehlgeschlagen: %s, nicht verlängerbar: %s",
                len(result.renewed),
                len(result.failed),
                len(result.not_renewable),
            )
            return result
