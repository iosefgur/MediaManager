"""Playing videos: `createStreamLink` and `streamVideo` (docs/architecture.md, "Videos", Playing).

A player (VLC) cannot send the app's Authorization header, so the link in the path is the
permission. Only the SHA-256 of the token is stored; every request, including each range request
of a seek, checks the link, its session, the user and that the video is still visible. The route
only reads files, through the path resolver, and never writes.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import text

from backend.api.common import Body, PathId, visible_asset
from backend.api.errors import ApiError
from backend.api.guard import Config, Engine, User, new_router, role
from backend.core.events import publish
from backend.core.jobs import enqueue
from backend.core.playback import playback_path
from backend.core.serialize import iso
from backend.core.sources import open_original
from backend.core.visibility import visible_file

router = new_router()

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LINK_HOURS = 6
CHUNK = 1024 * 1024
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_RANGE = re.compile(r"^\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*$", re.IGNORECASE)


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


# ---- The link

_FILES_SQL = (
    "SELECT f.id, f.file_name, f.root, f.source_id, f.relative_path, f.status, f.byte_size,"
    " s.path AS source_path, s.output_dir FROM asset_files f JOIN sources s ON s.id = f.source_id"
    f" WHERE f.asset_id = :id AND {visible_file('f')}"
    " ORDER BY (f.root = 'library') DESC, f.id LIMIT 20"
)


class StreamLinkBody(Body):
    kind: Literal["original", "playback"] = "original"


def _not_ready(state: str) -> ApiError:
    return ApiError(
        404, "playback_not_ready", "the playback copy of this video is not ready",
        details={"playback": state},
    )


def _playback_name(file_name: str | None) -> str:
    """The first visible file's name with the extension `.mp4`."""
    stem = os.path.splitext(file_name or "")[0] or "video"
    return stem + ".mp4"


@router.post("/assets/{id}/stream-link", operation_id="createStreamLink", status_code=201, **role("member"))
async def create_stream_link(
    id: PathId, user: User, engine: Engine, body: StreamLinkBody | None = None
) -> dict:
    kind = body.kind if body else "original"
    async with engine.begin() as conn:
        a = (
            await conn.execute(
                text(
                    "SELECT a.asset_type, a.playback_at, a.playback_error,"
                    f" {visible_asset('a')} AS visible FROM assets a WHERE a.id = :id"
                ),
                {"id": id},
            )
        ).mappings().first()
        if a is None or not a["visible"]:  # unknown and hidden look the same
            raise ApiError(404, "not_found", "no such video")
        if a["asset_type"] != "video":
            raise ApiError(409, "not_a_video", "this is not a video")
        files = (await conn.execute(text(_FILES_SQL), {"id": id})).mappings().all()
        if kind == "playback":  # the copy is on the server's disk: no present original is needed
            if a["playback_at"] is None:
                raise _not_ready("failed" if a["playback_error"] else "pending")
            file_name = files[0]["file_name"] if files else None
        else:
            present = [f for f in files if f["status"] == "present"]
            if not present:
                raise ApiError(409, "file_missing", "no copy of the video is in the library")
            file_name = present[0]["file_name"]
        token = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
        expires = (
            await conn.execute(
                text(
                    "INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at, kind)"
                    " VALUES (:h, :s, :a, now() + make_interval(hours => :hours), :k)"
                    " RETURNING expires_at"
                ),
                {"h": _hash(token), "s": user.session_id, "a": id, "hours": LINK_HOURS, "k": kind},
            )
        ).scalar_one()
    name = quote(_playback_name(file_name) if kind == "playback" else file_name, safe="")
    return {"url_path": f"/api/v1/stream/{token}/{name}", "expires_at": iso(expires)}


# ---- The file

_LINK_SQL = (
    "SELECT l.asset_id, l.kind, a.content_hash, a.mime_type, a.playback_at, a.playback_error,"
    f" {visible_asset('a')} AS visible"
    " FROM stream_links l JOIN sessions s ON s.id = l.session_id JOIN users u ON u.id = s.user_id"
    " JOIN assets a ON a.id = l.asset_id"
    " WHERE l.token_hash = :h AND l.expires_at > now() AND s.expires_at > now() AND u.is_active"
)


def _parse_range(header: str | None, size: int) -> tuple[int, int] | None | str:
    """(first, last) of a single satisfiable range; None: no usable range (send everything);
    "unsatisfiable": 416."""
    if not header:
        return None
    if "," in header:  # several ranges: the whole file
        return None
    m = _RANGE.match(header)
    if m is None or (m.group(1) == "" and m.group(2) == ""):
        return None
    first_s, last_s = m.groups()
    if first_s == "":  # the last n bytes
        n = int(last_s)
        if n == 0:
            return "unsatisfiable"
        return max(size - n, 0), size - 1
    first = int(first_s)
    last = int(last_s) if last_s else size - 1
    if last_s and last < first:
        return None  # not a valid range: ignored
    if first >= size:
        return "unsatisfiable"
    return first, min(last, size - 1)


def _if_range_ok(header: str | None, etag: str) -> bool:
    """`If-Range` matches only a strong ETag equal to ours; a date never matches (no Last-Modified)."""
    return header is None or header.strip() == etag


def _disposition(name: str) -> str:
    ascii_name = re.sub(r'[^\x20-\x7e]|["\\]', "_", name) or "video"
    return f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


