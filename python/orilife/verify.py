"""INDEPENDENT verification — works without trusting OriLife, without a network, without a model.

This is the most important part of the package, and also the smallest.

A traceability system is only as trustworthy as an outsider's ability to check it. If the only way
to know whether a record is real is to ask the very server that produced it, the system proves
nothing — it is repeating its own claim. This file is the way out of that loop: hand it a record
in JSON, downloaded from anywhere, and a hash read off a Cardano block explorer, and the functions
here say whether that record is really the thing that hashed to that number.

Standard library only. No network, no dependencies, no state. Reading this file end to end takes
about ten minutes and shows you the whole computation — that is the point, because a verifier you
have to take on faith is worthless.

Four operations, and the boundary between them matters, because mixing the first two is the most
common mistake:

  entity_code()      derives the human-readable CODE from an internal id plus coarse coordinates.
                     Uses blake2b.
  record_hash()      hashes a RECORD for anchoring on chain. Uses the algorithm the record itself
                     declares.
  verify_record()    checks whether a record matches the hash that was anchored.
  verify_anchor_proof()
                     checks whether one event sits in a batch whose single root was anchored.

The first two use DIFFERENT hash functions, and that is not an oversight. Codes are already
printed on QR labels and already sit in the metadata of every past anchoring, so they must never
change; the record hash, by contrast, has an upgrade path (see `record_algorithm`). "Harmonising"
the two onto one hash function would break every code already out in the world.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable, Optional, Sequence

__all__ = [
    "geohash", "entity_code", "canonical_json", "hash_bytes", "sha256_of",
    "record_algorithm", "record_hash", "verify_record", "verify_anchor_proof", "verify_content_id",
    "missing_fields", "summarize",
    "RECORD_VERSION", "HASH_ALGORITHM", "HASH_ALGORITHM_LEGACY", "ANCHOR_PROOF_RULE",
]

_GEOHASH_ALPHABET = "0123456789bcdefghjkmnpqrstuvwxyz"
# Crockford base32: I, L, O and U are dropped so that a person reading a code by eye cannot
# confuse them with 1 and 0.
_CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

RECORD_VERSION = 2
HASH_ALGORITHM = "sha3-256"            # records created from 2026-08 onwards
HASH_ALGORITHM_LEGACY = "blake2b-256"  # v=1 records, before 2026-08, which declare nothing
ANCHOR_PROOF_RULE = "mmr-sha3-256-salted"   # how a batch of events becomes one root

# The table of ALLOWED algorithms. Adding a line here is the only way to make this verifier accept
# a new one. An algorithm outside the table returns false and does NOT quietly fall back to the
# default — falling back would open the exact door that self-declared algorithms exist to close.
_HASHERS = {
    "sha3-256": lambda b: hashlib.sha3_256(b).hexdigest(),
    "blake2b-256": lambda b: hashlib.blake2b(b, digest_size=32).hexdigest(),
}


def geohash(lat: float, lon: float, precision: int = 7) -> str:
    """Standard geohash (Niemeyer's algorithm). Seven characters is roughly a 150 m cell — enough
    to say "which area", not enough to point at one trunk. That is why the public code carries
    exactly seven."""
    lat_range = [-90.0, 90.0]
    lon_range = [-180.0, 180.0]
    out: list = []
    bit = 0
    acc = 0
    even = True
    while len(out) < precision:
        if even:
            mid = (lon_range[0] + lon_range[1]) / 2
            if lon > mid:
                acc |= 1 << (4 - bit)
                lon_range[0] = mid
            else:
                lon_range[1] = mid
        else:
            mid = (lat_range[0] + lat_range[1]) / 2
            if lat > mid:
                acc |= 1 << (4 - bit)
                lat_range[0] = mid
            else:
                lat_range[1] = mid
        even = not even
        if bit < 4:
            bit += 1
        else:
            out.append(_GEOHASH_ALPHABET[acc])
            bit = 0
            acc = 0
    return "".join(out)


def _crockford(data: bytes, n_chars: int) -> str:
    number = int.from_bytes(data, "big")
    total_bits = len(data) * 8
    chars = []
    for i in range(n_chars):
        shift = total_bits - 5 * (i + 1)
        if shift < 0:
            index = (number << (-shift)) & 0x1F
        else:
            index = (number >> shift) & 0x1F
        chars.append(_CROCKFORD_ALPHABET[index])
    return "".join(chars)


def entity_code(entity_id: str, gps: Optional[Sequence[float]] = None) -> str:
    """The stable public code of one individual: `ORI-<geohash7>-<8 characters>`.

    Stable in the internal id and the coarse position, so the same individual always gets the same
    code. Without coordinates the middle section is seven zeroes — the code still works, it just
    loses the hint about the area.

    Use it to CROSS-CHECK: take the code printed on a slip, call this function with the id the
    server returned, and the two strings must be identical. A mismatch means one of the two ends
    has changed.
    """
    digest = hashlib.blake2b(entity_id.encode("utf-8"), digest_size=8).digest()
    suffix = _crockford(digest, 8)
    if gps and len(gps) == 2 and gps[0] is not None and gps[1] is not None:
        cell = geohash(float(gps[0]), float(gps[1]), 7)
    else:
        cell = "0000000"
    return f"ORI-{cell}-{suffix}"


def canonical_json(record: dict) -> bytes:
    """DETERMINISTIC serialisation: keys sorted, no stray whitespace, non-ASCII letters left alone.

    All three choices are mandatory and all three have caused real incidents in other systems: a
    different key order, one space after a colon, or an accented letter turned into `\\uXXXX` —
    each is enough to shift the hash while the content is identical. A record that does not match
    its hash is read as tampered with, not as differently serialised.
    """
    return json.dumps(record, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def hash_bytes(data: bytes, algorithm: str = HASH_ALGORITHM) -> str:
    """Hash `data`. An algorithm outside the allowed table raises ValueError; it never falls back
    to the default."""
    fn = _HASHERS.get((algorithm or "").strip().lower())
    if fn is None:
        raise ValueError(f"unsupported hash algorithm: {algorithm!r} (known: {sorted(_HASHERS)})")
    return fn(data)


def record_algorithm(record: dict) -> str:
    """The hash algorithm OF THIS PARTICULAR RECORD — read from the record, not guessed from a date.

    Records from v2 onwards declare it in `hash_alg`. Older records have no such key: `v<=1` means
    blake2b. A record with no `v` at all is treated as v=1 too — the older a record is the more
    fields it lacks, so the default has to lean towards the past for history to stay checkable.
    """
    declared = str(record.get("hash_alg") or "").strip().lower()
    if declared:
        return declared
    try:
        version = int(record.get("v") or 1)
    except (TypeError, ValueError):
        version = 1
    return HASH_ALGORITHM_LEGACY if version <= 1 else HASH_ALGORITHM


def record_hash(record: dict) -> str:
    """Hash a record with the CURRENT algorithm. Use it when building a new record yourself.

    To CHECK an existing record call `verify_record` instead of comparing against this by hand: an
    old record was hashed with blake2b, so comparing it against sha3 will differ, and that
    difference reads as "tampered with".
    """
    return hash_bytes(canonical_json(record), HASH_ALGORITHM)


def verify_record(record: dict, expected_hash: str) -> bool:
    """Is this record really the thing that hashed to `expected_hash`?

    This is the function for the person doing the checking. Feed it record JSON pulled from
    storage and the number shown on a block explorer, get back True or False. It picks the
    algorithm from the record itself, so the checker does NOT need to know which era the record
    comes from.

    There is no downgrade path: the `hash_alg` key sits INSIDE the hashed bytes, so editing it to
    force a weaker algorithm has already changed the content, and the hash no longer matches.
    """
    if not isinstance(record, dict) or not expected_hash or not isinstance(expected_hash, str):
        return False
    try:
        got = hash_bytes(canonical_json(record), record_algorithm(record))
    except ValueError:
        return False
    return got == expected_hash.strip().lower()


_HEX64 = re.compile(r"[0-9a-f]{64}")
_MAX_SAFE_INTEGER = 2 ** 53 - 1        # above this JavaScript cannot tell two integers apart


def _bytes32(value: Any) -> bytes:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise ValueError("expected 64 lowercase hex characters")
    return bytes.fromhex(value)


def _integer(value: Any, low: int, high: int) -> int:
    # `True` is an int in Python; a proof that says so is malformed, not "index 1".
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError("expected an integer in range")
    return value


def _same_everywhere(value: Any) -> None:
    """Raise unless every JSON reader turns this value back into the same text.

    Fractions, NaN and integers above 2^53 - 1 are printed differently from one language to the
    next, so a proof holding one would pass for one checker and fail for another.
    """
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("expected text keys")
            _same_everywhere(item)
    elif isinstance(value, list):
        for item in value:
            _same_everywhere(item)
    elif value is not None and not isinstance(value, (str, bool)):
        _integer(value, -_MAX_SAFE_INTEGER, _MAX_SAFE_INTEGER)


def _sha3(*parts: bytes) -> bytes:
    return hashlib.sha3_256(b"".join(parts)).digest()


def verify_anchor_proof(proof: dict, anchored_root: str, anchored_leaf_count: int) -> bool:
    """Does this event really belong to the batch whose root was written on chain?

    `proof` is the body of `GET /api/me/anchor-events/{event_id}/proof`. The other two arguments
    must come from the CHAIN, read by you from the transaction `proof["root_tx"]` (see VERIFY.md,
    step 6). Passing `proof["merkle_root"]` and `proof["leaf_count"]` back in proves nothing: that
    only checks the proof against itself. The leaf count matters as much as the root, because it
    fixes the shape of the tree and therefore which position the event is allowed to claim.

    This function does NOT look at who wrote the transaction. Anybody can put a root of their own on
    chain. Before you believe True, check that the output you read carries the anchor token listed in
    VERIFY.md, step 6, on the network listed there.

    Any malformed, missing or inconsistent field gives False, never an exception.
    """
    try:
        if proof["rule"] != ANCHOR_PROOF_RULE:
            return False
        # `event` is for reading, `event_canonical` is what was hashed. Serialise the one and compare
        # it with the other letter by letter: parsing the text instead would let a repeated key or a
        # stray space through, and then someone could show one thing and prove another.
        _same_everywhere(proof["event"])
        text = canonical_json(proof["event"])
        if text != proof["event_canonical"].encode("utf-8"):
            return False
        record = _sha3(text)
        if record != _bytes32(proof["record_hash"]):
            return False

        count = _integer(proof["leaf_count"], 1, _MAX_SAFE_INTEGER)
        if count != _integer(anchored_leaf_count, 1, _MAX_SAFE_INTEGER):
            return False
        at = _integer(proof["leaf_index"], 0, count - 1)
        # Every 1 bit of the leaf count is one complete tree, tallest first. Walk them to find the
        # one this leaf falls in; `at` becomes its position inside that tree.
        heights = [b for b in range(count.bit_length() - 1, -1, -1) if count >> b & 1]
        peak_index = 0
        while at >= 1 << heights[peak_index]:
            at -= 1 << heights[peak_index]
            peak_index += 1
        peaks, path = proof["peaks"], proof["path"]
        if not isinstance(peaks, list) or not isinstance(path, list):
            return False
        if (_integer(proof["peak_index"], 0, len(heights) - 1) != peak_index
                or len(path) != heights[peak_index] or len(peaks) != len(heights)):
            return False
        peaks = [_bytes32(p) for p in peaks]

        node = _sha3(b"\x00", _bytes32(proof["salt"]), record)
        if node != _bytes32(proof["leaf_hash"]):
            return False
        for step in path:
            # The side is dictated by the position, not chosen by whoever wrote the proof.
            if _integer(step["direction"], 0, 1) != at & 1:
                return False
            sibling = _bytes32(step["sibling"])
            node = _sha3(b"\x01", sibling, node) if at & 1 else _sha3(b"\x01", node, sibling)
            at >>= 1
        root = _sha3(b"\x02", len(peaks).to_bytes(4, "big"), *peaks)
        return (node == peaks[peak_index] and root == _bytes32(proof["merkle_root"])
                and root == _bytes32(anchored_root.strip().lower()))
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return False


def verify_content_id(data: bytes, content_id: str) -> bool:
    """Are the bytes you downloaded really the bytes this content address points at?

    OriLife's storage is content-addressed: a file's identifier is derived from the bytes of that
    file. Which means a checker does not have to trust the store — download the bytes, hash them
    again, compare with the address.

    NOTE: this function does NOT rebuild the address. It needs a `sha256` field carried alongside
    the record to compare against; the content-address format has several versions, and guessing
    the wrong one would report "invalid" for a perfectly good file — a false alarm in a verifier
    is worse than no verifier, because it teaches people to ignore warnings. Use `sha256_of()` and
    compare against the record's `sha256` field yourself.
    """
    raise NotImplementedError(
        "The content-address format has several versions — use sha256_of(data) and compare it "
        "with the `images[i].sha256` field in the record. See VERIFY.md."
    )


def sha256_of(data: bytes) -> str:
    """SHA-256 of a blob, lowercase hex — to compare with the `sha256` field in a record."""
    return hashlib.sha256(data).hexdigest()


def missing_fields(record: dict, required: Iterable[str] = ()) -> list:
    """Which required fields are absent. By default checks the minimum set of an individual record.

    It exists so that an automated checker can tell apart two very different situations: a
    COMPLETE record whose hash does not match (suspect tampering) and a record MISSING fields
    (more likely a truncated download or the wrong fragment).
    """
    required = tuple(required) or ("v", "code", "gps", "enrolled_at", "images")
    return [k for k in required if k not in record]


def summarize(record: dict, expected_hash: Optional[str] = None) -> dict:
    """A one-line summary for command-line tools and for agents: what this record says, and
    whether it matches."""
    images: Any = record.get("images") or []
    return {
        "code": record.get("code"),
        "version": record.get("v"),
        "algorithm": record_algorithm(record),
        "enrolled_at": record.get("enrolled_at"),
        "n_images": len(images) if isinstance(images, (list, tuple)) else 0,
        "has_3d": bool(record.get("model3d")),
        "missing_fields": missing_fields(record),
        "hash_matches": (verify_record(record, expected_hash)
                         if expected_hash else None),
    }
