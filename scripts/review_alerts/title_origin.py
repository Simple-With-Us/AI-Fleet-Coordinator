"""Find the chat that opened a pull request from its title, when no claim names it (AFC-1078).

Owner, December 22, 2026, asked "Let a review alert use the letter in a pull request's title to
find its chat?":  "yes use title if it matches without letter".

Only for a creation record with no usable claim, only among the open chats of the seat the relay
authenticated when the pull request was opened, and only when exactly one chat matches:

1. `title-letter`:  the letters, generation and host in the title's bracket.
2. `title-match`:  no letters, and one chat has the same title, or a title that holds every
   significant word of the other when the shorter has at least MIN_WORDS of them (`same_work`).
   Two matching chats match nothing.

There is no looser rule on purpose.  Replayed on a week of alerts whose right chat was known, the
wake router's Topic Words rule (one shared word) named the wrong chat 26 times and the right one
12, and its ticket rule was wrong 11 times of 11.

A title that names another seat, a chat that is not open, or letters that cannot be read matches
nothing, and its words are never tried:  it says which chat it means.  Anyone who can edit the
title can steer an alert to another chat of the same seat, never to another seat.
"""

from __future__ import annotations

import re

from simple_tools import config as C
from simple_tools import identity as I
from simple_tools import session_ids as SI
from simple_tools import wake_router as WR

from .operator_pr_origin import IDENTITY, Held, check_bind_receipt

TITLE_LETTER, TITLE_MATCH = "title-letter", "title-match"
TITLE_KINDS = frozenset({TITLE_LETTER, TITLE_MATCH})

#: How many significant words the shorter title needs before containment counts as a match.  On the
#: 135 pull requests of that week whose right chat was known, 4 made one match and it was wrong
#: ("Build the Muster Hub relay service", a sister chat's title), and 5 made none.
MIN_WORDS = 5

#: Why a title matched no chat.  Fixed words, counted per cycle.
MISS_REASONS = frozenset(
    {
        "title-other-seat",
        "title-letters-unreadable",
        "title-letter-not-live",
        "title-host-mismatch",
        "title-match-tie",
        "title-no-match",
        "title-binding-conflict",
    }
)

_BRACKET_RE = re.compile(r"\s*\[([^\[\]]*)\]\s*")
_TAG_RE = re.compile(r"\s*([A-Za-z][A-Za-z0-9_-]*)\s*(.*)", re.DOTALL)
_LETTERS_RE = re.compile(
    r":?\s*([A-Z]{2})\.([1-9][0-9]{0,8})\.(%s)(?![A-Za-z0-9.])" % I.HOST_PATTERN
)
# A header's folder glyph starts its repository list, and its arrow the recipients.
_LISTS_RE = re.compile("[\U0001f4c1\U0001f4c2\u2192].*", re.DOTALL)


# Both are anchored:  taken out of the middle of a title, they would join the words around them.
_CHAT_LETTERS_RE = re.compile(r"\A\s*[A-Z]{2}(?:\.[1-9][0-9]*\.%s)?:\s+" % I.HOST_PATTERN)
_TICKETS = r"%s(?:[\s,;/&+]+%s)*" % (WR.ISSUE_ID, WR.ISSUE_ID)
_FRONT_TICKETS_RE = re.compile(r"\A\s*%s(?![A-Za-z0-9_-])[\s:.,-]*" % _TICKETS)
_PAREN_TICKETS_RE = re.compile(r"\(\s*%s\s*\)" % _TICKETS)
_PR_NUMBER_RE = re.compile(r"(?:\bPR\s*)?#[0-9]+\b|\bPR\s+[0-9]+\b", re.IGNORECASE)


