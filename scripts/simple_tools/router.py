"""Routing for the listener daemon:  classify one message for one seat and decide where it goes.

Pure functions over plain data, no I/O, so every rule is unit-tested directly.  The daemon owns
dedupe (cursor and ring), the files, the coalescing and the budgets.

Steps (design section 2), for each (seat, message) pair:

  1. Drop a muted topic unless the message is `direct` or a DM.
  2. Classify:  own, owner, eligible, direct, fleet, wildcard, dm, wake_tag, stale, reply_to,
     reply_to_chat.  `fleet` is the fleet-wide wake:  a stream-wide wildcard (`@**all**`) in
     #work-in-progress > `fleet` (owner 2026-10-09: there is no `fleet` user group and none will be
     made).  A wildcard anywhere else is only `wildcard`.  `reply_to_chat` is the liberal wake below.
  3. Own posts go to other leases on the topic as passive sibling items.  Never inbox, never wake.
  4. A leased topic:  every live lease on it gets the item, interrupt or passive.  Done.
  5. A mention-class item in an unleased topic goes to the one live, wake-capable claude-code
     lease with `mentions` (latest owner prompt, then newest), and the seat-inbox copy is marked
     delivered_to.  No wake follows.
  6. Otherwise the seat inbox, if direct, dm, fleet, owner, wildcard or a followed topic.
  7. The wake prefilter, for seat-inbox items only.

OWNER topics (open-loops C6, owner 2026-10-11):  a topic whose name starts `OWNER ` (a resolved check mark in
front does not hide it) is where a decision waits on the owner.  Nothing a peer posts there wakes anyone:
a bot's direct mention, wildcard or `re=` reply is not eligible, so it reaches no lease as an interrupt and
no seat as a wake, and a seat that reads its inbox still sees it.  The one carve-out is the needs-owner
notifier's directed note ("Jay replied"):  a message from CLAUDE's bot whose tag starts `[CLAUDE\u00b7needsown\u2192`.
It is an ordinary mention and wakes the filer, under the same peer budgets, loop guard and stale rule.  The
owner's own message there wakes only the seats it mentions (a human client, as everywhere).

Sender classes (design of #2671):  a sender's class is a positive match, never the absence of
another class's marker.  The owner is `owner_user_id` posting from a human Zulip client (decision
5, below).  A fleet agent is a bot whose Zulip `bot_type` is generic (1) or outgoing webhook (3):
the type alone decides, so a bot counts however it is registered, owned or named, and no roster,
seat list or ownership set is consulted for the classification.  Not a fleet agent is a bot of one
of the other two types:  an incoming webhook bot (2) is disregarded entirely — the router drops
its messages at classification, so they reach no lease, no seat inbox and no wake — and an
embedded bot (4) is captured exactly as before and never wakes.  A person other than the owner,
and a sender the realm user list cannot resolve to a bot type, match no class and take the same
capture-only path as before.  A fleet agent's DM wakes the seat like a direct mention (owner
2026-10-09:  "everyone should be able to DM to wake anyone else or tag to wake anyone else"):
peer budgets, the loop guard and the stale rule all apply.  A peer wake is still peer data, never
owner authority.  The Operator is a class of its own, by its pinned `operator_user_id` like the
owner's class:  the daemon's service bot is not a fleet agent seat, so the type match does not
classify it, and its posts are eligible only through the `·route` exception below, exactly as
before — its status DMs must never wake a seat (owner 2026-10-29, the loop guard).

Owner (decision 5, confirmed 2026-10-07):  the sender is `owner_user_id` AND the message's
`client` is a human Zulip app.  A post with the owner's account from any other client (an API
key) is not the owner, not eligible, and flagged `owner_api`.  The `client` is what the sending
request reports, so this catches honest API use but cannot stop someone holding the owner's key
from claiming a human client:  owner priority is a routing hint, never authority for a side
effect.

The Dec 10 2026 rule (owner ruling, replacing Oct 27):  every `@all` needs Jay's explicit approval for
that specific post, every time.  There is no own-judgment exception, and otherwise a bot tags only the
seats that must act.  A fleet bot's `@all` still wakes like the owner's, under peer budgets, the loop guard
and the stale rule:  `peer_broadcast` is the class for it, and the daemon treats it like the
owner's broadcast for the fanout and the inbox copy.  The listener keeps the book:  when a bot's
`@all` is not explained to Jay within ten minutes, the held-alert seat DMs Jay a reminder
(`broadcast_audit.py`).

The broadcast tokens (owner, Oct 27 2026):  `@all`, `@channel` and `@stream` all count exactly
like `@all`; `@everyone` on its own is still inert.  `@topic` is not a broadcast token and never
was.  A silent `@_**all**` (an escaped mention) is not a token either:  the leading underscore
keeps it out of the wildcard set, and a message that carries no token is ordinary text.

Replies wake the chat they answer (owner, Nov 10 2026):  "if anything I'd want it to be more liberal with
what it considered a wake like a reply to a post that didn't have address to any chat thread", "too many
wakes ais not my concern and I long for the day that I am annoyed by too many wakes", and for the core
case "if someone comments a reply to someone that tagged tehm".  Seat S has a chat (header letter AA) that
tagged seat T in a topic, and T's chat answers there without tagging anyone:  that wakes S, with letter AA.
The class is `reply_to_chat` and it is computed from the topic ledger (`TopicLedger` in this file, fed by the
daemon):  an eligible, fresh, untagged stream post wakes every seat that posted earlier in the topic, other
than its own sender, as the seat's most recent chat there (preferring one that tagged the sender's seat).
It is a wake like a direct mention for the leases, the seat inbox, a routine seat's router, the stale rule,
the no-wake marker and the presence topics, and nothing throttles it:  no new budget, cap or loop guard.
"""

from __future__ import annotations

import bisect
import collections
import re
import threading
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from . import wake_router as WR
from .identity import canonical_seat, seat_tag_for
from .live import is_presence, topic_key
from .service_identity import SERVICE_SEATS
from .zulip import DEFAULT_CHANNEL

INTERRUPT = "interrupt"
PASSIVE = "passive"
WILDCARD_FLAGS = ("wildcard_mentioned", "stream_wildcard_mentioned", "topic_wildcard_mentioned")
# The one place a wildcard is the fleet-wide wake (owner 2026-10-09).  The realm
# renamed the channel on Oct 22, 2026, and the `fleet` topic moved with it.  It
# reads the one canonical default rather than repeating the literal, so the next
# rename cannot leave the wake guard naming a channel the default no longer posts to.
FLEET_WAKE_CHANNEL = DEFAULT_CHANNEL
FLEET_WAKE_TOPIC = "fleet"
FLEET_WAKE_KEY = topic_key(FLEET_WAKE_CHANNEL, FLEET_WAKE_TOPIC)
_BROADCAST_TOKEN_RE = re.compile(
    r"(?<![\\\w*])@(?:\*\*(all|everyone|channel|stream)\*\*|(all|everyone|channel|stream)\b(?![-\w*]))",
    re.IGNORECASE,
)
#: The tokens that mean "wake the fleet" (owner, Oct 27 2026):  `@all`, `@channel` and `@stream`
#: count exactly like `@all`.  `@everyone` is NOT one of them:  on its own it lands unread in
#: every bot's inbox and wakes nobody.
BROADCAST_TOKENS = frozenset({"all", "channel", "stream"})
_WAKE_TAG_RE = re.compile(r"^\s*\[[A-Za-z0-9_-]+·wake\b")
# A route post (`[CLAUDE·route→CODEX] re=N`):  a wake seat paged another seat on the owner's behalf.  It
# counts on the loop guard like a wake reply, but it never blocks the wake of the seat it mentions.
_ROUTE_TAG_RE = re.compile(r"^\s*\[[A-Za-z0-9_-]+·route\b")
_REPLY_TO_RE = re.compile(r"(?:^|\s)re=(\d+)\b")
_CODE_BLOCK_RE = re.compile(r"(?ms)^(```|~~~).*?(^\1\s*$|\Z)")
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
_QUOTE_LINE_RE = re.compile(r"(?m)^\s*>.*$")
# The OWNER-topic rule.  Zulip groups topic names without case, and its resolved check mark sits in front of the name.
OWNER_TOPIC_PREFIX = "owner "
_RESOLVED_MARKS = ("\u2714\ufe0f", "\u2714")
# The notifier's directed note (`simple-chat --as CLAUDE --session needsown post --to SEAT`) is tagged `[CLAUDE\u00b7needsown\u2192SEAT]`.
NOTE_SENDER_SEAT = "CLAUDE"
_NOTE_TAG_RE = re.compile(r"^\s*\[CLAUDE\u00b7needsown\s*(?:\u2192|->)\s*")

