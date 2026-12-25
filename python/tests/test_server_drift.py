"""`tools/check_server_drift.py`: three states, two sources, no network.

Pinned here:
  1. The route hash formula. The two values are the SAME constants the server pins in
     `MasterIdentify/core/test_health_route_hashes.py`; change the formula on one side and both
     sides go red.
  2. Source order: `/openapi.json` first, `/api/health/routes` only when the first is unusable.
  3. A method missing from the hash list is DRIFT, named by method.
  4. An unknown hash scheme, an empty list, or two failed fetches is UNMEASURABLE, never MATCH.
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import check_server_drift as gate  # noqa: E402

METHODS = [
    {"name": "health", "verb": "GET", "path": "/api/health"},
    {"name": "identify", "verb": "POST", "path": "/api/identify"},
]


def _index(methods, scheme="sha256-hex16"):
    return {"ok": True, "scheme": scheme,
            "hashes": sorted(gate.route_hash(m["verb"], m["path"]) for m in methods)}


def _fetcher(docs):
    calls = []

    def fetch(url, timeout):
        calls.append(url)
        for suffix, doc in docs.items():
            if url.endswith(suffix):
                return doc, None
        return None, "the server answered 404 at " + url
    fetch.calls = calls
    return fetch


def test_hash_formula_is_pinned():
    assert gate.route_hash("GET", "/api/health") == "1ddf9cfe5e3fa162"
    assert gate.route_hash("post", "/api/identify") == "3dd9442da1a11f70"


def test_openapi_is_read_first_and_the_index_is_not_fetched():
    spec = {"openapi": "3.1.0", "info": {"title": "t", "version": "1"},
            "paths": {"/api/health": {"get": {}}, "/api/identify": {"post": {}}}}
    fetch = _fetcher({"/openapi.json": spec})
    state, source, _, problems, _ = gate.measure(METHODS, "https://x", 1, fetch)
    assert (state, source, problems) == (gate.MATCH, "/openapi.json", [])
    assert len(fetch.calls) == 1


def test_index_is_used_when_openapi_is_hidden():
    fetch = _fetcher({"/api/health/routes": _index(METHODS)})
    state, source, _, problems, reasons = gate.measure(METHODS, "https://x", 1, fetch)
    assert (state, source, problems) == (gate.MATCH, "/api/health/routes", [])
    assert "404" in reasons[0]


def test_missing_method_is_drift_named_by_method():
    fetch = _fetcher({"/api/health/routes": _index(METHODS[:1])})
    state, _, _, problems, _ = gate.measure(METHODS, "https://x", 1, fetch)
    assert state == gate.DRIFT
    assert [m["name"] for m, _ in problems] == ["identify"]


def test_wrong_verb_is_drift_on_the_index_too():
    served = [{"verb": "GET", "path": "/api/health"}, {"verb": "GET", "path": "/api/identify"}]
    fetch = _fetcher({"/api/health/routes": _index(served)})
    state, _, _, problems, _ = gate.measure(METHODS, "https://x", 1, fetch)
    assert state == gate.DRIFT
    assert [m["name"] for m, _ in problems] == ["identify"]


def test_unknown_scheme_is_unmeasurable_not_match():
    fetch = _fetcher({"/api/health/routes": _index(METHODS, scheme="sha512-hex32")})
    state, *_ = gate.measure(METHODS, "https://x", 1, fetch)
    assert state == gate.UNMEASURABLE


def test_empty_hash_list_is_unmeasurable_not_drift():
    fetch = _fetcher({"/api/health/routes": {"scheme": "sha256-hex16", "hashes": []}})
    state, *_ = gate.measure(METHODS, "https://x", 1, fetch)
    assert state == gate.UNMEASURABLE


def test_both_sources_down_is_unmeasurable_with_both_reasons():
    state, _, _, _, reasons = gate.measure(METHODS, "https://x", 1, _fetcher({}))
    assert state == gate.UNMEASURABLE
    assert len(reasons) == 2


def test_openapi_without_paths_falls_back_to_the_index():
    fetch = _fetcher({"/openapi.json": {"openapi": "3.1.0"},
                      "/api/health/routes": _index(METHODS)})
    state, source, *_ = gate.measure(METHODS, "https://x", 1, fetch)
    assert (state, source) == (gate.MATCH, "/api/health/routes")