def plain_title(text, extra=()):
    """A title's own words:  no header bracket, letter prefix, ticket at the front or in
    parentheses, or PR number, in one case, with punctuation and spacing evened out.  `extra` is
    more seat names a header may carry (`is_seat_name`)."""
    text = _CHAT_LETTERS_RE.sub("", read_title(text, extra)[3], count=1)
    text = _FRONT_TICKETS_RE.sub("", _PAREN_TICKETS_RE.sub(" ", text), count=1)
    text = _PR_NUMBER_RE.sub(" ", text).casefold()
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def significant_words(plain, platform):
    """The words that say what a title is about:  the wake router's words, without the ones it
    ignores or the platform's own name."""
    return set(WR.WORD_RE.findall(plain)) - WR.STOP_WORDS - {platform}


def same_work(one, other, platform, min_words=MIN_WORDS, extra=()):
    """Whether two titles name the same work:  equal, or every significant word of the shorter is
    in the longer and the shorter has at least `min_words` of them.  Both are read with the same
    seat names (`extra`), so a header one drops the other drops too."""
    a, b = plain_title(one, extra), plain_title(other, extra)
    short, long = sorted((significant_words(a, platform), significant_words(b, platform)), key=len)
    if not short:
        return False
    return a == b or (len(short) >= min_words and short <= long)


