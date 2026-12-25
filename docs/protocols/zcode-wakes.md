# ZCode wakes:  the Operator reaching a specific ZCode thread

Owner request, Sat, Nov 7, 2026 (OPS-1048):  the Operator should find the moments ZCode needs
waking (a message tagged the seat), and reach the specific ZCode thread that belongs to it, on
the Mac and on the server.  The session letters half of that request is PR #1454
(`docs/protocols/` has no lettering text here;  `scripts/simple_tools/README.md`, Platform
Session Letters, does).  This document is the wake half:  what exists, what is wired, and the
one decision still open.

## The chain, end to end

    Zulip tag @ZC or DM zc-bot
      -> the listener that holds the seat (partition:  ZC = "server", the one server listener since Nov 10)
           records the message in the seat inbox   (works since Nov 6, OPS-1039)
      -> [seat.ZC] wake = "http"  POSTs simple-tools-wake/1 to the one wake router's front,
           bearer-signed with WAKE_ROUTER_KEY
           -> afc-wake-router on jay-server (loopback 127.0.0.1:8794, front on the tailnet, port 8795)
                validates the contract, remembers the wake id (the router's own receipts),
                resolves the lettered target session from the Operator registry
                (the topic's letter, else the most recent live server session),
                and hands the wake to the seat's platform module
                    zcode --cwd <workspace> --resume <session> -p "<[ZC·wake] ... thread link ...>"

The legacy bridge chain, which was the fallback and retired on Nov 21, 2026 (its script and
tests were deleted from the repo then;  the live `afc-zc-wake-bridge.service` unit and its TLS
front `zc-wake-tls.service` were stopped and disabled on Nov 29, 2026 at the owner's direction,
and the unit template left the repo with them;  the chain below is the record of what it was):

    Zulip tag @ZC or DM zc-bot
      -> [seat.ZC] wake = "http"  POSTs simple-tools-wake/1, bearer-signed with ZC_ROUTINE_KEY
           -> afc-zc-wake-bridge on jay-server (tailnet address only, port 8791)
                validates the contract, remembers the wake id (dedupe),
                resolves the lettered target session from the Operator registry
                (topic words over the title, else the most recent live server session),
                and runs the delivery command in that session
                    zcode --resume <session> -p "<[ZC·wake] ... thread link ...>"

The delivered prompt carries metadata only (channel, topic, the Zulip link, the wake id):  a
message body is never quoted into a prompt, the same rule the wake alerter holds.  The woken
agent reads its own inbox with `simple-chat inbox` and answers in the thread, which is the
seat's normal wake routine.  Wakes the seat's budget holds back, and messages that arrive while
no delivery ran, stay in the inbox;  nothing is lost by a bridge that is down, and a wake id is
marked seen only after the POST is answered.

## The one wake router, and the cutover

The ZC seat now has a platform module (`scripts/simple_tools/zcode_wake.py`), so the one shared
wake router (`wake_service`, `simple-chat wake-router serve`) serves it like every other seat
with a module:  it picks the lettered session, rechecks the registry before the delivery, and
delivers over the one fixed route.  A chat on the Mac is reached over ssh through
`claude_wake.deliver_remote`, and the Mac's own `simple-chat wake-deliver` dispatches to
`deliver_request` in the module.

The sample `scripts/simple_tools/server/listener.toml` declares the seat's binding, and the
live file is moved to the sample's block by `apply_live_config.py --apply` once the image carries
it:  `wake = "http"` with `routine = { url_env = "ZC_ROUTINE_URL", key_env = "WAKE_ROUTER_KEY", method = "POST", auth = "bearer", header = "Authorization", timeout_seconds = 15 }`,
the one bearer the router checks.  That apply is the cutover, and it is not this seat's alone:
the apply writes the sample's block for every seat it manages, and this seat and CODEX are both
among them, so the first apply after the image carries the new sample moves this seat to the
router whatever the operator meant to move.  The three gates below are therefore checked before
that apply runs and not after it, and a seat that fails any of them keeps the binding it has
only for as long as no apply has moved it.  The container is restarted with it, because the
environment is read once at the container's start.

The three gates, and what each of them answered on the day of the cutover.

- Reviewed:  the ZC seat's platform module landed on main in pull request #2283 (squash
  commit `11618d157`) after Kody's code review, and every finding on it was answered, fixed
  and resolved before the merge.
- Live:  the router's release on the server carries `zcode_wake.py`, `/health/ZC` answers
  `healthy` with `delivery` on, and ZC is in `WAKE_ROUTER_DELIVERY_SEATS`.
- Verified with a real wake:  a canary wake posted to the router's front with the router's
  own bearer was picked by the seat's letter, bound to the session's own store row, and
  handed to the ZCode runtime, which then failed at the seat's own model credential
  (`project_token_login_failed` for the zai family).

The binding that the change removed had delivered nothing:  the legacy bridge's own ledger on
the server holds 52 wakes, and not one of them was delivered.  That count is a recorded
result and not a claim, so it comes with the command that produced it:  the bridge's own
receipt ledger on the server, `/home/jay/.local/state/zc-wake/wakes.jsonl`, read with
`python3 -c "import json;rows=[json.loads(l) for l in open('/home/jay/.local/state/zc-wake/wakes.jsonl') if l.strip()];ids=[r.get('wake_id') for r in rows];print(json.dumps({'lines':len(rows),'distinct':len(set(ids)),'delivered_true':sum(1 for r in rows if r.get('delivered') is True),'delivered_false':sum(1 for r in rows if r.get('delivered') is False),'delivered_null':sum(1 for r in rows if r.get('delivered') is None)}))"`, which on Nov 17, 2026 answered
`{"lines": 83, "distinct": 52, "delivered_true": 0, "delivered_false": 31, "delivered_null": 52}`:  the 83 rows are 52 routing rows and 31 finalized rows for the
wakes the bridge attempted, and not one row records a delivery.  The bridge's path is not the
module's path:  the bridge resumes the session with its own command template and never
checks the directory the session reports, while the module runs the CLI with the
workspace root the deployment names and refuses a session whose recorded directory
lies outside it (`workspace-mismatch`), so the router can refuse a delivery the bridge would
have attempted.  Both reach the same ZCode runtime and the same model
credential, so both stopped at the provider until the seat's own sign-in landed.  The
retirement's own gate was a real wake delivered end to end, and that proof exists:  wakes
routed through the router's front arrived in the seat's open chats and their turns ran
(Nov 19-21, 2026, the seat's own receipts), so the bridge retired on Nov 21, 2026 (its
script, unit template and tests deleted;  the live unit stops at the owner's hand).

The cutover was done in these five steps, in this order.  The legacy bridge stays up as
the seat's fallback until the router's own front has answered a real wake end to end, so a
cutover that does not work never leaves the seat without a route.

1.  Free the seat's own convention for the router.  A seat's `routine.url_env` in the live
    listener is one of the two names the seat's own code derives, `<SEAT>_ROUTINE_URL` or
    `ZULIP_ALERT_<SEAT>_ENDPOINT`:  the settings-edit path refuses any other name for that
    sub-key (`env_name_not_allowed`), so the router's front for this seat is `ZC_ROUTINE_URL`.
    `ZC_ROUTINE_URL` is minted in AFC prod `/zulip` with the router's front URL,
    `https://<server tailnet host>:8795/wake/ZC`, and the seat keeps the one convention every
    other seat follows.  The bridge's own URL is governed in AFC prod `/zulip` under
    `ZC_BRIDGE_ROUTINE_URL`, so the seat's own name never serves the router's front and the
    bridge at the same time, and the operator reads that one through the approved route,
    the folder's own scoped service token reads `ZC_BRIDGE_ROUTINE_URL` in the AI Fleet
    Coordinator `/zulip` folder,
    captured into the write and never echoed.  The project is bound by that token and not an
    extra on the route:  a Fleet-OPS-scoped token does not carry the name at all, and a read
    without the right grant fails closed rather than answering, because the name lives in
    the AI Fleet Coordinator project.  The bridge's own key is already in the loader's
    secondary read, so a rollback has a value to point at.  The
    environment is read once at the container's start, so the container is restarted after the
    name is minted.  The seat's own binding is named here, so the
    operator knows what the cutover started from:  the live file on the server held
    `wake = "inbox"`, which was the capture the seat had, and nothing in the live listener
    changes in this step.
2.  Deploy the router release that carries `zcode_wake.py` to the server, and prove the seat
    answers there:  `curl -s https://<server tailnet host>:8795/health/ZC` answers `healthy`
    with `delivery` on, and the seat is in `WAKE_ROUTER_DELIVERY_SEATS`.
3.  Prove the router's front and the router's own key with a real wake, while the live
    listener still holds the seat's own binding:  post one wake to
    `https://<server tailnet host>:8795/wake/ZC` with the router's bearer, and read the
    receipt (`/receipt/ZC/<wake id>`).  The receipt shows the picked session and a delivered
    or an explicitly unsettled outcome.  Nothing in the live listener changes in this step, so
    the seat's own capture path is untouched and the seat keeps receiving its messages if the
    router's front does not.
4.  Only then deploy the image that carries the new sample and run
    `apply_live_config.py --apply`, which is the step that performs the cutover.  The apply
    reads the sample from the image's own copy of it, so an image that still carries the old
    sample writes the old block, and the image comes first.  The sample declares the binding
    this seat takes:  `wake = "http"` with
    `routine = { url_env = "ZC_ROUTINE_URL", key_env = "WAKE_ROUTER_KEY", method = "POST", auth = "bearer", header = "Authorization", timeout_seconds = 15 }`,
    and the apply writes the sample's block into the live file for every seat it manages, this
    seat and CODEX among them, so one apply moves both of them to the router.  A hand edit of
    the live file is not the way to do it:  the next apply writes the sample's block over it.
    The container is restarted with the apply, because the routine's URL comes from the
    environment, which is read once at the container's start, so a reload alone would keep the
    old URL.  The bearer is now the router's own key, so the key the bridge used is no longer
    accepted by the router, and the URL names the front.
5.  Prove it end to end:  mention @ZC in a test topic, and the router's receipt shows the
    picked session and a delivered or an explicitly unsettled outcome.  A front that
    misbehaves here is a rollback, and the values a rollback needs are still in place:
    the bridge's own URL is governed in AFC prod `/zulip` under `ZC_BRIDGE_ROUTINE_URL`, and its
    own key is already in the loader's secondary read, and neither was ever withdrawn.  The
    rollback puts the seat back on the shape it had before the cutover, which is the shape the
    bridge answers:  `wake = "http"` with
    `routine = { url_env = "ZC_ROUTINE_URL", key_env = "ZC_ROUTINE_KEY", method = "POST", auth = "bearer", header = "Authorization", timeout_seconds = 15 }`,
    and `ZC_ROUTINE_URL` in AFC prod `/zulip` is re-pointed at the bridge's own URL, which the
    operator reads from `ZC_BRIDGE_ROUTINE_URL` in the same folder and writes into that name
    without echoing it, and that is the one write the rollback needs outside the server:  that
    name carries the router's front today, so the write is what moves the seat back and not a
    read of what the name holds.  That write has one named route, and it is not the retired
    reader's `set`:  the allowlist in `scripts/fleet_infisical.py` is code, and it covers
    only `CACHE_*` names under `/linear` and the CLI-login names under `/cli-logins`, and it
    writes the Fleet-OPS project, so a `ZC_ROUTINE_URL` write under `/zulip`
    exits 2 on the allowlist and could not reach this project anyway.  The write goes through
    the approved scoped Infisical consumer for that setting:  one service token whose grant
    is exactly the AI Fleet Coordinator project, `prod`, `/zulip`, with write permission, and
    the grant is proved from the token's own metadata before anything is written.  The write
    itself is the Infisical raw write for that name in that folder with the token as the
    bearer, the value read from a 0600 file and never in an argument, a log or a transcript,
    and the file deleted afterwards.  The project's id is not written down here, because this
    repository is public:  it is resolved at runtime from
    `INFISICAL_AI_FLEET_COORDINATOR_PROJECT_ID` or the first line of
    `~/.simple-tools/ai-fleet-coordinator-project-id`, and a run with neither stops and names
    that variable.  The token is minted under the `service-tokens` skill, one project, one
    environment, one folder, read-write, an expiry, and a row in the service-token registry.
    The token this rollback uses was minted on Nov 17, 2026 and its registered expiry is
    `2027-02-16T02:20:42Z`, and a re-mint moves that timestamp and the registry row with
    it, and the token lives in the consumer's own store;  an operator's Infisical login session is not
    that route and is refused for writes.  The route was exercised on Nov 17, 2026:  the
    scoped token's own metadata proved the project, the environment, the folder and the write
    permission, a write with the value the name already held answered HTTP 200, the name
    read back unchanged through the approved reader, and the value file was deleted.  Both names
    are the seat's own, so the settings-edit path writes that routine, and the daemon picks it
    up on the reload that write ends with.  The sample has to come back with it:  the sample
    still carries the router's binding for this seat, so the next apply would move the seat
    back to the router, and the sample's `[seat.ZC]` block is edited to the bridge's binding
    in the repo's `scripts/simple_tools/server/listener.toml`, the file of record, and an
    image carrying that edit is deployed, before that can happen:  the apply reads the sample
    from the image's own copy of it, so an edit inside the running container is lost at the
    next image refresh and the next apply writes the router's binding back.
    The container is restarted with it:  the environment is read once at the start, so
    a reload alone would leave the routine unset and the seat would not be woken at all.  The
    capture the seat had before the cutover comes back without any of that:  `wake = "inbox"`
    and a reload alone put the seat back on the live file's own binding, and it too is undone
    by the next apply until the sample says the same.
Step 5 is proven and the legacy bridge (`scripts/zc-wake-bridge`, the unit
`zc-wake-bridge.service`) has retired:  it held the same per-session lock, so the two paths
could never run one session at the same time, and its dedupe ledger is replaced by the router's
own receipts.  The proof that released it:  wakes routed through the router's front arrived in
the seat's open chats and their turns ran (Nov 19-21, 2026).  The proof covered
server-hosted chats:  since Nov 27, 2026 a wake to a Mac-hosted ZCode chat has died at the
platform step (`ssh:resume`), and that last mile is tracked as AFC-932.  The script and its
suite were deleted on Nov 21, 2026, and the live `afc-zc-wake-bridge.service` unit and its TLS front
`zc-wake-tls.service` were stopped and disabled on Nov 29, 2026 at the owner's direction (the
unit template left the repo with them).  The rollback names stay in place until the owner
retires them:  the bridge's own URL is
governed in AFC prod `/zulip` under `ZC_BRIDGE_ROUTINE_URL`, its own key is in the loader's
secondary read, and restoring the bridge means restoring its deleted files from git history
first.  The sample keeps carrying the router's binding for this seat.

### The Mac-hosted ZCode resume and its cause (AFC-932)

The route is healthy and the failure is inside the Mac's CLI.  Measured on Nov 29, 2026 by
running the resume by hand on the Mac, as the MiniMax half was measured:

- The ssh route answers (`mac_route_answer`: answered, 41 in a row).  The session binding
  resolves:  the chat's record says an interactive session, directory `<the chat's own
  project>`, and the Mac's wake settings name the launcher the route runs.
- The launcher runs and the CLI starts:  the Mac's `zcode` reports its version and exits 0.
- The resume then fails with the CLI's own line, `Error: Select a model before sending a
  message`, and exits 1.  The prompt never reaches the chat, because the CLI refuses before
  it writes one.
- The CLI's own code explains the refusal:  its input preparation takes the model from the
  request's intent or from its in-memory default selection, and throws that exact error when
  there is neither.  The chat's own selection *is* stored (the session store carries a
  `runtime/model_selection` entry naming its provider and model), but a headless resume does
  not seed its selection holder from that store.

So this is a ZCode-app-side defect in the headless resume path, not a wake route, registry or
key problem, and not a lost wake:  the wake reached the router and the router reached the Mac.
The receipt now names the cause (`cli-no-model-selected`) instead of the content-free
`cli-unmapped:error-line`.

Read again on Dec 22, 2026 from the installed runtime's own code (release 3.19.0), which the
router ledger agrees with: every Mac resume that reached the CLI since Nov 30 ended on this
line (37), the 88 before them carry no cause, and no server receipt ever has.

- The runtime config resolves no model for a resume.  A resume without a requested selection
  gets nothing from it, and the configured default is read for a new session only, so the holder
  a prompt is checked against starts empty.
- A resume fills that holder from the chat's own stored selection, and only when the provider
  registry of that headless process accepts it (`restorePersistedModelSelection`).  A store read
  that throws logs `session.model_selection.restore_failed`.  A stored provider or model the
  registry refuses logs `session.model_selection.restore_unbound` with the `modelId`, the
  `providerId` and a `validationCode`, and the holder stays empty.  A chat with no stored
  selection logs neither and leaves it empty as well.
- The prompt is then refused before it is admitted: `Select a model before sending a message`
  is thrown in `prepareInput`, ahead of the call that admits the prompt, so nothing reaches the
  chat.
- The headless command has no model option and no model environment variable (the option list of
  CLI 0.17.3), so the adapter cannot supply one.

Read over ssh on Dec 22, 2026, on the owner's standing permission for that host and with nothing
changed there:  the CLI's own log, printing only each event's time, name, model, provider and
validation code, and the store files by name, size and cipher class, never a value.

- The Mac's log holds seven `restore_unbound` lines and they are all the same:
  `provider-not-found` for `account:zai-individual-coding-plan`, the coding plan provider the
  chat has stored.  So the headless process on the Mac has no account provider in its registry
  at all.
- The runtime builds that provider from its credential store:  it is entitled only when the
  store holds the account identity (`account-provider:<id>:identity`) and a token for it, the
  OAuth access token unless the source is a manual key.
- The child the router starts reads another store, and could not open the right one either.
  It runs with the home folder as its data folder, so it reads `~/.zcode/v2/credentials.json`,
  a copy last written Nov 2 in the first cipher's form and holding no account identity, while
  the desktop app keeps its live data folder elsewhere (the deployment already names the app's
  tasks index for the same reason).  The live store's entries are encrypted with a key the
  runtime keeps in the login Keychain (every entry `enc:v2:os:`, the source pinned in
  `credential-source`), and a process started over ssh cannot use it:  macOS starts that
  process in the Background launch session, and the keychain answers `User interaction is not
  allowed`.
- The runtime's own error text names what a headless host needs:  Secret Service,
  `ZCODE_CREDENTIAL_SECRET`, or a readable `ZCODE_CREDENTIAL_SECRET_FILE`.  The server has the
  last form (its entries are `enc:v2:env:`, keyed by `credential-secret`, which is why a server
  resume gets as far as the login exchange);  the Mac has none of them for a Background session.
- The ssh session can address the owner's GUI launch domain (`launchctl print gui/<uid>`
  answers), so a job started in the login session, where that keychain is unlocked, is
  reachable from the route that runs today.
- The live store holds no account identity either (read Dec 25, 2026, by entry name only):  it holds
  the Z.AI OAuth session (`oauth:active_provider`, `oauth:zai:access_token` and its user record) and
  no `account-provider:` entry at all.  The CLI entitles the account provider only from
  `account-provider:<id>:identity` and `account-provider:<id>:auth-source`, and it writes those two
  only at the end of its own sign-in (`zcode login zai`, or a key it is given), after the OAuth
  tokens.  The sign-in that made this store left the session but not the identity.

So the Mac refusal is three things, not one:  the data folder the headless child is given, the
session it is started in, and the account identity the live store lacks.  The first two are settings
of ours and are in place (below);  the third is not ours to write.  What would make a Mac resume run
is the owner's decision:  (a) run the CLI's own Z.AI sign-in once at the Mac, in the login session
and against the app's data folder, so the store gains the identity (the server's
`project_token_login_failed` has not come back since its runtime moved to 4.2.1 on Dec 23,
with no new sign-in, as recorded on AFC-1077;  the server section below was written before
that, so the failure is not expected to limit this);  (b) give the headless child a login of
its own through the two variables the runtime names;  or (c) keep the ZC chats that must be
wakeable on the server.  Until then an unaddressed wake must not be picked for a Mac chat
(AFC-1071).

Measured again on Dec 24, 2026 (AFC-1088):  the data folder is needed but is not enough.  On the Mac, the
launcher the route runs answered a headless prompt (`--cwd <a scratch folder> -p`) with the
model's own reply and exit 0 when `ZCODE_DATA_BASE_DIR` named the app's data folder, both from
the ssh session (Background) and from a job in the login session (Aqua), and without it the same
call from the ssh session ended on `Select a model before sending a message`.  That probe's chat
used a provider whose key is in the data folder (MiniMax).  A routed `--resume` of a real chat on
the Z.AI account provider (LL, GLM-5.4, `account:zai-individual-coding-plan`) still ended on
`cli-no-model-selected` with the data folder set, from the ssh session on Dec 24 and from the login
session through the Mac wake helper on Dec 25, 2026 (three routed wakes, each `ssh:login:resume`,
and one direct run of the same command in the login session with its error output kept).  Each run's
CLI log says why:  `session.model_selection.restore_unbound` with `provider-not-found` for that
provider, and no credential error.  The Keychain is not the cause:  `node` in the login session
reads the item `ZCode Credential Encryption` (the one named for the live store) and gets a value
back.  The cause is the missing account identity above, so neither the helper nor any setting of
ours makes such a chat wakeable;  ZCode's Mac deliveries still run in the login session through the
helper below, where that store can be read once it holds the identity.  The module carries the
folder as the ZC-only host fact
`zcode_data_dir` in the Mac's wake settings file, beside `tasks_index`, and gives it to the
child as `ZCODE_DATA_BASE_DIR`;  with the fact empty nothing changes.  When the fact names a
folder whose `.zcode` is not there (a data disk not mounted yet), the delivery answers `failed`
with `zcode-data-dir-missing`, a host code that never ran, before any store is read or any child
is started, and it never falls back to the stale copy under the home folder.  The session store
the binding is read from (`~/.zcode/cli`) stays under the home folder, because the CLI keeps it
under `ZCODE_STORAGE_DIR`, not under the data folder.

The shared Mac wake helper (`scripts/simple_tools/wake_login_helper.py`, LaunchAgent
`com.jay.wake-helper`) runs deliveries in the login session for the platforms whose table entry
needs it (`wake_service.Builder.login_session`).  Claude Code's and ZCode's do, because their logins
are in the OS credential store (the login Keychain), which the ssh session cannot read;  MiniMax
keeps running over the ssh route as before.  The ZCode CLI runs under Homebrew's `node`, so a
delivery may ask, once, on the Mac's screen, for `node` to use that Keychain item;  Jay answers
Always Allow (on Dec 25 the item read back from `node`;  whether a box was shown is not known).  The
helper does not by itself make an account-provider chat wakeable:  until the store holds the account
identity (above), such a delivery ends on `cli-no-model-selected` through the helper too, and over
the ssh route when no helper is listening.

The receipt for such a refusal says the wake never ran, and only beside a store that was read
and holds no such prompt: `cli-no-model-selected` is one of the module's `NEVER_RAN` codes
(`STARTUP_LINES`), and the adapter types it only when that store answered (`_store_answers`).
It is not a host code and this module declares no `TARGET_INELIGIBLE` for it, so the router
does not pick the refused wake again for another chat:  it ends where it was picked,
booked `dead` with `delivered: false`.  What the router does for the wakes that come after
is its own rule (AFC-1071) and not this module's:  only the steps that infer a chat skip one
that answered it, for a day.  A wake that names the chat, or that was assigned to it, still
goes there, and a wake the chat takes ends the skip at once.

## What the module guarantees

The delivery contract is the one the sibling platforms use, with the parts that are ZCode's own
made explicit.

- The session's own store row is the binding.  The row carries the exact session id and the
  directory that session reports about itself, and both are compared with the requested
  session and the workspace root the deployment names before anything runs.  The root is a
  root and not one directory, because a seat works in several projects at once:  a chat in
  another project under the root is the seat's own work.  The tasks index is a
  derived view over the same sessions, so it never authorizes a delivery:  a session whose
  reported directory is outside the root is never picked, and a delivery into a directory
  outside it is refused (`workspace-mismatch`).
- The externally authored fields are checked before they reach a prompt:  a field of the wrong
  type is refused, a field that carries credential material is refused by name
  (`secret-field`, and the value is never echoed), and the note in front of the data is only the
  router's own sentence.
- A workspace path that begins with a dash is refused (`invalid-workspace`), so it can never be
  read as an option by the CLI.
- The outcomes of a resume are kept apart, and the chat's own transcript decides them.  A resume
  starts the chat's next turn in a headless child of its own session:  the child writes the wake
  into the chat's transcript first, then runs it.  A child that fails after the prompt is
  written leaves the prompt there as a turn of its own that ended in error, and the open chat
  does not run it again (read December 23, 2026, in one server chat:  three such prompts, none
  run across a 36-minute idle window), so no receipt says a turn of the chat ran it.  So once
  the child is gone the store is asked, by the wake id, whether the prompt is there.  A child
  stopped at the time limit is never retried, and once it is stopped the store is read too (AFC-1099):
  when the prompt is there and ZCode stored a turn for it (`turn_usage.status`), the wake is `sent`,
  unconfirmed, with the note `zcode-prompt-persisted:resume-timeout:turn-<status>` (`cancelled`
  when the stop cut the turn, `completed` when the turn had ended and the child outlived it).  Without
  a stored turn the timeout stays `unknown` (`resume-timeout`), so a timeout alone never ends a
  chat's skip, and the receipt keeps it visible.  A prompt that is in the transcript is `sent` with an
  unconfirmed acknowledgement however the child ended (its note says `zcode-prompt-persisted` and
  why the child did not end well), and it is never repeated: a second prompt would be a second
  turn.  A prompt that is in neither table is `refused`, never `failed`: the child started, so
  nobody can prove the prompt did not reach the session, and the wake is not repeated for the
  same reason.  Its code is the CLI's own line when the output named one, else `resume-exit-<n>`.  
  The router books such a refusal as never run (`delivered: false`) for the five startup lines
  the runtime throws before a prompt is admitted (`STARTUP_LINES`, in `NEVER_RAN`:
  `cli-no-model-selected`, `cli-session-not-persisted`, `cli-env-file-load`,
  `cli-app-factory-unavailable` and `cli-provider-runtime-unavailable`), and only beside a store
  that was read and holds no such prompt (`_store_answers`): the line can be quoted by output
  that ran something, and a store that cannot say stands beside nothing.  Beside such a
  store the refusal keeps the plain exit, and its note says `cli-line-not-booked` with the line.  
  Every other refusal after launch keeps `delivered: null`, the login failure among them, because
  its prompt may sit in the session in a form the store read does not match.  An exit 0 with
  no failure line is `sent` whatever the store says.  The receipt never claims a confirmed
  delivery for a resume.
- A review alert (the review service's own credential scope, with or without a Zulip message) is
  delivered by the same resume, behind the same checks as every other wake (AFC-1071).  From the
  day the static review bridge was removed (December 3, 2026) it was refused as
  `review-bridge-removed`, on the reasoning that the findings ride the normal wake route.  There is
  no second wake:  an alert is one post in the Side-Chats channel and then this same review-scope
  wake, which points the chat at that post, so the refusal left the post with nothing to bring the
  chat to it.  An alert goes in a turn of its own.  A chat on the Mac takes one once the Mac runs this version, and then
  meets the same headless-resume fault as any other wake there (AFC-932).
- The turn never outlives its delivery.  The module keeps the child handle and stops and
  reaps it on every path, including a timeout and an interruption, so a turn can never keep
  running behind a session lock the delivery already holds.
- The request is bounded before it is used.  The transport caps the raw body before it is
  parsed:  `simple-chat wake-deliver` reads at most 16 KiB of stdin and refuses anything
  over it, so an over-long body never reaches the parser.  The handler here then bounds the
  parsed request before any field of it is read:  an absolute byte cap on the request as it
  was parsed, a depth bound and a node-count bound, and a request over any of them is
  refused.

## What is built and tested (PR: OPS-1048)

The bridge parts of this list retired on Nov 21, 2026:  `scripts/zc-wake-bridge` and its test
file are deleted (the delivered-and-executed wake proof released them), and the unit template
was deleted on Nov 29, 2026, the day the live unit stopped.  The bullets below are the record
of what was removed.  The target rules live on in the router's module
(`scripts/simple_tools/zcode_wake.py`).

- `scripts/zc-wake-bridge`  the receiver, the dedupe, the target resolution and the delivery
  executor.  State under `~/.local/state/zc-wake/` (0700):  `routine-key` (0600, the only
  secret), `config.json` (the delivery switch and command template), `seen.json`,
  `wakes.jsonl` (the receipt ledger:  a routing row per wake, plus a finalized receipt row
  per wake the bridge attempted, with `delivered` true or false;  count distinct `wake_id`
  values and not lines).  `zc-wake-bridge deliver --wake-id ... --topic ...` runs one delivery
  by hand, the same code the POST path runs.
- `scripts/simple_tools/server/zc-wake-bridge.service`  the unit template (deleted Nov 29, 2026;
  it is in git history).  It sourced the shared
  registry env file (`~/.local/bin/operator-registry-env`) itself.  This unit was a separate consumer from the
  letter client, whose [dedicated registry-only bootstrap](../rollouts/afc-785-letter-bootstrap.md) replaces
  env-helper sourcing; verify each consumer's own approved binding before activation.  The unit binds the
  address `/etc/zc-wake-bridge.env` names (the tailnet IP;  loopback without one), and runs the
  checkout out of fleet-cli `current`, so a release move never leaves a dead path.
- Target rules:  a subagent session never wins (the store's `task_type` says so), a session on
  another host never wins (the registry's `verified_host`;  the Mac desktop has no zcode CLI,
  so a Mac-side delivery is skipped with the reason logged until a Mac route exists), a session
  whose letter was retired or whose registration closed never wins, a session our own lock
  holds is left to finish (`session-busy`).

## The seat's model credential on the server

Delivery runs a headless turn (`zcode --resume <session> -p <text>`).  The router's delivery for
this seat is armed:  `WAKE_ROUTER_DELIVERY_ENABLED` is true and ZC is named in
`WAKE_ROUTER_DELIVERY_SEATS`, both in the router's own Infisical folder `/wake-router`, and the
router's `/health/ZC` answers `healthy` with delivery on.  The one local file for the whole
router, `~/.local/state/wake-router/config.json`, can only narrow that, never widen it, and the
seat's own per-seat file is `~/.local/state/wake-router/zc/config.json`.

What is still open is the seat's model credential for the headless leg on the server.  The headless run asks the Z.AI project-access token for the `zai` family, and the answer is
`project_token_login_failed` (stage `resolve`), so the headless turn fails before any model
response and the child exits 1.  When the prompt reaches the chat's transcript the receipt
records the hand-over (`sent`, note `zcode-prompt-persisted:model-auth-login-failed`), and that
is all it records:  read on Dec 23, 2026, the open chat does not run the prompt from there.
Each such prompt is the child's own turn in the store, closed as an error within a second, and
the open chat started none of them again in the window that was read (one server chat, 36
minutes idle).  A closed chat has nothing to run the prompt; what it does with the prompt when
it is opened has not been checked.

A fresh sign-in is not the fix.  The owner signed in on the server on Nov 18, 2026, twice, and the mint failed the same way
after each one, on releases 3.17.2 and 3.19.0 alike, while interactive chats kept working on
the token the running app already held.  The defect is in the zcode runtime's project-token mint for this account, and it is the
vendor's to fix.  Do not ask the owner to sign in again for it.  The older note about a dead MiniMax key in the desktop's provider order no longer
describes what the headless run does:  the run asks the Z.AI account, and it never gets as far
as a model.

Measured again on Dec 22, 2026, from the router's ledger for this seat (742 receipts) and the
CLI's own log (`~/.zcode/cli/log/`): the headless leg has run in two windows and failed at the
mint in three.

- Ran: Nov 25 to 26 (42 receipts `zcode-exit-0`) and Nov 30 to Dec 3 (9 `zcode-exit-0`, 15
  `resume-timeout`, turns that ran past the router's 15 minutes).
- Failed at the mint: Nov 27 to 29 (43) and from Dec 4 on (18 to Dec 17, and three probes by hand
  on Dec 22), every one `zcode-prompt-persisted:model-auth-login-failed`.
- No file under `~/.zcode` changed between Dec 3 and 5, so the Dec 4 break is not a local edit.
- The CLI's log for the Dec 17 child shows the order: the chat's model is restored (GLM-5.4 on
  the coding plan), the prompt is written, and the turn ends with
  `CodingPlanApiKeyError: project_token_login_failed`.  The CLI raises that when the Z.AI login
  exchange answers with a code other than 0 or 200, returns no access token, hands back one that
  is already expired, or cannot be reached, and its receipt never says which.  The same account
  served the interactive chats throughout.
- The account's own limit failed turns that week too: 15 `model_rate_limited` turn failures on
  four chats and their subagents from 10:51 PM on Dec 16 to 5:46 PM on Dec 17, each a usage or
  request limit on the coding plan every server chat shares.

So the mint is broken for days at a time, not for good, and the note above still holds: a fresh
sign-in is not asked for.  The CLI has no command that reports the sign-in's state (`doctor`
reports packaging only), so which answer the exchange gives is the vendor's to read.

What the installed runtime does at that mint, read on Dec 23, 2026 (release 3.19.0,
`createCodingPlanApiKeyResolver`):  for the `zai` family it posts the stored access token
(`oauth:zai:access_token`) to `https://api.z.ai/api/auth/z/login` again on every resolve, uses
the token that call returns as the login token, and reports every failure of that call under the
one code:  an answer whose code is not 0 or 200, no access token in it, one already expired,
or an exchange that could not be reached.  The refresh token stored beside it
(`oauth:zai:refresh_token`) is not read on that path.  So the code by itself does not say the
stored token expired.  A reading of the 4.2.0 source by Claude HH.3.S's worker (Dec 23, 2026)
finds no second exchange there, and 4.0.0 still has it, which fits the report on the vendor's
issue that 4.0.0 still fails.  That makes the old CLI, which exchanges the token a second
time, the likely cause, in place of an expired token.  It is not proven:  nothing has been
run on a newer release, and the two windows in which the headless leg ran are not explained by
it.  Claude HH.3.S asked the owner that day to update the app and to reinstall its remote
service on the server;  that is the test.

The retired bridge's own switch was a different file on a different path:
`~/.local/state/zc-wake/config.json` carried `delivery_enabled` for the bridge only, and the
router never read it.

## The retired legacy bridge (historical runbook)

The bridge retired on Nov 21, 2026;  the steps below are kept as the record of how it was run,
and restoring it means restoring its files from git history first.

This is the legacy bridge's own setup, not the seat's routine:  the seat's routine is the
one wake router's, and the names below are the bridge's.

1.  Mint `ZC_ROUTINE_KEY` into Infisical Fleet-OPS `/zulip` (32+ characters)  on the Mac,
    the approved scoped writer writes it;  never through chat text, never printed.
2.  Mirror the same value into the server's `~/.local/state/zc-wake/routine-key` (0600).  The
    copy is a redirect into the file, never terminal output.
3.  Server listener:  the seat's block moves to the bridge's own binding, which is the shape
    the seat had before the cutover:  `wake = "http"` with
    `routine = { url_env = "ZC_ROUTINE_URL", key_env = "ZC_ROUTINE_KEY", method = "POST", auth = "bearer", header = "Authorization", timeout_seconds = 15 }`,
    and `ZC_ROUTINE_URL` in AFC prod `/zulip` holds the bridge's tailnet URL,
    `http://<jay-server tailnet ip>:8791/wake/ZC`, the bridge's own tailnet address and the
    bridge's own port.  That value is the one governed in AFC prod `/zulip` under
    `ZC_BRIDGE_ROUTINE_URL`, so a rollback has a URL to copy.  The change is made in the repo's
    `scripts/simple_tools/server/listener.toml`, the file of record, and
    `apply_live_config.py --apply` writes it into the live file.  The server loader reads the
    key from its secondary project (`INFISICAL_LISTENER_READ_PROJECT_ID` and
    `_secondary_names` in `server/infisical_env.py`) and the URL from AFC `prod` `/zulip`,
    both once at the container's start, so a restart (a redeploy) picks them up and a
    `daemon reload` does not.
4.  Server:  restore the unit template from git history (it left the repo on Nov 29, 2026) and
    install it (`/etc/zc-wake-bridge.env` carries `ZC_WAKE_BIND=<tailnet ip>`),
    enable it, `curl -s http://127.0.0.1:8791/health`.
5.  Prove it:  mention @ZC in a test topic;  the server listener's wake ledger (`simple-chat wakes` inside the container) records the POST,
    and `~/.local/state/zc-wake/wakes.jsonl` carries the receipt with the resolved session.

## Verification to date

- The bridge's own suite retired with the bridge on Nov 21, 2026 (its 10 tests and the files
  they tested are deleted).
- `zcode --resume <session> -p` runs a real turn into an existing session (verified live,
  Nov 7;  interactive turns execute today), which is what the router's module runs;  a headless
  resume still fails at the seat's own model credential mint until the provider fixes it.
