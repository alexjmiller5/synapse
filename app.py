"""Modal deployment shim — ALL infrastructure lives here, as code.

Business logic stays in src/core/ (plain Python, no Modal imports) so the
same package runs in tests or anywhere else. This file only maps that
logic onto Modal: image, secrets, endpoints.
"""

from typing import Annotated

import modal
from fastapi import Header

APP_NAME = "synapse"  # also the Modal secret name (see justfile sync-secrets)

app = modal.App(APP_NAME)

image = (
    modal.Image.debian_slim(python_version="3.13")
    .uv_sync(extra_options="--no-dev")  # reads pyproject.toml + uv.lock; skip dev group
    # add_local_python_source("core") can't resolve src/core (the package is never
    # installed and src/ is only on sys.path under pytest) — mount the dir instead.
    # Lands at /root/core, importable in-container, yaml files included for free.
    .add_local_dir("src/core", remote_path="/root/core", ignore=["**/__pycache__"])
    .add_local_file("store.py", remote_path="/root/store.py")
)

secrets = [modal.Secret.from_name(APP_NAME)]

# Durable state (store.VolumeStore over this Volume): workspaces (core.workspace:
# each user's overlay and Soma hub credentials), their cached catalog slices
# (core.catalog), capture journals (core.workflow) and per-device capture tokens
# (core.capture_clients: hashes only, each bound to a workspace). The operator
# edits workspaces and tokens with scripts/workspace.py and
# scripts/capture_clients.py.
state = modal.Volume.from_name(f"{APP_NAME}-state", create_if_missing=True)  # = store.STATE_VOLUME


def _state():
    from store import VolumeStore

    return VolumeStore(state)


@app.function(
    image=image,
    secrets=secrets,
    timeout=600,
    memory=512,
    # max_containers=1: one serialized worker owns the capture journals and
    # media receipts, and name/url dedupe (groceries, bookmarks) is
    # query-then-write, not atomic.
    max_containers=1,
    retries=modal.Retries(max_retries=3, backoff_coefficient=2.0),
)
def process(payload: dict):
    """Background worker — .spawn()ed from the webhook. spawn() IS the queue.
    Runs inside the capture's workspace: its config, ids and credentials."""
    from core import workspace
    from core.pipeline import run

    store = _state()
    with workspace.use(workspace.load(store, payload.get("workspace") or workspace.DEFAULT_ID)):
        from core import filing

        if "filing_operation" in payload:
            return filing.finalize_operation(store, payload["filing_operation"])
        media = payload.get("media_operation")
        if media:
            from core import media_capture

            if media["action"] == "submit":
                return media_capture.submit_capture(store, media["caller"], media["request"])
            if media["action"] == "process":
                return media_capture.process_capture(store, media["caller"], media["request_id"])
            raise ValueError("unsupported media operation")
        if "capture_client_id" in payload:
            filing.bind_client(store, payload["capture_client_id"], payload)
        return run(payload, store=store)


def _accepted_payload(payload, workspace_id):
    from core.workflow import accepted_capture

    return accepted_capture(payload, workspace_id)


@app.function(image=image, secrets=secrets)
@modal.fastapi_endpoint(method="POST", requires_proxy_auth=True)
def webhook(payload: dict) -> dict:
    """Operator entrypoint (`just recept`, agents): Modal-Key + Modal-Secret
    headers; unauthorized requests are rejected at Modal's edge, free. Client
    apps use `capture` with their own token instead."""
    from fastapi import HTTPException

    from core.pipeline import payload_error

    error = payload_error(payload)
    if error:
        raise HTTPException(status_code=422, detail=error)

    try:
        accepted = _accepted_payload(payload, payload.get("workspace") or "default")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    call = process.spawn(accepted)
    return {"status": "accepted", "call_id": call.object_id, "capture_id": accepted["capture_id"]}


