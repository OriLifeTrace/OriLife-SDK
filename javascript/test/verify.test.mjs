/**
 * The JavaScript build must produce EXACTLY the numbers production produces — the same vector set
 * the Python build is checked against.
 *
 * Two independent implementations agreeing on one vector set is far stronger evidence than one
 * implementation checking itself: a bug now has to appear identically in both languages to slip
 * through.
 *
 * Run it with: node --test  (nothing to install)
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';

import { blake2b, sha3_256 } from '../src/hash.js';
import * as verify from '../src/verify.js';
import { load } from './_contract.mjs';

const V = load('vectors.json');

test('SHA3-256 matches the standard FIPS 202 vectors', () => {
  assert.equal(sha3_256(''), 'a7ffc6f8bf1ed76651c14756a061d662f580ff4de43b49fa82d80a4b80f8434a');
  assert.equal(sha3_256('abc'), '3a985da74fe225b2045c172d6bd390bd855f086e3e9d525b46bfe24511431532');
  assert.equal(
    sha3_256('abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq'),
    '41c0dba2a9d6240849100376a8235e2c82e1b9998a999e21db32dd97496d3376',
  );
});

test('BLAKE2b takes an output length, it does not truncate BLAKE2b-512', () => {
  assert.equal(blake2b('', 32), '0e5751c026e543b2e8ab2eb06099daa1d1e5df47778f7787faab45cdf12fe3a8');
  assert.equal(blake2b('abc', 32), 'bddd813c634239723171ef3fee98579b94964e3bb1cb3e427262c8c068d52319');
  // Slicing the 64-byte digest does NOT give the 32-byte one — the length is in the initial value.
  assert.notEqual(blake2b('abc', 64).slice(0, 64), blake2b('abc', 32));
});

test('entity codes match the generator running in production', () => {
  for (const c of V.codes) assert.equal(verify.entityCode(c.entity_id, c.gps), c.code, c.entity_id);
});

test('a code with no coordinates still has the right shape', () => {
  const code = verify.entityCode('no-coordinates', null);
  assert.ok(code.startsWith('ORI-0000000-'));
  assert.equal(code.length, 4 + 7 + 1 + 8);
});

test('deterministic serialisation: the order keys come in does not change the result', () => {
  const shuffled = Object.fromEntries(Object.entries(V.record).reverse());
  assert.equal(verify.canonicalJson(V.record), verify.canonicalJson(shuffled));
});

test('non-ASCII text survives verbatim, never as \\uXXXX', () => {
  // Real records carry Vietnamese names, so the sample text comes from the shared vectors rather
  // than from a literal typed here: the bytes under test are the bytes production hashes.
  const raw = verify.canonicalJson({ name: V.record.name });
  assert.ok(raw.includes(V.record.name));
  assert.ok(!raw.includes('\\u'));
});

test('record hashes match production', () => {
  assert.equal(verify.recordHash(V.record), V.record_hash_sha3_256);
  assert.equal(verify.verifyRecord(V.record, V.record_hash_sha3_256), true);
});

test('old records stay verifiable, without being rehashed', () => {
  assert.equal(verify.recordAlgorithm(V.record_v1), verify.HASH_ALGORITHM_LEGACY);
  assert.equal(verify.verifyRecord(V.record_v1, V.record_v1_hash_blake2b_256), true);
});

test('changing one character breaks the hash', () => {
  const tampered = { ...V.record, name: `${V.record.name} ` };
  assert.equal(verify.verifyRecord(tampered, V.record_hash_sha3_256), false);
});

test('downgrading the algorithm declared in a record does not help a forger', () => {
  const weakened = { ...V.record, hash_alg: verify.HASH_ALGORITHM_LEGACY };
  assert.equal(verify.verifyRecord(weakened, V.record_hash_sha3_256), false);
});

test('an unknown algorithm is refused, with no fallback to the default', () => {
  assert.equal(verify.verifyRecord({ ...V.record, hash_alg: 'rot13' }, V.record_hash_sha3_256), false);
});

test('junk input returns false instead of throwing', () => {
  assert.equal(verify.verifyRecord(null, 'abc'), false);
  assert.equal(verify.verifyRecord({}, ''), false);
  assert.equal(verify.verifyRecord({ v: 1 }, null), false);
});

test('the summary separates a record missing fields from a record that was altered', () => {
  const ok = verify.summarize(V.record, V.record_hash_sha3_256);
  assert.equal(ok.hashMatches, true);
  assert.deepEqual(ok.missingFields, []);
  const short = verify.summarize({ v: 2, code: 'ORI-0000000-AAAAAAAA' }, '0'.repeat(64));
  assert.ok(short.missingFields.length > 0);
  assert.equal(short.hashMatches, false);
});

function batchCase(name = 'leaf 5 of 7') {
  const c = structuredClone(V.anchor_proofs.find((x) => x.name === name));
  return [c.proof, c.anchored_root, c.anchored_leaf_count];
}

/** A proof for a batch of one, built here from the written rule. `claimed` is what is displayed. */
function buildProof(event, claimed = event, text = verify.canonicalJson(event)) {
  const h = (...parts) => createHash('sha3-256').update(Buffer.concat(parts)).digest();
  const salt = Buffer.from(Array.from({ length: 32 }, (_, i) => i));
  const record = h(Buffer.from(text, 'utf8'));
  const leaf = h(Buffer.of(0), salt, record);
  const root = h(Buffer.of(2, 0, 0, 0, 1), leaf).toString('hex');
  return [{
    rule: verify.ANCHOR_PROOF_RULE, event: claimed, event_canonical: text,
    record_hash: record.toString('hex'), salt: salt.toString('hex'), leaf_hash: leaf.toString('hex'),
    leaf_index: 0, leaf_count: 1, peak_index: 0, path: [], peaks: [leaf.toString('hex')], merkle_root: root,
  }, root, 1];
}

