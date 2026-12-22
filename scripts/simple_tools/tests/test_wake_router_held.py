"""AFC-971 (D1):  a wake the router holds for review is recorded as held, listed with its age, and
is never written `unknown` while the router still holds it;  a later terminal receipt replaces a
deadline `unknown`.

Before this, the listener read the router's held receipt as plain `accepted`, wrote `unknown` at
its 26-hour deadline and never read the wake again, so a wake the router delivered later still
showed `unknown`."""

from __future__ import annotations

from typing import Any

from simple_tools import config as C
from simple_tools import listener_records as LR
from simple_tools import wakes as W
from simple_tools.tests.test_wake_receipts import DEADLINE, ReceiptHarness, router_seat

HELD_CODE = "held-for-review"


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


class RouterHeldTests(ReceiptHarness):
    def held_rows(self, wake_id: str) -> list[dict[str, Any]]:
        return [r for r in self.ledger() if r["wake_id"] == wake_id and r["state"] == "router_held"]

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
        self.pass_at(second, 20)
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
