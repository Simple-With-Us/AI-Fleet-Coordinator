# Review-origin projection trust and availability

For CODEX `gr_open_pr` with per-call native context, the hosted tool requires a service-owned exact projection before creation. Invalid or conflicting metadata, failed projection, and explicit claims disagreeing with the projection hold creation. `sessionId` is never substituted for the concrete `threadId`.

Callers without native context retain the existing ordinary PR and explicit three-claim compatibility path. An explicit session/letter/generation envelope on this path is caller-supplied data, not verified per-call custody. A shared seat credential authenticates the seat, not a particular chat. Neither explicit claims nor native metadata alone authorize a review alert. The protected first-confirmed creation receipt and independent canonical registry binding checks remain mandatory. Missing creation-time claims are not filled in on the receipt later;  a review alert may then find the chat from the pull request's title (below).

The dedicated HTTPS projection returns exactly:

- `origin_session_claim`: lowercase UUID, equal to the requested concrete session.
- `origin_letter_claim`: two uppercase letters.
- `origin_generation_claim`: positive safe-integer JSON number, not a string.

The network client validates this strict envelope before returning it. `resolveNativeOriginClaims` independently checks the envelope and requested-session match and copies/freezes the accepted claims. No response title, route, credential or extra field becomes an origin authority.

`REVIEW_ORIGIN_CODEX_READ_KEY` is an optional capability with one canonical record: Fleet-OPS prod `/zulip`. The listener retains this one name from its existing secondary-project `/zulip` read. That source uses the already-bound listener reader, not the primary AFC `/operator` reader. A record under either primary source holds the capability instead of becoming a fallback. The loader strips container copies and keeps its existing printable-length, unresolved-reference and key-reuse checks. A missing or unusable optional key disables the projection, not the general listener, registry or sweeper. Required shared-source and identity failures retain their existing startup behavior.

The Worker lazily reads that same key and `REVIEW_ORIGIN_READ_URL` through its existing Fleet-OPS `/zulip` runtime loader only when a verified exact CODEX creation invocation needs them. The URL is the existing public HTTPS projection endpoint with the exact `/registry/v1/review-origin` path. The shared runtime cache applies. Neither value falls back to a persistent Cloudflare binding, including in `off` or transitional `fallback` mode. Do not change the global Worker workspace or add a second Infisical record to make this capability work.

The listener and Worker use their own existing scoped readers. No reader token is shared, no grant is widened, and no new transport or registry path is introduced. The daemon logs fixed reasons and variable names, never values. Exact-context PR calls still hold if the projection or its canonical source is unavailable.

## A Title May Name The Chat When No Claim Does (AFC-1078)

Owner, December 22, 2026, asked "Let a review alert use the letter in a pull request's title to find its chat?":  "yes use title if it matches without letter".  This replaces the earlier rule that a title was never used.

It applies only to a creation record with no usable claim, only among the open chats of the seat the relay authenticated, and only when exactly one chat matches.  `scripts/review_alerts/title_origin.py` tries, in order:

1. `title-letter`:  the letters, generation and host in the title's bracket.  A title that names another seat, a chat that is not open or letters that cannot be read matches nothing, and its words are not tried.
2. `title-match`:  with no letters, the one chat with the same title.  Header brackets, letter prefixes, tickets at the front or in parentheses, PR numbers, case, spacing and punctuation do not count.  Titles also match when every significant word of the shorter is in the longer and the shorter has at least 5 of them, without the words the wake router ignores.  Two matching chats match nothing.

There is no looser rule.  Replayed on a week of alerts whose right chat was known, one shared word (the router's Topic Words rule) named the wrong chat 26 times and the right one 12, and the ticket rule was wrong 11 times of 11.

Otherwise the alert is a Side-Chats mention, as before.  The registry records how each binding was made.  A claim replaces a title match and is never replaced by one.  Anyone who can edit a pull request's title can steer its alerts to another chat of the same seat, never to another seat.

## Local adapter origin claims (AFC-976)

The assigned stdio adapter (`scripts/mcp-servers/assigned-hosted-stdio.py`) stamps the three origin claims on `gr_open_pr` itself, from one data table, `ORIGIN_SOURCES`, with one row per lettered identity.  It first drops every `origin_*` argument the caller sent.  The rows name a mechanism, not a seat:

- `meta-thread-id`:  the per-call `_meta` thread id (CODEX).
- `meta-native-origin-v1`:  the per-call `_meta` `com.simplewithus/native-origin/1` object, whose platform must be the row's platform (MiniMax).
- `parent-session-record`:  the live session record the agent runtime keeps for the process that started the adapter (CLAUDE:  `~/.claude/sessions/<pid>.json`).  The nearest ancestor within four hops counts (only the direct parent on a host with no `/proc`), and the walk passes only a process that has no record file at all:  a record that is there but fails a check ends the walk with no claim, so a nested chat whose own record fails never falls through to an outer chat.  The record must be a whole, owned file in folders no other user can write, its `pid` must be that process, and where `/proc` exists its `procStart` must equal the process start time, so a reused pid never counts.  It is read on every call, so a chat that `/clear`s or resumes in place claims the chat it holds now.  The adapter never reads a session id from its environment:  a value fixed at startup goes stale, and an agent can set it in a shell it starts.

Every row then needs the chat's private letter note (`~/.simple-tools/<SEAT>/letters/<session>.json`) for the letter and generation.  For the record mechanism a note marked ended at or after its last start holds the claim.  A note with no ended marker is not proof the chat is live:  liveness is enforced where the alert binds, since `scripts/review_alerts/operator_pr_origin.py` holds a creation whose claimed session has no open, unclosed registry row with the same letter and generation (`origin-closed`, or `origin-not-uniquely-live` when another chat answers), so a stale record or a note left open after its chat went away binds nothing.

This is same-seat attestation.  It defeats a forged tool argument, a forged environment value and a stale startup id, but any process running as the seat's OS user can write that user's session records and notes.  The adapter does take `HOME` from its environment to find the record and note folders;  that adds nothing such a process could not already do, because the folders must still be owned by the seat's user and writable by no one else, and the same user can write the real folders directly.  It names which chat of the seat called;  it does not authorize an alert by itself.  The protected first-confirmed creation receipt and the canonical registry binding stay mandatory, as above.

Source tests and isolated transport evidence are not live receipt, binding or alert-delivery qualification. Deployment and live checks remain separate.
