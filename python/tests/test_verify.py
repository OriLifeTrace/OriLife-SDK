"""The verifier has to produce EXACTLY the numbers production produced — not close, not "about".

`vectors.json` comes from the same code that runs on the OriLife server. If the verifier here ever
drifts away from those numbers, every record already anchored on chain would read as "tampered
with" while nobody tampered with anything — and a verifier that raises false alarms is worse than
no verifier, because it teaches people to ignore warnings.

Runs offline. No network, no dependencies, no server needed.
"""
from __future__ import annotations

import copy
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _contract import load  # noqa: E402
from orilife import verify  # noqa: E402

V = load("vectors.json")


def test_codes_match_the_production_generator():
    for case in V["codes"]:
        got = verify.entity_code(case["entity_id"], case["gps"])
        assert got == case["code"], f"{case['entity_id']}: {got} ≠ {case['code']}"


def test_a_code_without_coordinates_still_has_a_shape():
    code = verify.entity_code("khong-toa-do", None)
    assert code.startswith("ORI-0000000-")
    assert len(code) == len("ORI-") + 7 + 1 + 8


def test_the_same_entity_always_gets_the_same_code():
    a = verify.entity_code("cay-so-47", [11.5449, 107.4123])
    b = verify.entity_code("cay-so-47", [11.5449, 107.4123])
    assert a == b


def test_canonical_json_is_byte_stable_across_key_order():
    """The same content with keys inserted in another order must produce the same bytes."""
    record = V["record"]
    shuffled = dict(reversed(list(record.items())))
    assert verify.canonical_json(record) == verify.canonical_json(shuffled)


def test_canonical_json_keeps_non_ascii_letters_as_themselves():
    """Turning an accented letter into `\\uXXXX` changes the bytes, and changed bytes change the
    hash. A real record name is used here, because real names carry accents."""
    name = V["record"]["name"]
    raw = verify.canonical_json({"name": name})
    assert name.encode("utf-8") in raw
    assert b"\\u" not in raw


def test_record_hash_matches_production():
    assert verify.record_hash(V["record"]) == V["record_hash_sha3_256"]


def test_verify_accepts_the_real_record_and_hash():
    assert verify.verify_record(V["record"], V["record_hash_sha3_256"]) is True


def test_verify_still_reads_the_old_records():
    """Records anchored before 2026-08 used the older algorithm and must NOT be re-hashed. They
    still have to be checkable today."""
    assert verify.record_algorithm(V["record_v1"]) == verify.HASH_ALGORITHM_LEGACY
    assert verify.verify_record(V["record_v1"], V["record_v1_hash_blake2b_256"]) is True


def test_one_changed_character_breaks_the_hash():
    tampered = dict(V["record"], name=str(V["record"].get("name", "")) + " ")
    assert verify.verify_record(tampered, V["record_hash_sha3_256"]) is False


def test_downgrading_the_declared_algorithm_does_not_help_an_attacker():
    """`hash_alg` sits INSIDE the hashed bytes, so editing it changes the content as well."""
    weakened = dict(V["record"], hash_alg=verify.HASH_ALGORITHM_LEGACY)
    assert verify.verify_record(weakened, V["record_hash_sha3_256"]) is False


def test_an_unknown_algorithm_is_refused_not_defaulted():
    """Falling back to the default on an unknown algorithm opens the exact door that a
    self-declared algorithm exists to close."""
    strange = dict(V["record"], hash_alg="rot13")
    assert verify.verify_record(strange, V["record_hash_sha3_256"]) is False


def test_garbage_input_returns_false_instead_of_raising():
    """The verifier runs inside somebody else's loop — raising here would crash their tool."""
    assert verify.verify_record(None, "abc") is False
    assert verify.verify_record({}, "") is False
    assert verify.verify_record({"v": 1}, None) is False


def test_summary_tells_a_tool_what_it_is_looking_at():
    s = verify.summarize(V["record"], V["record_hash_sha3_256"])
    assert s["hash_matches"] is True
    assert s["code"] == V["record"]["code"]
    assert s["missing_fields"] == []


