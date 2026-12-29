"""A device may read only its own capture receipts."""

import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import capture_clients, filing, pipeline, workspace

CAPTURE = "45601840-1df2-47e5-9eb3-9175ed2932e3"


@pytest.fixture
def captured(monkeypatch, media_hub):
    selected = copy.deepcopy(workspace.current())
    selected.config["workflow"].pop("capture_mode", None)
    store = {}
    client = capture_clients.issue(store, "Fixture", selected.id)
    payload = {
        "raw_text": "Full original text",
        "source": "test-client",
        "capture_id": CAPTURE,
        "workspace": selected.id,
    }
    with workspace.use(selected):
        filing.bind_client(store, client["client_id"], payload)
        pipeline.run(payload, store)
        yield store, client, payload


def test_other_device_workspace_or_unknown_capture_cannot_read_receipt(captured):
    store, client, _ = captured
    other = capture_clients.issue(store, "Other", client["workspace"])
    with pytest.raises(capture_clients.Unauthorized):
        filing.receipt(store, other, CAPTURE)
    with pytest.raises(capture_clients.Unauthorized):
        filing.receipt(store, {**client, "workspace": "other"}, CAPTURE)
    with pytest.raises(ValueError):
        filing.receipt(store, client, "not-an-id")


def test_bind_cannot_reassign_a_capture_or_accept_a_different_payload(captured):
    store, client, payload = captured
    other = capture_clients.issue(store, "Other", client["workspace"])
    with pytest.raises(ValueError):
        filing.bind_client(store, other["client_id"], payload)
    with pytest.raises(ValueError):
        filing.bind_client(store, client["client_id"], {**payload, "raw_text": "changed"})


def test_legacy_default_workspace_device_keeps_capture_access(captured):
    store, client, payload = captured
    del store[f"client:{client['client_id']}"]["workspace"]
    filing.bind_client(store, client["client_id"], payload)
    assert filing.receipt(store, client, CAPTURE)["state"] == "captured"


def test_client_endpoint_receipt_read_does_not_spawn_or_accept_other_devices(captured, monkeypatch):
    store, client, _ = captured
    spec = importlib.util.spec_from_file_location(
        "filing_app", Path(__file__).parents[1] / "app.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_state", lambda: store)
    monkeypatch.setattr(
        module, "process", SimpleNamespace(spawn=lambda _: pytest.fail("receipt spawned"))
    )
    endpoint = module.capture.get_raw_f()
    assert (
        endpoint({"action": "receipt", "capture_id": CAPTURE}, "Bearer " + client["token"])["state"]
        == "captured"
    )
    other = capture_clients.issue(store, "Other", client["workspace"])
    assert (
        endpoint(
            {"action": "receipt", "capture_id": CAPTURE}, "Bearer " + other["token"]
        ).status_code
        == 403
    )


def test_a_retired_filing_operator_token_cannot_capture_or_read(captured, monkeypatch):
    store, client, _ = captured
    key = f"client:{client['client_id']}"
    store[key] = {**store[key], "purpose": "filing-operator"}
    spec = importlib.util.spec_from_file_location(
        "retired_app", Path(__file__).parents[1] / "app.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_state", lambda: store)
    monkeypatch.setattr(
        module, "process", SimpleNamespace(spawn=lambda _: pytest.fail("operator spawned"))
    )
    endpoint = module.capture.get_raw_f()
    for body in ({"action": "finalize", "request": {}}, {"raw_text": "work"}):
        assert endpoint(body, "Bearer " + client["token"]).status_code == 401