#: The no-wake marker (owner ask, relayed by Jet on 2026-10-21, Zulip 633790364):  a leading
#: eyes emoji on a message means "never wake anyone".  The message stays readable in Zulip, and
#: native human Zulip notifications are a separate system that this does not touch.  Both
#: spellings are accepted, because Zulip's own emoji picker writes the shortcode and a pasted
#: character arrives as itself.  Policy 2026-11-05:  the marker suppresses Operator and peer
#: wakes.  An @-mentioned or DM'd seat still gets the post in its inbox.
NO_WAKE_MARKER = ":eyes:"
NO_WAKE_MARKERS = (":eyes:", "\U0001f440")
_NO_WAKE_RE = re.compile(r"^\s*(?:%s)" % "|".join(re.escape(m) for m in NO_WAKE_MARKERS))
#: One leading bracket seat tag.  Legacy: `[MM\u00b7session8] `, `[MM] `, `[MM\u2192CODEX] `.
#: Compact post intro (Policy 2026-11-05; open folder since v4.15): `[JET 📂AFC]`, `[MM: HH.1.M 📂AFC,OPS]`,
#: `[GB-PLUMBER 📂AFC →CODEX]`, bare `[MM: HH.1.M →CODEX]`.  Either folder glyph matches, and a
#: lettered tag needs no folder at all.  The marker may sit before the bracket or just after it.
_SEAT_TAG_PREFIX_RE = re.compile(
    r"^\s*\["
    r"(?P<seat>[A-Z0-9][A-Z0-9_-]*)"
    r"(?:"
    r"(?P<session>\u00b7[^\]]*?)(?:\u2192[^\]]*)?\]"
    r"|"
    r"(?:\s*\u2192[^\]]*)?\]"
    r"|"
    r"(?P<thread>\s*:\s*[A-Za-z0-9]+(?:[.-]\d+[.-][MSCA]))?"
    r"(?:\s*[📁📂][^\]]*|\s*(?:\u2192|->)[^\]]*)?\]"
    r")"
    r"\s*"
)
# A compact intro on the first content line.  Space before either folder glyph, repos after it, optional
# multi-thread `: LL.#.H` (periods or the legacy hyphen form), optional `→` recipients.
_COMPACT_INTRO_RE = re.compile(
    r"^(?P<marker>(?:👀|:eyes:)\s*)?"
    r"\[(?P<seat>[A-Z0-9][A-Z0-9_-]*)"
    r"(?P<thread>\s*:\s*[A-Za-z0-9]+(?:[.-]\d+[.-][MSCA]))?"
    r"(?:\s+[📁📂]|\s*(?=\u2192|->))(?P<after>[^\]]*)\]"
)
# A header that names one chat and lists no usable folder (`[CLAUDE: XY.3.S]`, or a folder list the compact
# intro refuses, such as an empty one).  A Zulip header needs no folder
# list, so this names its chat as surely as a compact intro does.  The full token is required.
_LETTER_ONLY_HEADER_RE = re.compile(
    r"^(?P<marker>(?:👀|:eyes:)\s*)?"
    r"\[(?P<seat>[A-Z0-9][A-Z0-9_-]*)"
    r"(?P<thread>\s*:\s*[A-Z]{2}[.-]\d+[.-][MSCA])(?:[^\S\r\n]*[📁📂][^\]\r\n]*)?[^\S\r\n]*\]"
)
_FOLDER_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_SESSION_TAG_ENDS = ("]", "\u2192", "->", " ", ":", "\t", "\u200a")

# Reply wakes.  A loud mention:  `@**Name**`, `@**Name|id**` or a user group `@*group*`.  A silent one
# (`@_**Name**`) has the underscore between the at sign and the stars, so it matches neither pattern.
_LOUD_MENTION_RE = re.compile(r"(?<![\\\w*])@(?:\*\*[^*\n]+\*\*|\*[^*\s][^*\n]*\*)")
_MENTION_NAME_RE = re.compile(r"(?<![\\\w*])@\*\*([^*|\n]+?)(?:\|\d+)?\*\*")


#: A plain @SEAT tag (`@MC`, `@CODEX`):  the tag in any ASCII case, not the tail of a word, an
#: address, a path or an escape (`jay@MC`, `/x/@MC`, `\@MC`), and not the start of a longer
#: token (`@MCX`, `@MC-BUILD`, `@MC|123`), and not the start of a domain-like continuation
#: (`@MC.example`), while a sentence-ending dot still counts (`look, @MC.`).  The same boundary
#: set the letter router uses for its
#: plain at-form (NOT_A_TAIL).  A plain unprefixed name (`MC`, `Codex`) is a reference and never
#: matches here.
def plain_at_seat(visible: str, seat: str) -> bool:
    """Is the seat's tag written as a plain @SEAT in text already outside code and quotes?
    (Jay, Nov 12 2026:  a plain @SEAT wakes the seat, in addition to the @**Name** mention.)"""
    tag = str(seat or "").strip()
    if not tag:
        return False
    return bool(
        re.search(r"(?<![\w@*/.\\])@(?ai:%s)(?![\w|-])(?!\.[\w|-])" % re.escape(tag), visible)
    )


_THREAD_LETTER_RE = re.compile(r"\s*:\s*([A-Za-z0-9]+)")
_THREAD_GEN_RE = re.compile(r"\s*:\s*[A-Za-z0-9]+[.-]([1-9][0-9]*)(?:[.-][A-Za-z])?(?![A-Za-z0-9])")
MAX_LETTER_LENGTH = 8
_LEGACY_ARROW_RE = re.compile(r"(?:\u2192|->)([^\]]*)\]")
#: Seats that never get a reply wake:  the deterministic service seats (the Operator).  A service seat is
#: not a chat:  its posts are its own alerts and notes, there is no chat to wake, and it answers nobody
#: (owner ruling, Nov 10 2026).  They are already kept out of the eligible senders (config.fleet_tags).
NO_REPLY_WAKE_SEATS = SERVICE_SEATS


def _sender_seat_tag(message: Mapping[str, Any]) -> str | None:
    """The seat tag the sender signs its posts with (`MM`, `CLAUDE`), or None when the sender is
    not a seat bot and so has no tag of its own."""
    email = message.get("sender_email")
    if not email:
        return None
    return seat_tag_for({"is_bot": True, "email": email})


def _real_repo_codes(blob: str) -> list[str]:
    """Repo codes in a folder list.  Empty when the list is empty or malformed.

    FLEET is not a folder code.  OPS is Fleet-OPS and counts.  One bad segment
    rejects the whole list, so a trailing comma or a `→` left in the repo side fails.
    """
    text = str(blob or "").strip()
    if not text:
        return []
    real: list[str] = []
    for part in (piece.strip() for piece in text.split(",")):
        if not _FOLDER_TOKEN_RE.match(part):
            return []
        if part.upper() == "FLEET":
            continue
        real.append(part)
    return real


def parse_leading_compact_intro(content: str) -> dict[str, Any] | None:
    """The compact post intro when `content` opens with one, else None.

    Keys: marker, seat, thread, repos, peers, rest.  `repos` keeps the seat's
    spelling (`ST, CTS` stays).  `peers` is the `→` / `->` list.  A folder list that
    is empty, malformed, or only FLEET is not an intro.
    """
    text = str(content or "").lstrip()
    match = _COMPACT_INTRO_RE.match(text)
    if not match:
        return None
    after = match.group("after") or ""
    pieces = re.split(r"\s*(?:→|->)\s*", after, maxsplit=1)
    repos = pieces[0].strip()
    if not _real_repo_codes(repos):
        # A bare-arrow intro (`[SEAT → PEER]`) carries no folder list; it is
        # still an intro, with the arrow list as its peers.
        if len(pieces) <= 1 or not after.strip().startswith(("→", "->")):
            return None
        repos = ""
    peers = []
    if len(pieces) > 1:
        peers = [p.strip() for p in re.split(r"\s*,\s*", pieces[1]) if p.strip()]
    return {
        "marker": match.group("marker") or "",
        "seat": match.group("seat"),
        "thread": match.group("thread") or "",
        "repos": repos,
        "peers": peers,
        "rest": text[match.end() :],
    }


def header_letter(thread: str) -> str:
    """The session letter of a compact intro's `thread` group (`: AA.1.S` gives `AA`), "" when it has none.
    A real letter is a pair or less:  anything over `MAX_LETTER_LENGTH` characters is not one, and it
    travels in a wake body, so it is dropped here."""
    match = _THREAD_LETTER_RE.match(thread or "")
    letter = match.group(1).upper() if match else ""
    return letter if len(letter) <= MAX_LETTER_LENGTH else ""


def leading_chat_header(content: str) -> dict[str, Any] | None:
    """`marker`, `seat` and `thread` of the header `content` opens with when it can name a chat:  a
    compact intro, or a header naming a full letter token.  Only the reads that ask which chat wrote a post use this;
    `parse_leading_compact_intro` keeps its own meaning, because the CLI rebuilds an intro from it."""
    intro = parse_leading_compact_intro(content)
    if intro:
        return intro
    match = _LETTER_ONLY_HEADER_RE.match(str(content or "").lstrip())
    if not match:
        return None
    return {
        "marker": match.group("marker") or "",
        "seat": match.group("seat"),
        "thread": match.group("thread"),
    }


def header_generation(thread: str) -> int | None:
    """The positive generation of a compact intro's `thread` group (`: AA.5.S` or `: AA-5-S` gives `5`),
    or None when it has none or its letter is not a valid session letter."""
    if not header_letter(thread):
        return None
    match = _THREAD_GEN_RE.match(thread or "")
    return int(match.group(1)) if match else None


