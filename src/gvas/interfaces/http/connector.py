"""Oma's read-only connector, served as a remote MCP server with its own
OAuth sign-in (one per assistant). Mounted only when
``GVAS_HOUSEHOLD_CONNECTOR_ENABLED`` is on."""

import html
import json
import time
from collections import deque
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from gvas.scheduling.household.connector import CHORES, SHOPPING, HouseholdConnector, Reader

_NO_STORE = {"Cache-Control": "no-store"}
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
SCOPE = "oma.read"
TOOLS = {
    CHORES: {
        "name": "oma_chores",
        "title": "Household chores",
        "description": "The household's open shared chores and to-dos, one per line, "
        "with whose it is and any due date. Read only.",
    },
    SHOPPING: {
        "name": "oma_shopping_list",
        "title": "Shopping list",
        "description": "What's still on the household's shopping list, one per line. Read only.",
    },
}
_TOPIC = {tool["name"]: topic for topic, tool in TOOLS.items()}
_FIELDS = ("client_id", "redirect_uri", "response_type", "code_challenge",
           "code_challenge_method", "state", "scope", "resource")  # fmt: skip


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><meta name=viewport content='width=device-width'>"
        "<title>Connect to Oma</title><body style='font:17px system-ui;max-width:28em;"
        f"margin:3em auto;padding:0 1em'>{body}</body>",
        status_code=status,
        headers=_NO_STORE | {"X-Frame-Options": "DENY"},
    )


def _rpc(id_: Any, result: Any = None, *, error: tuple[int, str] | None = None) -> JSONResponse:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": id_}
    if error:
        body["error"] = {"code": error[0], "message": error[1]}
    else:
        body["result"] = result
    return JSONResponse(body, headers=_NO_STORE)


