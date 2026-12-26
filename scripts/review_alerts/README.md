# Review Alerts

The review-alert service watches the pull requests a chat opened and wakes that chat when a review, a finding, a check or a merge block needs it.  It runs inside the Operator listener on the server (`operator_loop.py`).

## How An Alert Finds Its Chat (AFC-1078)

Only open pull requests are bound, in this order:

1. The claim on the relay's creation record.
2. With no usable claim, the pull request's title:  its letters, else a chat with the same title (`title_origin.py`, and `docs/protocols/native-origin-projection.md` for the rule and the owner's words).
3. Otherwise one Side-Chats mention of the seat's bot.  A claim whose chat is closed also goes here:  the chat keeps its letter, so no other chat is given its alert.

The cycle line and `status.json` count each kind (`binding_kinds`), each mention's reason (`fallback_reasons`), why a title matched nothing (`title_misses`) and each hold (`hold_reasons`, in the cycle line).  `status.json` also lists every title match by pull request (`title_bindings`), and the alert's ledger row names the chat (`bound_by`, `target_*`).

A chat holds at most 32 pull requests.  Each cycle frees the ones it read as closed (`slots_freed`).  A chat with no free slot is the hold `binding-limit`.

An entry in `RA_SEAT_MAP_JSON` or `RA_PLATFORM_MAP_JSON` that is not text of the right shape is left out, and every other seat keeps its alerts.  `status.json` lists it by setting and key, never its value (`skipped_settings`), and the start logs one `review-alert-settings-skipped` line.  Until it is fixed, a seat with a bad platform entry gets Side-Chats mentions, and one with a bad seat entry has no known bot, so its alerts wait as `message-pending`.  A setting that is not a JSON object still stops the service from starting.  The standalone `python -m review_alerts.service` does the same for `RA_SEAT_MAP_JSON`, on standard output as `settings_skipped`;  it binds no chats, so it never reads `RA_PLATFORM_MAP_JSON`.

Both maps may use any published name of a seat, such as ROB for MA (`identity.canonical_seat`).  If two names of one seat give two platforms, the first is kept and the second is listed as skipped.  Two bots may also share one seat:  each bot's pull requests, and the seat's bound issues, all keep their alerts.

`issue_census_dropped` in `status.json` counts the bound issues the last finished read of the registry left out, by reason:  `seat-unmapped`, `platform-not-configured`, `platform-mismatch`, `identity-incomplete` or `issue-invalid`.  `row-invalid` counts registry rows instead, because a row that cannot be read has no issues to count.  If the last read failed, `issue_census_error` says why and the counts are from the last one that worked;  otherwise it is empty.

## RA_ZULIP_FALLBACK (AFC-976)

Owner ruling, December 10, 2026:  review alerts wake the exact chat that opened the pull request the way a mention wake does, with no Zulip post.  `RA_ZULIP_FALLBACK` (Infisical, read through the RA config loader) picks the route:

- On (the default, and any of `1`, `true`, `on`, `yes`):  the Side-Chats post first, then the wake that points at it.
- Off (`0`, `false`, `off`, `no`):  no post.  The wake carries `message_id` 0 with the alert's kind and head, and the router writes the chat's prompt (`docs/protocols/zulip-wake-routing.md`).
- Anything else refuses to start the service (`review-service-zulip-fallback-invalid`).

The route is decided at every dispatch, redispatch and redrive, so turning the switch changes rows already in flight:  an unposted `message-pending` row goes direct once it is off, and a redriven direct row posts once it is back on.  With it off:

- A pull request whose origin cannot bind for a permanent reason (`MENTION_FALLBACK_HOLDS`) is held in the ledger with reason `zulip-fallback-off:<reason>` instead of a Side-Chats mention.
- A seat that is mention-only by design (no chat to wake) and the issue lane keep their posts.
- Each direct row records the chat it was sent to (`target_seat`, `target_session`, `target_letter`, `target_generation`), so a wrong binding can be audited without a Zulip copy.
- A held direct row can be recovered with `RA_RECOVER_HELD`, with `message_id` 0 in its selector;  message 0 is refused for a row that was not direct.
- A direct wake whose delivery outcome is unknown ends as status `unknown`, reason `transport-unproven`, as any wake does.  It is not retried, and there is no Zulip copy to fall back to.

## Deploy Order

Turn the switch off only after every step below is live:

1. The adapter checkout the CLAUDE chats run (`assigned-hosted-stdio`), then reconnect each chat's MCP server, so new pull requests carry origin claims.
2. The server router (`wake_router.py`), so it accepts message-0 alerts and writes their text.
3. Every receiver that takes wakes from the router, Mac receivers included.  An older receiver refuses a wake that carries the alert fields, and that alert then holds.
4. Then set `RA_ZULIP_FALLBACK` to `off` in Infisical and restart the Operator listener, which reads it when the service starts.

To roll back, set the switch on first.  The router stores an ordinary wake without the alert fields, so an older router still loads its queue;  drain any direct alerts still queued before rolling the router back.