def test_summary_separates_a_short_record_from_a_tampered_one():
    """A record MISSING fields and a COMPLETE record with a wrong hash are two different cases."""
    short = {"v": 2, "code": "ORI-0000000-AAAAAAAA"}
    s = verify.summarize(short, "0" * 64)
    assert s["missing_fields"], "it has to say which fields are missing"
    assert s["hash_matches"] is False


def test_content_id_helper_refuses_to_guess():
    try:
        verify.verify_content_id(b"x", "ln1q_abc")
    except NotImplementedError as e:
        assert "sha256_of" in str(e)
    else:
        raise AssertionError("it must refuse to guess the content-address format")


def test_sha256_helper_is_the_plain_one():
    assert verify.sha256_of(b"abc") == hashlib.sha256(b"abc").hexdigest()


def _seven(name="leaf 5 of 7"):
    """A fresh copy of one batch proof, with the two values that were anchored for it."""
    case = next(c for c in V["anchor_proofs"] if c["name"] == name)
    return copy.deepcopy(case["proof"]), case["anchored_root"], case["anchored_leaf_count"]


def _build(event, salt, claimed=None):
    """A proof for a batch of one, built here from the written rule. `claimed` is what is displayed."""
    def h(*parts):
        return hashlib.sha3_256(b"".join(parts)).digest()

    text = verify.canonical_json(event).decode("utf-8")
    record = h(text.encode("utf-8"))
    leaf = h(b"\x00", salt, record)
    root = h(b"\x02", (1).to_bytes(4, "big"), leaf).hex()
    return {
        "rule": verify.ANCHOR_PROOF_RULE, "event": event if claimed is None else claimed,
        "event_canonical": text, "record_hash": record.hex(), "salt": salt.hex(),
        "leaf_hash": leaf.hex(), "leaf_index": 0, "leaf_count": 1, "peak_index": 0,
        "path": [], "peaks": [leaf.hex()], "merkle_root": root,
    }, root


def test_every_batch_case_gives_the_expected_answer():
    answers = [case["expected"] for case in V["anchor_proofs"]]
    assert answers.count(True) >= 9 and answers.count(False) >= 17
    for case in V["anchor_proofs"]:
        assert verify.verify_anchor_proof(
            case["proof"], case["anchored_root"], case["anchored_leaf_count"]) is case["expected"], case["name"]


def test_batch_event_holding_what_json_does_not_have_is_refused():
    """NaN and a float that looks whole exist in Python but not in the text another reader gets."""
    for value in (float("nan"), float("inf"), 1.0, -0.0, {1: "x"}, (1,)):
        proof, root = _build({"n": value}, bytes(32))
        assert verify.verify_anchor_proof(proof, root, 1) is False, value


def test_batch_root_copied_from_an_explorer_may_be_upper_case_or_padded():
    proof, root, count = _seven()
    assert verify.verify_anchor_proof(proof, f"  {root.upper()}\n", count) is True


def test_batch_proof_is_held_against_the_chain_not_against_itself():
    """A proof that agrees with itself is easy to make. Only the two anchored values settle it."""
    proof, root, count = _seven()
    other = V["anchor_proofs"][0]["anchored_root"]
    assert verify.verify_anchor_proof(proof, other, count) is False
    for wrong in (count - 1, count + 1, 0, str(count), None, True):
        assert verify.verify_anchor_proof(proof, root, wrong) is False, wrong
    for wrong in (None, "", root[:-1], root + "0", 7):
        assert verify.verify_anchor_proof(proof, wrong, count) is False, wrong


