"""The CLI's startup refusals are booked as never run (AFC-932)."""

import json
import sqlite3
import unittest

from simple_tools import wake_router as WR
from simple_tools import wake_service as SVC
from simple_tools import zcode_wake as Z
from simple_tools.tests import test_wake_router as TWR
from simple_tools.tests import test_wake_turns as TWT
from simple_tools.tests import test_zcode_wake as TW
from simple_tools.tests.test_zcode_failure_categories import SAMPLES

#: The CLI's own lines whose only throw sites in the runtime run before a prompt is admitted.
STARTUP = frozenset(
    {
        "cli-no-model-selected",
        "cli-session-not-persisted",
        "cli-env-file-load",
        "cli-app-factory-unavailable",
        "cli-provider-runtime-unavailable",
    }
)
#: The categories a refusal may carry after the prompt reached the transcript.
AFTER_THE_PROMPT = frozenset(
    {"model-auth-login-failed", "cli-process-error", "cli-session-not-found"}
)
#: The startup codes that are the host's, never the chat's, so they never move a wake.
#: `cli-no-model-selected` is not among them, and this module declares no `TARGET_INELIGIBLE`
#: for it either, so the router does not pick its wake again:  it ends where it was picked.
HOST_STARTUP = frozenset(
    {"cli-env-file-load", "cli-app-factory-unavailable", "cli-provider-runtime-unavailable"}
)
#: The startup codes whose booking is this module's alone to pin, through the router:  all
#: five, `cli-no-model-selected` included.  It is in `NEVER_RAN`, so the router books it
#: (`dead`, `delivered: false`) and a turn's riders go back with nothing used, exactly like
#: the other four;  that it is no host code and no target-ineligible code is pinned
#: separately, in `Declarations` above.
#: What the router does beyond the booking for `cli-no-model-selected` (later inferred
#: picks skip the chat, AFC-1071) is the router's own rule, and is asserted beside the booking.
BOOKED_HERE = STARTUP


class Declarations(unittest.TestCase):
    def test_startup_codes_are_declared_never_ran_and_well_formed(self) -> None:
        self.assertEqual(STARTUP, Z.STARTUP_LINES)  # one list feeds the table and the booking
        self.assertLessEqual(STARTUP, Z.NEVER_RAN)
        for code in STARTUP:
            self.assertTrue(SVC.NEVER_RAN_CODE.fullmatch(code), code)
        self.assertEqual(SVC._never_ran(Z), frozenset(Z.NEVER_RAN))

    def test_codes_that_may_follow_a_prompt_stay_out(self) -> None:
        # The prompt is in the transcript before the mint fails;  a process error can come from
        # anywhere in a run;  `Session not found` has other throw sites in the CLI.
        self.assertFalse(AFTER_THE_PROMPT & Z.NEVER_RAN)

    def test_every_category_is_decided(self) -> None:
        # A category is never silent:  it is never run, or it is named as one that may follow
        # a prompt.
        self.assertLessEqual({code for _, code in SAMPLES}, STARTUP | AFTER_THE_PROMPT)

    def test_host_startup_codes_are_host_codes_and_never_re_pick(self) -> None:
        # Exactly these three startup codes are the host's, so `cli-no-model-selected` is not
        # one, and with no `TARGET_INELIGIBLE` declared for it either, it ends where it was
        # picked.
        self.assertEqual(Z.HOST_CODES & STARTUP, HOST_STARTUP)
        self.assertLessEqual(Z.HOST_CODES, Z.NEVER_RAN)
        self.assertEqual(SVC._target_ineligible(Z, SVC._never_ran(Z)), frozenset())