def header_peers(content: str) -> list[str]:
    """The seats a post's leading tag addresses with `→`:  the compact intro's list, else a legacy tag's
    (`[CLAUDE·aa→CODEX]`).  Empty when the post opens with no tag or the tag names nobody."""
    intro = parse_leading_compact_intro(content)
    if intro:
        return list(intro["peers"])
    text = _without_leading_no_wake(content)
    tag = _SEAT_TAG_PREFIX_RE.match(text)
    arrow = _LEGACY_ARROW_RE.search(tag.group(0)) if tag else None
    if not arrow:
        return []
    return [p.strip() for p in re.split(r"\s*,\s*", arrow.group(1)) if p.strip()]


def bracket_names_seat(content: str, me: SeatIdentity) -> bool:
    """Is this seat named in the recipient list of the post's leading bracket intro?

    Only the list after the arrow counts (`header_peers`):  the sender's own tag before it
    (`[CLAUDE: AA.1.S ...]`) is the sender's, never a recipient.  An item names the seat when it
    is the seat's tag or its mention name, in any ASCII case, with or without an `@`, a mention
    wrapper (silent included:  the fleet's posting tools make a bot's header mention silent) or a
    session letter after it (`CODEX BB.1.M`) - the same shapes `header_letters` reads for letter
    routing, except that the name alone, which addresses no chat, still names the seat.  The
    header is parsed only at the very start of the post, so a bracket inside code or a quote can
    never name anyone.
    """
    known = [re.escape(n) for n in dict.fromkeys((me.full_name, me.seat)) if n]
    if not known:
        return False
    name = "(?ai:%s)" % "|".join(known)
    item = re.compile(
        r"[ \t]*(?:@_?\*\*%s(?:\|\d+)?\*\*|@?%s)"
        r"(?:[ \t]+[A-Z]{2}(?:\.[0-9]+\.[A-Z])?)?[ \t]*" % (name, name)
    )
    return any(item.fullmatch(peer) for peer in header_peers(content))


def mentioned_names(visible: str) -> list[str]:
    """The names of the users loudly mentioned (`@**Name**`, `@**Name|id**`) in text that is already
    outside code and quotes."""
    return [m.group(1).strip() for m in _MENTION_NAME_RE.finditer(visible)]


def tags_anyone(content: str) -> bool:
    """Does this post address anyone?  A `→` list in its leading tag, a loud mention of a user or a group
    (the owner and any bot included), or a broadcast token (`@all`, `@channel`, `@stream`, and `@everyone`
    too), outside code and quotes.  A silent mention (`@_**Name**`) addresses nobody."""
    visible = outside_code(content)
    return bool(
        header_peers(content)
        or _LOUD_MENTION_RE.search(visible)
        or _broadcast_tokens_visible(visible)
    )


def topic_post(
    message: Mapping[str, Any], *, seat: str = "", names: Mapping[str, str] | None = None
) -> TopicPost | None:
    """The topic-ledger entry for one stream message, or None for a direct message or one with no id.

    `seat` is the sender's seat tag when the sender is a fleet bot and "" otherwise (the daemon decides,
    from the realm user list, never from the message).  `names` maps a fleet bot's full name, case-folded,
    to its seat tag, so a loud `@**Name**` mention reads as a tagged seat.  The post's session letter is
    read from its own header only when that header names the sender's own seat:  a bot cannot sign as
    another seat's chat.  Seats tagged are the header's `→` list and the fleet bots mentioned loudly."""
    message_id = message.get("id")
    if (
        message.get("type") == "private"
        or not isinstance(message_id, int)
        or isinstance(message_id, bool)
    ):
        return None
    content = str(message.get("content") or "")
    names = names or {}
    letter = ""
    generation: int | None = None
    intro = leading_chat_header(content)
    if intro and seat and canonical_seat(intro["seat"]) == seat:
        letter = header_letter(intro["thread"])
        if letter:
            generation = header_generation(intro["thread"])
    tagged = {names.get(p.casefold()) or canonical_seat(p) for p in header_peers(content)}
    for name in mentioned_names(outside_code(content)):
        if names.get(name.casefold()):
            tagged.add(names[name.casefold()])
    sender = message.get("sender_id")
    return TopicPost(
        message_id,
        sender if isinstance(sender, int) and not isinstance(sender, bool) else None,
        seat,
        letter,
        frozenset(t for t in tagged if t),
        generation,
    )


def _without_leading_no_wake(content: str) -> str:
    """Content with one leading no-wake marker removed, then left-stripped."""
    text = str(content or "").lstrip()
    match = _NO_WAKE_RE.match(text)
    if not match:
        return text
    return text[match.end() :].lstrip()


def _seat_of_prefix(prefix: str) -> str:
    """Seat name from a session prefix `[SEAT` or `[SEAT·tag`."""
    body = prefix.removeprefix("[")
    for sep in ("\u00b7", ":", " ", "\u2192", "->"):
        if sep in body:
            body = body.split(sep, 1)[0]
            break
    return body


def content_matches_session_prefix(content: str, prefix: str | None) -> bool:
    """True when `content` leads with this session's tag or with its compact intro.

    `[SEAT·session` followed by `]`, `→`, `->`, a space, or `:` still matches, so
    a sibling whose tag merely begins the same way does not.  A leading 👀 does
    not hide the tag.  A compact intro matches a session prefix only when the
    bracket also carries that session id, so one seat's sessions stay distinct.
    A prefix with no session id (`[SEAT`) matches a compact intro for that seat.
    """
    if not prefix:
        return False
    text = _without_leading_no_wake(content)
    if any(text.startswith(prefix + end) for end in _SESSION_TAG_ENDS):
        return True
    intro = parse_leading_compact_intro(text)
    if not intro or intro["seat"] != _seat_of_prefix(prefix):
        return False
    if "\u00b7" not in prefix:
        return True
    session = prefix.split("\u00b7", 1)[1]
    bracket_end = text.find("]")
    bracket = text[: bracket_end + 1] if bracket_end >= 0 else text
    return bool(session) and session in bracket


def strip_no_wake(content: str, seat: str | None = None) -> tuple[str, bool]:
    """(the content without a leading no-wake marker, whether the marker was there).

    The marker is the first non-space character of the content, or the first non-space
    character after one leading bracket seat tag.  A marker inside a quote line, a code span, a
    code block or a sentence is not a marker:  only a leading one is.  The rest of the content
    comes back unchanged, so the anchored tag regexes still match where they did.

    `seat` is the sender's own seat tag (`MM`, `CLAUDE`).  A bracket after which the marker is
    read must be a seat tag:  either it carries the `\u00b7` session separator or a multi-thread
    `: LL.#.H` id, which no ordinary word has, or its seat name is the sender's own, including
    a compact intro (`[JET 📂AFC]`, `[MM: HH.1.M 📂AFC]`).  So `[TODO] :eyes: hi` stays a
    normal message, while `[MM] :eyes: hi` from MM is the signal.
    """
    text = str(content or "")
    lead = len(text) - len(text.lstrip())
    rest = text[lead:]
    match = _NO_WAKE_RE.match(rest)
    if match:
        return text[:lead] + rest[match.end() :], True
    tag = _SEAT_TAG_PREFIX_RE.match(rest)
    if tag and (
        tag.group("session") or tag.group("thread") or (seat and tag.group("seat") == seat)
    ):
        after = rest[tag.end() :]
        match = _NO_WAKE_RE.match(after)
        if match:
            return text[:lead] + rest[: tag.end()] + after[match.end() :], True
    return text, False


def _broadcast_tokens_visible(visible: str) -> frozenset[str]:
    return frozenset(
        (match.group(1) or match.group(2)).casefold()
        for match in _BROADCAST_TOKEN_RE.finditer(visible)
    )


def broadcast_tokens(content: str) -> frozenset[str]:
    """Raw `@all` / `@everyone` / `@channel` / `@stream` tokens outside code, quotes and escapes.

    Zulip sets the same wildcard flags for every one of those tokens, so wake routing must read
    the raw token, not `wildcard_mentioned` or `stream_wildcard_mentioned`.  `@topic` is out of
    scope here and always was."""
    return _broadcast_tokens_visible(outside_code(content))


def fleet_wake_mention(content_outside_code: str, flags: Iterable[str]) -> bool:
    """True when the visible content carries a raw `@all`, `@channel` or `@stream` token.

    Wildcard flags are ignored:  they cannot distinguish `@all` from `@everyone`."""
    return bool(_broadcast_tokens_visible(content_outside_code) & BROADCAST_TOKENS)


def tags_seat(content: str, me: SeatIdentity, *, bracket_ok: bool = False) -> bool:
    """Does this text tag the seat:  its own `@**Name**` (or `@**Name|id**`), a plain `@SEAT`
    tag (`plain_at_seat`), or a fleet-wide `@all`, `@channel` or `@stream`, outside code and
    quotes?  A silenced `@_**Name**` never counts.

    With `bracket_ok` (the seat's `bracket_recipient_wakes` switch), being named in the leading
    bracket intro's `→` recipient list tags the seat too (`bracket_names_seat`).

    An edit wakes a seat only when the new text tags it and the old text did not (owner, Oct 29
    2026), so a mention that was already there never wakes it a second time."""
    visible = outside_code(str(content or ""))
    names = ("@**%s**" % me.full_name, "@**%s|%d**" % (me.full_name, me.user_id))
    if (
        any(n in visible for n in names)
        or plain_at_seat(visible, me.seat)
        or fleet_wake_mention(visible, ())
    ):
        return True
    return bracket_ok and bracket_names_seat(str(content or ""), me)


