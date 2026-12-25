#!/usr/bin/env python3
"""Compare `contract/methods.json` with the endpoints the running server serves.

    python3 tools/check_server_drift.py                       # measure api.orilife.io
    python3 tools/check_server_drift.py --base-url https://…  # measure another server

Returns THREE states, not two:

    MATCH          exit code 0 — every method in the contract is served by the server
    DRIFT          exit code 1 — the contract declares an endpoint the server does not serve
    UNMEASURABLE   exit code 2 — neither source could be read (no network, silent server,
                   broken JSON, unknown hash scheme)

The third state must be LOUDER than the second, and must never fall silent into green. A
measurement that reports "fine" exactly when it measured nothing makes its green meaningless: it
does not say "fine", it says "I do not know" in the voice of "fine".

Two sources, read in order:

1. `/openapi.json`, the full specification. Gives the most detail (which verbs a path accepts).
   On api.orilife.io it is admin-only since 2026-12, so it answers 404 there.
2. `/api/health/routes`, a public list of short hashes, one per endpoint: the first 16 hex
   characters of sha256("VERB /path"). The gate hashes each contract method the same way and
   looks it up. A hash list cannot say which verbs a path DOES accept, only whether this exact
   verb and path is served; that is all the gate needs.

Why this measurement is needed. A hand-written `CONTRACT.md` drifted away from the server for
nineteen days: the version written on 2026-08-20 claimed `/api/identify/auto`,
`/.well-known/orilife.json` and `/llms.txt` all answered 404; measured again on 2026-09-08 they
answered 405 (the endpoint exists, it only takes POST), 200 and 200. Nothing reported it during
those nineteen days — the copy died in silence, and readers TRUSTED it.

This is DIFFERENT from `tools/generate.py --check`. That one asks "does the generated code match
the contract" (runs offline, always answers). This one asks "does the contract match the server"
(needs the network, sometimes cannot answer). Two different questions, two different gates; do
not merge them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTRACT = os.path.join(ROOT, "contract", "methods.json")

MATCH, DRIFT, UNMEASURABLE = 0, 1, 2

ROUTE_HASH_SCHEME = "sha256-hex16"
ROUTE_HASH_LEN = 16


def fetch_json(url: str, timeout: float):
    """Return (document, failure reason). Exactly one of the two is not None."""
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "orilife-sdk-drift-check"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return None, f"the server answered {e.code} at {url}"
    except urllib.error.URLError as e:
        return None, f"could not reach {url}: {e.reason}"
    except (ValueError, TimeoutError) as e:
        return None, f"the document at {url} could not be read: {e}"


def route_hash(verb: str, path: str) -> str:
    """Same formula as the server's `route_index.route_hash`."""
    raw = f"{verb.upper()} {path}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:ROUTE_HASH_LEN]


def check_against_openapi(methods, spec):
    """Return (problems, summary) or (None, reason) when the document is not usable."""
    paths = spec.get("paths") if isinstance(spec, dict) else None
    if not isinstance(paths, dict) or not paths:
        return None, "the downloaded specification has no `paths` section"
    problems = []
    for method in methods:
        declared = paths.get(method["path"])
        if declared is None:
            problems.append((method, "not in /openapi.json"))
        elif method["verb"].lower() not in {k.lower() for k in declared}:
            have = ", ".join(sorted(k.upper() for k in declared))
            problems.append((method, "the server only accepts %s" % have))
    info = spec.get("info", {})
    summary = "%s v%s, OpenAPI %s; the server declares %d paths" % (
        info.get("title", "?"), info.get("version", "?"), spec.get("openapi", "?"), len(paths))
    return problems, summary


def check_against_route_index(methods, index):
    """Return (problems, summary) or (None, reason) when the document is not usable."""
    if not isinstance(index, dict):
        return None, "the route index is not a JSON object"
    scheme = index.get("scheme")
    if scheme != ROUTE_HASH_SCHEME:
        return None, "the route index uses scheme %r, this gate only knows %r" % (
            scheme, ROUTE_HASH_SCHEME)
    hashes = index.get("hashes")
    if not isinstance(hashes, list) or not hashes:
        return None, "the route index has no `hashes` list"
    served = set(hashes)
    problems = [(m, "not in /api/health/routes") for m in methods
                if route_hash(m["verb"], m["path"]) not in served]
    summary = "route index %s; the server serves %d endpoints" % (scheme, len(served))
    return problems, summary


def measure(methods, base_url: str, timeout: float, fetch=fetch_json):
    """Return (state, source, summary, problems, reasons). Tries /openapi.json, then the index."""
    base = base_url.rstrip("/")
    reasons = []
    sources = (("/openapi.json", check_against_openapi),
               ("/api/health/routes", check_against_route_index))
    for suffix, check in sources:
        doc, why = fetch(base + suffix, timeout)
        if doc is None:
            reasons.append(why)
            continue
        problems, summary = check(methods, doc)
        if problems is None:
            reasons.append("%s: %s" % (suffix, summary))
            continue
        return (DRIFT if problems else MATCH), suffix, summary, problems, reasons
    return UNMEASURABLE, None, None, [], reasons


def main(argv, fetch=fetch_json) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=None,
                        help="defaults to the value in contract/methods.json")
    parser.add_argument("--timeout", type=float, default=20.0)
    opts = parser.parse_args(argv)

    with open(CONTRACT, encoding="utf-8") as fh:
        contract = json.load(fh)
    base_url = opts.base_url or contract["base_url"]
    methods = [m for m in contract["methods"] if m.get("generated", True)]

    state, source, summary, problems, reasons = measure(methods, base_url, opts.timeout, fetch)
    for why in reasons:
        print("note: %s" % why, file=sys.stderr)

    if state == UNMEASURABLE:
        print("UNMEASURABLE — neither /openapi.json nor /api/health/routes could be used",
              file=sys.stderr)
        print("This gate did NOT run this time. Do not read it as 'nothing drifted'.", file=sys.stderr)
        return UNMEASURABLE

    print("measured %s via %s — %s" % (base_url, source, summary))

    if state == DRIFT:
        print("DRIFT — the contract declares endpoints this server does not serve:", file=sys.stderr)
        for method, why in problems:
            print("  %-24s %s %s   <- %s" % (method["name"], method["verb"], method["path"], why),
                  file=sys.stderr)
        print("Fix contract/methods.json and run tools/generate.py, OR find out from the server"
              " side why an endpoint that was handed over has disappeared.", file=sys.stderr)
        return DRIFT

    wrapped = {m["path"] for m in methods}
    print("MATCH — every method in the contract is served by the server")
    print("        %d SDK methods on %d paths." % (len(methods), len(wrapped)))
    print("        The server serving more is NOT an error: the SDK deliberately wraps what an")
    print("        integration needs; call anything else directly with request().")
    return MATCH


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
