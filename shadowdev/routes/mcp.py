"""The read-only MCP server: POST /mcp, JSON-RPC 2.0 over Streamable HTTP with plain JSON answers (no SSE), for an
AI client that a developer added with the token of their Accounts tab. Every request needs that token
(`Authorization: Bearer`), and the tools see only that developer's runs (services/mcp.py)."""
import json

from ..services import mcp_rpc
from .request import Request, Route

MAX_BODY_BYTES = 64_000  # a tool call is a few hundred bytes
MCP_LIMIT = 300  # per client and minute: a client's tool calls; also what bounds guesses at a token


def endpoint(req: Request) -> None:
    if not req.same_origin():  # the server's own Origin check: a page on another site can't call it with a token it holds
        return req.json(403, "cross-origin request")
    scheme, _, given = (req.headers.get("Authorization") or "").partition(" ")
    user_id = req.app.mcp.user_id(given.strip()) if scheme.lower() == "bearer" else None
    if user_id is None:
        return req.json(401, "unauthorized", [("WWW-Authenticate", "Bearer")])
    length = req.content_length()
    if length > MAX_BODY_BYTES:
        return req.json(413, "body too large")
    if length <= 0:
        return req.json(400, "bad body size")
    reply = mcp_rpc.handle(req.read_body(length), req.app.mcp.tools, user_id)
    if reply is None:  # a notification or a response: accepted, nothing to say
        return req.send(202, b"", "application/json")
    req.send(200, json.dumps(reply).encode(), "application/json", [("Cache-Control", "no-store")])


def not_allowed(req: Request) -> None:
    """GET /mcp: this server sends no stream of its own, only answers to POSTs."""
    req.json(405, "method not allowed", [("Allow", "POST")])


ROUTES = {
    ("POST", "/mcp"): Route(endpoint, anonymous=True, limit=MCP_LIMIT),
    ("GET", "/mcp"): Route(not_allowed, anonymous=True, limit=MCP_LIMIT),
}
