# MusterRemote

The cryptographic client core of the Muster iPhone and iPad companion (design section 3, the MusterRemote paragraph): the trust list and acceptance rules First, A and B, envelopes, requests, jobs, approvals, signed answers, canonical bytes, HPKE sealing, signing, the hub client, and the server-route spec's vectors checked in Swift.  A reopen is refused `reopen_unavailable` until Milestone 5 and spec section 17A (vector T23).

Dependencies:  Foundation and the system CryptoKit on Apple platforms.  The `swift-crypto` package dependency exists only so the same sources build and test on Linux (`swift test` in a container), where the toolchain has no CryptoKit module;  on Apple builds `canImport(CryptoKit)` wins and nothing from swift-crypto is linked into the product.  No networking, no URLs, no secrets, and no user-facing strings live here.

## Files

| File | What it holds |
| --- | --- |
| `Encoding.swift` | Canonical base64url (strict decode, no stray trailing bits), lowercase hex, and the strict `YYYY-MM-DDTHH:MM:SSZ` times of spec section 2. |
| `CanonicalBytes.swift` | The hand-written canonical encoder and strict parser of spec section 2;  never `JSONEncoder`, `.sortedKeys` or `JSONSerialization`. |
| `Keys.swift` | The 91-byte uncompressed P-256 `SubjectPublicKeyInfo`, fingerprints, `keyId`, strict DER `ECDSA-Sig-Value` parse and rebuild, signing and verifying. |
| `TrustList.swift` | `SignedTrustList` with every structural rule of spec sections 5 and 8 checked at parse. |
| `OwnerTrustFiles.swift` | The owner pin, owner history (spec section 10), and the reopen code's check group (spec section 9's printed display). |
| `TrustRules.swift` | `TrustChainVerifier`:  checks 1 to 7 in order, then the one rule that applies;  rule C is refused `reopen_unavailable`. |
| `Approvals.swift` | The approval of spec section 6, its eleven-line text, signing, the request document, and the phone's clock-estimate window (spec section 7). |
| `ApprovalChecker.swift` | The helper's check order Y2 to Y9 as a pure function, with the spec's exact refusal words. |
| `Requests.swift` | The plan, current and chain request documents and the framing limits of spec section 5. |
| `SignedAnswers.swift` | The signed answer envelope and bodies of spec section 13, the canonical plan objects, and the phone's plan check. |
| `SystemHPKE.swift`, `Sealing.swift` | iOS uses CryptoKit's HPKE implementation.  The portable engine compiles only on non-iOS hosts. |
| `ReadingEnvelope.swift` | `muster-reading/1` envelope verification and HPKE opening, `muster-pub/1` signed heartbeats with trust-list contradiction detection, and `ReadingAdmissionGuard` replay protection. |
| `ReadRequestEnvelope.swift` | `muster-read-request/1` device-signed, HPKE-sealed read-request envelopes verified against `device.requestKey` (never `approvalKey`) with 2-minute lifetime and trust-list checks. |
| `HubClient.swift` | The helper-level hub client protocol and its request and response types only. |
| `HubWireClient.swift` | The typed Muster Hub HTTP wire client matching `scripts/muster_hub/app.py` (including envelope publish, job claim, heartbeat, and trust-chain publish) over an injectable `HubHTTPTransport` protocol (no URLSession or live networking). |
| `RefusalWords.swift` | The typed refusal vocabulary:  error codes, `plan_refused` reasons, `chain_refused` reasons, outcomes. |

## Spec-ambiguity choices (fail closed)

Each choice below is a point where the spec is genuinely ambiguous or silent;  the reading taken is the one that fails closed.