test('every batch case gives the expected answer', () => {
  const count = (answer) => V.anchor_proofs.filter((c) => c.expected === answer).length;
  assert.ok(count(true) >= 9 && count(false) >= 17);
  for (const c of V.anchor_proofs) {
    assert.equal(verify.verifyAnchorProof(c.proof, c.anchored_root, c.anchored_leaf_count), c.expected, c.name);
  }
});

test('the leaf count on chain may be a BigInt, and is still compared exactly', () => {
  const [proof, root, count] = batchCase();
  assert.equal(verify.verifyAnchorProof(proof, root, BigInt(count)), true);
  assert.equal(verify.verifyAnchorProof(proof, root, BigInt(count) + 1n), false);
});

test('a batch event holding what JSON does not have is refused', () => {
  // NaN serialises to null and an undefined value drops its key, so each text below does agree.
  for (const [event, text] of [[{ n: NaN }, '{"n":null}'], [{ n: undefined }, '{}'], [{ n: 1n }, '{"n":1}']]) {
    assert.equal(verify.verifyAnchorProof(...buildProof(event, event, text)), false, text);
  }
});

test('a batch root copied from an explorer may be upper case or padded', () => {
  const [proof, root, count] = batchCase();
  assert.equal(verify.verifyAnchorProof(proof, `  ${root.toUpperCase()}\n`, count), true);
});

test('a batch proof is held against the chain, not against itself', () => {
  const [proof, root, count] = batchCase();
  assert.equal(verify.verifyAnchorProof(proof, V.anchor_proofs[0].anchored_root, count), false);
  for (const wrong of [count - 1, count + 1, 0, String(count), null, undefined, true]) {
    assert.equal(verify.verifyAnchorProof(proof, root, wrong), false, String(wrong));
  }
  for (const wrong of [null, undefined, '', root.slice(1), `${root}0`, 7]) {
    assert.equal(verify.verifyAnchorProof(proof, wrong, count), false, String(wrong));
  }
});