def create_household_connector_router(
    connector: HouseholdConnector,
    *,
    public_url: str = "",
    redirect_hosts: frozenset[str] = frozenset({"claude.ai", "claude.com"}),
    reads_per_hour: int = 60,
    code_misses_per_minute: int = 10,
    registrations_per_hour: int = 30,
    monotonic: Callable[[], float] = time.monotonic,
) -> APIRouter:
    router = APIRouter()
    reads: dict[Any, deque[float]] = {}
    misses: deque[float] = deque()
    registrations: deque[float] = deque()

    def base(request: Request) -> str:
        # Behind Railway's proxy the request looks like plain http; assistants
        # only sign in over https.
        return public_url.rstrip("/") or str(request.base_url.replace(scheme="https")).rstrip("/")

    def spent(recent: deque[float], window: float, limit: int) -> bool:
        now = monotonic()
        while recent and now - recent[0] > window:
            recent.popleft()
        return len(recent) >= limit

    def allowed_redirect(uri: str) -> bool:
        parts = urlsplit(uri)
        return parts.scheme == "https" and (parts.hostname or "") in redirect_hosts

    async def resource_metadata(request: Request) -> JSONResponse:
        root = base(request)
        return JSONResponse(
            {
                "resource": f"{root}/mcp",
                "authorization_servers": [root],
                "scopes_supported": [SCOPE],
                "bearer_methods_supported": ["header"],
            }
        )

    router.add_api_route("/.well-known/oauth-protected-resource", resource_metadata)
    router.add_api_route("/.well-known/oauth-protected-resource/mcp", resource_metadata)

    @router.get("/.well-known/oauth-authorization-server")
    async def server_metadata(request: Request) -> JSONResponse:
        root = base(request)
        return JSONResponse(
            {
                "issuer": root,
                "authorization_endpoint": f"{root}/oauth/authorize",
                "token_endpoint": f"{root}/oauth/token",
                "registration_endpoint": f"{root}/oauth/register",
                "scopes_supported": [SCOPE],
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
            }
        )

    @router.post("/oauth/register", status_code=201)
    async def register(request: Request) -> JSONResponse:
        if spent(registrations, 3600, registrations_per_hour):
            return JSONResponse({"error": "slow_down"}, 429, headers=_NO_STORE)
        try:
            body = await request.json()
            uris = body["redirect_uris"]
            name = str(body.get("client_name") or "Assistant")
        except (ValueError, KeyError, TypeError, AttributeError):
            return JSONResponse({"error": "invalid_client_metadata"}, 400, headers=_NO_STORE)
        if (
            not isinstance(uris, list)
            or not 1 <= len(uris) <= 5
            or not all(isinstance(u, str) and len(u) <= 512 and allowed_redirect(u) for u in uris)
        ):
            return JSONResponse({"error": "invalid_redirect_uri"}, 400, headers=_NO_STORE)
        registrations.append(monotonic())
        client_id = await connector.register(name, uris)
        return JSONResponse(
            {
                "client_id": client_id,
                "client_name": name[:80],
                "redirect_uris": uris,
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code"],
                "response_types": ["code"],
                "scope": SCOPE,
            },
            201,
            headers=_NO_STORE,
        )

    async def checked(params: dict[str, str]) -> str | None:
        """Why the sign-in request can't go on, or None."""

        uris = await connector.redirect_uris(params.get("client_id", ""))
        if uris is None or params.get("redirect_uri") not in uris:
            return "This assistant isn't registered for that address."
        if params.get("response_type") != "code":
            return "Unsupported sign-in type."
        if params.get("code_challenge_method") != "S256" or not params.get("code_challenge"):
            return "This assistant's sign-in is missing its PKCE check."
        return None

    def form(params: dict[str, str], note: str = "") -> HTMLResponse:
        hidden = "".join(
            f"<input type=hidden name={k} value='{html.escape(params[k], quote=True)}'>"
            for k in _FIELDS
            if k in params
        )
        return _page(
            "<h2>Connect an assistant to Oma</h2>"
            "<p>It will be able to <b>read</b> only what the household's checklist allows "
            "(chores, shopping). It can't change anything.</p>"
            f"<form method=post action='/oauth/authorize'>{hidden}"
            "<label>Connect code<br><input name=code autocomplete=off autocapitalize=characters "
            "placeholder='ABCD-2345' style='font-size:1.3em;width:9em' required></label> "
            "<button style='font-size:1.1em'>Connect</button></form>"
            + (f"<p style='color:#b00'>{html.escape(note)}</p>" if note else ""),
            400 if note else 200,
        )

    @router.get("/oauth/authorize")
    async def authorize_page(request: Request) -> HTMLResponse:
        params = {k: v[:512] for k, v in request.query_params.items()}
        problem = await checked(params)
        return _page(f"<p>{html.escape(problem)}</p>", 400) if problem else form(params)

    @router.post("/oauth/authorize", response_model=None)
    async def authorize(request: Request) -> Response:
        params = {k: v[0][:512] for k, v in parse_qs((await request.body()).decode()).items()}
        problem = await checked(params)
        if problem:
            return _page(f"<p>{html.escape(problem)}</p>", 400)
        if spent(misses, 60, code_misses_per_minute):
            return form(params, "Too many tries; wait a minute.")
        grant = await connector.grant(
            params.get("code", "")[:40],
            client_id=params["client_id"],
            redirect_uri=params["redirect_uri"],
            challenge=params["code_challenge"][:128],
        )
        if grant is None:
            misses.append(monotonic())
            return form(params, "That code didn't work. Codes work once, for 30 minutes.")
        back = {"code": grant} | ({"state": params["state"]} if "state" in params else {})
        sep = "&" if "?" in params["redirect_uri"] else "?"
        return RedirectResponse(
            params["redirect_uri"] + sep + urlencode(back), 302, headers=_NO_STORE
        )

    @router.post("/oauth/token")
    async def token(request: Request) -> JSONResponse:
        params = {k: v[0][:512] for k, v in parse_qs((await request.body()).decode()).items()}
        if params.get("grant_type") != "authorization_code":
            return JSONResponse({"error": "unsupported_grant_type"}, 400, headers=_NO_STORE)
        key = await connector.exchange(
            params.get("code", ""),
            client_id=params.get("client_id", ""),
            redirect_uri=params.get("redirect_uri", ""),
            verifier=params.get("code_verifier", ""),
        )
        if key is None:
            return JSONResponse({"error": "invalid_grant"}, 400, headers=_NO_STORE)
        return JSONResponse(
            {"access_token": key, "token_type": "Bearer", "scope": SCOPE}, headers=_NO_STORE
        )

    async def reader_of(request: Request) -> Reader | None:
        scheme, _, key = request.headers.get("authorization", "").partition(" ")
        return await connector.reader(key.strip()) if scheme.lower() == "bearer" else None

    @router.get("/mcp")
    async def no_stream() -> Response:
        return Response(status_code=405, headers={"Allow": "POST"})

    @router.post("/mcp", response_model=None)
    async def mcp(request: Request) -> Response:
        reader = await reader_of(request)
        if reader is None:
            return JSONResponse(
                {"error": "invalid_token"},
                401,
                headers=_NO_STORE
                | {
                    "WWW-Authenticate": 'Bearer resource_metadata="'
                    f'{base(request)}/.well-known/oauth-protected-resource"'
                },
            )
        try:
            message = json.loads(await request.body())
        except ValueError:
            return _rpc(None, error=(-32700, "Parse error"))
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _rpc(None, error=(-32600, "Invalid request"))
        method, id_ = message.get("method"), message.get("id")
        if id_ is None:  # a notification
            return Response(status_code=202)
        params = message.get("params") or {}
        if method == "initialize":
            asked = params.get("protocolVersion") if isinstance(params, dict) else None
            return _rpc(
                id_,
                {
                    "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "oma", "title": "Oma (read only)", "version": "1"},
                    "instructions": "Read-only view of a household's chores and shopping "
                    "list. There are no tools to change anything.",
                },
            )
        if method == "ping":
            return _rpc(id_, {})
        if method == "tools/list":
            checklist = await connector.checklist(reader.business_id)
            return _rpc(
                id_,
                {
                    "tools": [
                        tool
                        | {
                            "inputSchema": {"type": "object", "properties": {}},
                            "annotations": {"readOnlyHint": True, "openWorldHint": False},
                        }
                        for topic, tool in TOOLS.items()
                        if checklist.allows(topic)
                    ]
                },
            )
        if method == "tools/call":
            name = params.get("name") if isinstance(params, dict) else None
            topic = _TOPIC.get(name) if isinstance(name, str) else None
            if topic is None:
                return _rpc(id_, error=(-32602, "Unknown tool"))
            if spent(reads.setdefault(reader.link_id, deque()), 3600, reads_per_hour):
                await connector.log(reader, topic, "limited", 0)
                text, failed = "Too many reads this hour; try again later.", True
            else:
                reads[reader.link_id].append(monotonic())
                found = await connector.read(reader, topic)
                text, failed = (
                    ("The household hasn't turned this on for assistants.", True)
                    if found is None
                    else (found, False)
                )
            return _rpc(id_, {"content": [{"type": "text", "text": text}], "isError": failed})
        return _rpc(id_, error=(-32601, "Method not found"))

    return router
