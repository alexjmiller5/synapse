"""Read-only migration export excludes authentication and workspace secrets."""

from copy import deepcopy

import pytest

from core.history_export import export_page


def test_history_pages_are_complete_readonly_and_exclude_authentication():
    store = {
        "workspace:fixture": {"secrets": {"token": "never-export"}},
        "client:device": {"hash": "never-export"},
        "token:secret-hash": {"client_id": "device"},
        "capture:a": {"input": {"raw_text": "complete original"}, "completed": True},
        "capture:b": {"input": {"raw_text": "unfinished"}, "completed": False},
        "capture-owner:a": {"client_id": "device", "source_digest": "digest"},
        "filing-result:a": {"actor": "original", "items": [{"table": "work_items", "id": "one"}]},
        "media-capture:a": {"state": "saved", "item": {"kind": "movies", "id": "one"}},
        "workflow:a": {"table": "work_items", "values": {"body": "full thought"}},
        "catalog:fixture": {"private": "excluded"},
    }
    before = deepcopy(store)
    records = []
    cursor = None
    while True:
        page = export_page(store, {"limit": 2, **({"after": cursor} if cursor else {})})
        assert page["version"] == 1
        records.extend(page["records"])
        cursor = page["next_after"]
        if cursor is None:
            break
    assert [r["key"] for r in records] == sorted(
        k
        for k in store
        if k.split(":")[0]
        in {"capture", "capture-owner", "filing-result", "media-capture", "workflow"}
    )
    assert "never-export" not in str(records)
    assert records[1]["value"]["completed"] is True
    records[0]["value"]["client_id"] = "changed-copy"
    assert store == before


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"limit": True},
        {"limit": 0},
        {"limit": 21},
        {"after": "client:device"},
        {"kind": "workspace"},
        {"after": "capture:../escape"},
    ],
)
def test_export_refuses_unbounded_or_secret_namespace_requests(payload):
    with pytest.raises(ValueError):
        export_page({}, payload)