class StartupRefusalsInTheRouter(TWR.Base):
    """The startup refusals through the router itself, with the router tests' fixtures."""

    def test_startup_refusals_settle_once_as_never_run(self) -> None:
        """A startup refusal is one final receipt that says the wake never ran (AFC-932), and a
        code that may follow a prompt keeps `delivered` null:  no retry either way, and no hold
        on the chat, so the next wake to it runs as usual."""
        self.registry.rows = [TWR.row(TWR.SID_A, "AA", "Only chat")]
        cases = [(code, False) for code in sorted(BOOKED_HERE)] + [
            (code, None) for code in sorted(AFTER_THE_PROMPT)
        ]
        for code, delivered in cases:
            with self.subTest(code=code):
                self.delivered.clear()
                self.results = [WR.Delivery("refused", "resume", code=code)]
                router = self.router()
                router.never_ran = WR.NEVER_RAN | Z.NEVER_RAN
                wake_id = "w-" + code
                router.accept(self.wake(wake_id, topic="only chat"))
                self.drain(router)
                self.assertEqual(len(self.delivered), 1)
                receipt = self.done(wake_id)
                self.assertEqual(receipt["status"], "dead")
                self.assertIs(receipt["delivered"], delivered)
                # The router's own rule for the one code (AFC-1071): later inferred picks skip the
                # chat for a day. The booking adds no ineligible binding for any of them.
                self.assertEqual(
                    len(router._skipped_chats()), 1 if code == WR.NO_MODEL_SELECTED else 0, code
                )
                self.assertEqual(router._remembered_ineligible(), set())
                self.assertFalse(self.pending(wake_id).exists())
                router.accept(self.wake(wake_id + "-next", topic="only chat"))
                self.drain(router)
                self.assertEqual(
                    self.delivered, [(TWR.SID_A, wake_id), (TWR.SID_A, wake_id + "-next")]
                )
                self.assertEqual(self.done(wake_id + "-next")["status"], "delivered")

    def test_a_line_that_was_not_booked_skips_no_chat(self) -> None:
        """Beside a store that could not say, the adapter keeps the plain exit (its note keeps the
        line). That refusal books nothing and, the router's skip rule reading the typed code only
        (AFC-1071), skips the chat for no later wake."""
        self.registry.rows = [TWR.row(TWR.SID_A, "AA", "Only chat")]
        self.results = [
            WR.Delivery(
                "refused",
                "resume",
                code="resume-exit-1",
                note="cli-line-not-booked:" + WR.NO_MODEL_SELECTED,
            )
        ]
        router = self.router()
        router.never_ran = WR.NEVER_RAN | Z.NEVER_RAN
        router.accept(self.wake("w-1", topic="only chat"))
        self.drain(router)
        receipt = self.done("w-1")
        self.assertEqual(
            (receipt["status"], receipt["code"], receipt["delivered"]),
            ("dead", "resume-exit-1", None),
        )
        self.assertEqual(router._skipped_chats(), set())

    def test_a_startup_refusal_moves_no_wake_to_another_chat(self) -> None:
        """The fault is the host's (HOST_CODES, AFC-977):  an unaddressed wake refused with one
        ends on the chat that refused it, and the chat is not remembered as ineligible."""
        self.registry.rows = [
            TWR.row(TWR.SID_A, "AA", "Only chat"),
            TWR.row(TWR.SID_B, "BB", "Only chat"),
        ]
        self.results = [WR.Delivery("refused", "resume", code="cli-env-file-load")]
        router = self.router()
        router.never_ran = WR.NEVER_RAN | Z.NEVER_RAN
        router.accept(self.wake("w-1", topic="only chat"))
        self.drain(router)
        self.assertEqual(len(self.delivered), 1)
        receipt = self.done("w-1")
        self.assertEqual(
            (receipt["status"], receipt["code"], receipt["delivered"]),
            ("dead", "cli-env-file-load", False),
        )
        self.assertEqual(router._remembered_ineligible(), set())


class StartupLinesAtTheAdapter(TW.Base):
    """The typed startup line through the adapter itself, with the adapter tests' fixtures."""

    LINE = b"Error: Select a model before sending a message\n"

    def evidence_tables(self) -> None:
        """Give the fixture's store the two tables the evidence read needs, both empty, with every
        column that read names (Kody, PR 3261)."""
        con = sqlite3.connect(self.cli)
        con.execute(
            "CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, data TEXT, "
            "time_created INTEGER)"
        )
        con.execute("CREATE TABLE message (id TEXT, session_id TEXT, data TEXT)")
        con.commit()
        con.close()

    def hold(self, prompt: str) -> None:
        """Put `prompt` in the store as the chat's own user turn, in the shape the evidence read
        matches."""
        con = sqlite3.connect(self.cli)
        con.execute(
            "INSERT INTO message (id, session_id, data) VALUES (?, ?, ?)",
            ("m-1", TW.SID, json.dumps({"role": "user"})),
        )
        con.execute(
            "INSERT INTO part (id, message_id, session_id, data, time_created)"
            " VALUES (?, ?, ?, ?, ?)",
            ("p-1", "m-1", TW.SID, json.dumps({"type": "text", "text": prompt}), 1),
        )
        con.commit()
        con.close()

    def the_prompt(self) -> str:
        """The exact prompt one wake delivers with, read off the child the fixture launched."""
        self.evidence_tables()
        self._deliver_local()  # a clean exit: the child runs, and nothing is booked
        argv = self.calls[-1]
        return argv[argv.index("-p") + 1]

    def test_a_startup_line_beside_a_read_store_that_holds_no_prompt_is_typed(self) -> None:
        """The booking has two witnesses:  the CLI's own line, and a store that answered and
        holds no such prompt.  With both, the refusal carries the typed code, and that is what
        the router books as never ran."""
        self.evidence_tables()
        delivery = self._deliver_local(exit_code=1, output=self.LINE)
        self.assertEqual((delivery.outcome, delivery.code), ("refused", "cli-no-model-selected"))
        self.assertIn(delivery.code, Z.NEVER_RAN)

    def test_a_startup_line_beside_a_store_whose_evidence_read_cannot_run_keeps_the_plain_exit(
        self,
    ) -> None:
        """A store whose tables exist but cannot answer the evidence read stands beside
        nothing, like a store that cannot be read at all (Kody, PR 3261):  here `part` lacks
        the `time_created` column the evidence query orders by, so `_prompt_evidence` can
        only answer `None` for a read that failed, and the line is not booked."""
        con = sqlite3.connect(self.cli)
        con.execute("CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, data TEXT)")
        con.execute("CREATE TABLE message (id TEXT, session_id TEXT, data TEXT)")
        con.commit()
        con.close()
        delivery = self._deliver_local(exit_code=1, output=self.LINE)
        self.assertEqual(
            (delivery.outcome, delivery.code, delivery.note),
            ("refused", "resume-exit-1", "cli-line-not-booked:cli-no-model-selected"),
        )
        self.assertNotIn(delivery.code, Z.NEVER_RAN)

    def test_a_read_store_that_holds_the_prompt_wins_over_the_line(self) -> None:
        """The control for the test above, on the same tables: with the prompt in the store as the
        chat's own user turn, the evidence read answers `True`, and the typed line is only the note
        on a hand-over, never a never-ran booking."""
        self.hold(self.the_prompt())
        delivery = self._deliver_local(exit_code=1, output=self.LINE)
        self.assertEqual(
            (delivery.outcome, delivery.code, delivery.note),
            ("sent", "", "zcode-prompt-persisted:cli-no-model-selected"),
        )

    def test_a_startup_line_beside_a_store_that_cannot_say_keeps_the_plain_exit(self) -> None:
        """A line can be quoted by output that ran something (Kody, PR 3257), and a store that
        cannot say stands beside nothing.  The adapter fixture's store has the session row and no
        evidence tables, as a runtime without them or a store that cannot be read has:  the line
        stays in the note, and the plain exit is a refusal that is never booked as never ran."""
        delivery = self._deliver_local(exit_code=1, output=self.LINE)
        self.assertEqual(
            (delivery.outcome, delivery.code, delivery.note),
            ("refused", "resume-exit-1", "cli-line-not-booked:cli-no-model-selected"),
        )
        self.assertNotIn(delivery.code, Z.NEVER_RAN)


