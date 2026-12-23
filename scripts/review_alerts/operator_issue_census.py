"""The daemon-side protected issue census, projected for the standalone-issue lane.

One in-process read (the Operator's own RegistryService.issue_census, never an HTTP
route and never caller JSON) feeds three consumers from the SAME snapshot logic:

* sessions():  LIVE session rows for RegistryIssueOriginBinder (the binder re-proves
  ownership per issue at execution);
* owners():  one flattened row per current-generation binding for the poll census, whose
  origin claims are the census row's own exact identity (the same identity the binder
  returns);
* probe_target():  the diagnostics-only require_issue capability context, derived FRESH
  from the gate seat's own live row, with a fixed high issue number verified UNBOUND on
  that row.  Nothing is synthesized:  with no live gate-seat row the lane holds.

Every projection is fail closed.  An unreadable census raises Held (never an empty
census), a row whose seat or platform does not match the configured maps is dropped, and
a malformed entry is dropped:  a dropped row can only make the binder hold, never bind.
None of them is dropped silently:  `dropped` counts the bound issues the last finished read left
out, by reason, and `status.json` shows it (`issue_census_dropped`).  `row-invalid` counts rows
instead:  a row that is not a dict, or whose bound_issues is not a list, has no issues to count.
A read that fails keeps those counts and names itself in `read_error` (`issue_census_error`), so no
count is ever mistaken for "nothing left out".
"""

from __future__ import annotations

from collections import Counter

from simple_tools.operator_registry import normalize_platform

from .operator_pr_origin import Held, hold_label

ISSUE_NUMBER_MAX = 99_999_999
PROBE_ATTEMPTS = 8


def _is_int(value) -> bool:
    return type(value) is int


class IssueCensus:
    def __init__(self, census_fn, seat_map, platform_map, *, stop=None, repos=()):
        if not callable(census_fn):
            raise Held("issue-census-unavailable")
        self._census = census_fn
        self.seat_map = {str(k): str(v) for k, v in dict(seat_map).items()}
        self.platform_map = {str(k): str(v) for k, v in dict(platform_map).items()}
        self.stop = stop
        self.repos = tuple(sorted(repos))
        # Two relay slugs may name one seat (swu-rob and swu-ma are both MA).  A session's row names
        # the seat, and every reader of a slug only maps it back to that seat, so either slug says
        # the same thing:  the first one in the settings stands for the seat.
        self._slug_for_tag: dict[str, str] = {}
        for slug, tag in self.seat_map.items():
            self._slug_for_tag.setdefault(tag, slug)
        self.dropped: Counter = Counter()
        self.read_error = ""

    def _read(self):
        if self.stop is not None and self.stop():
            raise Held("operator-stopping")
        try:
            rows = self._census()
        except Held:
            raise
        except Exception as exc:
            raise Held("issue-census-unreadable:" + type(exc).__name__) from exc
        if not isinstance(rows, list):
            raise Held("issue-census-invalid")
        return rows

    def sessions(self) -> list[dict]:
        try:
            rows = self._read()
        except Held as exc:
            self.read_error = hold_label(exc.__cause__ or exc)
            raise
        out = []
        dropped: Counter = Counter()
        for row in rows:
            if not isinstance(row, dict):
                dropped["row-invalid"] += 1
                continue
            if row.get("closed_at"):
                continue
            issues = row.get("bound_issues")
            if issues is None:
                issues = []
            if not isinstance(issues, list):
                dropped["row-invalid"] += 1
                continue
            tag = str(row.get("seat") or "")
            slug = self._slug_for_tag.get(tag)
            platform = self.platform_map.get(tag)
            if slug is None:
                dropped["seat-unmapped"] += len(issues)
                continue
            if not platform:
                dropped["platform-not-configured"] += len(issues)
                continue
            # The registry files a platform under its folded name (grok is grok-leader).
            if normalize_platform(row.get("platform")) != normalize_platform(platform):
                dropped["platform-mismatch"] += len(issues)
                continue
            generation = row.get("generation")
            session, letter = row.get("session_id"), row.get("letter")
            host, scope = row.get("verified_host"), row.get("profile_scope")
            if (
                not _is_int(generation)
                or generation < 1
                or not all(isinstance(v, str) and v for v in (session, letter, host, scope))
            ):
                dropped["identity-incomplete"] += len(issues)
                continue
            entries = []
            for entry in issues:
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("repo"), str)
                    and entry["repo"]
                    and _is_int(entry.get("number"))
                    and 1 <= entry["number"] <= ISSUE_NUMBER_MAX
                    and _is_int(entry.get("generation"))
                    and entry["generation"] == generation
                ):
                    entries.append(
                        {
                            "repo": entry["repo"],
                            "number": entry["number"],
                            "generation": generation,
                            "ts": entry["ts"] if isinstance(entry.get("ts"), str) else "",
                        }
                    )
                else:
                    dropped["issue-invalid"] += 1
            if entries:
                out.append(
                    {
                        "session_id": session,
                        "letter": letter,
                        "generation": generation,
                        "seat": slug,
                        "tag": tag,
                        "verified_host": host,
                        "profile_scope": scope,
                        "bound_issues": entries,
                    }
                )
        self.dropped, self.read_error = dropped, ""
        return out

    def owners(self) -> list[dict]:
        out = []
        for row in self.sessions():
            for entry in row["bound_issues"]:
                out.append(
                    {
                        "repo": entry["repo"],
                        "number": entry["number"],
                        "ts": entry["ts"],
                        "seat": row["seat"],
                        "origin_session_claim": row["session_id"],
                        "origin_letter_claim": row["letter"],
                        "origin_generation_claim": row["generation"],
                    }
                )
        return out

    def probe_target(self, gate_tag: str) -> dict:
        """A fresh exact probe context for the gate seat, or Held (the lane holds)."""
        if not self.repos:
            raise Held("issue-probe-repo-unconfigured")
        live = sorted(
            (r for r in self.sessions() if r["tag"] == gate_tag),
            key=lambda r: (r["letter"], r["session_id"]),
        )
        if not live:
            raise Held("issue-probe-no-live-gate-session")
        row = live[0]
        repo = self.repos[0]
        bound = {(e["repo"].casefold(), e["number"]) for e in row["bound_issues"]}
        for offset in range(PROBE_ATTEMPTS):
            number = ISSUE_NUMBER_MAX - offset
            if (repo.casefold(), number) not in bound:
                return {
                    "seat": gate_tag,
                    "session": row["session_id"],
                    "letter": row["letter"],
                    "generation": row["generation"],
                    "require_issue": "%s#%d" % (repo, number),
                }
        raise Held("issue-probe-number-bound")
