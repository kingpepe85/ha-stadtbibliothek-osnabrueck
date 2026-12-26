"""A small fake of the Arena portal, modeled on the real page structure."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from aiohttp import web

CARD = "1234567"
PASSWORD = "01.02.1985"


@dataclass
class FakeLoan:
    record_id: str
    title: str
    due: date
    left: int  # remaining renewals
    renewed_today: bool = False
    reserved: bool = False  # someone placed a hold: renewal is refused


@dataclass
class PortalState:
    loans: list[FakeLoan]
    sessions: set[str] = field(default_factory=set)
    version: int = 0
    renew_posts: list[list[tuple[str, str]]] = field(default_factory=list)
    hide_pager_total: bool = False
    login_posts: int = 0
    max_logins: int | None = None  # more login POSTs than this get HTTP 429
    flaky_logins: int = 0  # the next N login POSTs get HTTP 429, later ones work
    ignored_logins: int = 0  # the next N logins are refused without a reason
    login_message: str = ""  # shown when card number or password are wrong
    # Like the real portal: every row has its own "Verlängern" link and the
    # form's renew button is shipped disabled. False: no row links, and an
    # enabled renew button.
    row_links: bool = True
    renew_gets: list[str] = field(default_factory=list)


HEADER_IN = '<header><a href="/logout">Abmelden</a></header>'
HEADER_OUT = '<header><button>Anmelden</button></header>'

LOGIN_FORM = """
<div role="dialog"><form id="id__patronLogin__WAR__arenaportlet____3" method="post"
  action="/startseite?p_p_id=patronLogin&amp;p_p_lifecycle=1&amp;_patronLogin__wu=./wicket/page?{v}&amp;p_auth=abc">
  <input type="hidden" name="id__patronLogin__WAR__arenaportlet____3_hf_0" value="">
  <input type="text" name="openTextUsernameContainer:openTextUsername" value="">
  <input type="password" name="textPassword" value="">
  <button type="submit">Anmelden</button>
</form></div>
"""


def renew_button(i: int, loan: FakeLoan, state: PortalState | None) -> str:
    if state is None or not state.row_links:
        return '<input type="submit" value="Verlängern">'
    if loan.left <= 0 or loan.renewed_today:
        return '<input type="button" disabled="disabled" value="Verlängern">'
    url = (f"/protected/my-account/overview?p_p_id=loansWicket_WAR_arenaportlet&amp;p_p_lifecycle=1"
           f"&amp;_loansWicket_WAR_arenaportlet__wu=%2FloansWicket%2F%3Fwicket%3Ainterface%3D"
           f"{state.version}%3AloansTable%3A{i}%3ArenewLink%3A%3AILinkListener%3A%3A&amp;p_auth=xyz")
    return ('<input type="button" value="Verlängern" onclick="var win = this.ownerDocument.defaultView '
            "|| this.ownerDocument.parentWindow; if (win == window) { window.location.href='"
            f"{url}'; }};return false\">")


def fmt(d: date) -> str:
    return d.strftime("%d.%m.%y")


def row(i: int, loan: FakeLoan, state: PortalState | None = None) -> str:
    renewable = loan.left > 0 and not loan.renewed_today
    if loan.renewed_today:
        status = ('<span class="arena-alert">Nicht verlängerbar</span>'
                  '<span class="arena-loan-status-message">Heute verlängert</span>')
    elif loan.left > 0:
        status = (f'<span class="arena-renewal-status-message">Verbleibende Verlängerungen {loan.left}</span>'
                  '<span class="arena-renewal-status-charge"></span>')
    else:
        status = ('<span class="arena-alert">Nicht verlängerbar</span>'
                  '<span class="arena-loan-status-message">Die zulässige Anzahl an Verlängerungen ist erreicht</span>')
    overdue = "true" if loan.due < date.today() else "false"
    return f"""
<tr class="arena-renewal-{str(renewable).lower()} arena-loan-overdue-{overdue} arena-loan-hide-row">
  <th class="arena-renewal-checkbox"><span class="visuallyhidden">Kontrollkästchen aktivieren {loan.title}</span>
    <input type="checkbox" class="wicket-id" name="loansCheckboxGroup" value="check{i}"></th>
  <td class="arena-renewal-loan">
    <span class="arena-record-id">{loan.record_id}</span>
    <div class="arena-record-details"><div class="arena-record-title"><a href="#"><span>{loan.title}</span></a></div>
    <div class="arena-record-media"><span class="arena-field">Medienart</span><span class="arena-value">Buch</span></div></div>
    <div class="arena-renewal-extras"><div class="arena-renewal-branch"><span class="arena-field">Abholungsort:</span>
    <span class="arena-value">Stadtbibliothek am Markt (21.11.26)</span></div></div>
  </td>
  <td class="arena-renewal-date"><span class="arena-renewal-date-value">{fmt(loan.due)}</span></td>
  <td class="arena-renewal-status">{status}{renew_button(i, loan, state)}</td>
</tr>"""


def overview_html(state: PortalState) -> str:
    n = len(state.loans)
    shown = n - 1 if state.hide_pager_total and n else n
    rows = "".join(row(i, loan, state) for i, loan in enumerate(state.loans))
    disabled = ' disabled="disabled"' if state.row_links else ""
    return f"""<html><body>{HEADER_IN}