class StartupRefusalsInATurn(TWT.TurnBase):
    """The startup refusals on the router's turn path, with the shared turn tests' fixtures."""

    def refused(self, code: str) -> WR.Turn:
        """What `deliver_turn_local` answers for a refusal:  unreadable, naming no rider."""
        return WR.Turn(WR.Delivery("refused", "resume", code=code), unreadable=True)

    def test_a_startup_refusal_returns_the_riders_and_nothing_runs_twice(self) -> None:
        """A turn the CLI refuses before any prompt is admitted ran nothing (AFC-932), so it takes
        the router's never-ran path like any other such refusal (Kody, PR 3261):  the head alone
        ends dead, the riders go back with nothing used, and the next turn carries each once."""
        for code in sorted(BOOKED_HERE):
            with self.subTest(code=code):
                self.fresh()
                router = self.turns()
                router.never_ran = WR.NEVER_RAN | Z.NEVER_RAN
                self.letters(router, "w-1", "w-2", "w-3")
                self.prime(router)
                self.answers = [self.refused(code)]
                self.assertTrue(router.run_once())
                record = self.done("w-1")
                self.assertEqual(
                    (record["status"], record["code"], record["delivered"]),
                    ("dead", code, False),
                )
                self.assertEqual(record["turn"]["carried"], [])  # the riders went back
                for wake_id in ("w-2", "w-3"):
                    self.assertClean(router, wake_id)
                self.drain(router)
                self.assertEqual(self.calls, [("T", "w-1", ("w-2", "w-3")), ("T", "w-2", ("w-3",))])
                for wake_id in ("w-2", "w-3"):
                    self.assertEqual(self.done(wake_id)["status"], "delivered")

    def test_a_refusal_that_may_follow_a_prompt_closes_every_member_once(self) -> None:
        """A refusal whose prompt may already be in the transcript is never `never ran`:  the turn
        counts as run, its riders close with it, and nothing is started a second time."""
        for code in sorted(AFTER_THE_PROMPT):
            with self.subTest(code=code):
                self.fresh()
                router = self.turns()
                router.never_ran = WR.NEVER_RAN | Z.NEVER_RAN
                self.letters(router, "w-1", "w-2", "w-3")
                self.prime(router)
                self.answers = [self.refused(code)]
                self.drain(router)
                self.assertEqual(self.calls, [("T", "w-1", ("w-2", "w-3"))])  # one child
                head = self.done("w-1")
                self.assertEqual(
                    (head["status"], head["code"], head["delivered"]), ("dead", code, None)
                )
                for wake_id in ("w-2", "w-3"):
                    rider = self.done(wake_id)
                    self.assertEqual(
                        (rider["status"], rider["delivered"], rider["code"]),
                        ("unknown", None, WR.TURN_UNCONFIRMED),
                    )


if __name__ == "__main__":
    unittest.main()