test('a batch proof breaks when any field is altered', () => {
  const flip = (h) => (h[0] === '0' ? '1' : '0') + h.slice(1);
  const broken = (label, change) => {
    const [proof, root, count] = batchCase();
    change(proof);
    assert.equal(verify.verifyAnchorProof(proof, root, count), false, label);
  };
  for (const f of ['record_hash', 'salt', 'leaf_hash', 'merkle_root']) broken(f, (p) => { p[f] = flip(p[f]); });
  for (const i of [0, 1, 2]) broken(`peaks[${i}]`, (p) => { p.peaks[i] = flip(p.peaks[i]); });
  for (const [f, v] of [['rule', 'other'], ['leaf_index', 4], ['leaf_index', 7], ['leaf_index', -1],
    ['leaf_index', 5.5], ['leaf_index', '5'], ['leaf_count', 6], ['peak_index', 0], ['peak_index', true],
    ['path', []], ['path', null], ['peaks', 'x'], ['event', {}]]) broken(`${f}=${v}`, (p) => { p[f] = v; });
  for (const [f, v] of [['sibling', '0'.repeat(64)], ['sibling', 'zz'], ['direction', 0],
    ['direction', true]]) broken(`path[0].${f}=${v}`, (p) => { p.path[0][f] = v; });
  broken('a longer path', (p) => { p.path.push(p.path[0]); });
  for (const f of Object.keys(batchCase()[0])) {
    if (f === 'anchor_mode' || f === 'event_id') continue; // labels, not evidence
    broken(`without ${f}`, (p) => { delete p[f]; });
  }
});

test('a batch proof ties the displayed event to the hashed text', () => {
  const event = { kind: 'care', note: 'bón phân' };
  assert.equal(verify.verifyAnchorProof(...buildProof(event)), true);
  assert.equal(verify.verifyAnchorProof(...buildProof(event, { kind: 'harvest' })), false);
  // A lone surrogate becomes U+FFFD in UTF-8, so two different texts would share one hash.
  const broken = { note: '\ud800' };
  assert.equal(verify.verifyAnchorProof(...buildProof(broken, broken, '{"note":"\ud800"}')), false);
});

test('a batch proof refuses a root built over the wrong shape', () => {
  // Here the anchored root really is the hash of these peaks, so every hash agrees. Only the shape
  // that the leaf count dictates is broken, which is what a dishonest batch builder would try.
  const [short, root] = buildProof({ kind: 'care' }); // four leaves claimed, no path to climb
  assert.equal(verify.verifyAnchorProof({ ...short, leaf_count: 4 }, root, 4), false);
  const peaks = [short.leaf_hash, 'ab'.repeat(32)]; // one leaf claimed, two trees shown
  const wide = createHash('sha3-256').update(Buffer.from(`0200000002${peaks.join('')}`, 'hex')).digest('hex');
  assert.equal(verify.verifyAnchorProof({ ...short, peaks, merkle_root: wide }, wide, 1), false);
});

test('a junk batch proof returns false instead of throwing', () => {
  const [proof] = batchCase();
  const deep = '['.repeat(200000) + ']'.repeat(200000);
  let nested = [];
  for (let i = 0; i < 200000; i += 1) nested = [nested];
  for (const junk of [null, undefined, [], 'x', 7, {}, { ...proof, event_canonical: deep },
    { ...proof, event_canonical: '{' }, { ...proof, event_canonical: null },
    { ...proof, event: nested }]) {
    assert.equal(verify.verifyAnchorProof(junk, '0'.repeat(64), 7), false);
  }
});

test('the verifier touches no network', () => {
  // The READ half must work offline — that is an operating condition, not a rare case. A buyer
  // standing in an orchard with a flickering signal still has to be able to check the label in hand.
  const realFetch = globalThis.fetch;
  globalThis.fetch = () => { throw new Error('the verifier just called the network — it must run offline'); };
  try {
    assert.ok(verify.entityCode('cay-so-47', [11.5449, 107.4123]).startsWith('ORI-'));
    assert.equal(verify.recordHash(V.record), V.record_hash_sha3_256);
    assert.equal(verify.verifyRecord(V.record, V.record_hash_sha3_256), true);
    assert.equal(verify.summarize(V.record, V.record_hash_sha3_256).hashMatches, true);
    assert.equal(verify.verifyAnchorProof(...batchCase()), true);
  } finally {
    globalThis.fetch = realFetch;
  }
});