def is_owner_topic(topic: str) -> bool:
    """True for a topic whose name starts `OWNER ` (any case), with or without Zulip's resolved check mark."""
    name = str(topic or "").strip()
    for mark in _RESOLVED_MARKS:
        if name.startswith(mark):
            name = name[len(mark) :].lstrip()
            break
    return name.casefold().startswith(OWNER_TOPIC_PREFIX)


def outside_code(content: str) -> str:
    """Content without code blocks, code spans and quoted lines, for raw mention checks."""
    text = _CODE_BLOCK_RE.sub("", content)
    text = _CODE_SPAN_RE.sub("", text)
    return _QUOTE_LINE_RE.sub("", text)


GENERIC_BOT = 1  # Zulip bot_type:  2 incoming webhook, 3 outgoing webhook, 4 embedded
INCOMING_WEBHOOK_BOT = 2
OUTGOING_WEBHOOK_BOT = 3
EMBEDDED_BOT = 4
#: The bot types that make a sender a fleet agent (design of #2671):  a positive match on the
#: type alone.  No roster, seat list or ownership set is consulted for the sender classification.
FLEET_AGENT_BOT_TYPES = frozenset({GENERIC_BOT, OUTGOING_WEBHOOK_BOT})
#: The bot types that make a sender positively not a fleet agent (design of #2671).
NOT_FLEET_AGENT_BOT_TYPES = frozenset({INCOMING_WEBHOOK_BOT, EMBEDDED_BOT})


def fleet_bots_by_seat(
    users: Mapping[int, Mapping[str, Any]],
    tags: Iterable[str],
    owner_user_id: int,
) -> dict[str, list[dict[str, Any]]]:
    """seat tag -> the fleet bots (as fleet_bot_ids decides) that sign as it, canonical email first:
    the bot whose email local part is the seat's own (`codex-bot@` for CODEX), then by user id.  One
    seat can have two bots (`grok-build-bot@` also signs as GROK)."""
    ids = fleet_bot_ids(users, tags, owner_user_id)
    found: dict[str, list[dict[str, Any]]] = {}
    for uid in sorted(ids):
        user = dict(users[uid], user_id=uid)
        found.setdefault(seat_tag_for(user), []).append(user)

    def canonical(seat: str, user: Mapping[str, Any]) -> tuple[int, int]:
        local = str(user.get("email") or "").split("@", 1)[0].lower()
        return (0 if local in (seat.lower() + "-bot", seat.lower()) else 1, int(user["user_id"]))

    for seat, bots in found.items():
        bots.sort(key=lambda u, seat=seat: canonical(seat, u))
    return found


def fleet_bot_ids(
    users: Mapping[int, Mapping[str, Any]],
    tags: Iterable[str],
    owner_user_id: int,
) -> set[int]:
    """User ids of the fleet bots in a realm user list:  active registered bots that the owner owns
    (`bot_owner_id`) and whose email maps to one of `tags` (config.fleet_tags).  Generic and
    outgoing webhook bots count;  incoming webhook and embedded bots never count, whatever their
    email, and neither does a person.  The owner check is the trust anchor:  a bot someone else
    creates under a fleet-looking email is not a fleet bot, and with no owner pinned there are
    none.

    This set attributes posts to seats (the topic ledger, the fleet bots' names);  it no longer
    decides who may wake a seat.  Sender classification is a positive match on the sender's bot
    type alone (classify, design of #2671) and consults no membership set."""
    wanted = set(tags)
    found: set[int] = set()
    if not isinstance(owner_user_id, int) or owner_user_id <= 0:
        return found
    for uid, user in users.items():
        if not isinstance(uid, int) or isinstance(uid, bool) or user.get("is_bot") is not True:
            continue
        if user.get("is_active", True) is False:
            continue
        bot_type = user.get("bot_type", GENERIC_BOT)
        if bot_type not in FLEET_AGENT_BOT_TYPES:
            continue
        if user.get("bot_owner_id") != owner_user_id:
            continue
        if seat_tag_for(user) in wanted:
            found.add(uid)
    return found


class SeatIdentity:
    def __init__(
        self,
        seat: str,
        user_id: int,
        full_name: str,
        email: str,
        bot_owner_id: int | None = None,
    ) -> None:
        self.seat = seat
        self.user_id = user_id
        self.full_name = full_name
        self.email = email
        self.bot_owner_id = bot_owner_id


class Context:
    """What the router needs to know beyond the message.  `is_bot` maps user ids to the bot flag;
    an unknown sender counts as a bot.  `bot_types` maps a bot's user id to its Zulip bot_type:
    the sender classification is a positive match on that type alone (design of #2671), and a
    sender with no entry — a person, or a bot the realm list does not resolve — matches no sender
    class.

    `bot_types` MUST already be owner-filtered: a generic or outgoing-webhook entry belongs in it only
    when that bot's Zulip `bot_owner_id` is the pinned owner, and with no owner pinned those entries are
    left out, so nothing reaches the fleet-agent class.  `Daemon.sender_bot_types` is the one production
    caller and does this; the router holds no user records, so it cannot re-check ownership itself.  A
    caller that passes the raw `runner.bot_type_map()` reintroduces foreign-bot wakes."""

    def __init__(
        self,
        *,
        owner_user_id: int,
        owner_clients: Iterable[str],
        bot_types: Mapping[int, int] | None = None,
        eligible_user_ids: Iterable[int] = (),
        is_bot: Mapping[int, bool],
        now: float,
        stale_after: float,
        presence: list[tuple[str, str]],
        muted: Iterable[str] = (),
        followed: Iterable[str] = (),
        operator_user_id: int = 0,
        seat_has_routine: bool = False,
        topic_ledger: Any = None,
        bracket_recipient_wakes: bool = False,
        wake_all_senders: bool = False,
        own_cross_chat_wakes: bool = False,
        own_cross_chat_text: str | None = None,
    ) -> None:
        self.owner_user_id = owner_user_id
        # AFC-949:  the seat's own post may wake a sibling chat by its letter (class `own_cross_chat`).
        # Off by default:  only the daemon's route of a new post, with `daemon.own_cross_chat_wakes`
        # on and for a seat whose routine is the one wake router, turns it on (Daemon.context),
        # because only that router guards the sending chat and picks by the letter alone.
        self.own_cross_chat_wakes = bool(own_cross_chat_wakes)
        # The post as the wake router will read it:  the wake's excerpt, which the listener escapes
        # and cuts at 2,000 characters (adapters.routine_excerpt).  The daemon passes it with
        # `own_cross_chat_wakes`, and the router's own parsers read it (`own_cross_chat_sender`), so
        # a tag the router would not read the same way never makes the post a wake;  None reads the
        # content as it stands.
        self.own_cross_chat_text = own_cross_chat_text
        # `daemon.wake_all_senders`:  every sender except the seat itself and the owner account on a non-human
        # client is eligible.  Off by default.
        self.wake_all_senders = bool(wake_all_senders)
        self.owner_clients = set(owner_clients)
        # Already owner-filtered by the daemon (Daemon.sender_bot_types):  a generic or outgoing-webhook
        # entry here is a bot the pinned owner created.
        self.bot_types = dict(bot_types or {})
        # `daemon.eligible_user_ids`: operator-pinned extra senders (any user id, not the owner account),
        # eligible as before in addition to the bot-type classes.
        self.eligible_user_ids = set(eligible_user_ids)
        # The pinned Operator bot's Zulip user id (0 when the host pins none).  It is not an eligible
        # sender, but a route page it posted (`[OPERATOR·route→SEAT]`, which the listener no longer
        # writes since the route suggestions went with the retired wake types), and only that page,
        # still reaches the seat it pages: see `classify`.
        self.operator_user_id = operator_user_id
        self.is_bot = is_bot
        self.now = now
        self.stale_after = stale_after
        self.presence = presence
        self.muted = set(muted)
        self.followed = set(followed)
        # True when the seat has a `routine` (an HTTP POST to a router that picks the right chat,
        # delivers and wakes).  Only that router can honour a session letter (`@**Claude** AB`), so
        # such a seat never hands a mention-class message to a lease, whoever follows the topic (`route`).
        self.seat_has_routine = seat_has_routine
        # The topic ledger (TopicLedger below) that decides a reply wake, or None:  with none, no
        # post is a reply to a chat and routing is exactly what it was before reply wakes.
        self.topic_ledger = topic_ledger
        # The seat's own switch (`seat.X.bracket_recipient_wakes`, off by default):  being named in
        # a post's leading bracket recipient list then tags the seat the way its mention does.
        self.bracket_recipient_wakes = bool(bracket_recipient_wakes)


