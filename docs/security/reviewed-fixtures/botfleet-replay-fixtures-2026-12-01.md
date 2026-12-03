# Exact-file review record: the BotFleet ACP replay fixtures

This standalone file is the durable review record for the three registry
admissions that let the BF-2709 replay families be written through the
relay:  two whole-file rows in `git-relay/git_relay/reviewed_fixtures.py`
and one match-pinned row in `git-relay/git_relay/patch_secretscan.py`
and its byte-identical copy `scripts/simple_tools/secretscan.py`.  It is
linked from the admission pull request.  It is the source owner's
attestation proposal;  it is not an independent review and not an owner
approval.

The request is OPS-1151:  the relay's secret scan reads a synthetic test
key in a Swift replay fixture as an Anthropic or OpenAI key, so no seat can
change that file through the relay.  These rows admit the exact reviewed
bytes and nothing else.

## The ACP runner, reviewed December 1, 2026

- Repository: `Simple-With-Us/BotFleet`
- Path: `ios/Sources/CompanionCore/AcpProcessRunner.swift`
- SHA-256: `4112538fd7f49ea43e48bdf501582c0866f20a66401e40863d71fb1653f73f4f`
- Size: 52,739 UTF-8 bytes, 1,163 lines.
- Source provenance: the BF-2709 branch `zc/bf2709-geminicli-replay-family`
  in `Simple-With-Us/BotFleet`.  The full-file digest, not the commit,
  binds admission.  The same file on `origin/main` carries the same single
  generic hit at a lower offset, because the branch adds the new engine
  families above it.

The complete file was read, not only the changed lines.  It is the ACP
JSON-RPC process runner for the native CLI engines:  the engine-kind
enumeration, the spawn-argument builder for each family, the
advertised-config model-selection resolver, the stdin guard, and the
process-group supervision helpers.  No stored credential was found
anywhere in it.

The scanner reports exactly one generic assignment, at line 533, and the
review enumeration found the same one and nothing else.  There the local
name that carries a live session token receives the result of a dictionary
lookup into the active-session table.  It receives a computed value;  it
holds no key material.  Independent pattern enumeration found no
assigned-credential hit, no dedicated-provider hit, no bearer-header hit
and no Zulip-shaped key hit.

The registry admits only this repository, full path and exact full-file
digest, and pins the one generic hit by its exact span.  A changed byte,
another match or a removed match refuses;  every loaded credential and
every dedicated shape stays absolute for the registered file.

## The replay harness, reviewed December 1, 2026, refreshed the same day

- Repository: `Simple-With-Us/BotFleet`
- Path: `ios/Sources/CompanionCore/EngineReplayHarness.swift`
- SHA-256: `3ff540b9ec8e6649f21e0e0a404bfbcbb4735c5f2e8a0c2ee50a2c595521319e`
- Size: 156,472 UTF-8 bytes, 3,075 lines.
- Source provenance: the BF-2709 branch `zc/bf2709-geminicli-replay-family`
  in `Simple-With-Us/BotFleet`.  The full-file digest, not the commit,
  binds admission.

The complete file was read, not only the changed lines.  It is the replay
corpus:  the per-family fixture builders that drive the ACP runner, the
twenty-turn numbered transcripts each family replays, and the
model-selection fixtures that pin the advertised-config contract.  The
branch adds the Gemini CLI, DSH and Opencode families to it.  No stored
credential was found anywhere in it.

The scanner reports exactly one hit, at line 2104, where a fixture
environment map gives the OpenAI key slot a synthetic placeholder of
twenty-four characters beginning with the `sk-` prefix.  It is test data
for a spawn fixture in a public repository, not a credential, and it is
unchanged from the bytes on `origin/main`, where it sits at line 1165.
Independent pattern enumeration found no generic assignment, no
bearer-header hit and no Zulip-shaped key hit;  the raw key-shaped pattern
matches three camelCase fixture identifiers, none of which carries a
digit and so none of which is key-shaped.

Two changes moved the digest away from the bytes first reviewed on
December 1, 2026 (`7137d8f2252a5fcc398260ba89f58b6bffd3fece900cc67607ccebd6ada6d001`,
155,450 bytes, 3,049 lines, whose only scanner hit was the same
placeholder at line 2078).  First, the reviewed copy was built on an
older `origin/main` and did not carry the grok mismatched-tool-owner
fixture that `origin/main` already had, so the file did not compile
beside the catalog that names it;  the refreshed bytes are `origin/main`
plus the three new families.  Second, the six Gemini CLI, DSH and
Opencode model fixtures advertised the requested model as the session's
current value and then scripted the switch that the runner rightly skips
for a session already on that model, so the replay waited for a request
that never came;  each of the six now advertises a different current
value, the way the Cursor fixtures do.  Neither change touches a secret
shape, and the scanner hit census is the same single hit at the same
placeholder.

The registry admits only this repository, full path and exact full-file
digest.  A changed byte, another match or a removed match refuses;  the
loaded-credential check and every dedicated shape stay absolute for the
registered file.

## The engine runner test, reviewed December 1, 2026

- Repository: `Simple-With-Us/BotFleet`
- Path: `ios/Tests/CompanionCoreTests/EngineRunnerAndSupervisorTests.swift`
- SHA-256: `b339373bd179f3f862d73f3764cf9cdf936db2d2d6ac411b23bb46dfdcdd90c9`
- Size: 38,114 UTF-8 bytes, 867 lines.
- Source provenance: the BF-2709 branch `zc/bf2709-geminicli-replay-family`
  in `Simple-With-Us/BotFleet`.  The full-file digest, not the commit,
  binds admission.

The complete file was read, not only the changed lines.  It is the test
file for the native engine runner and the process-group supervisor:  the
spawn fixtures, the redaction checks, the header-shape guard and the
supervision cases.  No stored credential was found anywhere in it.

The scanner reports three hits, all on fixture lines that this branch
does not change:  lines 542 and 550 carry the same synthetic `sk-`
placeholder, once inside a JSON fixture and once as the substring a
redaction check expects to be gone, and line 720 is a single header-shape
fixture that holds several synthetic credential-shaped values at once so
the guard can see them all.  Independent pattern enumeration found no
generic assignment and no Zulip-shaped key hit.  The branch changes the
fixture count assertion in this file, which is why its digest differs
from the bytes on `origin/main`.

The registry admits only this repository, full path and exact full-file
digest.  A changed byte, another match or a removed match refuses;  the
loaded-credential check and every dedicated shape stay absolute for the
registered file.

These source reviews must pass the normal review, check and merge gates
before any installed scanner changes.  Do not patch a live registry to
unblock publication.

## What these rows bind today

The two whole-file rows were merged on December 1, 2026 with pull request 2738, and they bind the bytes this seat reviewed: the replay harness with the engine-specific model ids, and the engine runner test with the client-secret fixture written as one literal. The bytes that landed on BotFleet's main are a later carrier's version of the same two files, with the fixture values reworded, so those two rows bind content that is no longer at those paths and admit nothing today. The landed bytes are admitted by the scanner's own source classification and the host override instead, and their whole-file digests are `995b64190f3e4a4e56dae32a36efab91249838b0de598ca0b501526d3ff9cbc6` and `a60a790759f2b9803dedf188105402e1f7f7bdf1e14356d646145b3a04bfd852`.

The match-pinned row for the ACP runner is live: `4112538fd7f49ea43e48bdf501582c0866f20a66401e40863d71fb1653f73f4f` is still the file's whole-file digest on main, and its single generic hit still sits at the pinned span.

Re-pointing a row at the landed bytes needs a review of those bytes. That is the relay owner's call, not a digest swap.
