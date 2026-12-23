"""AFC-971 (D1):  a wake the router holds for review is recorded as held, listed with its age, and
is never written `unknown` while the router still holds it;  a later terminal receipt replaces a
deadline `unknown`.

Before this, the listener read the router's held receipt as plain `accepted`, wrote `unknown` at
its 26-hour deadline and never read the wake again, so a wake the router delivered later still
showed `unknown`.

The second half covers the review of PR 3239:  a late row that fails to land is read again, a
backlog of late and held reads never delays a fresh wake's read, a late settle only appends its
row, a wake already written `unknown` that the router holds is counted as held, and a hold row is
one that code from before AFC-971 skips."""

from __future__ import annotations

import json
import os
from typing import Any
from unittest import mock

from simple_tools import config as C
from simple_tools import daemon as D
from simple_tools import listener_records as LR
from simple_tools import wakes as W
from simple_tools.tests.test_wake_receipts import DEADLINE, ReceiptHarness, router_seat

HELD_CODE = "held-for-review"


def note_rows(rows: list[dict[str, Any]], wake_id: str) -> list[dict[str, Any]]:
    """The `router_held` rows of one wake, which name it in W.NOTE_WAKE_KEY."""
    return [
        r for r in rows if r.get("state") == W.ROUTER_HELD and r.get(W.NOTE_WAKE_KEY) == wake_id
    ]


def held_body(wake_id: str, seat: str = "CLAUDE", **over: Any) -> dict[str, Any]:
    """What the router answers for a wake it holds for review (wake_router.Router._accepted)."""
    body = {
        "wake_id": wake_id,
        "seat": seat,
        "receipt_id": "0123456789abcdef",
        "status": "accepted",
        "waiting_for_platform": True,
        "waiting_code": HELD_CODE,
        "next_check_at": 0,
    }
    body.update(over)
    return body


class ReadWordTests(ReceiptHarness):
    def test_a_held_receipt_reads_as_its_own_word(self) -> None:
        self.assertEqual(W.receipt_read_word(200, held_body("w1"), None), "held_for_review")
        self.assertEqual(
            W.receipt_read_word(200, {"status": "accepted"}, None), "accepted",
            "a plain pending receipt is still `accepted`",
        )
        self.assertEqual(
            W.receipt_read_word(200, held_body("w1", waiting_code="platform-busy"), None),
            "accepted",
            "only the held-for-review code is a hold",
        )
        self.assertTrue(W.RECEIPT_LAST_RE.fullmatch("held_for_review"))

    def test_a_registry_outage_reads_as_its_own_word(self) -> None:
        from simple_tools import wake_router as WR

        self.assertEqual(W.RECEIPT_OUTAGE_CODE, WR.REGISTRY_UNAVAILABLE)
        body = held_body("w1", waiting_code="registry-unavailable")
        self.assertEqual(W.receipt_read_word(200, body, None), "registry_unavailable")
        self.assertTrue(W.RECEIPT_LAST_RE.fullmatch("registry_unavailable"))


