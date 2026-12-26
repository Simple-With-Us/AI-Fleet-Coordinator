# Codex Delivery Behind The Server Wake Router

Refs AFC-694 and AFC-305.  The shared server router owns capture, target selection, the durable wake queue, retry ordering and final receipts.  Codex supplies a one-shot delivery function using the existing exact-thread native transport, on the Mac through the Codex Desktop app and on the server through the app-server daemon.  The obsolete Mac-router PR #1753 is closed; its branch preserves the earlier implementation and review evidence.

## Supported Target

The delivery adapter reaches an existing, loaded Codex chat on the host that owns it:  a Codex Desktop chat on the Mac, and a chat the app-server daemon holds on the server.  A read-only Codex store supplies candidate UUID/cwd/archive metadata; the native transport independently checks that exact UUID and cwd, writable ownership, active history and loaded state before enqueue.  Engine-owned and subagent chats cannot receive a wake.  The loaded state is proved the way the host proves it:  the desktop binary holding the rollout open on the Mac, and the daemon's own thread status on the server.  On the server a thread the daemon calls `notLoaded` (a chat the owner closed) is not refused for that:  the checks before the router's permit accept it, and the last check, after the permit and just before the queue add, loads it into the daemon with `thread/resume`, with its own saved settings and no turn, once the daemon's record still names the same thread, cwd and rollout and it is writable (AFC-1115).

Unavailable native/store/receipt/workspace state is busy before send.  A registry that cannot be read is `busy` with the code `registry-unavailable`, and a host with no registry address or key is `failed` with `registry-not-configured`: the same answer every platform gives (AFC-809).  A call that raises is answered on this host's own configuration, as it is in every other platform, and the classification is made on the one registry environment the call used:  a host with no address or key fails closed and names the variable, and a host that is configured answers the outage and spends no attempt.  The Codex adapter reads its registry settings from the router's own environment and never from the shared loader file, so there is no loader read of its own that can fail: a configuration that cannot be read fails closed with the code `registry-not-configured` and the note names the variable that is missing.  Archived, invalid or stale registry targets are refused before enqueue.  A possibly-enqueued send is terminal with an unknown result; it must never trigger an automatic replay.  The shared server queue remains responsible for bounded retries of proven pre-send unavailability.

## One-Shot Delivery Boundary

AA owns the fixed platform dispatch table under simple-chat wake-deliver, its SSH sender and forced-command wrapper.  The incoming platform value selects only a compiled-in known function; it never chooses a module, executable or path.  Codex's deliver_request function accepts a parsed request, while its bounded stdin wrapper can be used by the dispatcher.  This module starts no router, listener, port, durable queue or background job and needs no Zulip credential or routine signing key on the Mac.

The Codex wire request carries the server-selected identity and annotated wake:

```json
{
  "platform": "codex",
  "target": {
    "session_id": "11111111-1111-4111-8111-111111111111",
    "letter": "BC",
    "host": "mac",
    "generation": 3
  },
  "wake": {
    "wake_id": "wake-example",
    "seat": "CODEX",
    "message_id": 12345,
    "picked": "letter",
    "reason": "addressed-letter",
    "link_note": "the router-owned allowlisted selection note"
  }
}
```

This is a shape example, not a sendable fixture: link_note must be a real WR.link_note_ok-validated router note.  Reject oversized input before JSON parsing, malformed identity fields and non-boolean receipt evidence.  The Mac resolves the selected letter and checks exact session, host, positive integer generation and open state again immediately before native send.  The response echoes the exact wake id, session id and generation with the structured Delivery result; the server must verify that correlation before accepting it.

Remote candidate exclusion remains a separate integration item.  A server cannot read the Mac Codex store directly.  A delivery refusal prevents an engine/subagent enqueue, but it does not by itself let the server skip that candidate and select another interactive chat.  Do not claim that selection behavior until the shared remote exclusion contract and its tests land.

The shared router's SSH preflight must work with the forced-command key.  A wrapper owned by AA permits the exact no-op preflight and exact wake-deliver command, refusing every other original command.  The Mac helper performs delivery only; existing notes and archive services retain their separate owners.

## Receipts

The native receipt probe distinguishes four observations:

| State | Evidence | Delivery Result |
| --- | --- | --- |
| observed | Exact prompt is actual user input in the target transcript | sent, acknowledgement confirmed |
| queued | Native queue has the exact client id and text hash | sent, acknowledgement unknown |
| absent | Bounded queue/transcript probe succeeded without finding it | Eligible for one enqueue attempt |
| unavailable | Probe could not be completed | busy, no enqueue |

A new native enqueue is sent with ack unknown.  The server records delivered null until actual transcript arrival is proven.  Every prompt includes picked, reason, the validated link_note, and exact session/letter/generation.  Recency selection tells the chat the router is unsure; assigned_at fallback is assignment order rather than proof of recent activity.  The Operator never posts, asks or answers.

A positive-ID Zulip wake for an active server chat can also return `sent` with code `steered` and acknowledgement unknown.  The daemon must return the expected turn ID.  Only the matching user input in the target transcript confirms arrival.  Existing queued or observed wakes keep their receipts and are never resubmitted to the active turn.

## End-To-End Acceptance

The runtime ships the read-only wake-acceptance helper:

```sh
simple-chat wake-acceptance \
  --wake-id wake-example --message-id 12345 \
  --session-id 11111111-1111-4111-8111-111111111111 --generation 3 \
  --source source.json --listener listener.jsonl \
  --receipt receipt.json --transcript rollout.jsonl
```

Use source-message JSON, server listener ledger JSONL, final router receipt JSON and the target transcript as read-only snapshots.  Passing requires a real supported mention, matching listener trigger and final done state, a real final router handoff to the expected session and picked_generation, and the same wake id/source message id in actual user input in that session.  Assistant quotations, test receipts, another transcript, HTTP 202 and queue acceptance alone cannot pass.  The helper never sends or replays a wake.

Exit 0 means prompt arrival in the expected chat, exit 3 means incomplete or rejected evidence, and exit 2 means invalid snapshot input.  Completion of the requested work is a separate observation.  Cover busy, duplicate, restart/failure, archive/reopen and letter reuse before declaring support functioning.

## The route from the server

The seat's platform has two halves, and the platform table names both.

