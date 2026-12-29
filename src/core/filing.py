"""Capture ownership and device-readable receipts in the serialized owned store."""

from copy import deepcopy
from hashlib import sha256
import json

from core import capture_clients, workspace
from core.workflow import accepted_capture


class FilingRejected(ValueError):
    """A known verification failure that requires caller action, not a retry."""


def _identity(workspace_id, capture_id):
    accepted_capture({"capture_id": capture_id, "raw_text": ""}, workspace_id)
    return sha256(
        json.dumps([workspace_id, capture_id], separators=(",", ":")).encode()
    ).hexdigest()


def _client(store, client_id, workspace_id):
    client = store.get(f"client:{client_id}")
    if (
        not client
        or client.get("purpose")
        or client.get("workspace", workspace.DEFAULT_ID) != workspace_id
    ):
        raise FilingRejected("Invalid capture client")
    return client


def bind_client(store, client_id, payload):
    accepted = accepted_capture(payload, payload["workspace"])
    _client(store, client_id, accepted["workspace"])
    key = "capture-owner:" + _identity(accepted["workspace"], accepted["capture_id"])
    value = {
        "client_id": client_id,
        "source_digest": sha256(accepted["raw_text"].encode()).hexdigest(),
    }
    previous = store.get(key)
    if previous is not None and previous != value:
        raise FilingRejected("Capture ownership or payload differs")
    if previous is None:
        store[key] = value


def receipt(store, client, capture_id):
    identity = _identity(client["workspace"], capture_id)
    owner = store.get("capture-owner:" + identity)
    if not owner or owner["client_id"] != client["client_id"]:
        raise capture_clients.Unauthorized()
    result = store.get("filing-result:" + identity)
    if result is not None:
        return deepcopy(result)
    journal = store.get("capture:" + identity)
    return {
        "capture_id": capture_id,
        "source_digest": owner["source_digest"],
        "state": "captured" if journal and journal["completed"] else "received",
    }
