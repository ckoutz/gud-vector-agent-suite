"""Household routes. Google sends the family account's browser back here
after the read-only sign-in; the signed state names the household."""

from html import escape

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from gvas.domain.owner import CalendarConnectError
from gvas.infrastructure.household_google import HouseholdGoogleConnect

_PAGE = (
    "<!doctype html><meta charset=utf-8><meta name=robots content=noindex>"
    "<meta name=viewport content='width=device-width'>"
    "<title>Counter calendar</title>"
    "<body style='font:18px system-ui;max-width:32em;margin:3em auto;padding:0 1em'>"
    "<h1>{title}</h1><p>{body}</p></body>"
)


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        _PAGE.format(title=escape(title), body=escape(body)),
        status_code=status,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def create_household_google_router(
    connect: HouseholdGoogleConnect, *, path: str = "/v1/household/google/callback"
) -> APIRouter:
    router = APIRouter()

    @router.get(path)
    async def google_callback(code: str = "", state: str = "", error: str = "") -> HTMLResponse:
        if error or not code or not state:
            return _page("Not connected", "Google sign-in was cancelled. Nothing changed.", 400)
        try:
            result = await connect.finish(code=code, state=state)
        except CalendarConnectError as refused:
            return _page("Not connected", str(refused), 400)
        if not result.found:
            return _page(
                "Not connected",
                "None of the calendars were found. Name them exactly: "
                + ", ".join(result.missing)
                + ".",
                400,
            )
        body = "Connected: " + ", ".join(result.found) + "."
        if result.missing:
            body += " Not found (name these exactly): " + ", ".join(result.missing) + "."
        body += ' Titles that make rings: "Vacation: Tahoe", "Working".'
        return _page("Counter calendar connected", body + " You can close this page.")

    return router