1. **Escapes in the strict parser.**  The spec writes only two escapes (`\"` and `\`) and says nothing else is escaped.  The parser therefore reads only those two and refuses every other escape sequence, `\uXXXX`, `\/` and `\n` included.
2. **`-0` and leading zeros.**  The parser refuses `-0` and integers with a leading zero, because neither is a form the canonical encoder writes;  accepting them would let a parsed value re-encode to different bytes.
3. **Whitespace.**  The strict parser accepts insignificant JSON whitespace, because spec section 5 says formatting and key order of the input do not matter;  only signed or hashed objects are re-encoded, and those come from typed values, not the input bytes.
4. **Depth cap.**  The parser refuses nesting deeper than 64, so a hostile document cannot exhaust the stack.  No shape the spec defines comes close.
5. **Exact key sets.**  A chain entry carries exactly `body`, `ownerSignature` and `countersignatures`;  the body carries exactly the nine fields of spec section 8;  a device carries exactly its six fields;  `services` carries exactly its seven keys.  Unknown or missing keys are refused at parse (`bad_input` at P3).
6. **Rule C.**  Under version 5 as frozen, every rule C entry is refused `reopen_unavailable` (vector T23), whatever the chain-vector table's Why column prints for the OPEN proposal (T8, T15, T18, T20, T21 and T22).  The reopen record, the tag and the recovery machinery are not built.
7. **HPKE.**  The design names CryptoKit's predefined `P256_SHA256_AES_GCM_256` suite, and no vector in the server-route spec exercises sealing bytes.  `Sealing.swift` implements RFC 9180 exactly:  DHKEM(P-256, HKDF-SHA256) (0x0010), HKDF-SHA256 (0x0001) and AES-256-GCM (0x0002), from CryptoKit primitives, so it runs on macOS 14 as well as iOS 18.  The engine also carries AES-128-GCM, the one P-256 and HKDF-SHA256 GCM suite RFC 9180 prints, and the tests check the engine against that vector (RFC 9180 A.3.1) end to end:  the shared secret, the key schedule, six ciphertexts across skipped sequence numbers, and the exported values.  The sequence counter is a 12-byte big-endian string that refuses overflow, per the RFC.
8. **The clock check.**  `clock_unsynced` reads the kernel's `adjtimex` state on the server, which a phone cannot do;  `ApprovalCheckInput` therefore takes the answer as an input.  Everything else in Y6 is compared exactly here.
9. **Refusal shapes.**  A refusal body takes one of the spec's shapes:  verified fields from Y5, a `claimed` object holding only the members that passed their pattern, a `chain` object for chain refusals, or the one unsigned `helper_key_missing` body, which carries only the contract and the code.  The decoder refuses any other member set.
10. **High-S signatures.**  Every verifier accepts a high-S signature;  the tests convert the vector signature with s -> n − s and verify it.  CryptoKit's signer is deterministic;  the phone need not make low-S signatures.
11. **`finalRefusals` and `final`.**  Nothing is ever final until spec section 17A is settled:  the ack body decodes `finalRefusals` entries but nothing in this package ever produces one, and a chain refusal entry encodes `final` as false.

## Tests

`Tests/MusterRemoteTests/` runs the spec section 16 vectors against this package:  the canonical-form vector byte for byte with its SHA-256, the pin, history and reopen-check values, every trust list and bad list (T1 to T27, T9 retired) with its printed entry hash, the approval vectors V1 to V16 with the exact text bytes, stdin documents and outcomes, and the signed answers with their body hashes and helper-key signatures.  The private test keys are derived at run time from their labels exactly as the spec says;  no key material is stored in the repository.  The HPKE engine is checked against RFC 9180's A.3.1 vector.

## Review Hardening

Four review rounds hardened the parsing paths against hostile input, each with a regression test: the DER integer reader bounds-checks before it indexes, so a truncated signature throws instead of trapping; an owner history line whose toVersion is below its fromVersion is refused the way muster_trust_files.py refuses it; every parsed history line is re-encoded and compared byte for byte, so the phone accepts exactly the canonical lines the helper writes; and the approval window compares a subsecond clock estimate, so the phone cannot accept an approval the helper already refuses as expired. The HKDF export length stays capped at 255 blocks with a test.