async def _chunks(f: Any, first: int, count: int) -> AsyncIterator[bytes]:
    try:
        await asyncio.to_thread(f.seek, first)
        left = count
        while left > 0:
            chunk = await asyncio.to_thread(f.read, min(CHUNK, left))
            if not chunk:
                break
            left -= len(chunk)
            yield chunk
    finally:
        f.close()


def _open_for_stream(settings: Any, candidates: list) -> tuple[Any, int, Any] | None:
    """The first copy that opens and has the size the last scan recorded: (file, size, row)."""
    for loc in candidates:
        try:
            f = open_original(
                settings, loc["source_path"], loc["output_dir"], loc["root"], loc["relative_path"]
            )
        except (OSError, ValueError):
            continue
        try:
            size = os.fstat(f.fileno()).st_size
        except OSError:
            f.close()
            continue
        if size != loc["byte_size"]:  # changed since the scan: the next scan will see it
            f.close()
            continue
        return f, size, loc
    return None


@router.api_route(
    "/stream/{token}/{name}",
    methods=["GET", "HEAD"],
    operation_id="streamVideo",
    **role("member", by_link=True),
)
async def stream_video(token: str, name: str, request: Request, engine: Engine, settings: Config) -> Response:
    if not _TOKEN.match(token):
        raise ApiError(401, "unauthenticated", "this link is not valid")
    async with engine.connect() as conn:
        link = (await conn.execute(text(_LINK_SQL), {"h": _hash(token)})).mappings().first()
        if link is None:
            raise ApiError(401, "unauthenticated", "this link is not valid or has expired")
        if not link["visible"]:
            raise ApiError(404, "not_found", "no such video")
        files = (await conn.execute(text(_FILES_SQL), {"id": link["asset_id"]})).mappings().all()
    if link["kind"] == "playback":
        return await _stream_playback(request, engine, settings, link, files)
    present = [f for f in files if f["status"] == "present"]
    if not present:
        raise ApiError(404, "file_missing", "no copy of the video is in the library")
    status = request.app.state.status
    await status.refresh(only_new=True)
    reachable = [f for f in present if f["root"] == "local" or status.is_available(f["source_id"])]
    if not reachable:
        raise ApiError(409, "library_unavailable", "the folder with this video cannot be reached now")
    opened = await asyncio.to_thread(_open_for_stream, settings, reachable)
    if opened is None:
        raise ApiError(404, "file_missing", "no copy of the video can be read")
    f, size, loc = opened

    etag = f'"{bytes(link["content_hash"]).hex()}"'
    return _file_response(request, f, size, etag, loc["file_name"], link["mime_type"])


async def _copy_gone(engine: Any, link: Any) -> None:
    """The copy's file is gone from the data folder: mark it pending and make it again."""
    async with engine.begin() as conn:
        cleared = await conn.execute(
            text(
                "UPDATE assets SET playback_at = NULL WHERE id = :id AND playback_at = :seen RETURNING id"
            ),
            {"id": link["asset_id"], "seen": link["playback_at"]},
        )
        if cleared.first():
            await enqueue(conn, "make_playback", f"asset:{link['asset_id']}", link["asset_id"])
            await publish(
                conn, "asset.changed", {"asset_ids": [link["asset_id"]], "aspects": ["playback"]}
            )


async def _stream_playback(request: Request, engine: Any, settings: Any, link: Any, files: Any) -> Response:
    """The playback copy, from the data folder (never through the path resolver); the source need
    not be readable."""
    if link["playback_at"] is None:
        raise _not_ready("failed" if link["playback_error"] else "pending")
    path = playback_path(settings.data_dir, bytes(link["content_hash"]))
    try:
        f = await asyncio.to_thread(open, path, "rb")
    except FileNotFoundError:
        await _copy_gone(engine, link)
        raise _not_ready("pending") from None
    except OSError:
        raise ApiError(503, "unavailable", "the playback copy cannot be read now") from None
    try:
        size = os.fstat(f.fileno()).st_size
    except OSError:
        f.close()
        raise ApiError(503, "unavailable", "the playback copy cannot be read now") from None
    micros = (link["playback_at"] - _EPOCH) // timedelta(microseconds=1)
    etag = f'"{bytes(link["content_hash"]).hex()}-{micros}"'
    name = _playback_name(files[0]["file_name"] if files else None)
    return _file_response(request, f, size, etag, name, "video/mp4")


def _file_response(request: Request, f: Any, size: int, etag: str, name: str, mime_type: str) -> Response:
    headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Content-Disposition": _disposition(name),
        "Cache-Control": "private, no-store",
    }
    chosen = _parse_range(request.headers.get("range"), size)
    if chosen is not None and not _if_range_ok(request.headers.get("if-range"), etag):
        chosen = None
    if chosen == "unsatisfiable":
        f.close()
        raise ApiError(
            416, "range_not_satisfiable", "the range is past the end of the video",
            headers={"Content-Range": f"bytes */{size}"},
        )
    if chosen is None:
        status_code, first, last = 200, 0, size - 1
    else:
        status_code = 206
        first, last = chosen  # type: ignore[misc]
        headers["Content-Range"] = f"bytes {first}-{last}/{size}"
    count = last - first + 1
    headers["Content-Length"] = str(count)
    if request.method == "HEAD":
        f.close()
        return Response(status_code=status_code, media_type=mime_type, headers=headers)
    return StreamingResponse(
        _chunks(f, first, count), status_code=status_code, media_type=mime_type, headers=headers
    )