class LeaseView:
    """A live lease as the router sees it (the daemon decides liveness and wake capability)."""

    def __init__(
        self,
        lease_id: str,
        *,
        platform: str,
        topics: Iterable[str],
        mentions: bool,
        wake_capable: bool,
        posted: Iterable[int],
        prefix: str | None,
        last_prompt: float = 0.0,
        created: float = 0.0,
        room: Mapping[str, Any] | None = None,
    ) -> None:
        self.lease_id = lease_id
        self.platform = platform
        self.topics = set(topics)
        self.mentions = mentions
        self.wake_capable = wake_capable
        self.posted = set(posted)
        self.prefix = prefix  # "[SEAT·tag" of the session, for own posts
        self.last_prompt = last_prompt
        self.created = created
        self.room = room  # callable(topic_key, owner) -> reason or None; None means always room

    def has_room(self, key: str, owner: bool) -> str | None:
        return self.room(key, owner) if callable(self.room) else None

    def posted_this(self, message: Mapping[str, Any]) -> bool:
        if message.get("id") in self.posted:
            return True
        # Session prefix `[SEAT·tag` or a compact intro that carries that same
        # tag.  A bare `[SEAT 📂repos]` does not claim every session of the seat.
        return content_matches_session_prefix(str(message.get("content") or ""), self.prefix)


class Classes:
    def __init__(self) -> None:
        self.own = self.owner = self.owner_api = self.eligible = self.direct = False
        # The seat's own post, from one of its chats, that tags a DIFFERENT chat of the seat by its
        # letter (`own_cross_chat`, AFC-949).  `own` stays set:  the post is still the seat's own voice,
        # never an eligible sender, and only this class lets it reach the seat inbox and the wake.
        self.own_cross_chat = False
        # The sender classes (design of #2671), each a positive match:  `fleet_agent` on a
        # generic or outgoing-webhook bot type, `not_fleet_agent` on an incoming-webhook or
        # embedded bot type, `incoming_webhook` on the incoming-webhook type alone (the class
        # the router disregards entirely).  The owner class is `owner` itself.
        self.fleet_agent = self.not_fleet_agent = self.incoming_webhook = False
        self.broadcast_all = False
        self.everyone_inert = False
        self.peer_broadcast = False
        self.fleet = self.wildcard = self.dm = self.wake_tag = self.stale = self.sender_is_bot = (
            False
        )
        self.route_tag = False
        # The seat opted in (`bracket_recipient_wakes`) and the post's bracket recipient list
        # names it:  a directed ask without an @, woken exactly like its mention.
        self.bracket_recipient = False
        # A plain @SEAT tag in the visible text (never in code or quotes):  woken exactly like
        # the seat's loud mention, always on (Jay, Nov 12 2026).
        self.plain_at = False
        self.no_wake = False
        self.owner_topic = self.owner_topic_peer = self.owner_note = False
        self.reply_to: int | None = None
        # The chat this untagged post answers (owner, Nov 10 2026):  the (seat, session letter) of the
        # seat's most recent earlier post in the topic.  None for every post that does not wake a seat
        # this way.  Labelled `reply`.
        self.reply_to_chat: ReplyTarget | None = None
        self.channel = ""
        self.topic = ""
        self.key = ""

    def labels(self) -> list[str]:
        found = self._labels()
        if self.reply_to_chat is not None:
            found.append("reply")
        return found

    def _labels(self) -> list[str]:
        return [
            name
            for name in (
                "own",
                "own_cross_chat",
                "owner",
                "owner_api",
                "eligible",
                "fleet_agent",
                "not_fleet_agent",
                "incoming_webhook",
                "direct",
                "fleet",
                "broadcast_all",
                "everyone_inert",
                "peer_broadcast",
                "wildcard",
                "dm",
                "wake_tag",
                "route_tag",
                "bracket_recipient",
                "plain_at",
                "no_wake",
                "stale",
                "owner_topic",
                "owner_topic_peer",
                "owner_note",
            )
            if getattr(self, name)
        ]


def classify(message: Mapping[str, Any], me: SeatIdentity, ctx: Context) -> Classes:
    c = Classes()
    sender_id = message.get("sender_id")
    content = str(message.get("content") or "")
    # The owner's per-message no-wake signal.  The marker comes off the content first, so the
    # anchored tag regexes below still match where they did before it was stripped.  The sender's
    # own seat tag is what makes a bare `[MM] ` prefix a seat tag rather than an ordinary word.
    content, c.no_wake = strip_no_wake(content, _sender_seat_tag(message))
    flags = list(message.get("flags") or [])
    c.dm = message.get("type") == "private"
    if c.dm:
        others = sorted(
            r.get("id") for r in message.get("display_recipient") or [] if isinstance(r, dict)
        )
        c.channel, c.topic = "DM", ",".join(str(i) for i in others)
    else:
        recipient = message.get("display_recipient")
        c.channel = recipient if isinstance(recipient, str) else ""
        c.topic = str(
            message.get("subject")
            if message.get("subject") is not None
            else message.get("topic") or ""
        )
    c.key = topic_key(c.channel, c.topic)
    c.own = sender_id == me.user_id
    from_owner_account = ctx.owner_user_id > 0 and sender_id == ctx.owner_user_id
    c.owner = (
        from_owner_account and str(message.get("client") or "") in ctx.owner_clients and not c.own
    )
    c.owner_api = from_owner_account and not c.owner
    c.sender_is_bot = bool(ctx.is_bot.get(sender_id, True)) if isinstance(sender_id, int) else True
    # The sender classes (design of #2671):  a positive match on the sender's Zulip bot type
    # alone.  No roster or seat list is consulted here.  Ownership is applied before this point:
    # `ctx.bot_types` must already be owner-filtered (see Context), so a generic or outgoing-webhook
    # entry that is present is a fleet agent, and a sender with no entry (including every foreign
    # bot, or any bot when no owner is pinned) matches no class.
    bot_type = (
        ctx.bot_types.get(sender_id)
        if c.sender_is_bot and isinstance(sender_id, int) and not isinstance(sender_id, bool)
        else None
    )
    c.fleet_agent = bot_type in FLEET_AGENT_BOT_TYPES
    c.not_fleet_agent = bot_type in NOT_FLEET_AGENT_BOT_TYPES
    c.incoming_webhook = bot_type == INCOMING_WEBHOOK_BOT
    if (
        isinstance(sender_id, int)
        and not isinstance(sender_id, bool)
        and ctx.operator_user_id > 0
        and sender_id == ctx.operator_user_id
    ):
        # The Operator's own class (its pinned id):  the type match does not classify the daemon's
        # service bot, so its posts stay eligible only through the `·route` exception below.
        c.fleet_agent = c.not_fleet_agent = c.incoming_webhook = False
    # The daemon's route page is posted by the OPERATOR now, not by the paging seat's bot (owner
    # ruling, Oct 30 2026), and the Operator is not an eligible sender, so without this the page it
    # relays would land in the target's inbox and wake no one.  The exception is exactly one shape: a
    # message from the pinned Operator bot (its user id, known to be a bot) whose first line is a
    # `·route` tag.  Anything else the Operator posts, its status messages and questions included,
    # stays ineligible, and a `·route` post is no wider than the one a peer bot could already write.
    # The Operator's own account is never opened up by `wake_all_senders`: its posts (reminders and status
    # messages, some carrying @all) stay ineligible unless they are the one `·route` shape below.
    from_operator_account = (
        isinstance(sender_id, int)
        and not isinstance(sender_id, bool)
        and ctx.operator_user_id > 0
        and sender_id == ctx.operator_user_id
    )
    from_operator_route = (
        isinstance(sender_id, int)
        and not isinstance(sender_id, bool)
        and ctx.operator_user_id > 0
        and sender_id == ctx.operator_user_id
        and ctx.is_bot.get(sender_id) is True
        and _ROUTE_TAG_RE.match(content) is not None
    )
    c.eligible = not c.own and (
        c.owner
        or (c.fleet_agent and not from_owner_account)
        or (
            isinstance(sender_id, int)
            and not isinstance(sender_id, bool)
            and sender_id in ctx.eligible_user_ids
            and not from_owner_account
            and not from_operator_account
        )
        or from_operator_route
        or (ctx.wake_all_senders and not c.owner_api and not from_operator_account)
    )
    c.owner_topic = not c.dm and is_owner_topic(c.topic)
    if c.owner_topic and c.eligible and not c.owner:
        # Only CLAUDE's bot may wake a seat here, and only with the notifier's tag:  the sender's email is the
        # server's, not the message's, so a peer cannot copy it, and the tag alone (which anyone can type) is not enough.
        c.owner_note = (
            c.sender_is_bot
            and _NOTE_TAG_RE.match(content) is not None
            and seat_tag_for({"is_bot": True, "email": message.get("sender_email")})
            == NOTE_SENDER_SEAT
        )
        if not c.owner_note:
            c.owner_topic_peer = True
            c.eligible = False
    visible = outside_code(content)
    names = ("@**%s**" % me.full_name, "@**%s|%d**" % (me.full_name, me.user_id))
    c.direct = "mentioned" in flags and any(n in visible for n in names)
    # A plain @SEAT tag also tags the seat (Jay, Nov 12 2026):  always on, no switch, and
    # a DM already wakes on its own.
    c.plain_at = not c.dm and plain_at_seat(visible, me.seat)
    tokens = _broadcast_tokens_visible(visible)  # `visible` is already outside_code(content)
    # `@all`, `@channel` and `@stream` count exactly like `@all` (owner, Oct 27 2026).  `@everyone`
    # is inert on its own:  it lands unread in every bot's inbox and wakes nobody.
    c.broadcast_all = bool(tokens & BROADCAST_TOKENS)
    c.everyone_inert = "everyone" in tokens and not c.broadcast_all
    # A fleet bot's `@all` (owner, Oct 27 2026):  it wakes like the owner's, under peer budgets,
    # the loop guard and the stale rule.  The owner is not a peer broadcast, and a message in a DM
    # is not a broadcast at all.  An OWNER topic is excluded by the eligibility rule above:  a
    # peer's post there is never eligible, so it never becomes a peer broadcast either.
    c.peer_broadcast = bool(c.eligible and not c.owner and c.broadcast_all and not c.dm)
    c.fleet = c.key == FLEET_WAKE_KEY and c.broadcast_all
    c.wildcard = any(f in flags for f in WILDCARD_FLAGS)
    c.wake_tag = bool(_WAKE_TAG_RE.match(content))
    c.route_tag = bool(_ROUTE_TAG_RE.match(content))
    c.bracket_recipient = bool(
        ctx.bracket_recipient_wakes and not c.dm and bracket_names_seat(content, me)
    )
    ts = message.get("timestamp")
    c.stale = isinstance(ts, (int, float)) and ctx.now - float(ts) > ctx.stale_after
    c.own_cross_chat = _own_cross_chat(c, me, ctx, content)
    first_line = content.split("\n", 1)[0]
    match = _REPLY_TO_RE.search(first_line)
    c.reply_to = int(match.group(1)) if match else None
    c.reply_to_chat = _reply_target(message, c, me, ctx, content)
    return c


