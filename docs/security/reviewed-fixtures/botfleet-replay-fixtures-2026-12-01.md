# Exact-file review record: the BotFleet ACP replay fixtures

This standalone file is the durable review record for the BotFleet
admissions that let the BF-2709 replay families be written through the
relay.  It is linked from the admission pull request.  It is the source
owner's attestation proposal;  it is not an independent review and not an
owner approval.

The request was OPS-1151:  the relay's secret scan read a synthetic test
key in a Swift replay fixture as an Anthropic or OpenAI key, so no seat
could change that file through the relay.  On December 1, 2026 three
admissions answered that:  two whole-file rows in
`git-relay/git_relay/reviewed_fixtures.py` for the replay harness and the
engine runner test, and one match-pinned row in
`git-relay/git_relay/patch_secretscan.py` and its byte-identical copy
`scripts/simple_tools/secretscan.py` for the ACP runner.

**On December 2, 2026 the two whole-file rows were removed.**  The
replay families merged that day (BotFleet #2289) with the fixtures
written so that the scan no longer needs an admission:  the replay
harness carries a plainly fake placeholder instead of a token-shaped
one, and the engine runner test marks its synthetic header-shape fixture
with the inline `scan:allow(reason)` marker the owner added on December
1, 2026.  Both files now pass the scan with no row at all, so the rows
admitted bytes that exist nowhere on main.  The match-pinned row for the
ACP runner stays:  that file's bytes are unchanged on main, and the row
keeps a seat able to fix it.

The history of what each row admitted, and why, is below.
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

## The replay harness: row removed December 2, 2026

- Repository: `Simple-With-Us/BotFleet`
- Path: `ios/Sources/CompanionCore/EngineReplayHarness.swift`
- Attested bytes (row of December 1, refreshed the same day):
  `3ff540b9ec8e6649f21e0e0a404bfbcbb4735c5f2e8a0c2ee50a2c595521319e`
  (156,472 UTF-8 bytes, 3,075 lines).
- Bytes on `origin/main` after the merge:
  `995b64190f3e4a4e56dae32a36efab91249838b0de598ca0b501526d3ff9cbc6`.

**What the row was for.**  The reviewed file carried a synthetic provider
placeholder in a fixture environment map, and the scanner read it as an
Anthropic or OpenAI key, so the whole-file gate refused the file and no
seat could change it.  The row admitted exactly those bytes and nothing
else.

**Why it is gone.**  The merged file on main carries a plainly fake
placeholder value instead of the token-shaped one, so the scanner has no
credential shape to find and the file passes with no admission.  The
attested bytes themselves were built on an older `origin/main` and never
landed:  they did not compile beside the catalog that names them, and six
of their model fixtures advertised the requested model as the session's
current value while scripting the switch the runner rightly skips, so
the replay waited for a request that never came.  The merged
implementation writes those fixtures the way the cursor ones already
were, with a different advertised current value, so the switch is real.

**What this changes about the gate.**  Nothing is waived.  The scanner
still refuses a dedicated provider shape, a bearer shape, a Zulip shape
and every loaded credential value;  a file with no credential shape and
no inline marker is simply not a finding.  The row's own tests move with
it:  the registry count and the BotFleet assertions are gone, and the
remaining negative controls still refuse a changed byte, another match or
a removed match.
## The engine runner test: row removed December 2, 2026

- Repository: `Simple-With-Us/BotFleet`
- Path: `ios/Tests/CompanionCoreTests/EngineRunnerAndSupervisorTests.swift`
- Attested bytes (row of December 1):
  `b339373bd179f3f862d73f3764cf9cdf936db2d2d6ac411b23bb46dfdcdd90c9`
  (38,114 UTF-8 bytes, 867 lines).
- Bytes on `origin/main` after the merge:
  `a60a790759f2b9803dedf188105402e1f7f7bdf1e14356d646145b3a04bfd852`.

**What the row was for.**  The file holds synthetic credential-shaped
values in its header-shape and redaction fixtures, so the guard can see
them and the redaction assertions can hold.  The scanner read one of them
as a bearer credential, and the whole-file gate refused the file.

**Why it is gone.**  The merged file marks that fixture with the inline
`scan:allow(reason)` marker the owner added on December 1, 2026:  every
agent may override, every override is logged, and the marker sits in the
file so it is visible in the diff.  The relay logs one
`scan override used: bearer_credential at line 722` line, with the label
and the line and no value, every time that file is written.  The file
passes the scan on its own, so the row admitted bytes that exist nowhere
on main and is gone.

**What this changes about the gate.**  The inline marker waives every
finding of every category on its own line and on the line immediately
below it:  the shipped scanner reads the previous line together with the
match's line, so no category is exempt there.  On every other line a
dedicated provider shape, a bearer shape and a Zulip shape still refuse,
and every loaded credential value still refuses before the shape scan.