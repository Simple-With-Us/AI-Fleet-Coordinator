"""The CLI's startup refusals are booked as never run (AFC-932)."""

import unittest

from simple_tools import wake_router as WR
from simple_tools import wake_service as SVC
from simple_tools import zcode_wake as Z
from simple_tools.tests import test_wake_router as TWR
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
#: `cli-no-model-selected` is not among them:  what the router does with it is its own rule (AFC-1071).
HOST_STARTUP = frozenset(
    {"cli-env-file-load", "cli-app-factory-unavailable", "cli-provider-runtime-unavailable"}
)
#: The startup codes whose booking is this module's alone to pin, through the router.
BOOKED_HERE = STARTUP - {"cli-no-model-selected"}


class Declarations(unittest.TestCase):
    def test_startup_codes_are_declared_never_ran_and_well_formed(self) -> None:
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
        self.assertLessEqual(HOST_STARTUP, Z.HOST_CODES)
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
                self.assertFalse(self.pending(wake_id).exists())
                router.accept(self.wake(wake_id + "-next", topic="only chat"))
                self.drain(router)
                self.assertEqual(
                    self.delivered, [(TWR.SID_A, wake_id), (TWR.SID_A, wake_id + "-next")]
                )
                self.assertEqual(self.done(wake_id + "-next")["status"], "delivered")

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


if __name__ == "__main__":
    unittest.main()