#: The `thread` group of a compact intro whose letter is a pair:  `: XY.1.S` (or the legacy `XY-1-S`).
#: Exactly two capitals:  `xy`, `XYZ` and a bare `: XY` are not a chat's letter here.
_PAIR_THREAD_RE = re.compile(r"\s*:\s*([A-Z]{2})[.-]\d+[.-][MSCA]")


def _lettered_mentions(text: str, me: SeatIdentity, *, silent: bool = False) -> list[str]:
    """The pairs this text addresses with a mention of the seat, in order, read the way the wake
    router reads its first address form (wake_router.letter_address_of, form 1):  `@**Name** XY`,
    with or without Zulip's `|id`, the name said again or not (`@**Name** Name XY`), the pair on
    the mention's line or the next.  `silent` also reads `@_**Name** XY`.  The seat's own tag is
    never a pair (`ZC`), as there."""
    names = "(?:%s)" % "|".join(re.escape(n) for n in dict.fromkeys((me.full_name, me.seat)) if n)
    pattern = r"@%s\*\*%s(?:\|\d+)?\*\*\s*(?:%s[ \t]+)?%s(?:\.[1-9][0-9]*)?\b" % (
        "_?" if silent else "",
        re.escape(me.full_name),
        names,
        WR.ADDRESS_PAIR,
    )
    return [pair for pair in re.findall(pattern, text) if pair != me.seat]


def _own_cross_chat(c: Classes, me: SeatIdentity, ctx: Context, content: str) -> bool:
    """Is this the seat's own post, from one of its chats, explicitly tagging a DIFFERENT chat of
    the seat by its letter (owner, AFC-949:  "make sure that zulip tags of one's own platform DO
    wake it")?  Every rule fails closed, so any other own post is still dropped as `own`:

    - the daemon asked for it (`Context.own_cross_chat_wakes`:  `daemon.own_cross_chat_wakes` is
      on, and this is a new post, not an edit, to a seat whose routine is the one wake router, the
      only place the sending chat is guarded and the pick goes by the letter alone);
    - a real mention of the seat (`direct`:  Zulip's `mentioned` flag and a loud `@**Name**`
      outside code and quotes), in a channel, fresh, with no no-wake marker, no `·wake` or `·route`
      tag, no `@all`-class token or wildcard, outside an OWNER topic and a presence topic;
    - the post as the wake will carry it (`Context.own_cross_chat_text`) names a sending chat and
      addresses a different one, both read by the wake router's own parsers
      (`own_cross_chat_sender`, which has the rest of the textual rules)."""
    if not (ctx.own_cross_chat_wakes and ctx.seat_has_routine and c.own and c.direct):
        return False
    if (
        c.dm
        or c.stale
        or c.no_wake
        or c.wake_tag
        or c.route_tag
        or c.owner_topic
        or c.fleet
        or c.broadcast_all
        or c.everyone_inert
        or c.wildcard
        or is_presence(c.channel, c.topic, ctx.presence)
    ):
        return False
    routed = content if ctx.own_cross_chat_text is None else ctx.own_cross_chat_text
    return bool(own_cross_chat_sender(routed, content, me))


def own_cross_chat_sender(
    excerpt: str, content: str, me: SeatIdentity, *, body: Mapping[str, Any] | None = None
) -> str:
    """The sending chat's pair when this own post is one chat of the seat tagging another, else ""
    (AFC-949):  `own_cross_chat_tag`'s sender."""
    tag = own_cross_chat_tag(excerpt, content, me, body=body)
    return tag[0] if tag else ""


def own_cross_chat_not_woken(
    content: str, me: SeatIdentity, sender: str, address: str
) -> list[str]:
    """The other sibling pairs this own post tags with a real lettered mention outside code and
    quotes, besides the sending chat and the pair its wake goes to (AFC-972, asked by Echo).  A post
    makes one wake, for its first address (AFC-949), so these chats are not woken;  the daemon
    records them on the wake's ledger row and in its log, so a two-sibling tag is never dropped
    unseen."""
    tagged = _lettered_mentions(outside_code(content), me)
    return sorted({pair for pair in tagged if pair not in (sender, address)})


def own_cross_chat_tag(
    excerpt: str, content: str, me: SeatIdentity, *, body: Mapping[str, Any] | None = None
) -> tuple[str, str, int | None] | None:
    """The sending chat's pair, the pair it tags and the generation it names, when this own post, as
    the wake router will read it, is one chat of the seat tagging another, else None (AFC-949).  The
    daemon writes the first as the wake's `sender_letter` and the second (with the generation) as its
    `letter`, so the router picks the very pair validated here and never one it reads from the text
    itself (AFC-972:  a listener and a router of different versions may read a post differently).
    `excerpt` is the wake's excerpt, with or without
    its marker lines (the router reads it through `trusted_text` too);  `content` is the post as
    Zulip has it;  `body`, when given, is the whole wake body that carries `excerpt`, read for the
    address exactly as the router reads it.  The listener calls it when it routes the post and again
    on the very body it sends, and the pair it returns is the `sender_letter` the wake carries, so
    the router never reads the sender from text.  The sender and the address are the router's own
    reads:

    - the sender:  `split_excerpt`'s header, through `header_sender_letter`, is this seat's and names
      a pair, and the header the fleet posts with agrees (`leading_chat_header`:  `[CLAUDE: XY.1.S`
      with or without a folder list, no wake-quiet marker);
    - the address:  `letter_address_of`, the router's address read, with the mention name the
      router reads it with (`WR.MENTION_NAMES`, its platform's `Platform.mention`, which is not
      always the bot's Zulip full name;  the same function also reads a real mention of the full
      name where `WR.ZULIP_NAMES` lists it, as for GROK), gives a pair other than the sender's;  a
      seat with no such name never wakes;
    - that pair is also tagged by a real mention (the bot's full name) that is outside code and
      quotes under both readings of them:  the listener's (`outside_code`) and the router's
      (`unquoted`, then `uncoded`, which also takes an indented fence or a double-backtick span as
      code), so a pair named only in code, a quote or a header the router cuts short never wakes;
    - the sending chat's own pair is not named by any mention anywhere, code, quotes and silent
      mentions included.

    Every rule fails closed:  None leaves the post dropped as `own`."""
    text = WR.trusted_text(str(excerpt or "")).lstrip()
    sender_part, _addressing = WR.split_excerpt(text)
    sender = WR.header_sender_letter(sender_part, me.seat)
    if not sender:
        return None
    intro = leading_chat_header(text)
    if intro is None or intro["seat"] != me.seat or intro["marker"]:
        return None
    thread = _PAIR_THREAD_RE.fullmatch(intro["thread"])
    if thread is None or thread.group(1) != sender:
        return None
    mention = WR.MENTION_NAMES.get(me.seat, "")
    if not mention:
        return None
    payload = body if body is not None else {"excerpt": text, "seat": me.seat}
    address, generation = WR.letter_address_of(payload, mention)
    if not address or address == sender:
        return None
    if address not in _lettered_mentions(outside_code(content), me):
        return None
    if address not in _lettered_mentions(WR.uncoded(WR.unquoted(text)), me):
        return None
    if sender in _lettered_mentions(content, me, silent=True):
        return None
    return sender, address, generation


