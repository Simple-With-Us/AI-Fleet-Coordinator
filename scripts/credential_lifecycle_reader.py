"""Read-only lifecycle delivery adapter with no registered network client.

The injected reader must enforce the authenticated provider origin, retrieve
raw message text in the requested destination, and report whether its bounded
search is exhaustive. A search miss never proves a write did not happen.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from credential_lifecycle_alert import Action, Intent, Outcome
from credential_lifecycle_dispatch import Result
from credential_lifecycle_readback import Audience, Candidate, marker_for, verify_readback


@dataclass(frozen=True)
class ReaderIdentity:
    realm: str
    account_id: int


@dataclass(frozen=True)
class ReadPage:
    candidates: tuple[Candidate, ...]
    next_cursor: str | None
    exhaustive: bool


class Reader(Protocol):
    def identity(self) -> ReaderIdentity: ...
    def page(self, audience: Audience, marker: str, cursor: str | None) -> ReadPage: ...


MAX_PAGES = 8
MAX_PAGE_ROWS = 100


def read_receipt(
    reader: Reader,
    expected_reader: ReaderIdentity,
    audience: Audience,
    intent: Intent,
    *,
    expected_message_id: int | None = None,
) -> Result:
    """Correlate delivery using an authenticated, complete, unambiguous read."""
    unknown = Result(intent, Outcome.UNCERTAIN)
    if (
        not expected_reader.realm
        or type(expected_reader.account_id) is not int
        or expected_reader.account_id <= 0
        or (
            intent.action in (Action.SEND_ALERT, Action.SEND_RECOVERY)
            and (type(expected_message_id) is not int or expected_message_id <= 0)
        )
    ):
        return unknown
    marker = marker_for(intent)
    collected: list[Candidate] = []
    visited: set[str] = set()
    cursor = None
    try:
        observed = reader.identity()
        if (
            not isinstance(observed, ReaderIdentity)
            or type(observed.account_id) is not int
            or observed != expected_reader
        ):
            return unknown
        for _ in range(MAX_PAGES):
            page = reader.page(audience, marker, cursor)
            if (
                not isinstance(page, ReadPage)
                or not isinstance(page.candidates, tuple)
                or len(page.candidates) > MAX_PAGE_ROWS
                or type(page.exhaustive) is not bool
                or any(
                    not isinstance(item, Candidate) or not isinstance(item.audience, Audience)
                    for item in page.candidates
                )
            ):
                return unknown
            collected.extend(page.candidates)
            if len(collected) > 1:
                return unknown
            if page.next_cursor is None:
                return verify_readback(
                    intent,
                    audience,
                    collected,
                    complete=page.exhaustive,
                    expected_message_id=expected_message_id,
                )
            cursor = page.next_cursor
            if not isinstance(cursor, str) or not cursor or len(cursor) > 256 or cursor in visited:
                return unknown
            visited.add(cursor)
    except (OSError, ValueError):
        return unknown
    return unknown