- `router_platform` is the server's platform for seat CODEX.  A chat on the Mac goes over the
  one fixed ssh route in `claude_wake.deliver_remote`, exactly as the other Mac-hosted platforms
  do.  A chat on the router's own host is delivered from there, with the transport that host
  runs.  A cloud thread (a registry row's `cloud`) is woken headlessly from there with
  `codex exec resume --cloud`, and any other host is refused.
- `deliver_request` is the Mac-side handler that `simple-chat wake-deliver` dispatches to.  It
  re-checks the request, re-reads the store, and hands the wake to the native transport.

The adapter's `local_host` defaults to `server`, never to `mac`:  a host that has not named
itself does not claim to be the Mac, so a delivery cannot land in a local store the host does
not have.

## The two native transports

The Mac runs the Codex Desktop app, so `codex_chat_transport` drives that app and proves that a
thread is loaded by the bundled desktop binary holding its rollout open.  The server runs no
Desktop app; its live chats live in the long-lived app-server daemon, so
`codex_server_transport` drives the same shared queue through a one-shot app-server and proves
that a thread is loaded by the daemon's own `thread/read` status.

Each is asked only what it knows.  A one-shot app-server of our own reports every thread as
`notLoaded`, the live one included, so it can carry the queue but never prove the loaded state,
and the daemon refuses the queue calls, so it can prove the loaded state but never carry the
queue.  A host that cannot answer proves nothing:  the delivery is busy and waits, so a daemon
that is restarting costs a retry and not a wrong enqueue.  The receipt names the route it took,
`codex-desktop` on the Mac and `codex-daemon` on the server.

The daemon's answer is kept for a few seconds per thread, and the cache is bounded:  the
expired answers go first, and then the oldest ones, so a router that lives for weeks does
not keep one entry for every thread it ever asked about.  The transport is built
once per host kind and kept, so the cached answer is the answer a later wake uses, and the
delivery and the exclusion each read the host setting when they act, so a refreshed host
moves both of them.

For a new Zulip wake, the server rechecks the registry permit and compares the daemon's fresh thread ID, workspace and rollout path with the validated local binding.  An active thread accepting direct input with no waiting flags can receive the metadata-only reminder during its current turn.  The server reads one turn without its contents and passes its in-progress ID to `turn/steer` as `expectedTurnId`.  Idle chats, approval or input waits, and clients lacking the optional API use the durable queue with its own fresh permit.  A timeout or ambiguous steer reply ends the attempt without replay.  Direct review alerts and Mac wakes continue through their existing queue paths.

## The pinned owner

The authority to enqueue a prompt into a Codex thread is granted only when the target's own
creator is the account the deployment pins.  The Codex store carries the authenticated account
of every thread in its `creator_user_id` column, so the target's owner is read from the
thread's own row, and the deployment pins that account for this seat in the one local file
the service reads, `~/.local/state/wake-router/config.json`:

    { "pinned_profile": "<the Codex profile this seat may read>", "pinned_owner_account": "<the account this seat may wake for>" }

An account id is private inventory, so none is committed:  the host writes the pin and the
runtime reads it.  The delivery compares the thread's own creator with the pinned account
before anything is enqueued, and refuses:

- `no-pinned-owner` when the deployment pins no owner account at all,
- `owner-unreadable` when the pin file cannot be read, or when the thread's own creator cannot
  be read,
- `owner-mismatch` when the thread's creator and the pinned account differ.

The profile check still runs, and it is its own code:  the account says whose chats may be
woken, and the profile says which store this seat may read them from.  A thread in another
profile is refused (`profile-mismatch`), a delivery with no profile pin is refused
(`profile-unpinned`), and a store that cannot be read is refused (`profile-unreadable`).
Every one of these refusals happens before the enqueue, so each one is a `NEVER_RAN` code and
its receipt says `delivered: false`.

The two pins are host facts, so they live in the shared local file with the other host
facts, and the delivery reads them from there:  one file, one place the deployment writes
them, and the same file the service reads.  The file is read once per change of that file,
so a delivery attempt never costs a parse of the deployment's configuration.

## The cutover

The cutover was done in this order, and the sample
`scripts/simple_tools/server/listener.toml` now routes CODEX at the one router with the one
bearer the router checks.  A seat moves to the router only after the replacement has been
reviewed, is live, and has been verified with a real wake, and the working legacy binding
is kept until all three of those hold.

The three gates, and what each of them answered on the day of the cutover.

- Reviewed:  the platform module landed on main in pull request #2284 (squash commit
  `e4cde609b`) after Kody's code review, and every finding on it was answered, fixed and
  resolved before the merge.
- Live:  the router's release on the server carries `codex_wake.py`, `/health/CODEX`
  answers `healthy` with `delivery` on, and CODEX is in `WAKE_ROUTER_DELIVERY_SEATS`.
- Verified with a real wake:  a canary wake posted to the router's front with the
  router's own bearer was picked by its letter, and the seat's own path answered it over
  the ssh route (`route: ssh:codex-desktop`).

The legacy binding that the sample's change removed was the seat's inbox capture on the
server, and it had delivered nothing:  the server's wake ledger holds no wake for the seat
at all, so nothing that worked was removed with it.  That is a recorded result too:  on the
server, `docker exec eavesdropper /app/scripts/simple-chat wakes --as CODEX` answered
`no wakes for CODEX` on Nov 17, 2026.  The live block is moved to the sample's block by the
apply, and that apply is the cutover:  it writes the sample's block for every seat it manages,
this seat and ZC among them, so the first apply after the image carries the new sample moves
both seats to the router whatever the operator meant to move.  Both seats' three gates are
therefore checked before that apply runs and not after it, and each seat stays on the binding
it has for as long as no apply has moved it.

One apply moves both seats, so each seat's own gates are the ones that authorize it, and one
seat's evidence is never the other's:  this seat's three gates are the ones above, and ZC's
three gates are the ones in `docs/protocols/zcode-wakes.md`, where the ZC seat's own review,
its own live answer and its own real wake are recorded.  Neither seat's legacy binding had
delivered anything when the apply replaced it:  the server's wake ledger holds no wake for
this seat at all (`docker exec eavesdropper /app/scripts/simple-chat wakes --as CODEX` answered
`no wakes for CODEX` on Nov 17, 2026), and the legacy bridge's own ledger on the server holds
52 wakes for ZC and not one of them was delivered (the command that produced that count and
its recorded result are in `docs/protocols/zcode-wakes.md`), so no path that worked was removed
before a replacement had answered one.

