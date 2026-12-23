"""Find the chat that opened a pull request from its title, when no claim names it (AFC-1078).

Owner, December 22, 2026, asked "Let a review alert use the letter in a pull request's title to
find its chat?":  "yes use title if it matches without letter".

Only for a creation record with no usable claim, only among the open chats of the seat the relay
authenticated when the pull request was opened, and only when exactly one chat matches:

1. `title-letter`:  the letters, generation and host in the title's bracket.
2. `title-ticket`:  no letters, and exactly one chat has the title's ticket (the router's own
   ticket rule).
3. `title-words`:  no letters, and one chat's title shares the most words with it (the router's own
   Topic Words rule).  A tie matches nothing.

A title that names another seat, a chat that is not open, or letters that cannot be read matches
nothing, and is never looked up by words:  it says which chat it means.  Anyone who can edit the
title can steer an alert to another chat of the same seat, never to another seat.
"""

from __future__ import annotations

import re

from simple_tools import identity as I
from simple_tools import wake_router as WR

from .operator_pr_origin import IDENTITY, Held, check_bind_receipt

TITLE_LETTER, TITLE_TICKET, TITLE_WORDS = "title-letter", "title-ticket", "title-words"
TITLE_KINDS = frozenset({TITLE_LETTER, TITLE_TICKET, TITLE_WORDS})

#: Why a title matched no chat.  Fixed words, counted per cycle.
MISS_REASONS = frozenset(
    {
        "title-other-seat",
        "title-letters-unreadable",
        "title-letter-not-live",
        "title-host-mismatch",
        "title-ticket-tie",
        "title-words-tie",
        "title-no-match",
        "title-binding-conflict",
    }
)

_BRACKET_RE = re.compile(r"\s*\[([^\[\]]*)\]\s*")
_TAG_RE = re.compile(r"\s*([A-Za-z][A-Za-z0-9_-]*)\s*(.*)", re.DOTALL)
_LETTERS_RE = re.compile(r":?\s*([A-Z]{2})\.([1-9][0-9]{0,8})\.(%s)(?![A-Za-z0-9.])" % I.HOST_PATTERN)
# A header's folder glyph starts its repository list, and its arrow the recipients.
_LISTS_RE = re.compile("[\U0001f4c1\U0001f4c2\u2192].*", re.DOTALL)


class TitleMiss(Exception):
    """The title matched no single chat.  `reason` is one of MISS_REASONS."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason if reason in MISS_REASONS else "title-no-match"


def read_title(title):
    """(the seat names in the title's brackets, (letter, generation, host) or None, whether
    letters are there but cannot be read, the words after the brackets).

    A title may stack two headers (`[AG] [ANTIGRAVITY: HH.3.S] ...`), so a later bracket counts
    when it carries letters.  Two different sets of letters name no chat."""
    rest, names, letters, unreadable = title or "", [], None, False
    while True:
        found = _BRACKET_RE.match(rest)
        inside = _TAG_RE.fullmatch(_LISTS_RE.sub("", found.group(1))) if found else None
        if not inside:
            break
        after = inside.group(2).strip()
        named = _LETTERS_RE.match(after)
        if names and not named:
            break  # an ordinary bracket after the header, such as [P1]:  part of the words
        names.append(inside.group(1))
        rest = rest[found.end() :]
        if named:
            this = (named.group(1), int(named.group(2)), named.group(3))
            unreadable = unreadable or letters not in (None, this)
            letters = this
        elif after:
            unreadable = True
    return tuple(names), None if unreadable else letters, unreadable, rest


class TitleOriginBinder:
    def __init__(self, registry_call, live_chats, seat_map, platform_map):
        self.registry_call = registry_call
        self.live_chats = live_chats
        self.seat_map = dict(seat_map)
        self.platform_map = dict(platform_map)

    def bind(self, row, title):
        """Bind the creation record `row` to the one open chat `title` names, or raise TitleMiss.
        A registry that cannot answer raises Held, which is retried, never taken for a miss."""
        seat = self.seat_map.get(row.get("seat"))
        platform = self.platform_map.get(seat)
        if not platform:
            raise Held("platform-not-configured")
        names, letters, unreadable, words = read_title(title)
        if any(I.canonical_seat(n) != seat and n.lower() != platform for n in names):
            raise TitleMiss("title-other-seat")
        if unreadable:
            raise TitleMiss("title-letters-unreadable")
        repo, number = row["repo"], int(row["number"])
        chats = self._open_chats(platform, seat)
        if letters:
            kind, chat = TITLE_LETTER, self._by_letter(chats, *letters)
        else:
            kind, chat = self._by_words(chats, platform, repo, number, words)
        return self._bind(chat, kind, platform, seat, repo, number)

    def _open_chats(self, platform, seat):
        try:
            rows = self.live_chats(platform)
        except Exception as exc:  # noqa: BLE001 - an unreadable registry is an outage, not a miss
            raise Held("resolve-unavailable") from exc
        out = []
        for row in rows:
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
    def _by_words(chats, platform, repo, number, words):
        by_id = {t.session_id: r for t, r in chats}
        targets = [t for t, _ in chats]
        if len(by_id) != len(targets):
            raise TitleMiss("title-words-tie")  # one id on two hosts:  no single chat to name
        tied = False
        wanted = list(dict.fromkeys(WR.ISSUE_RE.findall(words)))
        linked = WR.Router._on_issue(
            targets,
            wanted,
            {t.session_id: WR._issues_of(r) for t, r in chats},
            {t.session_id: WR._row_time(r) for t, r in chats},
        )
        if linked is not None:
            target, _issue, among = linked
            if len(among) == 1:
                return TITLE_TICKET, by_id[target.session_id]
            tied = True
        # A title match that already stands is kept while its chat is open, so an alert does not
        # move to another chat because a chat was renamed or opened since.
        for target, row in chats:
            for held in row.get("bound_prs") or []:
                if (
                    held.get("bound_by") in (TITLE_TICKET, TITLE_WORDS)
                    and held.get("generation") == target.generation
                    and held.get("number") == number
                    and str(held.get("repo") or "").casefold() == repo.casefold()
                ):
                    return held["bound_by"], row

        def words_of(text):
            return WR.match_words(WR.ISSUE_RE.sub(" ", text), platform)

        top = WR.best_titled(words_of(words), targets, words_of)
        if len(top) == 1:
            return TITLE_WORDS, by_id[top[0].session_id]
        raise TitleMiss(
            "title-words-tie" if top else "title-ticket-tie" if tied else "title-no-match"
        )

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