<form method="post" action="/protected/my-account/overview?p_p_id=loansWicket&amp;p_p_lifecycle=1&amp;_loansWicket__wu=./wicket/page?{state.version}&amp;p_auth=xyz">
  <input type="hidden" name="id__loansWicket__WAR__arenaportlet____1be_hf_0" value="">
  <select name="loansSortBySelect"><option value="RENEWAL" selected="selected">Status</option><option value="DATE">Datum</option></select>
  <input type="submit" name="renewLoansSubmit" id="id__loansWicket__WAR__arenaportlet____d0"{disabled} value="Entleihungen verlängern">
  <input type="button" value="Drucken">
  <span class="arena-new-paging-current">1-{shown} Medien von {n}</span>
  <table class="table arena-renewal-table">
    <thead><tr><th class="arena-renewal-checkbox"><input type="checkbox" name="loansCheckboxGroup:selectAll" value="on">Alle auswählen</th>
    <th class="arena-renewal-loan">Entleihung</th><th class="arena-renewal-date">Rückgabedatum</th><th class="arena-renewal-status">Status</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
  <select name="viewResultPerItem"><option value="0" selected="selected">Alle</option></select>
</form></body></html>"""


def make_app(state: PortalState) -> web.Application:
    def logged_in(request: web.Request) -> bool:
        return request.cookies.get("JSESSIONID") in state.sessions

    async def start(request: web.Request) -> web.Response:
        state.version += 1
        if logged_in(request):
            return web.Response(text=f"<html><body>{HEADER_IN}</body></html>", content_type="text/html")
        resp = web.Response(
            text=f"<html><body>{HEADER_OUT}{LOGIN_FORM.format(v=state.version)}</body></html>",
            content_type="text/html",
        )
        resp.set_cookie("JSESSIONID", f"s{state.version}")
        return resp

    async def start_post(request: web.Request) -> web.Response:
        state.login_posts += 1
        if state.max_logins is not None and state.login_posts > state.max_logins:
            raise web.HTTPTooManyRequests(headers={"Retry-After": "600"})
        if state.flaky_logins > 0:
            state.flaky_logins -= 1
            raise web.HTTPTooManyRequests()
        if state.ignored_logins > 0:
            state.ignored_logins -= 1
            raise web.HTTPFound("/startseite")
        data = await request.post()
        sid = request.cookies.get("JSESSIONID")
        if (data.get("openTextUsernameContainer:openTextUsername") == CARD
                and data.get("textPassword") == PASSWORD
                and "id__patronLogin__WAR__arenaportlet____3_hf_0" in data
                and request.query.get("p_auth") == "abc"):
            state.sessions.add(sid)
        elif state.login_message:
            panel = f'<ul class="feedbackPanel"><li>{state.login_message}</li></ul>'
            return web.Response(text=f"<html><body>{HEADER_OUT}{panel}</body></html>",
                                content_type="text/html")
        raise web.HTTPFound("/startseite")

    async def overview(request: web.Request) -> web.Response:
        if not logged_in(request):
            return web.Response(text=f"<html><body>{HEADER_OUT}{LOGIN_FORM.format(v=0)}</body></html>",
                                content_type="text/html")
        message = ""
        wu = request.query.get("_loansWicket_WAR_arenaportlet__wu")
        if wu:
            state.renew_gets.append(wu)
            # wicket:interface=<version>:loansTable:<row>:renewLink::ILinkListener::
            version, _, index = wu.split("=", 1)[1].split(":")[:3]
            if request.query.get("p_auth") != "xyz":
                raise web.HTTPForbidden()
            if int(version) == state.version:  # older page versions have expired
                loan = state.loans[int(index)]
                if loan.left > 0 and not loan.reserved and not loan.renewed_today:
                    loan.due = date.today() + timedelta(days=24)
                    loan.left -= 1
                    loan.renewed_today = True
                    message = "<div>Folgende (1) Medien wurden verlängert.</div>"
                else:
                    message = f'<ul class="feedbackPanel"><li class="feedbackPanelERROR">{loan.title}: Vorgemerkt</li></ul>'
        state.version += 1
        html = overview_html(state).replace("<form", message + "<form", 1)
        return web.Response(text=html, content_type="text/html")

    async def overview_post(request: web.Request) -> web.Response:
        if not logged_in(request) or request.query.get("p_auth") != "xyz":
            raise web.HTTPForbidden()
        data = await request.post()
        state.renew_posts.append(list(data.items()))
        if "renewLoansSubmit" not in data:
            raise web.HTTPBadRequest()
        picked = {int(v[5:]) for k, v in data.items() if k == "loansCheckboxGroup"}
        renewed = []
        for i in sorted(picked):
            loan = state.loans[i]
            if loan.left > 0 and not loan.reserved and not loan.renewed_today:
                loan.due = date.today() + timedelta(days=24)
                loan.left -= 1
                loan.renewed_today = True
                renewed.append(loan)
        refused = [state.loans[i] for i in sorted(picked) if state.loans[i] not in renewed]
        feedback = "".join(
            f'<li class="feedbackPanelERROR"><span>{loan.title}: Vorgemerkt</span></li>'
            for loan in refused
        )
        panel = (f'<div><ul class="feedbackPanel">{feedback}</ul>'
                 f"<div>Folgende ({len(renewed)}) Medien wurden verlängert. "
                 "Hier klicken, um nach unten zu scrollen.</div></div>")
        body = f"<html><body>{HEADER_IN}{panel}</body></html>"
        return web.Response(text=body, content_type="text/html")

    app = web.Application()
    app.router.add_get("/startseite", start)
    app.router.add_post("/startseite", start_post)
    app.router.add_get("/protected/my-account/overview", overview)
    app.router.add_post("/protected/my-account/overview", overview_post)
    return app