def _reply_target(
    message: Mapping[str, Any], c: Classes, me: SeatIdentity, ctx: Context, content: str
) -> ReplyTarget | None:
    """The chat of this seat that an untagged post answers, or None (class `reply_to_chat`).

    The post must be one that could wake the seat at all:  eligible (the owner or a fleet bot, never the
    seat's own bot or a sibling bot of the same seat), fresh, in a channel topic that is not a presence
    topic, not a peer's post in an OWNER topic, and with none of the markers that keep a post from waking
    anyone (the `·wake` and `·route` tags, the no-wake marker).  It must tag nobody:  no `→` list, no
    loud mention, no `@all`, `@channel`, `@stream` or `@everyone`, and not a direct message.  Then the
    topic ledger decides:  the seat posted earlier in the topic, strictly before this post, and the
    answer is that post's chat (`TopicLedger.reply_target`)."""
    ledger = ctx.topic_ledger
    if ledger is None or me.seat in NO_REPLY_WAKE_SEATS:
        return None
    if (
        c.dm
        or c.own
        or not c.eligible
        or c.stale
        or c.wake_tag
        or c.route_tag
        or c.no_wake
        or c.owner_topic_peer
        or c.direct
        or c.plain_at
        or c.fleet
        or c.wildcard
        or c.broadcast_all
        or c.everyone_inert
    ):
        return None
    message_id = message.get("id")
    if not isinstance(message_id, int) or isinstance(message_id, bool):
        return None
    sender_seat = ""
    if not c.owner:
        sender_seat = _sender_seat_tag(message) or ""
        if sender_seat == me.seat:
            return None  # a sibling bot that signs as this seat is the seat's own voice
    # The ledger first:  most seats never posted in the topic, and for them nothing else is read.
    target = ledger.reply_target(c.key, me.seat, me.user_id, message_id, sender_seat)
    if target is None or is_presence(c.channel, c.topic, ctx.presence) or tags_anyone(content):
        return None
    return target


class Decision:
    def __init__(self) -> None:
        self.drop_reason: str | None = None
        self.lease_items: list[tuple[str, str, str]] = []  # (lease id, class, kind)
        self.seat_inbox = False
        self.delivered_to: str | None = None
        self.wake: str | None = None  # "owner" or "peer" when the prefilter says wake
        self.wake_block: str | None = None  # why a seat-inbox item does not wake
        self.wake_worthy = (
            False  # the prefilter's verdict, whatever the route; a no-wake marker clears it
        )
        self.wake_owner = False
        self.throttled: list[tuple[str, str]] = []  # (lease id, reason) for interrupts made passive
        # "reply" when the item reached the seat because it answers one of the seat's chats (class
        # `reply_to_chat`), and the session letter of that chat ("" when its post had none).  Shown in the
        # route log line and carried on the seat-inbox row and the wake ledger row, so a wrong pick can
        # be read back.
        self.linked_by: str | None = None
        self.reply_target_letter: str | None = None
        self.reply_target_generation: int | None = None

    def describe(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "drop": self.drop_reason,
            "leases": [[l, c, k] for l, c, k in self.lease_items],
            "inbox": self.seat_inbox,
            "delivered_to": self.delivered_to,
            "wake": self.wake,
            "wake_block": self.wake_block,
        }
        if self.linked_by:
            out["linked_by"] = self.linked_by
            out["reply_target_letter"] = self.reply_target_letter or ""
            if self.reply_target_generation is not None:
                out["reply_target_generation"] = self.reply_target_generation
        return out


def prefilter(c: Classes) -> tuple[str | None, str | None]:
    """(wake kind, reason not).  Wake kind is 'owner' or 'peer'."""
    if c.own:
        # One chat's lettered tag of a sibling chat wakes as a peer's:  peer data, never owner
        # authority, under the same loop guard and budgets (AFC-949).  Any other own post never wakes.
        return ("peer", None) if c.own_cross_chat else (None, "own")
    if not c.eligible:
        return None, "owner_api" if c.owner_api else (
            "owner_topic" if c.owner_topic_peer else "not_eligible"
        )
    if c.wake_tag:
        return None, "wake_tag"
    owner_broadcast = (c.fleet or c.broadcast_all) and not c.owner_topic
    if c.owner and (c.direct or c.dm or owner_broadcast):
        return "owner", None
    if c.direct or c.dm:
        # An eligible bot's DM wakes like a direct mention (owner 2026-10-09).
        return (None, "stale") if c.stale else ("peer", None)
    if c.plain_at:
        # A plain @SEAT tag wakes the seat the way its loud mention does (Jay, Nov 12 2026):
        # the same stale rule, loop guard and budgets.  The owner's tag wakes as the owner's, a
        # peer's as a peer's - peer data, never owner authority.
        if c.stale:
            return None, "stale"
        return ("owner" if c.owner else "peer"), None
    if c.peer_broadcast and not c.owner_topic:
        # A fleet bot's `@all` wakes like the owner's (owner, Oct 27 2026):  the same stale rule,
        # the same loop guard, the peer budgets.  It is still peer data, never owner authority.
        return (None, "stale") if c.stale else ("peer", None)
    if c.bracket_recipient:
        # The seat asked to be woken when a post's bracket recipient list names it, with no @
        # needed:  the same stale rule, loop guard and budgets as a mention.  The owner's wakes
        # as the owner's, a peer's as a peer's - peer data, never owner authority.
        if c.stale:
            return None, "stale"
        return ("owner" if c.owner else "peer"), None
    if c.reply_to_chat is not None:
        # An untagged post that answers one of the seat's chats (owner, Nov 10 2026:  "more liberal
        # with what it considered a wake").  The class already excludes a stale, no-wake, `·wake`,
        # presence or owner-topic-peer post, so there is nothing left to refuse here.  The owner's
        # reply wakes as the owner's, a bot's as a peer's:  still peer data, never owner authority.
        return ("owner" if c.owner else "peer"), None
    if c.fleet or c.wildcard:
        return None, "group_or_wildcard"
    return None, "not_a_mention"


def route(
    message: Mapping[str, Any], me: SeatIdentity, ctx: Context, leases: list[LeaseView]
) -> tuple[Classes, Decision]:
    c = classify(message, me, ctx)
    d = Decision()
    if c.incoming_webhook and not c.own:
        # An incoming webhook bot is disregarded entirely (design of #2671):  the drop happens
        # at classification, before the muted gate, the leases and the seat inbox, so its posts
        # are captured nowhere and wake no one.
        d.drop_reason = "incoming_webhook"
        return c, d
    kind, block = prefilter(c)
    # The owner's per-message no-wake signal:  delivery runs exactly as it would without the
    # marker — the muted gate, the leases, the seat inbox, every other rule — and only the
    # wake is suppressed (OPS-1036).  wake_worthy is cleared here, not just the wake below,
    # because the seat-inbox row carries it and the requeue and bridge paths wake off the row.
    # Compact post-intro 👀 (AFC-643) uses the same path: directed asks still land in the
    # addressed seat's inbox; undirected visibility posts fall through to chatter/own drops.
    d.wake_worthy = kind is not None and not c.no_wake
    d.wake_owner = kind == "owner" and not c.no_wake
    if c.reply_to_chat is not None:
        d.linked_by = "reply"
        d.reply_target_letter = c.reply_to_chat.letter
        d.reply_target_generation = c.reply_to_chat.generation
    if not c.dm and c.key in ctx.muted and not (c.direct or c.plain_at or c.bracket_recipient):
        d.drop_reason = "muted"
        return c, d
    on_topic = [l for l in leases if not c.dm and c.key in l.topics]
    if c.own:
        for lease in on_topic:
            if not lease.posted_this(message):
                d.lease_items.append((lease.lease_id, PASSIVE, "sibling"))
        if c.own_cross_chat:
            # The seat inbox and the wake, and nothing else:  no lease is interrupted (the sending
            # chat's own lease included), and the one wake router picks the tagged chat by its
            # letter and never the chat that sent it (wake_router._is_sender).
            d.seat_inbox = True
            d.wake, d.wake_block = kind, block
            return c, d
        if not d.lease_items:
            d.drop_reason = "own"
        return c, d
    # A marker message never takes a lease:  it falls through to the seat inbox below, so the
    # tagged seat still gets its copy and no session is woken to take it.
    mention_class = (
        c.eligible
        and not c.no_wake
        and (
            c.direct
            or c.plain_at
            or c.bracket_recipient
            or c.dm
            or (c.owner and c.fleet)
            # The owner's and a fleet bot's channel-wide mention (owner, Oct 27 2026):  both take a
            # claude-code lease with `mentions`, and the seat-inbox copy is marked delivered_to.
            or (c.eligible and c.broadcast_all and not c.owner_topic)
            # An untagged reply to one of the seat's chats is a mention too (owner, Nov 10 2026):  a
            # routine seat's router picks the chat, any other seat hands it to its session as it would
            # a direct mention.
            or c.reply_to_chat is not None
        )
    )
    # One wake path:  a seat with a routine never hands a mention-class message to a session, neither
    # the newest lease below nor a lease that follows the topic.  A session letter (`@**Claude** AB`)
    # must reach its chat whoever follows the topic, and only the routine's router can honour it, so
    # the message falls through to the seat inbox and the wake.  The leases on the topic still get a
    # passive item, as for any message that does not interrupt.  A seat without a routine is unchanged.
    # A presence topic (a roll call) never wakes:  with leases on it, it stays passive for every seat.
    routine_mention = (
        ctx.seat_has_routine
        and mention_class
        and not (on_topic and is_presence(c.channel, c.topic, ctx.presence))
    )
    if on_topic:
        presence = is_presence(c.channel, c.topic, ctx.presence)
        for lease in on_topic:
            # A marker message reaches a lease on the topic as a passive item only:  it is
            # delivered, and it never interrupts the session.
            wants = (
                c.eligible
                and not c.no_wake
                and not routine_mention
                and (
                    (c.owner and not c.everyone_inert)
                    or c.direct
                    or c.plain_at
                    or c.bracket_recipient
                    or (
                        not c.everyone_inert
                        and c.reply_to is not None
                        and c.reply_to in lease.posted
                    )
                    # A fleet bot's `@all` interrupts a leased topic like the owner's (owner,
                    # Oct 27 2026):  the lease on the topic is woken, under the peer budgets.
                    or (c.peer_broadcast and not c.owner_topic)
                    # So does an untagged reply to one of the seat's chats, as a direct mention would.
                    or c.reply_to_chat is not None
                )
            )
            klass = PASSIVE
            if wants and not presence:
                reason = lease.has_room(c.key, c.owner)
                if reason is None:
                    klass = INTERRUPT
                else:
                    d.throttled.append((lease.lease_id, reason))
            d.lease_items.append((lease.lease_id, klass, "message"))
        if not routine_mention:
            return c, d
    if mention_class and not ctx.seat_has_routine:
        candidates = [
            l
            for l in leases
            if l.platform == "claude-code"
            and l.mentions
            and l.wake_capable
            and l.has_room(c.key, c.owner) is None
        ]
        if candidates:
            chosen = max(candidates, key=lambda l: (l.last_prompt, l.created))
            d.lease_items.append((chosen.lease_id, INTERRUPT, "message"))
            d.seat_inbox = True
            d.delivered_to = chosen.lease_id
            d.wake_block = "delivered_to_lease"
            return c, d
    if (
        c.direct
        or c.plain_at
        or c.bracket_recipient
        or c.dm
        or c.fleet
        or c.broadcast_all
        or c.owner
        or c.wildcard
        or c.reply_to_chat is not None
        or c.key in ctx.followed
    ):
        d.seat_inbox = True
        if c.no_wake:
            d.wake, d.wake_block = None, "no_wake"
        else:
            d.wake, d.wake_block = kind, block
        return c, d
    d.drop_reason = "chatter"
    return c, d


