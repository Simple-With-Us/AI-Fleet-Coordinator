"""The Operator's session registry API (listener_registry.py, Path B):  every one of the
registry's 12 ops through the HTTP adapter against a temporary registry, the HMAC
discipline (bad signature 401, wrong method 405, unknown route 404), the Operator-only
register path, cross-seat refusal, the one-writer pieces (operator_register, report-gone, the
in-process reopen and the one Sweeper, AFC-721).

RegistryService.handle is driven directly with a temporary registry file and a fake
clock, so no socket is involved except in the two tests that run the service behind a
real ListenerReadApi on an ephemeral port.  Every key is generated per run, so the
source holds no key-looking literal.

Run:  cd scripts && python3 -m unittest simple_tools.tests.test_listener_registry
"""

from __future__ import annotations

import ast
import json
import os
import secrets
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from simple_tools import listener_api as API
from simple_tools import listener_registry as RG
from simple_tools import operator_registry as OR

SCRIPTS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SCRIPTS))

OPERATOR_KEY = secrets.token_hex(24)
CLAUDE_KEY = secrets.token_hex(24)
CODEX_KEY = secrets.token_hex(24)
MM_KEY = secrets.token_hex(24)
KEYS = {
    "OPERATOR": OPERATOR_KEY,
    "CLAUDE": CLAUDE_KEY,
    "CODEX": CODEX_KEY,
    "MM": MM_KEY,
}
SID_SEED = "session-seed-0001"
SID_CLAUDE = "session-claude-0001"
SID_CODEX = "session-codex-0001"


class FakeClock:
    def __init__(self) -> None:
        self.now = float(int(time.time()))

    def __call__(self) -> float:
        return self.now


def identity(sid: str) -> dict[str, str]:
    # A platform no seat owns (fleet-apps.json `seatApps` names none for it), so these tests may
    # file any seat under it:  the registry refuses a known platform under another seat
    # (AFC-772, the seat tests of RegistryApiTest below).
    return {
        "platform": "testbed",
        "location": "mac",
        "scope": "default",
        "session_id": sid,
    }


class RegistryApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "operator", "registry.sqlite3")
        self.clock = FakeClock()
        self.service = RG.RegistryService(self.db, KEYS, clock=self.clock)
        # The one stale sweeper (AFC-721), which the `sweep` op runs.
        RG.Sweeper(self.service, interval_minutes=15, stale_after_hours=36)

    # ---- one signed call ---------------------------------------------------

    def call(
        self,
        principal: str,
        method: str,
        op: str,
        payload: dict[str, Any] | None = None,
        *,
        key: str | None = None,
        sign_body: bytes | None = None,
        now: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        path = RG.PREFIX + op
        if method == "GET":
            from urllib.parse import urlencode

            query = urlencode(payload or {})
            body = b""
        else:
            query = ""
            body = json.dumps(payload or {}).encode("utf-8")
        signed = sign_body if sign_body is not None else body
        headers = RG.headers(
            key if key is not None else KEYS[principal],
            method,
            path,
            query,
            principal,
            signed,
            self.clock.now if now is None else now,
        )
        raw = path + (("?" + query) if query else "")
        return self.service.handle(method, raw, headers, body)

    def create_store(self) -> None:
        # A store comes into being as a local act on the host that holds it, never
        # through the API:  opening the registry in write mode lays the file down.
        registry = OR.SessionRegistry(self.db)
        registry.close_db()

    def register(self, seat: str, sid: str) -> dict[str, Any]:
        status, answer = self.call(
            "OPERATOR",
            "POST",
            "register",
            {
                **identity(sid),
                "seat": seat,
                "source": "registry-api test",
                "title": "Test session",
                "letter_space": "double",
                "letter_pick": "primary",
            },
        )
        self.assertEqual(status, 200, answer)
        return answer

    # ---- the 12 ops ----------------------------------------------------------

    def test_all_twelve_ops(self) -> None:
        self.create_store()
        # register (Operator only) for two seats.
        claude = self.register("CLAUDE", SID_CLAUDE)
        codex = self.register("CODEX", SID_CODEX)
        self.assertEqual(claude["label"], "AA")
        self.assertEqual(codex["label"], "BB")
        record_id = claude["record_id"]

        # resolve:  the owner seat and the Operator read it;  the letter form matches the CLI's.
        status, found = self.call(
            "CLAUDE", "GET", "resolve", {"platform": "testbed", "letter": "AA"}
        )
        self.assertEqual(status, 200, found)
        self.assertTrue(found["found"])
        self.assertEqual(found["record_id"], record_id)
        status, miss = self.call(
            "CLAUDE", "GET", "resolve", {"platform": "testbed", "letter": "ZZ"}
        )
        self.assertEqual((status, miss["found"]), (200, False))

        # update + touch, by the owning seat.
        status, updated = self.call(
            "CLAUDE", "POST", "update", {**identity(SID_CLAUDE), "title": "Renamed"}
        )
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["outcome"], "updated")
        self.assertEqual(updated["title"], "Renamed")
        status, touched = self.call("CLAUDE", "POST", "touch", identity(SID_CLAUDE))
        self.assertEqual((status, touched["outcome"]), (200, "seen"))

        # held:  the letters this record has held, by record and by identity.
        status, held = self.call("CLAUDE", "GET", "held", {"record_id": record_id})
        self.assertEqual((status, held["letters"]), (200, ["AA"]))
        status, held = self.call("CLAUDE", "GET", "held", identity(SID_CLAUDE))
        self.assertEqual((status, held["record_id"]), (200, record_id))

        # history:  a seat sees only its own rows;  the Operator sees the platform's.
        status, history = self.call("CLAUDE", "GET", "history", {"platform": "testbed"})
        self.assertEqual((status, history["count"]), (200, 1))
        status, history = self.call("OPERATOR", "GET", "history", {"platform": "testbed"})
        self.assertEqual((status, history["count"]), (200, 2))

        # sweep:  nothing is stale yet, so nothing ends.
        status, swept = self.call(
            "CLAUDE", "POST", "sweep", {"platform": "testbed", "seat": "CLAUDE"}
        )
        self.assertEqual((status, swept["count"]), (200, 0))

        # pending-outbox + mark-exported (the Operator's own surface).
        status, pending = self.call("OPERATOR", "GET", "pending-outbox", {"limit": 5})
        self.assertEqual(status, 200, pending)
        self.assertGreaterEqual(pending["count"], 1)
        outbox_id = pending["items"][0]["outbox_id"]
        status, marked = self.call(
            "OPERATOR", "POST", "mark-exported", {"outbox_ids": [outbox_id]}
        )
        self.assertEqual((status, marked["marked"]), (200, 1))

        # relabel (Operator only):  forced with no parent, a pair holder keeps its pair (no pair of the lap is burned).
        status, relabelled = self.call(
            "OPERATOR",
            "POST",
            "relabel",
            {**identity(SID_CLAUDE), "seat": "CLAUDE", "source": "test", "force": True},
        )
        self.assertEqual(status, 200, relabelled)
        self.assertEqual(relabelled["outcome"], "unchanged")
        self.assertEqual(len(relabelled["label"]), 2)

        # close, then reopen:  the pair comes back (a new generation of it).
        status, closed = self.call(
            "CLAUDE", "POST", "close", {**identity(SID_CLAUDE), "reason": "test"}
        )
        self.assertEqual((status, closed["closed"]), (200, True))
        status, reopened = self.call(
            "CLAUDE", "POST", "reopen", {"record_id": record_id}
        )
        self.assertEqual(status, 200, reopened)
        self.assertEqual(reopened["outcome"], "reopened")
        self.assertEqual(len(reopened["label"]), 2)

    # ---- authority -------------------------------------------------------------

    def test_register_and_relabel_refuse_a_non_operator(self) -> None:
        payload = {
            **identity(SID_CLAUDE),
            "seat": "CLAUDE",
            "source": "registry-api test",
        }
        status, answer = self.call("CLAUDE", "POST", "register", payload)
        self.assertEqual(status, 403, answer)
        self.assertEqual(answer["error"], "issuer_refused")
        # Nothing was written:  the store was never created by the refused call.
        self.assertFalse(os.path.isfile(self.db))
        self.create_store()
        self.register("CLAUDE", SID_CLAUDE)
        status, answer = self.call(
            "CLAUDE", "POST", "relabel", {**payload, "force": True}
        )
        self.assertEqual(status, 403, answer)
        self.assertEqual(answer["error"], "issuer_refused")

    def test_register_and_relabel_require_an_existing_store(self) -> None:
        # No op brings a store into being, register and relabel included:  on a
        # host with no store both answer 503, and neither call creates the file.
        # A store is created as a local act on the host that holds it.
        payload = {
            **identity(SID_CLAUDE),
            "seat": "CLAUDE",
            "source": "registry-api test",
        }
        status, answer = self.call("OPERATOR", "POST", "register", payload)
        self.assertEqual((status, answer["error"]), (503, "unavailable"), answer)
        status, answer = self.call(
            "OPERATOR", "POST", "relabel", {**payload, "force": True}
        )
        self.assertEqual((status, answer["error"]), (503, "unavailable"), answer)
        self.assertFalse(os.path.isfile(self.db))

    def test_cross_seat_access_is_refused_with_an_unfolded_identity(self) -> None:
        # The registry stores the identity folded (the platform folded by
        # normalize_platform, the session id trimmed by session_ids.check) and
        # its mutation functions fold before their lookups, so the ownership
        # pre-check folds too:  an unfolded identity that missed the stored row
        # once read as "no row, no refusal" and the mutation landed on the other
        # seat's session.
        self.create_store()
        self.register("CLAUDE", SID_CLAUDE)
        unfolded = {
            "platform": "TestBed",
            "location": "mac",
            "scope": "default",
            "session_id": " %s " % SID_CLAUDE,
        }
        for op, payload in (
            ("update", {**unfolded, "title": "Stolen"}),
            ("touch", unfolded),
            ("close", unfolded),
        ):
            status, answer = self.call("CODEX", "POST", op, payload)
            self.assertEqual(status, 403, (op, answer))
        # The owning seat with the same unfolded identity is still itself:  the
        # fold finds its row, the call goes through, and the row was not closed
        # by the refused close above.
        status, answer = self.call("CLAUDE", "POST", "touch", unfolded)
        self.assertEqual(status, 200, answer)

    def test_cross_seat_access_is_refused(self) -> None:
        self.create_store()
        claude = self.register("CLAUDE", SID_CLAUDE)
        self.register("CODEX", SID_CODEX)
        record_id = claude["record_id"]
        cases = [
            ("GET", "resolve", {"platform": "testbed", "letter": "AA"}),
            ("POST", "update", {**identity(SID_CLAUDE), "title": "Stolen"}),
            ("POST", "touch", identity(SID_CLAUDE)),
            ("POST", "close", identity(SID_CLAUDE)),
            ("POST", "reopen", {"record_id": record_id}),
            ("GET", "held", {"record_id": record_id}),
            ("POST", "sweep", {"platform": "testbed", "seat": "CLAUDE"}),
        ]
        for method, op, payload in cases:
            status, answer = self.call("CODEX", method, op, payload)
            self.assertEqual(status, 403, (op, answer))
        # The Operator may act for any seat, and the outbox is the Operator's alone.
        status, _found = self.call(
            "OPERATOR", "GET", "resolve", {"platform": "testbed", "letter": "AA"}
        )
        self.assertEqual(status, 200)
        for method, op, payload in (
            ("GET", "pending-outbox", {}),
            ("POST", "mark-exported", {"outbox_ids": []}),
        ):
            status, answer = self.call("CLAUDE", method, op, payload)
            self.assertEqual(status, 403, (op, answer))

    # ---- the HMAC discipline ------------------------------------------------------

    def test_hmac_discipline(self) -> None:
        self.create_store()
        self.register("CLAUDE", SID_CLAUDE)
        query = {"platform": "testbed", "letter": "AA"}
        # A bad signature is 401.
        status, answer = self.call("CLAUDE", "GET", "resolve", query, key=CODEX_KEY)
        self.assertEqual((status, answer["error"]), (401, "unauthorized"))
        # A stale timestamp is 401.
        status, answer = self.call(
            "CLAUDE", "GET", "resolve", query, now=self.clock.now - RG.MAX_SKEW_S - 60
        )
        self.assertEqual(status, 401, answer)
        # A body that is not the signed body is 401.
        status, answer = self.call(
            "CLAUDE",
            "POST",
            "touch",
            identity(SID_CLAUDE),
            sign_body=b"{}",
        )
        self.assertEqual(status, 401, answer)
        # An unknown principal is 404, and so is one whose key is too short to accept.
        status, answer = self.call("CLAUDE", "GET", "resolve", query, key=OPERATOR_KEY)
        # (OPERATOR_KEY is a real key, but not CLAUDE's:  that is a bad signature, 401.)
        self.assertEqual(status, 401, answer)
        ghost = RG.headers(
            secrets.token_hex(24), "GET", RG.PREFIX + "resolve",
            "platform=testbed&letter=AA", "GHOST", b"", self.clock.now,
        )
        status, answer = self.service.handle(
            "GET", RG.PREFIX + "resolve?platform=testbed&letter=AA", ghost, b""
        )
        self.assertEqual(status, 404, answer)
        short = RG.RegistryService(self.db, {"SHORTY": "x" * 10}, clock=self.clock)
        status, answer = short.handle(
            "GET",
            RG.PREFIX + "resolve?platform=testbed&letter=AA",
            RG.headers("x" * 10, "GET", RG.PREFIX + "resolve",
                       "platform=testbed&letter=AA", "SHORTY", b"", self.clock.now),
            b"",
        )
        self.assertEqual(status, 404, answer)

    def test_method_and_route_discipline(self) -> None:
        # A known op with the wrong method is 405, signed or not.
        status, answer = self.call("OPERATOR", "POST", "resolve", {"platform": "testbed"})
        self.assertEqual((status, answer["error"]), (405, "method_not_allowed"))
        status, answer = self.call("OPERATOR", "GET", "register", {})
        self.assertEqual(status, 405, answer)
        status, answer = self.service.handle("DELETE", RG.PREFIX + "resolve", {}, b"")
        self.assertEqual(status, 405, answer)
        # An unknown route is 404.
        status, answer = self.service.handle("GET", RG.PREFIX + "nope", {}, b"")
        self.assertEqual(status, 404, answer)
        status, answer = self.service.handle("GET", "/listener/v1/CLAUDE/status", {}, b"")
        self.assertEqual(status, 404, answer)

    # ---- a platform's chat is filed under one of its own seats (AFC-772) -----------

    def ask(
        self, op: str, platform: str, seat: str, sid: str = SID_SEED, **extra: Any
    ) -> tuple[int, dict[str, Any]]:
        return self.call(
            "OPERATOR",
            "POST",
            op,
            {
                "platform": platform,
                "location": "mac",
                "scope": "default",
                "session_id": sid,
                "seat": seat,
                "source": "seat guard test",
                **extra,
            },
        )

    def legacy(self, platform: str, seat: str, sid: str = SID_SEED) -> dict[str, Any]:
        """A row as one was filed before the check existed:  the pair went in unquestioned."""
        with mock.patch.object(OR, "check_seat_platform", lambda *_: None):
            status, answer = self.ask("register", platform, seat, sid)
        self.assertEqual(status, 200, answer)
        return answer

    def rows(self) -> int:
        conn = sqlite3.connect(self.db)
        try:
            return sum(
                conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
                for table in ("sessions", "alias_assignments", "events", "export_outbox")
            )
        finally:
            conn.close()

    def test_a_claude_chat_under_zc_is_400_with_its_own_code_and_no_row(self) -> None:
        self.create_store()
        lines: list[tuple[str, dict[str, Any]]] = []
        self.service.log = lambda event, **fields: lines.append((event, fields))
        status, answer = self.ask("register", "claude", "ZC")
        self.assertEqual(status, 400, answer)
        self.assertEqual(
            answer,
            {
                "error": "platform claude registers under seat CLAUDE, not ZC",
                "code": "seat_platform_mismatch",
                "platform": "claude",
                "seat": "ZC",
                "expected": ["CLAUDE"],
            },
        )
        self.assertEqual(self.rows(), 0)
        status, history = self.call("OPERATOR", "GET", "history", {"platform": "claude"})
        self.assertEqual((status, history["count"]), (200, 0))
        self.assertEqual(
            [fields for event, fields in lines if event == "registry-api-refused"],
            [
                {
                    "principal": "OPERATOR",
                    "op": "register",
                    "reason": "seat_platform_mismatch",
                    "platform": "claude",
                    "seat": "ZC",
                }
            ],
        )

    def test_each_platforms_own_seat_registers(self) -> None:
        self.create_store()
        for platform, seat in (("claude", "CLAUDE"), ("zcode", "ZC"), ("minimax", "MM")):
            status, answer = self.ask("register", platform, seat)
            self.assertEqual((status, answer.get("label")), (200, "AA"), answer)

    def test_a_platform_the_table_does_not_know_registers_under_any_seat(self) -> None:
        self.create_store()
        for index, seat in enumerate(("ZC", "CLAUDE", "SOMETHING-NEW")):
            status, answer = self.ask("register", "newplatform", seat, "new-%d" % index)
            self.assertEqual((status, answer.get("outcome")), (200, "registered"), answer)

    def test_a_launchers_bot_is_checked_against_its_pattern(self) -> None:
        self.create_store()
        status, answer = self.ask("register", "botfleet", "BF-FIXER", "bf-0001")
        self.assertEqual((status, answer.get("label")), (200, "AA"), answer)
        status, answer = self.ask("register", "botfleet", "bf-oracle", "bf-0002")
        self.assertEqual((status, answer.get("label")), (200, "BB"), answer)
        status, answer = self.ask("register", "botfleet", "CLAUDE", "bf-0003")
        self.assertEqual((status, answer.get("code")), (400, "seat_platform_mismatch"), answer)
        self.assertEqual(answer["expected"], ["BF-*"])
        status, answer = self.ask("register", "grok-bot", "GB-COMPILER", "gb-0001")
        self.assertEqual(status, 200, answer)

    def test_case_aliases_and_adapter_names_do_not_get_around_it(self) -> None:
        self.create_store()
        for platform, seat in (("Claude", "zc"), ("cursor-cloud", " ZC "), ("grok-build", "MM")):
            status, answer = self.ask("register", platform, seat)
            self.assertEqual((status, answer.get("code")), (400, "seat_platform_mismatch"), answer)
        self.assertEqual(self.rows(), 0)
        for index, (platform, seat, namespace, tag) in enumerate(
            (
                ("Claude", "claude", "claude", "CLAUDE"),
                ("claude", " CLAUDE ", "claude", "CLAUDE"),
                ("cursor-cloud", "Cursor", "cursor", "CURSOR"),
                ("grok-build", "Grok Build", "grok-leader", "GROK"),
            )
        ):
            sid = "right-%d" % index
            status, answer = self.ask("register", platform, seat, sid)
            self.assertEqual((status, answer.get("outcome")), (200, "registered"), answer)
            # The row is filed under the tag, not as typed, so the same chat resumes under the tag and the wake
            # router reads the row's seat.
            status, found = self.call(
                "OPERATOR", "GET", "resolve", {"platform": namespace, "letter": answer["label"]}
            )
            self.assertEqual((status, found.get("seat")), (200, tag), found)
            status, again = self.ask("register", namespace, tag, sid)
            self.assertEqual(
                (status, again.get("outcome"), again.get("record_id")), (200, "resumed", answer["record_id"]), again
            )

    def test_a_relabel_names_the_seat_in_any_spelling_the_check_accepts(self) -> None:
        self.create_store()
        status, made = self.ask("register", "claude", "CLAUDE")
        self.assertEqual(status, 200, made)
        status, answer = self.ask("relabel", "claude", "claude", force=True)
        self.assertEqual(
            (status, answer.get("record_id"), answer.get("outcome")), (200, made["record_id"], "unchanged"), answer
        )

    def test_a_relabel_into_a_mismatch_is_400_and_moves_no_letter(self) -> None:
        self.create_store()
        made = self.legacy("claude", "ZC")
        before = self.rows()
        status, answer = self.ask("relabel", "claude", "ZC", force=True)
        self.assertEqual((status, answer.get("code")), (400, "seat_platform_mismatch"), answer)
        self.assertEqual(self.rows(), before)
        status, found = self.call(
            "OPERATOR", "GET", "resolve", {"platform": "claude", "letter": made["label"]}
        )
        self.assertEqual((status, found["seat"]), (200, "ZC"))

    def test_a_row_filed_under_a_wrong_seat_earlier_can_still_be_touched_and_closed(self) -> None:
        self.create_store()
        made = self.legacy("claude", "ZC")
        where = {"platform": "claude", "location": "mac", "scope": "default", "session_id": SID_SEED}
        # While the row is live, a resume under the seat it is stored under still answers its letter:  a refused
        # resume left the chat's hook unable to end the row.  A new chat under that seat is refused as before.
        status, answer = self.ask("register", "claude", "ZC")
        self.assertEqual(
            (status, answer.get("outcome"), answer.get("label")), (200, "resumed", made["label"]), answer
        )
        status, answer = self.ask("register", "claude", "ZC", "session-new-0001")
        self.assertEqual((status, answer.get("code")), (400, "seat_platform_mismatch"), answer)
        status, answer = self.call("OPERATOR", "POST", "touch", where)
        self.assertEqual((status, answer.get("outcome")), (200, "seen"), answer)
        status, answer = self.call("OPERATOR", "POST", "update", {**where, "title": "Still Here"})
        self.assertEqual((status, answer.get("outcome")), (200, "updated"), answer)
        status, answer = self.call("OPERATOR", "POST", "close", {**where, "reason": "session ended"})
        self.assertEqual((status, answer.get("closed"), answer.get("label")), (200, True, made["label"]))
        # Closed, it is not brought back under the wrong seat, and nothing about the row changes.
        before = self.rows()
        status, answer = self.ask("register", "claude", "ZC")
        self.assertEqual((status, answer.get("code")), (400, "seat_platform_mismatch"), answer)
        self.assertEqual(self.rows(), before)
        # ... and a host may still report such a chat gone.
        self.legacy("claude", "ZC", "session-gone-0001")
        self.service.gone_report_live_minutes = 0  # a row seen this lately is otherwise kept as in use
        status, answer = self.call(
            "OPERATOR",
            "POST",
            "report-gone",
            {"platform": "claude", "verified_host": "mac", "native_session_ids": ["session-gone-0001"]},
        )
        self.assertEqual((status, answer.get("count")), (200, 1), answer)

    def test_a_register_under_the_platforms_own_seat_heals_a_row_filed_under_another(self) -> None:
        # The three Mac chats of AFC-772:  platform claude, seat ZC, open.  Their hook, once its seat is
        # right, registers as CLAUDE and gets the letter it already holds, now filed under CLAUDE.
        self.create_store()
        made = self.legacy("claude", "ZC")
        status, answer = self.ask("register", "claude", "CLAUDE")
        self.assertEqual(
            (status, answer.get("outcome"), answer.get("label"), answer.get("generation")),
            (200, "resumed", made["label"], made["generation"]),
            answer,
        )
        self.assertEqual(answer.get("record_id"), made["record_id"])
        status, found = self.call("OPERATOR", "GET", "resolve", {"platform": "claude", "letter": made["label"]})
        self.assertEqual((status, found.get("seat")), (200, "CLAUDE"), found)
        # The principal CLAUDE can now act on the row (a seat acts only on its own sessions).
        where = {"platform": "claude", "location": "mac", "scope": "default", "session_id": SID_SEED}
        status, answer = self.call("CLAUDE", "POST", "touch", where)
        self.assertEqual((status, answer.get("outcome")), (200, "seen"), answer)
        # Never the other way:  the wrong seat against the healed row is 400 and the row stays.
        before = self.rows()
        status, answer = self.ask("register", "claude", "ZC")
        self.assertEqual((status, answer.get("code")), (400, "seat_platform_mismatch"), answer)
        self.assertEqual(self.rows(), before)
        status, found = self.call("OPERATOR", "GET", "resolve", {"platform": "claude", "letter": made["label"]})
        self.assertEqual(found.get("seat"), "CLAUDE", found)

    def test_an_unreadable_seat_table_refuses_nothing_and_is_logged_once(self) -> None:
        self.create_store()
        lines: list[tuple[str, dict[str, Any]]] = []
        self.service.log = lambda event, **fields: lines.append((event, fields))
        missing = os.path.join(self.tmp.name, "no-such", "fleet-apps.json")
        with mock.patch.dict(os.environ, {"FLEET_APPS_JSON": missing}):
            for index in range(2):
                status, answer = self.ask("register", "claude", "ZC", "blind-%d" % index)
                self.assertEqual((status, answer.get("outcome")), (200, "registered"), answer)
        table = [fields for event, fields in lines if event == "registry-seat-table"]
        self.assertEqual(len(table), 1, lines)
        self.assertFalse(table[0]["ok"])
        self.assertIn("cannot read", table[0]["error"])
        # Readable again:  the check is back, and the log says so once.
        status, answer = self.ask("register", "claude", "ZC", "blind-2")
        self.assertEqual((status, answer.get("code")), (400, "seat_platform_mismatch"), answer)
        table = [fields for event, fields in lines if event == "registry-seat-table"]
        self.assertEqual([fields["ok"] for fields in table], [False, True])

    # ---- behind the real listener server -------------------------------------------

    def _serve(self) -> API.ListenerReadApi:
        server = API.ListenerReadApi(
            "127.0.0.1", 0, self.tmp.name, {}, clock=self.clock, registry=self.service
        )
        server.start()
        self.addCleanup(server.close)
        return server

    def _http(
        self, server: API.ListenerReadApi, principal: str, method: str, op: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        from urllib.parse import urlencode

        host, port = server.address
        path = RG.PREFIX + op
        if method == "GET":
            query = urlencode(payload or {})
            body = b""
        else:
            query = ""
            body = json.dumps(payload or {}).encode("utf-8")
        url = "http://%s:%d%s%s" % (host, port, path, ("?" + query) if query else "")
        request = urllib.request.Request(
            url, data=body if method == "POST" else None, method=method
        )
        for name, value in RG.headers(
            KEYS[principal], method, path, query, principal, body, self.clock.now
        ).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_behind_the_listener_server(self) -> None:
        self.create_store()
        server = self._serve()
        status, answer = self._http(
            server, "OPERATOR", "POST", "register",
            {**identity(SID_CLAUDE), "seat": "CLAUDE", "source": "socket test",
             "letter_space": "double", "letter_pick": "primary"},
        )
        self.assertEqual((status, answer["label"]), (200, "AA"))
        status, answer = self._http(
            server, "CLAUDE", "GET", "resolve", {"platform": "testbed", "letter": "AA"}
        )
        self.assertEqual((status, answer["found"]), (200, True))
        # A request naming no principal is 404 (the notes queue's discipline:  an unknown
        # principal is not found, a known one with a bad signature is 401), and another
        # method entirely is 405.
        host, port = server.address
        request = urllib.request.Request(
            "http://%s:%d%sresolve?platform=testbed&letter=AA" % (host, port, RG.PREFIX),
            method="GET",
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 404)
        request = urllib.request.Request(
            "http://%s:%d%sresolve" % (host, port, RG.PREFIX), method="DELETE"
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 405)


class OneWriterTest(RegistryApiTest):
    """AFC-721:  the Eavesdropper is the only registry writer.  Its register path refuses a
    missing store, report-gone closes only what a host names (within the share guard), the
    reopen no longer imports a client module, and the one Sweeper ends stale replaced letters
    for every platform."""

    def setUp(self) -> None:
        super().setUp()
        # The share tests below report rows the moment they are registered.  A row seen that lately is one the
        # handler keeps (its chat is in use), so that rule is off here;  the tests of the rule turn it on.
        self.service.gone_report_live_minutes = 0

    def seen(self, sid: str, minutes_ago: float) -> None:
        """Set when a row was last seen (its chat's hook last touched it)."""
        when = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat(timespec="milliseconds")
        conn = sqlite3.connect(self.db)
        try:
            with conn:
                conn.execute(
                    "UPDATE sessions SET last_seen_at = ? WHERE native_session_id = ?",
                    (when.replace("+00:00", "Z"), sid),
                )
        finally:
            conn.close()

    def gone(self, sids: list[str], **extra: Any) -> tuple[int, dict[str, Any]]:
        return self.call(
            "OPERATOR",
            "POST",
            "report-gone",
            {"platform": "testbed", "verified_host": "mac", "native_session_ids": sids, **extra},
        )

    def age(self, sid: str, hours: float) -> None:
        stamp = (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        conn = sqlite3.connect(self.db)
        try:
            with conn:
                conn.execute(
                    "UPDATE sessions SET last_seen_at = ?, registered_at = ?"
                    " WHERE native_session_id = ?",
                    (stamp, stamp, sid),
                )
        finally:
            conn.close()

    def open_sids(self) -> set[str]:
        conn = sqlite3.connect(self.db)
        try:
            return {
                row[0]
                for row in conn.execute(
                    "SELECT native_session_id FROM sessions WHERE closed_at IS NULL"
                )
            }
        finally:
            conn.close()

    # ---- operator_register ----------------------------------------------------

    def test_operator_register_never_creates_a_store(self) -> None:
        with self.assertRaises(OR.RegistryUnavailable):
            self.service.operator_register(
                platform="testbed",
                verified_host="mac",
                profile_scope="default",
                native_session_id=SID_CLAUDE,
                seat="CLAUDE",
                source="test",
            )
        self.assertFalse(os.path.exists(self.db))

    def test_operator_register_always_issues_as_the_operator(self) -> None:
        self.create_store()
        out = self.service.operator_register(
            platform="testbed",
            verified_host="mac",
            profile_scope="default",
            native_session_id=SID_CLAUDE,
            seat="CLAUDE",
            source="test",
            issuer="CLAUDE",
        )
        self.assertEqual(out["outcome"], "registered", out)

    # ---- reopen ---------------------------------------------------------------

    def test_reopen_does_not_import_the_client_module(self) -> None:
        source = Path(RG.__file__).read_text(encoding="utf-8")
        self.assertNotIn("platform_letter", source)
        self.create_store()
        record_id = self.register("CLAUDE", SID_CLAUDE)["record_id"]
        self.call("CLAUDE", "POST", "close", {**identity(SID_CLAUDE), "reason": "test"})
        with mock.patch.dict(sys.modules, {"simple_tools.platform_letter": None}):
            status, reopened = self.call("CLAUDE", "POST", "reopen", {"record_id": record_id})
        self.assertEqual(status, 200, reopened)
        self.assertEqual(len(reopened["label"]), 2)

    def test_a_reopened_chat_keeps_the_pair_and_generation_it_held_however_the_pair_was_used_since(self) -> None:
        # Owner, Dec 17 2026 (AFC-1018):  a closed row is dormant for routing, never a released identity.  The
        # register op answers resumed_closed for it, and the reopen the letter client sends next names the pair
        # and generation the chat held before, here while another live chat holds the same pair.
        self.create_store()
        first = self.register("CLAUDE", "idle-1")  # AA.1
        record_id = first["record_id"]
        status, _closed = self.call("CLAUDE", "POST", "close", {**identity("idle-1"), "reason": "test"})
        self.assertEqual(status, 200)
        for index in range(25):
            self.register("CLAUDE", "fill-%02d" % index)  # BB.1 ... ZZ.1
        holder = self.register("CLAUDE", "next")  # AA.2:  AA is the free pair with the fewest past issues
        self.assertEqual((holder["label"], holder["generation"]), ("AA", 2))
        resumed = self.register("CLAUDE", "idle-1")
        self.assertEqual(
            (resumed["outcome"], resumed["record_id"], resumed["label"]),
            ("resumed_closed", record_id, ""),
        )
        status, reopened = self.call("CLAUDE", "POST", "reopen", {"record_id": record_id})
        self.assertEqual(status, 200, reopened)
        self.assertEqual(
            (
                reopened["outcome"],
                reopened["record_id"],
                reopened["label"],
                reopened["generation"],
                reopened["previous"],
            ),
            ("reopened", record_id, "AA", 1, "AA"),
        )
        # The returned chat is open again beside the holder:  27 chats, two of them on AA.
        self.assertEqual(len(self.open_sids()), 27)
        # Two live generations of one pair:  a generation resolves exactly, and the bare pair is ambiguous.
        for generation, record in (("1", record_id), ("2", holder["record_id"])):
            status, found = self.call(
                "OPERATOR",
                "GET",
                "resolve",
                {"platform": "testbed", "letter": "AA", "generation": generation},
            )
            self.assertEqual((status, found["found"], found["record_id"]), (200, True, record))
        status, found = self.call("OPERATOR", "GET", "resolve", {"platform": "testbed", "letter": "AA"})
        self.assertEqual((status, found), (200, {"label": "AA", "found": False, "ambiguous": True}))

    def test_a_chat_the_sweeper_closed_keeps_its_pair_and_generation_when_it_comes_back(self) -> None:
        # The sweeper is unchanged:  its close still means "not a live routing target".  The pair it freed is
        # issued again, and the chat that comes back is the pair and generation it had (owner, Dec 17 2026).
        self.create_store()
        first = self.register("CLAUDE", "idle-2")  # AA.1
        self.age("idle-2", 40)
        self.register("CLAUDE", "new-2")  # BB.1:  a newer chat of the same seat, host and scope replaces it
        result = self.sweeper().run(self.clock.now)
        self.assertEqual((result["ended"], self.open_sids()), (1, {"new-2"}))
        for index in range(24):
            self.register("CLAUDE", "fill-%02d" % index)  # CC.1 ... ZZ.1
        holder = self.register("CLAUDE", "next")  # AA.2
        self.assertEqual((holder["label"], holder["generation"]), ("AA", 2))
        resumed = self.register("CLAUDE", "idle-2")
        self.assertEqual((resumed["outcome"], resumed["record_id"]), ("resumed_closed", first["record_id"]))
        status, reopened = self.call("CLAUDE", "POST", "reopen", {"record_id": first["record_id"]})
        self.assertEqual(
            (status, reopened["label"], reopened["generation"], reopened["previous"]),
            (200, "AA", 1, "AA"),
        )
        status, found = self.call(
            "OPERATOR", "GET", "resolve", {"platform": "testbed", "letter": "AA", "generation": "1"}
        )
        self.assertEqual((status, found["record_id"]), (200, first["record_id"]))
        status, found = self.call(
            "OPERATOR", "GET", "resolve", {"platform": "testbed", "letter": "AA", "generation": "2"}
        )
        self.assertEqual((status, found["record_id"]), (200, holder["record_id"]))

    # ---- AFC-1097:  a swept chat is woken by its own letter ---------------------------

    def swept(self, sid: str = "idle-3") -> dict[str, Any]:
        """Register `sid` (AA.1), replace it with a newer chat (BB.1), and let the real sweeper
        close it for idleness."""
        first = self.register("CLAUDE", sid)
        self.age(sid, 40)
        self.register("CLAUDE", sid + "-new")
        result = self.sweeper().run(self.clock.now)
        self.assertEqual(result["ended"], 1, result)
        return first

    def resolve(self, principal: str = "CLAUDE", **query: str) -> dict[str, Any]:
        status, found = self.call(principal, "GET", "resolve", {"platform": "testbed", **query})
        self.assertEqual(status, 200, found)
        return found

    def test_a_swept_chat_rides_beside_the_miss_of_its_own_letter(self) -> None:
        # Owner, Dec 24 2026 (AFC-1097):  "Naming an idle chat that was marked closed should wake that chat."
        self.create_store()
        first = self.swept()
        for query in ({"letter": "AA"}, {"letter": "AA", "generation": "1"}):
            found = self.resolve(**query)
            self.assertIs(found["found"], False)  # every reader that knows only `found` reads a miss
            held = found[OR.DORMANT_KEY]
            self.assertEqual(
                (held["record_id"], held["label"], held["generation"], held["native_session_id"]),
                (first["record_id"], "AA", 1, "idle-3"),
            )
            self.assertIs(held["dormant"], True)
            self.assertEqual(held["seat"], "CLAUDE")
        self.assertNotIn(OR.DORMANT_KEY, self.resolve(letter="AA", generation="2"))

    def test_a_chat_that_ended_is_not_dormant(self) -> None:
        self.create_store()
        self.register("CLAUDE", "ended-1")  # AA.1
        status, _ = self.call(
            "CLAUDE", "POST", "close", {**identity("ended-1"), "reason": "session ended", "source": "hook"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.resolve(letter="AA"), {"label": "AA", "found": False})

    def test_a_failed_dormant_lookup_answers_a_miss_that_says_so(self) -> None:
        self.create_store()
        self.swept()
        with mock.patch.object(
            OR, "resolve_dormant_label", side_effect=OR.RegistryUnavailable("OperationalError")
        ):
            self.assertEqual(
                self.resolve(letter="AA"),
                {"label": "AA", "found": False, OR.DORMANT_UNREAD_KEY: True},
            )

    def test_another_seats_principal_never_sees_the_swept_chat(self) -> None:
        self.create_store()
        self.swept()
        self.assertEqual(self.resolve("CODEX", letter="AA"), {"label": "AA", "found": False})
        self.assertIn(OR.DORMANT_KEY, self.resolve("OPERATOR", letter="AA"))

    def test_a_reopened_chat_answers_live_again(self) -> None:
        self.create_store()
        first = self.swept()
        status, _ = self.call("CLAUDE", "POST", "reopen", {"record_id": first["record_id"]})
        self.assertEqual(status, 200)
        found = self.resolve(letter="AA")
        self.assertEqual((found["found"], found["record_id"]), (True, first["record_id"]))
        self.assertNotIn(OR.DORMANT_KEY, found)

    def test_the_newest_holder_of_a_reissued_pair_wins(self) -> None:
        self.create_store()
        first = self.swept()  # AA.1 swept, BB.1 live
        for index in range(24):
            self.register("CLAUDE", "fill-%02d" % index)  # CC.1 ... ZZ.1
        holder = self.register("CLAUDE", "next")  # AA.2
        self.assertEqual((holder["label"], holder["generation"]), ("AA", 2))
        found = self.resolve(letter="AA")
        self.assertEqual((found["found"], found["record_id"]), (True, holder["record_id"]))
        # The newer holder ends for real:  the bare pair no longer digs up the older swept chat,
        # but its own generation still names it.
        status, _ = self.call(
            "CLAUDE", "POST", "close", {**identity("next"), "reason": "session ended", "source": "hook"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.resolve(letter="AA"), {"label": "AA", "found": False})
        held = self.resolve(letter="AA", generation="1")[OR.DORMANT_KEY]
        self.assertEqual(held["record_id"], first["record_id"])

    # ---- report-gone ------------------------------------------------------------

    def test_report_gone_is_the_operators_alone(self) -> None:
        self.create_store()
        self.register("CLAUDE", SID_CLAUDE)
        status, answer = self.call(
            "CLAUDE",
            "POST",
            "report-gone",
            {"platform": "testbed", "verified_host": "mac", "native_session_ids": [SID_CLAUDE]},
        )
        self.assertEqual(status, 403, answer)
        self.assertIn(SID_CLAUDE, self.open_sids())

    def test_report_gone_closes_only_the_named_rows_of_that_host(self) -> None:
        self.create_store()
        for sid in ("gone-1", "keep-1", "keep-2", "keep-3"):
            self.register("CLAUDE", sid)
        status, answer = self.gone(["gone-1", "not-registered"])
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["count"], 1)
        self.assertEqual(answer["closed"][0]["native_session_id"], "gone-1")
        self.assertEqual(self.open_sids(), {"keep-1", "keep-2", "keep-3"})
        conn = sqlite3.connect(self.db)
        try:
            sources = [
                row[0] for row in conn.execute("SELECT source FROM events WHERE event = 'close'")
            ]
        finally:
            conn.close()
        self.assertIn(RG.SOURCE_HOST_REPORT, sources)
        # Another host's rows are never touched by this host's report.
        status, answer = self.call(
            "OPERATOR",
            "POST",
            "report-gone",
            {"platform": "testbed", "verified_host": "server", "native_session_ids": ["keep-1"]},
        )
        self.assertEqual((status, answer["count"]), (200, 0), answer)
        self.assertIn("keep-1", self.open_sids())

    def test_report_gone_refuses_more_than_the_share_and_writes_nothing(self) -> None:
        self.create_store()
        for sid in ("sess-1", "sess-2", "sess-3", "sess-4"):
            self.register("CLAUDE", sid)
        status, answer = self.gone(["sess-1", "sess-2", "sess-3"])
        self.assertEqual(status, 409, answer)
        self.assertEqual(answer["code"], "gone_share_exceeded")
        self.assertEqual(answer["allowed_now"], 2, answer)
        self.assertEqual(self.open_sids(), {"sess-1", "sess-2", "sess-3", "sess-4"})
        # Half is allowed at the default share.
        status, answer = self.gone(["sess-1", "sess-2"])
        self.assertEqual((status, answer["count"]), (200, 2), answer)

    def test_report_gone_keeps_a_row_its_chat_touched_lately(self) -> None:
        # A chat in use is not gone, whoever says so:  the reporting host is often not the host the chat runs on.
        del self.service.gone_report_live_minutes  # the service's own rule:  45 minutes
        self.assertEqual(RG.DEFAULT_GONE_REPORT_LIVE_MINUTES, 45)
        self.create_store()
        others = ["other-%d" % n for n in range(1, 5)]
        for sid in ("busy-1", "busy-2", "quiet-1", "quiet-2", *others):
            self.register("CLAUDE", sid)
        self.seen("busy-2", 44)  # inside the window
        self.seen("quiet-1", 46)  # just outside it
        self.seen("quiet-2", 600)
        status, answer = self.gone(["busy-1", "busy-2", "quiet-1", "quiet-2", "never-registered"])
        self.assertEqual(status, 200, answer)
        self.assertEqual(sorted(row["native_session_id"] for row in answer["closed"]), ["quiet-1", "quiet-2"])
        self.assertEqual((answer["kept"], answer["kept_count"]), (["busy-1", "busy-2"], 2))
        # The keys a caller from before this rule reads are as they were.
        self.assertEqual((answer["count"], answer["live"]), (2, 8))
        self.assertEqual(self.open_sids(), {"busy-1", "busy-2", *others})
        # Once its hook has been quiet for longer than the window, the same report closes it.
        self.seen("busy-1", 50)
        status, answer = self.gone(["busy-1", "busy-2"])
        self.assertEqual((status, answer["count"], answer["kept"]), (200, 1, ["busy-2"]), answer)

    def test_the_window_is_the_services_own_clock_and_kept_is_a_sorted_list_of_ids_once(self) -> None:
        self.create_store()
        for sid in ("busy-1", "busy-2", *("other-%d" % n for n in range(1, 9))):
            self.register("CLAUDE", sid)
        # The same chat id held by two rows (two profile scopes) is one id in the answer, and both rows stay open.
        for scope in ("one", "two"):
            OR.register_session(
                self.db, platform="testbed", verified_host="mac", profile_scope=scope, native_session_id="twice-1",
                seat="CLAUDE", source="test", issuer=OR.ISSUER_OPERATOR,
            )
        for sid in ("busy-2", "busy-1", "twice-1"):
            self.seen(sid, 1)
        del self.service.gone_report_live_minutes
        self.service.gone_report_live_minutes = 2  # a window of two minutes
        status, answer = self.gone(["busy-2", "twice-1", "busy-1"])
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["kept"], answer["kept_count"], answer["count"]), (["busy-1", "busy-2", "twice-1"], 3, 0))
        # With the service's own clock four minutes on (inside the signature skew), the same rows were last seen five
        # minutes ago:  outside the window, so the report closes them.  The wall clock would have kept them.
        self.service.clock = lambda: time.time() + 4 * 60
        status, answer = self.gone(["busy-2", "twice-1", "busy-1"])
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["kept"], answer["kept_count"]), ([], 0))
        self.assertEqual(sorted({row["native_session_id"] for row in answer["closed"]}), ["busy-1", "busy-2", "twice-1"])

    def test_report_gone_counts_no_kept_row_against_the_share(self) -> None:
        del self.service.gone_report_live_minutes
        self.create_store()
        for sid in ("sess-1", "sess-2", "sess-3", "sess-4"):
            self.register("CLAUDE", sid)
        self.seen("sess-1", 120)
        # Three of four live rows are named, which the share would refuse:  two are in use, so one is asked of it.
        status, answer = self.gone(["sess-1", "sess-2", "sess-3"])
        self.assertEqual((status, answer["count"], answer["kept"]), (200, 1, ["sess-2", "sess-3"]), answer)
        # A report that names only rows in use closes nothing and is not a refusal.
        status, answer = self.gone(["sess-2", "sess-3", "sess-4"])
        self.assertEqual((status, answer["closed"], answer["kept_count"]), (200, [], 3), answer)
        # A row with no time at all is not known to be in use:  it is closed as before.
        conn = sqlite3.connect(self.db)
        try:
            with conn:
                conn.execute("UPDATE sessions SET last_seen_at = '' WHERE native_session_id = 'sess-4'")
        finally:
            conn.close()
        status, answer = self.gone(["sess-4"])
        self.assertEqual((status, answer["count"], answer["kept"]), (200, 1, []), answer)

    def test_report_gone_may_close_a_hosts_last_chat(self) -> None:
        self.create_store()
        self.register("CLAUDE", "only-1")
        status, answer = self.gone(["only-1"])
        self.assertEqual((status, answer["count"]), (200, 1), answer)
        self.assertEqual(self.open_sids(), set())

    def test_report_gone_validates_its_body(self) -> None:
        self.create_store()
        for body in (
            {"platform": "testbed", "verified_host": "mac", "native_session_ids": "x"},
            {"platform": "testbed", "verified_host": "mac", "native_session_ids": [""]},
            {"platform": "testbed", "native_session_ids": ["x"]},
            {"platform": "testbed", "verified_host": "laptop", "native_session_ids": ["x"]},
            {
                "platform": "testbed",
                "verified_host": "mac",
                "native_session_ids": ["x"] * (RG.MAX_GONE_IDS + 1),
            },
        ):
            status, answer = self.call("OPERATOR", "POST", "report-gone", body)
            self.assertEqual(status, 400, (body, answer))

    def test_report_gone_never_creates_a_store(self) -> None:
        status, answer = self.gone(["x"])
        self.assertEqual(status, 503, answer)
        self.assertFalse(os.path.exists(self.db))

    # ---- the one sweeper ----------------------------------------------------------

    def sweeper(self, **overrides: Any) -> RG.Sweeper:
        settings: dict[str, Any] = {"interval_minutes": 15, "stale_after_hours": 36}
        settings.update(overrides)
        return RG.Sweeper(self.service, **settings)

    def test_the_schedule_says_how_often_a_pass_is_due_and_when_the_next_one_is(self) -> None:
        # AFC-833:  for the status document, so a reader judges the last pass against the real
        # interval instead of guessing one.
        sweeper = self.sweeper(interval_minutes=5, stale_after_hours=36)
        self.assertEqual(
            sweeper.schedule(),
            {"interval_minutes": 5, "stale_after_minutes": 36 * 60, "next_at": None},
        )
        self.assertTrue(sweeper.claim(1000.0))
        self.assertEqual(sweeper.schedule()["next_at"], 1000.0 + 5 * 60)
        # An interval under a minute is a minute:  the schedule says what the sweeper does.
        self.assertEqual(self.sweeper(interval_minutes=0).schedule()["interval_minutes"], 1)

    def test_the_sweeper_ends_stale_replaced_letters_on_every_platform(self) -> None:
        self.create_store()
        self.register("CLAUDE", "old-1")
        self.age("old-1", 40)
        self.register("CLAUDE", "new-1")
        self.register("CODEX", "quiet-1")
        self.age("quiet-1", 40)  # stale, but nobody replaced it:  it keeps its letter
        OR.register_session(
            self.db,
            platform="cursor",
            verified_host="mac",
            profile_scope="default",
            native_session_id="cursor-old",
            seat="CURSOR",
            source="test",
            issuer=OR.ISSUER_OPERATOR,
        )
        self.age("cursor-old", 40)
        OR.register_session(
            self.db,
            platform="cursor",
            verified_host="mac",
            profile_scope="default",
            native_session_id="cursor-new",
            seat="CURSOR",
            source="test",
            issuer=OR.ISSUER_OPERATOR,
        )
        sweeper = self.sweeper()
        result = sweeper.maybe_run(self.clock.now)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["ended"], 2)
        self.assertEqual(set(result["platforms"]), {"testbed", "cursor"})
        self.assertEqual(self.open_sids(), {"new-1", "quiet-1", "cursor-new"})
        self.assertEqual(sweeper.last, result)
        # Not due again until the interval has passed.
        self.assertIsNone(sweeper.maybe_run(self.clock.now + 60))
        self.assertIsNotNone(sweeper.maybe_run(self.clock.now + 15 * 60))

    def test_the_sweeper_keeps_letters_inside_the_window(self) -> None:
        self.create_store()
        self.register("CLAUDE", "old-1")
        self.age("old-1", 30)
        self.register("CLAUDE", "new-1")
        result = self.sweeper().run(self.clock.now)
        self.assertEqual(result["ended"], 0)
        self.assertEqual(self.open_sids(), {"old-1", "new-1"})

    def test_the_sweeper_never_creates_a_store(self) -> None:
        result = self.sweeper().run(self.clock.now)
        self.assertFalse(result["ok"])
        self.assertFalse(os.path.exists(self.db))

    def register_at(self, seat: str, sid: str, host: str, platform: str = "testbed") -> None:
        OR.register_session(
            self.db,
            platform=platform,
            verified_host=host,
            profile_scope="default",
            native_session_id=sid,
            seat=seat,
            source="test",
            issuer=OR.ISSUER_OPERATOR,
        )

    def test_aws_reports_and_power_off_are_isolated_from_other_hosts(self) -> None:
        self.create_store()
        self.register_at("CODEX", "aws-1", "aws", platform="codex")
        self.age("aws-1", 240)
        self.register_at("CODEX", "server-1", "server", platform="codex")
        self.assertEqual(self.sweeper().run(self.clock.now)["ended"], 0)
        self.assertEqual(self.open_sids(), {"aws-1", "server-1"})
        status, answer = self.call("OPERATOR", "POST", "report-live", {
            "platform": "codex", "verified_host": "aws", "live": {"aws-1": datetime.now(UTC).isoformat()},
        })
        self.assertEqual(status, 200, answer)
        status, answer = self.gone(["server-1"], platform="codex", verified_host="aws")
        self.assertEqual((status, answer["count"]), (200, 0), answer)
        self.assertEqual(self.open_sids(), {"aws-1", "server-1"})

    def test_a_new_chat_on_one_host_never_ends_another_hosts_chats(self) -> None:
        # The review's case:  eight quiet Mac chats, then one new chat of the seat on the
        # server.  The replaced test is scoped to the host, so none of the Mac chats end.
        self.create_store()
        mac = ["mac-%d" % n for n in range(8)]
        for sid in mac:
            self.register_at("CLAUDE", sid, "mac")
        stamp = (datetime.now(UTC) - timedelta(hours=40)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        conn = sqlite3.connect(self.db)
        try:
            with conn:
                # One quiet moment for all eight, so none of them replaced another.
                conn.execute(
                    "UPDATE sessions SET last_seen_at = ?, registered_at = ?", (stamp, stamp)
                )
        finally:
            conn.close()
        self.register_at("CLAUDE", "server-new", "server")
        result = self.sweeper().run(self.clock.now)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["ended"], 0, result)
        self.assertEqual(self.open_sids(), set(mac) | {"server-new"})

    def test_the_sweeper_ends_a_bounded_part_of_a_backlog_and_keeps_the_rest(self) -> None:
        # After an outage or a weekend every chat of a host looks stale at once.  A pass ends at
        # most a share of a (platform, host)'s open rows:  the quietest first, and the rest wait
        # for a later pass.  A pass that ended none of them could never drain a backlog at all.
        self.create_store()
        old = ["old-%d" % n for n in range(8)]
        for sid in old:
            self.register_at("CLAUDE", sid, "mac")
            self.age(sid, 40)
        self.register_at("CLAUDE", "new-1", "mac")
        sweeper = self.sweeper()
        result = sweeper.run(self.clock.now)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"], "sweep_share_exceeded")
        self.assertEqual(result["ended"], 4)
        self.assertEqual(
            result["refused"],
            [{"platform": "testbed", "host": "mac", "would_end": 8, "open": 9, "ended": 4, "deferred": 4}],
        )
        # The quietest rows go first, so the four that waited are the four most recent.
        self.assertEqual(self.open_sids(), {"old-4", "old-5", "old-6", "old-7", "new-1"})
        # The backlog drains over the passes that follow, and the last of them is clean.
        self.assertEqual(sweeper.run(self.clock.now)["ended"], 2)
        self.assertEqual(sweeper.run(self.clock.now)["ended"], 1)
        result = sweeper.run(self.clock.now)
        self.assertEqual((result["ok"], result["ended"], result["refused"]), (True, 1, []))
        self.assertEqual(self.open_sids(), {"new-1"})

    def test_a_share_set_to_allow_a_group_ends_it_whole(self) -> None:
        self.create_store()
        old = ["old-%d" % n for n in range(8)]
        for sid in old:
            self.register_at("CLAUDE", sid, "mac")
            self.age(sid, 40)
        self.register_at("CLAUDE", "new-1", "mac")
        result = self.sweeper(max_share=1.0).run(self.clock.now)
        self.assertEqual((result["ok"], result["ended"], result["refused"]), (True, 8, []), result)
        self.assertEqual(self.open_sids(), {"new-1"})

    def test_the_sweeper_records_a_sqlite_error_and_never_raises(self) -> None:
        os.makedirs(os.path.dirname(self.db), exist_ok=True)
        Path(self.db).write_bytes(b"this is not a registry" * 64)
        sweeper = self.sweeper()
        result = sweeper.run(self.clock.now)
        self.assertFalse(result["ok"], result)
        self.assertIn("Error", result["error"])
        self.assertEqual(sweeper.last, result)

    def test_the_sweep_op_runs_the_one_sweep_with_its_window(self) -> None:
        # A caller's stale_after_minutes is ignored:  one window (36 hours) for every caller.
        self.create_store()
        self.register("CLAUDE", "old-1")
        self.age("old-1", 3)
        self.register("CLAUDE", "new-1")
        self.register("CODEX", "other-1")
        status, answer = self.call(
            "CLAUDE",
            "POST",
            "sweep",
            {"platform": "testbed", "seat": "CLAUDE", "stale_after_minutes": 60},
        )
        self.assertEqual((status, answer["count"]), (200, 0), answer)
        self.age("old-1", 40)
        status, answer = self.call(
            "CLAUDE", "POST", "sweep", {"platform": "testbed", "seat": "CLAUDE"}
        )
        self.assertEqual((status, answer["count"]), (200, 1), answer)
        self.assertEqual(self.open_sids(), {"new-1", "other-1"})

    def test_the_sweep_op_matches_the_seat_in_any_case(self) -> None:
        # kody 4544698048:  the authority check folds the seat, so the filter does too.
        self.create_store()
        self.register("CLAUDE", "old-1")
        self.age("old-1", 40)
        self.register("CLAUDE", "new-1")
        status, answer = self.call(
            "CLAUDE", "POST", "sweep", {"platform": "testbed", "seat": " claude "}
        )
        self.assertEqual((status, answer["count"]), (200, 1), answer)
        self.assertEqual(self.open_sids(), {"new-1"})

    def test_a_refused_sweep_op_still_names_what_it_ended(self) -> None:
        # kody 4544698314:  one host's group was above the share, another's was not;  the 409 says
        # which rows the pass did end.
        self.create_store()
        old = ["old-%d" % n for n in range(3)]
        for sid in old:
            self.register_at("CLAUDE", sid, "mac")
            self.age(sid, 40)
        self.register_at("CLAUDE", "new-mac", "mac")
        self.register_at("CLAUDE", "srv-old", "server")
        self.age("srv-old", 40)
        self.register_at("CLAUDE", "srv-new", "server")
        status, answer = self.call(
            "CLAUDE", "POST", "sweep", {"platform": "testbed", "seat": "CLAUDE"}
        )
        self.assertEqual(status, 409, answer)
        self.assertEqual(answer["code"], "sweep_share_exceeded")
        # The Mac's group was above the share:  two of its three stale rows end and one waits.
        # The server's group was not above it, so its stale row ends.
        self.assertEqual(answer["count"], 3, answer)
        self.assertEqual(
            sorted(row["native_session_id"] for row in answer["ended"]), ["old-0", "old-1", "srv-old"]
        )
        self.assertEqual(self.open_sids(), {"old-2", "new-mac", "srv-new"})

    def test_the_sweep_op_answers_503_when_the_sweep_is_off(self) -> None:
        self.create_store()
        self.service.sweeper = None
        status, answer = self.call(
            "CLAUDE", "POST", "sweep", {"platform": "testbed", "seat": "CLAUDE"}
        )
        self.assertEqual((status, answer.get("code")), (503, "sweep_off"), answer)

    def test_report_gone_share_holds_across_split_reports(self) -> None:
        # The review's bypass:  six one-id reports used to close all six rows.  The share is
        # measured over a window, so the fourth report is refused and three rows stay open.
        self.create_store()
        sids = ["sess-%d" % n for n in range(6)]
        for sid in sids:
            self.register("CLAUDE", sid)
        answers = [self.gone([sid]) for sid in sids]
        self.assertEqual([status for status, _ in answers], [200, 200, 200, 409, 409, 409])
        self.assertEqual(answers[3][1]["allowed_now"], 0, answers[3])
        self.assertEqual(answers[3][1]["recent"], 3, answers[3])
        self.assertEqual(self.open_sids(), set(sids[3:]))
        # Once the window has passed, the host may report again.
        stamp = (datetime.now(UTC) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        conn = sqlite3.connect(self.db)
        try:
            with conn:
                conn.execute("UPDATE events SET recorded_at = ? WHERE event = 'close'", (stamp,))
        finally:
            conn.close()
        status, answer = self.gone([sids[3]])
        self.assertEqual((status, answer["count"]), (200, 1), answer)

    def test_report_gone_folds_the_host(self) -> None:
        self.create_store()
        for sid in ("gone-1", "keep-1", "keep-2"):
            self.register("CLAUDE", sid)
        status, answer = self.call(
            "OPERATOR",
            "POST",
            "report-gone",
            {"platform": "testbed", "verified_host": " MAC ", "native_session_ids": ["gone-1"]},
        )
        self.assertEqual((status, answer["count"]), (200, 1), answer)


class OneWriterGuardTest(unittest.TestCase):
    """AFC-721 guard:  the files this change made single-writer stay that way.  The daemon writes
    the registry only through listener_registry:  an AST walk finds no call to a registry write
    function under any spelling (`OR.x(`, an imported `x(`, an alias), no import of one, and no
    SessionRegistry built without read_only=True, so a handle in it can never write.  (The
    Operator's registration CLI, operator_registration.py, was the other file;  it went with the
    registration question, owner ruling Nov 10, 2026.)  The fleet-wide guard (every client
    module) is test_one_assigner, added when the clients become API-only."""

    WRITE_FUNCTIONS = frozenset(
        {
            "register_session",
            "relabel_session",
            "update_session",
            "close_session",
            "touch_session",
            "sweep_stale",
            "mark_exported",
            "record_export_attempt",
            "record_export_attempts",
        }
    )

    def tree(self, name: str) -> ast.AST:
        path = Path(RG.__file__).resolve().parent / name
        return ast.parse(path.read_text(encoding="utf-8"), filename=name)

    def offences(self, tree: ast.AST) -> list[str]:
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("operator_registry"):
                for alias in node.names:
                    if alias.name in self.WRITE_FUNCTIONS or alias.name == "*":
                        found.append("imports %s (line %d)" % (alias.name, node.lineno))
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in self.WRITE_FUNCTIONS:
                found.append("calls %s (line %d)" % (name, node.lineno))
            if name == "SessionRegistry":
                read_only = [kw for kw in node.keywords if kw.arg == "read_only"]
                if not (
                    read_only
                    and isinstance(read_only[0].value, ast.Constant)
                    and read_only[0].value.value is True
                ):
                    found.append("a write-mode SessionRegistry (line %d)" % node.lineno)
        return found

    def test_the_daemon_writes_the_registry_only_through_listener_registry(self) -> None:
        self.assertEqual(self.offences(self.tree("daemon.py")), [])

    def test_the_guard_catches_every_spelling(self) -> None:
        snippet = ast.parse(
            "from .operator_registry import register_session as reg\n"
            "reg(db)\n"
            "register_session(db)\n"
            "OR.sweep_stale(db)\n"
            "x = OR.SessionRegistry(\n    db,\n)\n"
            "y = OR.SessionRegistry(db, read_only=False)\n"
            "z = OR.SessionRegistry(db, read_only=True)\n"
        )
        found = self.offences(snippet)
        self.assertEqual(len(found), 5, found)


SID_CLOUD = "cse_01CloudSession0000000001"
#: The same cloud session in the form the registry keeps it:  the transcript link's spelling.
SID_KEPT = "session_01CloudSession0000000001"


class RequestOpTest(unittest.TestCase):
    """The `request` op (AFC-1084):  a seat asks the Operator for a letter for its own cloud session.

    The route a Claude Code cloud session takes:  it runs no hook on a fleet host and reaches only the
    hosted fleet tools, which sign this call with the seat's own key.  The Operator still issues."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "operator", "registry.sqlite3")
        self.clock = FakeClock()
        self.service = RG.RegistryService(self.db, KEYS, clock=self.clock)

    def create_store(self) -> None:
        OR.SessionRegistry(self.db).close_db()

    def call(
        self, principal: str, op: str, payload: dict[str, Any], *, key: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        path = RG.PREFIX + op
        body = json.dumps(payload).encode("utf-8")
        headers = RG.headers(
            key if key is not None else KEYS.get(principal, "x" * 32),
            "POST",
            path,
            "",
            principal,
            body,
            self.clock.now,
        )
        return self.service.handle("POST", path, headers, body)

    def ask(
        self, principal: str = "CLAUDE", sid: str = SID_CLOUD, *, key: str | None = None, **extra: Any
    ) -> tuple[int, dict[str, Any]]:
        return self.call(
            principal,
            "request",
            {"platform": "claude", "location": "cloud", "scope": "default", "session_id": sid, **extra},
            key=key,
        )

    def rows(self, sql: str, *params: Any) -> list[sqlite3.Row]:
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def test_it_is_a_post_only_write_op(self) -> None:
        self.assertIn("request", RG.WRITE_OPS)
        self.assertNotIn("request", RG.READ_OPS)
        headers = RG.headers(CLAUDE_KEY, "GET", RG.PREFIX + "request", "", "CLAUDE", b"", self.clock.now)
        self.assertEqual(self.service.handle("GET", RG.PREFIX + "request", headers, b"")[0], 405)

    def test_a_seat_asks_and_the_operator_issues(self) -> None:
        self.create_store()
        status, answer = self.ask(title="  Fix   the  login  ")
        self.assertEqual((status, answer["label"], answer["generation"]), (200, "AA", 1), answer)
        self.assertEqual((answer["outcome"], answer["created"]), ("registered", True))
        self.assertEqual(answer["title_display"], "AA: Fix the login")
        # The fleet's form, composed where the letter was issued:  the whole identity, then its words.
        self.assertEqual((answer["identity"], answer["title"]), ("AA.1.C", "AA.1.C: Fix the login"))
        [row] = self.rows("SELECT * FROM sessions")
        # The id arrives as cse_... and is kept in the one form the registry files a cloud session under.
        self.assertEqual(
            (row["seat"], row["platform"], row["verified_host"], row["native_session_id"]),
            ("CLAUDE", "claude", "cloud", SID_KEPT),
        )
        # No router delivers into a vendor's cloud, whatever the platform's own adapter supports.
        self.assertEqual(row["wake_capability"], OR.WAKE_NONE)
        self.assertEqual(row["source"], RG.REQUEST_SOURCE)
        [event] = self.rows("SELECT * FROM events WHERE event = 'register'")
        self.assertEqual((event["actor"], event["outcome"], event["source"]), ("CLAUDE", "registered", RG.REQUEST_SOURCE))
        [held] = self.rows("SELECT letter, generation FROM alias_assignments WHERE retired_at IS NULL")
        self.assertEqual((held["letter"], held["generation"]), ("AA", 1))

    def test_the_operator_does_not_ask(self) -> None:
        self.create_store()
        status, answer = self.ask("OPERATOR")
        self.assertEqual((status, answer["error"]), (403, "issuer_refused"))
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])

    def test_only_a_cloud_session_may_be_asked_for(self) -> None:
        self.create_store()
        for host in ("mac", "server", "aws", "", "Cloud "):
            status, answer = self.call(
                "CLAUDE",
                "request",
                {"platform": "claude", "location": host, "scope": "default", "session_id": SID_CLOUD},
            )
            self.assertEqual(status, 400, (host, answer))
            self.assertEqual(answer["error"], "request_cloud_only")
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])

    def test_the_signed_seat_wins_and_nothing_reaches_the_picker(self) -> None:
        self.create_store()
        # The pair is the least-used free one for the signed seat, whatever the body claims.
        status, answer = self.ask(
            seat="ZC", letter_pick="after-parent", parent_letter="ZZ", parent_session_id="some-parent", force=True
        )
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["label"], answer["placed_after"]), ("AA", ""), answer)
        [row] = self.rows("SELECT seat FROM sessions")
        self.assertEqual(row["seat"], "CLAUDE")

    def test_another_seats_platform_is_refused_with_nothing_written(self) -> None:
        self.create_store()
        status, answer = self.ask("CODEX")
        self.assertEqual(status, 400, answer)
        self.assertEqual((answer["code"], answer["seat"], answer["expected"]), ("seat_platform_mismatch", "CODEX", ["CLAUDE"]))
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])

    def test_asking_again_resumes_the_same_letter(self) -> None:
        self.create_store()
        first = self.ask()[1]
        [before] = self.rows("SELECT last_seen_at FROM sessions")
        status, again = self.ask()
        self.assertEqual(status, 200, again)
        self.assertEqual((again["outcome"], again["created"]), ("resumed", False))
        self.assertEqual((again["label"], again["generation"]), (first["label"], first["generation"]))
        self.assertEqual(len(self.rows("SELECT * FROM sessions")), 1)
        # The registry stamps last_seen_at with its own clock, so only its order is this test's to check.
        [seen] = self.rows("SELECT last_seen_at FROM sessions")
        self.assertGreater(seen["last_seen_at"], before["last_seen_at"])

    def test_the_two_spellings_of_one_cloud_id_are_one_row(self) -> None:
        self.create_store()
        first = self.ask()[1]
        # The transcript link's spelling of the same session:  no second letter, the same row resumes.
        status, again = self.ask(sid=SID_KEPT, title="Second words")
        self.assertEqual(status, 200, again)
        self.assertEqual((again["outcome"], again["label"], again["generation"]), ("resumed", first["label"], first["generation"]))
        self.assertEqual((again["identity"], again["title"]), ("AA.1.C", "AA.1.C: Second words"))
        [row] = self.rows("SELECT native_session_id FROM sessions")
        self.assertEqual(row["native_session_id"], SID_KEPT)
        # A platform a request may not name is refused before anything is filed (REQUEST_PLATFORMS).
        status, other = self.ask("MM", platform="minimax", sid="cse_01MiniMax000000000001")
        self.assertEqual((status, other["error"]), (400, "request_platform_not_allowed"), other)
        self.assertEqual(self.rows("SELECT * FROM sessions WHERE platform = 'minimax'"), [])

    def test_a_session_with_no_words_yet_is_named_by_its_identity(self) -> None:
        self.create_store()
        status, answer = self.ask()
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["identity"], answer["title"]), ("AA.1.C", "AA.1.C: New Chat"))

    def test_a_title_that_is_not_a_string_is_refused_with_nothing_written(self) -> None:
        self.create_store()
        for bad in (["Fix", "the thing"], {"words": "Fix the thing"}, 7, 0, True):
            status, answer = self.ask(title=bad)
            self.assertEqual((status, answer["error"]), (400, "invalid_title"), bad)
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])
        # No words, in either form a client leaves them out, still asks for the session.
        for payload in ({}, {"title": None}):
            status, answer = self.ask(**payload)
            self.assertEqual((status, answer["title"]), (200, "AA.1.C: New Chat"), payload)

    def test_a_platform_the_table_does_not_name_is_refused(self) -> None:
        self.create_store()
        # A host's register may open a platform namespace;  a seat's own ask may not.
        status, answer = self.ask(platform="no-such-platform")
        self.assertEqual((status, answer["error"]), (400, "platform_unknown"))
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])

    def test_an_unreadable_seat_table_refuses_the_request(self) -> None:
        self.create_store()
        with mock.patch.object(RG.I, "load_seat_registry", side_effect=RG.I.SeatRegistryError("fleet-apps.json cannot be read")):
            status, answer = self.ask()
        self.assertEqual(status, 503, answer)
        self.assertEqual(answer["error"], "unavailable")
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])

    def test_a_closed_session_comes_back_with_its_own_pair_and_generation(self) -> None:
        self.create_store()
        first = self.ask()[1]
        # Another op on the row names it in the form the registry keeps.
        self.assertEqual(
            self.call("OPERATOR", "close", {"platform": "claude", "location": "cloud", "scope": "default", "session_id": SID_KEPT})[0],
            200,
        )
        # Another cloud chat has taken every pair since:  the closed one still keeps its own identity (AFC-1018).
        for index in range(26):
            self.ask(sid="cse_later%02d" % index)
        status, back = self.ask(title="Back again")
        self.assertEqual(status, 200, back)
        self.assertEqual((back["outcome"], back["label"], back["generation"]), ("reopened", first["label"], first["generation"]))
        self.assertEqual((back["title_display"], back["title"]), ("%s: Back again" % first["label"], "%s.1.C: Back again" % first["label"]))
        [row] = self.rows("SELECT state, closed_at, title FROM sessions WHERE native_session_id = ?", SID_KEPT)
        self.assertEqual((row["state"], row["closed_at"]), ("active", None))
        events = [row["event"] for row in self.rows("SELECT event FROM events WHERE session_record_id = ? ORDER BY recorded_at", first["record_id"])]
        self.assertIn("reopen", events)

    def test_a_title_lands_on_a_session_that_already_had_one(self) -> None:
        self.create_store()
        self.ask()
        status, answer = self.ask(title="Second words")
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["outcome"], answer["title_display"]), ("resumed", "AA: Second words"))
        self.ask(title="  " + "long " * 60)
        [row] = self.rows("SELECT title FROM sessions")
        self.assertLessEqual(len(row["title"]), RG.REQUEST_TITLE_LIMIT)
        self.assertGreater(len(row["title"]), RG.REQUEST_TITLE_LIMIT - 10)
        self.assertEqual(row["title"], row["title"].strip())
        # No title in the request leaves the stored one alone.
        status, answer = self.ask()
        self.assertEqual(answer["title_display"], "AA: " + row["title"])

    def test_a_session_lettered_on_the_mac_keeps_that_letter(self) -> None:
        self.create_store()
        status, first = self.call(
            "OPERATOR",
            "register",
            {"platform": "claude", "location": "mac", "scope": "default", "session_id": SID_CLOUD, "seat": "CLAUDE", "source": "registry-api test"},
        )
        self.assertEqual(status, 200, first)
        status, answer = self.ask()
        self.assertEqual((status, answer["error"]), (409, "request_lettered_elsewhere"))
        # Under either spelling of the same session's id.
        self.assertEqual(self.ask(sid=SID_KEPT)[1]["error"], "request_lettered_elsewhere")
        self.assertEqual([row["verified_host"] for row in self.rows("SELECT verified_host FROM sessions")], ["mac"])

    def test_no_store_is_503_and_no_file_is_made(self) -> None:
        status, answer = self.ask()
        self.assertEqual(status, 503, answer)
        self.assertFalse(Path(self.db).exists())

    def test_the_call_must_be_signed_by_that_seat(self) -> None:
        self.create_store()
        self.assertEqual(self.ask(key=CODEX_KEY)[0], 401)
        status, answer = self.ask("SOMETHING-NEW")
        # A principal with no key is its own code, never the route 404 a client reads as
        # "this host does not serve this call".
        self.assertEqual((status, answer["error"]), (404, "principal_unknown"), answer)
        # A platform a request may not name is refused with its own code, whatever seat owns it.
        status, answer = self.ask("MM", platform="minimax")
        self.assertEqual((status, answer["error"]), (400, "request_platform_not_allowed"), answer)


if __name__ == "__main__":
    unittest.main()