class TitleMiss(Exception):
    """The title matched no single chat.  `reason` is one of MISS_REASONS."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason if reason in MISS_REASONS else "title-no-match"


#: The names a header may give a seat, from the fleet's own lists.  The binder adds the seats and
#: platforms its own maps name, so a seat this service serves always counts.
_SEAT_NAMES = frozenset(
    name.upper()
    for names in (
        C.FLEET_SEATS,
        SI.EXEMPT_SEATS,
        I.SEAT_NAME_ALIASES,
        WR.MENTION_NAMES,
        WR.MENTION_NAMES.values(),
    )
    for name in names
)
_BOT_SEATS = ("GB-", "BF-")


def is_seat_name(name, extra=()):
    """Whether a bracket's first word names a seat, and is not a label such as P1 or WIP.
    `extra` is more names that count, each as `identity.canonical_seat` writes it."""
    seat = I.canonical_seat(name)
    return seat in _SEAT_NAMES or seat in extra or seat.startswith(_BOT_SEATS)


def read_title(title, extra=()):
    """(the seat names in the title's brackets, (letter, generation, host) or None, whether
    letters are there but cannot be read, the title's other words).

    A bracket is a header when it carries letters or names a seat, and a title may stack two
    (`[AG] [ANTIGRAVITY: HH.3.S] ...`).  Any other leading bracket, such as [P1] or [WIP], is part
    of the words.  Two different sets of letters name no chat."""
    rest = title if isinstance(title, str) else ""
    names, letters, unreadable, labels = [], None, False, []
    while found := _BRACKET_RE.match(rest):
        rest = rest[found.end() :]
        inside = _TAG_RE.fullmatch(_LISTS_RE.sub("", found.group(1)))
        after = inside.group(2).strip() if inside else ""
        named = _LETTERS_RE.match(after)
        if not inside or not (named or is_seat_name(inside.group(1), extra)):
            labels.append(found.group(0).strip())
            continue
        names.append(inside.group(1))
        if named:
            this = (named.group(1), int(named.group(2)), named.group(3))
            unreadable = unreadable or letters not in (None, this)
            letters = this
        elif after:
            unreadable = True
    return tuple(names), None if unreadable else letters, unreadable, " ".join([*labels, rest])


class TitleOriginBinder:
    """`seat_map` and `platform_map` are as `service.seat_map_from` and `platform_map_from` read them:
    seats in their canonical form, which is the registry's own, and platforms in lower case.  So one
    seat form serves the title check, the chat lookup and the origin this returns."""

    def __init__(self, registry_call, live_chats, seat_map, platform_map):
        self.registry_call = registry_call
        self.live_chats = live_chats
        self.seat_map = dict(seat_map)
        self.platform_map = dict(platform_map)
        # `is_seat_name` looks a name up in its canonical form, so they are kept in it.  The service
        # has already dropped an entry that is not text (`service.platform_map_from`);  this never
        # trusts that, because one bad setting must not cost every seat its alerts.
        served = [*self.seat_map.values(), *self.platform_map, *self.platform_map.values()]
        self._names = frozenset(I.canonical_seat(n) for n in served if isinstance(n, str) and n)
        self._rows = {}

    def begin(self):
        """Read the open chats again.  The service calls this once per cycle and once per hint, so
        a cycle reads each platform's chats once however many pull requests need them.  A chat that
        closes in between is still refused by bind-pr, which checks it in its own transaction."""
        self._rows = {}

    def bind(self, row, title):
        """Bind the creation record `row` to the one open chat `title` names, or raise TitleMiss.
        A registry that cannot answer raises Held, which is retried, never taken for a miss."""
        seat = self.seat_map.get(row.get("seat"))
        platform = self.platform_map.get(seat)
        if not isinstance(platform, str) or not platform:
            raise Held("platform-not-configured")
        names, letters, unreadable, words = read_title(title, self._names)
        # A title may spell its seat by an older name (ROB for MA).
        if any(I.canonical_seat(n) != seat and n.lower() != platform for n in names):
            raise TitleMiss("title-other-seat")
        if unreadable:
            raise TitleMiss("title-letters-unreadable")
        repo, number = row["repo"], int(row["number"])
        chats = self._open_chats(platform, seat)
        if letters:
            kind, chat = TITLE_LETTER, self._by_letter(chats, *letters)
        else:
            kind, chat = TITLE_MATCH, self._by_title(chats, platform, words, self._names)
        return self._bind(chat, kind, platform, seat, repo, number)

    def _open_chats(self, platform, seat):
        """This seat's open chats.  A platform's rows are read once and kept as they came:  the
        seat is checked on every call, so two seats on one platform never see each other's."""
        if platform not in self._rows:
            try:
                self._rows[platform] = self.live_chats(platform)
            except Exception as exc:
                raise Held("resolve-unavailable") from exc
        out = []
        for row in self._rows[platform]:
            if WR._closed(row) or row.get("state") not in ("active", "open"):
                continue
            target = WR.target_from_row(row, seat, WR.SESSION_ID_RE)
            if target is not None:
                out.append((target, row))
        return out

    @staticmethod
    def _by_letter(chats, letter, generation, host):
        named = [(t, r) for t, r in chats if (t.letter, t.generation) == (letter, generation)]
        if not named:
            raise TitleMiss("title-letter-not-live")
        here = [(t, r) for t, r in named if I.HOST_CODES.get(t.host.strip().lower()) == host]
        if len(here) != 1:
            raise TitleMiss("title-host-mismatch")
        return here[0][1]

    @staticmethod
    def _by_title(chats, platform, words, names):
        found = [r for t, r in chats if same_work(words, t.title, platform, extra=names)]
        if len(found) != 1:
            raise TitleMiss("title-match-tie" if found else "title-no-match")
        return found[0]

    def _bind(self, chat, kind, platform, seat, repo, number):
        if not all(isinstance(chat.get(k), str) and chat[k] for k in IDENTITY):
            raise Held("registry-identity-incomplete")
        payload = {k: chat[k] for k in IDENTITY}
        payload.update(repo=repo, number=number, generation=chat["generation"], bound_by=kind)
        try:
            receipt = self.registry_call("bind-pr", payload)
        except Held as exc:
            if str(exc) == "binding-conflict":
                # Another open chat holds this PR by a claim or a stronger match.
                raise TitleMiss("title-binding-conflict") from exc
            raise
        check_bind_receipt(receipt, chat["native_session_id"], chat["generation"], repo, number)
        return {
            "platform": platform,
            "verified_host": chat["verified_host"],
            "profile_scope": chat["profile_scope"],
            "seat": seat,
            "repo": repo,
            "number": number,
            "session": chat["native_session_id"],
            "letter": chat["letter"],
            "generation": chat["generation"],
            "outcome": receipt["outcome"],
            "bound_by": kind,
            "trust": "authenticated-seat-title-match",
        }