class RouterHeldTests(ReceiptHarness):
    def held_rows(self, wake_id: str) -> list[dict[str, Any]]:
        return note_rows(self.ledger(), wake_id)

    def test_a_held_wake_is_recorded_once_and_listed_with_its_age(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 31)
        rows = self.held_rows(wake_id)
        self.assertEqual(len(rows), 1, "the hold was not recorded as its own row")
        self.assertIs(rows[0]["router_held"], True)
        self.assertEqual(rows[0]["waiting_code"], HELD_CODE)
        self.assertEqual(self.outcomes(), [], "a hold is not an outcome")
        # Read again, still held:  no second row.
        self.pass_at(daemon, 120)
        self.assertEqual(len(self.receipt_gets()), 2)
        self.assertEqual(len(self.held_rows(wake_id)), 1, "an unchanged hold was written twice")
        # The merged view keeps `done`, so every reader of a wake awaiting its receipt still sees it.
        view = W.Ledger(self.seat_paths().wakes).wakes()[wake_id]
        self.assertEqual(view["state"], "done")
        self.assertIs(view["router_held"], True)
        self.assertIn(wake_id, W.awaiting_receipts(W.Ledger(self.seat_paths().wakes).wakes()))
        now = self.clock.time()
        age = now - rows[0]["ts"]
        status = LR.status_view(self.root, "CLAUDE", now=now)
        self.assertEqual(status["router_held"], {"count": 1, "oldest_seconds": int(age)})
        self.assertEqual(
            status["wake_outcomes_24h"]["awaiting"], 1, "a held wake left the awaiting count"
        )
        held = LR.held_back_view(self.root, "CLAUDE", now=now)
        self.assertEqual(
            held["router_held"], [{"wake_id": wake_id, "held_seconds": int(age)}]
        )
        (item,) = [i for i in LR.wakes_view(self.root, "CLAUDE", now=now)["items"] if i["wake_id"] == wake_id]
        self.assertIs(item.get("router_held"), True)
        self.assertEqual(item.get("router_held_seconds"), int(age))

    def test_a_released_hold_is_recorded_and_leaves_the_lists(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 31)
        self.pending_answer(wake_id)
        self.pass_at(daemon, 120)
        rows = self.held_rows(wake_id)
        self.assertEqual([r["router_held"] for r in rows], [True, False])
        now = self.clock.time()
        self.assertEqual(LR.status_view(self.root, "CLAUDE", now=now)["router_held"], {"count": 0, "oldest_seconds": None})
        self.assertEqual(LR.held_back_view(self.root, "CLAUDE", now=now)["router_held"], [])

    def test_a_held_wake_is_not_unknown_at_the_deadline_and_settles_when_delivered(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 31)
        self.pass_at(daemon, DEADLINE)
        self.assertEqual(self.outcomes(), [], "a wake the router still holds was written unknown")
        reads = len(self.receipt_gets())
        # Still held:  read again a slot later, still no outcome.
        self.pass_at(daemon, W.RECEIPT_EVERY + 1)
        self.assertEqual(len(self.receipt_gets()), reads + 1)
        self.assertEqual(self.outcomes(), [])
        # The router releases and delivers it.
        self.answer(wake_id, self.receipt(wake_id))
        self.pass_at(daemon, W.RECEIPT_EVERY + 1)
        row = self.outcome()
        self.assertEqual((row["wake_id"], row["state"]), (wake_id, "delivered"))
        now = self.clock.time()
        self.assertEqual(LR.status_view(self.root, "CLAUDE", now=now)["router_held"]["count"], 0)

    def test_a_failed_read_neither_ends_the_hold_nor_resets_its_age(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 31)
        began = self.held_rows(wake_id)[0]["ts"]
        # The router blips:  a 503 at the read that lands on the deadline.
        self.pass_at(daemon, 120)
        self.answer(wake_id, {"error": "busy"}, status=503)
        self.pass_at(daemon, DEADLINE)
        self.assertEqual(self.outcomes(), [], "a failed read at the deadline wrote a held wake unknown")
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, W.RECEIPT_EVERY + 1)
        rows = self.held_rows(wake_id)
        self.assertEqual([r["router_held"] for r in rows], [True], "a failed read ended the hold")
        now = self.clock.time()
        (entry,) = LR.held_back_view(self.root, "CLAUDE", now=now)["router_held"]
        self.assertEqual(entry["held_seconds"], int(now - began), "the hold's age was reset")

    def test_a_registry_outage_keeps_a_held_wake_held_past_the_deadline_too(self) -> None:
        # AFC-1077:  after a router restart a held wake answers `registry-unavailable` for a few
        # minutes, and a read that landed then recorded the wake as released.
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        held, outage = held_body(wake_id), held_body(wake_id, waiting_code="registry-unavailable")
        self.answer(wake_id, held)
        self.pass_at(daemon, 31)
        began = self.held_rows(wake_id)[0]["ts"]
        self.answer(wake_id, outage)
        self.pass_at(daemon, 120)
        self.assertEqual(LR.status_view(self.root, "CLAUDE", now=self.clock.time())["router_held"]["count"], 1)
        # The same at the deadline, and at the next slot after it.
        self.pass_at(daemon, DEADLINE)
        self.assertEqual(self.outcomes(), [], "an outage at the deadline wrote a held wake unknown")
        self.pass_at(daemon, W.RECEIPT_EVERY + 1)
        self.answer(wake_id, held)
        reads = len(self.receipt_gets())
        self.pass_at(daemon, W.RECEIPT_EVERY + 1)
        self.assertEqual(len(self.receipt_gets()), reads + 1, "the held wake lost its 30-minute reads")
        self.assertEqual([r["router_held"] for r in self.held_rows(wake_id)], [True])
        now = self.clock.time()
        (entry,) = LR.held_back_view(self.root, "CLAUDE", now=now)["router_held"]
        self.assertEqual(entry["held_seconds"], int(now - began), "the hold's age was reset")
        self.assertEqual(self.outcomes(), [])

    def test_a_registry_outage_on_a_wake_that_was_not_held_starts_no_hold(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id, waiting_code="registry-unavailable"))
        self.pass_at(daemon, 31)
        self.assertEqual(self.held_rows(wake_id), [])
        self.pass_at(daemon, DEADLINE)
        row = self.outcome()
        self.assertEqual((row["state"], row["receipt_last"]), ("unknown", "registry_unavailable"))

    def test_a_hold_past_the_backfill_window_ends_unknown(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 31)
        self.pass_at(daemon, W.RECEIPT_BACKFILL + 10)
        row = self.outcome()
        self.assertEqual((row["state"], row.get("receipt_last")), ("unknown", "held_for_review"))

    def test_a_held_wake_survives_a_restart(self) -> None:
        env = {"CLAUDE_ROUTINE_URL": self.url()}
        first = self.start(router_seat("CLAUDE", "Claude"), **env)
        wake_id = self.wake(first)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(first, 31)
        first.shutdown()
        second = self.daemon(env=self.env(**{C.ROUTER_BEARER_ENV: self.router_key}, **env))
        self.pass_at(second, 200)
        self.assertEqual(len(self.held_rows(wake_id)), 1, "a restart wrote the same hold again")
        self.pass_at(second, DEADLINE)
        self.assertEqual(self.outcomes(), [], "a restarted listener wrote a held wake unknown")


