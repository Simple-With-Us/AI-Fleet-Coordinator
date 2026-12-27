"""The wake router every platform shares (OPS-1048;  owner design, Nov 10, 2026;  owner ruling,
Nov 11, 2026:  "the router is supposed to be for every platform").

The chain.  The listener captures a tagged message to the seat inbox and POSTs one signed
simple-tools-wake/1 body to `/wake/<SEAT>` on the one router service (`wake_service`:  one
process, one loopback port, every platform).  That seat's `Router` picks the chat
deterministically, then delivers and wakes it.  A platform supplies only how to wake one of its
chats:  a `Platform` that names its seat, its mention and its `deliver` function, registered by
one line in `wake_service.BUILDERS`.

One process, a router per seat.  Each seat served has its own `Router`, with its own state
folder, pending queue, workers, delivery cap and receipts, so a fault, an outage or a busy chat
in one seat cannot reach another seat's wakes.  Each Router asks its own `KeySource` for the
bearer;  the service gives every seat the one key WAKE_ROUTER_KEY.  `Seats` holds them and routes
by path:

    POST /wake/<SEAT>             a wake for that seat, checked against that seat's KeySource
    GET  /receipt/<SEAT>/<id>     that seat's record of a wake, with the same bearer
    GET  /receipt/<id>            the CLAUDE seat's record, the form from before
    GET  /health                  every seat, no bearer:  200 only when every installed seat is
                                  healthy
    GET  /health/<SEAT>           one seat
    GET  /pending/<SEAT>          how many of that seat's wakes wait and how long the oldest has
                                  (AFC-977), with the routine bearer only

A seat that is registered and not served answers 503 with a reason token, and `/health` names
it.  One whose module is not installed yet shows `not-installed` and leaves the overall health
alone;  one whose module is there but broken (its builder missing or failing) counts against it.
A seat nobody registered is 404.  A served seat is unhealthy while it has no routine key or no
registry address.  The body's `seat` must equal the path's, so a wake for one seat can never
land in another's queue.

The pick.  An addressed letter;  then a fragment of a session id, at least 8 hex characters, that
identifies exactly one live chat;  then the chat this topic is bound to (AFC-988:  one work chat
per topic, and a follow-up in that topic follows the same chat);  then a Linear issue id from the
topic or the excerpt, found in a chat's registry `issues` (newest `seen_at` first) or, for a record
with no `issues`, in its title;  then the topic's words in a chat's title;  then the optional
decider.  A tie within a step goes to the most recent of the tied chats.  Nobody is asked to
clarify and an ambiguous wake is never delivered to a default inbox:  an unmatched wake waits,
named `held-for-review`, until someone routes it (owner, Dec 10, 2026).  A wake whose live chats
all proved they can never take a wake, or exist only in their app, is held the same way with a
reason (`chats-cannot-take-wakes`, `chat-only-in-app`;  AFC-1115).  Only `no-live-session`,
an unreadable registry and a held wake do not deliver.  `no-live-session` is a bounded retry,
because a chat
may register before `max_attempts` runs out;  a registry that could not be read, on a host that is
configured to reach it, is not counted against the wake's attempts at all, because the registry may
come back long after `max_attempts` would have been spent, and unavailable time does not spend `max_age_seconds`.  An answer that is not an answer is malformed data rather than an outage, so it keeps the
bounded attempts, and so does a host with no registry address or key, which is a deployment fault
and not an outage.  The receiving chat
is always told how it was linked (`Wake.link_note`), and for recency that the router is not sure the
wake is meant for it.

The topic's chat.  The first chat a topic is served by stays its chat while it is live.  A binding
nobody named (a Linear issue, the topic's words, a reply link) is marked `guessed` (AFC-1132), and
a pick that names a chat (a letter, a session id, a person's assignment or a take) moves the topic
to that chat, which then stays.  A reply link also moves a guessed binding, and leaves it guessed.

The letter.  A chat is written as its platform's name and a letter of exactly two capitals,
"Claude AA".  `letter_of` reads which one a message addresses, the same way for every platform:
the body's `letter`;  else a real mention followed by the letter (`@**Claude** AA`);  else the
recipient list of the post's leading header (`[GROK: BB.2.M → CLAUDE AA, CODEX BB]`), the fleet's
own way to address a chat;  else `@Claude AA` anywhere;  else `Claude AA` at the start of a line or
of the body, after the header and its mentions;  else `Claude AA,` or `Claude AA:` later in a line,
when the text names no other chat of the seat.  The three plain forms do not read code, an inline
span or a fenced block, which shows how a chat is written and addresses nobody.  A letter no live
chat holds falls through the pick as no letter does, but the wake still carries it, and a wake that
carries a letter is not picked again when its chat is released before delivery (`_released`).  One
exception:  a wake one chat of the seat sent to another (AFC-949) goes by its letter alone.  The
listener marks such a wake, and only such a wake, with the body's `sender_letter`, the sending
chat's pair;  the router never reads it from the post's text.  When no chat that can take the wake
holds the addressed letter, it waits for one, within its bounded attempts, and never falls through
(`OWN_SEAT_LETTER_NOT_LIVE`):  the sender tagged one chat, and any other would be a sibling nobody
tagged.  Every other wake, a peer's post that opens with the seat's own header included, is picked
as if the field did not exist.

A pair and a generation.  A pair may name two live chats, because a chat that took the next
generation of a pair keeps the pair while the earlier one holds it.  The address is read in the
form it was sent in, and it is read the same way at the pick and at the delivery:  a bare pair
resolves only when exactly one live chat holds it, and a pair that names two is ambiguous, which
proves no release and names no chat, so the wake waits and never lands (`AMBIGUOUS_LETTER`).  An
address that names a generation resolves that generation alone:  it never falls through to another
chat, not when the chat it names is elsewhere and not when it is the sender's own, and it waits for
the generation it named instead.

Another seat's rows.  A chat registered on this platform under another seat's tag is no target
here (AFC-772:  three Claude chats were registered as seat ZC and their letters went unanswered).
Who is picked does not change;  the router only says what it left out, in two places.  When the
addressed letter is open on such a row, the receipt names that seat in `letter_other_seat`, and
stderr gets the code `letter-other-seat:<SEAT>`.  Each read of the platform's history counts the
open chats it left out for that reason alone (`other_seat`), and `/health/<SEAT>` gives the latest
count as `other_seat_rows`.  Health needs no key, so it does not say when that read happened:  that
would show when a seat was last woken.  The count is absent until a history has been read in this
process, health asks the registry nothing, and the count never changes `healthy`.  A row with no
seat or a malformed one is not counted:  it names nobody.

The Mac route (AFC-836).  A chat on the Mac is delivered over one ssh route, by claude_wake for
every platform.  Each seat's health says what that route last answered a delivery
(`mac_route_answer`:  `answered`, `unreachable`, `refused`, `no-answer` or `failed`, and how many
answers in a row gave it;  `Router.route_answer_health`), and its last gate check with the time of
that check (`mac_route_check`).  Health needs no key, so it does not say when a delivery's answer
came:  that would show when the seat was last woken.  The preflight passes for a gated key and an
ungated one alike, so whether the Mac forces the router's key to its gate is a check:
`GET /route-check/<SEAT>`, for the routine bearer, sends one command the gate refuses
(`Router.route_check`, claude_wake.gate_check), runs nothing on the Mac, and answers `gated` only
on the gate's own refusal.  Neither field is there before the first answer or check in this
process, and neither changes `healthy`.

A Mac that stops answering (AFC-1071).  `healthy` is about the router, and a router whose Mac is
unreachable still delivers to every chat on its own host, so `healthy` stays true.  What changes is
said beside it:  once the route's last `mac_unreachable_degraded_after` answers in a row were
`unreachable` (`Router.route_degraded`), the seat's health carries `degraded: true` and
`degraded_reason: "mac-route-unreachable"`, and the whole health names the seats in a `degraded`
list.  The fields are there only while it is true.  They clear at the next answer from the route
that is not `unreachable`, or when a gate check reaches the Mac, and the count is this process's
own, so a restart starts it again.  `mac_route_answer` also says `why` when ssh said why (one word
of `ROUTE_UNREACHABLE_WHYS`, such as `key-refused`):  a Mac that is up and refuses the key reads
`unreachable` to the preflight exactly as a Mac that is off does, and only this word tells them
apart.  An unreachable Mac never holds up a chat on another host:  a waiting wake blocks only the
chat it was picked for (`_claim`), and each seat has its own queue.

A reply link.  The listener may add `"linked_by": "reply"` when the message answers one a chat
posted, with the letter of that chat.  Any other value is ignored.  It changes no step of the pick:
when that letter picks the chat, the receipt says `picked: "reply"` and `reason: "reply"`, and the
chat is told it was linked by reply.

A session id may carry a `sess_` prefix, in the registry or in the text.  It is not part of the
fragment:  a fragment is compared with the id's hex alone.

The sender is never the target.  A fleet post header carries the sender's own fragment, as in
`[SEAT·4984a346: AA.4.S → OTHER]`.  So a leading header is not searched for a fragment, except the
text after its arrow, which is an addressee, and no step picks a chat whose session id starts with
the fragment in that header.

What is searched.  The listener wraps the message in one marker pair, `BEGIN_UNTRUSTED_… nonce=N`
first and `END_UNTRUSTED_… nonce=N` last (adapters.routine_excerpt), and that frame is unwrapped:
it counts only when its END is the last line.  Any other marked block, nested in the frame or not, is
dropped whole, from its BEGIN line to the END line with the same kind and nonce, or to the end of
the text when it never closes:  nothing inside one is a header, a letter, a fragment or an issue.
Quoted text addresses nobody:  a ```` ```quote ```` (or `~~~quote`) block and a line starting with
`>` are left out of the letter and fragment search, though an issue id there still counts.

A platform whose delivery is just one command needs no `deliver` of its own:  `command_platform`
builds the whole `Platform` from a short spec.  Otherwise, a `deliver` is one plain function:

    def deliver(target: Target, wake: Wake, host: str) -> Delivery

`host` is the host this router runs on, resolved once per wake (One Host, below):  the
same host goes to the exclusion and to the delivery of that wake, so the two cannot name
different hosts.

`target` is the picked chat (`session_id`, `letter`, `host`, `title`, `thread_link`, `generation`).
`wake` is metadata only (`wake_id`, `message_id`, `channel`, `topic`, `zulip_link`, `sender`, `dm`,
`letter`, `picked`, `reason`, `link_note`), and never holds the message body:  a platform's prompt
names the thread, says to read it and includes `link_note` as it stands.  It runs on a worker
thread, may take as long as it needs, and is never called twice at once for the same `session_id`.
It returns a `Delivery` whose `outcome` is one of:

    sent         handed over, with no proof it was read;  set `ack` to "confirmed" if you have proof
    completed    the chat ran the wake to the end (a headless resume that exited 0)
    busy         the chat cannot take it yet;  the wake waits, and this uses up no attempt
    unreachable  the chat's host did not answer;  the wake waits, and this uses up no attempt
    failed       this try failed and cannot have run the wake;  it is retried up to `max_attempts`
    refused      it can never work, or a retry could run the turn twice;  no retry except for a
                 classified target-ineligible never-run refusal on an unaddressed pick
    unknown      it may have run the wake and nobody can tell;  it is not retried (a retry could
                 run the turn twice) and not recorded as delivered;  the receipt keeps it visible

A `failed` whose code is one of `REPLY_FAILURE_CODES` (AFC-1071) is the one `failed` whose prompt
did reach the chat:  the chat's own record shows that the first reply to it was an API error (a
sign-in that failed, a rate limit), which ends the turn before anything runs.  It is retried like
any other `failed`, to the same chat, and the platform's last mile then sends a short retry line
in place of the prompt, so a chat never holds one wake's prompt twice (What a turn did, below).

Any exception counts as `failed`, so a `deliver` that may already have started the turn must catch
its own errors from that point on and return `refused`.  `route`, `code` and `note` are short fixed
codes for the receipt, never message text and never a credential.  A receipt says `delivered: false`
for a refusal only when its code is in `NEVER_RAN` or in the seat's own module's `NEVER_RAN` (the
Router's `never_ran`):  any other refusal may follow a turn that started, so it says
`delivered: null`, because nobody knows.  The classified never-run refusals, `session-subagent`
and the platform's own `TARGET_INELIGIBLE` (AFC-977), mean the selected binding cannot receive a
chat wake.  An unaddressed pick excludes that exact binding and picks again at once, with no
backoff, within the same attempt and age caps, and later unaddressed picks skip the binding for
INELIGIBLE_MEMORY_SECONDS;  an addressed pick and every other refusal stay final.  A refusal in
SKIPPED_TARGET_SECONDS is final for its wake too, and only makes later inferred picks skip the
chat (AFC-1071).

Waits are bounded (AFC-977).  Only an occupied chat (OCCUPIED_CODES and the platform's own
OCCUPIED) or an outage (OUTAGE_CODES) pauses `max_age_seconds`;  every other `busy` or
`unreachable` answer waits and ages.  Every `busy` answer but an outage counts toward
`busy_ceiling_seconds` on the chat that gave it:  at the ceiling an unaddressed wake excludes that
chat and is picked again, and an addressed wake on an occupied chat ends `dead` with BUSY_CEILING
(an addressed wake on any other busy answer is already ageing, so it ends at its age).  The
wakes queued behind it on that chat never waited the ceiling, so none of them ends with it
(AFC-1121):  an unaddressed one that another chat can take moves there as BUSY_CEILING_HEAD, and
every other one stays queued, gets its own try and waits under its own ceiling and age.  A wake
its chat's side holds (PARKED_CODES and the platform's own PARKED) never moves and ends
`unknown`.  A platform with `park` (Muse Code) also has the wakes queued behind a parked one
parked, in arrival order and never run, so the chat's next tool call takes them all (AFC-1136,
`_park_behind`).  The busy wait doubles
from `busy_retry_seconds` with each answer of the same code, up to BUSY_BACKOFF_MAX_SECONDS, and
starts over when the answer changes.  So an addressed wake lives at most `busy_ceiling_seconds`
plus `max_age_seconds`, and an unaddressed one that ceiling once per chat it is picked for (each
re-pick within the attempt cap) plus `max_age_seconds`;  an outage alone pauses it without bound,
since an outage says nothing of the chat and the wake waits for the router's own dependency.

The answer and the durability.  The listener waits at most its routine timeout, resends with the
same id, and treats any 2xx as accepted, so it never retries after one.  So the POST only checks
and reserves:  the accepted wake is written to `pending/<wake_id>.json` and fsynced BEFORE the 202
goes out, a worker does the pick and the delivery, a restart replays whatever is still pending, and
the entry is dropped only once the final receipt is written.  An id with a final receipt answers
that record;  an id still pending answers 202 again and starts nothing.

A wake that may already have run a turn is never run again:  a duplicate turn is worse than a final,
visible failure, because the sender can see the receipt and send again.  So an in-flight mark is
made durable before `deliver` is called (no mark, no delivery) and cleared when the outcome is
recorded.  A replay that finds the mark writes a `dead` receipt with the code
`interrupted-during-delivery`, whose `delivered` is null because nobody knows, and does not deliver.
A wake the router never started is replayed and delivered, and its receipt says `replayed`.  SIGTERM
stops new work and waits up to `shutdown_wait_seconds` for running deliveries, so a normal restart
interrupts none of them.

Held wakes and age (AFC-1140).  A held wake more than RELEASED_INFER_MAX_AGE_SECONDS past its
acceptance is released by a person only:  a take, a person's post that names a chat, or the wake's
own tag when a person wrote it (the body's `owner`).  No topic binding, issue, title, decider or
recency step gives it a chat, no agent's post or reply link assigns it, and a sign-in hold stops
being tried.  It stays held, listed, for as long as it takes.  Inside the window nothing differs.

A pick can go stale while its wake waits, so the registry is asked again immediately before the
delivery, ahead of the in-flight mark.  If the letter no longer names that session at the generation
picked, nothing is delivered:  a wake addressed to a letter ends in a `dead` receipt with the code
`target-released`, because the letter's new holder is not who the sender meant, and any other wake
goes back through the pick.  There it is inferred a new chat only while it is no older than
RELEASED_INFER_MAX_AGE_SECONDS from its acceptance (AFC-1139):  an older one is held for a person,
named `chat-closed`, because the chat it waited for is gone and a topic, an issue or a title would
hand another chat old work.  A registry that cannot be read is a bounded retry, never a blind
delivery, and so is a live row that does not name a well-formed chat of this seat:  a row with no
seat, or a malformed one, is no target and no proof of release either.  Receipts name the selected
generation as `picked_generation`.

One Host (AFC-907).  The router resolves the host once per wake and hands that one host to
the exclusion and to the delivery of the same wake, so a setting that changes between the
pick and the delivery cannot leave the two naming different hosts.  A platform says how
the host is read with `Platform.resolve_host`, which the router calls once per wake;  a
platform with no resolver names no host, and its exclusion and delivery then use their own
reading.  The host is kept with the wake, so a wake that waits and is delivered later is
delivered under the host its exclusion judged it by.

Settings not yet confirmed.  A router whose settings have not come from a successful read in this
process does not know whether delivery is on, and "off" would close every pending wake as `held`.
So until the config says `confirmed`, workers leave wakes pending, use up no attempt and look again;
`max_age_seconds` bounds available time, not a discerned never-submitted outage, and only a plain dict of settings is confirmed from the
start.  A replayed wake under such settings is neither delivered nor aged out (AFC-977);  one
found in flight still ends `interrupted-during-delivery`, as under any settings, and once the
settings confirm delivery off, pending wakes close as `held`.

One chat's wakes run in the order they came.  A later wake waits behind an earlier one for the same
chat until that one is settled;  it is not failed as busy.  A wake that still cannot be delivered,
or has spent `max_age_seconds` of available time when its turn comes, ends in a `dead` receipt, visible in the
seat's state directory and at GET /receipt/<SEAT>/<id>, and its message is in the seat inbox
regardless.

Turns (AFC-831).  One idle turn of a chat may carry several of its pending wakes:  a head and up
to seven riders, so a chat that was busy for an hour is not woken twenty times when it goes idle.
It is an opt-in.  A platform takes part only by declaring `Platform.deliver_turn`,

    def deliver_turn(target: Target, head: Wake, riders: tuple[Wake, ...], turn_id: str, host: str) -> Turn

with the same rules as `deliver` (an exception is `failed`), and only while the setting
`turn_max_wakes` (WAKE_ROUTER_TURN_MAX_WAKES;  1 is off, and unset counts as not set) is 2 or more;  the core
never goes past TURN_MAX_WAKES.  Every other seat, and every wake that cannot ride, takes the path
above, unchanged.  Only exact addresses ride (`certain`:  a letter, a reply, a session id or an
exact-origin required session) and only to the same session, letter, generation and host as the
head, so a pick the router is not sure of is delivered alone, as before, and a turn never makes
it certain.  An exact-origin wake's attested constraints (its required session, and the letter,
generation and PR binding it carries) are re-verified for every member against the one registry
read made before the turn:  the head by the check before delivery, each rider when the turn is
gathered (`_contracts_ok`), and a member whose constraints no longer hold stays pending and
leads or rides a later turn, never delivered on an unproven claim.  The pick is the
router's own, made on the addressing without the sender's own quoted tags, so a sender quoting
itself never makes a wake ride.  A run is contiguous:  the walk from the head stops at the first
wake of that chat that cannot ride, so one chat's wakes still run in the order they came.  A head
whose chat has answered it `busy` goes alone from then on (`busy_seen`, kept in its pending
file):  riders are not marked for every try at a chat that is in a live turn, and the wakes
behind that head ride the next turn.  A registry outage is answered as it is for a wake alone:
the check before delivery runs before any rider is marked, and an outage there or in the turn's
answer sends the head back with no attempt spent and no `busy_seen`, and every rider back with
nothing used (`_settle_turn`).  Membership is fixed before any
effect:  each rider's pending file is marked first (an attempt, the in-flight mark and `ride`),
then the head's file takes the manifest (`turn`) with its in-flight mark as the last write before
`deliver_turn`.  A crash after that commit closes every member the turn may have carried through
the replay rule above, as `unknown` with the code `interrupted-during-delivery` (a wake outside a
turn keeps `dead`), and never runs one twice.  A rider whose head holds no committed manifest of
its turn, or whose settled head says the turn did not carry it, ran nothing:  the replay takes its
marks back with nothing used.  A rider counts as carried only when the far side names it, in
order, in a readable echo of the offer (`Turn.carried`):  no echo means only the head was
carried, and an echo that cannot be read after a turn ran closes the riders `unknown` with
`turn-unconfirmed`.  A rider not carried goes back to pending with nothing used, and leads or
rides a later turn.  Each member keeps its own receipt id, done file and ledger row, and its
receipt adds a `turn` object:  its id and role, and for the head the members, their message ids
and what was carried (`[]` when nothing was, null when the answer could not say).  The prompt is
one fixed core text (`turn_text`):  ids and the router's own notes only, at most
TURN_MAX_PROMPT_CHARS long.  A platform gives a turn its one-wake time limit once per member, so a
turn can outlast `shutdown_wait_seconds`:  a restart during one closes its members as above and
never runs one twice.

A delivery can run for many minutes, so it does not keep a place in the worker pool:  a worker that
starts one hands its place to a fresh thread and ends once that wake is settled, and a chat that
hangs cannot starve another chat.  `max_deliveries` caps how many run at once, because each may be a
whole headless turn;  a wake over the cap waits and uses up no attempt.

What a turn did (AFC-1071).  A prompt in a chat's transcript proves the hand-over and nothing
more:  the turn it starts can end at once on an API error (a sign-in that failed, a rate limit),
and a receipt that says `delivered` for that is false.  A platform that can read the chat's own
record therefore reads the first reply after the prompt, through one shared contract:  its
`classify(record, wake_id)` names each record `TURN_PROMPT`, `TURN_REPLY`, one of
`REPLY_FAILURE_CODES` or "", `reply_evidence` walks the record with it (`await_reply` waits a
bounded time for the first reply), and `delivery_after_reply` is the one decision:  a first reply
that is an API error makes the delivery `failed` with that code, and anything else leaves it as
the platform had it.  Only a code is kept, never the reply's text and never a child's output.
The retry is the ordinary counted one (`_retry`), to the same chat, with no loop of its own.
Before a platform sends, it reads the same record for this wake id:  no prompt, and the prompt
goes;  a prompt whose first reply ran, or has not come yet, and nothing is sent (`ALREADY_IN_CHAT`);
a prompt whose first reply was an API error, and only a short retry line of the router's own
words goes, so one wake's prompt is never in a chat twice.  A reply of the main chat after that
failure that is no API error (someone carried on in the chat) counts as a reply that ran, so
nothing is sent then either:  only a failure that nothing ran after is retried.  A wake that
still fails after `max_attempts` ends `dead` with the reply's code and `delivered: false`.

Held wakes can be read and taken (AFC-1071).  A wake the rules cannot route waits, named
`held-for-review`, until someone routes it (AFC-988), and a wait nobody can see is a wake nobody
routes.  The count stays off the keyless health for the reason given there:  health needs no key,
and a count that moves shows when a seat was woken.  So the reader is the seat's own state, which
only the router's account can open:  `read_held` lists a seat's held wakes from its pending files
as pointers (`held_pointer`:  the id, the age, the channel, topic, sender, message id and link,
never a body, which no record holds), and `simple-chat wake-router held` prints that for the
seat that asks.  A chat takes one with `simple-chat wake-router take <id>`:  the command leaves
one private request file in the seat's take folder (`request_take`), a worker answers it
(`serve_takes`, at most once a second and never twice), and `take_held` assigns it.  The take
folder is the service's own, beside the seats' queues and never inside one (`Router.takes`):  a
queue folder holds custody, and the upgrade's census refuses a name it does not know in one that
a last mile shares (`router_upgrade._muse_spool`), so a chat asking must never add one.  The take is
the person's assignment made by the chat itself:  the wake's topic goes through `_assign_held`
unchanged, the pick's `assigned` step delivers it, the topic is bound to the chat as any
assignment binds it, and the receipt says `picked: assigned`, `reason: taken`.  Before it
assigns anything the router asks its own pick, dry, and refuses a chat the wake cannot go to
(`TAKE_CODES`).  One take per wake, and a person's assignment wins:  a take never replaces a chat
a person named, live or not, nor another chat's take that no try has held again since
(`held_claim`), and the listing's `assigned` is that same test.  Whether a chat may assign work
to itself is the owner's decision, so `take_held` refuses everything unless `held_take_enabled`
is true (WAKE_ROUTER_HELD_TAKE_ENABLED, off until he turns it on);  the listing does not depend
on it.  No post is made for any of this:  the
Operator sends no message, and the listing is read when a chat asks for it.

The test flag.  A body with `"test": true` is answered at once with the whole pick and its note (the
fields in `test_answer`), writes a receipt marked as a test and delivers nothing.  It never calls
the decider and never reserves its id.

The answers carry no `ok` field on purpose:  the listener reads a body with a boolean `ok` as the
hosted Worker's settled outcome (adapters.routine_answer), which this is not.

No message body is stored, logged or forwarded.  The excerpt is read for an addressed letter, issue
ids and session-id fragments, and then dropped:  only those validated tokens are kept.
Zulip-authored names pass the secret scanner before they are kept.  A review alert with no Zulip
message (`message_id` 0, AFC-976) carries no body either:  its prompt is the router's own fixed
template filled with validated tokens only (`direct_text`).

Python 3.11+, standard library only.
"""

from __future__ import annotations

import errno
import hmac
import inspect
import json
import math
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from re import Pattern
from typing import Any

from . import registry_api, secretscan

CONTRACT = "simple-tools-wake/1"
MAX_BODY = 64 * 1024
WAKE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: The fleet session-id shape (fleet-apps.json `sessionIds`):  a `require_session` wake
#: field must carry a full id in this shape, never a fragment.
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{3,127}$")
#: A `require_letter` wake field carries exactly the letter shape:  two capitals.
REQUIRE_LETTER_RE = re.compile(r"^[A-Z]{2}$")
#: A `require_pr` wake field names one pull request:  owner/name#number.  The origin
#: registry row must carry that binding (the session's own seat-lane write).
REQUIRE_PR_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}#[1-9][0-9]{0,8}$"
)
WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,}")
STOP_WORDS = frozenset(["the", "and", "for", "with", "from", "this", "that", "ops", "afc"])
NAME_CHARS = 200
# A Linear issue id as the fleet writes it.  Its own pattern, because STOP_WORDS drops `ops` and
# `afc` and the id must not depend on the topic's words.  The edges keep `P-BF-6` from reading as
# `BF-6`.
ISSUE_ID = r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,7}"
# live.escape_body appends this note immediately after the last visible
# character.  An issue touching it could be the start of a longer number.
EXCERPT_CUT = r" \[\.\.\. cut, [0-9]+ chars\]"
ISSUE_RE = re.compile(rf"(?<![A-Za-z0-9_-]){ISSUE_ID}(?![A-Za-z0-9_-]|{EXCERPT_CUT})")
MAX_WAKE_ISSUES = 8
MAX_ROW_ISSUES = 8
# A piece of a session id:  lower-case hex, hyphens allowed where the id has them, after an optional
# `sess_` prefix that is not kept.
SESSION_PREFIX = "sess_"
FRAGMENT_RE = re.compile(
    r"(?<![0-9A-Za-z_-])(?:%s)?([0-9a-f]+(?:-[0-9a-f]+)*)(?![0-9A-Za-z_-])" % SESSION_PREFIX
)
# A fleet post header's inside:  a seat tag, then its own fragment or one of the marks below.
HEADER_RE = re.compile(r"[A-Z][A-Z0-9_-]*(·(?:%s)?[0-9a-f-]{8,})?(.*)" % SESSION_PREFIX, re.DOTALL)
HEADER_SESSION_RE = re.compile(r":\s*[A-Z]{1,2}[.-][0-9]+[.-][A-Z]\b")
# A chat written plainly, as the fleet writes one:  the name (filled in where it is used), a gap,
# and the letter, which is exactly two capitals.  `Claude cc`, `Claude C`, `Claude CCC`,
# `Claude Code` and `CLAUDE-CC` are not one.
# A two-letter team code at the start of a Linear issue (PS-151) is never an
# address.  Keep the guard next to the pair in every free-text reader, including
# the listener's same-seat check, even when the issue number is cut mid-excerpt.
ADDRESS_PAIR = rf"([A-Z]{{2}})(?!-(?:[0-9]|$)|-?{EXCERPT_CUT})"
PLAIN_LETTER = r"%s[ \t]+" + ADDRESS_PAIR + r"\b"
#: A plain pair on its own:  a pair with a generation after it names that generation, and the bare
#: form does not read it as the pair alone, which would deliver the wake to whichever generation
#: happens to hold the pair.
PLAIN_PAIR = PLAIN_LETTER + r"(?!\.[1-9][0-9]*\b)"
# What a plain name may not follow:  a word character, or the `@`, `*`, `/` or `.` of an address, a
# mention's stars or a path.  So `jay@Claude CC` and the silent `@_**Claude** CC` name nobody.
NOT_A_TAIL = r"(?<![\w@*/.])"
# Code shows how a chat is written and addresses nobody:  the opening line of a fenced block, and an
# inline span on one line (`blank_code_spans` pairs the backtick runs;  a pattern for it
# backtracks without bound on a long run of backticks).
CODE_FENCE_RE = re.compile(r"[ \t]*(`{3,}|~{3,})[^`\n]*")
BACKTICK_RUN_RE = re.compile(r"`+")
# The mentions a post opens with, real or silent, as the posting tools write them after the header.
LEADING_MENTIONS_RE = re.compile(r"\A(?:\s*@_?\*\*[^*\n]+\*\*[,;]?)+")
# An untrusted-text marker line:  BEGIN or END, then the kind (`_ZULIP`, or nothing).
MARKER_LINE_RE = re.compile(r"(BEGIN|END)_UNTRUSTED([A-Z0-9_]*)\b")
# The opening fence of a Zulip quote block.
QUOTE_FENCE_RE = re.compile(r"[ \t]*(`{3,}|~{3,})[ \t]*quote[ \t]*")
FRAGMENT_MIN_HEX = 8
FRAGMENT_MAX_CHARS = 36
# A longer unbroken run of hex is a commit or a key, not a stated session id, and is not kept.
FRAGMENT_MAX_PLAIN = 12
MAX_FRAGMENTS = 8
# Durable per-wake exclusions are bounded even if a pending file is malformed or edited.
MAX_REJECTED_TARGETS = 64
REJECTED_TARGET_CODES = frozenset({"session-subagent"})
#: The platform's CLI said it has no model to run this chat with (AFC-932:  a Z Code chat on the Mac,
#: whose stored selection a headless resume does not load).  The code names the cause and proves
#: nothing about the wake that met it on its own:  the Z Code adapter reads it from the child's
#: whole output, which can quote the line, and books it as never ran only beside a store it could
#: read that holds no such prompt (`zcode_wake._store_answers`).
NO_MODEL_SELECTED = "cli-no-model-selected"
#: The refusals that make later inferred wakes skip the chat, each with how long (AFC-1071).  The
#: refused wake itself is never moved for one, because it may have run, and no platform can declare
#: such a code ineligible to bring that back (`Router.target_ineligible`).  Skipping the chat for
#: the wakes that come after needs no proof, since none of them has been anywhere yet.  Only the
#: steps that infer a chat skip one:  a wake that names the chat, or that was assigned to it, goes
#: there.  A day, because this fault lasts until the chat's app changes;  a wake the chat takes
#: ends it at once, and no other answer does.  Kept in the seat's state folder with its expiry
#: (SKIPPED_TARGETS_FILE, AFC-1122), so a restart does not send the next wake there again.
SKIPPED_TARGET_SECONDS = {NO_MODEL_SELECTED: 86400}
# `most-recent` is produced only on a repick, when a routed wake's chat proved ineligible and
# no rule links the wake to a chat that is left (AFC-977);  an unmatched wake is held instead
# (AFC-988).  `topic-bound` is a topic the router inferred, so it rides no turn.
REJECTED_TARGET_PICK_KINDS = frozenset(
    {"linear-issue", "topic-match", "topic-bound", "consultant", "most-recent"}
)
# How long a binding a platform proved ineligible is skipped by later unaddressed wakes of the seat,
# and how many such bindings one seat remembers.  Memory only:  a restart forgets them, each wake's
# own `rejected_targets` stays durable in its pending file, any other answer from the binding
# forgets it at once, and a pick never lets the memory empty its candidates (`pick`).  An hour, so
# a folder that was briefly missing does not cost the chat its unaddressed wakes for a day.
INELIGIBLE_MEMORY_SECONDS = 3600
INELIGIBLE_MEMORY_MAX = 512
# AFC-977 (R2).  The shared `busy` codes that say the chat is occupied right now and nothing was
# submitted:  a live turn, a held lock, an open prompt.  A platform adds its own in its module's
# OCCUPIED (wake_service), as data.  Only occupied codes and the outage codes below pause a wake's
# `max_age_seconds`.  Every other `busy` (an `unavailable` Codex chat, a Grok TUI that is not
# attached, a store that could not be read, a holder nobody can name) is time the wake ages in.
# Every `busy` answer but an outage counts toward `busy_ceiling_seconds` on its chat.
OCCUPIED_CODES = frozenset({"session-busy", "session-locked", "chat-live", "chat-live-parked"})
# The shared occupied answers that leave this wake with the chat's side, to be run later whatever
# the router does:  a wake parked for the chat's next prompt.  A platform adds its own in its
# module's PARKED.  A wake that got one is never moved to another chat, and if it ends, it ends
# `unknown` with `delivered` null (`Router._finish`).
PARKED_CODES = frozenset({"chat-live-parked"})
# A request to park a wake and never run it (`Platform.park`, AFC-1136) carries this key in its
# target, and answers PARK_NOT_HELD when no chat holds the session.
PARK_ONLY = "park_only"
PARK_NOT_HELD = "park-not-held"
# Answers that prove a park left nothing with the chat.  Any other may have, so the wake keeps its
# `parked` mark and is never moved.  An `unreachable` outcome proves it too.
PARK_LEFT_NOTHING = frozenset(
    {
        PARK_NOT_HELD,
        "bad-request",
        "remote-needs-update",
        "holder-unknown",
        "session-locked",
        "unknown-host",
        "no-ssh-destination",
        "bad-session-id",
        "no-such-session",
        "subagent-session",
    }
)
# The router's own dependencies being down (OUTAGE_CODES) are defined with their codes below.
IN_FLIGHT_MARK_FAILED = "in-flight-mark-failed"
# A wake that waited `busy_ceiling_seconds` on one chat's busy answers:  an addressed one ends dead
# with this code, and an unaddressed one excludes that chat for this wake and is picked again.
BUSY_CEILING = "busy-ceiling"
# An unaddressed wake queued behind a head that reached the ceiling on the same chat, moved to
# another chat with it:  it did not wait the ceiling itself, so its exclusion says so.  No wake
# ends for another wake's ceiling (AFC-1121).
BUSY_CEILING_HEAD = "busy-ceiling-head"
CEILING_CODES = frozenset({BUSY_CEILING, BUSY_CEILING_HEAD})
# The busy retry wait doubles from `busy_retry_seconds` with each busy answer of the same code from
# the same chat, up to this many seconds (or `busy_retry_seconds`, if that is longer):  a freed
# chat gets its wake at most this long after it lets go.
BUSY_BACKOFF_MAX_SECONDS = 180
# A pending wake older than this counts as stuck on `GET /pending/<SEAT>`.
STUCK_AFTER_SECONDS = 3600
# `GET /pending/<SEAT>` rounds the oldest pending age up to this many seconds.
HEALTH_AGE_ROUNDING = 300
# The registry's times for a row, best first.  letter_history returns only `assigned_at` today.
RECENCY_FIELDS = ("last_seen_at", "assigned_at")
HISTORY_LIMIT = 200
# Short enough that two reads fit inside the listener's default 15-second wait on a test wake.
TEST_REGISTRY_TIMEOUT = 6
REGISTRY_TIMEOUT = 15
#: How many registry reads this process has open at once, for every seat together (AFC-1071).
#: The registry's front door serves a few connections at a time and closes one more without an
#: answer (`listener_api`, eight), and that reads here as an outage.  A start wakes every worker
#: of every seat in the same instant, and held wakes that share a backoff wake together after it,
#: so without this bound the router was its own outage.  Half of the door, so the letter hooks and
#: the other callers still get in.
REGISTRY_SLOTS = 4
_REGISTRY_GATE = threading.BoundedSemaphore(REGISTRY_SLOTS)
DONE_KEEP_SECONDS = 30 * 86400
# Longer than the listener's routine timeout, so only a client that has stalled is cut off.
REQUEST_TIMEOUT = 30
# What `Seats.stop` allows past a seat's own shutdown wait before it stops waiting for that seat.
STOP_MARGIN_SECONDS = 5.0
#: How long a shutdown waits for the activation worker before it stops the seats anyway.
#: A hung start must not hold SIGTERM past the unit's TimeoutStopSec.
ACTIVATION_JOIN_TIMEOUT = 30.0
OUTCOMES = ("sent", "completed", "busy", "unreachable", "failed", "refused", "unknown")
INTERRUPTED = "interrupted-during-delivery"
EXPIRED = "wake-expired"
RELEASED = "target-released"
# A live registry row the check before delivery cannot read as a chat of this seat.
UNREADABLE_ROW = "registry-row-unreadable"
# The addressed pair names more than one live chat:  it proves no release, and it names no chat
# this wake can go to.  It is neither malformed data nor a definite release, so it keeps its own
# code and the wake's bounded attempts.
AMBIGUOUS_LETTER = "letter-ambiguous"
# A chat of the seat tagged another chat of the seat (AFC-949), and no chat that can take the wake
# holds the pair it named.  Such a wake goes by its letter alone, so it waits for the pair, within
# the wake's bounded attempts, and never falls through to a chat nobody tagged.
OWN_SEAT_LETTER_NOT_LIVE = "own-seat-letter-not-live"
# Such a wake with no pair the listener can be shown to have validated (AFC-972):  no `letter` field
# and a post this router reads differently from a listener older than AFC-972 (`wake_from_payload`),
# or the sending chat's own pair.  It wakes nobody, at once and with no retry:  waiting would not
# bind it.
OWN_SEAT_LETTER_UNBOUND = "own-seat-letter-unbound"
# The registry has no address or no key on this host:  a deployment fault, and not an outage.
# It is answered `failed`, so the retry is counted and the wake ends with the code that says so,
# and the note names the variable that is missing.
NOT_CONFIGURED = "registry-not-configured"
# A registry lookup that cannot take the (env, letter, generation) call.  It is not an outage, so
# no retry is free:  it is answered `failed`, and the code names the lookup.  An error raised
# inside a lookup that does take the call is an ordinary registry failure.
LOOKUP_CONTRACT = "registry-lookup-contract"
# The registry could not be read at all:  an outage, and not a deployment fault.  Every platform
# answers it the same way, and the router retries it without spending one of the wake's five
# attempts, so an outage cannot kill a wake the registry would have carried.
REGISTRY_UNAVAILABLE = "registry-unavailable"
# The registry answered with something that is not an answer:  malformed external data, and not
# an outage.  It is answered `failed` as well, so the wake ends after the bounded attempts
# instead of waiting on a registry that is broken rather than down.
UNREADABLE_ANSWER = "registry-answer-unreadable"
# A registered seat whose platform module is not on this host yet.
NOT_INSTALLED = "not-installed"
# The Mac route in a served seat's health (AFC-836):  whether chats on the Mac can be
# reached from this router, as a token.  Never the destination itself:  health needs no key, and
# the destination names a host.  It is the one shape the ssh route accepts (claude_wake.SSH_DEST_RE,
# which a test keeps equal to this), and the setting is the platform's `mac_ssh` (wake_settings).
MAC_ROUTE_CONFIGURED = "configured"
MAC_ROUTE_NONE = "no-ssh-destination"
MAC_SSH_DEST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]*")
# What the Mac route answered one delivery that went by it (AFC-836), as `route_answer` reads it
# from the Delivery the platform returned.  A closed list:  health carries only these words.
ROUTE_ANSWERED = "answered"
ROUTE_UNREACHABLE = "unreachable"
ROUTE_REFUSED = "refused"
ROUTE_NO_ANSWER = "no-answer"
ROUTE_FAILED = "failed"
ROUTE_ANSWERS = (ROUTE_ANSWERED, ROUTE_UNREACHABLE, ROUTE_REFUSED, ROUTE_NO_ANSWER, ROUTE_FAILED)
# The route's own codes (claude_wake._remote, the one ssh sender for every platform), by the
# answer each one is.  A test drives each of the sender's paths through `route_answer`.
ROUTE_NOT_ASKED = frozenset({"no-ssh-destination", "bad-session-id", "unknown-platform"})
ROUTE_UNREACHABLE_CODES = frozenset({"ssh-preflight-timeout", "ssh-unreachable", "ssh-dropped"})
# Why ssh itself could not get through, when it said (AFC-1071):  the one word the ssh sender reads
# from ssh's own fixed phrases (claude_wake.ssh_failure_word) and puts in the note of an
# `unreachable` delivery.  A closed list:  health carries one of these words or none, never ssh's
# text, which names the host.  "Unreachable" covers a host that is off and a host that answers
# and will not take the key, and only this word tells an operator which.
ROUTE_UNREACHABLE_WHYS = frozenset(
    {
        "key-refused",
        "host-key-refused",
        "connection-refused",
        "connection-timed-out",
        "connection-closed",
        "no-route",
        "name-unresolved",
    }
)
# What a seat's health says once the Mac route has answered `unreachable`
# `mac_unreachable_degraded_after` times in a row (AFC-1071).  It sits beside `healthy` and never
# changes it:  the router itself works, and only the wakes for chats on the Mac wait.
MAC_ROUTE_DEGRADED = "mac-route-unreachable"
# The gate check's answers that show the Mac answered and let this router's key in (the words of
# claude_wake.ROUTE_CHECKS, which a test keeps in step):  one of them clears the degraded mark.
ROUTE_CHECK_REACHED = frozenset({"gated", "unrestricted", "another-command"})
# AFC-977 (R1).  The shared codes no platform may declare as an ineligible target
# (`TARGET_INELIGIBLE`):  they say something about the host, the route or the request, never about
# the chat, so a re-pick on one would only move the wake for a fault that is not the chat's.  A
# platform's own such codes (its binary not found, its sign-in, its secret) are its module's
# HOST_CODES, as data.
HOST_ROUTE_CODES = (
    frozenset(
        {
            "bad-request",
            "bad-session-id",
            "no-ssh-destination",
            "platform-handler-missing",
            "platform-not-installed",
            "unknown-host",
            "unknown-platform",
        }
    )
    | ROUTE_UNREACHABLE_CODES
)
#: How long a gate check's answer serves further route checks (seconds):  the
#: probe is one ssh, and a slow Mac must not hold every caller behind it.
ROUTE_CHECK_DEBOUNCE_S = 30.0
#: The name the note carries when the shared loader file itself could not be read:  the loader
#: file is the one source a loader read can fail on, and it carries the same name on every host.
#: It is a token the transport keeps.
REGISTRY_LOADER_SOURCE = "operator-registry-env"
#: The name the note carries when the registry's own configuration cannot be read and the error
#: names no setting:  the source this host reads its configuration from, which is the shared
#: loader file on the Mac and the router's own environment on the server.  It is a token the
#: transport keeps, so it carries no space.
REGISTRY_HOST_SOURCE = "operator-registry-env" if sys.platform == "darwin" else "router-environment"
#: Whether this host reads its registry configuration from the shared loader file.  The Mac's
#: `wake-deliver` keeps that file, and the server's router reads the knobs it fetched, so the
#: loader probe is asked only where the loader file is this host's source.  It is a module
#: constant, so a test can ask the probe on any host.
REGISTRY_LOADER_HOST = sys.platform == "darwin"
#: How much of a registry answer's own words a delivery note carries:  a variable name and a
#: reason, and never a value.  A note crosses to another host, whose readers keep only 80
#: characters of it, so the source shapes it to that length rather than the reader cutting it.
NOTE_CHARS = 80
# A platform module with no handler of the name its table entry gives:  nothing ran.  It is one
# code for every platform, not one per platform, so it sits in NEVER_RAN here.
HANDLER_MISSING = "platform-handler-missing"
# A seat tag as the fleet writes one (identity._SEAT_RE).  A registry row must name its seat:  a
# missing one is never read as this platform's.
SEAT_RE = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,31}")
# The paths the one service answers.  A seat in a path is a seat tag and a wake id is what
# WAKE_ID_RE allows, so no path can name a folder.  `/receipt/<id>` with no seat is CLAUDE's, the
# form from before the service served every platform.
WAKE_PATH_RE = re.compile(r"/wake/(%s)" % SEAT_RE.pattern)
RECEIPT_PATH_RE = re.compile(
    r"/receipt/(?:(%s)/)?([A-Za-z0-9][A-Za-z0-9._-]{0,127})" % SEAT_RE.pattern
)
HEALTH_PATH_RE = re.compile(r"/health/(%s)" % SEAT_RE.pattern)
# The gate check of one seat's Mac route (AFC-836), for the routine bearer:  `Router.route_check`.
ROUTE_CHECK_PATH_RE = re.compile(r"/route-check/(%s)" % SEAT_RE.pattern)
# How many wakes one seat has pending and how long they have waited (AFC-977), for the routine
# bearer:  `Router.pending_health`.  Not on `/health/<SEAT>`, which needs no key and so must not
# show when a seat was woken.
PENDING_PATH_RE = re.compile(r"/pending/(%s)" % SEAT_RE.pattern)
LEGACY_RECEIPT_SEAT = "CLAUDE"
UNCONFIRMED = "settings-unconfirmed"
# AFC-977 (R2).  The router's own dependencies being down:  the registry, its settings and its
# disk.  They pause the age limit with no ceiling, because no chat is at fault.  The route to a
# host is not one of them:  an ssh that cannot reach a Mac ages the wake like any other wait, so a
# Mac that stays off for longer than `max_age_seconds` ends its wakes instead of holding them.
OUTAGE_CODES = frozenset({REGISTRY_UNAVAILABLE, UNCONFIRMED, IN_FLIGHT_MARK_FAILED})
# The `refused` codes that can only come before anything ran.  It is a list of what is known safe,
# so a new code reads as unknown until someone adds it here.
NEVER_RAN = frozenset(
    {
        RELEASED,
        "bad-request",
        "bad-session-id",
        "command-option-shaped-value",
        "no-ssh-destination",
        "no-transcript",
        "platform-handler-missing",
        "platform-not-installed",
        "session-cwd-gone",
        "unknown-host",
        "unknown-platform",
    }
)
# What the receiving chat is told, by pick reason.  Fixed sentences on purpose:  the only thing that
# can vary is {issue}, and that has matched ISSUE_ID, so no Zulip text reaches a chat's prompt.
UNSURE = "and the router is not sure this wake is meant for this chat."
#: The code a wake carries while it waits for a person to route it (owner, Dec 10, 2026:  "Keep
#: unmatched wakes in a held queue until someone assigns them").  A wake the rules cannot route
#: is never delivered to a default inbox:  it waits here, named, until someone routes it.
HELD_FOR_REVIEW = "held-for-review"
#: Why a wake is held when chats were there but none of them can take it (AFC-1115), kept on the
#: held wake as its `held_reason` and listed with it.  Without one of these the hold is the plain
#: one above:  the rules matched no chat.  `HELD_APP_ONLY`:  every chat the wake could go to exists
#: only in its platform's app, which no last mile on this host reaches (a platform's `exclude`
#: names such a chat with this code, `Excluded`).  `HELD_INELIGIBLE`:  every chat it could go to
#: has refused a wake as one it can never take (TARGET_INELIGIBLE).  Either way the wake is a
#: message nobody has read, so it waits for a person instead of ending dead.
HELD_APP_ONLY = "chat-only-in-app"
HELD_INELIGIBLE = "chats-cannot-take-wakes"
#: `HELD_SIGN_IN`:  the chat's first reply was refused for the model's sign-in (REPLY_AUTH_FAILED)
#: on its host, so it waits for someone to sign in there (SIGN_IN_* below).
HELD_SIGN_IN = "host-sign-in-needed"
# A live chat on a host for which this platform has no delivery route (AFC-1116).
HELD_NO_ROUTE = "no-route-to-chat"
#: The chat this wake waited for closed, and the wake is too old to infer another one for it.
HELD_CHAT_CLOSED = "chat-closed"
HELD_REASONS = frozenset(
    {HELD_APP_ONLY, HELD_INELIGIBLE, HELD_SIGN_IN, HELD_NO_ROUTE, HELD_CHAT_CLOSED}
)
#: AFC-1139, AFC-1140.  The oldest a wake may be, counted from its acceptance, and still be
#: inferred a new chat after the chat it waited for closed, or released from a hold without a
#: person (`Router._held_past_window`).  It is the listener's wake window (`[daemon]`
#: `stale_after_minutes`;  owner, Dec 24, 2026:  a message up to 12 hours old still wakes after an
#: outage), and a test keeps the two equal.
RELEASED_INFER_MAX_AGE_SECONDS = 12 * 3600
#: AFC-1115.  A first reply refused for the model's sign-in (REPLY_AUTH_FAILED) is the host's fault,
#: not the wake's:  the CLI that resumes the chat there is signed out, or cannot reach its login
#: Keychain from the router's ssh session.  So the wake is held, named HELD_SIGN_IN with the chat's
#: registry host (`sign_in_host`), spending no attempt and with its age paused, and the later wakes
#: for that chat wait behind it, so a new tag adds no prompt to the chat.  The hold is tried again
#: SIGN_IN_PROBE_SECONDS after the first refusal, then twice as long after each one, up to
#: SIGN_IN_PROBE_MAX_SECONDS:  a few tries a day while nobody signs in, each one the platform's retry
#: line, since the chat already holds the prompt.  The count lives on the wake, so a restart keeps
#: it.  The tries stop at the wake window unless a person released the wake (AFC-1140).  Only the
#: chat is held:  a live chat on the same host is reached another way and still takes
#: its wakes.
SIGN_IN_PROBE_SECONDS = 3600
SIGN_IN_PROBE_MAX_SECONDS = 12 * 3600
#: The refusal a platform's last mile gives a chat that exists only in its app, where the pick
#: could not tell (a chat on another host):  a rejected binding with this code holds the wake as
#: HELD_APP_ONLY, not HELD_INELIGIBLE.  Antigravity's APP_ONLY is this code, and a test keeps them
#: equal.
APP_ONLY_REFUSAL = "conversation-app-only"
#: AFC-1115.  A first reply that hit the model's rate or usage limit (REPLY_RATE_LIMITED) is no
#: fault of the wake:  it waits for the limit to reset and spends none of its attempts, and its age
#: is paused meanwhile.  The wait runs to the reset time the platform read from the error
#: (`Delivery.retry_at`) plus RATE_LIMIT_SLACK_SECONDS, or, without one, the next step of
#: RATE_LIMIT_BACKOFF_SECONDS.  Every wait is at least RATE_LIMIT_MIN_WAIT_SECONDS, and all of them
#: together at most RATE_LIMIT_MAX_WAIT_SECONDS:  past that a rate-limited reply counts as a failed
#: try again, so the wake still ends within its attempts and never lives for ever.  Two days covers
#: a five-hour limit many times over and most of a weekly one.
RATE_LIMIT_SLACK_SECONDS = 120
RATE_LIMIT_MIN_WAIT_SECONDS = 300
RATE_LIMIT_BACKOFF_SECONDS = (1800, 3600, 7200)
RATE_LIMIT_MAX_WAIT_SECONDS = 48 * 3600
#: The picks that claim a topic for the chat they name (AFC-988:  one work chat per topic).
#: The first chat a topic is served by is that topic's chat, and it stays:  a later addressed
#: pick is still delivered to the chat it names, but it does not move the topic's chat, unless the
#: binding was only guessed (GUESSED_CLAIM_PICKS).  The two picks left out name no work chat:  the
#: decider is the fleet's one deliberate chooser and says it is not sure, and an exact-origin wake
#: names one chat by attestation, not a topic's work.
TOPIC_CLAIM_PICKS = frozenset(
    {
        "letter",
        "reply",
        "session-id",
        "linear-issue",
        "topic-match",
        "topic-bound",
        "assigned",
    }
)
#: The picks that are a person naming a chat (AFC-988:  a held wake waits for someone to
#: assign it).  A person who posts in a topic, naming a chat, assigns the wakes that topic
#: holds to that chat.  The assignment is remembered on the wake, so a second post naming the
#: same chat says nothing new and does not restart the wait.
ASSIGNED_PICKS = frozenset({"letter", "reply", "session-id"})
#: AFC-1132.  The claim picks in which nobody named the chat:  a Linear issue, the topic's words,
#: the topic's own binding, and a reply link, which is the listener's own reading of who posted in
#: the topic earlier.  A binding one of these makes is marked `guessed`.  Every other claim pick
#: names the chat (its letter, its session id, a person's assignment or the chat's own take), and
#: its binding, like one written before the mark existed, stays while its chat is live.
GUESSED_CLAIM_PICKS = frozenset({"reply", "linear-issue", "topic-match", "topic-bound"})
NAMING_PICKS = TOPIC_CLAIM_PICKS - GUESSED_CLAIM_PICKS
#: The picks that move a guessed binding to their own chat.  A reply link moves it, because that
#: chat did post in the topic, and leaves it guessed.  A router guess never moves a live binding.
TOPIC_TAKEOVER_PICKS = NAMING_PICKS | {"reply"}
#: How many topics one router remembers.  A binding is the router's own record of which chat
#: serves a topic;  the oldest goes first when the table is full.
TOPIC_BINDINGS_MAX = 256
TOPIC_BINDINGS_FILE = "topics.json"
#: The chats later inferred picks skip, each with when its skip ends (AFC-1122, SKIPPED_TARGET_SECONDS).
SKIPPED_TARGETS_FILE = "skipped.json"
#: Far more than a full table (INELIGIBLE_MEMORY_MAX rows) takes, so a larger file is not the router's.
SKIPPED_TARGETS_MAX_BYTES = 512 * 1024
#: Held wakes can be read and taken (AFC-1071;  module docstring).  A chat of the seat leaves a
#: take request as one private file in the seat's take folder, `requests/<wake id>.json`, and the
#: router answers it in `answers/`.  The take folders of every seat are under this one name in the
#: service's own state (`wake_service.takes_root`), never in a seat's queue folder.  A request
#: older than HELD_TAKE_REQUEST_SECONDS is answered as expired and never served, so a request left
#: while the router was down cannot assign a wake long after its chat stopped waiting.
HELD_TAKES_FOLDER = "held-takes"
HELD_TAKE_REQUEST_SECONDS = 120
HELD_TAKE_KEEP_SECONDS = 3600
HELD_TAKE_SCAN_SECONDS = 1.0
HELD_TAKE_BUSY_SECONDS = 5.0
HELD_TAKE_FILE_BYTES = 4096
HELD_TAKES_PER_SCAN = 16
HELD_TAKE_NONCE_RE = re.compile(r"[0-9a-f]{16,64}")
#: What a refused take says, as a code and nothing else.
TAKE_DISABLED = "held-take-disabled"  # the setting is off, which it is until the owner turns it on
TAKE_BAD_WAKE = "bad-wake-id"
TAKE_BAD_SESSION = "bad-session-id"
TAKE_NOT_HELD = "not-held"  # no such wake waits for someone to route it (any more)
TAKE_NOT_ELIGIBLE = "session-not-eligible"  # not a live chat of this seat the wake can go to
TAKE_ROUTED = "routed-elsewhere"  # an earlier rule than an assignment now says where it goes
TAKE_BUSY = "wake-busy"  # a worker is trying the wake this moment:  ask again
TAKE_EXPIRED = "request-expired"
TAKE_BAD_REQUEST = "bad-request"
TAKE_ERROR = "take-error"  # the router failed while it served the request:  list again and see
TAKE_PERSON_ASSIGNED = "assigned-by-a-person"  # a person named a chat for it, and that wins
TAKE_ALREADY_TAKEN = "already-taken"  # another chat took it and no try has held it since
TAKE_CODES = frozenset(
    {
        TAKE_DISABLED,
        TAKE_BAD_WAKE,
        TAKE_BAD_SESSION,
        TAKE_NOT_HELD,
        TAKE_NOT_ELIGIBLE,
        TAKE_ROUTED,
        TAKE_PERSON_ASSIGNED,
        TAKE_ALREADY_TAKEN,
        TAKE_BUSY,
        TAKE_EXPIRED,
        TAKE_BAD_REQUEST,
        TAKE_ERROR,
        REGISTRY_UNAVAILABLE,
    }
)
LINK_NOTES = {
    "required-session": "This wake is for the exact originating session.",
    "letter": "The router linked this wake to this chat because the sender addressed its letter.",
    "reply": "This wake was linked by reply.",
    "session-id": "This wake was linked by session id.",
    "linear-issue": "This wake was linked by Linear issue {issue}.",
    "linear-issue-tie": "This wake was linked by Linear issue {issue}, "
    "as the most recent of several chats on it.",
    "topic-match": "The router linked this wake to this chat because its title matches the topic.",
    "topic-tie": "The router linked this wake to this chat because its title matches the topic, "
    "as the most recent of several equal matches.",
    "topic-bound": "This topic's work chat is this chat, so the router linked this wake to it.",
    "assigned": "A person assigned this wake to this chat in its topic.",
    # AFC-1071:  the chat took the wake itself (`Router.take_held`), so no person is named.
    "taken": "This chat took this wake from its seat's held wakes.",
    "consultant-pick": "The router's decider chose this chat for this wake, " + UNSURE,
    # An unmatched wake is held, not delivered to a default inbox (AFC-988, the owner's ruling
    # of Dec 10, 2026), so `sole-live-chat` is no longer produced:  it stays because a pending
    # file written before that still carries it, and a loaded pick is checked against this
    # table.  `most-recent` is produced for a re-pick alone (AFC-977):  a wake that was routed,
    # tried and refused by a chat that can never take it goes to the most recent chat left.
    "sole-live-chat": "The router could not link this wake to any chat and this is the only "
    "live one, " + UNSURE,
    "most-recent": "The router could not link this wake to any chat and this is the most "
    "recent live one, " + UNSURE,
}

# What a `command_platform` argv may name.  Each value is the router's own or has been validated;
# nothing Zulip-authored (topic, sender, channel, link) has a field, so none can reach an argv.
COMMAND_FIELDS = ("session_id", "wake_id", "message_id", "link_note", "wake_text")
COMMAND_FIELD_RE = re.compile(r"\{([A-Za-z_]+)\}")
COMMAND_TIMEOUT = 900
COMMAND_TEXT = (
    "You were tagged in Zulip (wake id {wake_id}).  {note}Read the message in Zulip before you "
    "act:  zulip_get_message with message_id {message_id}.  Answer in that thread under your "
    "seat's rules."
)
# Turns (module docstring, Turns):  one idle turn of a chat carrying several of its wakes.
TURN_CONTRACT = "simple-tools-turn/1"
TURN_MAX_WAKES = 8  # head + at most 7 riders;  the knob can only lower it
TURN_MAX_PROMPT_CHARS = 3500  # turn_text() with a prefix of up to TURN_PREFIX_MAX
TURN_PREFIX_MAX = 40
TURN_ID_RE = re.compile(r"^t-[0-9a-f]{16}$")
MESSAGE_ID_MAX = 2**63 - 1
# The picks that are exact addresses:  the sender or the listener named the chat, or the origin
# named it by full session id with attested constraints (a required-session pick).  Nothing the
# router inferred (an issue, a topic, a tie, a decider, recency) rides.
CERTAIN_REASONS = frozenset({"letter", "reply", "session-id", "required-session"})
# A turn ran and its answer cannot say which riders it carried.
TURN_UNCONFIRMED = "turn-unconfirmed"
# An answer that names riders as carried by a turn that ran nothing.
TURN_CONFLICT = "turn-answer-conflict"
# A `deliver_turn` that answered something that is not a Turn.
TURN_BAD_ANSWER = "deliver-bad-turn"
# What an offer says of each rider:  the router's own values, nothing Zulip-authored.
TURN_MEMBER_FIELDS = ("wake_id", "message_id", "picked", "reason", "link_note")
TURN_TEXT = (
    "You were tagged in Zulip {count} times (turn {turn_id}).  The message text is not quoted "
    "here on purpose.  Read each message in Zulip before you act on it, one at a time:  "
    "zulip_get_message with its message_id, at the default length first, and with full: true "
    "to consume all of it when you need the rest.  Answer each in its own thread under your "
    "seat's rules."
)
TURN_LINE = "- wake id {wake_id}:  message_id {message_id}.  {note}"
# What a resumed chat is told about its turn's limit (AFC-1124):  one text for every platform,
# added where a route starts a child that it stops at the limit, and nowhere else.  A detached
# command needs its own session, because a route may signal the child's whole process group.
TURN_LIMIT_TEXT = (
    "\nWake router:\u00a0 this turn is stopped after {limit}, and work still in flight then is "
    "lost.\u00a0 Run anything longer detached in its own session (setsid on Linux) with output to "
    "a file, note where, and end the turn;\u00a0 nothing wakes you when it finishes."
)

# A review alert with no Zulip message (AFC-976, owner ruling Dec 10, 2026:  review alerts never
# post to Zulip;  they reach the exact chat that opened the pull request the way mention wakes
# do).  The review service sends `message_id` 0 with the alert's kind and head, and the router
# builds the prompt itself (`direct_text`) from those validated fields and the validated
# `require_pr`:  no Zulip text and no producer-written sentence reaches the chat.  Every last
# mile sends this text instead of its own Zulip pointer when `direct_text` answers one.
REVIEW_ALERT_KINDS = {
    "findings_added": "new review findings",
    "review_submitted": "a new review",
    "review_completed": "a completed review",
    "changes_requested": "changes requested",
    "ci_failed": "a CI failure",
    "check_failure": "a failing check",
    "merge_blocked": "a blocked merge",
    "merge_conflict": "a merge conflict",
    "pr_comment_added": "a new comment",
    "pr_comment_edited": "an edited comment",
}
#: What the chat is asked to do for each kind (a kind not listed gets REVIEW_ALERT_ACTION).
REVIEW_ALERT_ACTION = "Fix or answer each finding, then check again for new ones."
REVIEW_ALERT_ACTIONS = {
    "ci_failed": "Read the failing run's log, fix the cause, then check again.",
    "check_failure": "Read the failing check's log, fix the cause, then check again.",
    "merge_blocked": (
        "Find what blocks the merge (checks, reviews or open threads), clear it, then check again."
    ),
    "merge_conflict": "Update the branch from its base, resolve the conflict, then check again.",
    "pr_comment_added": "Read the comment and answer it or act on it.",
    "pr_comment_edited": "Read the edited comment and answer it or act on it.",
}
HEAD_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REVIEW_ALERT_TEXT = (
    "[review alert] Your pull request {pr} has {what}{head}{older} (wake id {wake_id}).  "
    "This alert is not in Zulip.  Read the pull request with your fleet relay tools "
    "before you act:  gr_wf_review_threads, gr_wf_pr_comments_page and gr_wf_checks for "
    "{repo} pull {number}.  {action}  "
    "{link}"
)
#: The wake fields a review alert with no Zulip message adds (AFC-976).  `_envelope` sends each
#: one only when it is set, and `stored_wake` keeps each one only when it is set, so an older
#: receiver or an older router after a rollback never meets a field it does not know.
ALERT_WAKE_FIELDS = ("alert_kind", "alert_head", "alert_older_head")

# The settings a router reads and what each one is if nothing sets it.  Their values come from
# Infisical through wake_settings;  fleet_knobs/registry.py holds the same defaults, and a test keeps
# the two equal.
ROUTER_DEFAULTS: dict[str, Any] = {
    # Off until someone arms it:  with this false the router picks and receipts, and delivers nothing.
    "delivery_enabled": False,
    "workers": 4,
    "max_deliveries": 16,
    "max_attempts": 5,
    "retry_backoff": [30, 120, 300, 900],
    "busy_retry_seconds": 30,
    "unreachable_retry_seconds": 300,
    "max_age_seconds": 86400,
    # AFC-977:  the longest a wake waits on one chat's `busy` answers (all but an outage),
    # counted across every such answer from that chat.  Six hours outlasts a long live turn and a
    # chat left open over a meal.  The occupied part of that wait does not count toward
    # `max_age_seconds`, so a wake that hits the ceiling still has its age left for the next chat.
    "busy_ceiling_seconds": 21600,
    # What a SIGTERM waits for running deliveries.  It covers the longest delivery a default config
    # can start, and the unit's TimeoutStopSec is longer than this.  A delivery still running at the
    # end of it is closed by the replay as interrupted, never run again.
    "shutdown_wait_seconds": 1000,
    # Most wakes one idle turn may carry for one chat;  1 is off, and only a platform with
    # deliver_turn uses more (module docstring, Turns).  `_turn_cap` treats anything that is
    # not an int as off, so an unreadable knob also means single wakes.
    "turn_max_wakes": 1,
    # AFC-1071:  how many unreachable answers in a row from the Mac route mark this seat's health
    # degraded (module docstring, A Mac that stops answering).  `healthy` is not changed by it.
    "mac_unreachable_degraded_after": 3,
    # AFC-1071:  whether a live chat of this seat may take one of the seat's held wakes (module
    # docstring, Held wakes can be read and taken).  Off until the owner turns it on, and on
    # only after a settings read that worked;  listing the held wakes never needs it.
    "held_take_enabled": False,
}


@dataclass(frozen=True)
class Target:
    """One chat a wake can go to."""

    session_id: str
    letter: str = ""
    host: str = ""
    title: str = ""
    thread_link: str = ""
    generation: int = 0  # the registry's generation of `letter`;  0 only when built outside a pick


@dataclass(frozen=True)
class Wake:
    """A wake's metadata.  It has no field for the message body, by design."""

    wake_id: str
    seat: str = ""
    message_id: int = 0
    channel: str = ""
    topic: str = ""
    zulip_link: str = ""
    sender: str = ""
    dm: bool = False
    letter: str = ""
    generation: int | None = None
    # The router fills these three just before `deliver`;  they are empty until then.
    picked: str = ""
    reason: str = ""
    link_note: str = ""
    # Tokens read from the excerpt and validated.  The excerpt itself is never kept.
    issue_ids: tuple[str, ...] = ()
    session_fragments: tuple[str, ...] = ()
    sender_fragment: str = ""
    # The letter of the sending chat, when the listener marked this wake as one chat of the seat
    # tagging another (AFC-949):  the body's `sender_letter`, exactly two capitals, else "".  It is
    # never read from the post's text, so only the listener's own-cross-chat wakes carry it.  The
    # fleet header carries no session fragment, so this is what keeps the sender from being picked
    # (`_is_sender`), and a wake that carries it is picked by its letter alone
    # (`OWN_SEAT_LETTER_NOT_LIVE`).  It stays in the router:  `_envelope` leaves it off the wire,
    # so an older receiver never sees a field it does not know.
    sender_letter: str = ""
    linked_by: str = ""  # "reply" when the listener says the letter came from a reply, else ""
    # An exact-origin wake (the review-alert path) names one chat by full session id, with the
    # letter and generation its creation attestation recorded as extra constraints.  It picks
    # that chat or holds;  it never falls through to issue, topic or recency.
    credential_scope: str = ""  # set by HTTP authentication, never parsed from payload
    required_session: str = ""
    require_letter: str = ""
    require_generation: int = 0
    require_pr: str = ""
    source_event: dict | None = None  # authenticated review producer only
    # A review alert with no Zulip message (AFC-976):  the alert's kind and head, validated
    # (`review_alert_fields`) and set only for the review service's credential scope.  They are
    # what `direct_text` builds the chat's prompt from;  empty on every other wake, and then
    # `_envelope` leaves them off the wire.
    alert_kind: str = ""
    alert_head: str = ""
    # True when the alert was seen at a head older than the pull request's current one.
    alert_older_head: bool = False


#: Same bound as the producer's persistence contract:  a larger findings
#: batch never carries membership to qualify.
FINDINGS_MEMBER_LIMIT = 100


def _findings_members_valid(members):
    # Exact batch membership shape:  1..LIMIT exact-key records, ids int>0
    # strictly increasing, an ISO timestamp string and one lowercase 40-hex
    # head per member.  Deep source-time checks live in qualification.
    if not isinstance(members, list) or not 1 <= len(members) <= FINDINGS_MEMBER_LIMIT:
        return False
    last = 0
    for member in members:
        if not isinstance(member, dict) or set(member) != {"id", "at", "head"}:
            return False
        if (
            type(member["id"]) is not int
            or member["id"] <= last
            or not isinstance(member["at"], str)
            or not isinstance(member["head"], str)
            or not re.fullmatch(r"[0-9a-f]{40}", member["head"])
        ):
            return False
        last = member["id"]
    return True


def source_event(value, wake):
    # Producer-authenticated metadata only; never a payload authority claim.
    # Invalid/missing evidence retains ordinary delivery, not native qualification.
    import hashlib
    import math

    base = {"repo", "number", "kind", "event_id", "epoch", "source_epoch"}
    if not isinstance(value, dict) or not (
        set(value) == base
        or set(value) == base | {"members"}
        or set(value) == base | {"observation"}
    ):
        return None
    repo, number, kind, event_id = (value.get(k) for k in ("repo", "number", "kind", "event_id"))
    if (
        not isinstance(repo, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
        or type(number) is not int
        or number < 1
    ):
        return None
    if kind in ("review_submitted", "review_completed"):
        if (
            ("members" in value or "observation" in value)
            or not isinstance(event_id, str)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", event_id)
        ):
            return None
    elif kind == "merge_blocked":
        o = value.get("observation")
        if not isinstance(o, dict) or set(o) not in (
            {"head", "base", "blockers"},
            {"head", "base", "blockers", "sources"},
        ):
            return None
        if "sources" in o:
            sources = o["sources"]
            if not isinstance(sources, dict) or set(sources) != {"checks", "reviews"}:
                return None
            if any(
                not isinstance(v, list) or (v and not _findings_members_valid(v))
                for v in sources.values()
            ):
                return None
        head, base_sha, blockers = o["head"], o["base"], o["blockers"]
        if (
            not isinstance(head, str)
            or not re.fullmatch(r"[0-9a-f]{40}", head)
            or not isinstance(blockers, list)
            or not blockers
            or any(
                not isinstance(x, str)
                or x not in ("checks_failed", "changes_requested", "conflicts", "merge_gate")
                for x in blockers
            )
            or len(set(blockers)) != len(blockers)
            or not isinstance(base_sha, str)
            or (
                not re.fullmatch(r"[0-9a-f]{40}", base_sha)
                if "conflicts" in blockers
                else base_sha != ""
            )
            or event_id
            != "mb"
            + head
            + ":"
            + (base_sha + ":" if "conflicts" in blockers else "")
            + "+".join(blockers)
            or "members" in value
        ):
            return None
    elif kind in ("findings_added", "ci_failed"):
        if "observation" in value:
            return None
        # A findings batch qualifies only on exact constituent membership;
        # the event id names the newest member.
        if (
            not isinstance(event_id, str)
            or not re.fullmatch(
                r"c[1-9][0-9]{0,19}"
                if kind == "findings_added"
                else r"ci[1-9][0-9]{0,19}(?:\+[1-9][0-9]{0,19}){0,99}",
                event_id,
            )
            or not _findings_members_valid(value.get("members"))
            or event_id
            != (
                "c%d" % value["members"][-1]["id"]
                if kind == "findings_added"
                else "ci" + "+".join(str(m["id"]) for m in value["members"])
            )
        ):
            return None
    else:
        return None
    if (
        type(value["epoch"]) is not int
        or value["epoch"] != 0
        or type(value["source_epoch"]) not in (int, float)
        or not math.isfinite(value["source_epoch"])
        or value["source_epoch"] <= 0
    ):
        return None
    semantic = "%s#%d:%s:%s:e%d" % (repo, number, kind, event_id, value["epoch"])
    if (
        wake.require_pr != repo + "#" + str(number)
        or wake.wake_id != "ra-" + hashlib.sha256(semantic.encode()).hexdigest()[:24]
    ):
        return None
    proof = dict(value)
    if "members" in proof:
        # Nested membership is copied independently:  later mutation of the
        # caller's row never rewrites the validated, persisted identity.
        proof["members"] = [dict(member) for member in proof["members"]]
    if "observation" in proof:
        proof["observation"] = {
            **proof["observation"],
            "blockers": list(proof["observation"]["blockers"]),
        }
    import copy

    if "observation" in proof:
        proof["observation"] = copy.deepcopy(proof["observation"])
    return proof


def review_alert_fields(data: object) -> dict[str, Any]:
    """The validated alert fields of a wake body or a wire wake (AFC-976):  `require_pr`,
    `alert_kind`, `alert_head` and `alert_older_head`, each only when it has its exact shape (a
    pull request, a kind in REVIEW_ALERT_KINDS, a lowercase 40-hex head, the boolean True).  {}
    unless the pull request and the kind are both valid.  A head that is not a head is dropped,
    never guessed.  It does not check who sent them:  the router calls it only for the review
    service's own credential scope, and a receiver calls `wire_alert_fields`."""
    if not isinstance(data, Mapping):
        return {}
    pr, kind, head = data.get("require_pr"), data.get("alert_kind"), data.get("alert_head")
    if not (isinstance(pr, str) and REQUIRE_PR_RE.fullmatch(pr)):
        return {}
    if not (isinstance(kind, str) and kind in REVIEW_ALERT_KINDS):
        return {}
    out: dict[str, Any] = {"require_pr": pr, "alert_kind": kind}
    if isinstance(head, str) and HEAD_SHA_RE.fullmatch(head):
        out["alert_head"] = head
    if data.get("alert_older_head") is True:
        out["alert_older_head"] = True
    return out


def wire_alert_fields(data: object) -> dict[str, Any]:
    """What a last mile keeps of a wire wake's review-alert fields (AFC-976), as Wake keywords:
    the credential scope and the validated alert fields, only when the wire wake says the review
    service's own scope sent it.  {} for every other wake, so no other sender's wake can carry
    an alert the receiver would turn into a prompt.  The one rule every receiver uses."""
    if not isinstance(data, Mapping) or data.get("credential_scope") != REVIEW_ALERT_SCOPE:
        return {}
    fields_ = review_alert_fields(data)
    if not fields_:
        return {}
    return {"credential_scope": REVIEW_ALERT_SCOPE, **fields_}


def stored_wake(wake: Wake) -> dict[str, Any]:
    """A wake as the queue keeps it:  `asdict`, without the review-alert fields that are not set
    (ALERT_WAKE_FIELDS), so an older router reading the queue after a rollback can still load
    every ordinary wake."""
    kept = asdict(wake)
    for name in ALERT_WAKE_FIELDS:
        if not kept.get(name):
            kept.pop(name, None)
    return kept


def direct_text(wake: Wake) -> str:
    """The prompt of a review alert that has no Zulip message, or "" for any other wake.

    It answers only for a wake the review service's own credential scope sent, whose
    `message_id` is 0, whose id is in that service's reserved `ra-` namespace and whose pull
    request and kind are valid:  then every part of the text is a fixed sentence or a validated
    token (the pull request, a kind's fixed words and action, a hex head, the wake id), and the
    link is built here from the pull request.  Each last mile sends this text in place of its
    Zulip pointer, so the chat reads the pull request itself."""
    if (
        wake.credential_scope != REVIEW_ALERT_SCOPE
        or type(wake.message_id) is not int
        or wake.message_id != 0
        or not isinstance(wake.wake_id, str)
        or not wake.wake_id.startswith("ra-")
        or not WAKE_ID_RE.fullmatch(wake.wake_id)
    ):
        return ""
    fields_ = review_alert_fields(
        {
            "require_pr": wake.require_pr,
            "alert_kind": wake.alert_kind,
            "alert_head": wake.alert_head,
            "alert_older_head": wake.alert_older_head,
        }
    )
    if not fields_:
        return ""
    repo, _, number = fields_["require_pr"].partition("#")
    head = fields_.get("alert_head", "")
    kind = fields_["alert_kind"]
    return REVIEW_ALERT_TEXT.format(
        pr=fields_["require_pr"],
        what=REVIEW_ALERT_KINDS[kind],
        head=" at head %s" % head if head else "",
        older=", an older head than the pull request's current one"
        if fields_.get("alert_older_head")
        else "",
        wake_id=wake.wake_id,
        repo=repo,
        number=number,
        action=REVIEW_ALERT_ACTIONS.get(kind, REVIEW_ALERT_ACTION),
        link="https://github.com/%s/pull/%s" % (repo, number),
    )


def workspace_root(configured: object) -> str:
    """The host's workspace root, as a normalized absolute path, or "" when there is none.

    The deployment names the root where this seat's chats live.  It is a root and not one
    directory, because a seat works in several projects at once:  a chat in another project
    under the root is the seat's own work, and a chat outside the root is not.

    The path is normalized, so a `..` cannot climb out of the root it was named under."""
    if not isinstance(configured, str):
        return ""
    text = configured.strip()
    if not text or text.startswith("-"):
        return ""
    if not os.path.isabs(text):
        return ""
    return os.path.normpath(text)


def _under(root: str, path: str) -> bool:
    """Whether the path is the root itself or lies inside it.

    The root's own separator is never doubled, so the filesystem root ("/") holds every
    path under it instead of holding none of them."""
    prefix = root if root.endswith(os.sep) else root + os.sep
    return path == root or path.startswith(prefix)


def workspace_allowed(recorded: object, configured: object) -> bool:
    """Whether the selected session's own workspace is inside the host's workspace root.

    The delivery runs in the session's own directory, so the session's own row is the
    binding and the configured root is the bound:  a chat under the root is the seat's own
    work, and a chat outside it is a wrong-chat delivery, so it is refused before anything
    runs.

    The two are compared as they are named and as they resolve, because a deployment names
    its root one way and a session records its directory another:  a root that is itself a
    symlink and a session row that holds the resolved path name one tree two ways, and a
    lane that is a symlink to another volume is inside the root it was named under.

    A host that has named no root has no bound, so nothing is allowed:  a delivery into an
    unknown directory is not one."""
    root = workspace_root(configured)
    if not root:
        return False
    if not isinstance(recorded, str):
        return False
    path = recorded.strip()
    if not path or path.startswith("-"):
        return False
    if not os.path.isabs(path):
        return False
    path = os.path.normpath(path)
    if _under(root, path):
        return True
    resolved_root = os.path.realpath(root)
    resolved_path = os.path.realpath(path)
    if resolved_root == resolved_path:
        return True
    return _under(resolved_root, resolved_path)


@dataclass(frozen=True)
class Delivery:
    """What a platform's `deliver` did.  See the module docstring for the outcomes."""

    outcome: str
    route: str = ""
    ack: str = "unknown"
    code: str = ""
    note: str = ""


def delivery_after_nonzero_exit(
    code: str,
    *,
    landed: bool,
    landed_note: str,
    route: str = "wake",
    read: bool = False,
) -> Delivery:
    """The delivery a platform records after its CLI child exited nonzero.

    A nonzero exit says the CLI could not finish; it does not say the wake did not land.  A
    platform that can show the wake was accepted into the chat (`landed`) passes True, and
    the delivery is then `sent` with an unknown ack:  the hand-over happened, and only the
    turn's own outcome is still unknown.  Without that evidence the exit stays a refusal,
    exactly as before.  `read` is the stronger proof (AFC-1071):  the chat's record also shows the
    model replying in the wake's own turn, so the ack is confirmed.  It means read, never answered.

    This is the one rule every platform shares, so a platform that grows the evidence calls
    this and never writes its own copy of the decision.  `landed_note` names the evidence in
    the receipt, so a receipt says which proof carried it and which code the child left
    behind.  A `refused` delivery is never retried and a `sent` delivery is never repeated,
    so this decision never changes what happens next:  only what the receipt says about a
    delivery that already happened.
    """
    if landed:
        ack = "confirmed" if read else "unknown"
        return Delivery("sent", route, ack=ack, note="%s:%s" % (landed_note, code))
    return Delivery("refused", route, code=code)


# ---- what a child said as it ended -------------------------------------------------------------
#
#: The longest stderr line of a platform's CLI that is read, in bytes.  A longer one is skipped:
#: a CLI's own ending lines are short.
CHILD_LINE_CAP = 8192
#: How long a finished child's stderr pipe gets to end.  A process the child left holding the pipe
#: is not waited for:  the drain thread keeps reading it until it lets go.
CHILD_OUTPUT_WAIT_SECONDS = 2.0

ChildSays = Callable[[bytes], tuple[str, bool]]


class ChildStderr:
    """A CLI's stderr through a pipe that a daemon thread drains to its end, reading it one line at
    a time as it comes (AFC-838;  shared since AFC-1071).  The platform's `says` maps one whole
    line to a fixed code, or "", and to a flag of its own.  The last line that names a code
    decides, since a CLI writes how it ended last, and the flag is up once any line raised it.
    Only the line being read is held, at most `cap` bytes of it, in memory:  nothing reaches disk
    or a log, nothing grows with output, and a line counts wherever it falls in the output."""

    __slots__ = (
        "_cap",
        "_code",
        "_done",
        "_flag",
        "_line",
        "_lock",
        "_long",
        "_read_fd",
        "_says",
        "write_fd",
    )

    def __init__(self, cap: int, says: ChildSays) -> None:
        self._cap = cap
        self._says = says
        self._code = ""
        self._flag = False
        self._line = bytearray()
        self._long = False
        self._done = threading.Event()
        self._lock = threading.Lock()
        self._read_fd, self.write_fd = os.pipe()
        try:
            threading.Thread(target=self._drain, name="wake-child-stderr", daemon=True).start()
        except BaseException:
            os.close(self._read_fd)
            os.close(self.write_fd)
            raise

    def _drain(self) -> None:
        try:
            while chunk := os.read(self._read_fd, 65536):
                with self._lock:
                    self._feed(chunk)
        except OSError:
            pass
        finally:
            try:
                os.close(self._read_fd)
            except OSError:
                pass
            self._done.set()

    def finish(self, wait: float) -> None:
        """Close this process's write end, then give the pipe up to `wait` seconds to end.  Only
        the first call waits."""
        if self.write_fd < 0:
            return
        try:
            os.close(self.write_fd)
        except OSError:
            pass
        self.write_fd = -1
        self._done.wait(wait)

    def _feed(self, chunk: bytes) -> None:
        """Read `chunk` on from where the last one stopped.  The caller holds the lock."""
        *ended, rest = chunk.split(b"\n")
        for piece in ended:
            self._add(piece)
            if not self._long:
                self._note(bytes(self._line))
            self._line.clear()
            self._long = False
        self._add(rest)

    def _add(self, piece: bytes) -> None:
        """Hold the next piece of the line being read, unless the line is past the cap."""
        if self._long:
            return
        if len(self._line) + len(piece) > self._cap:
            self._line.clear()
            self._long = True
            return
        self._line += piece

    def _note(self, raw: bytes) -> None:
        """Keep what one whole line names."""
        code, flag = self._says(raw)
        self._code = code or self._code
        self._flag = self._flag or flag

    def result(self) -> tuple[str, bool]:
        """The code of the last line that named one, or "", and whether any line raised the flag.
        A last line that has no newline yet counts too."""
        with self._lock:
            code, flag = self._code, self._flag
            if self._line and not self._long:
                last, raised = self._says(bytes(self._line))
                code, flag = last or code, flag or raised
        return code, flag


# ---- what a turn did after the hand-over (AFC-1071;  module docstring, What a turn did) --------
#
# What a platform's `classify(record, wake_id)` may call one record of a chat's own transcript.
# Anything else it answers, and anything it raises, reads as "" here:  not a record that matters.
TURN_PROMPT = "prompt"  # a prompt for this wake id:  the wake's own text, or a retry line for it
TURN_REPLY = "reply"  # the chat's reply, and it is not an API error
# The first reply to a wake's prompt was an API error, so the turn ended before anything ran.  A
# closed list:  a platform maps what its record says onto one of these and never passes the
# record's own word through, so a receipt and a ledger carry these codes and nothing else.
REPLY_AUTH_FAILED = "reply-auth-failed"  # the model's sign-in was refused
REPLY_RATE_LIMITED = "reply-rate-limited"  # the model's rate or usage limit answered
REPLY_API_ERROR = "reply-api-error"  # any other API error the platform does not name
REPLY_FAILURE_CODES = frozenset({REPLY_AUTH_FAILED, REPLY_RATE_LIMITED, REPLY_API_ERROR})
#: The note of a delivery that sent nothing, because the chat already holds this wake's prompt
#: and no API error ended its turn.
ALREADY_IN_CHAT = "prompt-already-in-chat"
#: The route of that delivery:  the answer was read from the chat's record and nothing was sent.
TRANSCRIPT_ROUTE = "transcript"
#: How often `await_reply` reads the record again while the first reply has not come.
REPLY_POLL_SECONDS = 0.5

Classify = Callable[[Mapping[str, Any], str], str]
#: AFC-1115:  a platform's reader of when a failed reply's limit resets (epoch seconds), from that
#: reply's own record, or None.  It reads numbers only, never the record's words.
ResetOf = Callable[[Mapping[str, Any]], "float | None"]
#: How a rate-limited try's note carries that reset time:  `resets-<epoch seconds>`, after the
#: platform's own code and a colon when it had one.  Notes are short tokens of [A-Za-z0-9:_-], so
#: the time crosses from the Mac the way every other note does (`limit_reset`).
RESET_NOTE = "resets-"
RESET_NOTE_RE = re.compile(r"(?:^|:)resets-([0-9]{9,11})$")


@dataclass(frozen=True)
class ReplyEvidence:
    """What a chat's own record says about one wake:  how many prompts for it the record holds,
    whether the newest of them has a first reply after it, and that reply's failure (one of
    REPLY_FAILURE_CODES) or "" when it is a reply that ran.  A failure is "" again once the main
    chat replied after it without an API error:  someone carried on in the chat, so the prompt's
    work may have run, and a try after that must send nothing (`reply_evidence`).  `resets_at` is
    when that failure's limit resets (epoch seconds), when the platform's `reset_of` read one."""

    prompts: int = 0
    replied: bool = False
    code: str = ""
    resets_at: float | None = None

    @property
    def failed(self) -> bool:
        """Whether the newest prompt's turn ended on an API error before anything ran."""
        return self.prompts > 0 and self.replied and self.code in REPLY_FAILURE_CODES


def reply_evidence(
    path: Path | None,
    wake_id: str,
    classify: Classify,
    *,
    offset: int = 0,
    reset_of: ResetOf | None = None,
) -> ReplyEvidence:
    """Read a chat's JSON Lines record from `offset` for this wake's prompts and the first reply
    after the newest one.  The platform's `classify` says what each record is;  this walk is the
    same for every platform.

    A first reply that failed stays a failure only while nothing ran after it.  A later reply of
    the main chat that is no API error (a person carried on in the chat, or the chat did) may have
    done the prompt's work, so it makes the answer a reply that ran:  a retry line after that could
    start the work a second time.  A later API error, or a sub-agent's reply (which the classifier
    names nothing), leaves the failure standing, and the next prompt for the wake starts again.

    A line is parsed only if it names the wake id, a prompt is still waiting for its reply, or a
    failure is still waiting for a later reply, so a long record costs a byte search and little
    else.  A record that cannot be read, or holds no prompt for the wake, is no evidence:  the
    empty answer.  `reset_of` reads the failing reply's reset time (AFC-1115), when the platform
    has a reader:  it goes with the failure, and goes away with it."""
    if path is None or not isinstance(wake_id, str) or not wake_id:
        return ReplyEvidence()
    needle = wake_id.encode("utf-8")
    prompts, waiting, replied, code = 0, False, False, ""
    resets: float | None = None
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, int(offset)))
            for raw in fh:
                if not waiting and not code and needle not in raw:
                    continue
                try:
                    record = json.loads(raw)
                except (ValueError, RecursionError):
                    continue  # a line still being written, or not JSON:  the next read has it
                if not isinstance(record, dict):
                    continue
                try:
                    kind = classify(record, wake_id)
                except Exception:  # noqa: BLE001 - a record nobody can read is not evidence
                    kind = ""
                if kind == TURN_PROMPT:
                    prompts, waiting, replied, code = prompts + 1, True, False, ""
                    resets = None
                elif waiting and (kind == TURN_REPLY or kind in REPLY_FAILURE_CODES):
                    waiting, replied = False, True
                    code = "" if kind == TURN_REPLY else kind
                    resets = _reset_read(reset_of, record) if code else None
                elif code and kind == TURN_REPLY:
                    code = ""  # the main chat replied after the failure:  something ran
                    resets = None
    except OSError:
        return ReplyEvidence()
    return ReplyEvidence(prompts, replied, code, resets)


def _reset_read(reset_of: ResetOf | None, record: Mapping[str, Any]) -> float | None:
    """A platform's reset reader's answer, kept only when it is a whole positive epoch second
    that fits RESET_NOTE_RE.  A reader that raises, or answers anything else, read nothing."""
    if reset_of is None:
        return None
    try:
        value = reset_of(record)
    except Exception:  # noqa: BLE001 - a record nobody can read gives no reset time
        return None
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    seconds = int(value)
    return float(seconds) if 10**8 < seconds < 10**11 else None


def limit_reset(note: str) -> float | None:
    """When a rate-limited try's limit resets, from its note (RESET_NOTE), or None."""
    match = RESET_NOTE_RE.search(note or "")
    return float(match.group(1)) if match else None


def await_reply(
    path: Path | None,
    wake_id: str,
    classify: Classify,
    seconds: float,
    *,
    offset: int = 0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    reset_of: ResetOf | None = None,
) -> ReplyEvidence:
    """`reply_evidence`, read again until the newest prompt has its first reply or `seconds`
    have passed.  With no prompt for the wake in the record there is nothing to wait for, so that
    answers at once:  a platform whose record this cannot read keeps what it had."""
    deadline = clock() + max(0.0, float(seconds))
    while True:
        evidence = reply_evidence(path, wake_id, classify, offset=offset, reset_of=reset_of)
        if evidence.prompts == 0 or evidence.replied or clock() >= deadline:
            return evidence
        sleep(REPLY_POLL_SECONDS)


def delivery_after_reply(delivery: Delivery, evidence: ReplyEvidence) -> Delivery:
    """The delivery a platform records once it has read the first reply to the wake's prompt.

    A prompt in the chat proves the hand-over, not the turn.  When the chat's own record shows
    that the first reply was an API error (`evidence.failed`), the turn ended before anything
    ran, so the delivery is `failed` with the reply's code and the router retries it like any
    other failed try.  The platform's own code for the try (a child's exit, say) moves to the
    note, so the receipt keeps both.  Without that proof the delivery stays exactly as the
    platform had it:  no reply yet, a reply that ran, and a record this cannot read all change
    nothing, so this never turns a delivery that may have run into a retry.

    This is the one rule every platform shares, as `delivery_after_nonzero_exit` is for a child's
    exit:  a platform supplies the classifier for its own record and never writes its own copy of
    the decision.  A reset time the evidence carries (AFC-1115) goes on the note as RESET_NOTE,
    after the platform's own code, which is dropped only when the two would not fit NOTE_CHARS."""
    if not evidence.failed:
        return delivery
    note = delivery.code or delivery.note
    if evidence.resets_at is not None:
        reset = f"{RESET_NOTE}{int(evidence.resets_at)}"
        joined = f"{note}:{reset}" if note else reset
        note = joined if len(joined) <= NOTE_CHARS else reset
    return Delivery("failed", delivery.route, code=evidence.code, note=note)


@dataclass(frozen=True)
class Turn:
    """What a platform's deliver_turn did.  `delivery` is the head's, exactly as deliver returns
    one.  `carried` lists the rider wake ids the far side put in the turn's prompt, in order;
    None means no echo, so only the head was carried.  `confirmed` lists the riders the chat
    itself recorded, a subset of `carried`.  `unreadable` means a turn was offered and the answer
    cannot say what it carried."""

    delivery: Delivery
    carried: tuple[str, ...] | None = None
    confirmed: tuple[str, ...] = ()
    unreadable: bool = False


class Excluded(set):
    """What a platform's `exclude` may answer in place of a plain set (AFC-1115):  the same session
    ids, with `why` naming the reason for some of them as one of HELD_REASONS.  A plain set is
    still a whole answer, and an id with no reason is simply left out of the pick, as before.  Only
    the pick reads `why`, to hold a wake whose every chat is excluded for a named reason instead
    of ending it as no live chat (`Router.pick`)."""

    def __init__(self, ids: Iterable[str] = (), why: Mapping[str, str] | None = None) -> None:
        super().__init__(ids)
        self.why = {
            sid: code for sid, code in (why or {}).items() if sid in self and code in HELD_REASONS
        }


def excluded_why(excluded: object, session_id: str) -> str:
    """The reason a platform gave for excluding this chat (one of HELD_REASONS), or ""."""
    why = getattr(excluded, "why", None)
    code = why.get(session_id, "") if isinstance(why, Mapping) else ""
    return code if code in HELD_REASONS else ""


@dataclass(frozen=True)
class Platform:
    """What one platform supplies to the shared router."""

    seat: str
    platform: str
    mention: str
    target_re: Pattern[str]
    deliver: Callable[[Target, Wake, str], Delivery]
    # The session ids among the candidates that must never be picked (a sub-agent, a headless run).
    exclude: Callable[[list[Target], str], set[str]] | None = None
    stop_words: frozenset[str] = frozenset()
    # The opt-in to turns (module docstring, Turns), last so a positional Platform still builds:
    # deliver_turn(target, head, riders, turn_id, host) -> Turn.  None, the default, is today's path.
    deliver_turn: Callable[[Target, Wake, tuple[Wake, ...], str, str], Turn] | None = None
    # The host this router runs on, read when the router asks for it:  once per wake, so the
    # exclusion and the delivery of one wake name the same host (module docstring, One Host).
    resolve_host: Callable[[], str] | None = None
    # The registry hosts of cloud chats this platform's `deliver` has a way to (`has_route`).
    # Empty, the default, is a platform with no cloud route:  its last mile refuses them.
    cloud_hosts: frozenset[str] = frozenset()
    # park(target, wake, host):  hand a held chat a wake behind the one it already holds, and
    # never run it (AFC-1136).  None, the default, parks only the head, as `deliver` does.
    park: Callable[[Target, Wake, str], Delivery] | None = None


def route_answer(delivery: Delivery) -> str | None:
    """The answer the Mac route gave one delivery, or None when the delivery did not go by it.

    It is read from the Delivery a platform's `deliver` returned, so no platform reports it and
    every platform's ssh delivery counts:  one whose `route` is `ssh` or `ssh:<...>` went by the
    route.  `ssh:<...>` is the far side's answer to a delivery, so that is `answered`.  Before the
    real command started, the preflight's failures are `unreachable` (the host did not answer),
    `refused` (it answered and would not let the key pass) and `failed` (ssh could not run);  once
    it started, an answer that cannot be read is `no-answer`.  A refusal made before any ssh ran is
    no answer at all, since the route was never asked."""
    route = delivery.route or ""
    if route.startswith("ssh:"):
        return ROUTE_ANSWERED
    if route != "ssh":
        return None
    code = delivery.code or ""
    if code in ROUTE_NOT_ASKED:
        return None
    if code in ROUTE_UNREACHABLE_CODES:
        return ROUTE_UNREACHABLE
    if code.startswith("ssh-preflight-exit-"):
        return ROUTE_REFUSED
    if code == "remote-needs-update":
        # The old-Mac refusal (claude_wake.OLD_MAC_REFUSAL):  the far side
        # answered and nothing executed, so this is a failure, not a
        # may-have-run no-answer.
        return ROUTE_FAILED
    if code.startswith(("ssh-timeout", "ssh-error-", "remote-")):
        return ROUTE_NO_ANSWER
    return ROUTE_FAILED


def _iso_utc(stamp: object) -> str:
    """A time as ISO 8601 in UTC, to the second, or "" for one that is no time at all."""
    try:
        return datetime.fromtimestamp(stamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")  # type: ignore[arg-type]
    except (OverflowError, OSError, TypeError, ValueError):
        return ""


#: The seam for an optional decider, off by default.  It receives the candidates and the wake's
#: metadata and returns {"session_id": id} or None.  A missing decider, a None, an exception or an
#: id that is not a candidate all fall through to recency.
Consult = Callable[[list[Target], Wake], Mapping[str, Any] | None]


@dataclass(frozen=True)
class Pick:
    target: Target | None = None
    picked: str = (
        ""  # letter|reply|session-id|linear-issue|topic-match|topic-bound|assigned|consultant|""
    )
    reason: str = ""
    letter_live: bool = False
    retry: bool = False
    candidates: tuple[str, ...] = ()
    link_note: str = ""
    # The seat tag on the addressed letter's open row when it is another seat's, else "".
    letter_other_seat: str = ""
    # What the registry said, as a transport-safe token:  the variable that is missing.
    note: str = ""


def clean(value: object, limit: int = NAME_CHARS) -> str:
    """Zulip-authored text as it may be kept:  one line, bounded, and withheld if secret-shaped."""
    text = " ".join(str(value or "").split())[:limit]
    return secretscan.WITHHELD if secretscan.scan(text) else text


#: The bounds an untrusted JSON value is held to:  how deep it may nest and how many nodes it
#: may carry.  A byte cap alone does not bound the work the parser and the walker do.
MAX_JSON_DEPTH = 16
MAX_JSON_NODES = 1000


def bounded_json(
    value: object, max_depth: int = MAX_JSON_DEPTH, max_nodes: int = MAX_JSON_NODES
) -> bool:
    """Whether a parsed JSON value is within the depth and the node bounds.

    The walk is iterative, so a deeply nested value cannot exhaust the interpreter's stack, and
    a cycle is refused rather than followed.  A value that is not JSON at all (a set, an object
    from a caller's own code) is refused too, so the helper is safe for a parsed value and for
    one handed to it directly."""
    pending: list[tuple[object, int, bool]] = [(value, 1, False)]
    active: set[int] = set()
    nodes = 0
    while pending:
        item, depth, leaving = pending.pop()
        if leaving:
            active.remove(id(item))
            continue
        nodes += 1
        if nodes > max_nodes or depth > max_depth:
            return False
        if isinstance(item, dict):
            identity = id(item)
            if identity in active or any(not isinstance(key, str) for key in item):
                return False
            if nodes + len(item) > max_nodes or (item and depth >= max_depth):
                return False
            active.add(identity)
            pending.append((item, depth, True))
            pending.extend((child, depth + 1, False) for child in item.values())
        elif isinstance(item, list):
            identity = id(item)
            if identity in active:
                return False
            if nodes + len(item) > max_nodes or (item and depth >= max_depth):
                return False
            active.add(identity)
            pending.append((item, depth, True))
            pending.extend((child, depth + 1, False) for child in item)
        elif (
            item is None
            or type(item) in (str, bool, int)
            or (type(item) is float and math.isfinite(item))
        ):
            continue
        else:
            return False
    return True


def letter_of(payload: Mapping[str, Any], mention: str) -> str:
    """The pair addressed by a wake, if any.  See `letter_address_of` for full parsing rules."""
    return letter_address_of(payload, mention)[0]


def explicit_letter_of(payload: Mapping[str, Any]) -> tuple[str, int | None]:
    """The pair and generation the body's own `letter` field names ("AA", or "AA.4"), or ("", None).
    A separate positive `generation` field wins over one written beside the pair.  The listener
    writes this field for a reply (the chat the post answers) and for one chat's tag of a sibling
    (AFC-972:  the pair it validated), and every router reads it before any text."""
    explicit = str(payload.get("letter") or "").strip()
    found = re.fullmatch(r"([A-Z]{1,2})(?:\.([1-9][0-9]*))?", explicit)
    if not found:
        return "", None
    generation = int(found.group(2)) if found.group(2) else None
    separate = payload.get("generation")
    if type(separate) is int and separate > 0:
        generation = separate
    return found.group(1), generation


def letter_address_of(
    payload: Mapping[str, Any], mention: str, *, zulip_names: bool = True
) -> tuple[str, int | None]:
    """The pair the sender addressed and the generation it named, or ("", None).

    A pair is exactly two capitals:  a main chat's doubled pair (AA) or a child thread's pair (DE).
    An explicit field wins, and it may name a generation beside the pair ("AA.4"), which is kept as
    its own field rather than folded into the pair:  a pair may be held by two live chats, and the
    generation says which one is meant.  A pair on its own stays a plain address.  Otherwise the
    excerpt is read with its quotes left out, and the first of these forms that names a pair
    gives it, in this order and the same way for every platform:

    1. a real mention anywhere (@**Name** AA, with or without Zulip's |id, the pair on its line
       or the next, the name said again or not:  @**Name** Name AA);
    2. the recipient list of the post's leading header, the fleet's own way to address a chat
       (`[GROK: BB.2.M → CLAUDE AA, CODEX BB]`;  see `header_letters`);
    3. the plain at-form anywhere (@Name AA or @Name Name AA, the name after the @ in any ASCII
       case), unless it is the tail of a word, an address or a path (`jay@Name AA`);
    4. the plain form at the start of a line (Name AA), or of the body after the leading header
       and the mentions that follow it (`opening_lines`);
    5. the plain form later in a line with a comma or a colon after the pair (", Name AA,
       please"), only when the text names no other chat by that mention name
       (`sole_plain_letter`).

    In 2 to 4, and where the name is said again, it is the platform's mention name or its seat
    tag, except that 3 and 4 leave out a seat tag of two capitals (ZC, MC), which is itself
    pair-shaped ("ZC PR is merged" names no chat);  the mention in 1 and the name in 5 are the
    mention name alone.  A real mention, in 1 and as a mention item in 2's list, may also be
    the bot's Zulip full name where it differs from the mention name (`ZULIP_NAMES`:  GROK's bot
    is "Grok  (Build)", so `@**Grok  (Build)** AA` names AA), and only that exact name:
    "Grok  (Web/iOS)" is another seat's bot.  The plain forms never take it, and `zulip_names=False`
    reads as a router older than AFC-972 did, with the mention name alone.  3 to 5 do not read
    code
    (`uncoded`).  Within a form the first pair wins.  The seat's own tag is not a pair, though
    a post often opens with it under the mention ("ZC, can you").  A silent mention (@_**Name**)
    in the body addresses nobody by itself;  the name said again after one that opens the body is the plain form of 4
    ("@_**Name** Name AA").  A generation that is malformed, or a zero, is not a generation:  it
    is ignored, and the address stays the plain pair."""
    explicit = explicit_letter_of(payload)
    if explicit[0]:
        return explicit
    excerpt = str(payload.get("excerpt") or "")
    text = unquoted(trusted_text(excerpt))
    seat = str(payload.get("seat") or "")
    known_names = [re.escape(name) for name in dict.fromkeys((mention, seat)) if name]
    if not known_names:
        return "", None
    names = "(?:" + "|".join(known_names) + ")"
    zulip_name = ZULIP_NAMES.get(mention, "") if zulip_names else ""
    # The names a real mention may carry:  form 1 reads the mention name or the Zulip name, and a
    # mention item in form 2's list reads those or the seat tag.  One alternation, so the order of
    # the text still decides which pair comes first.
    loud = "(?:" + "|".join(re.escape(n) for n in dict.fromkeys((mention, zulip_name)) if n) + ")"
    mentioned = (
        "(?:" + "|".join(known_names + ([re.escape(zulip_name)] if zulip_name else [])) + ")"
    )
    again = r"(?:%s[ \t]+)?" % names
    plain_known = [
        re.escape(name)
        for name in dict.fromkeys((mention, "" if re.fullmatch(r"[A-Z]{2}", seat) else seat))
        if name
    ]
    plain = "(?:" + "|".join(plain_known) + ")" if plain_known else ""
    prose = uncoded(text)
    address = ADDRESS_PAIR + r"(?:\.([1-9][0-9]*))?\b"

    def first(matches: Iterable[tuple[str, str]]) -> tuple[str, int | None]:
        for pair, gen in matches:
            if pair != seat:
                return pair, int(gen) if gen else None
        return "", None

    mention_re = r"@\*\*%s(?:\|\d+)?\*\*\s*%s%s" % (loud, again, address)
    got = first(re.findall(mention_re, text))
    if got[0]:
        return got
    got = first(header_addresses(excerpt, names, mentioned))
    if got[0]:
        return got
    at_form = NOT_A_TAIL + r"@(?ai:%s)[ \t]+%s%s" % (plain, again, address) if plain else ""
    if at_form:
        got = first(re.findall(at_form, prose))
        if got[0]:
            return got
    line_start = r"(?m)^[ \t]*" + r"%s[ \t]+" % plain + address if plain else ""
    if line_start:
        got = first(re.findall(line_start, uncoded(opening_lines(excerpt, text))))
        if got[0]:
            return got
    legacy = sole_plain_letter(prose, mention, seat)
    if legacy:
        return legacy, None
    return first(sole_plain_addresses(prose, mention, seat))


def header_letters(excerpt: str, names: str) -> list[str]:
    """The letters a leading post header's recipient list gives one of these names, in the list's
    order.  The list is the text after the header's arrow (`→`, or `->` as some write it), split
    on commas.  An item counts when it is exactly the name and the letter:  `Name AA` or `@Name
    AA`, the name in any ASCII case, because a header writes the seat tag (`CLAUDE AA`) and a
    person the name (`Claude AA`);  or the name as a mention, `@**Name** AA`, which the fleet's
    posting tools make silent in a bot's post (`@_**Name** AA`), so in this list alone a silent
    mention is the address.  The letter may carry its session token (`CODEX BB.1.M`).  An item
    that is the name alone names the seat and no chat.  `split_excerpt` finds the header, so the
    listener's frame, a marked block and a cut header are read here as everywhere else."""
    sender, addressing = split_excerpt(excerpt)
    if not sender:
        return []
    listed = addressing.partition("\n")[0] or sender.partition("->")[2]
    name = "(?ai:%s)" % names
    item = re.compile(
        r"[ \t\u200a]*(?:@_?\*\*%s(?:\|\d+)?\*\*|@?%s)[ \t]+([A-Z]{2})(?:\.[0-9]+\.[A-Z])?[ \t\u200a]*"
        % (name, name)
    )
    return [found.group(1) for found in map(item.fullmatch, listed.split(",")) if found]


def header_addresses(excerpt: str, names: str, mentioned: str = "") -> list[tuple[str, str]]:
    """The pairs a leading post header's recipient list gives one of these names, and the
    generations it names, in the list's order.  `mentioned`, when given, is the names a mention
    item may carry instead (`letter_address_of` adds the bot's Zulip full name there);  the plain
    items keep `names`.

    The list is the text after the header's arrow (`→`, or `->` as some write it), split on
    commas.  An item counts when it is exactly the name and the pair:  `Name AA` or `@Name
    AA`, the name in any ASCII case, because a header writes the seat tag (`CLAUDE AA`) and a
    person the name (`Claude AA`);  or the name as a mention, `@**Name** AA`, which the fleet's
    posting tools make silent in a bot's post (`@_**Name** AA`), so in this list alone a silent
    mention is the address.  A pair may carry its generation (`CLAUDE AA.4`), which says which
    chat of that pair is meant, and it may carry its session token as well (`CODEX BB.1.M`),
    which names the host the chat runs on and leaves the generation to say which chat is meant.
    An item that is the name alone names the seat and no chat.
    `split_excerpt` finds the header, so the listener's frame, a marked block and a cut header
    are read here as everywhere else."""
    sender, addressing = split_excerpt(excerpt)
    if not sender:
        return []
    listed = addressing.partition("\n")[0] or sender.partition("->")[2]
    name = "(?ai:%s)" % names
    mention = "(?ai:%s)" % (mentioned or names)
    item = re.compile(
        r"[ \t\u200a]*(?:@_?\*\*%s(?:\|\d+)?\*\*|@?%s)[ \t]+([A-Z]{2})(?:\.([1-9][0-9]*))?(?:\.[A-Z])?[ \t\u200a]*"
        % (mention, name)
    )
    return [
        (found.group(1), found.group(2) or "")
        for found in map(item.fullmatch, listed.split(","))
        if found
    ]


def uncoded(text: str) -> str:
    """The text with its code left blank:  fenced blocks (to their closing fence, or to the end
    when there is none) and inline `spans`.  Code shows how a chat is written, as a post about the
    router does, and addresses nobody.  Every line keeps its place."""
    kept: list[str] = []
    fence: tuple[str, int] | None = None
    for line in text.split("\n"):
        if fence is not None:
            mark, length = fence
            if re.fullmatch(r"[ \t]*%s{%d,}[ \t]*" % (re.escape(mark), length), line):
                fence = None
            kept.append("")
            continue
        opening = CODE_FENCE_RE.fullmatch(line)
        if opening is not None:
            fence = (opening.group(1)[0], len(opening.group(1)))
            kept.append("")
            continue
        kept.append(blank_code_spans(line))
    return "\n".join(kept)


def blank_code_spans(line: str) -> str:
    """The line with its inline code spans replaced by a space each, paired as Markdown pairs
    them:  a run of backticks opens a span that the next run of the same length closes, and a run
    with no such partner is plain text.  One pass over the runs, so a long run of backticks (the
    listener keeps 2,000 characters, a direct post up to 64 KB) costs no more than its length."""
    runs = [(found.start(), found.end()) for found in BACKTICK_RUN_RE.finditer(line)]
    if len(runs) < 2:
        return line
    by_length: dict[int, list[int]] = {}
    for index, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, []).append(index)
    pieces: list[str] = []
    kept_from = 0
    index = 0
    while index < len(runs):
        start, end = runs[index]
        same = by_length[end - start]
        at = bisect_right(same, index)
        if at == len(same):
            index += 1
            continue
        closing = same[at]
        pieces.append(line[kept_from:start] + " ")
        kept_from = runs[closing][1]
        index = closing + 1
    pieces.append(line[kept_from:])
    return "".join(pieces)


def opening_lines(excerpt: str, text: str) -> str:
    """`text` (the excerpt, unquoted) with what a post opens with taken off:  its leading header,
    when `split_excerpt` finds one, and the mentions that follow.  A fleet post puts its body on
    the header's line, so this is what makes the body's first words the start of a line, as they
    are in a post with no header."""
    if split_excerpt(excerpt)[0]:
        text = text.partition("]")[2]  # the header opens the text and holds no `]` of its own
    return LEADING_MENTIONS_RE.sub("", text, count=1)


def sole_plain_letter(text: str, mention: str, seat: str) -> str:
    """The last resort, and the router's own choice (AFC-694), made under the owner's liberal-wake
    ruling (Nov 10, 2026) and not his wording:  a plain "Name AA" later in a line addresses that
    chat when it is written as an address, with a comma or a colon after the letter ("thanks,
    Claude CC, that works"), and the text names no other chat by that mention name (a seat tag
    or a silent mention elsewhere is not counted).  Anything else is a
    reference and names nobody, so the pick falls back:  a name with no comma or colon after it
    ("ask Claude AA about it") and two different letters ("so, Claude CC, see what Claude DD
    said").  A possessive ("Claude CC's result") is a reference that does not count as a second
    chat.  Only the mention name is read, because a seat tag of two capitals looks like a letter
    in a list of seats ("cc ZC MM, AG").  It can be removed alone:  delete its line in
    `letter_of`."""
    if not mention:
        return ""
    plain = NOT_A_TAIL + PLAIN_PAIR % re.escape(mention)
    named = set(re.findall(plain + r"(?!['’]s\b)", text)) - {seat}
    addressed = set(re.findall(plain + r"(?=[,:])", text))
    return named.pop() if len(named) == 1 and named <= addressed else ""


def sole_plain_addresses(text: str, mention: str, seat: str) -> list[tuple[str, str]]:
    """The existing comma/colon address form, extended to an optional generation suffix."""
    if not mention:
        return []
    pattern = NOT_A_TAIL + re.escape(mention) + r"[ \t]+([A-Z]{2})\.([1-9][0-9]*)"
    named = set(re.findall(pattern + r"(?!['’]s\b)", text))
    addressed = set(re.findall(pattern + r"(?=[,:])", text))
    named = {item for item in named if item[0] != seat}
    return list(named) if len(named) == 1 and named <= addressed else []


def link_note_ok(text: object) -> bool:
    """Whether this is a sentence the router could have written."""
    for note in LINK_NOTES.values():
        pattern = re.escape(note).replace(re.escape("{issue}"), ISSUE_ID)
        if isinstance(text, str) and re.fullmatch(pattern, text):
            return True
    return False


def _is_post_header(inner: str) -> bool:
    """Whether a leading bracket is a fleet post header and not ordinary text.  It starts with a
    seat tag, then has the sender's fragment (`[SEAT·4984a346]`, with or without more after it), a
    session token (`[SEAT: AA.4.S`), a repo mark of either folder glyph, or an arrow."""
    found = HEADER_RE.fullmatch(inner.strip())
    if found is None:
        return False
    rest = found.group(2).lstrip()
    return (
        found.group(1) is not None
        or rest.startswith(("\U0001f4c1", "\U0001f4c2", "→"))
        or HEADER_SESSION_RE.match(rest) is not None
    )


def _marker(line: str) -> tuple[str, str, str] | None:
    """(BEGIN or END, the marker's kind, its nonce) for an untrusted-text marker line, else None."""
    found = MARKER_LINE_RE.match(line)
    if found is None:
        return None
    nonce = re.search(r"\bnonce=(\S*)", line)
    return found.group(1), found.group(2), nonce.group(1) if nonce else ""


def trusted_text(excerpt: str) -> str:
    """The excerpt without its listener frame and without any other marked block, whole.  A block
    that is opened and never closed runs to the end, so it cannot leak either."""
    lines = excerpt.split("\n")
    first, last = _marker(lines[0]), _marker(lines[-1])
    if (
        len(lines) >= 2
        and first is not None
        and last is not None
        and (first[0], last[0]) == ("BEGIN", "END")
        and first[1:] == last[1:]
    ):
        lines = lines[1:-1]
    kept: list[str] = []
    opened: tuple[str, str] | None = None
    for line in lines:
        mark = _marker(line)
        if opened is not None:
            if mark is not None and mark[0] == "END" and mark[1:] == opened:
                opened = None
            continue
        if mark is not None:
            if mark[0] == "BEGIN":
                opened = mark[1:]
            continue  # a stray END line is dropped too
        kept.append(line)
    return "\n".join(kept)


def unquoted(text: str) -> str:
    """The text without Zulip quotes:  ```` ```quote ```` and `~~~quote` blocks (to their closing
    fence, or to the end when there is none) and lines starting with `>`."""
    kept: list[str] = []
    fence: tuple[str, int] | None = None
    for line in text.split("\n"):
        if fence is not None:
            mark, length = fence
            if re.fullmatch(r"[ \t]*%s{%d,}[ \t]*" % (re.escape(mark), length), line):
                fence = None
            continue
        opening = QUOTE_FENCE_RE.fullmatch(line)
        if opening is not None:
            fence = (opening.group(1)[0], len(opening.group(1)))
            continue
        if not line.lstrip().startswith(">"):
            kept.append(line)
    return "\n".join(kept)


def split_excerpt(excerpt: str) -> tuple[str, str]:
    """(the sender's part of a leading post header, the text that may address a chat).  Only
    trusted text is read (`trusted_text`).  Text after the header's arrow names an addressee, so it
    stays with the body;  the rest of the header is the sender's."""
    body = trusted_text(excerpt).lstrip()
    header = re.match(r"(?:(?:\U0001F440|:eyes:)\s*)?\[([^\]\n]*)\]", body)
    if header is None or not _is_post_header(header.group(1)):
        return "", body
    sender, _, addressee = header.group(1).partition("→")
    return sender, addressee + "\n" + body[header.end() :]


def fragments_in(text: str) -> tuple[str, ...]:
    """The tokens in this text shaped like part of a session id, bounded."""
    found: dict[str, None] = {}
    for token in FRAGMENT_RE.findall(text):
        hex_chars = len(token.replace("-", ""))
        if hex_chars < FRAGMENT_MIN_HEX or len(token) > FRAGMENT_MAX_CHARS:
            continue
        if ("-" not in token and hex_chars > FRAGMENT_MAX_PLAIN) or secretscan.scan(token):
            continue
        found[token] = None
        if len(found) == MAX_FRAGMENTS:
            break
    return tuple(found)


def _sender_seat(sender_part: str) -> str:
    """The seat tag a sender header opens with, or "".  Names the header's seat -- never the woken
    seat -- because only the sender's own quoted tags are stripped from the addressing, and a
    woken-seat filter would erase another chat's legitimate tag."""
    found = re.match(r"^[\U0001F440\s]*\[?\s*([A-Z][A-Z0-9_-]*)", sender_part or "")
    return found.group(1) if found else ""


#: A chat's pair as the `sender_letter` body field carries it:  exactly two capitals.
SENDER_LETTER_RE = re.compile(r"[A-Z]{2}")

#: Each routed seat's mention name, as its platform module hands it to this router
#: (`Platform.mention`, the module's `MENTION`):  the name `letter_address_of` reads a wake's
#: address with.  The listener reads an own-seat tag's address through the same function with the
#: same name (router.own_cross_chat_sender, AFC-949), so the letter it checks is the letter this
#: router picks by.  A seat not listed has no name here, and its own posts never wake a sibling.
#: test_router holds this table equal to every module of the platform table (wake_service.BUILDERS).
MENTION_NAMES: dict[str, str] = {
    "AG": "Antigravity",
    "CLAUDE": "Claude",
    "CODEX": "Codex",
    "CURSOR": "Cursor",
    "GROK": "Grok",
    "MC": "Muse Code",
    "MM": "MiniMax",
    "OPENCODE": "OpenCode",
    "ZC": "ZCode",
}

#: A mention name whose bot has a different Zulip full name, and that full name, exactly as the
#: realm has it (read Wed, Dec 9, 2026:  GROK's bot is "Grok", two spaces, "(Build)", user 1212597).
#: A real mention of the full name (`@**Grok  (Build)** CD`) is what a person or a seat writes to
#: tag a Grok chat, so `letter_address_of` reads it as the address too, in its real-mention forms
#: only (AFC-972).  Exact name only:  "Grok  (Web/iOS)" is GROK-WEB's bot, another seat.  Every
#: other routed bot's full name is its mention name.  test_router holds this table equal to each
#: platform module's `ZULIP_NAME` (its `MENTION` when it has none).
ZULIP_NAMES: dict[str, str] = {
    "Grok": "Grok  (Build)",
}


def header_sender_letter(sender_part: str, seat: str) -> str:
    """The sending chat's pair when the sender part of a leading header (`split_excerpt`) is the
    seat's own and names a pair (`CLAUDE:   XY.1.S  📁 ST` for CLAUDE gives XY), else "".  The
    router never calls it:  the listener does (router.own_cross_chat_sender), on the excerpt the wake
    will carry, to decide whether one chat of the seat tagged another and which chat sent it.  It
    reads exactly two capitals and nothing else, because that is all the `sender_letter` body field
    may carry."""
    found = re.match(
        r"^[\U0001F440\s]*\[?\s*([A-Z][A-Z0-9_-]*)\s*:\s*([A-Z]{2})(?![A-Za-z0-9])",
        sender_part or "",
    )
    if found is None or not seat or found.group(1) != seat:
        return ""
    return found.group(2)


def payload_sender_letter(payload: Mapping[str, Any]) -> str:
    """The body's `sender_letter` when it is exactly two capitals, else "".  The HTTP handler
    refuses any other non-empty value first (400), so this only guards other callers."""
    value = payload.get("sender_letter")
    return value if type(value) is str and SENDER_LETTER_RE.fullmatch(value) else ""


def _drop_own_seat_quotes(addressing: str, seat: str) -> str:
    """`addressing` without bracket spans of the sender's own seat.  A quoted span of the sender's
    own seat is the sender writing about itself, and its interior fragment would pick the sender's
    own chat, which is never the target.  The span -- only the span -- goes, so another address on
    the same line survives;  it is matched anywhere in the line, so a mid-line self-quote is caught
    too;  and spans of other seats stay, because those are addresses.  Same-seat cross-session
    addressing goes by letter, and a wake with no sender header keeps the residual noted in the
    picking docs, bounded by the delivery loop guard."""
    if not seat:
        return addressing
    return re.sub(r"\[" + re.escape(seat) + r"[^\]\n]{0,512}\]", "", addressing)


def wake_from_payload(payload: Mapping[str, Any], mention: str) -> Wake:
    message_id = payload.get("message_id")
    excerpt = str(payload.get("excerpt") or "")
    seat = str(payload.get("seat") or "")
    sender_part, addressing = split_excerpt(excerpt)
    addressing = _drop_own_seat_quotes(addressing, _sender_seat(sender_part))
    sender_letter = payload_sender_letter(payload)
    if sender_letter:
        # One chat's tag of a sibling (AFC-949) goes only to the pair the listener validated (AFC-972):
        # a listener and a router of different versions may read a post's text differently, and the
        # router must not pick a sibling the listener never checked.  A listener with AFC-972 writes
        # that pair as the body's `letter`.  One older than AFC-972 writes none:  it validated the pair
        # the mention name alone reads, so that pair is taken only when this router's own read agrees
        # with it, as it always does for a seat whose bot's Zulip name is its mention name.  When the
        # two reads differ the post is ambiguous between versions, the wake has no letter, and
        # `Router.pick` refuses it.
        letter, generation = explicit_letter_of(payload)
        if not letter:
            legacy = letter_address_of(payload, mention, zulip_names=False)
            if legacy == letter_address_of(payload, mention):
                letter, generation = legacy
    else:
        letter, generation = letter_address_of(payload, mention)
    return Wake(
        wake_id=str(payload.get("wake_id") or ""),
        seat=seat,
        message_id=message_id if type(message_id) is int else 0,
        channel=clean(payload.get("channel")),
        topic=clean(payload.get("topic")),
        zulip_link=clean(payload.get("zulip_link"), 500),
        sender=clean(payload.get("sender_full_name")),
        dm=payload.get("dm") is True,
        letter=letter,
        generation=generation,
        issue_ids=tuple(dict.fromkeys(ISSUE_RE.findall(trusted_text(excerpt))))[:MAX_WAKE_ISSUES],
        session_fragments=fragments_in(unquoted(addressing)),
        sender_fragment=next(iter(fragments_in(sender_part)), ""),
        sender_letter=sender_letter,
        linked_by="reply" if payload.get("linked_by") == "reply" else "",
        required_session=str(payload.get("require_session") or ""),
        require_letter=str(payload.get("require_letter") or ""),
        require_generation=(
            payload.get("require_generation")
            if type(payload.get("require_generation")) is int
            else 0
        ),
        require_pr=str(payload.get("require_pr") or ""),
    )


def private_dir(folder: Path) -> None:
    """Make this private state folder, refusing a symlink that would send its files elsewhere.  An
    OSError, like any other failure to write here, so every caller already handles it."""
    if folder.is_symlink():
        raise OSError(errno.ELOOP, "refusing a symlinked state folder", str(folder))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)


def atomic_write(path: Path, obj: Any) -> None:
    """One private file, fsynced, then renamed into place and its folder fsynced:  it survives a
    crash whole or not at all."""
    private_dir(path.parent)
    tmp = path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), threading.get_ident()))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(path.parent)


def _fsync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---- held wakes, read and taken (AFC-1071) ------------------------------------------------------
#
# These are functions of a seat's queue folder and its take folder and nothing else, so the
# command a chat runs (`simple-chat wake-router held` and `take`, in wake_service) and the router
# read a held wake the same way, and the command needs no key:  what lets a chat read the folders
# is that it runs as the account the router runs as.


def is_held(entry: object) -> bool:
    """Whether a pending record is waiting for help (AFC-988).  Older routers kept the
    hold code after picking a chat behind a busy head.  Only a sign-in hold belongs
    on an already picked wake."""
    return (
        isinstance(entry, Mapping)
        and entry.get("receipt") is None
        and entry.get("waiting_code") == HELD_FOR_REVIEW
        and (not entry.get("pick") or entry.get("held_reason") == HELD_SIGN_IN)
        and isinstance(entry.get("wake"), Mapping)
    )


def held_claim(entry: Mapping[str, Any]) -> tuple[str, str]:
    """Who holds a held wake so that a take by another chat may not replace them:  a refusal
    code of TAKE_CODES and the chat named, or ("", "") when nobody does.

    A chat a person named for the wake (AFC-988) holds it, live or not:  a person's assignment
    wins, and a take never replaces it (TAKE_PERSON_ASSIGNED).  A chat that took the wake itself
    (`taken_by` naming the chat it is assigned to) holds it until a try holds it again:  a take
    sets `holds` to 0 and a try that finds no way to its chat adds one (`_hold_for_review`), so a
    take whose chat went away is free to be taken again (TAKE_ALREADY_TAKEN until then).  An old
    `taken_by` beside a later person's assignment is the person's.  It reads the saved record and
    nothing else, so the listing, which reads files, and the take, which reads the router's
    memory, give the same answer."""
    assigned = entry.get("assigned_session")
    if not isinstance(assigned, str) or not assigned:
        return "", ""
    if entry.get("taken_by") != assigned:
        return TAKE_PERSON_ASSIGNED, assigned
    holds = entry.get("holds")
    if type(holds) is int and holds > 0:
        return "", ""
    return TAKE_ALREADY_TAKEN, assigned


def _claimed(entries: list[dict[str, Any]], session_id: str) -> str:
    """The refusal a take by `session_id` meets among these held wakes, or "":  a person's
    assignment to another chat before another chat's take.  A wake this same chat holds already
    refuses nothing:  asking again only brings its next try forward."""
    codes = {code for code, chat in map(held_claim, entries) if code and chat != session_id}
    for code in (TAKE_PERSON_ASSIGNED, TAKE_ALREADY_TAKEN):
        if code in codes:
            return code
    return ""


def has_route(
    chat_host: object, router_host: str, cloud_hosts: frozenset[str] = frozenset()
) -> bool:
    """Whether a last mile has a way to a chat on `chat_host` from a router on `router_host`.

    A platform's `deliver` has a way to a chat on the router's own host, to one on the Mac
    (a registry row's `mac`) over ssh, and to a cloud chat only where the platform has a
    cloud route (`Platform.cloud_hosts`).  It refuses a chat on any other host (an AWS one,
    one whose row names none) `unknown-host` before anything runs.  Cursor's serves cloud chats
    alone, and its `exclude` passes over the others, so no pick reaches this question with one.
    The picker and held-wake takes check this before committing to a chat.  The delivery
    itself still answers for explicitly addressed wakes."""
    return (
        isinstance(chat_host, str)
        and bool(chat_host)
        and (chat_host in (router_host, "mac") or chat_host in cloud_hosts)
    )


def _listed(value: object, limit: int = NAME_CHARS) -> str:
    """One Zulip-authored name as a listing shows it:  one line, bounded."""
    return " ".join(str(value).split())[:limit] if isinstance(value, str) else ""


def held_pointer(entry: Mapping[str, Any], now: float) -> dict[str, Any]:
    """What a listing says of one held wake:  where its message is and how long it has waited.

    Pointers only.  A pending record never holds the message's body (`Wake` has no field for
    one), and this names its fields one by one so a field added to the record later is not listed
    by default.  The channel, topic, sender and link are Zulip-authored names:  data, never
    instructions.  `assigned` says a chat holds the wake (`held_claim`):  a person named one for
    it, or a chat took it and no try has held it since, so a take by any other chat is refused.
    A chat that took it and has gone away no longer holds it, and then it reads false.  A listing
    widens it to the topic (`_held_pointers`), as a take does.  The chat is not named here."""
    wake = entry["wake"]
    accepted = entry.get("accepted_at")
    message_id = wake.get("message_id")
    holds = entry.get("holds")
    return {
        "wake_id": _listed(wake.get("wake_id")),
        "age_seconds": (max(0, int(now - accepted)) if type(accepted) in (int, float) else None),
        "channel": _listed(wake.get("channel")),
        "topic": _listed(wake.get("topic")),
        "dm": wake.get("dm") is True,
        "sender": _listed(wake.get("sender")),
        "message_id": message_id if type(message_id) is int and message_id > 0 else 0,
        "link": _listed(wake.get("zulip_link"), 2 * NAME_CHARS),
        "holds": holds if type(holds) is int and holds > 0 else 0,
        "assigned": bool(held_claim(entry)[0]),
        # AFC-1115:  why chats were there and none could take it (HELD_REASONS), when one did.
        **({"reason": entry["held_reason"]} if entry.get("held_reason") in HELD_REASONS else {}),
        # The registry host whose sign-in is needed (a location such as "mac", never an address).
        **(
            {"host": _listed(entry.get("sign_in_host"))}
            if entry.get("held_reason") == HELD_SIGN_IN and entry.get("sign_in_host")
            else {}
        ),
    }


def _oldest_first(pointers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(pointers, key=lambda p: (-(p["age_seconds"] or 0), p["wake_id"]))


def _held_pointers(entries: list[Mapping[str, Any]], now: float) -> list[dict[str, Any]]:
    """A seat's held wakes as pointers, oldest first, with `assigned` read for the topic as a take
    reads it:  a take assigns every held wake of its topic (`Router.take_held`), so a wake whose
    topic has a held wake some chat holds (`held_claim`) is one no other chat may take either,
    and it reads `assigned` too.  A wake with no topic stands alone."""

    def key(entry: Mapping[str, Any]) -> str:
        return _topic_key(str(entry["wake"].get("topic") or ""))

    claimed = {key(e) for e in entries if held_claim(e)[0]} - {""}
    pointers = []
    for entry in entries:
        pointer = held_pointer(entry, now)
        if key(entry) in claimed:
            pointer["assigned"] = True
        pointers.append(pointer)
    return _oldest_first(pointers)


def read_held(state: Path, now: float) -> list[dict[str, Any]]:
    """A seat's held wakes, oldest first, read from its pending files as they are on disk.  A
    file that is not a whole record, or whose id is not its name, is left out:  the router sets
    such a file aside too."""
    folder = state / "pending"
    held: list[Mapping[str, Any]] = []
    try:
        names = sorted(name for name in os.listdir(folder) if name.endswith(".json"))
    except OSError:
        return []
    for name in names:
        wake_id = name[: -len(".json")]
        entry = _read_json(folder / name)
        if not WAKE_ID_RE.fullmatch(wake_id) or not is_held(entry):
            continue
        if entry["wake"].get("wake_id") != wake_id:
            continue
        held.append(entry)
    return _held_pointers(held, now)


def take_folders(takes: Path) -> tuple[Path, Path]:
    """(where take requests are left, where their answers are written) in a seat's take folder."""
    return takes / "requests", takes / "answers"


def request_take(state: Path, takes: Path, wake_id: str, session_id: str, now: float) -> str:
    """Leave one take request for a seat and answer its nonce, which the answer repeats.

    `state` is the seat's queue folder, which is only looked at, and `takes` its take folder,
    which is the only place written.  One private file, written whole and then linked into place,
    so the router never reads half of one and a second request for the same wake cannot replace
    the first:  that raises FileExistsError, unless the first is older than
    HELD_TAKE_REQUEST_SECONDS and so can only be answered as expired.  The take folder is private
    to the account the router runs as, so the request needs no key.  Raises ValueError for an id
    no wake has, and OSError when no router has run here or the folder cannot be written."""
    if not isinstance(wake_id, str) or not WAKE_ID_RE.fullmatch(wake_id):
        raise ValueError(TAKE_BAD_WAKE)
    if not isinstance(session_id, str) or not 0 < len(session_id) <= NAME_CHARS:
        raise ValueError(TAKE_BAD_SESSION)
    if not (state / "pending").is_dir():
        # No router has run for this seat on this host, so nobody would answer:  nothing is made.
        raise FileNotFoundError(errno.ENOENT, "no router state for this seat on this host")
    requests, _answers = take_folders(takes)
    for folder in (takes.parent, takes, requests):  # each level private, not only the last
        private_dir(folder)
    final = requests / (wake_id + ".json")
    nonce = secrets.token_hex(16)
    record = {"wake_id": wake_id, "session_id": session_id, "requested_at": now, "nonce": nonce}
    tmp = requests / ("%s.%d.%s.tmp" % (wake_id, os.getpid(), nonce))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, final)
        except FileExistsError:
            waiting = read_take_file(final)
            asked = waiting.get("requested_at") if waiting else None
            fresh = type(asked) in (int, float) and now - asked <= HELD_TAKE_REQUEST_SECONDS
            if fresh:
                raise
            os.replace(tmp, final)  # the one waiting is stale or unreadable:  this one stands
            return nonce
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return nonce


def read_take_file(path: Path) -> dict[str, Any] | None:
    """One take request or answer as a dict, or None.  Only a small regular file of this
    account's own is read, and a symlink is never followed:  the folder is private, and this is
    the second lock on the same door."""
    import stat  # as `review_alert_key` does:  only these two readers need it

    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            return None
        if info.st_size > HELD_TAKE_FILE_BYTES:
            return None
        data = os.read(fd, HELD_TAKE_FILE_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        record = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return record if isinstance(record, dict) else None


def withdraw_take(takes: Path, wake_id: str, nonce: str) -> bool:
    """Take back a request the router has not served, and answer whether it was still there.
    Only the request with this nonce:  another chat's request for the same wake stays."""
    requests, _answers = take_folders(takes)
    path = requests / (wake_id + ".json")
    waiting = read_take_file(path)
    if not waiting or waiting.get("nonce") != nonce:
        return False
    try:
        os.unlink(path)
    except OSError:
        return False
    return True


def read_take_answer(takes: Path, wake_id: str, nonce: str) -> dict[str, Any] | None:
    """The router's answer to the request with this nonce, or None while there is none.  The
    answer is `taken` and, when it was refused, a `code` of TAKE_CODES."""
    _requests, answers = take_folders(takes)
    answer = read_take_file(answers / (wake_id + ".json"))
    if not answer or answer.get("nonce") != nonce or type(answer.get("taken")) is not bool:
        return None
    code = answer.get("code", "")
    return {
        "taken": answer["taken"],
        "wake_id": wake_id,
        **({"code": code} if code in TAKE_CODES else {}),
        **({"also": answer["also"]} if type(answer.get("also")) is int else {}),
    }


def load_config(
    path: Path, defaults: Mapping[str, Any], *, required: bool = False
) -> dict[str, Any]:
    """The defaults overlaid with a JSON file.  It widens as freely as it narrows, so nothing that
    runs a router reads its settings this way:  wake_settings lets a local file only narrow.
    Shared service-file extensions such as delivery_seats and seat_host_facts are intentionally
    not accepted here. Use wake_settings.read_local/read_once or WakeSettings for that file;
    adding its map here without a seat and governed narrowing would not apply it safely."""
    return {**defaults, **read_local_config(path, defaults, required=required)}


def read_local_config(
    path: Path,
    defaults: Mapping[str, Any],
    *,
    required: bool = False,
    seat_lists: Sequence[str] = (),
    seat_fact_maps: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Only what a JSON file sets.  A file named explicitly must exist.  A file that is there must
    parse, name only known keys and match each default's type:  an unreadable or mistyped config is
    a refusal that names the path, never a quiet run on defaults.  A key in `seat_lists` is known
    too, and its value must be a list of seat tags.  `seat_fact_maps` names maps of seat tags
    to explicitly allowed host facts, each a nonblank string.  Neither nested knobs nor
    arbitrary objects are accepted through that exception."""
    config: dict[str, Any] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if required:
            raise SystemExit("wake-router: the config file %s is not there" % path) from None
        return config
    except OSError as exc:
        raise SystemExit(
            "wake-router: the config file %s is unreadable (%s)" % (path, type(exc).__name__)
        ) from None
    try:
        loaded = json.loads(text)
    except ValueError:
        raise SystemExit("wake-router: the config file %s is not valid JSON" % path) from None
    if not isinstance(loaded, dict):
        raise SystemExit("wake-router: the config file %s is not a JSON object" % path)
    for key, value in loaded.items():
        if key in (seat_fact_maps or {}):
            allowed = seat_fact_maps[key]
            if not isinstance(value, dict) or not all(
                isinstance(seat, str)
                and SEAT_RE.fullmatch(seat)
                and isinstance(facts, dict)
                and all(
                    name in allowed and isinstance(fact, str) and bool(fact.strip())
                    for name, fact in facts.items()
                )
                for seat, facts in value.items()
            ):
                raise SystemExit("wake-router: %s: %s has the wrong type" % (path, key))
            config[key] = value
            continue
        if key in seat_lists:
            if not isinstance(value, list) or not all(
                isinstance(seat, str) and SEAT_RE.fullmatch(seat) for seat in value
            ):
                raise SystemExit("wake-router: %s: %s has the wrong type" % (path, key))
            config[key] = value
            continue
        if key not in defaults:
            raise SystemExit("wake-router: %s: unknown setting %s" % (path, key))
        if not _same_shape(value, defaults[key]):
            raise SystemExit("wake-router: %s: %s has the wrong type" % (path, key))
        config[key] = value
    return config


def _same_shape(value: object, default: object) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return type(value) is int and value > 0
    if isinstance(default, list):
        return (
            isinstance(value, list) and bool(value) and all(type(v) is int and v > 0 for v in value)
        )
    return isinstance(value, str)


# The shortest routine key the router accepts, as the old key file check enforced.
KEY_MIN_LENGTH = 16
# Where the router gets its routine key:  a callable answering (key, why), with the key empty and
# `why` a short reason token when there is none.  The router asks on every request and never
# keeps the answer.  The service passes the settings' secret knob (wake_settings.routine_key);
# a test passes a fixed key.
KeySource = Callable[[], tuple[str, str]]


def command_platform(
    seat: str,
    platform: str,
    mention: str,
    target_re: Pattern[str],
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    timeout: int = COMMAND_TIMEOUT,
    exclude: Callable[[list[Target], str], set[str]] | None = None,
    stop_words: frozenset[str] = frozenset(),
    runner: Callable[..., Any] = subprocess.run,
) -> Platform:
    """A `Platform` whose delivery is one command, run without a shell.  `argv` may name the
    `COMMAND_FIELDS` as {session_id} and so on, anywhere but its first item;  any other name in
    braces is a ValueError here, at startup.  A value that could read as an option is `refused`
    before anything runs.  Exit 0 is `sent` with `ack` unknown, because it proves only that the
    command ran.  A non-zero exit or a timeout is `refused`, because the turn may have started;  an
    OSError at start is `failed`.  The child gets `env`, or else only HOME and PATH:  the router's
    own environment holds its keys."""
    template = [argv] if isinstance(argv, str) else list(argv)
    named = {name for part in template for name in COMMAND_FIELD_RE.findall(part)}
    if len(template) < 2 or COMMAND_FIELD_RE.search(template[0]) or named - set(COMMAND_FIELDS):
        raise ValueError("command_platform: a program, its arguments and only known fields")
    child_env = (
        dict(env)
        if env is not None
        else {name: os.environ[name] for name in ("HOME", "PATH") if name in os.environ}
    )

    def deliver(target: Target, wake: Wake, host: str = "") -> Delivery:
        note = wake.link_note if link_note_ok(wake.link_note) else ""
        values = {
            "session_id": target.session_id,
            "wake_id": wake.wake_id,
            "message_id": str(wake.message_id),
            "link_note": note,
            "wake_text": direct_text(wake)
            or COMMAND_TEXT.format(
                wake_id=wake.wake_id, note=note + "  " if note else "", message_id=wake.message_id
            ),
        }
        # `target_re` is the platform's own and may allow it, so this does not rely on that.
        if any(values[name].startswith("-") for name in named):
            return Delivery("refused", "command", code="command-option-shaped-value")
        # One pass per item, so a value is never read again as a field.
        command = [COMMAND_FIELD_RE.sub(lambda m: values[m.group(1)], part) for part in template]
        try:
            proc = runner(
                command,
                cwd=cwd,
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return Delivery("refused", "command", code="command-timeout")
        except OSError as exc:  # it never started:  the one failure that is safe to try again
            return Delivery("failed", "command", code="command-%s" % type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - it may have started, so it is final
            return Delivery("refused", "command", code="command-error-%s" % type(exc).__name__)
        if proc.returncode == 0:
            return Delivery("sent", "command")
        return Delivery("refused", "command", code="command-exit-%d" % proc.returncode)

    return Platform(seat, platform, mention, target_re, deliver, exclude, stop_words)


# ---- turns:  the pure helpers the router, the Mac dispatcher and an opted-in module share ------


def message_id_ok(value: object) -> bool:
    """Whether this is a Zulip message id a turn may list:  a positive int, never a bool."""
    return type(value) is int and 1 <= value <= MESSAGE_ID_MAX


def certain(pick: Pick) -> bool:
    """Whether a pick is an exact address (CERTAIN_REASONS) with the router's own note for it.
    Every pick the router is not sure of, and every one it inferred, is not."""
    return (
        pick.target is not None
        and pick.reason in CERTAIN_REASONS
        and pick.picked == pick.reason
        and pick.link_note == LINK_NOTES[pick.reason]
        and UNSURE not in pick.link_note
    )


def turn_key(target: Target) -> tuple[str, str, int, str]:
    """The exact chat a turn is for.  Title and thread link are left out on purpose:  they
    describe the chat and do not name another one."""
    return target.session_id, target.letter, target.generation, target.host


def turn_text(prefix: str, head: Wake, riders: Sequence[Wake], turn_id: str) -> str:
    """The one prompt of a turn:  the platform's fixed prefix, the fixed core text, and one line
    per wake, head first.  Only router values reach it:  ids, int message ids and the router's
    own link notes.  Topic, sender, channel and link never do.  The prefix is cut to
    TURN_PREFIX_MAX, the length the router's prompt cap allows for."""
    prefix = prefix[:TURN_PREFIX_MAX]
    members = (head, *riders)
    lines = [
        TURN_LINE.format(
            wake_id=wake.wake_id,
            message_id=wake.message_id,
            note=wake.link_note if link_note_ok(wake.link_note) else "",
        ).rstrip()
        for wake in members
    ]
    return prefix + TURN_TEXT.format(count=len(members), turn_id=turn_id) + "\n" + "\n".join(lines)


def with_turn_limit(prompt: str, seconds: int) -> str:
    """`prompt` followed by the limit of the turn it starts, given as the seconds the route really
    runs that child:  whole minutes, rounded down, and seconds under one minute."""
    count, unit = (seconds // 60, "minute") if seconds >= 60 else (seconds, "second")
    limit = "%d %s%s" % (count, unit, "" if count == 1 else "s")
    return prompt + TURN_LIMIT_TEXT.format(limit=limit)


def turn_member(wake: Wake) -> dict[str, Any]:
    return {name: getattr(wake, name) for name in TURN_MEMBER_FIELDS}


def turn_offer(turn_id: str, riders: Sequence[Wake]) -> dict[str, Any]:
    """The riders a turn offers, as they go on the wire."""
    return {
        "contract": TURN_CONTRACT,
        "id": turn_id,
        "riders": [turn_member(wake) for wake in riders],
    }


def turn_riders_from(turn: object, head_id: object) -> tuple[Wake, ...]:
    """The riders an offer names, as far as they are valid:  the longest valid prefix, or () when
    the offer itself is not one.  The one validator, used by the router as a self-check, by the
    Mac dispatcher and by every module that takes turns."""
    if not isinstance(turn, dict) or turn.get("contract") != TURN_CONTRACT:
        return ()
    turn_id, records = turn.get("id"), turn.get("riders")
    if not isinstance(turn_id, str) or not TURN_ID_RE.fullmatch(turn_id):
        return ()
    if not isinstance(records, list) or not 1 <= len(records) <= TURN_MAX_WAKES - 1:
        return ()
    if not isinstance(head_id, str) or not WAKE_ID_RE.fullmatch(head_id):
        return ()
    kept: list[Wake] = []
    seen = {head_id}
    for record in records:
        if not isinstance(record, dict) or set(record) != set(TURN_MEMBER_FIELDS):
            break
        wake_id, reason = record["wake_id"], record["reason"]
        if (
            not isinstance(wake_id, str)
            or not WAKE_ID_RE.fullmatch(wake_id)
            or wake_id in seen
            or not message_id_ok(record["message_id"])
            or not isinstance(reason, str)
            or reason not in CERTAIN_REASONS
            or record["picked"] != reason
            or record["link_note"] != LINK_NOTES[reason]
        ):
            break
        seen.add(wake_id)
        kept.append(
            Wake(
                wake_id=wake_id,
                message_id=record["message_id"],
                picked=reason,
                reason=reason,
                link_note=record["link_note"],
            )
        )
    return tuple(kept)


def turn_echo(turn_id: str, carried: Iterable[str], confirmed: Iterable[str]) -> dict[str, Any]:
    """What the far side says a turn carried and what the chat recorded."""
    return {
        "contract": TURN_CONTRACT,
        "id": turn_id,
        "carried": list(carried),
        "confirmed": list(confirmed),
    }


def turn_echo_read(
    echo: object, turn_id: str, offered: Sequence[str]
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """(carried, confirmed) from an echo of this turn, or None when it cannot be read:  carried
    must be a prefix of what was offered, in order, and confirmed some of carried."""
    if not isinstance(echo, dict) or echo.get("contract") != TURN_CONTRACT:
        return None
    unreadable = echo.get("unreadable", False)
    if echo.get("id") != turn_id or (type(unreadable) is bool and unreadable):
        return None
    carried, confirmed = echo.get("carried"), echo.get("confirmed")
    if not isinstance(carried, list) or not all(isinstance(i, str) for i in carried):
        return None
    if carried != list(offered[: len(carried)]):
        return None
    if not isinstance(confirmed, list) or not all(isinstance(i, str) for i in confirmed):
        return None
    if len(set(confirmed)) != len(confirmed) or not set(confirmed) <= set(carried):
        return None
    return tuple(carried), tuple(confirmed)


def turn_result(delivery: Delivery, echo: object, turn_id: str, riders: Sequence[Wake]) -> Turn:
    """A platform's Turn from the head's delivery and the echo its answer carried, if any."""
    if echo is None:
        return Turn(delivery)
    read = turn_echo_read(echo, turn_id, [wake.wake_id for wake in riders])
    if read is None:
        return Turn(delivery, unreadable=True)
    return Turn(delivery, read[0], read[1])


def _carry_ok(carried: object, confirmed: object, offered: Sequence[str]) -> bool:
    """Whether a Turn's own carry list fits what was offered (turn_echo_read, for a Turn a module
    built itself):  a tuple of str that is a prefix of the offer, and confirmed some of it."""
    return (
        isinstance(carried, tuple)
        and all(isinstance(i, str) for i in carried)
        and list(carried) == list(offered[: len(carried)])
        and isinstance(confirmed, tuple)
        and all(isinstance(i, str) for i in confirmed)
        and len(set(confirmed)) == len(confirmed)
        and set(confirmed) <= set(carried)
    )


def _turn_record(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    """The `turn` object a member's receipt adds, or None for a wake outside a turn."""
    turn, ride = entry.get("turn"), entry.get("ride")
    if isinstance(turn, dict):
        return {
            "id": turn["id"],
            "role": "head",
            "members": [entry["wake"]["wake_id"], *turn["riders"]],
            "message_ids": list(turn["message_ids"]),
            "carried": turn.get("carried"),
        }
    if isinstance(ride, dict):
        return {"id": ride["turn"], "role": "rider", "head": ride["head"], "index": ride["index"]}
    return None


REVIEW_ALERT_SCOPE = "review-alerts"
REVIEW_ALERT_CREDENTIAL = "wake-router-review-alerts"


def review_alert_key(env: Mapping[str, str]) -> tuple[str, str]:
    """Own optional credential, never a routine/registry key or ambient bearer.

    A missing selector/credential leaves this capability disabled without
    changing the existing routine lane. The protected file is read fresh so
    rotation does not require keeping a second secret cache.
    """
    import stat

    explicit = env.get("WAKE_ROUTER_REVIEW_ALERTS_CREDENTIAL_FILE", "")
    directory = env.get("CREDENTIALS_DIRECTORY", "")
    if not explicit and not directory:
        return "", "not-configured"
    path = Path(explicit) if explicit else Path(directory) / REVIEW_ALERT_CREDENTIAL
    if not path.is_absolute():
        return "", "credential-path"
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid not in (0, os.geteuid())
            or info.st_mode & 0o077
        ):
            return "", "credential-custody"
        raw = os.read(fd, 4097)
        if len(raw) > 4096:
            return "", "credential-size"
        value = raw.decode("ascii").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", value):
            return "", "credential-shape"
        return value, ""
    except (OSError, UnicodeError):
        return "", "credential-unavailable"
    finally:
        if fd is not None:
            os.close(fd)


class Router:
    """The pick, the durable queue, the workers and the receipts for one seat.  The service runs
    one per seat (`Seats`), and none shares a folder, a queue, a worker or a key with another."""

    def __init__(
        self,
        platform: Platform,
        env: Mapping[str, str],
        config: Mapping[str, Any],
        state: Path,
        key: KeySource,
        consult: Consult | None = None,
        clock: Callable[[], float] = time.time,
        never_ran: Iterable[str] = (),
        review_key: KeySource | None = None,
        route_runner: Callable[..., Any] | None = None,
        target_ineligible: Iterable[str] = (),
        occupied: Iterable[str] = (),
        parked: Iterable[str] = (),
        takes: Path | None = None,
    ) -> None:
        self.platform = platform
        # The refusals known to come before anything ran:  this module's, and the platform's own
        # (its module's NEVER_RAN), so the pinned set here does not grow with each platform.
        self.never_ran = NEVER_RAN | frozenset(never_ran)
        # The never-ran refusals that say the picked chat can never take a wake (AFC-977):  the
        # shared ones and the platform's own (its module's TARGET_INELIGIBLE, which wake_service
        # checks).  An unaddressed wake refused with one is picked again at once.
        # A code that only skips a chat never moves the wake it refused, whoever declares it
        # (SKIPPED_TARGET_SECONDS).
        self.target_ineligible = (REJECTED_TARGET_CODES | frozenset(target_ineligible)).difference(
            SKIPPED_TARGET_SECONDS
        )
        # The `busy` codes that say the chat holds a turn or a prompt right now (AFC-977):  the
        # shared ones and the platform's own (its module's OCCUPIED and PARKED, which wake_service
        # checks).  Occupied codes and outages pause a wake's age;  a parked wake is never moved.
        self.occupied = OCCUPIED_CODES | frozenset(occupied)
        self.parked = PARKED_CODES | frozenset(parked)
        # A held wake waits for a person, so its age is paused like an outage's:  nothing but a
        # person routing it, or the router stopping, ends that wait (AFC-988).
        # A wait for a rate limit to reset (AFC-1115) pauses the age too:  it is bounded on its
        # own, by RATE_LIMIT_MAX_WAIT_SECONDS (`_wait_for_limit`).
        self.pause_codes = self.occupied | OUTAGE_CODES | {HELD_FOR_REVIEW, REPLY_RATE_LIMITED}
        # Bindings proven ineligible, skipped by later unaddressed picks until they expire:
        # (host, session_id, letter, generation) -> (code, expires at).  Guarded by `_cond`.
        self._ineligible: dict[tuple[str, str, str, int], tuple[str, float]] = {}
        # Chats later inferred picks skip, and until when (AFC-1071, SKIPPED_TARGET_SECONDS).
        self._skipped: dict[tuple[str, str, str, int], float] = {}
        self._skipped_loaded = False
        # The topics this router has routed, and the chat each one is bound to (AFC-988:  one
        # work chat per topic, and a follow-up in that topic follows the same chat).  Guarded by
        # `_cond`, and read from this router's own state on first use.
        self._topics: dict[str, dict[str, Any]] = {}
        self._topics_loaded = False
        self.env = env
        self.config = config
        self.state = state
        self._key = key
        self._review_key = review_key or (lambda: review_alert_key(self.env))
        self._review_key_status = ""
        self.consult = consult
        self.clock = clock
        self._entries: dict[str, dict[str, Any]] = {}
        self._active: set[str] = set()
        self._cond = threading.Condition()
        self._stopping = False
        self._threads: list[threading.Thread] = []
        self._retiring: set[threading.Thread] = set()
        # The latest read of the platform's history:  (open chats left out only because their row
        # names another seat, when it was read).  None until one has been read in this process.
        self.other_seat_scan: tuple[int, float] | None = None
        # What the Mac route last answered in this process (AFC-836), and the last gate check with
        # its time:  the word, and how many answers in a row gave it.  Health reads them;  only a
        # delivery by the route or a check changes them.  `route_runner` is the check's ssh.
        self._route_lock = threading.Lock()
        self._route_last: str | None = None
        self._route_streak = 0
        # AFC-1071:  why ssh said the last `unreachable` answer could not get through, one word of
        # ROUTE_UNREACHABLE_WHYS or "".  A gate check that reaches the Mac sets an `unreachable`
        # streak to 0.
        self._route_why = ""
        self._route_check: dict[str, Any] | None = None
        self._route_check_stamp: float | None = None
        self._route_check_exit: int | None = None
        self._route_check_dest: str | None = None
        self._route_checking = False
        self._route_runner = route_runner or subprocess.run
        # AFC-1071:  where this seat's take requests are left and answered, or None for a router
        # that serves none (a canary, a test).  It is never inside `state`:  that folder is the
        # queue, and the upgrade's census refuses a name it does not know in one a last mile
        # shares.  Requests are answered by one worker at a time, and the folder is looked at no
        # more than once every HELD_TAKE_SCAN_SECONDS of real time (`_takes_due`).
        self.takes = takes
        self._takes_lock = threading.Lock()
        self._takes_next = 0.0

    def review_key(self) -> tuple[str, str]:
        try:
            key, why = self._review_key()
        except Exception:
            key, why = "", "credential-unavailable"
        allowed = {
            "not-configured",
            "credential-path",
            "credential-custody",
            "credential-size",
            "credential-shape",
            "credential-unavailable",
        }
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", key):
            key, why = "", why if why in allowed else "credential-unavailable"
        else:
            why = "ready"
        # Log transitions only, using fixed reason tokens, never file paths or values.
        if why != self._review_key_status:
            self._review_key_status = why
            if why != "not-configured":
                self._log("review-credential-" + why, "")
        return key, "" if key else why

    def routine_key(self) -> tuple[str, str]:
        """(key, why) for this request:  the key, or "" and a reason token.  A source that fails
        or answers a short key gives no key, so nothing is ever let through unchecked."""
        try:
            key, why = self._key()
        except Exception as exc:  # noqa: BLE001 - no key is the answer, never a crash
            return "", "key-error-%s" % type(exc).__name__
        if not isinstance(key, str) or len(key) < KEY_MIN_LENGTH:
            return "", (why if isinstance(why, str) and why else "key-short")
        return key, ""

    # ---- the pick ---------------------------------------------------------------------------

    def _valid(self, row: Mapping[str, Any]) -> Target | None:
        return target_from_row(row, self.platform.seat, self.platform.target_re)

    def _other_seat(self, row: Mapping[str, Any]) -> str:
        return other_seat(row, self.platform.seat, self.platform.target_re)

    def mac_route(self) -> str | None:
        """Whether this router can reach chats on the Mac (AFC-836):  `configured` when the
        platform's `mac_ssh` setting names a destination in the one shape the ssh route accepts,
        `no-ssh-destination` when it does not (such a wake is refused before anything ran), and
        None for a platform whose settings have no `mac_ssh`.  A token and never the destination.
        It says that a destination is named, not that the Mac's gate accepts this router's key:
        a delivery shows that (`route_answer_health`), and `route_check` proves it on demand."""
        if "mac_ssh" not in self.config:
            return None
        dest = str(self.config.get("mac_ssh") or "").strip()
        if MAC_SSH_DEST_RE.fullmatch(dest):
            return MAC_ROUTE_CONFIGURED
        return MAC_ROUTE_NONE

    def _route_answered(self, delivery: Delivery) -> None:
        """Keep what the Mac route answered one delivery (`route_answer`), once per delivery the
        platform returned.  A delivery that did not go by the route changes nothing:  a refusal
        made before any ssh ran is not an answer, so what was last answered stays."""
        answer = route_answer(delivery)
        if answer is None:
            return
        why = delivery.note if answer == ROUTE_UNREACHABLE else ""
        with self._route_lock:
            self._route_streak = self._route_streak + 1 if answer == self._route_last else 1
            self._route_last = answer
            self._route_why = why if why in ROUTE_UNREACHABLE_WHYS else ""

    def route_answer_health(self) -> dict[str, Any]:
        """What this seat's health says about its Mac route's answers:  the latest as a code word
        and how many answers in a row gave it, or {} until the route has answered in this process.
        A gate check that reaches the Mac starts a run of `unreachable` answers again, so it can
        read 0 then.
        An `unreachable` answer also says `why` when ssh said why (AFC-1071):  one word of
        ROUTE_UNREACHABLE_WHYS, so a refused key does not read as a Mac that is off.
        Never when:  health needs no key, and the time of an answer is the time of a wake.  The
        words are ROUTE_ANSWERS and no others, and none of it changes `healthy`."""
        with self._route_lock:
            if self._route_last is None:
                return {}
            health: dict[str, Any] = {"last": self._route_last, "in_a_row": self._route_streak}
            if self._route_why:
                health["why"] = self._route_why
            return health

    def route_degraded(self) -> str:
        """MAC_ROUTE_DEGRADED when the Mac route's last `mac_unreachable_degraded_after` answers
        in a row were `unreachable`, counted since the last gate check that reached the Mac, else
        "" (AFC-1071).

        A router whose Mac stops answering still works for every chat on its own host, so
        `healthy` stays true:  this is the separate word that says the wakes for chats on the Mac
        are waiting.  It counts the route's own answers to deliveries, the streak health already
        shows, so a delivery to a chat on this host neither sets it nor clears it.  It clears at
        the next answer from the route that is not `unreachable`, or when a gate check reaches
        the Mac, which also starts the count again (`route_check`):  the mark then comes back only
        after that many more `unreachable` answers, not at the next one.  The streak is this
        process's, so a restart starts it again from nothing."""
        default = ROUTER_DEFAULTS["mac_unreachable_degraded_after"]
        after = self.config.get("mac_unreachable_degraded_after", default)
        if type(after) is not int or after < 1:
            after = default
        with self._route_lock:
            unreachable = self._route_last == ROUTE_UNREACHABLE and self._route_streak >= after
            return MAC_ROUTE_DEGRADED if unreachable else ""

    def route_check_health(self) -> dict[str, Any]:
        """The last gate check (`route_check`) in this process:  its answer, when it was made and
        the gate's exit status, which is said because an operator asked for it, or {} before any."""
        with self._route_lock:
            if self._route_check is None:
                return {}
            health = dict(self._route_check)
            if self._route_check_exit is not None:
                health["exit"] = self._route_check_exit
            return health

    def route_check(self) -> tuple[int, dict[str, Any]]:
        """Prove whether the Mac forces this router's key to its gate (AFC-836), by one ssh made
        exactly as a delivery makes it (`claude_wake.gate_check`).  Nothing runs on the Mac:  the
        gate refuses what the check sends, and only a key with no forced command would run it.  The
        answer is the seat, the Mac route token and `check`:  one word of claude_wake.ROUTE_CHECKS
        with the exit status.  It is kept for the seat's health (`route_check_health`).  While one
        check runs another is refused with 429, and a check answered within
        ROUTE_CHECK_DEBOUNCE_S is served from the kept answer, so no caller opens ssh to the Mac
        in a loop or holds this handler on a slow Mac."""
        from . import claude_wake as CW  # imported here:  claude_wake imports this module

        answer: dict[str, Any] = {"seat": self.platform.seat, "mac_route": self.mac_route()}
        dest = str(self.config.get("mac_ssh") or "").strip()
        with self._route_lock:
            if self._route_checking:
                return 429, {**answer, "error": "a route check is already running"}
            if (
                self._route_check is not None
                and self._route_check_stamp is not None
                and self._route_check_dest == dest
                and self.clock() - self._route_check_stamp < ROUTE_CHECK_DEBOUNCE_S
            ):
                return 200, {
                    **answer,
                    "check": {**self._route_check, "exit": self._route_check_exit},
                }
            self._route_checking = True
        try:
            check = CW.gate_check(dest, runner=self._route_runner)
        finally:
            with self._route_lock:
                self._route_checking = False
        if not isinstance(check, dict) or check.get("answer") not in CW.ROUTE_CHECKS:
            check = {"answer": CW.CHECK_FAILED, "exit": None}
        kept = {"answer": check["answer"], "at": _iso_utc(self.clock())}
        with self._route_lock:
            self._route_check = kept
            self._route_check_stamp = self.clock()
            self._route_check_exit = check.get("exit")
            self._route_check_dest = dest
            # A check that got through says the route works now, whatever the last delivery
            # heard (AFC-1071):  the run of `unreachable` answers starts again from nothing, so the
            # degraded mark clears and needs the whole count again to come back.  A run of any
            # other answer is left as it is:  the check says nothing against it.
            if check["answer"] in ROUTE_CHECK_REACHED and self._route_last == ROUTE_UNREACHABLE:
                self._route_streak = 0
        return 200, {**answer, "check": {**kept, "exit": check.get("exit")}}

    def other_seat_health(self) -> dict[str, Any]:
        """What this seat's health says about the latest history read:  a count, never an id, a
        title or the time of the read (health needs no key, and the time would show when the seat
        was last woken), and {} before any read.  It reads only what a pick left here."""
        scan = self.other_seat_scan
        if scan is None:
            return {}
        return {"other_seat_rows": scan[0]}

    def pending_health(self) -> dict[str, Any]:
        """How many wakes are pending, how long the oldest has waited, and how many have waited
        STUCK_AFTER_SECONDS or more (AFC-977), and how many are held for a person to route
        (AFC-988), for `GET /pending/<SEAT>` and the routine bearer
        only:  any of it on the keyless health would show when the seat was woken.  The age is
        rounded up to HEALTH_AGE_ROUNDING seconds;  no id and no chat."""
        now = self.clock()
        with self._cond:
            ages = [
                max(0.0, now - float(entry["accepted_at"]))
                for entry in self._entries.values()
                if entry.get("receipt") is None
            ]
            held = sum(is_held(entry) for entry in self._entries.values())
        oldest = max(ages, default=0.0)
        step = HEALTH_AGE_ROUNDING
        return {
            "pending": len(ages),
            "oldest_pending_seconds": int(-(-oldest // step) * step),
            "stuck": sum(1 for age in ages if age >= STUCK_AFTER_SECONDS),
            "held": held,
        }

    def _host(self) -> str:
        """The host this router runs on, as the platform names it now:  resolved once per
        wake, so the exclusion and the delivery of that wake agree on it."""
        resolve = self.platform.resolve_host
        return str(resolve() or "") if resolve else ""

    def _excluded(self, targets: list[Target], host: str = "") -> set[str]:
        return self.platform.exclude(targets, host) if self.platform.exclude and targets else set()

    def _why_none(
        self,
        live: Mapping[str, Target],
        excluded: set[str],
        rejected_targets: Sequence[Mapping[str, Any]],
        wake: Wake,
    ) -> str:
        """Why no chat is left for this wake when chats were live (AFC-1115), as one of
        HELD_REASONS, or "" when none was:  then it is no live chat, as before.

        A chat this wake's own tries proved can never take a wake (a `rejected_targets` binding
        whose code is a TARGET_INELIGIBLE one, never a ceiling) is HELD_INELIGIBLE;  a chat its
        platform excluded as one that exists only in its app is HELD_APP_ONLY.  The sender's own
        chat is never a reason:  it is never a place this wake can go."""
        others = [t for t in live.values() if not _is_sender(t, wake)]
        refused = [
            str(binding.get("code"))
            for target in others
            for binding in rejected_targets
            if isinstance(binding, Mapping)
            and binding.get("code") in self.target_ineligible
            and _same_target_binding(target, binding)
        ]
        shut = [excluded_why(excluded, t.session_id) for t in others]
        if APP_ONLY_REFUSAL in refused or HELD_APP_ONLY in shut:
            return HELD_APP_ONLY
        if refused:
            return HELD_INELIGIBLE
        return next((why for why in shut if why), "")

    def _words(self, text: str) -> set[str]:
        stop = STOP_WORDS | self.platform.stop_words | {self.platform.platform}
        return {w.lower() for w in WORD_RE.findall(text or "") if w.lower() not in stop}

    def pick(
        self,
        wake: Wake,
        *,
        host: str = "",
        consult: bool = True,
        timeout: int = REGISTRY_TIMEOUT,
        rejected_targets: Sequence[Mapping[str, Any]] = (),
        dry: bool = False,
        assigned_session: str = "",
    ) -> Pick:
        """The rules, in order:  an addressed letter;  a session-id fragment;  the chat this topic
        is bound to;  a Linear issue;  the chat whose title best shares the topic's words;  the
        optional decider;  and then nothing matched, so the wake waits for someone to route it.
        A tie goes
        to the most recent of the tied, and no step picks the sender's own chat.  A wake the
        listener marked as one chat of the seat tagging another (`sender_letter`) goes by its letter
        alone and waits rather than fall through (`OWN_SEAT_LETTER_NOT_LIVE`);  one whose body binds
        no other pair (`OWN_SEAT_LETTER_UNBOUND`) wakes nobody.  A registry that
        cannot be read asks for a retry:  it is not "no live chat".  No live chat asks for one too,
        because a chat may register in time.  A chat whose row names another seat is never picked;
        the pick only records that the addressed letter is on one (`letter_other_seat`) and how
        many the history held (`other_seat_scan`).

        A dry pick (`dry`) is a test wake's answer:  it routes the wake and says what it would
        do, but it writes nothing.  No topic is bound, no held wake is assigned, and nothing is
        reserved or delivered.

        A held wake past the wake window that no person released (AFC-1140, `_lapsed`) takes no
        step at all, its own address included:  it stays held.  One a person released takes only
        the steps that name a chat.

        `assigned_session` asks what the pick would be if the wake were assigned to that chat
        (AFC-1071):  `take_held` asks it, dry, before it assigns anything, so a take is refused
        for exactly the chats the assigned step itself would pass over.
        """
        letter_live = False
        letter_other_seat = ""
        # AFC-1115:  why the addressed letter's chat was excluded, when its platform named a reason.
        letter_held = ""

        def held(why: str, among: Any = ()) -> Pick:
            # Chats were there and none can take this wake, for a reason that is not the wake's:
            # it waits for a person, named, rather than ending as no live chat (HELD_REASONS).
            return Pick(
                picked="",
                reason=HELD_FOR_REVIEW,
                retry=True,
                letter_live=letter_live,
                letter_other_seat=letter_other_seat,
                candidates=tuple(t.letter for t in among),
                note=why,
            )

        if wake.sender_letter and (not wake.letter or wake.letter == wake.sender_letter):
            # AFC-972:  `wake_from_payload` leaves a marked wake's letter empty unless the listener
            # bound it in the body or both versions' reads of the post agree.
            return Pick(reason=OWN_SEAT_LETTER_UNBOUND)

        # AFC-1140.  `past`:  held, and older than the wake window.  `lapsed`:  past, and no
        # person released it.  A take's dry question (`assigned_session`) is a person's.
        past, lapsed, kept_reason = self._age_of(wake)
        lapsed = lapsed and not assigned_session

        def reachable(target: Target) -> bool:
            # Use the same host snapshot as delivery.  A platform without a host resolver
            # decides for itself at delivery, as it does for held-wake takes.
            return not host or has_route(target.host, host, self.platform.cloud_hosts)

        def chosen(
            target: Target, picked: str, reason: str, among: Any = (), issue: str = ""
        ) -> Pick:
            # Explicit addresses keep their own last-mile answer, even a refusal.  Such an
            # address must never claim a topic or assign its other wakes to a dead end.
            if not dry and reachable(target):
                if picked in TOPIC_CLAIM_PICKS:
                    # This chat served the topic, so the topic is this chat's (AFC-988:  one
                    # work chat per topic).  An addressed pick claims it as well:  a person
                    # naming a chat in a topic is assigning that topic's work to it, which is
                    # also how a wake the rules could not route is assigned, by a person, in
                    # that topic.
                    self._bind_topic(wake.topic, target, host, picked)
                if picked in ASSIGNED_PICKS:
                    # A person named this chat in this topic, so the wakes this topic holds are
                    # assigned to it (AFC-988):  a held wake waits for someone to assign it,
                    # and the assignment is remembered on the wake itself.
                    # A reply link is the listener's reading, not a tag (AFC-1140).
                    own_tag = picked != "reply" and self._from_person(wake)
                    self._assign_held(_topic_key(wake.topic), target.session_id, own_tag=own_tag)
            return Pick(
                target=target,
                picked=picked,
                reason=reason,
                letter_live=letter_live,
                candidates=tuple(t.letter for t in among),
                link_note=LINK_NOTES[reason].format(issue=issue),
                letter_other_seat=letter_other_seat,
            )

        if wake.letter and not wake.required_session and not lapsed:
            answer = registry_read(
                self.env,
                "resolve",
                {
                    "platform": self.platform.platform,
                    "letter": wake.letter,
                    **({"generation": wake.generation} if wake.generation is not None else {}),
                },
                timeout=timeout,
            )
            if isinstance(answer, Mapping) and answer.get("ambiguous") is True:
                return Pick(reason="ambiguous-letter", letter_live=True)
            found = answer.get("found") if isinstance(answer, Mapping) else None
            if type(found) is not bool or "error" in answer:
                # Unreadable, so not a dead letter:  falling back would wake a chat not addressed.
                return Pick(
                    reason=registry_trouble(answer),
                    retry=True,
                    note=registry_note(answer.get("error")) if isinstance(answer, Mapping) else "",
                )
            live = found and not _closed(answer)
            target = self._valid(answer) if live else None
            if wake.linked_by != "reply" and dormant_unread(answer):
                # The pair may name a swept chat that could not be read:  try again rather than
                # send the wake to another chat.
                return Pick(reason=REGISTRY_UNAVAILABLE, retry=True)
            dormant = dormant_row(answer) if wake.linked_by != "reply" else None
            if target is None and dormant is not None:
                # AFC-1097 (owner, Dec 24, 2026):  no live chat holds the letter, and the stale
                # sweep closed the chat that did for idleness.  Naming it wakes it, and the chat
                # reopens on its own pair and generation when it runs (AFC-1018).  A reply's
                # letter is inferred, not named, so it never reaches a dormant chat.
                woken = self._valid(dormant)
                if (
                    woken is not None
                    and woken.session_id not in self._excluded([woken], host)
                    and not _is_sender(woken, wake)
                ):
                    self._log("letter-dormant", wake.wake_id)
                    return chosen(woken, "letter", "letter")
            if target is not None:
                letter_live = True
                # An excluded chat is not a place a wake can go, so the chain carries on without it.
                shut = self._excluded([target], host)
                if target.session_id not in shut and not _is_sender(target, wake):
                    how = "reply" if wake.linked_by == "reply" else "letter"
                    return chosen(target, how, how)
                letter_held = excluded_why(shut, target.session_id)
            elif live:
                # The letter is open on a chat of another seat:  no target here, and said so.
                letter_other_seat = self._other_seat(answer)
                if letter_other_seat:
                    self._log("letter-other-seat:" + letter_other_seat, wake.wake_id)
            if wake.generation is not None:
                # An address that names a generation never falls through to another chat:  it
                # waits for the generation it named, whichever chat holds it and wherever that
                # chat runs.  A chat that cannot take the wake (excluded, or the sender's own)
                # does not make another chat answer for it.  One its platform excluded for a named
                # reason (an app-only chat, AFC-1115) holds the wake for a person instead.
                if letter_held:
                    return held(letter_held)
                return Pick(reason="no-live-session", retry=True, letter_live=letter_live)
        if wake.sender_letter and not lapsed:
            # One chat's tag of another chat of its own seat (AFC-949), as the listener marked it,
            # wakes the chat it named and nobody else:  the letter step alone.  A pair no chat holds
            # (`@**Claude** CI is green`, a chat since closed) and a holder that cannot take the
            # wake never fall through to an issue, a topic or recency, which would wake a sibling
            # nobody tagged.  Like a named generation it waits, bounded, for the pair to be held,
            # and each try asks the letter step alone again.  A marked wake with no letter never
            # gets here (`OWN_SEAT_LETTER_UNBOUND`, above);  one that also names an exact session
            # has no letter step to take, so it waits the same way and wakes nobody.
            return Pick(
                reason=OWN_SEAT_LETTER_NOT_LIVE,
                retry=True,
                letter_live=letter_live,
                letter_other_seat=letter_other_seat,
            )
        answer = registry_read(
            self.env,
            "history",
            {"platform": self.platform.platform, "limit": HISTORY_LIMIT},
            timeout=timeout,
        )
        if not isinstance(answer, Mapping) or "error" in answer:
            # The letter was read before the outage, so what it said still goes on the receipt.
            return Pick(
                reason=registry_trouble(answer),
                retry=True,
                letter_other_seat=letter_other_seat,
                note=registry_note(answer.get("error")) if isinstance(answer, Mapping) else "",
            )
        live: dict[str, Target] = {}
        seen: dict[str, float | None] = {}
        rows_by_sid: dict[str, Mapping[str, Any]] = {}
        row_issues: dict[str, list[tuple[str, float | None]]] = {}
        others: set[str] = set()  # open chats left out only because their row names another seat
        for row in answer.get("items") or []:
            if not isinstance(row, dict):
                continue
            if _closed(row):
                continue
            target = self._valid(row)
            if target is None:
                if self._other_seat(row):
                    others.add(str(row.get("native_session_id")))
                continue
            if target.session_id not in live:
                live[target.session_id] = target
                seen[target.session_id] = _row_time(row)
                rows_by_sid[target.session_id] = row
                row_issues[target.session_id] = _issues_of(row)
        # One assignment, so a health read on another thread sees a whole pair.
        self.other_seat_scan = (len(others - live.keys()), self.clock())
        excluded = self._excluded(list(live.values()), host)
        candidates = [
            t
            for sid, t in live.items()
            if sid not in excluded
            and not _is_sender(t, wake)
            and not any(_same_target_binding(t, rejected) for rejected in rejected_targets)
        ]
        stranded = self._stranded(wake, live)
        if lapsed:
            # AFC-1140:  only a person moves it.  It keeps the name of why it is held.
            return held(HELD_CHAT_CLOSED if stranded else kept_reason, candidates)
        if wake.required_session:
            # An exact-origin wake names one chat by full session id.  Like an
            # addressed letter it is that chat or a hold:  falling through
            # would wake a chat not addressed.  The attested letter and
            # generation, when carried, are constraints on the live row:  a
            # re-generated or re-lettered chat is not the chat that opened
            # the PR, so the wake holds rather than follow it.
            fits = [t for t in candidates if t.session_id == wake.required_session]
            if len(fits) == 1:
                target = fits[0]
                if wake.require_generation and target.generation != wake.require_generation:
                    return Pick(
                        reason="required-generation-mismatch",
                        retry=True,
                        letter_other_seat=letter_other_seat,
                    )
                if wake.require_letter and target.letter != wake.require_letter:
                    return Pick(
                        reason="required-letter-mismatch",
                        retry=True,
                        letter_other_seat=letter_other_seat,
                    )
                if wake.require_pr and not _pr_bound(
                    rows_by_sid.get(target.session_id), wake.require_pr, target.generation
                ):
                    # The origin row does not carry this PR binding:  the
                    # claim is unbound and the wake holds rather than wake a
                    # chat whose link to the PR is unproven.
                    return Pick(
                        reason="required-pr-unbound",
                        retry=True,
                        letter_other_seat=letter_other_seat,
                    )
                return chosen(target, "required-session", "required-session")
            why = excluded_why(excluded, wake.required_session)
            if not fits and why and not _is_sender(live[wake.required_session], wake):
                # The chat it names is live, and its platform says no last mile reaches it
                # (AFC-1115):  waiting for it to register would never end any other way.
                return held(why)
            return Pick(
                reason="required-session-ambiguous" if fits else "required-session-not-live",
                retry=True,
                letter_other_seat=letter_other_seat,
                candidates=tuple(t.letter for t in fits),
            )

        if not candidates:
            why = self._why_none(live, excluded, rejected_targets, wake) or letter_held
            why = why or (HELD_CHAT_CLOSED if stranded else "")
            if why:
                return held(why)
            return Pick(
                reason="no-live-session",
                letter_live=letter_live,
                retry=True,
                letter_other_seat=letter_other_seat,
            )

        named = _named_session(wake, live)
        target = next((t for t in candidates if t.session_id == named), None)
        if target is not None:
            return chosen(target, "session-id", "session-id")

        # The steps below only infer a chat, so they skip one a platform recently proved can never
        # take a wake (AFC-977, `_remember_ineligible`).  The exact steps above never do:  an
        # addressed wake goes to the chat it names, and its refusal says why.  The memory only
        # saves a delivery:  when it would leave no chat at all it is ignored, so it can never cost
        # a wake that a chat could still take (each wake's own `rejected_targets` bounds it).  If
        # that chat refuses again, the wake is held with HELD_INELIGIBLE (`_why_none`, AFC-1115).
        remembered = self._remembered_ineligible()
        if remembered:
            kept = [t for t in candidates if _binding_key(t) not in remembered]
            if any(reachable(t) for t in kept):
                candidates = kept

        # The chat a person assigned this wake to, in its topic (AFC-988):  the assignment is
        # remembered on the wake, and it comes before the topic's own chat, because a person who
        # named a chat for a waiting wake is saying where that wake goes.  `assigned_session` is a
        # take's dry question, and `take_held` asks it only of a wake no person or other chat
        # holds (`held_claim`), so it never stands in for a person's assignment.
        assigned = assigned_session or self._assigned_session(wake)
        if assigned:
            fit = next((t for t in candidates if t.session_id == assigned), None)
            if fit is not None:
                if not reachable(fit):
                    return held(HELD_NO_ROUTE)
                # The same step and the same pick, whoever assigned it.  The reason says which:
                # a chat that took the wake itself is not told a person named it (AFC-1071).
                took = bool(assigned_session) or self._taken_by(wake) == assigned
                return chosen(fit, "assigned", "taken" if took else "assigned")

        # AFC-1139:  the chat this wake waited for closed, and the wake is older than the wake
        # window.  Every step above names its chat.  Every step below only infers one, so the wake
        # waits for a person instead.
        if stranded:
            return held(HELD_CHAT_CLOSED, candidates)
        # AFC-1140:  the same for a held wake past the window that a person released.  Their
        # choice is taken above;  a chat they did not name is never inferred for it.
        if past:
            return held(kept_reason, candidates)

        # AFC-1116.  Only infer chats the platform can actually reach.  Do this before
        # short-term skips, so an unreachable chat cannot crowd out a reachable one.
        # No delivery was attempted here, so there is no refusal to trigger a recency pick.
        routable = [t for t in candidates if reachable(t)]
        if not routable:
            return held(HELD_NO_ROUTE)
        lost_binding = len(routable) < len(candidates) and (
            self._bound_topic_chat(wake.topic, [t for t in candidates if not reachable(t)])
            is not None
        )
        candidates = routable

        # From here on the chat is inferred, so one that took no wake lately is skipped
        # (AFC-1071, SKIPPED_TARGET_SECONDS), unless that would leave no chat at all.  It comes
        # after the assignment:  whoever named a chat for this wake is not second-guessed.
        skipped = self._skipped_chats()
        candidates = [t for t in candidates if _binding_key(t) not in skipped] or candidates

        # The topic's own chat, when it is still one of the live candidates (AFC-988:  one work
        # chat per topic, and a follow-up in that topic follows the same chat).  An exact address
        # above always wins;  this step is for a wake addressed to a topic rather than to a chat.
        bound = self._bound_topic_chat(wake.topic, candidates)
        if bound is not None:
            return chosen(bound, "topic-bound", "topic-bound")

        wanted = list(dict.fromkeys(ISSUE_RE.findall(wake.topic) + list(wake.issue_ids)))
        linked = self._on_issue(candidates, wanted, row_issues, seen)
        if linked is not None:
            target, issue, among = linked
            reason = "linear-issue-tie" if len(among) > 1 else "linear-issue"
            return chosen(target, "linear-issue", reason, among if len(among) > 1 else (), issue)

        topic_words = self._words(wake.topic)
        scored = [(len(topic_words & self._words(t.title)), t) for t in candidates]
        best = max(score for score, _ in scored)
        if best > 0:
            top = [t for score, t in scored if score == best]
            if len(top) == 1:
                return chosen(top[0], "topic-match", "topic-match")
            return chosen(_most_recent(top, seen), "topic-match", "topic-tie", top)

        if lost_binding:
            # The topic had a known owner.  Require a fresh deterministic match or a
            # person's assignment before sending its messages to another chat.
            return held(HELD_NO_ROUTE, candidates)
        decided = self._decide(candidates, wake) if consult else None
        if decided is not None:
            return chosen(decided, "consultant", "consultant-pick", candidates)
        if rejected_targets:
            # A repick is not an unmatched wake:  this wake was routed and attempted, and the
            # chat that refused it can never take it (AFC-977), so the wake goes to the most
            # recent of the chats that are left.  The decider is not asked again (the caller
            # passes `consult` false on a repick), and no rule above linked the wake to a
            # chat that is left, so recency is what remains.  The hold below is for a wake
            # the rules never routed, not for the continuation of a delivery.
            return chosen(_most_recent(candidates, seen), "most-recent", "most-recent", candidates)
        # The rules could not route this wake, so it is not routed to a default inbox (owner,
        # Dec 10, 2026:  an unmatched wake waits for someone to assign it).  It waits named, in
        # the queue, until a person routes it or a topic binding names its chat.
        return Pick(
            picked="",
            reason=HELD_FOR_REVIEW,
            retry=True,
            letter_live=letter_live,
            letter_other_seat=letter_other_seat,
            candidates=tuple(t.letter for t in candidates),
        )

    # ---- topic bindings (AFC-988) ------------------------------------------------------
    #
    # A topic has one work chat, and a follow-up in that topic follows the same chat.  The
    # binding is the router's own record:  the topic's key, and the chat it is bound to.  It
    # lives in this router's own state, like its pending files and its receipts.

    def _topic_bindings_file(self) -> Path:
        """Where this router keeps the topics it has routed."""
        return self.state / TOPIC_BINDINGS_FILE

    def _load_topic_bindings(self) -> None:
        """Read the topics this router has routed, once, from its own state.

        A file that cannot be read is no bindings:  the topics bind again on the next wake, and
        nothing else is lost."""
        with self._cond:
            if self._topics_loaded:
                return
            self._topics_loaded = True
            raw: object = None
            try:
                with open(self._topic_bindings_file(), encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                raw = None
            if not isinstance(raw, dict):
                return
            for key, value in raw.items():
                if not isinstance(key, str) or not isinstance(value, dict):
                    continue
                session = value.get("session_id")
                if isinstance(session, str) and session:
                    self._topics[key] = value

    def _bound_topic_chat(self, topic: str, candidates: list[Target]) -> Target | None:
        """The chat this topic is bound to, when it is still one of the live candidates.

        A chat that is no longer live releases the binding:  the topic binds again on the next
        wake, to whichever chat the rules pick then."""
        key = _topic_key(topic)
        if not key:
            return None
        self._load_topic_bindings()
        with self._cond:
            binding = self._topics.get(key)
        if not isinstance(binding, dict):
            return None
        session = str(binding.get("session_id") or "")
        if not session:
            return None
        for target in candidates:
            if target.session_id == session:
                return target
        return None

    def _bind_topic(self, topic: str, target: Target, host: str = "", picked: str = "") -> None:
        """Claim this topic for this chat, when the topic has no chat of its own.

        One work chat per topic (AFC-988;  owner, Dec 10, 2026:  "Each topic gets exactly one
        dedicated work chat; follow-ups reuse the same chat").  The first chat a topic is served
        by is that topic's chat, and it stays:  a later addressed wake is still delivered to the
        chat it names, but it does not move the topic's chat.  A chat that is gone releases the
        topic, which binds again on the next wake.

        A topic that has no chat of its own is claimed by whichever pick served it first, an
        addressed one included:  a person naming a chat in a topic is assigning that topic's
        work to it, and that is how a wake the rules could not route is assigned, by a person,
        in that topic.

        A guess is not held to that (AFC-1132).  A binding a GUESSED_CLAIM_PICKS pick made is
        marked `guessed`, and a TOPIC_TAKEOVER_PICKS pick moves it to its own chat.  A pick that
        names the chat the topic was guessed to drops the mark.  A binding with no mark, named or
        written before the mark existed, stays as above, and a `topic-bound` pick changes no mark.
        """
        key = _topic_key(topic)
        if not key:
            return
        self._load_topic_bindings()
        with self._cond:
            existing = self._topics.get(key)
        # Whether the topic already has a chat that is still there:  then no held wake is released.
        served = False
        if isinstance(existing, dict):
            if str(existing.get("session_id") or "") == target.session_id:
                # The topic is already this chat's, and keeps the age it was first given.
                self._confirm_binding(key, target.session_id, picked)
                return
            served = self._binding_live(existing, host)
            if served and not _takes_over(existing, picked):
                # The topic has a chat of its own and that chat is still there:  it keeps it.
                return
        binding = {
            "session_id": target.session_id,
            "letter": target.letter,
            "generation": target.generation,
            "host": target.host,
            "at": self.clock(),
        }
        if picked in GUESSED_CLAIM_PICKS:
            binding["guessed"] = True
        with self._cond:
            current = self._topics.get(key)
            if current is not existing and isinstance(current, dict):
                # Another pick claimed this topic while this one was deciding (the liveness read
                # happens outside the lock, so the decision can be stale).  The first claim
                # stands, unless it is a guess this pick takes over.  It is taken as it stands,
                # with no liveness read of its own here:  if that chat is gone, the next wake's
                # claim reads it again and the topic binds then.
                if str(current.get("session_id") or "") == target.session_id:
                    self._confirm_binding(key, target.session_id, picked)
                    return
                if not _takes_over(current, picked):
                    return
                served = True
            written = self._write_binding(key, binding, target.session_id)
        # Only a binding written for a topic with no live chat releases the wakes it holds.  A
        # pick that left a binding standing, or moved a live guess, says nothing new about whether
        # the topic has a chat, so it must not restart the wait of a wake that is still held
        # there.  A pick that names a chat assigns those wakes itself (`_assign_held`).
        if written and not served:
            self._release_topic(key)

    def _confirm_binding(self, key: str, session_id: str, picked: str) -> None:
        """Drop the `guessed` mark when a pick names the chat this topic was only guessed to
        (AFC-1132).  Any other pick changes nothing."""
        if picked not in NAMING_PICKS:
            return
        with self._cond:
            current = self._topics.get(key)
            if (
                isinstance(current, dict)
                and str(current.get("session_id") or "") == session_id
                and current.get("guessed")
            ):
                named = {name: value for name, value in current.items() if name != "guessed"}
                self._write_binding(key, named, session_id)

    def _write_binding(self, key: str, binding: dict[str, Any], session_id: str) -> bool:
        """Put one topic's binding in the table and its file, and say whether it was written.
        The caller holds `_cond`."""
        before = dict(self._topics)
        self._topics.pop(key, None)
        self._topics[key] = binding
        # The oldest binding goes first when the table is full, and the age is the one the
        # binding carries:  the file is written with its keys sorted, so the order on disk is
        # not the order the topics were bound in.
        while len(self._topics) > TOPIC_BINDINGS_MAX:
            oldest = min(self._topics, key=lambda name: float(self._topics[name].get("at") or 0.0))
            self._topics.pop(oldest, None)
        try:
            atomic_write(self._topic_bindings_file(), dict(self._topics))
        except OSError as exc:
            # The claim was not written, so it does not stand:  the table goes back to what the
            # file holds, because a binding a restart would not see must not route this topic's
            # wakes in the meantime, and must not release the wakes the topic holds.
            self._topics.clear()
            self._topics.update(before)
            self._log("topic-binding-write-failed-%s" % type(exc).__name__, session_id)
            return False
        return True

    def _unbind_chat(self, target: Target) -> None:
        """Release every topic bound to this chat, because it refused a wake as one it can never
        take (AFC-1115, TARGET_INELIGIBLE).  A topic bound to it would otherwise keep sending its
        wakes there while it stays live (`_bind_topic` keeps a live chat's binding), and each of
        them would be refused again.  The topic binds again to whichever chat takes its next wake.
        A write that fails leaves the bindings as the file has them:  the wake's own rejected
        binding and the ineligible memory still keep the chat out of its picks.

        Only bindings of this chat go:  the same session at the same host and letter, stored at
        the refusing binding's generation or an earlier one.  A stored binding is the snapshot
        taken when the topic was bound, and `_bind_topic` keeps that first binding, so the
        chat's registry row can have advanced a generation since the snapshot was taken:  an
        older snapshot of this chat is still this chat, and it goes too.  A binding stored at a
        later generation is a successor binding of the same session, and it keeps its topics."""
        self._load_topic_bindings()
        with self._cond:
            keys = [
                key
                for key, value in self._topics.items()
                if str(value.get("host") or "") == target.host
                and str(value.get("session_id") or "") == target.session_id
                and str(value.get("letter") or "") == target.letter
                and (value.get("generation") if type(value.get("generation")) is int else 0)
                <= target.generation
            ]
            if not keys:
                return
            before = dict(self._topics)
            for key in keys:
                self._topics.pop(key, None)
            try:
                atomic_write(self._topic_bindings_file(), dict(self._topics))
            except OSError as exc:
                self._topics.clear()
                self._topics.update(before)
                self._log(f"topic-unbind-write-failed-{type(exc).__name__}", target.session_id)
                return
        self._log(f"topic-unbound:{len(keys)}", target.session_id)

    def _binding_live(self, binding: Mapping[str, Any], host: str = "") -> bool:
        """Whether the chat a topic is bound to is still there.

        The registry answers:  the bound chat's own letter and generation are resolved, and the
        chat that answers is the one the topic is bound to.  A registry that cannot be read
        leaves the binding alone, so a topic keeps its chat while the router cannot tell, and a
        letter held by another chat, or by a chat that has closed, releases the topic.
        """
        session = str(binding.get("session_id") or "")
        if not session:
            return False
        letter = str(binding.get("letter") or "")
        if not letter:
            return True
        request: dict[str, Any] = {"platform": self.platform.platform, "letter": letter}
        generation = binding.get("generation")
        if type(generation) is int:
            request["generation"] = generation
        answer = registry_read(self.env, "resolve", request, timeout=REGISTRY_TIMEOUT)
        if not isinstance(answer, Mapping) or "error" in answer:
            return True
        if answer.get("ambiguous") is True:
            return True
        live = answer.get("found") and not _closed(answer)
        if not live:
            return False
        target = self._valid(answer)
        if target is None:
            return False
        # Consult the current registry row.  A stale snapshot alone cannot release a
        # binding, and a live chat without a route cannot block a reachable successor.
        return target.session_id == session and (
            not host or has_route(target.host, host, self.platform.cloud_hosts)
        )

    def _release_topic(self, key: str) -> None:
        """Let the wakes this topic holds go now that the topic has a chat of its own.

        A wake the rules could not route waits, named `held-for-review`, until someone assigns
        it.  A topic that has a chat of its own answers for the wakes that wait in it:  they
        are that topic's work, so they go to the chat that serves it.  This brings those tries
        forward, so nobody waits out the backoff for a topic that is already routed.  One past
        the wake window is tried and held again (AFC-1140)."""
        now = self.clock()
        with self._cond:
            for entry in self._held_entries(key):
                if entry.get("held_reason") == HELD_SIGN_IN:
                    # Its chat is known:  it waits for a sign-in, not a route (AFC-1115).
                    continue
                entry["next_at"] = now
                entry["holds"] = 0
                self._save(entry)
            self._cond.notify_all()

    def _assign_held(
        self, key: str, session_id: str, *, by_person: bool = True, own_tag: bool = True
    ) -> None:
        """Assign the wakes this topic holds to the chat a person named in it.

        `own_tag` is False when the post that names the chat is not a person's tag:  an agent's
        post, or a reply link.  It still assigns a wake inside the wake window, but leaves one
        past it alone (AFC-1140).  A person's tag or a take marks the wake `person_released`,
        which is what lets it be routed once it is past the window (`_person_released`).

        A person who posts in a topic, naming a chat, is assigning that topic's work to it,
        and that is how a wake the rules could not route is assigned, by a person, in that
        topic (AFC-988).  The assignment is remembered on the wake, so a second post naming
        the same chat says nothing new and does not restart the wait;  a post naming another
        chat is a new assignment, and the wake goes to that chat rather than the topic's own.

        A person's post also makes the assignment the person's (AFC-1071, `held_claim`):  a mark
        that a chat took the wake (`taken_by`) is dropped, even when the person names that same
        chat, so no later take replaces what the person said.  `take_held` assigns through here
        too, with `by_person` false, and keeps its own mark.
        """
        if not key:
            return
        now = self.clock()
        with self._cond:
            for entry in self._held_entries(key):
                if by_person and not own_tag and self._held_past_window(entry):
                    continue  # AFC-1140:  only a person releases it
                if str(entry.get("assigned_session") or "") == session_id:
                    # The same assignment again:  the wait is not restarted, so two posts
                    # naming one chat cannot keep a waiting wake waiting.
                    changed = by_person and entry.pop("taken_by", None) is not None
                    if by_person and own_tag and not entry.get("person_released"):
                        entry["person_released"] = changed = True
                    if changed:
                        self._save(entry)
                    continue
                if entry.get("held_reason") == HELD_SIGN_IN:
                    # AFC-1115:  it was routed, to a chat that waits for a sign-in.  A post in its
                    # topic is no reason to try that chat again (a new prompt), so only a chat that
                    # takes it (`take_held`) moves it, and then it is picked again.
                    if by_person or _session_of(entry) == session_id:
                        if by_person and own_tag and _session_of(entry) == session_id:
                            # The person named the chat it waits for:  its probes go on.
                            entry["person_released"] = True
                            self._save(entry)
                        continue
                    # Another chat takes it:  it no longer waits for that host, so the hold and
                    # its count go with the old pick.
                    entry["pick"] = None
                    for mark in ("held_reason", "sign_in_host", "sign_in_refusals"):
                        entry.pop(mark, None)
                if by_person:
                    entry.pop("taken_by", None)
                if own_tag or not by_person:
                    entry["person_released"] = True
                else:
                    entry.pop("person_released", None)  # the assignment is an agent's now
                entry["assigned_session"] = session_id
                entry["next_at"] = now
                entry["holds"] = 0
                self._save(entry)
            self._cond.notify_all()

    def _held_entries(self, key: str) -> list[dict[str, Any]]:
        """The wakes this topic holds, under the lock.

        A wake is held when the rules could not route it and it is waiting for someone to
        assign it.  A wake a worker owns right now is not one of them:  that worker saves it
        when it is done, and a save from here would race it."""
        held: list[dict[str, Any]] = []
        for entry in self._entries.values():
            if entry.get("running") or not is_held(entry):
                continue
            wake = entry.get("wake") or {}
            if not isinstance(wake, Mapping):
                continue
            if _topic_key(str(wake.get("topic") or "")) != key:
                continue
            held.append(entry)
        return held

    def _assigned_session(self, wake: Wake) -> str:
        """The chat a person assigned this wake to, when they named one in its topic."""
        with self._cond:
            entry = self._entries.get(wake.wake_id)
            if not isinstance(entry, Mapping):
                return ""
            session = entry.get("assigned_session")
        return session if isinstance(session, str) else ""

    def _stranded(self, wake: Wake, live: Mapping[str, Target]) -> bool:
        """Whether this wake waited for a chat that has since closed (`_released`) and is now too
        old to be inferred another one (AFC-1139).  A chat that is still live under another
        generation or letter has not closed."""
        with self._cond:
            entry = self._entries.get(wake.wake_id)
            if not isinstance(entry, Mapping):
                return False
            left = entry.get("left_chat")
            accepted = entry.get("accepted_at")
        return (
            isinstance(left, str)
            and left != ""
            and left not in live
            and type(accepted) in (int, float)
            and self.clock() - accepted > RELEASED_INFER_MAX_AGE_SECONDS
        )

    def _held_past_window(self, entry: Mapping[str, Any]) -> bool:
        """Whether this wake is held, or was held and has no chat yet, and is more than the wake
        window past its acceptance (AFC-1140).  Nothing automatic releases such a wake.
        `was_held` keeps the fact while an outage or a restart waits under another code."""
        accepted = entry.get("accepted_at")
        return (
            (entry.get("waiting_code") == HELD_FOR_REVIEW or entry.get("was_held") is True)
            and type(accepted) in (int, float)
            and self.clock() - accepted > RELEASED_INFER_MAX_AGE_SECONDS
        )

    def _person_released(self, entry: Mapping[str, Any]) -> bool:
        """Whether a person said where this wake goes (AFC-1140):  a take, a person's tag in its
        topic (`person_released`, `taken_by`), or the wake's own tag when a person wrote it."""
        if entry.get("person_released") is True or entry.get("taken_by"):
            return True
        wake = entry.get("wake") or {}
        return (
            entry.get("from_person") is True
            and wake.get("linked_by") != "reply"
            and bool(wake.get("letter") or wake.get("session_fragments"))
        )

    def _lapsed(self, entry: Mapping[str, Any]) -> bool:
        return self._held_past_window(entry) and not self._person_released(entry)

    def _age_of(self, wake: Wake) -> tuple[bool, bool, str]:
        """(`_held_past_window`, `_lapsed`, the hold's name) for the wake being picked.  A
        sign-in's name is not kept:  a wake with no chat no longer waits for one."""
        with self._cond:
            entry = self._entries.get(wake.wake_id)
            if not isinstance(entry, Mapping):
                return False, False, ""
            reason = entry.get("held_reason")
            return (
                self._held_past_window(entry),
                self._lapsed(entry),
                reason if reason in HELD_REASONS and reason != HELD_SIGN_IN else "",
            )

    def _from_person(self, wake: Wake) -> bool:
        with self._cond:
            entry = self._entries.get(wake.wake_id)
            return isinstance(entry, Mapping) and entry.get("from_person") is True

    def _taken_by(self, wake: Wake) -> str:
        """The chat that took this wake itself (`take_held`), or "".  It says how the wake came
        to be assigned, and only while it names the chat the wake is assigned to:  a person who
        names another chat afterwards has assigned it, and that is what the reason then says."""
        with self._cond:
            entry = self._entries.get(wake.wake_id)
            if not isinstance(entry, Mapping):
                return ""
            session = entry.get("taken_by")
        return session if isinstance(session, str) else ""

    # ---- held wakes, read and taken (AFC-1071) -----------------------------------------------

    def held_wakes(self) -> list[dict[str, Any]]:
        """This seat's held wakes as pointers, oldest first (`held_pointer`):  what
        `simple-chat wake-router held` reads from the same records on disk."""
        now = self.clock()
        with self._cond:
            return _held_pointers([e for e in self._entries.values() if is_held(e)], now)

    def take_held(self, wake_id: object, session_id: object) -> dict[str, Any]:
        """Assign one held wake to a live chat of this seat that asked for it, and answer
        `taken`, with a `code` of TAKE_CODES when it is refused.

        It is the person's assignment (AFC-988), made by the chat itself:  the wake's topic is
        assigned through `_assign_held`, unchanged, so the topic's other held wakes go to the
        same chat (`also` counts them), each is tried at once, the pick is the `assigned` step,
        and that pick claims the topic for the chat when the topic has no chat of its own, as
        any assignment does.  A wake with no topic (a direct message) is assigned alone.  The
        wake is marked `taken_by`, so its pick's reason is `taken` and no chat is told a person
        named it;  a wake a person had already assigned to this chat keeps that reason, and the
        take only brings its next try forward.

        One take per wake, and a person's assignment wins (`held_claim`).  A take never replaces
        a chat a person named for the wake or for any held wake of its topic, live or not
        (TAKE_PERSON_ASSIGNED), nor another chat's take that no try has held again since
        (TAKE_ALREADY_TAKEN), so a chat told it took a wake is not undone by the next chat that
        asks.  This is asked first, before the registry is read, and again under the lock just
        before anything is written.

        Whether a chat may assign work to itself is the owner's decision, so this is refused
        unless `held_take_enabled` is true, which it is only after a settings read that worked
        said so.  Before anything is assigned the router asks its own pick, dry, what it would
        do with the assignment:  the chat must be a live chat of this seat that the wake can go
        to (registered, open, and not the wake's sender), or nothing is changed.  A rule that
        comes before an assignment and now names another chat refuses the take too, and the
        answer never says whose chat that is.

        The pick does not ask where a chat is, so the take does (`has_route`):  a chat on a host
        this seat's last mile has no way to (on AWS, or in the cloud for a platform with no
        cloud route) is refused like a chat that is not live.  Its delivery would be refused
        `unknown-host`, which is final, and a wake that waits for someone who can take it would
        end there with its topic claimed for that chat.
        A platform that names no host for its router is asked nothing;  every seat's names one.

        The session id is the one the request names.  Nothing here proves which chat sent it:
        what stands between seats, and between a seat's chats, is that the request file can
        only be written by the account the router runs as (`request_take`)."""

        named = wake_id if isinstance(wake_id, str) and WAKE_ID_RE.fullmatch(wake_id) else ""

        def refused(code: str) -> dict[str, Any]:
            self._log("held-take-refused:" + code, named or "-")
            return {"taken": False, "code": code}

        if not named:
            return refused(TAKE_BAD_WAKE)
        if self.config.get("held_take_enabled") is not True:
            return refused(TAKE_DISABLED)
        if not isinstance(session_id, str) or not self.platform.target_re.fullmatch(session_id):
            return refused(TAKE_BAD_SESSION)
        with self._cond:
            entry = self._entries.get(named)
            if not is_held(entry):
                return refused(TAKE_NOT_HELD)
            wake = Wake(**entry["wake"])
            rejected = list(entry.get("rejected_targets", []))
            key = _topic_key(wake.topic)
            # One take per wake, and a person's assignment wins (`held_claim`):  over every held
            # wake of the topic, because the take assigns them all.  Asked before the registry is.
            claimed = _claimed([entry, *self._held_entries(key)] if key else [entry], session_id)
        if claimed:
            return refused(claimed)
        host = self._host()
        pick = self.pick(
            wake,
            host=host,
            consult=False,
            timeout=TEST_REGISTRY_TIMEOUT,
            rejected_targets=rejected,
            dry=True,
            assigned_session=session_id,
        )
        if pick.target is None and pick.reason in (
            REGISTRY_UNAVAILABLE,
            NOT_CONFIGURED,
            UNREADABLE_ANSWER,
        ):
            return refused(REGISTRY_UNAVAILABLE)
        if pick.target is None:
            return refused(TAKE_NOT_ELIGIBLE)
        if pick.target.session_id != session_id:
            # A rule that comes before an assignment (an address that has since come alive)
            # already says where this wake goes.  Whose chat that is, is not said.
            return refused(TAKE_ROUTED)
        if host and not has_route(pick.target.host, host, self.platform.cloud_hosts):
            # No last mile has a way to this chat's host:  the wake stays held.
            return refused(TAKE_NOT_ELIGIBLE)
        with self._cond:
            # A worker that is trying the wake this instant owns it (`_held_entries` leaves such
            # a wake alone), and its try ends within the registry's timeout:  wait for it, bounded.
            deadline = time.monotonic() + HELD_TAKE_BUSY_SECONDS
            entry = self._entries.get(named)
            while is_held(entry) and entry.get("running") and time.monotonic() < deadline:
                self._cond.wait(timeout=0.1)
                entry = self._entries.get(named)
            if not is_held(entry):
                return refused(TAKE_NOT_HELD)  # it was routed while this was being asked
            if entry.get("running"):
                return refused(TAKE_BUSY)
            mine = self._held_entries(key) if key else [entry]
            # Asked again here, under the lock that the writes below hold:  a person or another
            # chat may have named a chat for the topic while the registry was being read.
            claimed = _claimed([entry, *mine], session_id)
            if claimed:
                return refused(claimed)
            # A wake a person already assigned to this chat stays a person's assignment:  the
            # take only brings its next try forward.
            newly = [e for e in mine if e.get("assigned_session") != session_id]
            if key:
                self._assign_held(key, session_id, by_person=False)
            else:
                entry["assigned_session"] = session_id
            now = self.clock()
            for taken in mine:
                if any(taken is e for e in newly):
                    taken["taken_by"] = session_id
                taken["person_released"] = True
                taken["next_at"] = now  # tried now, whatever backoff it was waiting out
                taken["holds"] = 0
                self._save(taken)
            self._cond.notify_all()
        self._log("held-take", named)
        return {"taken": True, "also": len(mine) - 1}

    def _takes_due(self) -> bool:
        """Whether a worker should look for take requests now:  at most once every
        HELD_TAKE_SCAN_SECONDS of real time for the whole pool.  Called under `_cond`."""
        now = time.monotonic()
        if self.takes is None or now < self._takes_next:
            return False
        self._takes_next = now + HELD_TAKE_SCAN_SECONDS
        return True

    def serve_takes(self) -> int:
        """Answer the take requests waiting in this seat's take folder, and say how many.

        A request is one small private file a chat of the seat left (`request_take`).  It is
        removed before it is served, so no request is ever served twice, and its answer is
        written beside the requests under the same name with the request's nonce.  A request
        that cannot be read, names another wake than its file does, or is older than
        HELD_TAKE_REQUEST_SECONDS assigns nothing.  One worker at a time."""
        if self.takes is None or not self._takes_lock.acquire(blocking=False):
            return 0
        try:
            requests, answers = take_folders(self.takes)
            try:
                names = sorted(name for name in os.listdir(requests) if name.endswith(".json"))
            except OSError:
                return 0  # no request was ever left here
            served = 0
            for name in names[:HELD_TAKES_PER_SCAN]:
                wake_id = name[: -len(".json")]
                request = read_take_file(requests / name)
                try:
                    os.unlink(requests / name)
                except OSError:
                    continue  # it cannot be consumed, so it is not served:  never twice
                served += 1
                if not WAKE_ID_RE.fullmatch(wake_id):
                    continue
                nonce = request.get("nonce") if request else None
                asked = request.get("requested_at") if request else None
                if (
                    request is None
                    or request.get("wake_id") != wake_id
                    or not isinstance(nonce, str)
                    or not HELD_TAKE_NONCE_RE.fullmatch(nonce)
                    or type(asked) not in (int, float)
                ):
                    self._log("held-take-refused:" + TAKE_BAD_REQUEST, wake_id)
                    continue  # nobody can be answered:  the answer goes by the nonce
                if abs(self.clock() - asked) > HELD_TAKE_REQUEST_SECONDS:
                    self._log("held-take-refused:" + TAKE_EXPIRED, wake_id)
                    answer: dict[str, Any] = {"taken": False, "code": TAKE_EXPIRED}
                else:
                    try:
                        answer = self.take_held(wake_id, request.get("session_id"))
                    except Exception as exc:  # noqa: BLE001 - the chat that asked is still answered
                        self._log("held-take-error-%s" % type(exc).__name__, wake_id)
                        answer = {"taken": False, "code": TAKE_ERROR}
                try:
                    atomic_write(answers / name, {**answer, "wake_id": wake_id, "nonce": nonce})
                except OSError as exc:
                    self._log("held-take-answer-failed-%s" % type(exc).__name__, wake_id)
            self._prune_takes(requests, answers)
            return served
        finally:
            self._takes_lock.release()

    def _prune_takes(self, *folders: Path) -> None:
        """Drop answers nobody read and files a request left half-made, once they are old."""
        cutoff = self.clock() - HELD_TAKE_KEEP_SECONDS
        for folder in folders:
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                path = folder / name
                try:
                    if path.lstat().st_mtime < cutoff:
                        path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _on_issue(
        candidates: list[Target],
        wanted: list[str],
        row_issues: Mapping[str, list[tuple[str, float | None]]],
        seen: Mapping[str, float | None],
    ) -> tuple[Target, str, list[Target]] | None:
        """The chat linked by one of these issue ids, the id, and all the chats that matched.  The
        registry's `issues` come first, newest `seen_at` first.  A chat's title is the fallback, and
        only for a record that has no `issues`."""
        if not wanted:
            return None
        newest: dict[str, tuple[float | None, str]] = {}
        for target in candidates:
            hits = [(when, i) for i, when in row_issues[target.session_id] if i in wanted]
            if hits:
                newest[target.session_id] = max(hits, key=lambda h: (h[0] or 0.0, h[1]))
        if newest:
            among = [t for t in candidates if t.session_id in newest]
            best = _most_recent(among, {sid: hit[0] for sid, hit in newest.items()})
            return best, newest[best.session_id][1], among
        titled = {}
        for target in candidates:
            in_title = set(ISSUE_RE.findall(target.title))
            issue = next((i for i in wanted if i in in_title), "")
            if issue and not row_issues[target.session_id]:
                titled[target.session_id] = issue
        if not titled:
            return None
        among = [t for t in candidates if t.session_id in titled]
        best = _most_recent(among, seen)
        return best, titled[best.session_id], among

    def _remembered_ineligible(self) -> set[tuple[str, str, str, int]]:
        """The bindings a platform proved ineligible that have not expired yet."""
        now = self.clock()
        with self._cond:
            for key in [k for k, (_, until) in self._ineligible.items() if until <= now]:
                del self._ineligible[key]
            return set(self._ineligible)

    def _remember_ineligible(self, target: Target, code: str) -> None:
        """Keep a binding a platform refused as never able to take a wake, for
        INELIGIBLE_MEMORY_SECONDS, so the next unaddressed wake of the seat does not pick it
        and pay a delivery to learn it again.  Bounded:  the oldest entry goes first."""
        with self._cond:
            self._ineligible.pop(_binding_key(target), None)
            while len(self._ineligible) >= INELIGIBLE_MEMORY_MAX:
                del self._ineligible[next(iter(self._ineligible))]
            self._ineligible[_binding_key(target)] = (
                code,
                self.clock() + INELIGIBLE_MEMORY_SECONDS,
            )

    def _forget_ineligible(self, target: Target | None) -> None:
        """A binding that answered anything but an ineligible refusal is not remembered as one."""
        if target is None:
            return
        with self._cond:
            self._ineligible.pop(_binding_key(target), None)

    def _skip_chat(self, target: Target, code: str) -> None:
        """Later inferred picks skip this chat for the code's own time (SKIPPED_TARGET_SECONDS).
        Bounded like the ineligible bindings:  the oldest entry goes first."""
        with self._cond:
            self._load_skipped()
            self._skipped.pop(_binding_key(target), None)
            while len(self._skipped) >= INELIGIBLE_MEMORY_MAX:
                del self._skipped[next(iter(self._skipped))]
            self._skipped[_binding_key(target)] = self.clock() + SKIPPED_TARGET_SECONDS[code]
            self._save_skipped()

    def _skipped_chats(self) -> set[tuple[str, str, str, int]]:
        """The chats an inferred pick skips now."""
        now = self.clock()
        with self._cond:
            self._load_skipped()
            for key in [k for k, until in self._skipped.items() if until <= now]:
                del self._skipped[key]
            return set(self._skipped)

    def _load_skipped(self) -> None:
        """Read the skips a router before this one left, once, from its own state (AFC-1122).  The
        caller holds `_cond`.

        A file that cannot be read or is too large, and a row that is not whole, are no skip and
        are logged:  a pick never fails for them, and the chat's next refusal writes the file
        again.  A row never outlasts the longest skip from now."""
        if self._skipped_loaded:
            return
        self._skipped_loaded = True
        raw: object = None
        try:
            with open(self.state / SKIPPED_TARGETS_FILE, "rb") as fh:
                data = fh.read(SKIPPED_TARGETS_MAX_BYTES + 1)
            if len(data) <= SKIPPED_TARGETS_MAX_BYTES:
                raw = json.loads(data)
        except FileNotFoundError:
            return
        except (OSError, ValueError, RecursionError):  # RecursionError:  deeply nested JSON
            raw = None
        if not isinstance(raw, list):
            self._log("skip-file-unreadable", "")
            return
        now = self.clock()
        latest = now + max(SKIPPED_TARGET_SECONDS.values())
        broken = 0
        for row in raw[-INELIGIBLE_MEMORY_MAX:]:
            if not isinstance(row, dict):
                broken += 1
                continue
            host, session_id = row.get("host"), row.get("session_id")
            letter, generation = row.get("letter"), row.get("generation")
            until = row.get("until")
            if not (
                isinstance(host, str)
                and isinstance(session_id, str)
                and isinstance(letter, str)
                and type(generation) is int
                and type(until) in (int, float)
            ):
                broken += 1
            elif until > now:
                self._skipped[(host, session_id, letter, generation)] = min(until, latest)
        if broken:
            self._log(f"skip-rows-ignored:{broken}", "")

    def _save_skipped(self) -> None:
        """Keep the skips for the next router, oldest first.  The caller holds `_cond`.  A write that
        fails leaves them in this process only."""
        rows = [
            {"host": host, "session_id": sid, "letter": letter, "generation": gen, "until": until}
            for (host, sid, letter, gen), until in self._skipped.items()
        ]
        try:
            atomic_write(self.state / SKIPPED_TARGETS_FILE, rows)
        except OSError as exc:
            self._log(f"skip-write-failed-{type(exc).__name__}", "")

    def _took_a_wake(self, target: Target | None) -> None:
        """A chat that took a wake is skipped no longer.  Nothing else ends a skip early:  a busy
        chat, a timeout and an outage say nothing about whether its CLI has a model."""
        if target is not None:
            with self._cond:
                self._load_skipped()
                if self._skipped.pop(_binding_key(target), None) is not None:
                    self._save_skipped()

    def _decide(self, candidates: list[Target], wake: Wake) -> Target | None:
        """The optional decider's choice, or None for anything but one of these candidates."""
        if self.consult is None:
            return None
        try:
            answer = self.consult(list(candidates), wake)
        except Exception as exc:  # noqa: BLE001 - a decider's failure only means recency decides
            self._log("consultant-error-%s" % type(exc).__name__, wake.wake_id)
            return None
        if not isinstance(answer, Mapping):
            return None
        return next((t for t in candidates if t.session_id == answer.get("session_id")), None)

    # ---- accepting --------------------------------------------------------------------------

    def _pending(self, wake_id: str) -> Path:
        return self.state / "pending" / (wake_id + ".json")

    def _done(self, wake_id: str) -> Path:
        return self.state / "done" / (wake_id + ".json")

    def accept(self, wake: Wake, *, from_person: bool = False) -> tuple[int, dict[str, Any]]:
        """Reserve one wake durably and answer.  A failure to write is a 503, so the listener
        retries it;  a 202 is only ever sent for a wake that is on disk.

        A wake id is taken once (AFC-1138):  the listener sends one again after a dropped
        connection, which may come after this router stored the wake, ran it or was killed.  A
        repeat answers from the finished record or from the queued one, and a record that is on
        disk and cannot be read is a 503, never a second wake.

        `from_person` is the body's `owner`:  the owner wrote it from a human Zulip app.  It is
        kept on the queued entry, never on the wake, so nothing on the wire changes."""
        with self._cond:
            record = _read_json(self._done(wake.wake_id))
            if isinstance(record, dict):
                if record.get("credential_scope", "") != wake.credential_scope:
                    return 403, {"error": "wake scope mismatch"}
                return 200, record
            held = self._entries.get(wake.wake_id)
            if held is not None:
                if held["wake"].get("credential_scope", "") != wake.credential_scope:
                    return 403, {"error": "wake scope mismatch"}
                return 202, self._accepted(held)
            if self._done(wake.wake_id).exists() or self._pending(wake.wake_id).exists():
                # A damaged file, or one a newer release wrote before a rollback:  that wake may
                # already have run.
                self._log("accept-record-unreadable", wake.wake_id)
                return 503, {
                    "error": "the wake's record could not be read",
                    "wake_id": wake.wake_id,
                }
            entry = {
                "wake": stored_wake(wake),
                "receipt_id": secrets.token_hex(8),
                "accepted_at": self.clock(),
                "next_at": 0.0,
                "attempts": 0,
                "failures": 0,
                "pick": None,
                "rejected_targets": [],
                **({"from_person": True} if from_person else {}),
            }
            try:
                atomic_write(self._pending(wake.wake_id), entry)
            except OSError as exc:
                self._log("accept-write-failed-%s" % type(exc).__name__, wake.wake_id)
                # The file may be in place (only the folder's fsync failed):  take it back out, so
                # the next send is taken.  If that fails too the record stays:  this id answers 503
                # until a restart loads it, and it runs once.
                try:
                    self._pending(wake.wake_id).unlink(missing_ok=True)
                except OSError:
                    pass
                return 503, {"error": "the wake could not be recorded", "wake_id": wake.wake_id}
            self._entries[wake.wake_id] = entry
            self._cond.notify_all()
            return 202, self._accepted(entry)

    @staticmethod
    def _accepted(entry: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "wake_id": entry["wake"]["wake_id"],
            "receipt_id": entry["receipt_id"],
            "status": "accepted",
            **(
                {
                    "waiting_for_platform": True,
                    "waiting_code": entry.get("waiting_code", ""),
                    "next_check_at": entry["next_at"],
                }
                if "waiting_code" in entry
                and (entry["waiting_code"] != HELD_FOR_REVIEW or is_held(entry))
                else {}
            ),
            **(
                {"credential_scope": entry["wake"]["credential_scope"]}
                if entry["wake"].get("credential_scope")
                else {}
            ),
        }

    def test_answer(self, wake: Wake) -> dict[str, Any]:
        """A test wake's answer:  `test`, `wake_id`, `receipt_id`, `picked`, `picked_letter`,
        `picked_generation`, `session_id`, `reason`, `candidates`, `link_note`, `delivered`,
        `letter_other_seat`.  It delivers nothing and reserves nothing."""
        pick = self.pick(
            wake, host=self._host(), consult=False, timeout=TEST_REGISTRY_TIMEOUT, dry=True
        )
        answer = self._receipt(
            {"wake": asdict(wake), "receipt_id": secrets.token_hex(8), "attempts": 0},
            pick,
            status="test",
            delivered=False,
            result=None,
        )
        answer["test"] = True
        self._append_log(answer)
        return answer

    def receipt(self, wake_id: str) -> dict[str, Any] | None:
        """A wake's record:  the final receipt, or its accepted state while it is pending."""
        with self._cond:
            record = _read_json(self._done(wake_id))
            if isinstance(record, dict):
                return record
            entry = self._entries.get(wake_id)
            return self._accepted(entry) if entry is not None else None

    # ---- the workers ------------------------------------------------------------------------

    def start(self) -> None:
        """Make this seat's state folder, replay what a restart left pending, then start the
        workers.  The folder is made here, not at the first write:  the guarded upgrade counts a
        served seat's folder, so a seat that has had no wake yet must still have one (AFC-1096)."""
        private_dir(self.state)
        self.replay()
        with self._cond:
            if self._stopping:
                return  # a shutdown in progress must not start workers
            for _ in range(int(self.config["workers"])):
                self._add_worker()

    def _add_worker(self) -> None:
        thread = threading.Thread(target=self._loop, daemon=True)
        thread.start()
        self._threads.append(thread)

    def _give_up_slot(self) -> None:
        """A delivery may run for many minutes and must not cost another chat a worker, so this
        thread's place in the pool goes to a fresh one, and this thread ends once its wake is
        settled.  One delivery per chat and `max_deliveries` bound what that can start."""
        current = threading.current_thread()
        with self._cond:
            if self._stopping or current not in self._threads:
                return  # no new work is wanted, or this is `run_once` on a caller's own thread
            self._threads = [thread for thread in self._threads if thread.is_alive()]
            try:
                self._add_worker()
            except RuntimeError:
                return  # no thread to be had:  this worker just stays busy, as it would have
            self._retiring.add(current)

    def stop(self, wait: float = 5.0) -> bool:
        """Claim nothing more and wait up to `wait` seconds in all for running deliveries.  Answers
        whether every worker finished."""
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        deadline = time.monotonic() + wait
        for thread in self._threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return not any(thread.is_alive() for thread in self._threads)

    def replay(self) -> int:
        """Load every pending file.  One with a final receipt finished just before a crash, so it
        is only removed.  One that is not a whole entry stays on disk, set aside and named on
        stderr, and is never run.  One still marked in flight may have run its turn, so it is
        settled as interrupted and only its receipt is left to write, unless it is a rider whose
        turn provably did not carry it (`_ride_released`):  that one is plain again."""
        self._prune()
        folder = self.state / "pending"
        loaded = 0
        with self._cond:
            found: dict[str, dict[str, Any]] = {}
            for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
                wake_id = path.name[: -len(".json")]
                if self._done(wake_id).exists():
                    path.unlink(missing_ok=True)
                    continue
                entry = _read_json(path)
                if not _loadable(entry, wake_id):
                    self._log("pending-unreadable", wake_id)
                    continue
                found[wake_id] = entry
            # Decided on the files as they were found, before any of them is changed below.
            released = {wake_id for wake_id, e in found.items() if self._ride_released(e, found)}
            for wake_id, entry in found.items():
                entry["wake"] = stored_wake(Wake(**entry["wake"]))
                entry["replayed"] = True
                entry["next_at"] = 0.0
                if wake_id in released:
                    self._log("ride-released", wake_id)
                    entry["attempts"] = max(0, entry["attempts"] - 1)
                    entry.pop("in_flight", None)
                if not entry.get("in_flight") and entry.get("receipt") is None:
                    # A turn mark with no in-flight mark ran nothing:  the wake is plain again.
                    entry.pop("turn", None)
                    entry.pop("ride", None)
                if entry.get("in_flight") and entry.get("receipt") is None:
                    self._log(INTERRUPTED, wake_id)
                    entry["receipt"] = self._interrupted(entry)
                self._entries[wake_id] = entry
                loaded += 1
            self._cond.notify_all()
        return loaded

    def _ride_released(self, entry: Mapping[str, Any], found: Mapping[str, Any]) -> bool:
        """Whether a rider still marked in flight provably was not carried by its turn, read from
        its head:  the head's pending file holds no manifest of that turn (it was never
        committed, or its try came back with nothing run and the head was retried), or the
        head's settled receipt of that turn lists what it carried and this rider is not in it.
        Anything less certain (the head's file set aside, gone with no receipt, or a turn still
        in flight) is no proof, and the rider is closed as interrupted."""
        ride = entry.get("ride")
        if not isinstance(ride, dict) or not entry.get("in_flight"):
            return False
        if entry.get("receipt") is not None:
            return False
        turn_id, head_id = ride["turn"], ride["head"]
        if not TURN_ID_RE.fullmatch(turn_id) or not WAKE_ID_RE.fullmatch(head_id):
            return False
        wake_id = entry["wake"]["wake_id"]
        head = found.get(head_id)
        if head is not None:
            turn = head.get("turn")
            if not isinstance(turn, dict) or turn.get("id") != turn_id:
                return True  # no manifest of this turn:  it never reached `deliver_turn`
            record = head.get("receipt")
            if record is None and not head.get("in_flight"):
                return True  # a manifest with no in-flight mark ran nothing (`replay`)
        elif self._pending(head_id).exists():
            return False  # the head's file is there and could not be read
        else:
            record = _read_json(self._done(head_id))
            if not isinstance(record, dict):
                return False  # no head and no receipt:  nothing says what the turn did
        if not isinstance(record, dict):
            return False  # the head's turn is still in flight
        told = record.get("turn")
        if not isinstance(told, dict) or told.get("id") != turn_id:
            return True  # the head was settled by another try:  this turn ran nothing
        carried = told.get("carried")
        return isinstance(carried, list) and wake_id not in carried

    def _interrupted(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """The final receipt of a wake that may have run its turn:  dead, and delivered unknown.
        A member of a turn is `unknown` instead (module docstring, Turns):  the head and every
        rider alike, since none can tell what the turn carried."""
        record = entry.get("pick")
        pick = _pick_from(record) if record else Pick(reason=INTERRUPTED)
        result = Delivery("failed", code=INTERRUPTED)
        status = "unknown" if entry.get("turn") or entry.get("ride") else "dead"
        return self._receipt(entry, pick, status=status, delivered=None, result=result)

    def _prune(self) -> None:
        folder = self.state / "done"
        cutoff = self.clock() - DONE_KEEP_SECONDS
        for path in folder.glob("*.json") if folder.is_dir() else []:
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                pass

    def _claim(self) -> dict[str, Any] | None:
        """The oldest wake that can run now, under the lock.  A wake behind one that is running or
        waiting for the same chat stays behind it, so one chat's wakes run in the order they came.
        A wake whose outcome is settled has only its receipt left, and holds nobody up."""
        now = self.clock()
        blocked: set[str] = set(self._active)
        blocked.update(_session_of(e) for e in self._entries.values() if e.get("running"))
        full = self._full()
        picking = False  # an earlier wake still being picked may turn out to want the same chat
        for entry in sorted(self._entries.values(), key=_order):
            if entry.get("running"):
                picking = picking or entry["pick"] is None
                continue
            session = "" if entry.get("receipt") is not None else _session_of(entry)
            if session and (picking or full or session in blocked):
                if not self._expired_behind(entry, now):
                    continue
                # AFC-977:  a wake queued behind another past its own age is claimed anyway, and
                # `_process` ends it, so no queue waits forever behind a chat that never frees.
                entry["running"] = True
                return entry
            if entry["next_at"] > now:
                if session:
                    blocked.add(session)
                continue
            entry["running"] = True
            return entry
        return None

    def _expired_behind(self, entry: Mapping[str, Any], now: float) -> bool:
        """Whether a wake held behind another for its chat is past `max_age_seconds`, and so can
        only end:  not paused itself, due, and not in flight or riding a turn."""
        return (
            entry["next_at"] <= now
            and not self._paused(entry)
            and not any(mark in entry for mark in ("in_flight", "ride", "turn"))
            and getattr(self.config, "confirmed", True)
            and self._active_age(entry, now) >= int(self.config["max_age_seconds"])
        )

    def _full(self) -> bool:
        """Whether as many deliveries are running as may run at once."""
        return len(self._active) >= int(self.config["max_deliveries"])

    def _behind(self, entry: Mapping[str, Any], session: str) -> bool:
        """Whether an earlier unsettled wake wants this chat, or is being picked and may."""
        mine = _order(entry)
        for other in self._entries.values():
            if other is entry or other.get("receipt") is not None or _order(other) >= mine:
                continue
            if _session_of(other) == session or (other.get("running") and other["pick"] is None):
                return True
        return False

    def _loop(self) -> None:
        while True:
            try:
                with self._cond:
                    current = threading.current_thread()
                    if self._stopping or current in self._retiring:
                        self._retiring.discard(current)
                        return
                    # Take requests first (AFC-1071), so a busy queue cannot starve them:  one
                    # look at the folder a second for the whole pool, outside the lock.
                    takes = self._takes_due()
                    entry = None if takes else self._claim()
                    if entry is None and not takes:
                        self._cond.wait(timeout=1.0)
                        continue
                if entry is None:
                    self.serve_takes()
                    continue
                self._run(entry)
            except Exception as exc:  # noqa: BLE001 - a dead worker would still look healthy
                self._log("worker-loop-error-%s" % type(exc).__name__, "-")
                time.sleep(1.0)

    def run_once(self) -> bool:
        """Run one claimable wake on this thread, or answer False.  The workers' body, for tests."""
        with self._cond:
            entry = self._claim()
        if entry is None:
            return False
        self._run(entry)
        return True

    def _run(self, entry: dict[str, Any]) -> None:
        try:
            self._process(entry)
        except Exception as exc:  # noqa: BLE001 - one bad wake must not take a worker with it
            code = "worker-error-%s" % type(exc).__name__
            self._log(code, entry["wake"]["wake_id"])
            try:
                if entry.get("in_flight") and entry.get("receipt") is None:
                    # The delivery may have run, and its outcome was lost:  never run it again.
                    entry["receipt"] = self._interrupted(entry)
                    entry.pop("in_flight", None)
                    self._save(entry)
                    self._write_receipt(entry)
                else:
                    self._retry(entry, counted=True, code=code)
            except Exception as again:  # noqa: BLE001 - it stays claimed, so it cannot run twice
                self._log("worker-error-%s" % type(again).__name__, entry["wake"]["wake_id"])

    def _process(self, entry: dict[str, Any]) -> None:
        if entry.get("receipt") is not None:
            self._write_receipt(entry)  # already settled:  only its receipt is outstanding
            return
        if not getattr(self.config, "confirmed", True):
            # Before the pick, so a pick is never kept across an outage and delivered stale, and
            # before the age check (AFC-977):  a replay under settings nobody has read yet ages
            # nothing and ends nothing, because the age limit it would judge by is not known.
            kept = _pick_from(entry["pick"]) if entry["pick"] else None
            waiting = Delivery("busy", code=UNCONFIRMED)
            self._retry(entry, counted=False, code=UNCONFIRMED, pick=kept, result=waiting)
            return
        if not self._paused(entry) and self._active_age(entry, self.clock()) >= int(
            self.config["max_age_seconds"]
        ):
            # Only available time ages a wake. A discerned outage or an occupied chat pauses it.
            # A parked one ends `unknown` (`_finish`).
            old = _pick_from(entry["pick"]) if entry["pick"] else Pick(reason=EXPIRED)
            result = Delivery("failed", code=EXPIRED)
            self._finish(entry, old, status="dead", delivered=False, result=result)
            return
        wake = Wake(**entry["wake"])
        # One host for this wake:  the exclusion and the delivery of it name the same one,
        # even when the setting changes between the pick and the delivery (One Host).
        host = str(entry.get("host") or "")
        # A previous release may have saved an unreachable pick, or the head may
        # have just proved its chat unusable while followers waited.  Apply the
        # normal rules again only to unsent followers.  Preserve explicit addresses
        # and anything a last mile could already have received.
        if entry["pick"] and not entry["attempts"] and not entry.get("parked"):
            saved = _pick_from(entry["pick"])
            if saved.target is not None:
                no_route = host and not has_route(
                    saved.target.host, host, self.platform.cloud_hosts
                )
                if no_route and (
                    saved.picked == "assigned" or saved.picked in REJECTED_TARGET_PICK_KINDS
                ):
                    # Check the actual pick.  An unmatched letter can fall through
                    # to an inferred chat.  A manual assignment stays on the entry
                    # and is checked against its own live registry row.
                    entry["pick"] = None
                elif not self._addressed(wake, saved):
                    key = _binding_key(saved.target)
                    if key in self._skipped_chats() or key in self._remembered_ineligible():
                        entry["pick"] = None
        if entry["pick"] is None:
            host = self._host()
            entry["host"] = host
            rejected = entry.get("rejected_targets", [])
            pick = self.pick(wake, host=host, consult=not rejected, rejected_targets=rejected)
            if pick.retry:
                if pick.reason == REGISTRY_UNAVAILABLE:
                    # A registry that cannot be read is an outage, not a failed delivery.
                    self._retry_outage(entry, pick=pick)
                    return
                if pick.reason == HELD_FOR_REVIEW:
                    # An unmatched wake waits for a person, not in a default inbox (AFC-988).
                    self._hold_for_review(entry, pick=pick)
                    return
                ceiling = [
                    b["code"]
                    for b in rejected
                    if isinstance(b, Mapping) and b.get("code") in CEILING_CODES
                ]
                if pick.reason == "no-live-session" and ceiling:
                    # AFC-977:  it waited out the ceiling on a chat and no other chat is left, so
                    # it ends now with the ceiling's code, not after retries that say nobody was
                    # live.
                    final = Delivery("failed", code=ceiling[-1])
                    self._finish(entry, pick, status="dead", delivered=False, result=final)
                    return
                self._retry(
                    entry,
                    counted=True,
                    code=pick.reason,
                    pick=pick,
                    result=Delivery("failed", code=pick.reason, note=pick.note),
                )
                return
            if entry.get("waiting_code") == HELD_FOR_REVIEW and pick.target is not None:
                # The wake may queue behind another for this chat.  End the routing
                # hold now so it cannot be taken again while waiting its turn.
                self._close_wait(entry, self.clock())
                entry.pop("held_reason", None)
            entry["pick"] = asdict(pick)
            if pick.target is not None:
                entry.pop("left_chat", None)  # it has a chat again
                entry.pop("was_held", None)
            self._save(entry)
        pick = _pick_from(entry["pick"])
        if pick.target is None:
            self._finish(entry, pick, status="held", delivered=False, result=None)
            return
        if not self.config["delivery_enabled"]:
            held = replace(pick, reason="delivery-disabled")
            self._finish(entry, held, status="held", delivered=False, result=None)
            return
        session = pick.target.session_id
        with self._cond:
            head = self._sign_in_head(entry, session)
            waits = head is None and (
                self._stopping
                or self._full()
                or session in self._active
                or self._behind(entry, session)
            )
            if waits:
                # Shutting down, at the cap, or another wake has this chat first:  go back with the
                # pick recorded, using no attempt.  Its place in the order is kept by `_claim`.
                entry["running"] = False
                self._cond.notify_all()
            elif head is not None:
                # An earlier wake for this chat waits for its host's sign-in (AFC-1115):  this one
                # waits behind it the same way, named, with its age paused, so it cannot expire
                # there.  Under the same lock as the look-up (the lock is re-entrant), so the head
                # cannot change between them.
                self._hold_behind_sign_in(entry, pick, head)
                return
            else:
                self._active.add(session)
        if waits:
            try:
                self._park_queued(session)  # the wake ahead may be parked:  join it now
            except Exception as exc:  # noqa: BLE001 - never a failed try of this released wake
                self._log("park-behind-error-" + type(exc).__name__, wake.wake_id)
            return
        # The chat stays held until the outcome is settled, so a later wake cannot start between
        # this delivery ending and its result being recorded.
        try:
            stale, stale_note, stale_answer = self._stale(pick.target, wake, pick.picked)
            if stale == RELEASED:
                self._released(entry, pick, wake)
                return
            if stale:
                if stale == REGISTRY_UNAVAILABLE:
                    # The check before delivery could not read the registry:  an outage.
                    self._retry_outage(entry, pick=pick)
                    return
                self._retry(
                    entry,
                    counted=True,
                    code=stale,
                    pick=pick,
                    result=Delivery("failed", code=stale, note=stale_note),
                )
                return
            if entry.get("held_reason") == HELD_SIGN_IN:
                if self._lapsed(entry):
                    # AFC-1140:  past the wake window a probe would release it by itself, so it
                    # waits for a person now, with no chat, and holds no later wake behind it.
                    for mark in ("held_reason", "sign_in_host", "sign_in_refusals"):
                        entry.pop(mark, None)
                    entry["pick"] = None
                    self._hold_for_review(entry)
                    return
                # Tried again (AFC-1115):  no longer waiting for the sign-in, whatever this answers.
                entry.pop("held_reason", None)
                entry.pop("sign_in_host", None)
            if self._turn_cap() >= 2 and not (entry.get("busy_seen") or entry.get("parked")):
                # A platform that takes turns:  the riders this idle turn may carry, marked on
                # disk before the head's commit (module docstring, Turns).  None, or a head
                # whose chat has answered it busy, and the wake goes alone, exactly as below.
                turn_id = "t-" + secrets.token_hex(8)
                riders = self._board(
                    self._gather(entry, pick, turn_id, stale_answer), wake.wake_id, turn_id
                )
                if riders:
                    self._deliver_turn(entry, pick, wake, riders, turn_id)
                    return
            entry["attempts"] += 1
            entry["in_flight"] = True
            if not self._save(entry):
                # Without the durable mark a crash would run this again, so it does not start.
                entry["attempts"] -= 1
                entry.pop("in_flight", None)
                waiting = Delivery("busy", code="in-flight-mark-failed")
                self._retry(entry, counted=False, code=waiting.code, pick=pick, result=waiting)
                return
            told = replace(wake, picked=pick.picked, reason=pick.reason, link_note=pick.link_note)
            self._give_up_slot()
            try:
                result = self.platform.deliver(pick.target, told, host)
            except Exception as exc:  # noqa: BLE001 - a platform's failure is a failed try
                result = Delivery("failed", code="deliver-error-%s" % type(exc).__name__)
            self._route_answered(result)
            self._settle(entry, pick, result)
        finally:
            try:
                self._park_behind(entry)
            except Exception as exc:  # noqa: BLE001 - the queued wakes wait as before
                self._log("park-behind-error-" + type(exc).__name__, wake.wake_id)
            with self._cond:
                self._active.discard(session)
                self._cond.notify_all()

    def _address(self, target: Target, wake: Wake | None) -> dict[str, Any]:
        """The registry address this wake is read by, kept from its pick to its delivery.

        A wake that named a generation is read by that generation alone, so it can never fall
        through to another chat.  An explicit bare pair is read by the pair:  a pair that moved
        to a new generation reads as released, and a pair that now names two live chats reads as
        ambiguous.  A letterless wake (or a reply-linked wake after pick) is read by the picked
        target's generation so a shared pair does not become ambiguous at delivery time."""
        address: dict[str, Any] = {"platform": self.platform.platform, "letter": target.letter}
        if wake is not None and wake.generation is not None and wake.letter == target.letter:
            address["generation"] = wake.generation
        elif (
            wake is not None
            and wake.letter == target.letter
            and wake.generation is None
            and wake.linked_by != "reply"
        ):
            pass
        elif type(target.generation) is int and target.generation > 0:
            address["generation"] = target.generation
        return address

    def _stale(
        self, target: Target, wake: Wake | None = None, picked: str = ""
    ) -> tuple[str, str, Mapping[str, Any] | None]:
        """The reason this chat must not be delivered to, and the note that says why.

        The reason is empty when the registry still has this letter on this session at the
        generation picked, else `RELEASED` when it says so, `AMBIGUOUS_LETTER` when the pair
        names more than one live chat, or the code of a bounded retry when it cannot be read or
        its row cannot be read as a chat of this seat.  None of those is a yes or a no.  The
        note names the variable that is missing, when the registry named one, so the receipt of
        the failure says what to fix.  The registry read itself is the third element, so a turn
        gathered right after re-verifies every rider's attested constraints against this same
        read instead of asking the registry again."""
        answer = registry_read(
            self.env,
            "resolve",
            self._address(target, wake),
            timeout=REGISTRY_TIMEOUT,
        )
        if not isinstance(answer, Mapping) or "error" in answer:
            note = registry_note(answer.get("error")) if isinstance(answer, Mapping) else ""
            return registry_trouble(answer), note, None
        if answer.get("ambiguous") is True:
            # The pair names more than one live chat:  that proves no release, and it names no
            # chat this wake can go to, so the wake keeps its bounded attempts and waits.
            return AMBIGUOUS_LETTER, "", None
        if dormant_unread(answer):
            # An outage for the one kind of wake that may reach a swept chat, which keeps every
            # attempt;  any other was released by the miss itself.
            return (
                (REGISTRY_UNAVAILABLE if _names_dormant(wake, picked, target) else RELEASED),
                "",
                None,
            )
        held = holds(answer, target, self.platform.seat, self.platform.target_re)
        if held is None:
            return UNREADABLE_ROW, "", None
        if not held:
            return RELEASED, "", None
        if dormant_row(answer) is not None and not _names_dormant(wake, picked, target):
            # AFC-1097:  only a wake that named this chat's letter may wake it while it is
            # dormant.  A chat a topic, an issue or recency picked while it was live, and the
            # sweep closed since, is released, so that wake is picked again among live chats.
            return RELEASED, "", None
        if (
            wake is not None
            and wake.require_pr
            and not _pr_bound(answer, wake.require_pr, target.generation)
        ):
            # Delivery-time recheck:  the binding present at pick is gone (or
            # its generation stamp went stale).  Do not deliver on a pick the
            # registry no longer supports;  a bounded retry re-reads it.
            return "required-pr-unbound", "", None
        return "", "", answer

    def _released(self, entry: dict[str, Any], pick: Pick, wake: Wake) -> None:
        """The picked chat is gone or re-registered, and nothing was delivered.  A wake addressed
        to a letter ends here.  Any other goes back through the pick, a bounded number of times so
        a registry whose two reads disagree cannot spin a worker.  A wake its chat's side holds
        (`parked`) ends here too, never moved:  that side may still run it (`_finish` says
        `unknown`).  The chat it left is kept on the wake (`left_chat`), so the pick does not
        infer another chat for one older than the wake window (AFC-1139, `_stranded`)."""
        if entry.get("parked"):
            result = Delivery("refused", code=RELEASED)
            self._finish(entry, pick, status="dead", delivered=False, result=result)
            return
        entry["repicks"] = entry.get("repicks", 0) + 1
        if wake.letter or entry["repicks"] > int(self.config["max_attempts"]):
            result = Delivery("refused", code=RELEASED)
            self._finish(entry, pick, status="dead", delivered=False, result=result)
            return
        if pick.target is not None:
            entry["left_chat"] = pick.target.session_id
        entry["pick"] = None
        # The next chat starts its own wait (AFC-977):  nothing the old one did counts for it.
        self._close_wait(entry, self.clock())
        entry["occupied_wait_seconds"] = 0.0
        entry.pop("busy_tries", None)
        self._save(entry)
        with self._cond:
            entry["running"] = False
            self._cond.notify_all()

    def _settle(self, entry: dict[str, Any], pick: Pick, result: Delivery) -> None:
        wake = Wake(**entry["wake"])
        outcome = result.outcome if result.outcome in OUTCOMES else "failed"
        if result.code == REGISTRY_UNAVAILABLE and outcome not in ("unknown", "refused"):
            # A registry that cannot be read is an outage, not a failed delivery, whichever
            # platform answered it:  it spends none of the wake's attempts.  An `unknown`
            # answer stays final, because the delivery may have run and nobody can tell.
            self._retry_outage(entry, result=result, pick=pick)
            return
        if not (outcome == "refused" and result.code in self.target_ineligible):
            # The chat answered something else, so it is not remembered as ineligible (AFC-977).
            self._forget_ineligible(pick.target)
        if outcome in ("sent", "completed"):
            self._took_a_wake(pick.target)
            # A hand-over with no proof is recorded as unknown (null), never as delivered.
            delivered = True if outcome == "completed" or result.ack == "confirmed" else None
            self._finish(entry, pick, status="delivered", delivered=delivered, result=result)
        elif outcome == "refused":
            if result.code in SKIPPED_TARGET_SECONDS and pick.target:
                self._skip_chat(pick.target, result.code)
            delivered = False if result.code in self.never_ran else None
            if delivered is False and result.code in self.target_ineligible and pick.target:
                # The chat can never take a wake (AFC-977):  later unaddressed wakes skip it, and
                # no topic stays bound to it (AFC-1115).
                self._remember_ineligible(pick.target, result.code)
                self._unbind_chat(pick.target)
            if delivered is False and self._repick_ineligible_target(entry, pick, wake, result):
                return
            self._finish(entry, pick, status="dead", delivered=delivered, result=result)
        elif outcome == "failed":
            if result.code == REPLY_RATE_LIMITED and self._wait_for_limit(entry, pick, result):
                return
            if result.code == REPLY_AUTH_FAILED and pick.target is not None:
                self._hold_for_sign_in(entry, pick)
                return
            self._retry(entry, counted=True, code=result.code or "failed", pick=pick, result=result)
        elif outcome == "unknown":
            # The delivery may have run the wake and nobody can tell:  it is not recorded as
            # delivered, and it is not retried, because a retry could run the turn twice.  The
            # receipt keeps it visible, so an operator can see what is not settled.
            self._finish(entry, pick, status="unknown", delivered=None, result=result)
        else:
            held = result is not None and result.code in ("chat-live", "chat-live-parked")
            if outcome == "busy" and held and self._turn_cap() >= 2:
                # Its chat is in a live turn:  this wake goes alone from now on, so no rider is
                # marked for every try until the chat lets go (module docstring, Turns).  Only a
                # held chat counts:  a transient busy may clear, but a parked wake must also go
                # alone, because the hook may already have handed it over and batching it into a
                # later turn would run it again.
                entry["busy_seen"] = True
            if outcome == "busy" and result.code in self.parked:
                # The chat's hook holds this wake for its next prompt (AFC-977):  from now on it
                # may run whatever the router does, so it is never moved to another chat.
                entry["parked"] = True
            # The ceiling (AFC-977):  every busy answer but an outage counts toward it.  An
            # occupied chat pauses the age, so the ceiling is what ends a wait on one, for every
            # wake.  Any other busy answer ages the wake, so an addressed wake waits out its age
            # as before, and only an unaddressed one moves on at the ceiling.
            occupied = result.code in self.occupied
            if (
                outcome == "busy"
                and result.code not in OUTAGE_CODES
                and (occupied or not self._addressed(wake, pick))
                and self._occupied_total(entry, self.clock())
                >= int(self.config["busy_ceiling_seconds"])
            ):
                self._busy_ceiling(entry, pick, wake, result)
                return
            self._retry(entry, counted=False, code=result.code or outcome, pick=pick, result=result)

    def _repick_ineligible_target(
        self, entry: dict[str, Any], pick: Pick, wake: Wake, result: Delivery
    ) -> bool:
        """Durably exclude one proven never-run, ineligible binding and repick an unaddressed wake.

        The current and next deliveries both consume the existing attempt budget.  The rejection
        is written before clearing the pick or in-flight mark, so replay cannot select the same
        target after a crash.  A failed write settles this refusal instead of risking a repeat.
        """
        if (
            result.outcome != "refused"
            or result.code not in self.target_ineligible
            or result.code not in self.never_ran
            or pick.target is None
            or entry.get("parked")  # its chat's side may still run it:  never moved
            or self._addressed(wake, pick)
        ):
            return False

        rejected = entry.setdefault("rejected_targets", [])
        if not isinstance(rejected, list) or len(rejected) >= MAX_REJECTED_TARGETS:
            return False
        binding = _target_binding(pick.target, result.code)
        if any(_same_target_binding(pick.target, prior) for prior in rejected):
            return False
        if not _valid_rejected_binding(binding, self.target_ineligible):
            return False

        # AFC-977:  the codes are the router's and the platform's own (`target_ineligible`), and
        # the next pick runs at once, with no backoff (`_retry`, ineligible_target).
        repicks = int(entry.get("repicks", 0)) + 1
        entry["rejected_targets"] = [*rejected, binding]
        entry["repicks"] = repicks
        entry["pick"] = None
        # The wait on the old chat closes first, so none of it is counted for the next one.
        self._close_wait(entry, self.clock())
        entry["occupied_wait_seconds"] = 0.0
        entry.pop("busy_tries", None)
        entry.pop("in_flight", None)
        self._retry(
            entry,
            counted=True,
            code=result.code,
            pick=pick,
            result=result,
            ineligible_target=True,
        )
        return True

    def _retry_outage(
        self,
        entry: dict[str, Any],
        result: Delivery | None = None,
        pick: Pick | None = None,
    ) -> None:
        """Requeue a wake whose registry could not be read.

        An outage is not a failed delivery:  it spends none of the wake's five attempts, so a
        registry that is down for twenty minutes cannot kill a wake it would have carried.
        The wait grows like a failed delivery's backoff, because an outage may last hours and
        every try costs a call to a service that is down.  It counts the outages in a row:  any
        other answer starts it over (`_retry`), so a wake that met an outage last week does not
        wait fifteen minutes for one dropped read today (AFC-1071).  An outage pauses the wake's age
        (OUTAGE_CODES, AFC-977) and never counts toward the busy ceiling, so nothing but the
        registry coming back ends this wait:  the wake is the router's to deliver, not the chat's
        to refuse.

        `result` is the answer that said so, when there is one:  the platform's own delivery
        answer keeps its route and its note.  The answer this builds for itself is the outage
        answer, never a failure:  a wake that ends while the registry is down says the registry
        was down, and does not blame malformed data."""
        # A platform's own registry check can fail on a different host.  Keep
        # diagnostics finite and independent of all remote notes and error text.
        stage = "recheck" if pick and pick.target else "pick"
        if result is not None:
            stage = "delivery"
        self._log(f"{REGISTRY_UNAVAILABLE}:{stage}", entry["wake"]["wake_id"])
        outages = int(entry.get("outages", 0)) + 1
        entry["outages"] = outages
        backoff = self.config["retry_backoff"]
        self._retry(
            entry,
            counted=False,
            code=REGISTRY_UNAVAILABLE,
            pick=pick,
            result=result or registry_outage(),
            wait=backoff[min(outages - 1, len(backoff) - 1)],
        )

    def _wait_for_limit(self, entry: dict[str, Any], pick: Pick, result: Delivery) -> bool:
        """Requeue a try whose first reply hit the model's rate or usage limit, to run after the
        limit resets (AFC-1115, RATE_LIMIT_*), and answer True;  or answer False when this wake has
        already waited RATE_LIMIT_MAX_WAIT_SECONDS on limits, so the try counts as a failed one.

        A limit is the account's, not the wake's:  five tries spent in an hour against a limit
        that resets in five hours end a wake nobody read.  So this spends no attempt and pauses
        the age (`pause_codes`), and only the bound ends it.  The wait is the reset the platform
        read from the error (`limit_reset`, on the note) when that is still ahead, else the next
        step of RATE_LIMIT_BACKOFF_SECONDS.  The chat already holds the prompt, so the next try
        sends the platform's retry line, never the prompt again."""
        now = self.clock()
        spent = entry.get("limit_wait_seconds", 0.0)
        spent = float(spent) if type(spent) in (int, float) and spent >= 0 else 0.0
        left = RATE_LIMIT_MAX_WAIT_SECONDS - spent
        if left <= 0:
            return False
        limits = entry.get("limits", 0)
        limits = int(limits) if type(limits) is int and limits >= 0 else 0
        reset = limit_reset(result.note)
        if reset is not None and reset > now:
            wait = reset - now + RATE_LIMIT_SLACK_SECONDS
        else:
            wait = float(
                RATE_LIMIT_BACKOFF_SECONDS[min(limits, len(RATE_LIMIT_BACKOFF_SECONDS) - 1)]
            )
        wait = min(max(wait, float(RATE_LIMIT_MIN_WAIT_SECONDS)), left)
        entry["limits"] = limits + 1
        entry["limit_wait_seconds"] = spent + wait
        self._log(REPLY_RATE_LIMITED, entry["wake"]["wake_id"])
        # `unreachable`, not `failed`:  a wait, so `_retry` times it, and REPLY_RATE_LIMITED is a
        # pause code, so the wait is taken off the age.  It is not `busy`:  no ceiling applies.
        waiting = Delivery("unreachable", result.route, code=REPLY_RATE_LIMITED, note=result.note)
        self._retry(
            entry, counted=False, code=REPLY_RATE_LIMITED, pick=pick, result=waiting, wait=wait
        )
        return True

    def _hold_for_sign_in(self, entry: dict[str, Any], pick: Pick) -> None:
        """Hold a wake whose first reply was refused for the model's sign-in (AFC-1115, SIGN_IN_*).

        A held wake (HELD_FOR_REVIEW, reason HELD_SIGN_IN, with the chat's host):  it spends no
        attempt, its age is paused, its pick is kept, and the held listing and the doctor name
        the host.  It is tried again at the next probe step, or at once with a new pick when another
        chat takes it (`take_held`);  a person's post in its topic does not restart it, since the
        chat cannot answer until its host is signed in.  Past the wake window the probe does not
        run unless a person released the wake (AFC-1140, `_lapsed`):  it becomes a plain hold."""
        refusals = entry.get("sign_in_refusals", 0)
        refusals = (refusals if type(refusals) is int and refusals >= 0 else 0) + 1
        entry["sign_in_refusals"] = refusals
        entry["held_reason"] = HELD_SIGN_IN
        entry["sign_in_host"] = (pick.target.host if pick.target is not None else "") or "unknown"
        self._log(HELD_FOR_REVIEW + ":" + HELD_SIGN_IN, entry["wake"]["wake_id"])
        steps = min(refusals - 1, 16)
        wait = float(min(SIGN_IN_PROBE_SECONDS * 2**steps, SIGN_IN_PROBE_MAX_SECONDS))
        self._retry(
            entry,
            counted=False,
            code=HELD_FOR_REVIEW,
            pick=pick,
            result=Delivery("unreachable", code=HELD_FOR_REVIEW, note=HELD_SIGN_IN),
            wait=wait,
        )

    def _sign_in_head(self, entry: Mapping[str, Any], session: str) -> Mapping[str, Any] | None:
        """An earlier unsettled wake for this chat held for its host's sign-in, or None.  Under
        the lock."""
        mine = _order(entry)
        for other in self._entries.values():
            if other is entry or other.get("receipt") is not None or _order(other) >= mine:
                continue
            if _session_of(other) == session and other.get("held_reason") == HELD_SIGN_IN:
                return other
        return None

    def _hold_behind_sign_in(
        self, entry: dict[str, Any], pick: Pick, head: Mapping[str, Any]
    ) -> None:
        """Hold a wake behind its chat's sign-in hold (AFC-1115):  no attempt, age paused, tried
        again with the head's next try, right behind it."""
        entry["held_reason"] = HELD_SIGN_IN
        entry["sign_in_host"] = str(head.get("sign_in_host") or "unknown")
        self._log(HELD_FOR_REVIEW + ":" + HELD_SIGN_IN, entry["wake"]["wake_id"])
        due = head.get("next_at")
        now = self.clock()
        # Due with the head:  it is ordered first, so it goes first and this one follows it.
        wait = float(due) - now if type(due) in (int, float) and due > now else 60.0
        self._retry(
            entry,
            counted=False,
            code=HELD_FOR_REVIEW,
            pick=pick,
            result=Delivery("unreachable", code=HELD_FOR_REVIEW, note=HELD_SIGN_IN),
            wait=wait,
        )

    def _hold_for_review(self, entry: dict[str, Any], pick: Pick | None = None) -> None:
        """Requeue a wake the rules could not route, and wait for someone to route it.

        An unmatched wake is not a failed delivery (owner, Dec 10, 2026:  "Keep unmatched wakes
        in a held queue until someone assigns them"):  it spends none of the wake's attempts and
        its age is paused, so it waits in the queue, named `held-for-review`, until a person
        routes it, a topic binding names its chat (inside the wake window only, AFC-1140), or the
        router stops.  It is never delivered to a default inbox.

        The delivery it records says "unreachable" because no chat could be reached for it:  no
        chat was ever picked.  The code is what names the wait, and the wake's own answer carries
        it, so nothing reports the hold as an unreachable chat.
        """
        why = pick.note if pick is not None and pick.note in HELD_REASONS else ""
        self._log(HELD_FOR_REVIEW + (":" + why if why else ""), entry["wake"]["wake_id"])
        if why:
            entry["held_reason"] = why  # listed with the held wake (`held_pointer`)
        else:
            entry.pop("held_reason", None)
        holds = int(entry.get("holds", 0)) + 1
        entry["holds"] = holds
        backoff = self.config["retry_backoff"]
        self._retry(
            entry,
            counted=False,
            code=HELD_FOR_REVIEW,
            pick=pick,
            result=Delivery("unreachable", code=HELD_FOR_REVIEW),
            wait=backoff[min(holds - 1, len(backoff) - 1)],
        )

    def _paused(self, entry: Mapping[str, Any]) -> bool:
        """Whether the wait under way pauses the wake's age:  an occupied chat or an outage."""
        since = entry.get("availability_since")
        return type(since) in (int, float) and entry.get("waiting_code") in self.pause_codes

    def _active_age(self, entry: Mapping[str, Any], now: float) -> float:
        """Age excluding durable, proven never-submitted waits on an occupied chat or an outage
        (`pause_codes`).  A wait recorded under any other code (a pending file from before
        AFC-977 included) is not taken off:  that time ages the wake."""
        waiting = entry.get("availability_since")
        ongoing = max(0.0, now - waiting) if self._paused(entry) else 0.0
        return max(
            0.0, now - entry["accepted_at"] - entry.get("availability_wait_seconds", 0.0) - ongoing
        )

    def _ceiling_wait(self, entry: Mapping[str, Any]) -> bool:
        """Whether the wait under way counts toward `busy_ceiling_seconds`:  a `busy` answer that
        is not an outage.  A pending file from before AFC-977 has no `waiting_busy`, so its wait
        counts when its code is an occupied one."""
        busy = entry.get("waiting_busy")
        return busy is True or (busy is None and entry.get("waiting_code") in self.occupied)

    def _occupied_total(self, entry: Mapping[str, Any], now: float) -> float:
        """How long this wake has waited on its picked chat's busy answers, the wait under way
        included:  what `busy_ceiling_seconds` bounds."""
        total = float(entry.get("occupied_wait_seconds", 0.0))
        since = entry.get("availability_since")
        if type(since) in (int, float) and self._ceiling_wait(entry):
            total += max(0.0, now - since)
        return total

    def _close_wait(self, entry: dict[str, Any], now: float) -> None:
        """End the wait under way:  its time is taken off the wake's age only when it was a pause
        (`pause_codes`), and counts toward the ceiling only when it was a busy answer."""
        ceiling = self._ceiling_wait(entry)
        since = entry.pop("availability_since", None)
        code = entry.pop("waiting_code", None)
        if code == HELD_FOR_REVIEW:
            entry["was_held"] = True  # AFC-1140, `_held_past_window`
        entry.pop("waiting_busy", None)
        if type(since) not in (int, float):
            return
        span = max(0.0, now - since)
        if code in self.pause_codes:
            entry["availability_wait_seconds"] = entry.get("availability_wait_seconds", 0.0) + span
        if ceiling:
            entry["occupied_wait_seconds"] = entry.get("occupied_wait_seconds", 0.0) + span

    def _addressed(self, wake: Wake, pick: Pick) -> bool:
        """Whether this wake names its chat (a letter, a reply, a session fragment, a required
        session or a session id), so it never moves to another one.

        A session-id fragment addresses a wake only when it named the chat picked, which is a
        `session-id` pick (outside REJECTED_TARGET_PICK_KINDS).  A fragment that named no live
        chat, such as a commit hash in the post, does not (AFC-1115:  P-BF-6 wakes with two
        commit hashes fell through to a topic-bound chat that could never take a wake, and died
        there instead of moving on)."""
        return bool(
            wake.letter
            or wake.linked_by == "reply"
            or pick.picked not in REJECTED_TARGET_PICK_KINDS
        )

    def _busy_ceiling(
        self, entry: dict[str, Any], pick: Pick, wake: Wake, result: Delivery | None
    ) -> None:
        """This wake waited `busy_ceiling_seconds` on one chat's busy answers.  An addressed wake
        ends dead with BUSY_CEILING;  an unaddressed one excludes that chat for this wake and is
        picked again at once, a bounded number of times.  A wake its chat's hook has parked
        (`parked`) may still run there, so it is never moved, and `_finish` says `unknown` for it.

        Only this wake ends:  the ones queued behind it never waited the ceiling (AFC-1121).  Those
        that can move are moved first, while this worker still owns the head:  once the head is
        released another worker may take it, and nothing here may touch it after that."""
        self._log(BUSY_CEILING, entry["wake"]["wake_id"])
        if pick.target is not None:
            self._move_followers(entry, pick.target.session_id)
        self._close_wait(entry, self.clock())
        if self._move_off(entry, pick, wake, BUSY_CEILING):
            self._retry(entry, counted=False, code=BUSY_CEILING, pick=pick, wait=0.0)
            return
        route = result.route if result is not None else ""
        final = Delivery("failed", route, code=BUSY_CEILING)
        self._finish(entry, pick, status="dead", delivered=False, result=final)

    def _move_off(
        self, entry: dict[str, Any], pick: Pick, wake: Wake, code: str = BUSY_CEILING
    ) -> bool:
        """Exclude the picked chat for this wake, as `code`, and clear its pick.  False when the
        wake is parked, addressed or out of re-picks, and so must end instead."""
        if pick.target is None or entry.get("parked") or self._addressed(wake, pick):
            return False
        rejected = entry.get("rejected_targets", [])
        repicks = int(entry.get("repicks", 0)) + 1
        if (
            not isinstance(rejected, list)
            or len(rejected) >= MAX_REJECTED_TARGETS
            or repicks > int(self.config["max_attempts"])
        ):
            return False
        entry["rejected_targets"] = [*rejected, _target_binding(pick.target, code)]
        entry["repicks"] = repicks
        entry["pick"] = None
        entry["occupied_wait_seconds"] = 0.0
        entry["busy_tries"] = 0
        return True

    def _move_followers(self, head: Mapping[str, Any], session: str) -> None:
        """Move the unaddressed wakes waiting behind a head that reached the ceiling on `session`
        to another chat, where one can take them.  Nothing here ends a wake (AFC-1121):  an
        addressed follower, a parked one, and one with no other chat to go to stay queued in
        order, and each gets its own try when the head is gone, under its own ceiling and age.  A
        wake running, in flight or riding a turn is left to settle itself.

        Each follower is claimed here and released by `_move_follower`, after which another
        worker may already hold it:  so only a follower whose move raised is put back here."""
        with self._cond:
            followers = [
                other
                for other in sorted(self._entries.values(), key=_order)
                if other is not head
                and other.get("receipt") is None
                and not other.get("running")
                and not any(mark in other for mark in ("in_flight", "ride", "turn", "parked"))
                and _session_of(other) == session
                and not self._addressed(Wake(**other["wake"]), _pick_from(other["pick"]))
            ]
            for other in followers:
                other["running"] = True  # claimed, so no worker takes it meanwhile
        for other in followers:
            try:
                self._move_follower(other)
            except Exception as exc:  # noqa: BLE001 - one follower must not strand the others
                code = "ceiling-follower-error-%s" % type(exc).__name__
                self._log(code, other["wake"]["wake_id"])
                with self._cond:
                    # It goes back to the queue, never stays claimed.
                    other["running"] = False
                    self._cond.notify_all()

    def _move_follower(self, entry: dict[str, Any]) -> None:
        """Move one claimed follower off the stuck chat if a dry pick finds it another, and
        release it either way.  The dry pick writes nothing, and a registry it cannot read finds
        no chat, so the follower stays where it is."""
        pick, wake = _pick_from(entry["pick"]), Wake(**entry["wake"])
        elsewhere = self.pick(
            wake,
            host=self._host(),
            consult=False,
            rejected_targets=[
                *entry.get("rejected_targets", []),
                _target_binding(pick.target, BUSY_CEILING_HEAD),
            ],
            dry=True,
        )
        if elsewhere.target is not None:
            self._close_wait(entry, self.clock())
            if self._move_off(entry, pick, wake, BUSY_CEILING_HEAD):
                self._retry(entry, counted=False, code=BUSY_CEILING_HEAD, pick=pick, wait=0.0)
                return
        with self._cond:
            entry["running"] = False
            self._cond.notify_all()

    def _retry(
        self,
        entry: dict[str, Any],
        *,
        counted: bool,
        code: str,
        pick: Pick | None = None,
        result: Delivery | None = None,
        wait: float | None = None,
        ineligible_target: bool = False,
    ) -> None:
        """Requeue a wake.

        `counted` says whether this try spends one of the wake's attempts:  a failed delivery
        does, and a dependency that is merely unavailable does not.  `wait` is for the caller
        that knows better than the defaults:  a counted retry uses the backoff."""
        entry.pop("turn", None)  # a try that is tried again carried nobody
        if code not in (REGISTRY_UNAVAILABLE, UNCONFIRMED):
            # The registry answered since, so the next outage is a new one (`_retry_outage`).
            entry.pop("outages", None)
        now = self.clock()
        # Only outcomes that prove nothing was submitted are waits;  unknown/refused/sent never
        # come here as one.  Every wait is timed from its first answer (AFC-977):  only an
        # occupied chat or an outage (`pause_codes`) takes its time off the deadline, and only a
        # `busy` answer that is not an outage counts it toward the ceiling (`waiting_busy`).
        waiting = not counted and result is not None and result.outcome in ("busy", "unreachable")
        pausing = waiting and code in self.pause_codes
        busy = waiting and result is not None and result.outcome == "busy"
        ceiling = busy and code not in OUTAGE_CODES
        # The busy backoff restarts when the chat's answer changes:  a new state is a new wait.
        same_code = entry.get("waiting_code") == code
        if not (
            waiting
            and same_code
            and "availability_since" in entry
            and entry.get("waiting_busy", False) is ceiling
        ):
            self._close_wait(entry, now)
            if waiting:
                entry["waiting_code"] = code
                entry["availability_since"] = now
                if ceiling:
                    entry["waiting_busy"] = True
        if ceiling:
            entry["busy_tries"] = (int(entry.get("busy_tries", 0)) if same_code else 0) + 1
        elif not waiting:
            entry.pop("busy_tries", None)
        if counted:
            entry["failures"] += 1
        too_many = entry["failures"] >= int(self.config["max_attempts"])
        too_old = not pausing and self._active_age(entry, now) >= int(
            self.config["max_age_seconds"]
        )
        if too_many or too_old:
            final = result or Delivery("failed", code=code)
            # A wake its chat's side still holds (PARKED_CODES) ends `unknown` (`_finish`).
            self._finish(
                entry, pick or Pick(reason=code), status="dead", delivered=False, result=final
            )
            return
        if ineligible_target:
            wait = 0.0  # another chat is picked at once:  this one proved it can never take it
        elif counted:
            backoff = self.config["retry_backoff"]
            wait = backoff[min(entry["failures"] - 1, len(backoff) - 1)]
        elif wait is None and ceiling:
            wait = _busy_wait(float(self.config["busy_retry_seconds"]), entry["busy_tries"])
        elif wait is None:
            wait = (
                self.config["busy_retry_seconds"]
                if result is not None and result.outcome == "busy"
                else self.config["unreachable_retry_seconds"]
            )
        entry["next_at"] = now + wait
        entry.pop("in_flight", None)  # the outcome says this try did not run the wake
        # Saved while this worker still owns the entry:  once it is released another worker may
        # finish it, and a late save would bring its pending file back.
        if not self._save(entry) and ineligible_target:
            # The old pending file still has the in-flight mark.  Settle visibly rather than
            # replaying with no durable rejection or failure charge.
            self._finish(
                entry,
                pick or Pick(reason=code),
                status="dead",
                delivered=False,
                result=result,
            )
            return
        with self._cond:
            entry["running"] = False
            self._cond.notify_all()

    def _save(self, entry: Mapping[str, Any]) -> bool:
        """Keep the pending file current, so a replay keeps the pick, the counts and the in-flight
        mark, and answer whether it was written.  A failure leaves the previous file in place:  the
        wake is already on disk.  Only the in-flight mark has to be written before going on;  a
        mark that cannot then be cleared errs toward a final receipt, never a second delivery."""
        record = {k: v for k, v in entry.items() if k != "running"}
        try:
            atomic_write(self._pending(entry["wake"]["wake_id"]), record)
        except OSError as exc:
            self._log("pending-write-failed-%s" % type(exc).__name__, entry["wake"]["wake_id"])
            return False
        return True

    # ---- parking behind a parked wake (AFC-1136) --------------------------------------------

    def _parked_waiting(self, entry: Mapping[str, Any]) -> bool:
        """Whether this queued wake is waiting on a chat that holds it parked."""
        return (
            entry.get("receipt") is None
            and not entry.get("running")
            and entry.get("parked") is True
            and entry.get("waiting_code") in self.parked
        )

    def _park_queued(self, session: str) -> None:
        """Called for a wake that went back behind another for `session`:  when the first of them is
        parked with the chat, park the ones behind it now, not at its next try."""
        if self.platform.park is None:
            return
        with self._cond:
            if self._stopping or self._full() or session in self._active:
                return
            queued = sorted(self._entries.values(), key=_order)
            head = next(
                (e for e in queued if e.get("receipt") is None and _session_of(e) == session), None
            )
            if head is None or not self._parked_waiting(head):
                return
            if self._next_to_park(head) is None:
                return
            self._active.add(session)
        try:
            self._give_up_slot()
            self._park_behind(head)
        finally:
            with self._cond:
                self._active.discard(session)
                self._cond.notify_all()

    def _park_behind(self, head: Mapping[str, Any]) -> None:
        """Park the wakes queued behind a parked `head`, one at a time in arrival order, so its
        chat's next tool call takes them all.  The caller holds the chat in `_active`, so one
        worker parks for a chat at a time.  Nothing here runs or ends a wake:  each stays queued
        and is settled in its own turn, as the head is.  The first one that cannot be parked ends
        the walk, so none overtakes it."""
        if (
            self.platform.park is None
            or not self.config["delivery_enabled"]
            or not getattr(self.config, "confirmed", True)
        ):
            return
        while True:
            with self._cond:
                if self._stopping or self._entries.get(head["wake"]["wake_id"]) is not head:
                    return
                if not self._parked_waiting(head):
                    return
                follower = self._next_to_park(head)
                if follower is None:
                    return
                follower["running"] = True
            try:
                parked = self._park_one(follower)
            finally:
                with self._cond:
                    follower["running"] = False
                    self._cond.notify_all()
            if not parked:
                return

    def _next_to_park(self, head: Mapping[str, Any]) -> dict[str, Any] | None:
        """The first wake behind `head` that its chat does not hold yet and may, or None.  Under
        the lock.  Only a wake that names its chat (`_addressed`) is parked:  a parked wake is
        never moved, and one that names no chat still moves off a stuck one (AFC-1121).  A held or
        lapsed wake is not parked (AFC-1140):  nothing automatic releases it.  One chat holds at
        most TURN_MAX_WAKES at once."""
        key = turn_key(_pick_from(head["pick"]).target)
        session, mine, now, holds = _session_of(head), _order(head), self.clock(), 1
        for other in sorted(self._entries.values(), key=_order):
            if other is head or other.get("receipt") is not None or _order(other) <= mine:
                continue
            if other["pick"] is None:
                # It may want this chat, unless it is addressed to another letter (`_gather`).
                theirs, ours = other["wake"].get("letter"), head["wake"].get("letter")
                if theirs and ours and theirs != ours:
                    continue
                return None
            if _session_of(other) != session:
                continue
            if other.get("park_confirmed"):
                holds += 1
                continue
            if (
                holds >= TURN_MAX_WAKES
                or other.get("running")
                or any(mark in other for mark in ("in_flight", "ride", "turn", "held_reason"))
                or other.get("waiting_code") == HELD_FOR_REVIEW
                or self._lapsed(other)
                or (other.get("was_held") and not self._person_released(other))
                or self._active_age(other, now) >= int(self.config["max_age_seconds"])
            ):
                return None
            pick = _pick_from(other["pick"])
            if turn_key(pick.target) != key or not self._addressed(Wake(**other["wake"]), pick):
                return None
            return other
        return None

    def _park_one(self, entry: dict[str, Any]) -> bool:
        """Park one claimed follower and answer whether its chat now holds it.  The `parked` mark is
        saved before the call, so a router killed inside it never moves the wake;  it comes off
        again only on an answer that proves nothing was left with the chat."""
        pick, wake = _pick_from(entry["pick"]), Wake(**entry["wake"])
        stale, _, _ = self._stale(pick.target, wake, pick.picked)
        if stale:
            return False  # its own try says why
        had = entry.get("parked") is True
        entry["parked"] = True
        if not self._save(entry):
            entry["parked"] = had
            return False
        try:
            result = self.platform.park(
                pick.target, self._told(entry), str(entry.get("host") or "")
            )
        except Exception as exc:  # noqa: BLE001 - it may have been parked
            result = Delivery("unknown", code="park-error-" + type(exc).__name__)
        held = result.outcome == "busy" and result.code in self.parked
        if held or result.outcome in ("sent", "completed"):  # `sent`:  the hook already took it
            entry["park_confirmed"] = True
            self._save(entry)
            self._log("parked-behind", wake.wake_id)
            return True
        if not had and (result.outcome == "unreachable" or result.code in PARK_LEFT_NOTHING):
            entry.pop("parked", None)
            self._save(entry)
        self._log("park-behind-not-taken-" + (result.code or result.outcome), wake.wake_id)
        return False

    # ---- turns (module docstring, Turns) ----------------------------------------------------

    def _turn_cap(self) -> int:
        """How many wakes one turn may carry for this seat:  1, today's path, unless the platform
        declares deliver_turn and the setting is an int above 1;  never above TURN_MAX_WAKES."""
        if not callable(self.platform.deliver_turn):
            return 1
        value = self.config.get("turn_max_wakes", 1)
        if type(value) is not int:
            return 1
        return max(1, min(value, TURN_MAX_WAKES))

    @staticmethod
    def _told(entry: Mapping[str, Any]) -> Wake:
        """A wake as its chat is told about it:  with its pick's reason and note."""
        pick = _pick_from(entry["pick"])
        return replace(
            Wake(**entry["wake"]), picked=pick.picked, reason=pick.reason, link_note=pick.link_note
        )

    def _gather(
        self,
        entry: dict[str, Any],
        pick: Pick,
        turn_id: str,
        answer: Mapping[str, Any] | None,
    ) -> list[dict[str, Any]]:
        """The wakes that may ride with this head, marked running so no worker claims them:  the
        run of exact-address wakes for the same chat that comes next, in arrival order, within
        the caps.  An unpicked wake that could want this chat, or one of this chat that cannot
        ride, ends the run;  one addressed to another seat or letter is passed over like any
        other chat's wake.  There is no deduplication by message id.  An exact-origin wake may
        head or ride:  its attested constraints were verified at its pick and are re-verified
        here against `answer`, the registry read the head's check before delivery just made."""
        target = pick.target
        if not certain(pick) or not message_id_ok(entry["wake"]["message_id"]) or self._stopping:
            return []
        if target is None:  # certain() has said so already;  this only tells a type checker
            return []
        head = self._told(entry)
        riders: list[dict[str, Any]] = []
        with self._cond:
            key, session = turn_key(target), target.session_id
            now, cap, mine = self.clock(), self._turn_cap(), _order(entry)
            for other in sorted(self._entries.values(), key=_order):
                if other is entry or _order(other) <= mine or other.get("receipt") is not None:
                    continue
                if other["pick"] is None:
                    # Unpicked:  it may want this chat, as in `_behind`, unless it is addressed
                    # to another seat or letter (a missing letter never proves another chat).
                    w = other.get("wake") or {}
                    m = entry.get("wake") or {}
                    wletter = w.get("letter") or ""
                    mletter = m.get("letter") or ""
                    if (
                        wletter
                        and mletter
                        and (w.get("seat") != m.get("seat") or wletter != mletter)
                    ):
                        continue
                    break
                if _session_of(other) != session:
                    continue
                if not self._may_ride(other, key, now, answer) or len(riders) + 2 > cap:
                    break
                told = [self._told(rider) for rider in [*riders, other]]
                text = turn_text(" " * TURN_PREFIX_MAX, head, told, turn_id)
                if len(text) > TURN_MAX_PROMPT_CHARS:
                    break
                riders.append(other)
            # The wire's own validator agrees with the walk, or the turn is cut where it does not.
            offer = turn_offer(turn_id, [self._told(rider) for rider in riders])
            riders = riders[: len(turn_riders_from(offer, entry["wake"]["wake_id"]))]
            for rider in riders:
                rider["running"] = True
        return riders

    def _may_ride(
        self,
        other: Mapping[str, Any],
        key: tuple[str, str, int, str],
        now: float,
        answer: Mapping[str, Any] | None,
    ) -> bool:
        """Whether this pending wake may ride a turn for the chat `key` names now."""
        if other.get("running") or other.get("receipt") is not None:
            return False
        if any(mark in other for mark in ("in_flight", "ride", "turn")):
            return False
        if other.get("held_reason") == HELD_SIGN_IN and self._lapsed(other):
            return False  # AFC-1140:  no turn carries it either
        if other.get("parked"):
            return False  # the chat's hook may already have it
        pick = _pick_from(other["pick"])
        return (
            certain(pick)
            and pick.target is not None
            and turn_key(pick.target) == key
            and message_id_ok(other["wake"]["message_id"])
            and self._active_age(other, now) < int(self.config["max_age_seconds"])
            and _contracts_ok(other["wake"], pick.target, answer)
        )

    def _board(
        self, riders: list[dict[str, Any]], head_id: str, turn_id: str
    ) -> list[dict[str, Any]]:
        """Mark each rider on disk, in order, before the head's commit:  an attempt, the in-flight
        mark and `ride`.  The first mark that cannot be written cuts the turn there:  that rider
        and every later one go back untouched.  Answers the riders whose marks landed."""
        for index, rider in enumerate(riders, start=1):
            rider["attempts"] += 1
            rider["in_flight"] = True
            rider["ride"] = {"turn": turn_id, "head": head_id, "index": index}
            try:
                saved = self._save(rider)
            except Exception as exc:  # noqa: BLE001 - a mark that is not written is no mark
                self._log("ride-mark-error-%s" % type(exc).__name__, rider["wake"]["wake_id"])
                saved = False
            if saved:
                continue
            rider["attempts"] -= 1
            rider.pop("in_flight", None)
            rider.pop("ride", None)
            with self._cond:
                for left in riders[index - 1 :]:
                    left["running"] = False
                self._cond.notify_all()
            return riders[: index - 1]
        return riders

    def _unboard(self, riders: Iterable[dict[str, Any]]) -> None:
        """Riders the turn did not carry go back to pending with nothing used.  A save that fails
        leaves the marks in the file while memory is clear:  the wake's next save rewrites it,
        and a crash before that closes it as interrupted, never a second run."""
        for rider in riders:
            rider["attempts"] -= 1
            rider.pop("in_flight", None)
            rider.pop("ride", None)
            try:
                self._save(rider)
            except Exception as exc:  # noqa: BLE001 - logged;  the rider is released regardless
                self._log("unboard-error-%s" % type(exc).__name__, rider["wake"]["wake_id"])
            with self._cond:
                rider["running"] = False
                self._cond.notify_all()

    def _deliver_turn(
        self,
        entry: dict[str, Any],
        pick: Pick,
        wake: Wake,
        riders: list[dict[str, Any]],
        turn_id: str,
    ) -> None:
        """The head's commit, then one `deliver_turn`, then every member's outcome.  The commit is
        the last write before the effect:  without it nothing is delivered."""
        called = False
        # The host this wake was picked under:  the turn is delivered under it too (One Host).
        host = str(entry.get("host") or "")
        try:
            entry["attempts"] += 1
            entry["in_flight"] = True
            entry["turn"] = {
                "id": turn_id,
                "riders": [rider["wake"]["wake_id"] for rider in riders],
                "message_ids": [entry["wake"]["message_id"]]
                + [rider["wake"]["message_id"] for rider in riders],
            }
            if not self._save(entry):  # the commit point:  the last write before the effect
                entry["attempts"] -= 1
                entry.pop("in_flight", None)
                entry.pop("turn", None)
                self._unboard(riders)
                waiting = Delivery("busy", code="in-flight-mark-failed")
                self._retry(entry, counted=False, code=waiting.code, pick=pick, result=waiting)
                return
            head = replace(wake, picked=pick.picked, reason=pick.reason, link_note=pick.link_note)
            told = tuple(self._told(rider) for rider in riders)
            self._give_up_slot()
            called = True
            try:
                # `_turn_cap` only allows a turn when deliver_turn is callable.
                turn = self.platform.deliver_turn(pick.target, head, told, turn_id, host)
            except Exception as exc:  # noqa: BLE001 - the write may already have been sent
                # Indeterminate, never failed:  a platform's exception can come after the
                # remote write, so retrying it as a failed try could run the turn twice.  The
                # turn closes unknown and unreadable, and the receipt keeps it visible for
                # reconciliation (claude_wake maps its own delivery errors the same way).
                turn = Turn(
                    Delivery("unknown", code="deliver-error-%s" % type(exc).__name__),
                    unreadable=True,
                )
            if not isinstance(turn, Turn) or not isinstance(turn.delivery, Delivery):
                turn = Turn(Delivery("refused", code=TURN_BAD_ANSWER), unreadable=True)
            self._route_answered(turn.delivery)
            self._settle_turn(entry, pick, riders, turn)
        except Exception:
            self._abandon(riders, called)
            if not called and entry.get("receipt") is None and entry.pop("in_flight", None):
                # `deliver_turn` was never called, so nothing ran:  the head's commit is taken
                # back and `_run` retries it as a failed try, instead of closing it unknown.
                entry["attempts"] -= 1
                entry.pop("turn", None)
            raise  # `_run` closes a head that may have run, and retries any other

    def _abandon(self, riders: Iterable[dict[str, Any]], called: bool) -> None:
        """A worker's exception in a turn:  a rider still marked is closed as interrupted when
        `deliver_turn` may have run, or goes back when it cannot have;  any other is let go."""
        for rider in riders:
            wake_id = rider["wake"]["wake_id"]
            try:
                if self._entries.get(wake_id) is not rider:
                    continue  # settled and written
                if rider.get("receipt") is None and rider.get("in_flight"):
                    if called:
                        self._log(INTERRUPTED, wake_id)
                        rider["receipt"] = self._interrupted(rider)
                        rider.pop("in_flight", None)
                        self._save(rider)
                        self._write_receipt(rider)
                    else:
                        self._unboard([rider])
                    continue
                with self._cond:
                    rider["running"] = False
                    self._cond.notify_all()
            except Exception as exc:  # noqa: BLE001 - the next rider is still let go
                self._log("turn-abandon-error-%s" % type(exc).__name__, wake_id)

    def _settle_turn(
        self, entry: dict[str, Any], pick: Pick, riders: list[dict[str, Any]], turn: Turn
    ) -> None:
        """Every member's outcome:  the riders in order, each closed or sent back, then the head
        by today's rules (`_settle`).  A rider is acknowledged only when a readable carry list
        names it, and none is ever recorded as carried by a turn that cannot have run."""
        result = turn.delivery
        outcome = result.outcome if result.outcome in OUTCOMES else "failed"
        # An answer `_settle` waits out as a registry outage ran nothing, whatever its outcome
        # says:  the head goes back with no attempt spent, so its riders go back with it.
        outage = result.code == REGISTRY_UNAVAILABLE and outcome not in ("unknown", "refused")
        ran = not outage and (
            outcome in ("sent", "completed", "unknown")
            or (outcome == "refused" and result.code not in self.never_ran)
        )
        ids = [rider["wake"]["wake_id"] for rider in riders]
        # A module may build its Turn itself, so its carry list is checked here too.
        unreadable = bool(turn.unreadable)
        if turn.carried is not None and not _carry_ok(turn.carried, turn.confirmed, ids):
            unreadable = True
        readable = turn.carried is not None and not unreadable
        carried = set(turn.carried or ()) if readable else set()
        confirmed = set(turn.confirmed) if readable else set()

        def close(rider: dict[str, Any], status: str, delivered: bool | None, ack: str, code: str):
            final = Delivery(outcome, result.route, ack=ack, code=code, note=result.note)
            self._finish(
                rider, _pick_from(rider["pick"]), status=status, delivered=delivered, result=final
            )

        for rider, wake_id in zip(riders, ids, strict=True):
            ack = "confirmed" if wake_id in confirmed else "unknown"
            if not ran:
                if wake_id in carried:  # an answer that claims what cannot have happened
                    close(rider, "unknown", None, "unknown", TURN_CONFLICT)
                else:
                    self._unboard([rider])
            elif unreadable:
                close(rider, "unknown", None, "unknown", TURN_UNCONFIRMED)
            elif wake_id not in carried:  # no echo at all, or not this far:  not carried
                self._unboard([rider])
            elif outcome in ("sent", "completed"):
                if outcome == "completed" or wake_id in confirmed:
                    close(rider, "delivered", True, ack, result.code)
                else:
                    close(rider, "unknown", None, ack, TURN_UNCONFIRMED)
            elif outcome == "refused":
                close(rider, "dead", None, ack, result.code)
            else:
                close(rider, "unknown", None, ack, result.code)
        # What the head's receipt says was carried:  null only when the riders were closed
        # because nobody can tell;  [] when none was carried and they went back, and always []
        # when the turn cannot have run, even if its echo names riders.
        if not ran:
            carried_ids = []
        elif unreadable:
            carried_ids = None
        else:
            carried_ids = [i for i in ids if i in carried]
        entry["turn"]["carried"] = carried_ids
        self._settle(entry, pick, result)

    # ---- the receipt ------------------------------------------------------------------------

    def _receipt(
        self,
        entry: Mapping[str, Any],
        pick: Pick,
        *,
        status: str,
        delivered: bool | None,
        result: Delivery | None,
    ) -> dict[str, Any]:
        wake = entry["wake"]
        target = pick.target
        receipt = {
            "receipt_id": entry["receipt_id"],
            **(
                {"credential_scope": wake["credential_scope"]}
                if wake.get("credential_scope")
                else {}
            ),
            "wake_id": wake["wake_id"],
            "seat": self.platform.seat,
            "at": self.clock(),
            "test": False,
            "status": status,
            "letter": wake["letter"],
            "letter_live": pick.letter_live,
            # A seat tag (`row_seat`) or "":  the addressed letter is open under that other seat.
            "letter_other_seat": pick.letter_other_seat,
            "picked": pick.picked,
            "picked_letter": target.letter if target else "",
            "picked_generation": target.generation if target else 0,
            "session_id": target.session_id if target else "",
            "host": target.host if target else "",
            "thread_link": target.thread_link if target else "",
            "reason": pick.reason,
            "candidates": list(pick.candidates),
            "link_note": pick.link_note,
            "delivered": delivered,
            "route": result.route if result else "",
            "ack": result.ack if result else "",
            "code": result.code if result else "",
            "note": result.note if result else "",
            "attempts": entry["attempts"],
            "replayed": bool(entry.get("replayed")),
            "channel": wake["channel"],
            "topic": wake["topic"],
            "zulip_link": wake["zulip_link"],
        }
        turn = _turn_record(entry)  # only a member of a turn has one (module docstring, Turns)
        if turn is not None:
            receipt["turn"] = turn
        if entry.get("rejected_targets"):
            receipt["rejected_targets"] = list(entry["rejected_targets"])
        return receipt

    def _finish(
        self,
        entry: dict[str, Any],
        pick: Pick,
        *,
        status: str,
        delivered: bool | None,
        result: Delivery | None,
    ) -> None:
        """Write the final receipt, then drop the pending entry, in that order:  a crash between
        the two leaves a pending file that replay removes, never a wake with no record.

        A wake its chat's side holds (`parked`, PARKED_CODES) may still run there whatever the
        router does, so its end never says it was not delivered:  `dead` or `held` becomes
        `unknown`, and `delivered` false becomes null (AFC-977).  This is the one place that rule
        lives, so every path that ends a wake keeps it."""
        if entry.get("parked") and delivered is False:
            delivered = None
            if status in ("dead", "held"):
                status = "unknown"
        receipt = self._receipt(entry, pick, status=status, delivered=delivered, result=result)
        # The outcome is kept on the entry first:  while this process lives only the receipt is
        # retried.  It reaches a restart only if this save lands.  If the save fails too and the
        # router dies before the receipt is written, the file still has its in-flight mark, so the
        # replay closes it as interrupted;  a delivery that ran is still never run again.
        entry["receipt"] = receipt
        entry.pop("in_flight", None)
        self._save(entry)
        self._write_receipt(entry)

    def _write_receipt(self, entry: dict[str, Any]) -> None:
        wake_id = entry["wake"]["wake_id"]
        receipt = entry["receipt"]
        try:
            atomic_write(self._done(wake_id), receipt)
        except OSError as exc:
            # The wake stays pending and tries to write its receipt again;  it is not lost.
            self._log("receipt-write-failed-%s" % type(exc).__name__, wake_id)
            with self._cond:
                entry["next_at"] = self.clock() + float(self.config["busy_retry_seconds"])
                entry["running"] = False
                self._cond.notify_all()
            return
        self._append_log(receipt)
        with self._cond:
            self._pending(wake_id).unlink(missing_ok=True)
            self._entries.pop(wake_id, None)
            self._cond.notify_all()
        self._log("%s %s" % (receipt["status"], receipt["reason"] or receipt["code"]), wake_id)

    def _append_log(self, receipt: Mapping[str, Any]) -> None:
        path = self.state / "wakes.jsonl"
        try:
            private_dir(path.parent)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(receipt, sort_keys=True) + "\n")
        except OSError as exc:
            self._log("log-write-failed-%s" % type(exc).__name__, str(receipt.get("wake_id")))

    def _log(self, code: str, wake_id: str) -> None:
        """The seat, codes and wake ids only:  no payload, no names, no key."""
        sys.stderr.write("wake-router: %s %s %s\n" % (self.platform.seat, wake_id, code))


def registry_configured(env: Mapping[str, str]) -> bool:
    """Whether this env lets registry_api sign a call:  an address and a key, read with
    registry_api's own readers (SIMPLE_TOOLS_OPERATOR_REGISTRY_URL and _KEY).  A router's env is
    an explicit mapping, so they read only that mapping and never reach Infisical here."""
    return bool(registry_api.base_url(env)) and bool(registry_api.signing_key(env))


def registry_read(
    env: Mapping[str, str], op: str, params: Mapping[str, Any], *, timeout: float
) -> dict[str, Any]:
    """One registry read made in the router's process, inside its few open ones (REGISTRY_SLOTS).

    Every read this process makes comes here:  the router's own, and the last look Codex, Grok and
    Muse Code take before they deliver to a chat on this host.  The rechecks of the other platforms
    run only in `wake-deliver`, a process of its own on the Mac that makes one read, and the letter
    hooks are processes of their own too, so a limit held in this one could not count them.

    A slot is held for the one call and nothing else:  `registry_api.call` sends its request and
    calls nothing back, so no read ever waits on a slot its own caller holds.

    `timeout` is the read's whole budget, the wait for a slot included.  A read that got no slot in
    time, or got one with nothing left to spend, is never sent, and answers what a registry that
    did not answer in time does:  an outage, so the wake keeps its attempts and is tried again."""
    late = {"error": "the registry did not answer in time", "code": "timeout"}
    left = timeout
    if not _REGISTRY_GATE.acquire(blocking=False):
        started = time.monotonic()
        if not _REGISTRY_GATE.acquire(timeout=timeout):
            return late
        left = timeout - (time.monotonic() - started)
    try:
        if left <= 0:
            return late
        return registry_api.call(env, op, params, timeout=left)
    finally:
        _REGISTRY_GATE.release()


def registry_trouble(answer: object) -> str:
    """The code for a registry answer that is not a usable reading.

    `registry-not-configured` when this host has no registry address or key (registry_api's
    `not_configured`);  `registry-unavailable` when the registry could not be read, which is an
    outage and spends no attempt;  `registry-answer-unreadable` when the answer is not a
    reading at all, which is malformed external data and not an outage.  Nothing is delivered on
    any of them, and the shape of the answer is checked here, before any other code reads a
    field of it.

    The shape is the whole shape:  an error that is not a non-empty string, or a code that is
    not a string, is not an answer the registry speaks, so it is malformed data rather than a
    trouble to retry."""
    if not isinstance(answer, Mapping):
        return UNREADABLE_ANSWER
    error = answer.get("error")
    if not isinstance(error, str) or not error.strip():
        return UNREADABLE_ANSWER
    code = answer.get("code")
    if code is not None and not isinstance(code, str):
        return UNREADABLE_ANSWER
    if code == "not_configured":
        return NOT_CONFIGURED
    return REGISTRY_UNAVAILABLE


def registry_loader_settings(env: Mapping[str, str]) -> set[str]:
    """The registry settings this host's shared loader file assigns, by name.

    The Mac reads the registry's address and key from the shared loader file, and the
    loader's own reader swallows a read that fails:  a mapping without an address cannot
    say whether the loader holds none or could not be read.  This says which the file
    holds, from its own words and never a value:  a loader that assigns a setting holds
    one.

    The file is read a line at a time and every line is dropped after it is matched, so a
    value it holds is never kept.  A host with no loader file at all holds none, and
    `registry_failure` answers that one.  A loader that is there and cannot be read raises,
    so the caller can tell a host with no loader from a read that failed."""
    from . import platform_letter as PL

    home = str(env.get("HOME") or "")
    if not home:
        return set()
    names = (registry_api.URL_ENV, registry_api.KEY_VAR, registry_api.PRINCIPAL_ENV)
    found: set[str] = set()
    try:
        with open(
            os.path.join(home, PL.REGISTRY_ENV_SUBPATH), "r", encoding="utf-8", errors="replace"
        ) as handle:
            for line in handle:
                for name in names:
                    if re.match(r"\s*(?:export\s+)?%s\s*=" % re.escape(name), line):
                        found.add(name)
    except FileNotFoundError:
        # No loader file at all:  the host holds none of the registry's settings.
        return found
    return found


def registry_loader_lost(env: Mapping[str, str], registry_env: Mapping[str, str]) -> bool:
    """Whether the shared loader holds the registry's address and the mapping does not carry it.

    That is the read that failed:  the file says which settings it holds, and a mapping
    without the address the file holds lost it on the way.  A loader that is there and cannot
    be read lost it the same way.  A loader that was read and holds no address is a host that
    is not configured, and `registry_failure` answers that one with the variable that is
    missing.

    The probe is the Mac's, because the shared loader file is the Mac's source.  A host that
    reads its configuration elsewhere never lost the loader's address, so it never answers
    with the loader's name:  that host's own source is named instead."""
    if not REGISTRY_LOADER_HOST:
        return False  # the loader file is not this host's source, so it cannot have lost anything
    if registry_api.base_url(registry_env):
        return False
    try:
        held = registry_loader_settings(env)
    except OSError:
        # The loader is there and could not be read:  the read lost the address, and the
        # source that could not be read is named.
        return True
    return registry_api.URL_ENV in held


def registry_note(text: object) -> str:
    """The name of the setting a registry error names, as a token the transport keeps.

    The note crosses between hosts and is read back through a whitelist that admits only
    letters, digits, colon, underscore and dash, so free text is thrown away exactly when it
    is meant to help.  The setting's own name is what an operator needs, and it survives.

    Only the registry's own setting names are ever carried.  The text is the registry's
    answer, so a free run of capitals in it is whatever the registry put there, and a receipt
    is read by anyone who can read a wake:  nothing else may reach one."""
    raw = text if isinstance(text, str) else ""
    for name in (registry_api.URL_ENV, registry_api.KEY_VAR, registry_api.PRINCIPAL_ENV):
        if re.search(r"\b%s\b" % re.escape(name), raw):
            return name[:NOTE_CHARS]
    return ""


def registry_outage(route: str = "") -> Delivery:
    """The answer for a registry that could not be reached at all.

    Nothing ran and nothing is the chat's fault, so the router retries the wake without
    spending one of its five attempts, and the wake waits for the registry to come back.
    A host that is not configured to reach the registry is not an outage:  `registry_failure`
    answers that one, and it fails closed."""
    return Delivery("busy", route, code=REGISTRY_UNAVAILABLE)


def lookup_takes_generation(lookup: Callable[..., Any]) -> bool:
    """Whether a registry lookup can be called with (env, letter, generation).

    Asked before the call, by binding to the signature, so that a TypeError raised inside the
    lookup is never read as a lookup of the wrong shape.  A callable with no signature to read
    is let through, and its call decides."""
    try:
        inspect.signature(lookup).bind({}, "", None)
    except TypeError:
        return False
    except ValueError:
        return True
    return True


def registry_failure(env: Mapping[str, str] | None = None, route: str = "") -> Delivery:
    """The answer for a registry call that raised.

    A host that is not configured to reach the registry at all has no address and no key.
    That is a deployment fault, which no retry can repair, so it fails closed:  `failed`, one
    of the wake's attempts spent, and the note names the variable that is missing.  Every
    other raise is a reachability failure, which is an outage:  `busy`, no attempt spent, and
    the wake waits for the registry to come back.

    The configuration is read with the registry API's own readers, so the answer names the
    same variable the registry itself names.  A configuration that cannot be read at all
    fails closed too:  the host's configuration is unverifiable and nothing is delivered
    under it.  Its note names the setting when the error names one, and this host's own
    configuration source otherwise, in a token the transport keeps."""
    try:
        answer = registry_api.configuration(env)
    except Exception as exc:  # noqa: BLE001 - a configuration nobody can read fails closed
        # The note carries the registry's own setting names and nothing else:  the error's
        # words may hold a secret, and a receipt is read by anyone who can read a wake.
        note = registry_note(str(exc)) or REGISTRY_HOST_SOURCE
        return Delivery("failed", route, code=NOT_CONFIGURED, note=note)
    configured = bool(answer.get("configured"))
    reason = str(answer.get("reason") or "")
    if not configured:
        return Delivery("failed", route, code=NOT_CONFIGURED, note=registry_note(reason))
    return registry_outage(route)


def registry_delivery(answer: object, route: str = "") -> Delivery:
    """The answer every platform gives when the registry answered something that is not a
    usable reading.

    The shape of the answer is checked before any field of it is read.  An answer that is not
    a mapping is malformed external data:  it is `failed` with the code that names it, so the
    wake ends after the bounded attempts instead of waiting on a registry that is broken
    rather than down.

    An answer that carries an error is a trouble.  A host with no registry address or key is
    `failed`, because a retry does not fix a deployment fault, and the note names the variable
    that is missing.  Anything else is an outage:  it is `busy`, it spends none of the wake's
    attempts, and it waits for the registry."""
    code = registry_trouble(answer)
    if code == REGISTRY_UNAVAILABLE:
        return Delivery("busy", route, code=code)
    note = ""
    if isinstance(answer, Mapping):
        note = registry_note(answer.get("error"))
    return Delivery("failed", route, code=code, note=note)


def _closed(row: Mapping[str, Any]) -> bool:
    return bool(row.get("retired_at") or row.get("closed_at") or row.get("state") == "closed")


def _names_dormant(wake: Wake | None, picked: str, target: Target) -> bool:
    """Whether this wake may go to `target` while the sweep holds it dormant (AFC-1097):  it was
    picked by its letter (`picked`, the pick's own step), the letter it names is the target's,
    and it did not come by reply."""
    return (
        wake is not None
        and (picked or wake.picked) == "letter"
        and wake.linked_by != "reply"
        and bool(wake.letter)
        and wake.letter == target.letter
    )


#: The key a registry `resolve` miss carries a dormant chat under (AFC-1097):  the same name as
#: operator_registry.DORMANT_KEY, which this module does not import.
DORMANT_KEY = "dormant_chat"
#: The key a miss carries when the registry could not look for a dormant chat.  Same name as
#: operator_registry.DORMANT_UNREAD_KEY.
DORMANT_UNREAD_KEY = "dormant_unread"


def dormant_unread(answer: object) -> bool:
    """Whether a `resolve` miss says the dormant lookup failed:  it is not proof of no chat."""
    return (
        isinstance(answer, Mapping)
        and answer.get("found") is False
        and answer.get(DORMANT_UNREAD_KEY) is True
    )


def dormant_row(answer: object) -> Mapping[str, Any] | None:
    """The chat the stale sweep closed for idleness that a `resolve` miss carries, or None.

    Owner, Dec 24, 2026 (AFC-1097):  "Naming an idle chat that was marked closed should wake
    that chat."  The registry answers a letter with no live holder as a miss (`found` False), and
    when the sweep closed the chat that held it, and the letter was not issued again since, that
    chat rides beside the miss.  Only an explicit letter may use it:  the router's letter step
    and `holds`.  A topic, an issue, a reply or recency never read it."""
    if not isinstance(answer, Mapping) or answer.get("found") is not False:
        return None
    row = answer.get(DORMANT_KEY)
    if not isinstance(row, Mapping) or row.get("dormant") is not True:
        return None
    return row


def row_seat(row: Mapping[str, Any]) -> str:
    """The seat a registry row names, upper-cased, or "" when it names none or a malformed one."""
    raw = row.get("seat")
    if not isinstance(raw, str) or not raw.isascii():
        return ""
    tag = raw.upper()
    return tag if SEAT_RE.fullmatch(tag) else ""


def target_from_row(row: Mapping[str, Any], seat: str, target_re: Pattern[str]) -> Target | None:
    """The chat a registry row describes, or None if it is not one a wake can go to.  The row has
    to name this seat itself:  a row with no seat is not taken to be this platform's."""
    sid = str(row.get("native_session_id") or "")
    if not target_re.fullmatch(sid):
        return None  # a crafted row can never steer an argv token a child reads as a flag
    if not seat or row_seat(row) != seat:
        return None
    letter = str(row.get("label") or row.get("letter") or "")
    generation = row.get("generation")
    if not letter or type(generation) is not int or generation < 1:
        return None  # the check before delivery needs both, so it could never pass
    return Target(
        session_id=sid,
        letter=letter,
        host=str(row.get("verified_host") or ""),
        title=str(row.get("title") or ""),
        thread_link=str(row.get("thread_link") or ""),
        generation=generation,
    )


def other_seat(row: Mapping[str, Any], seat: str, target_re: Pattern[str]) -> str:
    """The seat tag an open registry row names when that is the only thing keeping it from being
    a chat of `seat`, else "".  The tag is `row_seat`'s, so it is shaped as a seat tag and nothing
    else of the row is kept.  A row with no seat or a malformed one answers "":  it names nobody,
    which is a row that cannot be read, not another seat's chat.  So does one whose session id,
    letter or generation would not make a target under its own seat either.  The caller has
    already ruled out a closed row, and the registry was asked for this platform's rows."""
    theirs = row_seat(row)
    if not seat or not theirs or theirs == seat:
        return ""
    return theirs if target_from_row(row, theirs, target_re) is not None else ""


def holds(
    answer: Mapping[str, Any], target: Target, seat: str, target_re: Pattern[str]
) -> bool | None:
    """Whether a registry `resolve` answer still has this letter open on this session at this
    generation.  False only when the registry says it does not:  the letter has no live holder, its
    chat is closed, or a well-formed chat of this seat holds it at another session or generation.
    None when a live answer is not a well-formed chat of this seat (no seat, a malformed one,
    another seat's, or a bad id or generation), because a row that cannot be read proves no
    release.  An answer that is not a mapping at all is None too, and so is one whose `found` is not
    exactly True or False (missing, None, 0, 1, a string).  The caller has already ruled out an
    answer that is an error.

    A miss that carries the chat the stale sweep closed for idleness (`dormant_row`, AFC-1097)
    holds when that chat is this session at this generation:  the letter named it, and waking it
    is what the owner ruled.  The router itself refuses such a chat for a wake that was not
    addressed by its letter (`_stale`), so the platforms' own last looks, which see only the
    target, need not tell the two apart."""
    if not isinstance(answer, Mapping):
        return None
    found = answer.get("found")
    if found is False:
        dormant = dormant_row(answer)
        if dormant is not None:
            current = target_from_row(dormant, seat, target_re)
            return (
                current is not None
                and current.session_id == target.session_id
                and current.generation == target.generation
            )
        if dormant_unread(answer):
            return None  # the lookup for the swept chat failed, which proves no release
        return False  # only the boolean itself is the registry saying no;  a 0 or a None is not
    if found is not True:
        return None
    if _closed(answer):
        return False
    current = target_from_row(answer, seat, target_re)
    if current is None:
        return None
    return current.session_id == target.session_id and current.generation == target.generation


def _busy_wait(base: float, tries: int) -> float:
    """The wait after the `tries`th busy answer in a row:  `base`, doubling each time, never past
    BUSY_BACKOFF_MAX_SECONDS (or `base`, if that is longer)."""
    cap = max(base, float(BUSY_BACKOFF_MAX_SECONDS))
    return min(cap, base * (2 ** min(max(tries - 1, 0), 16)))


def _session_of(entry: Mapping[str, Any]) -> str:
    pick = entry.get("pick") or {}
    target = pick.get("target") or {}
    return str(target.get("session_id") or "")


def _target_binding(target: Target, code: str) -> dict[str, Any]:
    """The exact registry binding a platform proved ineligible before starting a turn."""
    return {
        "host": target.host,
        "session_id": target.session_id,
        "letter": target.letter,
        "generation": target.generation,
        "code": code,
    }


def _topic_key(topic: str) -> str:
    """One topic's key:  its text, case-folded, with its spacing collapsed.

    A topic is Zulip-authored, so the key is cleaned text and nothing else:  it names a topic
    and is never read as anything."""
    text = " ".join(str(topic or "").split()).casefold()
    return text[:NAME_CHARS]


def _takes_over(binding: Mapping[str, Any], picked: str) -> bool:
    """Whether this pick moves a topic binding held by another chat:  only a guessed one
    (AFC-1132)."""
    return binding.get("guessed") is True and picked in TOPIC_TAKEOVER_PICKS


def _binding_key(target: Target) -> tuple[str, str, str, int]:
    """One registry binding as a key:  the chat at one letter and generation on one host."""
    return (target.host, target.session_id, target.letter, target.generation)


# The shape of a code a pending file's rejected binding may carry, when the reader does not hold a
# list of codes (`_valid_rejected_binding`).
REJECTED_CODE_RE = re.compile(r"[a-z0-9][a-z0-9:_-]{0,79}")


def _valid_rejected_binding(value: object, codes: frozenset[str] | None) -> bool:
    """Whether a rejected binding is whole.  `codes` is the list its code must be in;  None
    checks only the code's shape, which is how the router reads its own pending files, so a
    file whose code a platform has since dropped from its list still loads and still excludes
    that chat for that wake."""
    if not isinstance(value, Mapping) or set(value) != {
        "host",
        "session_id",
        "letter",
        "generation",
        "code",
    }:
        return False
    host, session_id, letter, generation, code = (
        value["host"],
        value["session_id"],
        value["letter"],
        value["generation"],
        value["code"],
    )
    safe_host = isinstance(host, str) and (
        host == "" or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", host) is not None
    )
    return (
        safe_host
        and isinstance(session_id, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,511}", session_id) is not None
        and isinstance(letter, str)
        and re.fullmatch(r"[A-Z]{2}", letter) is not None
        and type(generation) is int
        and 1 <= generation <= 2**31 - 1
        and isinstance(code, str)
        and (REJECTED_CODE_RE.fullmatch(code) is not None if codes is None else code in codes)
    )


def _same_target_binding(target: Target, value: object) -> bool:
    return _valid_rejected_binding(value, None) and all(
        getattr(target, name) == value[name]
        for name in ("host", "session_id", "letter", "generation")
    )


def _order(entry: Mapping[str, Any]) -> tuple[float, str]:
    """Arrival order, with the id breaking a tie so every check agrees on who is first."""
    return entry["accepted_at"], entry["wake"]["wake_id"]


def _loadable(entry: object, wake_id: str) -> bool:
    """Whether a pending file holds a whole entry for this id, with every field a worker reads.
    A rejected binding's code is checked by its shape only (`_valid_rejected_binding`), so a file
    whose code a platform has since dropped from its list still loads."""
    if not isinstance(entry, dict):
        return False
    try:
        if entry["wake"]["wake_id"] != wake_id:
            return False
        Wake(**entry["wake"])
        if entry["pick"] is not None:
            _pick_from(entry["pick"])
        rejected = entry.get("rejected_targets", [])
        return (
            isinstance(entry["receipt_id"], str)
            and type(entry["accepted_at"]) in (int, float)
            and type(entry["next_at"]) in (int, float)
            and type(entry["attempts"]) is int
            and type(entry["failures"]) is int
            and type(entry.get("availability_wait_seconds", 0.0)) in (int, float)
            and entry.get("availability_wait_seconds", 0.0) >= 0
            and (
                "availability_since" not in entry
                or (
                    type(entry["availability_since"]) in (int, float)
                    and entry["availability_since"] >= entry["accepted_at"]
                )
            )
            and isinstance(entry.get("waiting_code", ""), str)
            and type(entry.get("repicks", 0)) is int
            and type(entry.get("parked", False)) is bool
            and type(entry.get("waiting_busy", False)) is bool
            and type(entry.get("busy_tries", 0)) is int
            and entry.get("busy_tries", 0) >= 0
            and type(entry.get("occupied_wait_seconds", 0.0)) in (int, float)
            and entry.get("occupied_wait_seconds", 0.0) >= 0
            and isinstance(rejected, list)
            and len(rejected) <= MAX_REJECTED_TARGETS
            and all(_valid_rejected_binding(binding, None) for binding in rejected)
            and isinstance(entry.get("receipt"), (dict, type(None)))
            and _turn_marks_ok(entry)
        )
    except (KeyError, TypeError, ValueError):
        return False


def _turn_marks_ok(entry: Mapping[str, Any]) -> bool:
    """Whether a pending file's turn marks are absent or whole:  `ride` and `turn` are objects
    of the shapes the router writes (module docstring, Turns), so a receipt can be made of them,
    and `busy_seen` is a bool.  An older router ignores these keys and still reads the in-flight
    mark beside them."""
    ride, turn = entry.get("ride"), entry.get("turn")
    if not isinstance(ride, (dict, type(None))) or not isinstance(turn, (dict, type(None))):
        return False
    if type(entry.get("busy_seen", False)) is not bool:
        return False
    if ride is not None and not (
        isinstance(ride.get("turn"), str)
        and isinstance(ride.get("head"), str)
        and type(ride.get("index")) is int
    ):
        return False
    if turn is None:
        return True

    def strings(value: object) -> bool:
        return isinstance(value, list) and all(isinstance(item, str) for item in value)

    message_ids = turn.get("message_ids")
    return (
        isinstance(turn.get("id"), str)
        and strings(turn.get("riders"))
        and isinstance(message_ids, list)
        and all(type(item) is int for item in message_ids)
        and (turn.get("carried") is None or strings(turn.get("carried")))
    )


def _pick_from(record: Mapping[str, Any]) -> Pick:
    known = {field.name for field in fields(Pick)}  # a file from an older router may have more
    values = {name: value for name, value in dict(record).items() if name in known}
    target = values.get("target")
    values["target"] = Target(**target) if target else None
    values["candidates"] = tuple(values.get("candidates") or ())
    return Pick(**values)


def _instant(value: object) -> float | None:
    """A registry time as epoch seconds, or None if it is not one.  Numbers, numeric strings and
    ISO strings with or without `Z` all occur;  a naive ISO string is UTC."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    except ValueError:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1:] in "Zz" else text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number / 1000 if number >= 1e11 else number  # milliseconds, from a JavaScript writer


def _bare_id(session_id: str) -> str:
    """A session id or a fragment of one as they are compared:  no `sess_` prefix, no hyphens."""
    return session_id.removeprefix(SESSION_PREFIX).replace("-", "")


def _is_sender(target: Target, wake: Wake) -> bool:
    """Whether this chat sent the wake:  its session id starts with the sender header's fragment,
    or its letter is the one the listener marked the wake with (`sender_letter`, AFC-949;  any
    generation of it).
    Every step of `pick` leaves such a chat out:  the letter, the session id, the issue, the topic
    and recency."""
    if wake.sender_letter and target.letter.upper() == wake.sender_letter:
        return True
    bare = _bare_id(wake.sender_fragment)
    return bool(bare) and _bare_id(target.session_id).startswith(bare)


def _named_session(wake: Wake, live: Mapping[str, Target]) -> str:
    """The one live chat the wake's session-id fragments name, or "".  A fragment that fits several
    chats names none, two fragments that name different chats name none, and the sender's own chat
    is never the one named."""
    named: set[str] = set()
    for fragment in wake.session_fragments:
        bare = _bare_id(fragment)
        fits = [sid for sid in live if bare in _bare_id(sid)]
        if len(fits) == 1 and not _is_sender(live[fits[0]], wake):
            named.add(fits[0])
    return named.pop() if len(named) == 1 else ""


def _pr_bound(row: Mapping[str, Any] | None, require_pr: str, generation: int = 0) -> bool:
    """Whether the registry row binds this PR (repo#number) to its session.

    The binding is written by the session's own seat lane (platform_letter's
    bind-pr), never by the relay caller.  A malformed entry proves nothing.
    An entry stamped with a generation counts only while the row is still on
    that generation:  a binding written before a letter re-issue is stale.
    """
    if not isinstance(row, Mapping):
        return False
    repo, _, number = require_pr.partition("#")
    for entry in row.get("bound_prs") or []:
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("repo") or "").casefold() != repo.casefold():
            continue
        try:
            if int(entry.get("number") or 0) != int(number):
                continue
        except (TypeError, ValueError):
            continue
        # The generation stamp is mandatory:  an unstamped or malformed entry
        # is not a wildcard, it proves nothing.
        entry_generation = entry.get("generation")
        if type(entry_generation) is not int or entry_generation != generation:
            continue
        return True
    return False


def _contracts_ok(
    wake: Mapping[str, Any], target: Target, answer: Mapping[str, Any] | None
) -> bool:
    """A turn member's attested exact-origin constraints, re-verified at gather time.

    The read is the one the head's check before delivery just made, so a turn adds no registry
    traffic:  the required session is this chat, the attested letter and generation still match
    the live row when the wake carries them, and the PR binding is stamped at the chat's live
    generation (`_pr_bound`).  A wake with no contracts passes;  one whose constraints no longer
    hold does not ride, it stays pending and leads or rides a later turn, never delivered on an
    unproven claim."""
    required_session = wake.get("required_session") or ""
    if required_session and required_session != target.session_id:
        return False
    require_letter = wake.get("require_letter") or ""
    if require_letter and require_letter != target.letter:
        return False
    require_generation = wake.get("require_generation") or 0
    if require_generation and require_generation != target.generation:
        return False
    require_pr = wake.get("require_pr") or ""
    if require_pr and not _pr_bound(answer, require_pr, target.generation):
        return False
    return True


def _issues_of(row: Mapping[str, Any]) -> list[tuple[str, float | None]]:
    """A registry record's `issues`, as (id, seen_at).  A record may have none, and a malformed
    item is skipped."""
    value = row.get("issues")
    if not isinstance(value, list):
        return []
    found: list[tuple[str, float | None]] = []
    for item in value[:MAX_ROW_ISSUES]:
        issue = item.get("id") if isinstance(item, Mapping) else None
        if isinstance(issue, str) and ISSUE_RE.fullmatch(issue):
            found.append((issue, _instant(item.get("seen_at"))))
    return found


def _row_time(row: Mapping[str, Any]) -> float | None:
    for name in RECENCY_FIELDS:
        found = _instant(row.get(name))
        if found is not None:
            return found
    return None


def _most_recent(targets: list[Target], seen: Mapping[str, float | None]) -> Target:
    """The newest of these chats.  One with no usable time sorts last;  the id breaks a tie."""

    def key(target: Target) -> tuple[bool, float, str]:
        when = seen.get(target.session_id)
        return when is None, -(when or 0.0), target.session_id

    return min(targets, key=key)


class Seats:
    """Every seat one service serves:  a `Router` for each seat that was built, a reason token for
    each registered seat that was not, and the registered seats whose module is not installed
    yet.  Nothing here is shared between seats but the port:  each Router keeps its own folder,
    queue, workers and receipts."""

    def __init__(
        self,
        routers: Sequence[Router] = (),
        down: Mapping[str, str] | None = None,
        not_installed: Iterable[str] = (),
    ) -> None:
        self.routers: dict[str, Router] = {}
        for router in routers:
            seat = router.platform.seat
            if not SEAT_RE.fullmatch(seat) or seat in self.routers:
                raise ValueError("Seats:  each router needs a seat tag of its own")
            self.routers[seat] = router
        self.down: dict[str, str] = {}
        for seat, reason in (down or {}).items():
            if not SEAT_RE.fullmatch(seat) or seat in self.routers:
                raise ValueError("Seats:  a seat is served or down, never both")
            self.down[seat] = str(reason) or "unknown"
        # A seat whose module is not there yet is not served and is not a fault:  it shows as
        # not installed and leaves the service's health alone (wake_service, Which seats).
        self.not_installed: set[str] = set()
        for seat in not_installed:
            if not SEAT_RE.fullmatch(seat) or seat in self.routers or seat in self.down:
                raise ValueError("Seats:  a seat is served, down or not installed, only one")
            self.not_installed.add(seat)

    def names(self) -> list[str]:
        return sorted({*self.routers, *self.down, *self.not_installed})

    def unserved(self, seat: str) -> str | None:
        """Why a known seat is not served, or None when it is served or unknown."""
        if seat in self.not_installed:
            return NOT_INSTALLED
        return self.down.get(seat)

    def seat_health(self, seat: str) -> tuple[int, dict[str, Any]]:
        """One seat's state:  reason tokens, and for a served seat only the other-seat count
        (`Router.other_seat_health`), the Mac route (`Router.mac_route`) and what that route last
        answered and last checked (`Router.route_answer_health`, `Router.route_check_health`);  never
        a value, never the destination and never the time of a read or of an answer:  health needs
        no key, that time would show when the seat was last woken, and the destination names a host.
        A check's own time is the one time said, since an operator asked for it."""
        router = self.routers.get(seat)
        if router is None:
            if seat in self.not_installed:
                return 503, {"seat": seat, "healthy": False, "reason": NOT_INSTALLED}
            reason = "seat-not-served:" + self.down.get(seat, "unknown")
            return 503, {"seat": seat, "healthy": False, "reason": reason}
        delivery = router.config.get("delivery_enabled") is True
        # The other-seat count is a warning beside the answer:  it never changes `healthy`.
        answer: dict[str, Any] = {"seat": seat, "delivery": delivery, **router.other_seat_health()}
        # The Mac route is a token beside the answer (AFC-836):  it never changes `healthy` either,
        # and it is there for an unhealthy seat too, so a missing destination is seen whatever
        # else is wrong.
        route = router.mac_route()
        if route is not None:
            answer["mac_route"] = route
            # What the route last answered, and its last check, sit beside the token.  Neither is
            # there before the first one in this process.
            answered = router.route_answer_health()
            if answered:
                answer["mac_route_answer"] = answered
            checked = router.route_check_health()
            if checked:
                answer["mac_route_check"] = checked
            # A Mac that stops answering leaves the seat healthy, and says so here (AFC-1071):
            # both fields are there only while it is true, so nothing that reads `healthy`
            # changes its answer.
            degraded = router.route_degraded()
            if degraded:
                answer["degraded"] = True
                answer["degraded_reason"] = degraded
        key, why = router.routine_key()
        if not key:
            reason = "routine-key-unavailable:" + why
            return 503, {**answer, "healthy": False, "reason": reason}
        if not registry_configured(router.env):
            # A router with no registry address or key can pick nothing, so it must not look
            # healthy.
            return 503, {**answer, "healthy": False, "reason": NOT_CONFIGURED}
        return 200, {**answer, "healthy": True}

    def health(self) -> tuple[int, dict[str, Any]]:
        """Every seat.  Healthy only when each seat that is installed is healthy and at least one
        is:  a seat not installed yet is listed and does not count against it."""
        every = {}
        for seat in self.names():
            state = dict(self.seat_health(seat)[1])
            state.pop("seat")
            every[seat] = state
        counted = [state for seat, state in every.items() if seat not in self.not_installed]
        healthy = bool(counted) and all(state["healthy"] for state in counted)
        answer: dict[str, Any] = {"healthy": healthy, "seats": every}
        # The seats whose Mac route is degraded (AFC-1071), named at the top so one read shows
        # it.  Absent when there is none, and `healthy` and the status do not change for it.
        degraded = sorted(seat for seat, state in every.items() if state.get("degraded") is True)
        if degraded:
            answer["degraded"] = degraded
        if hasattr(self, "upgrade_quiesced"):
            answer["upgrade_quiesced"] = self.upgrade_quiesced
        return (200 if healthy else 503), answer

    def start(self) -> None:
        """Start each seat's router.  One that cannot start (its folder cannot be read, say) is
        stopped and reported down;  the others start regardless."""
        for seat, router in sorted(self.routers.items()):
            try:
                router.start()
            except Exception as exc:  # noqa: BLE001 - one seat's fault stays that seat's
                router.stop(0.0)
                del self.routers[seat]
                self.down[seat] = "start-error-%s" % type(exc).__name__
                router._log(self.down[seat], "-")

    def stop(self) -> bool:
        """Stop every seat at once, each waiting up to its own `shutdown_wait_seconds` for its
        running deliveries, and answer whether all of them finished.  Each seat's wait is bounded
        from one shared start, so the whole stop takes at most the longest seat's wait plus
        STOP_MARGIN_SECONDS.  A seat whose stop has not returned by then counts as not finished:
        its deliveries are left to the replay, which closes them as interrupted."""
        finished: dict[str, bool] = {}
        default = ROUTER_DEFAULTS["shutdown_wait_seconds"]
        waits = {
            seat: float(router.config.get("shutdown_wait_seconds", default))
            for seat, router in self.routers.items()
        }

        def one(seat: str, router: Router) -> None:
            finished[seat] = router.stop(waits[seat])

        threads = {
            seat: threading.Thread(target=one, args=(seat, router), daemon=True)
            for seat, router in self.routers.items()
        }
        began = time.monotonic()
        for thread in threads.values():
            thread.start()
        for seat, thread in threads.items():
            deadline = began + waits[seat] + STOP_MARGIN_SECONDS
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        done = {
            seat: finished.get(seat, False) and not threads[seat].is_alive() for seat in threads
        }
        for seat in sorted(seat for seat, ok in done.items() if not ok):
            self.routers[seat]._log("shutdown-left-deliveries-running", "-")
        return all(done.values())


def make_handler(target: Router | Seats) -> type[BaseHTTPRequestHandler]:
    """The HTTP handler for one service:  each path goes to the seat it names (module docstring,
    One process, a router per seat).  A single Router is served as the only seat."""
    seats = target if isinstance(target, Seats) else Seats([target])
    limit = REQUEST_TIMEOUT

    class Handler(BaseHTTPRequestHandler):
        timeout = limit  # a client that goes silent cannot hold a thread

        def setup(self) -> None:
            super().setup()
            # The socket timeout restarts on every byte, so a client that dribbles its headers or
            # its body needs one deadline for the whole request.
            self._deadline = threading.Timer(limit, self._cut_off)
            self._deadline.daemon = True
            self._deadline.start()

        def finish(self) -> None:
            self._deadline.cancel()
            super().finish()

        def _cut_off(self) -> None:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        def log_message(self, fmt: str, *args: Any) -> None:  # the default prints paths
            pass

        def _answer(self, code: int, payload: Mapping[str, Any]) -> None:
            body = (json.dumps(payload) + "\n").encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                self.close_connection = True  # the client left, or the deadline cut it off

        def _router_for(self, seat: str) -> Router | None:
            """The seat's router, or None once a 404 (nobody registered it) or a 503 (it is
            registered and not served, with why) has been answered."""
            router = seats.routers.get(seat)
            if router is not None:
                return router
            reason = seats.unserved(seat)
            if reason is None:
                self._answer(404, {"error": "not found"})
            else:
                self._answer(503, {"error": "the seat %s is not served (%s)" % (seat, reason)})
            return None

        def _authorized(self, router: Router) -> str:
            """An authenticated capability, never a caller-selected scope."""
            key, why = router.routine_key()
            service_key, _ = router.review_key()
            given = (self.headers.get("Authorization") or "").encode("utf-8")
            if service_key and hmac.compare_digest(given, ("Bearer " + service_key).encode()):
                if key and hmac.compare_digest(key, service_key):
                    self._answer(503, {"error": "service and routine credentials must differ"})
                    return ""
                return REVIEW_ALERT_SCOPE
            if key and hmac.compare_digest(given, ("Bearer " + key).encode()):
                return "routine"
            # Without the routine key this cannot tell a bad bearer from a good one, so it answers
            # 503, which the listener retries, even when the review-alert key is there (AFC-1113).
            self._answer(
                401 if key else 503,
                {"error": "bad bearer" if key else "the routine key is unavailable (%s)" % why},
            )
            return ""

        def do_GET(self) -> None:
            path = self.path or ""
            if path == "/health":
                self._answer(*seats.health())
                return
            found = HEALTH_PATH_RE.fullmatch(path)
            if found:
                if found.group(1) in seats.names():
                    self._answer(*seats.seat_health(found.group(1)))
                else:
                    self._answer(404, {"error": "not found"})
                return
            found = ROUTE_CHECK_PATH_RE.fullmatch(path)
            if found:
                router = self._router_for(found.group(1))
                if router is None:
                    return
                scope = self._authorized(router)
                if not scope:
                    return
                if scope != "routine":
                    self._answer(403, {"error": "the routine key checks the route"})
                    return
                self._answer(*router.route_check())
                return
            found = PENDING_PATH_RE.fullmatch(path)
            if found:
                router = self._router_for(found.group(1))
                if router is None:
                    return
                scope = self._authorized(router)
                if not scope:
                    return
                if scope != "routine":
                    self._answer(403, {"error": "the routine key reads the queue"})
                    return
                self._answer(200, {"seat": found.group(1), **router.pending_health()})
                return
            found = RECEIPT_PATH_RE.fullmatch(path)
            if not found:
                self._answer(404, {"error": "not found"})
                return
            router = self._router_for(found.group(1) or LEGACY_RECEIPT_SEAT)
            if router is None:
                return
            scope = self._authorized(router)
            if not scope:
                return
            record = router.receipt(found.group(2))
            if scope == REVIEW_ALERT_SCOPE and (
                record is None or record.get("credential_scope") != REVIEW_ALERT_SCOPE
            ):
                self._answer(404, {"error": "no such wake"})
                return
            if record is None:
                self._answer(404, {"error": "no such wake"})
            else:
                self._answer(200, record)

        def do_POST(self) -> None:
            found = WAKE_PATH_RE.fullmatch(self.path or "")
            if not found:
                self._answer(404, {"error": "not found"})
                return
            seat = found.group(1)
            router = self._router_for(seat)
            if router is None:
                return
            scope = self._authorized(router)
            if not scope:
                return
            raw_length = (self.headers.get("Content-Length") or "").strip()
            if not raw_length.isdigit() or len(raw_length) > 9:
                self._answer(400, {"error": "Content-Length missing or malformed"})
                return
            length = int(raw_length)
            if length <= 0 or length > MAX_BODY:
                self._answer(413, {"error": "body size refused"})
                return
            raw_body = self.rfile.read(length)
            if len(raw_body) != length:
                self.close_connection = True  # cut off part way:  never act on part of a body
                return
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._answer(400, {"error": "body is not JSON"})
                return
            if not isinstance(payload, dict) or payload.get("contract") != CONTRACT:
                self._answer(400, {"error": "unknown contract"})
                return
            if str(payload.get("seat") or "") != seat:
                self._answer(403, {"error": "seat mismatch"})
                return
            if not WAKE_ID_RE.fullmatch(str(payload.get("wake_id") or "")):
                self._answer(400, {"error": "wake_id missing or malformed"})
                return
            require_session = str(payload.get("require_session") or "")
            if require_session and not SESSION_ID_RE.fullmatch(require_session):
                self._answer(400, {"error": "require_session malformed"})
                return
            require_letter = str(payload.get("require_letter") or "")
            if require_letter and not REQUIRE_LETTER_RE.fullmatch(require_letter):
                self._answer(400, {"error": "require_letter malformed"})
                return
            require_generation = payload.get("require_generation")
            if require_generation is not None and (
                type(require_generation) is not int or require_generation < 1
            ):
                self._answer(400, {"error": "require_generation malformed"})
                return
            require_pr = str(payload.get("require_pr") or "")
            if require_pr and not REQUIRE_PR_RE.fullmatch(require_pr):
                self._answer(400, {"error": "require_pr malformed"})
                return
            # The listener's mark on one chat's tag of a sibling chat (AFC-949):  a pair or nothing.
            sender_letter = payload.get("sender_letter")
            if sender_letter not in (None, "") and not (
                type(sender_letter) is str and SENDER_LETTER_RE.fullmatch(sender_letter)
            ):
                self._answer(400, {"error": "sender_letter malformed"})
                return
            if getattr(seats, "upgrade_quiesced", False) and payload.get("test") is not True:
                self._answer(503, {"error": "upgrade intake quiesced"})
                return
            reserved = str(payload.get("wake_id") or "").startswith("ra-")
            if scope == REVIEW_ALERT_SCOPE:
                if not (
                    reserved
                    and require_session
                    and require_letter
                    and type(require_generation) is int
                    and require_generation > 0
                    and require_pr
                    and payload.get("channel") == REVIEW_ALERT_SCOPE
                ):
                    self._answer(403, {"error": "service requires exact-session generation wake"})
                    return
            elif reserved:
                self._answer(403, {"error": "reserved service wake namespace"})
                return
            wake = wake_from_payload(payload, router.platform.mention)
            if scope == REVIEW_ALERT_SCOPE:
                # Only the review service's own scope may name an alert kind and head.
                alert = review_alert_fields(payload) if require_pr else {}
                wake = replace(
                    wake,
                    credential_scope=REVIEW_ALERT_SCOPE,
                    source_event=source_event(payload.get("source_event"), wake),
                    alert_kind=alert.get("alert_kind", ""),
                    alert_head=alert.get("alert_head", ""),
                    alert_older_head=alert.get("alert_older_head", False),
                )
                if (
                    payload.get("test") is not True
                    and wake.message_id == 0
                    and not direct_text(wake)
                ):
                    # No Zulip message and nothing to build the prompt from:  a chat would be
                    # told to read message 0.  Refused before anything is kept (AFC-976).
                    self._answer(400, {"error": "review alert without a message needs alert_kind"})
                    return
            if payload.get("test") is True:
                self._answer(200, router.test_answer(wake))
                return
            status, answer = router.accept(wake, from_person=payload.get("owner") is True)
            self._answer(status, answer)

    return Handler


def serve(target: Router | Seats, bind: str, port: int, *, start_quiesced: bool = False) -> int:
    """Run every seat's router on one port.  A seat starts without its routine key or its
    registry address, since both come from Infisical, which may be down at start.  Without the
    key it refuses its requests with 503;  without the registry it picks nothing (each wake is a
    bounded `registry-not-configured` retry);  either way /health answers 503 with the reason, so
    the router never looks healthy while it cannot work, and it takes the values once a refresh
    reads them.  The port is bound before anything is replayed, so a second instance stops there
    and touches no pending wake.  SIGTERM closes the port, stops new work and waits for running
    deliveries, in every seat at once."""
    seats = target if isinstance(target, Seats) else Seats([target])
    try:
        server = ThreadingHTTPServer((bind, port), make_handler(seats))
    except OSError as exc:
        raise SystemExit(
            "wake-router: cannot bind %s:%d (%s)" % (bind, port, type(exc).__name__)
        ) from None
    server.daemon_threads = True

    def on_term(_signum: int, _frame: object) -> None:
        # shutdown() waits for serve_forever, which is this same thread, so it needs its own.
        threading.Thread(target=server.shutdown, daemon=True).start()

    seats.upgrade_quiesced = start_quiesced
    activation = threading.Event()
    activation_stop = threading.Event()
    expected_seats = set(seats.routers)

    def activate(_signum, _frame):
        activation.set()  # The signal handler never starts workers or mutates router state.

    def activation_worker():
        activation.wait()
        if activation_stop.is_set() or not start_quiesced:
            return
        seats.start()  # This one thread runs once, even when multiple signals arrive.
        ready = set(seats.routers) == expected_seats and not seats.down
        if ready and seats.health()[0] == 200:
            seats.upgrade_quiesced = False

    activation_thread = threading.Thread(target=activation_worker, daemon=True)
    if start_quiesced:
        activation_thread.start()
    prior_activation = signal.signal(signal.SIGUSR1, activate)
    previous = signal.signal(signal.SIGTERM, on_term)
    try:
        if not start_quiesced:
            seats.start()
        served = ", ".join(sorted(seats.routers)) or "none"
        unserved = {
            **seats.down,
            **{seat: NOT_INSTALLED for seat in seats.not_installed},
        }
        down = ", ".join("%s (%s)" % item for item in sorted(unserved.items())) or "none"
        print(
            "wake-router listening on %s:%d for seats %s;  not served:  %s"
            % (bind, port, served, down),
            flush=True,
        )
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        activation_stop.set()
        activation.set()
        if start_quiesced:
            # Serialize shutdown after any replay/start, but bound the wait:  a hung start
            # must not hold SIGTERM past the unit's TimeoutStopSec, and a late start adds
            # no worker, because a router that is stopping starts none.
            activation_thread.join(timeout=ACTIVATION_JOIN_TIMEOUT)
            if activation_thread.is_alive():
                print(
                    f"wake-router: activation did not finish within {ACTIVATION_JOIN_TIMEOUT:g}s;"
                    " shutdown continues",
                    file=sys.stderr,
                    flush=True,
                )
        seats.stop()
        signal.signal(signal.SIGTERM, previous)
        signal.signal(signal.SIGUSR1, prior_activation)
    return 0