def test_batch_proof_breaks_when_any_field_is_altered():
    flip = lambda h: ("0" if h[0] != "0" else "1") + h[1:]  # noqa: E731
    for field in ("record_hash", "salt", "leaf_hash", "merkle_root"):
        proof, root, count = _seven()
        proof[field] = flip(proof[field])
        assert verify.verify_anchor_proof(proof, root, count) is False, field
    for i in range(3):
        proof, root, count = _seven()
        proof["peaks"][i] = flip(proof["peaks"][i])
        assert verify.verify_anchor_proof(proof, root, count) is False, f"peaks[{i}]"
    for field, value in (("rule", "other"), ("leaf_index", 4), ("leaf_index", 7), ("leaf_index", -1),
                         ("leaf_index", 5.0), ("leaf_count", 6), ("peak_index", 0), ("peak_index", True),
                         ("path", []), ("path", None), ("peaks", "x"), ("event", {})):
        proof, root, count = _seven()
        proof[field] = value
        assert verify.verify_anchor_proof(proof, root, count) is False, (field, value)
    good = _seven()[0]["path"][0]["sibling"]
    for field, value in (("sibling", "0" * 64), ("sibling", "zz"), ("sibling", good + "\n"), ("direction", 0),
                         ("direction", True)):
        proof, root, count = _seven()
        proof["path"][0][field] = value
        assert verify.verify_anchor_proof(proof, root, count) is False, (field, value)
    proof, root, count = _seven()
    proof["path"].append(proof["path"][0])
    assert verify.verify_anchor_proof(proof, root, count) is False
    for field in list(_seven()[0]):
        if field in ("anchor_mode", "event_id"):        # labels, not evidence
            continue
        proof, root, count = _seven()
        del proof[field]
        assert verify.verify_anchor_proof(proof, root, count) is False, f"without {field}"


def test_batch_proof_ties_the_displayed_event_to_the_hashed_text():
    """Showing one event while proving another has to fail, even when every hash is right."""
    salt = bytes(range(32))
    honest, root = _build({"kind": "care", "note": "bón phân"}, salt)
    assert verify.verify_anchor_proof(honest, root, 1) is True
    swapped, root = _build({"kind": "care", "note": "bón phân"}, salt, claimed={"kind": "harvest"})
    assert verify.verify_anchor_proof(swapped, root, 1) is False


def test_batch_proof_refuses_a_root_built_over_the_wrong_shape():
    """Here the anchored root really is the hash of these peaks, so every hash agrees. Only the shape
    that the leaf count dictates is broken, which is what a dishonest batch builder would try."""
    leaf = bytes.fromhex(_build({"kind": "care"}, bytes(32))[0]["leaf_hash"])

    def anchored_over(*peaks):
        return hashlib.sha3_256(b"\x02" + len(peaks).to_bytes(4, "big") + b"".join(peaks)).hexdigest()

    short = _build({"kind": "care"}, bytes(32))[0]          # four leaves claimed, no path to climb
    short.update(leaf_count=4)
    assert verify.verify_anchor_proof(short, short["merkle_root"], 4) is False
    extra = _build({"kind": "care"}, bytes(32))[0]          # one leaf claimed, two trees shown
    extra.update(peaks=[leaf.hex(), "ab" * 32], merkle_root=anchored_over(leaf, b"\xab" * 32))
    assert verify.verify_anchor_proof(extra, extra["merkle_root"], 1) is False


def test_batch_proof_garbage_returns_false_instead_of_raising():
    deep = "[" * 200_000 + "]" * 200_000
    nested: list = []
    for _ in range(200_000):
        nested = [nested]
    for junk in (None, [], "x", 7, {}, dict(_seven()[0], event_canonical=deep),
                 dict(_seven()[0], event_canonical="{"), dict(_seven()[0], event_canonical=None),
                 dict(_seven()[0], event=nested)):
        assert verify.verify_anchor_proof(junk, "0" * 64, 7) is False


def test_the_verifier_touches_no_network(monkeypatch):
    """The READ half must work offline — that is an operating condition, not a rare case.

    A buyer standing in an orchard with a flickering signal still has to be able to check the label
    in hand. So this blocks it at the root: opening a socket is forbidden, then exactly the
    functions a checker would call are run. Raising here means the verifier quietly called out.
    """
    import socket

    def _forbidden(*a, **kw):
        raise AssertionError("the verifier just opened a network connection — it must run offline")

    monkeypatch.setattr(socket, "socket", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)

    assert verify.entity_code("cay-so-47", [11.5449, 107.4123]).startswith("ORI-")
    assert verify.record_hash(V["record"]) == V["record_hash_sha3_256"]
    assert verify.verify_record(V["record"], V["record_hash_sha3_256"]) is True
    assert verify.summarize(V["record"], V["record_hash_sha3_256"])["hash_matches"] is True
    assert verify.verify_anchor_proof(*_seven()) is True