@app.function(image=image)
@modal.fastapi_endpoint(method="POST", label=f"{APP_NAME}-capture")
def capture(payload: dict, authorization: Annotated[str | None, Header()] = None):
    """Client entrypoint (Receptor): `Authorization: Bearer <app-issued token>`."""
    from fastapi.responses import JSONResponse

    from core import capture_clients
    from core.pipeline import payload_error

    try:
        client = capture_clients.authenticate(_state(), authorization)
    except capture_clients.Unauthorized:
        return JSONResponse(
            {"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
        )
    if isinstance(payload, dict) and payload.get("action") == "finalize":
        if client.get("purpose") != "filing-operator":
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if set(payload) != {"action", "request"}:
            return JSONResponse({"error": "invalid filing request"}, status_code=422)
        result = process.remote(
            {"workspace": client["workspace"], "filing_operation": payload["request"]}
        )
        if result.get("state") == "rejected":
            return JSONResponse(result, status_code=result["status_code"])
        return result
    if client.get("purpose"):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if isinstance(payload, dict) and payload.get("action") == "receipt":
        from core import filing

        if set(payload) != {"action", "capture_id"}:
            return JSONResponse({"error": "invalid receipt request"}, status_code=422)
        try:
            return filing.receipt(_state(), client, payload["capture_id"])
        except capture_clients.Unauthorized:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        except ValueError:
            return JSONResponse({"error": "invalid receipt request"}, status_code=422)
    error = payload_error(payload)
    if error:
        return JSONResponse({"error": error}, status_code=422)
    try:
        # Workspace comes from this caller's token, never the request body.
        accepted = _accepted_payload(payload, client["workspace"])
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=422)
    call = process.spawn({**accepted, "capture_client_id": client["client_id"]})
    return {"status": "accepted", "call_id": call.object_id, "capture_id": accepted["capture_id"]}


@app.function(image=image)
@modal.fastapi_endpoint(method="POST", label=f"{APP_NAME}-media-capture")
def media_capture_endpoint(payload: dict, authorization: Annotated[str | None, Header()] = None):
    """Dedicated gateway credential; all durable changes use the single worker."""
    from fastapi.responses import JSONResponse
    from core import capture_clients, media_capture

    try:
        media_capture.validate_envelope(payload)
        caller = media_capture.gateway_caller(_state(), authorization, payload)
        operation = {"action": payload["action"], "caller": caller}
        if payload["action"] == "submit":
            operation["request"] = payload["request"]
        else:
            return media_capture.get_capture(_state(), caller, payload["request_id"])
        receipt = process.remote({"workspace": caller["workspace"], "media_operation": operation})
        if payload["action"] == "submit" and receipt["state"] in (
            "received",
            "processing",
            "uncertain",
        ):
            process.spawn(
                {
                    "workspace": caller["workspace"],
                    "media_operation": {
                        "action": "process",
                        "caller": caller,
                        "request_id": receipt["request_id"],
                    },
                }
            )
        return receipt
    except capture_clients.Unauthorized:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    except media_capture.InvalidRequest:
        return JSONResponse({"error": "invalid capture"}, status_code=400)
    except media_capture.Conflict:
        return JSONResponse({"error": "request conflict"}, status_code=409)
    except media_capture.NotFound:
        return JSONResponse({"error": "capture not found"}, status_code=404)


@app.function(image=image)
@modal.fastapi_endpoint(method="GET", label=f"{APP_NAME}-enroll")
def enroll():
    """Static page an enrollment link opens; it forwards to receptor://enroll."""
    from fastapi.responses import HTMLResponse

    from core.enroll_page import ENROLL_PAGE

    return HTMLResponse(ENROLL_PAGE, headers={"Cache-Control": "no-store"})


@app.function(image=image)
@modal.fastapi_endpoint(method="POST", requires_proxy_auth=True)
def export_history(payload: dict):
    """Read-only operator migration API. Device credentials never qualify."""
    from fastapi.responses import JSONResponse

    from core.history_export import export_page

    try:
        return export_page(_state(), payload)
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=422)