# ---- The topic ledger (reply wakes) ----------------------------------------
#
# Folded in from topic_ledger.py, which the Fleet CLI release could not ship as a 166th file.
#
# The per-topic post ledger behind reply wakes (owner, Nov 10 2026):  who posted recently in each topic,
# as which chat, and whom they tagged.
#
# Owner rulings this exists for, in his words:  "if anything I'd want it to be more liberal with what it
# considered a wake like a reply to a post that didn't have address to any chat thread", and "too many
# wakes ais not my concern and I long for the day that I am annoyed by too many wakes".  The core case:
# "if someone comments a reply to someone that tagged tehm".  Chat A (seat S, header letter AA) tags seat
# T in a topic, T's chat answers in the topic without tagging anyone, and that answer wakes chat A.  The
# router (`router.classify`, class `reply_to_chat`) asks this ledger whether seat S posted earlier in the
# topic, and which chat it posted as.
#
# No I/O and no clock:  the daemon feeds it every stream message (`record`) and the router reads it
# (`reply_target`).  It is thread-safe (the router thread and the wake workers both read it) and bounded:
# at most `max_topics` topics, least recently written first out, and at most `per_topic` posts in a topic,
# oldest first out.  Direct messages never come here.  A restart empties it (it is memory only).
#
# Order matters in one way only:  a message is judged against the posts strictly EARLIER than itself
# (`before_id`).  Every seat's queue delivers the same message, and the queues are not in step, so by the
# time one seat classifies message m the ledger may already hold m and even later ones.  Reading only ids
# below m makes the answer the same whichever seat's queue got there first.

#: How many topics the ledger keeps and how many recent posts it keeps in each.
MAX_TOPICS = 2000
POSTS_PER_TOPIC = 40


class TopicPost(NamedTuple):
    """One post as the ledger keeps it.  `seat` is the sender's seat tag when the sender is a fleet bot
    and "" for the owner or anyone else.  `letter` is the session letter of the post's own header
    (`[CLAUDE: AA.1.S 📂AFC]` gives `AA`), "" when the post has none.  `tagged` is the set of seats the
    post addressed:  the header's `→` list and the loud `@**Name**` mentions of fleet bots."""

    message_id: int
    sender_id: int | None
    seat: str
    letter: str
    tagged: frozenset[str]
    generation: int | None = None


class ReplyTarget(NamedTuple):
    """The chat an untagged post is answering:  seat S, the header `letter` of S's post it answers ("" when
    that post carried none), that post's message id (for the wake record), and its positive generation
    when the header carried one."""

    seat: str
    letter: str
    message_id: int
    generation: int | None = None


class TopicLedger:
    def __init__(self, *, max_topics: int = MAX_TOPICS, per_topic: int = POSTS_PER_TOPIC) -> None:
        self.max_topics = max(1, int(max_topics))
        self.per_topic = max(1, int(per_topic))
        self._lock = threading.Lock()
        # topic key -> its recent posts, oldest first (ascending message id), least recently written first.
        self._topics: collections.OrderedDict[str, list[TopicPost]] = collections.OrderedDict()

    def record(self, key: str, post: TopicPost) -> bool:
        """Keep one post.  False when its message id is already there (a message reaches the daemon once
        per seat and again when an edit or a retry routes it, and it is kept once), or when it is older
        than every post of a full topic and so not worth keeping."""
        with self._lock:
            posts = self._topics.get(key)
            if posts is None:
                posts = self._topics[key] = []
            self._topics.move_to_end(key)
            at = bisect.bisect_left(posts, post.message_id, key=_message_id)
            if at < len(posts) and posts[at].message_id == post.message_id:
                return False
            posts.insert(at, post)
            kept = True
            if len(posts) > self.per_topic:
                kept = at >= len(posts) - self.per_topic
                del posts[: len(posts) - self.per_topic]
            while len(self._topics) > self.max_topics:
                self._topics.popitem(last=False)
            return kept

    def seen(self, key: str, message_id: int) -> bool:
        """Is this message already kept in the topic?  A cheap check, so the daemon builds a post only
        for the first copy of a message."""
        with self._lock:
            posts = self._topics.get(key)
            if not posts:
                return False
            at = bisect.bisect_left(posts, message_id, key=_message_id)
            return at < len(posts) and posts[at].message_id == message_id

    def posts(self, key: str, before_id: int | None = None) -> list[TopicPost]:
        """The topic's kept posts, oldest first, only those with an id below `before_id` when given."""
        with self._lock:
            found = self._topics.get(key) or []
            if before_id is None:
                return list(found)
            return found[: bisect.bisect_left(found, before_id, key=_message_id)]

    def reply_target(
        self,
        key: str,
        seat: str,
        user_id: int | None,
        before_id: int,
        sender_seat: str = "",
    ) -> ReplyTarget | None:
        """The chat of `seat` that a post with id `before_id`, by a sender of seat `sender_seat` ("" for
        the owner), is answering, or None when the seat has not posted in the topic before it.

        `seat`'s posts are those by its bot (`user_id`) and any other bot that signs as the seat.  The
        answer is the MOST RECENT such post, except that a post which tagged the sender's seat is
        preferred over a more recent one that did not:  the chat that called on the sender is the one the
        sender is most likely answering.  A post with no letter answers with "" (no letter)."""
        with self._lock:
            found = self._topics.get(key)
            if not found:
                return None
            earlier = found[: bisect.bisect_left(found, before_id, key=_message_id)]
        mine = [
            p
            for p in earlier
            if (user_id is not None and p.sender_id == user_id) or (seat and p.seat == seat)
        ]
        if not mine:
            return None
        pick = mine[-1]
        if sender_seat:
            for post in reversed(mine):
                if sender_seat in post.tagged:
                    pick = post
                    break
        return ReplyTarget(seat, pick.letter, pick.message_id, pick.generation)

    def rename(self, old_key: str, new_key: str) -> None:
        """A topic was renamed or moved:  its kept posts follow it.  Posts already under the new key are
        merged in (deduplicated by message id, bounded as ever)."""
        if old_key == new_key:
            return
        with self._lock:
            moved = self._topics.pop(old_key, None)
            if not moved:
                return
            merged = {p.message_id: p for p in self._topics.get(new_key) or []}
            merged.update((p.message_id, p) for p in moved)
            posts = sorted(merged.values(), key=_message_id)
            self._topics[new_key] = posts[-self.per_topic :]
            self._topics.move_to_end(new_key)
            while len(self._topics) > self.max_topics:
                self._topics.popitem(last=False)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "topics": len(self._topics),
                "posts": sum(len(v) for v in self._topics.values()),
            }

    def keys(self) -> Iterable[str]:
        with self._lock:
            return list(self._topics)


def _message_id(post: TopicPost) -> int:
    return post.message_id
