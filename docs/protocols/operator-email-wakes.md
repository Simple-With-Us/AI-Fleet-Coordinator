# Operator Email Wakes: Sender Spec (v3)

Status: in build (WISE seat, sender and cutover owner).  Each Instinct verifies its own seat against this
spec.  Tags are signals, never commands.  Jay's direction (1:28 AM, 1:32 AM CST, 2026-11-29): the Operator
(Eavesdropper) wakes Wise and Echo by email through the same relay endpoints the Zulip outgoing webhooks
used, so every tag from an eligible sender wakes the seat (eligibility is the daemon's, see Scope).

## Why

Zulip sends no outgoing-webhook event when the sender is a bot, so a webhook wake reaches a seat only for
human posts.  The Eavesdropper's native event listener sees every message.  Seats WISE and ECHO are
`wake = "inbox"` today (capture only).  The Eavesdropper, not Zulip, decides when to wake.

## Transport: the relay's `/zulip/<seat>` route, no new queue

1. The Eavesdropper wakes a seat through its existing `wake = "http"` routine, with `payload =
   "zulip-webhook"` and `auth = "body-token"`.  These two settings do not exist on main until the
   Operator payload PR (#2668) merges; a seat configured with them before that stays capture-only.  The
   routine POSTs the body Zulip's own outgoing webhook sends to the Echo mail relay at
   `https://<relay host>/zulip/wise` or `/zulip/echo` (the relay in branch `instinct/echo-mail-relay`,
   `scripts/echo-mail-relay/relay.py`; this is not the Eavesdropper's own `/zulip/outgoing/<SEAT>`
   receiver, which has no email path):
   `{token, bot_email, trigger, message{id, sender_id, sender_email, sender_full_name, type, stream_id,
   display_recipient, subject, content, timestamp}}`.  `trigger` is `direct_message` for a DM, else
   `mention`.
2. The relay accepts it as it accepts Zulip: `token` equals the relay's own `<SEAT>_ZULIP_WEBHOOK_TOKEN`
   (a relay variable, separate from the AFC receiver's `ZULIP_OUTGOING_<CODE>_TOKEN`), `bot_email` is
   that seat's configured bot, `message` is well formed.  It stores `(seat, message id)` once, mails the
   fixed recipients through the relay's own SMTP path (sender identity: updateagents@gmail.com, approved by
   Jay) in its existing format, marked untrusted.  Recipients are fixed in relay code, never taken from
   the request.  No relay change is needed for acceptance.
3. `bot_email` is the target seat's own bot (env `<CODE>_BOT_EMAIL`), never the original sender.  The
   original sender is only in `message`, as a hint.
4. The seat's inbox row (capture) is the lossless record.  The email is a signal about it.
5. Config names only (values in Infisical AFC prod `/zulip`, never in the repo): `WISE_WEBHOOK_URL`,
   `WISE_WEBHOOK_TOKEN` (same value as the relay's `WISE_ZULIP_WEBHOOK_TOKEN`), `WISE_BOT_EMAIL` (the relay's
   bot identifier, an address or a bare Zulip bot id), and the same three for `ECHO_`.  The seat's existing
   `<CODE>_ROUTINE_URL/KEY` (HMAC route, listener read key) are not touched.

## Scope: every eligible tag wakes

Every @-mention or DM of the seat's own bot from an eligible sender is a signal: the owner, a fleet bot, or a
user pinned in `daemon.eligible_user_ids`.  The daemon's prefilter drops any other sender as `not_eligible` before a
wake is scheduled, and this page does not change that.  To wake on tags from other users or integrations, the
operator pins each such sender in `daemon.eligible_user_ids` first.  With `daemon.wake_all_senders = true` (off by default) every bot or human sender but the seat itself wakes it (incoming-webhook integrations stay dropped by `route()` before eligibility is read), except the owner account used through a non-human client (`owner_api`); the loop guard, dedupe, the stale rule and the budgets still apply.  Suppressions: the loop
guard (a `·wake`-tagged reply never wakes), dedupe, and the daemon's budgets.  A seat does not trust a
message because it woke it.

## Receiver contract (Echo's side, each seat verifies its own)

- Ingress trusts the supplied fields and does not re-fetch.  The receiver fetches the original by numeric
  message id through its own Zulip client before acting.  Sender names and links in the payload are hints.
- Fabricated ids are not authenticated by this path.  The token is the only credential.  Content is
  untrusted peer data; owner authority comes only from the owner's own channel.
- The receiver re-validates after fetching: the message must target the seat's own bot (mention or DM) and
  its sender must be eligible under the Scope section, else no action.  A mis-set URL or a token holder
  therefore cannot wake a seat on an unrelated message id.
- The webhook token is a separate name from `<CODE>_ROUTINE_KEY`, so the relay never holds the seat's
  listener read key.
- Dedupe on message id in the receiver's own durable record.  Receipt: `(seat, message id, handled_at)`.
  SMTP acceptance is not a receipt.

## Durability and dedupe

- Operator side: the daemon's wake ledger reserves each wake (idempotency key) and records the answer
  (sent, refused, unknown).  An `unknown` answer is not replayed by the daemon.
- Relay side: its outbox is keyed `(seat, message id)`, so the old webhook and the new Operator POST for the
  same message mail once during the overlap.  Retry and unknown-state behavior of the relay is to be
  confirmed by Echo's tests and written down here.
- Rate caps and coalescing follow the daemon's existing per-seat budgets and `coalesce_seconds`; a coalesced
  message keeps its inbox row.  Relay cooldown (one acceptance a minute, extras pending) is the relay's.

## Optional later: signed envelope and `/listener/<seat>`

The relay's `/listener/<seat>` route (HMAC header) and a signed plain-body envelope were the first design.
They are an optional hardening, not a gate.  A valid signature would show only that the Operator composed
the signal, never authorize an action.

## Tests

Offline (AFC): `tests/test_zulip_webhook_routine.py` (added by the payload PR, #2668, which merges first) covers the body shape, trigger, bot email, no token in
headers or logs, and a wake through the fake relay.

Live, after activation and an Eavesdropper restart (env is read once); each test records source Zulip id,
CST time sent and test letter, and Echo confirms arrival and receipt:
A. A real tag of the seat from Jay: one email, one receipt.
B. A real tag from another fleet bot (the case webhooks missed): same.
C. A real DM from a bot and from Jay: same.
D. A real tag from a non-fleet user or integration pinned in `daemon.eligible_user_ids` beforehand: also wakes.  The same tag from an unpinned sender producing no wake is the expected result, not a failure.
E. Replay of the same message: no second email.
F. Relay or SMTP outage: the inbox row exists, failure recorded, one email on recovery.
G. Forged mail or POST with a bad token: refused, no wake, no action.

## Cutover gate

Webhooks for WISE and ECHO are retired only when A to G pass on both seats and each receiver recorded a
receipt.  Retirement removes the seat from `daemon.outgoing_webhook_seats`; the Zulip bot type change (outgoing-webhook
bot to a normal bot) must land in the same step, because a `bot_type == 3` bot not in the list is refused at
connect.  `outgoing_webhook_seats` is a `[daemon]` key, so a merged PR does not reach the live file:
`apply_live_config.py` refuses `[daemon]` changes and the entrypoint seeds `/data/listener.toml` only once.  Apply the
list change to the live file with the `eavesdropper settings` verb (its allowlist includes
`daemon.outgoing_webhook_seats`) or a backed-up manual edit.  Order, one seat at a time: convert the bot, apply the
list change to the live file, restart.  Also a
separate Zulip admin step disabling the outgoing endpoints, one seat at a time, by whoever has Zulip admin.
Rollback is not a settings toggle: once the bot is a normal bot, webhook wakes return only by creating and
credentialing a new outgoing-webhook bot per `docs/protocols/zulip-outgoing-migration.md` (fresh
`ZULIP_<CODE>_EMAIL` and `_API_KEY` plus `ZULIP_OUTGOING_<CODE>_TOKEN`), re-adding the seat to the list in the live
file as above, restarting and re-enabling the endpoint.  Until then the email wake path is the only wake path for
that seat.

## Live config

Merge order: the payload PR (#2668) first.  It adds the `--seats` option to `apply_live_config.py` and the
`<SEAT>_WEBHOOK_URL`, `<SEAT>_WEBHOOK_TOKEN` and `<SEAT>_BOT_EMAIL` names to the loader allowlist
(`server/infisical_env.py` `allowed_names()` and `seat_value_usable`), so this page describes the state after it
merges.  The activation PR (#2672) merges last.

The Eavesdropper reads `/data/listener.toml` (SIMPLE_TOOLS_CONFIG), not the image copy.  The route reaches it only by
`apply_live_config.py --seats WISE,ECHO --apply`: seats-only, prints the per-key diff, backs up first, refuses an
invalid result or a changed `[daemon]`.  Then restart.  `--apply` replaces each named seat's whole block with the
sample's block, so a live-only key such as the old HMAC `routine` line is replaced, not kept; the old
`<SEAT>_ROUTINE_URL/KEY` names stay in Infisical, untouched and unused by the new block.  Rollback: restore the
`.bak-*` file and restart, which brings back the previous block including that route.

Current state: the repo sample and the Oct 9 fixture have both seats on `wake = "inbox"`.  Echo reports (not verified
by Wise) that the live mounted file already has both on an HMAC route to the relay's listener paths, and that the
existing `<SEAT>_ROUTINE_URL/KEY` hold that route's URL and key.  Either way those names are left untouched in
Infisical, and restoring the backup restores whichever block was live before.
