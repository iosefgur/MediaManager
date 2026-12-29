"""Every implemented route matches docs/openapi.yaml: path, method, operation ID, role, status."""

from pathlib import Path

import pytest
import yaml
from fastapi.routing import APIRoute, APIWebSocketRoute

from backend.api import (
    accounts,
    assets,
    changes,
    files,
    people,
    search,
    sets,
    sources,
    stream,
    system,
    tags,
    workers,
)
from backend.api.app import PREFIX
from backend.api.guard import GuardedRoute

SPEC = yaml.safe_load((Path(__file__).parents[3] / "docs" / "openapi.yaml").read_text(encoding="utf-8"))
MODULES = (accounts, assets, changes, files, people, search, sets, sources, stream, system, tags, workers)

# What the server must serve so far (the other operations come in later phases).
PHASE_2 = {
    "login", "logout", "getMe", "changeMyPassword", "listUsers", "createUser", "updateUser",
    "getHealth", "getStatus", "openEventStream", "queryAssets", "getTimeline", "getAsset",
    "getAssetImage", "listFolders", "listDuplicates", "listScans", "startScan", "getScanReport",
    "listScanIssues", "getJobSummary", "listJobs", "retryJob", "setMyAssetState", "moveFiles",
}
PHASE_3 = {
    "listTags", "createTag", "updateTag", "deleteTag", "bulkSetTags",
    "listSets", "createSet", "getSet", "updateSet", "deleteSet", "changeSetItems",
    "listSavedViews", "createSavedView", "updateSavedView", "deleteSavedView",
}
PHASE_3_UNDO = {
    "createFolder", "listFileOperations", "listFileBatches", "undoFileBatch", "undoChange",
    "bulkSetLocation",
}
VIDEOS = {"createStreamLink", "streamVideo", "reprocessAssets", "getWorkerVideoFrame"}
SOURCES = {"listSources", "createSource", "updateSource", "deleteSource", "browseServerFolders",
           "previewSourceScope"}
PHASE_4 = {
    "searchAssets", "listSimilarAssets", "listWorkers", "createWorker", "revokeWorker",
    "claimJobs", "heartbeatJob", "completeJob", "failJob", "getWorkerImage", "getFaceEmbeddings",
    "listPeople", "createPerson", "getPerson", "updatePerson", "deletePerson", "mergePerson",
    "listFaces", "getFaceImage", "decideFaces", "listFaceClusters", "decideFaceCluster",
    "bulkSetVideoPeople",
}


def implemented():
    found = {}
    for module in MODULES:
        for route in module.router.routes:
            assert isinstance(route, GuardedRoute), f"{route.path} is not guarded"
            for method in route.methods:
                if method == "HEAD":  # streamVideo answers HEAD too; the contract lists GET only
                    continue
                found[(route.path, method.lower())] = route
    return found


def test_routes_match_spec():
    spec_ops = {}
    for path, item in SPEC["paths"].items():
        for method, op in item.items():
            if method in ("get", "put", "post", "patch", "delete"):
                spec_ops[(path, method)] = op
    seen = set()
    for (path, method), route in implemented().items():
        op = spec_ops.get((path, method))
        assert op, f"{method.upper()} {path} is not in openapi.yaml"
        assert route.operation_id == op["operationId"], path
        assert route.required_role == op["x-required-role"], f"{op['operationId']}: role"
        want = next(int(c) for c in op["responses"] if c.startswith("2"))
        assert (route.status_code or 200) == want, f"{op['operationId']}: status"
        seen.add(op["operationId"])
    # the WebSocket route
    ws = [r for r in system.router.routes if isinstance(r, APIWebSocketRoute)]
    assert not ws  # it is added by the app, with the path below
    assert spec_ops[("/events", "get")]["x-required-role"] == system.WEBSOCKET_ROLES["/events"]
    seen.add("openEventStream")
    assert seen == PHASE_2 | PHASE_3 | PHASE_3_UNDO | PHASE_4 | SOURCES | VIDEOS


def test_app_serves_nothing_else(app):
    from fastapi.routing import APIWebSocketRoute

    sockets = [r for r in app.routes if isinstance(r, APIWebSocketRoute)]
    assert [r.path for r in sockets] == [f"{PREFIX}/events"]
    assert not any(isinstance(r, APIRoute) and not isinstance(r, GuardedRoute) for r in app.routes)


def _concrete(path: str) -> str:
    return path.replace("{id}", "1").replace("{token}", "T" * 43).replace("{name}", "x.mp4")


@pytest.mark.parametrize("key", sorted(implemented()))
async def test_deny_by_default(client, users, key):
    """No token: 401 everywhere except public routes. A member never gets admin routes."""
    path, method = key
    route = implemented()[key]
    body = {"json": {}} if method in ("post", "put", "patch") else {}
    url = _concrete(path)
    if route.required_role != "public":
        r = await client.request(method, url, **body)
        assert r.status_code == 401, key
        assert r.json()["code"] == "unauthenticated"
        bad = await client.request(method, url, headers={"Authorization": "Bearer nope"}, **body)
        assert bad.status_code == 401
    if route.required_role == "admin":
        r = await client.request(method, url, headers=users["ann"][1], **body)
        assert r.status_code == 403, key
        assert r.json()["code"] == "forbidden"
    if route.required_role == "worker":  # a session token, even the admin's, is no worker token
        r = await client.request(method, url, headers=users["root"][1], **body)
        assert r.status_code == 401, key


def test_streaming_is_the_only_route_opened_by_a_link():
    links = [r.path for m in MODULES for r in m.router.routes if getattr(r, "by_link", False)]
    assert links == ["/stream/{token}/{name}"]


def test_asset_filter_fields_match_spec():
    from backend.api.filters import AssetFilter

    spec = SPEC["components"]["schemas"]["AssetFilter"]["properties"]
    assert set(AssetFilter.model_fields) == set(spec)
    assert AssetFilter().include_probable_videos is False
    assert spec["include_probable_videos"]["default"] is False
