"""Request body size limit: 413 before a large body is read into memory."""

from __future__ import annotations

import json
import re

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.api.errors import ApiError

CODE = "payload_too_large"
MIB = 1024 * 1024
WORKER_BYTES = 8 * MIB
DERIVED_BYTES = 500 * MIB  # streamed to disk by the route, never held in memory
_DERIVED = re.compile(r"^/api/v1/assets/[0-9]+/derived$")


def limit_for(path: str, default: int) -> int:
    """Per docs/openapi.yaml: client JSON `default` (1 MiB), `/worker/*` 8 MiB, createDerivedAsset 500 MiB."""
    if path.startswith("/api/v1/worker/"):
        return max(default, WORKER_BYTES)
    if _DERIVED.match(path):
        return max(default, DERIVED_BYTES)
    return default


class BodyLimit:
    """Pure ASGI middleware. Checks Content-Length first, then counts the bytes that arrive, so a
    client that lies or streams without a length is stopped too."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for(scope.get("path", ""), self.max_bytes)
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await self._refuse(send, limit)
            return

        seen = 0
        too_large = False
        refused = False

        async def counting_receive() -> Message:
            nonlocal seen, too_large
            if too_large:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:  # the handler sees a dropped connection, never a part
                    too_large = True
                    return {"type": "http.disconnect"}
            return message

        async def replacing_send(message: Message) -> None:
            # Whatever the application answers to a cut-off body is replaced by one 413.
            nonlocal refused
            if too_large:
                if not refused:
                    refused = True
                    await self._refuse(send, limit)
                return
            await send(message)

        await self.app(scope, counting_receive, replacing_send)

    async def _refuse(self, send: Send, limit: int) -> None:
        err = ApiError(413, CODE, f"the request body is larger than {limit} bytes")
        body = json.dumps({"code": err.code, "message": err.message}).encode()
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                        (b"connection", b"close")],
        })
        await send({"type": "http.response.body", "body": body})