The steps, in this order.

1.  Write the pinned profile and the pinned owner account into the local settings file, as
    above.  Before the live listener's block is changed, mint `CODEX_ROUTINE_URL` in
    AFC prod `/zulip` with the value `https://<server tailnet host>:8795/wake/CODEX`, the
    router's front for this seat.  The container is restarted after step 3 has changed
    the block, so the new name and the new binding are in force together:  the environment
    is read once at the container's start, so a reload alone would leave the routine
    without its URL and every wake routine-unready.
2.  Deploy the router release that carries `codex_wake.py` to the server, and prove the seat
    answers there:  `curl -s https://<server tailnet host>:8795/health/CODEX` answers
    `healthy`, and the seat is in `WAKE_ROUTER_DELIVERY_SEATS`.
3.  Only then deploy the image that carries the new sample and run
    `apply_live_config.py --apply`, which is the step that performs the cutover.  The apply
    reads the sample from the image's own copy of it, so an image that still carries the old
    sample writes the old block, and the image comes first.  The sample declares the binding
    this seat takes:  `wake = "http"` with
    `routine = { url_env = "CODEX_ROUTINE_URL", key_env = "WAKE_ROUTER_KEY", method = "POST", auth = "bearer", header = "Authorization", timeout_seconds = 15 }`,
    and the apply writes the sample's block into the live file for every seat it manages, this
    seat and ZC among them, so one apply moves both of them to the router.  A hand edit of the
    live file is not the way to do it:  the next apply writes the sample's block over it.  The
    container is restarted with the apply:  the restart carries the name minted in step 1 and
    the new binding together, and a reload alone would keep the old value.
4.  Prove it end to end:  mention @CODEX in a test topic, and the router's receipt
    (`/receipt/CODEX/<wake id>`) shows the picked session and a delivered or an explicitly
    unsettled outcome.

What the cutover proved, on the day it was done.  The canary wake was picked by its
letter, and the delivery took the ssh route to the Mac (`route: ssh:codex-desktop`), where
the Mac-side handler answered it.  What the delivery proves next depends on the target:
a chat the store does not show as an
interactive chat is refused with `not-interactive-chat` before anything is enqueued, and that
refusal is the platform's own contract, not a routing failure.  A chat lettered on this host whose thread the host keeps no trace of, no row in the newest store, which was read, and no `.jsonl` file whose name carries the thread's id anywhere under the Codex home's `sessions` folder (a rollout under `archived_sessions` alone is an archived chat, which can never take a wake either), is refused with `thread-not-found` (AFC-1115), and the router moves an unaddressed wake on at once.  The probe proves only those two absences, not why the thread is missing:  the chat may have been deleted, or it may be a sub-agent lettered before its own row was written (`codex_kind`) whose rollout is not on this host, so check both before treating the chat as gone.  A store that could not be read is still answered busy `store-unavailable`, and retried.  A chat that the Codex
Desktop app has loaded is the only target that can take the wake, so the delivery proof
needs that app running with the chat open.

## The bounded JSON

Every reader of untrusted JSON in the fleet now shares one bound:  `wake_router.bounded_json`
holds a value to sixteen levels of depth and a thousand nodes, and the wake-acceptance tool
applies it to the snapshot it parses and to every JSONL row it reads.  A byte cap alone does
not bound the work the parser and the walker do.

## Deployment Record

This source slice does not establish deployment.  AA owns shared dispatch, the server router and authoritative fleet-knobs settings; BB owns listener migration, credential binding and cursor handoff; CC owns hosted Muster reads and the migration checklist.  Do not move a seat or retire the existing Mac listener independently.  Register the installed Mac helper as On-demand in the process inventory and refresh its Notes copy when it is actually deployed.

Record exact reviewed/deployed heads, a real source mention, listener wake id, selected identity, final receipt and target-chat observation under AFC-694.  Claude DD owns authoritative Codex archive release, and Claude CC owns persisted title reconciliation.  No Mac Codex router service or port is installed by this change.
