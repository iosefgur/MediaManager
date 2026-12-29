"""HTTP client for `/worker/*` (docs/openapi.yaml, Worker tag).

Network errors and 5xx answers are repeated with a growing delay until `retries` run out (None: until
the worker stops). Every other error answer becomes `ApiError` with the `code` of the contract.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

log = logging.getLogger("worker.api")
PREFIX = "/api/v1"
MAX_DELAY = 30.0


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "", details: dict | None = None) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


class Stopping(Exception):  # noqa: N818 - control flow: the worker is shutting down
    """Raised instead of waiting any longer when the worker has been asked to stop."""


class Api:
    def __init__(
        self,
        base_url: str,
        token: str,
        stop: asyncio.Event,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delay: float = 1.0,
    ) -> None:
        self._stop = stop
        self._retry_delay = retry_delay
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + PREFIX,
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30.0, connect=10.0),
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        retries: int | None = None,
        honor_stop: bool = True,
        timeout: float | None = None,  # noqa: ASYNC109 - the HTTP timeout of this call
        **kwargs: Any,
    ) -> httpx.Response:
        delay = self._retry_delay
        attempt = 0
        while True:
            if honor_stop and self._stop.is_set():
                raise Stopping
            try:
                response = await self._client.request(method, path, timeout=timeout or 30.0, **kwargs)
                if response.status_code < 500:
                    break
                problem = f"HTTP {response.status_code}"
            except httpx.TransportError as exc:
                problem = type(exc).__name__  # the message could carry the URL
            attempt += 1
            if retries is not None and attempt > retries:
                raise ApiError(0, "unreachable", problem)
            log.warning("%s %s: %s; trying again in %.0f s", method, _shape(path), problem, delay)
            if honor_stop:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(delay)
            delay = min(delay * 2, MAX_DELAY)
        if response.status_code >= 400:
            raise _error(response)
        return response

    async def claim(
        self, job_types: list[str], models: dict, limit: int, wait_seconds: int
    ) -> list[dict]:
        r = await self._request(
            "POST",
            "/worker/jobs/claim",
            json={"job_types": job_types, "models": models, "limit": limit, "wait_seconds": wait_seconds},
            retries=0,
            timeout=wait_seconds + 15.0,
        )
        return r.json()["jobs"]

    async def heartbeat(self, job_id: int, lease_token: str, progress: dict | None = None) -> None:
        body: dict[str, Any] = {"lease_token": lease_token}
        if progress is not None:
            body["progress"] = progress
        await self._request("POST", f"/worker/jobs/{job_id}/heartbeat", json=body, retries=2)

    async def complete(self, job_id: int, lease_token: str, result: dict) -> None:
        await self._request(
            "POST",
            f"/worker/jobs/{job_id}/complete",
            json={"lease_token": lease_token, "result": result},
            timeout=120.0,
        )

    async def fail(
        self,
        job_id: int,
        lease_token: str,
        action: str,
        code: str = "",
        message: str = "",
        *,
        at_shutdown: bool = False,
    ) -> None:
        body: dict[str, Any] = {"lease_token": lease_token, "action": action}
        if code:
            body["code"] = code[:50]
        if message:
            body["message"] = message[:2000]
        await self._request(
            "POST",
            f"/worker/jobs/{job_id}/fail",
            json=body,
            retries=2 if at_shutdown else None,
            honor_stop=not at_shutdown,
        )

    async def image(self, asset_id: int) -> bytes:
        return (await self._request("GET", f"/worker/assets/{asset_id}/image", timeout=60.0)).content

    async def video_frame(self, job_id: int, index: int) -> bytes:
        """One frame of a `detect_video_faces` job (JPEG); 403/404 become ApiError."""
        return (
            await self._request("GET", f"/worker/jobs/{job_id}/frames/{index}", timeout=60.0)
        ).content

    async def face_embeddings(self, after_id: int, limit: int) -> bytes:
        r = await self._request(
            "GET",
            "/worker/face-embeddings",
            params={"after_id": after_id, "limit": limit},
            timeout=120.0,
        )
        return r.content


def _shape(path: str) -> str:
    """The path without IDs, for logs."""
    return "/".join("{id}" if part.isdigit() else part for part in path.split("/"))


def _error(response: httpx.Response) -> ApiError:
    try:
        body = response.json()
        return ApiError(
            response.status_code,
            str(body.get("code", "error")),
            str(body.get("message", "")),
            body.get("details") if isinstance(body.get("details"), dict) else None,
        )
    except (ValueError, AttributeError):
        return ApiError(response.status_code, "error")