class LateReceiptTests(ReceiptHarness):
    def test_a_late_terminal_receipt_replaces_a_deadline_unknown(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.pending_answer(wake_id)
        self.pass_at(daemon, DEADLINE + 10)
        (unknown,) = self.outcomes()
        self.assertEqual((unknown["state"], unknown.get("receipt_last")), ("unknown", "accepted"))
        # The router delivers it after all.
        self.answer(wake_id, self.receipt(wake_id))
        self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        states = [r["state"] for r in self.outcomes()]
        self.assertEqual(states, ["unknown", "delivered"], "the late receipt was not recorded")
        view = W.Ledger(self.seat_paths().wakes).wakes()[wake_id]
        self.assertEqual(view["state"], "delivered")
        self.assertEqual(W.outcome_fields(view).get("receipt_status"), "delivered")
        self.assertNotIn("receipt_last", W.outcome_fields(view))
        # Settled:  never read again.
        reads = len(self.receipt_gets())
        self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        self.assertEqual(len(self.receipt_gets()), reads)

    def test_a_late_read_survives_a_restart(self) -> None:
        env = {"CLAUDE_ROUTINE_URL": self.url()}
        first = self.start(router_seat("CLAUDE", "Claude"), **env)
        wake_id = self.wake(first)
        self.pending_answer(wake_id)
        self.pass_at(first, DEADLINE + 10)
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown"])
        first.shutdown()
        second = self.daemon(env=self.env(**{C.ROUTER_BEARER_ENV: self.router_key}, **env))
        self.answer(wake_id, self.receipt(wake_id, status="dead", delivered=False, code="not-live"))
        # A restart spreads its late reads over one cadence (_receipt_stagger).
        self.pass_at(second, W.RECEIPT_LATE_EVERY + 1)
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown", "undelivered"])

    def test_a_router_written_unknown_stays_final(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, self.receipt(wake_id, status="unknown", delivered=None))
        self.pass_at(daemon, 31)
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown"])
        reads = len(self.receipt_gets())
        self.answer(wake_id, self.receipt(wake_id))
        self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        self.assertEqual(len(self.receipt_gets()), reads, "the router's own unknown was read again")
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown"])

    def test_late_reads_end_at_the_backfill_window(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.pending_answer(wake_id)
        self.pass_at(daemon, DEADLINE + 10)
        self.pass_at(daemon, W.RECEIPT_BACKFILL)
        reads = len(self.receipt_gets())
        self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        self.assertEqual(len(self.receipt_gets()), reads, "a late read ran past the backfill window")
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown"])

    def test_a_late_receipt_whose_append_fails_is_read_again(self) -> None:
        # Review of PR 3239, item 1 (probe_late_append):  the deadline's `unknown` row must not
        # pass for the late terminal row that failed to land.
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.pending_answer(wake_id)
        self.pass_at(daemon, DEADLINE + 10)
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown"])
        runner = daemon.seats["CLAUDE"]
        self.answer(wake_id, self.receipt(wake_id))
        real = runner.ledger.append

        def failing(row: dict[str, Any]) -> None:
            if row.get("state") == "delivered":
                raise OSError(28, "No space left on device")
            real(row)

        with mock.patch.object(runner.ledger, "append", side_effect=failing):
            self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown"])
        self.assertIn(wake_id, runner.receipt_waits, "a late row that did not land ended the reads")
        reads = len(self.receipt_gets())
        self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        self.assertGreater(len(self.receipt_gets()), reads, "the wake was not read again")
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown", "delivered"])

    def test_a_late_settle_only_appends_its_row(self) -> None:
        # Review item 3:  a late `delivered` surfaces no held-back item and writes only its row.
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.pending_answer(wake_id)
        self.pass_at(daemon, DEADLINE + 10)
        rows = len(self.ledger())
        self.answer(wake_id, self.receipt(wake_id))
        with mock.patch.object(daemon, "_surface_from_receipt") as surface:
            self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        surface.assert_not_called()
        self.assertEqual(len(self.ledger()), rows + 1, "a late settle wrote more than its row")
        self.assertEqual(self.ledger()[-1]["state"], "delivered")
        self.assertIn("wake-outcome-late", self.log_text())

    def test_an_on_time_delivered_still_surfaces(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, self.receipt(wake_id))
        with mock.patch.object(daemon, "_surface_from_receipt") as surface:
            self.pass_at(daemon, 31)
        surface.assert_called_once()


class HeldBacklogTests(ReceiptHarness):
    """Review items 4, 7 and 8:  the holds of wakes the deadline already wrote `unknown`, holds whose
    reads end without an outcome, and the age of a hold the router switches."""

    def held_rows(self, wake_id: str) -> list[dict[str, Any]]:
        return note_rows(self.ledger(), wake_id)

    def test_a_deadline_unknown_the_router_holds_is_counted_as_held(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.pending_answer(wake_id)
        self.pass_at(daemon, DEADLINE + 10)
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown"])
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        rows = self.held_rows(wake_id)
        self.assertEqual([r["router_held"] for r in rows], [True], "the late hold was not recorded")
        now = self.clock.time()
        status = LR.status_view(self.root, "CLAUDE", now=now)
        self.assertEqual(status["router_held"]["count"], 1, "the held wake is not counted")
        (item,) = [i for i in LR.wakes_view(self.root, "CLAUDE", since_hours=None, now=now)["items"]
                   if i["wake_id"] == wake_id]
        self.assertIs(item.get("router_held"), True)
        # The held cadence:  read again RECEIPT_EVERY later, not RECEIPT_LATE_EVERY.
        reads = len(self.receipt_gets())
        self.pass_at(daemon, W.RECEIPT_EVERY + 1)
        self.assertEqual(len(self.receipt_gets()), reads + 1, "a held late wake kept the late cadence")
        # The router delivers it:  the outcome replaces `unknown` and the count drops.
        self.answer(wake_id, self.receipt(wake_id))
        self.pass_at(daemon, W.RECEIPT_EVERY + 1)
        self.assertEqual([r["state"] for r in self.outcomes()], ["unknown", "delivered"])
        now = self.clock.time()
        self.assertEqual(LR.status_view(self.root, "CLAUDE", now=now)["router_held"]["count"], 0)

    def test_a_switched_hold_keeps_its_first_time(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 31)
        began = self.held_rows(wake_id)[0]["ts"]
        self.answer(wake_id, held_body(wake_id, waiting_code="platform-busy"))
        self.pass_at(daemon, 120)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 600)
        self.assertEqual([r["router_held"] for r in self.held_rows(wake_id)], [True, False, True])
        now = self.clock.time()
        (entry,) = LR.held_back_view(self.root, "CLAUDE", now=now)["router_held"]
        self.assertEqual(entry["held_seconds"], int(now - began), "a switch reset the hold's age")

    def test_a_held_wake_whose_routine_is_missing_is_not_unknown_at_the_deadline(self) -> None:
        env = {"CLAUDE_ROUTINE_URL": self.url()}
        first = self.start(router_seat("CLAUDE", "Claude"), **env)
        wake_id = self.wake(first)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(first, 31)
        first.shutdown()
        # Restarted without the routine's URL:  no read can be made.
        second = self.daemon(env=self.env(**{C.ROUTER_BEARER_ENV: self.router_key}))
        self.pass_at(second, DEADLINE)
        self.pass_at(second, W.RECEIPT_EVERY + 1)
        self.assertEqual(self.outcomes(), [], "a held wake with no routine was written unknown")
        now = self.clock.time()
        self.assertEqual(LR.status_view(self.root, "CLAUDE", now=now)["router_held"]["count"], 1)

    def test_a_hold_whose_reads_end_is_released_and_leaves_the_count(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 31)
        self.pass_at(daemon, W.RECEIPT_BACKFILL + 10)
        self.pass_at(daemon, W.RECEIPT_LATE_EVERY + 1)
        self.assertNotIn(wake_id, daemon.seats["CLAUDE"].receipt_waits)
        self.assertEqual([r["router_held"] for r in self.held_rows(wake_id)], [True, False])
        now = self.clock.time()
        self.assertEqual(LR.status_view(self.root, "CLAUDE", now=now)["router_held"]["count"], 0)

    def test_a_hold_with_no_reads_leaves_the_count_at_the_backfill_window(self) -> None:
        # A seat a reload removed keeps its last hold row:  the count drops the wake once the
        # router keeps no receipt for it.
        now = 1_800_000_000.0
        view = {
            "state": "done",
            "receipt_awaited": True,
            "router_held": True,
            "router_held_since": now - 100,
            "times": {"done": now - 200},
        }
        self.assertEqual(len(W.router_held_wakes({"w1": view}, now)), 1)
        later = now + W.RECEIPT_BACKFILL
        self.assertEqual(W.router_held_wakes({"w1": view}, later), [])


class BacklogTests(ReceiptHarness):
    """Review item 2 (probe_backlog):  thousands of late and held reads never delay a fresh read."""

    LATE, HELD = 2000, 200

    def backlog(self, template: dict[str, Any]) -> list[str]:
        now = self.clock.time()
        ids, rows = [], []
        for i in range(self.LATE + self.HELD):
            wake_id = "w%d-%08x" % (1_700_000_000 + i, 0x10000000 + i)
            ids.append(wake_id)
            late = i < self.LATE
            done_at = now - (3 * W.DAY if late else 2 * W.DAY) + i
            rows.append(dict(template, ts=done_at, wake_id=wake_id))
            if late:
                rows.append(
                    {"ts": done_at + DEADLINE, "wake_id": wake_id, "seat": "CLAUDE",
                     "state": "unknown", "receipt_last": "accepted"}
                )
            else:
                rows.append(
                    {"ts": done_at + 60, W.NOTE_WAKE_KEY: wake_id, "seat": "CLAUDE",
                     "state": W.ROUTER_HELD, "router_held": True, "waiting_code": HELD_CODE}
                )
        with open(self.seat_paths().wakes, "a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        return ids

    def backlog_reads(self, ids: set[str], gets: list[str]) -> int:
        return sum(1 for path in gets if path.rsplit("/", 1)[-1] in ids)

    def test_a_backlog_never_delays_a_fresh_read(self) -> None:
        env = {"CLAUDE_ROUTINE_URL": self.url()}
        first = self.start(router_seat("CLAUDE", "Claude"), **env)
        seed = self.wake(first)
        self.answer(seed, self.receipt(seed))
        self.pass_at(first, 31)
        template = dict(self.done_row(seed))
        first.shutdown()
        ids = set(self.backlog(template))
        second = self.daemon(env=self.env(**{C.ROUTER_BEARER_ENV: self.router_key}, **env))
        self.assertEqual(len(second.seats["CLAUDE"].receipt_waits), len(ids))
        # The first pass after the restart:  the fresh wake is read and settled in it.
        fresh = self.wake(second)
        self.answer(fresh, self.receipt(fresh))
        before = len(self.receipt_gets())
        self.pass_at(second, 31)
        got = self.receipt_gets()[before:]
        self.assertTrue(any(fresh in g for g in got), "the fresh wake was not read in its pass")
        self.assertIn(fresh, [r["wake_id"] for r in self.outcomes()])
        self.assertLessEqual(self.backlog_reads(ids, got), D.RECEIPT_SLOW_READS_PER_PASS)
        # Every slow wait due at once:  a fresh wake is still read first, and the backlog drains
        # by at most its share of each pass.
        self.pass_at(second, W.RECEIPT_LATE_EVERY)
        again = self.wake(second)
        self.answer(again, self.receipt(again))
        before = len(self.receipt_gets())
        self.pass_at(second, 31)
        got = self.receipt_gets()[before:]
        self.assertTrue(any(again in g for g in got), "a full backlog delayed the fresh read")
        self.assertEqual(self.backlog_reads(ids, got), D.RECEIPT_SLOW_READS_PER_PASS)
        self.assertLessEqual(len(got), D.RECEIPT_READS_PER_PASS)

    def test_a_restart_spreads_the_slow_reads(self) -> None:
        stagger = D.Daemon._receipt_stagger
        late = [stagger("w%d-%08x" % (1_700_000_000 + i, i), True, False) for i in range(2000)]
        self.assertTrue(all(0 <= s < W.RECEIPT_LATE_EVERY for s in late))
        # Spread over the cadence:  no more than a few percent land in any one hour.
        hours = [sum(1 for s in late if h * 3600 <= s < (h + 1) * 3600) for h in range(6)]
        self.assertLess(max(hours), 2000 * 0.25)
        held = stagger("w1-00000001", True, True)
        self.assertLess(held, W.RECEIPT_EVERY)


class RollbackShapeTests(ReceiptHarness):
    """Review item 5:  a hold row names its wake outside `wake_id`, so code from before AFC-971
    (whose Ledger.wakes, prune and recover key on `wake_id`) skips it after a rollback."""

    def test_a_hold_row_has_no_wake_id_and_still_folds_into_its_wake(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        wake_id = self.wake(daemon)
        self.answer(wake_id, held_body(wake_id))
        self.pass_at(daemon, 31)
        (row,) = note_rows(self.ledger(), wake_id)
        self.assertNotIn("wake_id", row)
        view = W.Ledger(self.seat_paths().wakes).wakes()[wake_id]
        self.assertEqual((view["state"], view["router_held"]), ("done", True))

    def test_prune_keeps_a_hold_row_with_its_wake(self) -> None:
        path = os.path.join(self.root, "prune-wakes.jsonl")
        now = 1_800_000_000.0
        rows = [
            {"ts": now - 10, "wake_id": "w1", "seat": "CLAUDE", "state": "done"},
            {"ts": now - 5, W.NOTE_WAKE_KEY: "w1", "seat": "CLAUDE", "state": W.ROUTER_HELD,
             "router_held": True},
            {"ts": now - 100 * W.DAY, "wake_id": "w0", "seat": "CLAUDE", "state": "done"},
            {"ts": now - 99 * W.DAY, W.NOTE_WAKE_KEY: "w0", "seat": "CLAUDE",
             "state": W.ROUTER_HELD, "router_held": True},
            {"ts": now - 1, W.NOTE_WAKE_KEY: ["not", "an", "id"], "state": W.ROUTER_HELD},
        ]
        with open(path, "w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        ledger = W.Ledger(path)
        ledger.prune(now)
        kept = ledger.rows()
        self.assertEqual([W.row_wake_id(r) for r in kept[:2]], ["w1", "w1"])
        self.assertNotIn("w0", [W.row_wake_id(r) for r in kept])
        self.assertEqual(sorted(ledger.wakes()), ["w1"], "a malformed hold row made a view")


class ReaderTests(ReceiptHarness):
    """Review item 9:  the status view parses the wake ledger once, and an unreadable wake ledger
    leaves `router_held` out of the held-back view instead of refusing it."""

    def test_the_status_view_parses_the_wake_ledger_once(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        self.wake(daemon)
        wakes = self.seat_paths().wakes
        real = W.L.read_jsonl
        with mock.patch.object(W.L, "read_jsonl", side_effect=real) as read:
            LR.status_view(self.root, "CLAUDE", now=self.clock.time())
        self.assertEqual(sum(1 for c in read.call_args_list if c.args[0] == wakes), 1)

    def test_an_unreadable_wake_ledger_leaves_router_held_out(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        self.wake(daemon)
        os.chmod(self.seat_paths().wakes, 0o644)
        held = LR.held_back_view(self.root, "CLAUDE", now=self.clock.time())
        self.assertNotIn("router_held", held)
        self.assertIn("count", held)
