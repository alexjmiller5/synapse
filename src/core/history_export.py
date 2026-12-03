"""Read-only operator export of owned capture history, never credentials."""

from copy import deepcopy
import re

_PREFIXES = frozenset({"capture", "capture-owner", "filing-result", "media-capture", "workflow"})
_KEY = re.compile(r"[a-z-]+:[A-Za-z0-9_-]{1,256}")


def _history_key(key):
    return isinstance(key, str) and bool(_KEY.fullmatch(key)) and key.partition(":")[0] in _PREFIXES


def export_page(store, request):
    """Stable key pagination. Operators retain originals and reconcile busy sources."""
    if (
        not isinstance(request, dict)
        or set(request) - {"after", "limit"}
        or ("after" in request and not _history_key(request["after"]))
        or type(request.get("limit", 5)) is not int
        or not 1 <= request.get("limit", 5) <= 20
    ):
        raise ValueError("Invalid history export page")
    after, limit = request.get("after", ""), request.get("limit", 5)
    keys = sorted(key for key in store if _history_key(key) and key > after)
    return {
        "version": 1,
        "records": [{"key": key, "value": deepcopy(store[key])} for key in keys[:limit]],
        "next_after": keys[limit - 1] if len(keys) > limit else None,
    }
