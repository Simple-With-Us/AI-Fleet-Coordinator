"""What a turn did after the hand-over (AFC-1071).

A prompt in a chat's transcript proves the hand-over, not the turn:  the first reply can be an
API error, and that try ran nothing.  These tests cover the shared contract in wake_router
(`reply_evidence`, `await_reply`, `delivery_after_reply`), Claude's classifier and last mile, and
the router's ordinary counted retry of such a try.  The transcripts are written here in the two
shapes Claude Code was measured to write:  no test reaches a live chat or a real `claude`."""

from __future__ import annotations

import json
import os
import stat
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from simple_tools import claude_wake as CW
from simple_tools.tests.test_wake_router import (
    SID_A,
    SID_B,
    FakeInbox,
    WR,
    issue,
    row,
)
from simple_tools.tests.test_wake_router import Base as _RouterBase
from simple_tools.tests.test_wake_router import ClaudeBase as _ClaudeBase

SOCKET_LINE = "Another Claude session sent a message:\n"  # Claude Code's own line, 39 characters


def user(text: str, **over) -> dict:
    """A prompt as a resume writes it:  the text is the whole message."""
    return {"type": "user", "message": {"role": "user", "content": text}, **over}


def socket_user(text: str) -> dict:
    """A prompt as the inbox socket writes it:  Claude Code's line first, marked `isMeta`."""
    return user(SOCKET_LINE + text, isMeta=True)


def reply(text: str = "On it.") -> dict:
    content = [{"type": "text", "text": text}]
    return {"type": "assistant", "message": {"role": "assistant", "content": content}}


def api_error(error: object = "rate_limit") -> dict:
    """An API error as Claude Code writes one:  a reply of its own making, after its retries."""
    record = reply("API Error: the request failed")
    record["message"]["model"] = "<synthetic>"
    record["isApiErrorMessage"] = True
    if error is not None:
        record["error"] = error
    return record


def write(path: Path, *records: dict) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record) + "\n")


def records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def stub(record: dict, wake_id: str) -> str:
    """A platform's classifier, as small as one can be:  the record says what it is."""
    return record.get("is", "") if record.get("wake", wake_id) == wake_id else ""


class Evidence(unittest.TestCase):
    """The walk every platform shares."""

    def setUp(self) -> None:
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "chat.jsonl"
        self.path.write_text("", encoding="utf-8")

    def read(self, **kwargs) -> WR.ReplyEvidence:
        return WR.reply_evidence(self.path, "w-1", stub, **kwargs)

    def line(self, kind: str, **over) -> dict:
        # Only a prompt names the wake;  a reply is recognised by coming after one.
        return {"is": kind, **({"note": "w-1"} if kind == WR.TURN_PROMPT else {}), **over}

    def test_no_prompt_is_no_evidence(self) -> None:
        write(self.path, self.line(WR.TURN_REPLY), {"is": "", "note": "w-1"})
        self.assertEqual(self.read(), WR.ReplyEvidence())
        self.assertFalse(self.read().failed)

    def test_a_missing_record_is_no_evidence(self) -> None:
        self.assertEqual(WR.reply_evidence(None, "w-1", stub), WR.ReplyEvidence())
        gone = self.path.with_name("gone.jsonl")
        self.assertEqual(WR.reply_evidence(gone, "w-1", stub), WR.ReplyEvidence())

    def test_a_prompt_with_no_reply_yet_is_not_a_failure(self) -> None:
        write(self.path, self.line(WR.TURN_PROMPT), {"is": "", "other": True})
        self.assertEqual(self.read(), WR.ReplyEvidence(prompts=1))
        self.assertFalse(self.read().failed)

    def test_a_first_reply_that_is_an_api_error_is_a_failure(self) -> None:
        for code in sorted(WR.REPLY_FAILURE_CODES):
            with self.subTest(code=code):
                self.path.write_text("", encoding="utf-8")
                write(self.path, self.line(WR.TURN_PROMPT), self.line(code))
                evidence = self.read()
                self.assertEqual(evidence, WR.ReplyEvidence(1, True, code))
                self.assertTrue(evidence.failed)

    def test_only_the_first_reply_counts(self) -> None:
        # An error later in a turn that started is not this rule's business:  the turn ran.
        write(
            self.path,
            self.line(WR.TURN_PROMPT),
            self.line(WR.TURN_REPLY),
            self.line(WR.REPLY_RATE_LIMITED),
        )
        self.assertEqual(self.read(), WR.ReplyEvidence(1, True, ""))

    def test_a_reply_after_a_failure_counts_as_ran(self) -> None:
        # Someone carried on in the chat after the first reply failed:  the work may have run.
        write(
            self.path,
            self.line(WR.TURN_PROMPT),
            self.line(WR.REPLY_AUTH_FAILED),
            {"is": "", "other": "a person's message"},
            self.line(WR.TURN_REPLY),
        )
        self.assertEqual(self.read(), WR.ReplyEvidence(1, True, ""))
        self.assertFalse(self.read().failed)
        # A later API error does not take that back:  something ran in between.
        write(self.path, self.line(WR.REPLY_RATE_LIMITED))
        self.assertEqual(self.read(), WR.ReplyEvidence(1, True, ""))

    def test_a_failure_with_nothing_run_after_it_stands(self) -> None:
        # A record the classifier names nothing (a sub-agent's reply, a person's message) and
        # further API errors leave it a failure.
        write(
            self.path,
            self.line(WR.TURN_PROMPT),
            self.line(WR.REPLY_RATE_LIMITED),
            {"is": "", "other": "a sub-agent's reply"},
            self.line(WR.REPLY_AUTH_FAILED),
        )
        self.assertEqual(self.read(), WR.ReplyEvidence(1, True, WR.REPLY_RATE_LIMITED))
        self.assertTrue(self.read().failed)

    def test_a_retry_line_starts_the_count_again(self) -> None:
        write(
            self.path,
            self.line(WR.TURN_PROMPT),
            self.line(WR.REPLY_RATE_LIMITED),
            self.line(WR.TURN_PROMPT),  # the retry line
        )
        self.assertEqual(self.read(), WR.ReplyEvidence(prompts=2))
        write(self.path, self.line(WR.REPLY_AUTH_FAILED))
        self.assertEqual(self.read(), WR.ReplyEvidence(2, True, WR.REPLY_AUTH_FAILED))
        write(self.path, self.line(WR.TURN_REPLY))
        self.assertEqual(self.read(), WR.ReplyEvidence(2, True, ""))

    def test_the_newest_prompt_decides(self) -> None:
        write(
            self.path,
            self.line(WR.TURN_PROMPT),
            self.line(WR.REPLY_RATE_LIMITED),
            self.line(WR.TURN_PROMPT),  # the retry line
            self.line(WR.TURN_REPLY),
        )
        self.assertEqual(self.read(), WR.ReplyEvidence(2, True, ""))

    def test_another_wakes_prompt_is_not_this_wakes(self) -> None:
        write(self.path, {"is": WR.TURN_PROMPT, "wake": "w-2", "note": "w-1"})
        self.assertEqual(self.read(), WR.ReplyEvidence())

    def test_a_word_the_contract_does_not_know_is_no_record(self) -> None:
        write(self.path, self.line(WR.TURN_PROMPT), self.line("reply-secret-sauce"))
        self.assertEqual(self.read(), WR.ReplyEvidence(prompts=1))

    def test_a_classifier_that_raises_is_no_record(self) -> None:
        def broken(record: dict, wake_id: str) -> str:
            raise KeyError("boom")

        write(self.path, self.line(WR.TURN_PROMPT))
        self.assertEqual(WR.reply_evidence(self.path, "w-1", broken), WR.ReplyEvidence())

    def test_a_line_still_being_written_is_skipped(self) -> None:
        write(self.path, self.line(WR.TURN_PROMPT))
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write('{"is": "reply-rate-limi')  # no newline:  half a record
        self.assertEqual(self.read(), WR.ReplyEvidence(prompts=1))

    def test_what_was_there_before_the_offset_is_not_read(self) -> None:
        write(self.path, self.line(WR.TURN_PROMPT), self.line(WR.REPLY_RATE_LIMITED))
        offset = self.path.stat().st_size
        self.assertEqual(self.read(offset=offset), WR.ReplyEvidence())
        write(self.path, self.line(WR.TURN_PROMPT))
        self.assertEqual(self.read(offset=offset), WR.ReplyEvidence(prompts=1))

    def test_await_reply_answers_at_once_with_no_prompt(self) -> None:
        slept: list[float] = []
        evidence = WR.await_reply(self.path, "w-1", stub, 60, sleep=slept.append)
        self.assertEqual((evidence, slept), (WR.ReplyEvidence(), []))

    def test_await_reply_waits_for_the_first_reply_and_no_longer(self) -> None:
        write(self.path, self.line(WR.TURN_PROMPT))
        now = [0.0]

        def sleep(seconds: float) -> None:
            now[0] += seconds
            if now[0] >= 2 * WR.REPLY_POLL_SECONDS:
                write(self.path, self.line(WR.REPLY_AUTH_FAILED))

        evidence = WR.await_reply(self.path, "w-1", stub, 60, sleep=sleep, clock=lambda: now[0])
        self.assertEqual(evidence, WR.ReplyEvidence(1, True, WR.REPLY_AUTH_FAILED))
        self.assertEqual(now[0], 2 * WR.REPLY_POLL_SECONDS)

    def test_await_reply_gives_up_at_the_deadline(self) -> None:
        write(self.path, self.line(WR.TURN_PROMPT))
        now = [0.0]

        def sleep(seconds: float) -> None:
            now[0] += seconds

        evidence = WR.await_reply(self.path, "w-1", stub, 3, sleep=sleep, clock=lambda: now[0])
        self.assertEqual(evidence, WR.ReplyEvidence(prompts=1))
        self.assertEqual(now[0], 3.0)


class Decision(unittest.TestCase):
    """`delivery_after_reply`:  the one decision, and it only ever turns a proven API error
    into a retry."""

    def test_a_proven_api_error_is_a_failed_try_with_the_replys_code(self) -> None:
        confirmed = WR.Delivery("sent", "socket", ack="confirmed")
        evidence = WR.ReplyEvidence(1, True, WR.REPLY_RATE_LIMITED)
        self.assertEqual(
            WR.delivery_after_reply(confirmed, evidence),
            WR.Delivery("failed", "socket", code=WR.REPLY_RATE_LIMITED),
        )

    def test_the_platforms_own_code_moves_to_the_note(self) -> None:
        exited = WR.Delivery("refused", "resume", code="resume-exit-1")
        evidence = WR.ReplyEvidence(1, True, WR.REPLY_AUTH_FAILED)
        self.assertEqual(
            WR.delivery_after_reply(exited, evidence),
            WR.Delivery("failed", "resume", code=WR.REPLY_AUTH_FAILED, note="resume-exit-1"),
        )

    def test_anything_less_than_proof_changes_nothing(self) -> None:
        deliveries = (
            WR.Delivery("sent", "socket", ack="confirmed"),
            WR.Delivery("completed", "resume", ack="confirmed"),
            WR.Delivery("refused", "resume", code="resume-exit-1"),
        )
        unproven = (
            WR.ReplyEvidence(),  # a record this cannot read
            WR.ReplyEvidence(prompts=1),  # no reply yet
            WR.ReplyEvidence(1, True, ""),  # a reply that ran
            WR.ReplyEvidence(1, True, "reply-made-up"),  # not one of the codes
            WR.ReplyEvidence(0, True, WR.REPLY_RATE_LIMITED),  # no prompt of this wake's
        )
        for delivery in deliveries:
            for evidence in unproven:
                with self.subTest(delivery=delivery, evidence=evidence):
                    self.assertIs(WR.delivery_after_reply(delivery, evidence), delivery)

    def test_the_codes_are_a_closed_list_of_code_shaped_words(self) -> None:
        self.assertEqual(
            WR.REPLY_FAILURE_CODES,
            {"reply-auth-failed", "reply-rate-limited", "reply-api-error"},
        )
        for code in WR.REPLY_FAILURE_CODES:
            self.assertEqual(CW._short(code), code)  # it crosses from the Mac unchanged
            self.assertNotIn(code, WR.NEVER_RAN)
        # The Turns codes keep their own prefix:  a reply's failure is not one of them.
        self.assertFalse(any(code.startswith("turn-") for code in WR.REPLY_FAILURE_CODES))


class Classifier(unittest.TestCase):
    """Claude's `classify_record`, against the record shapes Claude Code writes."""

    TEXT = CW.PROMPT_PREFIX + " You were tagged in Zulip (wake id w-9).  Read the message."

    def kind(self, record: dict, wake_id: str = "w-9") -> str:
        return CW.classify_record(record, wake_id)

    def test_both_prompt_shapes_are_prompts(self) -> None:
        self.assertEqual(self.kind(user(self.TEXT)), WR.TURN_PROMPT)
        self.assertEqual(self.kind(socket_user(self.TEXT)), WR.TURN_PROMPT)
        blocks = user(self.TEXT)
        blocks["message"]["content"] = [{"type": "text", "text": self.TEXT}]
        self.assertEqual(self.kind(blocks), WR.TURN_PROMPT)

    def test_the_real_prompts_and_the_retry_line_are_prompts(self) -> None:
        wake = WR.Wake(wake_id="w-9", message_id=7, topic="t", channel="c")
        for text in (CW.wake_text(wake), CW.retry_text(wake)):
            self.assertEqual(self.kind(socket_user(text)), WR.TURN_PROMPT, text)
            self.assertEqual(self.kind(user(text)), WR.TURN_PROMPT, text)

    def test_a_review_alerts_prompt_is_a_prompt(self) -> None:
        alert = WR.Wake(
            wake_id="ra-7",
            credential_scope=WR.REVIEW_ALERT_SCOPE,
            require_pr="Simple-With-Us/AI-Fleet-Coordinator#12",
            alert_kind=sorted(WR.REVIEW_ALERT_KINDS)[0],
        )
        text = CW.wake_text(alert)
        self.assertTrue(text.startswith(CW.PROMPT_PREFIX + " [review alert]"), text)
        self.assertEqual(self.kind(user(text), "ra-7"), WR.TURN_PROMPT)

    def test_another_wake_id_is_not_this_wakes_prompt(self) -> None:
        self.assertEqual(self.kind(user(self.TEXT), "w-90"), "")
        self.assertEqual(self.kind(user(self.TEXT), "w-"), "")
        longer = user(self.TEXT.replace("w-9)", "w-9.1)"))
        self.assertEqual(self.kind(longer), "")

    def test_quoted_prompts_are_not_prompts(self) -> None:
        tool = user("")
        tool["message"]["content"] = [
            {"type": "tool_result", "tool_use_id": "t", "content": self.TEXT},
            {"type": "text", "text": self.TEXT},
        ]
        self.assertEqual(self.kind(tool), "")
        self.assertEqual(self.kind(user("x" * 200 + self.TEXT)), "")  # quoted deep in a message
        self.assertEqual(self.kind(user(self.TEXT, isSidechain=True)), "")
        self.assertEqual(self.kind(user(self.TEXT, isCompactSummary=True)), "")
        self.assertEqual(self.kind({"type": "summary", "summary": self.TEXT}), "")
        self.assertEqual(self.kind({"type": "user", "note": "w-9"}), "")

    def test_a_reply_and_its_api_errors(self) -> None:
        self.assertEqual(self.kind(reply()), WR.TURN_REPLY)
        self.assertEqual(self.kind(api_error("rate_limit")), WR.REPLY_RATE_LIMITED)
        self.assertEqual(self.kind(api_error("authentication_failed")), WR.REPLY_AUTH_FAILED)
        sub = reply()
        sub["isSidechain"] = True
        self.assertEqual(self.kind(sub), "")

    def test_an_error_word_it_does_not_know_is_the_generic_code_never_the_word(self) -> None:
        for word in ("overloaded_error", "reply-rate-limited", "x; rm -rf", "", None, 7, ["a"]):
            with self.subTest(word=word):
                self.assertEqual(self.kind(api_error(word)), WR.REPLY_API_ERROR)

    def test_a_reply_claude_code_wrote_that_is_no_error_is_a_reply(self) -> None:
        made_up = reply("No response requested.")
        made_up["message"]["model"] = "<synthetic>"
        self.assertEqual(self.kind(made_up), WR.TURN_REPLY)


class _Chat(_ClaudeBase):
    """A chat whose transcript these tests write as Claude Code does."""

    def setUp(self) -> None:
        super().setUp()
        self.path = self.transcript()
        self.cfg["confirm_seconds"] = 5
        self.cfg["reply_seconds"] = 5
        self.inboxes = 0
        self.sent: list[str] = []

    def chat(self, *after: dict) -> FakeInbox:
        """An open chat:  it records what the socket hands it, then `after` (its first reply)."""

        def record(data: bytes) -> None:
            text = json.loads(data.decode("utf-8"))["message"]["content"]
            self.sent.append(text)
            write(self.path, socket_user(text), *after)

        self.inboxes += 1
        inbox = FakeInbox(str(Path(self.tmp) / ("inbox%d.sock" % self.inboxes)), record)
        self.addCleanup(inbox.close)
        self.holder_file(sock=inbox.path)
        return inbox

    def headless(self, *after: dict):
        """A resume's runner:  it records the prompt it was given, then `after`."""

        def runner(argv, **kwargs):
            self.runs.append((argv, kwargs))
            self.sent.append(argv[-1])
            write(self.path, user(argv[-1], entrypoint="sdk-cli"), *after)
            return SimpleNamespace(returncode=self.exit_code, stdout="", stderr="")

        return runner

    def deliver(self, runner=None):
        return CW.deliver_local(
            self.env, self.cfg, SID_A, self.w, runner=runner or self.runner, sleep=lambda s: None
        )

    def full_prompts(self) -> int:
        """How many times the wake's own prompt is in the chat."""
        texts = [str(r.get("message", {}).get("content")) for r in records(self.path)]
        return sum(1 for text in texts if "You were tagged in Zulip" in text)

    def no_holder(self) -> None:
        for path in self.sessions.glob("*.json"):
            path.unlink()


class SocketTruth(_Chat):
    def test_a_first_reply_that_is_an_api_error_is_not_recorded_as_delivered(self) -> None:
        self.chat(api_error("rate_limit"))
        result = self.deliver()
        self.assertEqual(
            result, WR.Delivery("failed", "socket", code=WR.REPLY_RATE_LIMITED)
        )

    def test_a_sign_in_that_failed_has_its_own_code(self) -> None:
        self.chat(api_error("authentication_failed"))
        self.assertEqual(self.deliver().code, WR.REPLY_AUTH_FAILED)

    def test_a_reply_that_ran_stays_confirmed(self) -> None:
        self.chat(reply())
        self.assertEqual(self.deliver(), WR.Delivery("sent", "socket", ack="confirmed"))

    def test_no_reply_within_the_wait_stays_confirmed(self) -> None:
        # A chat in a long turn of its own takes the message and replies later.
        self.cfg["reply_seconds"] = 0
        self.chat()
        self.assertEqual(self.deliver(), WR.Delivery("sent", "socket", ack="confirmed"))

    def test_the_record_keeps_no_text_of_the_error(self) -> None:
        self.chat(api_error("rate_limit"))
        result = self.deliver()
        for field in (result.outcome, result.route, result.ack, result.code, result.note):
            self.assertNotIn("API Error", field)

    def test_a_retry_sends_the_retry_line_and_never_the_prompt_twice(self) -> None:
        first = self.chat(api_error("rate_limit"))
        self.assertEqual(self.deliver().code, WR.REPLY_RATE_LIMITED)
        self.assertTrue(first.done.wait(timeout=5))

        second = self.chat(reply())
        result = self.deliver()
        self.assertTrue(second.done.wait(timeout=5))
        self.assertEqual(result, WR.Delivery("sent", "socket", ack="confirmed"))
        self.assertEqual(self.sent, [CW.wake_text(self.w), CW.retry_text(self.w)])
        self.assertEqual(self.full_prompts(), 1)
        # The retry line is the router's own words:  the id, a message id, and no Zulip text.
        line = self.sent[1]
        self.assertIn("(wake id w-claude)", line)
        self.assertIn("message_id 42", line)
        for zulip in (self.w.topic, self.w.zulip_link, self.w.sender, self.w.channel):
            self.assertNotIn(zulip, line)

    def test_a_retry_whose_reply_fails_again_is_a_failed_try_again(self) -> None:
        self.chat(api_error("rate_limit"))
        self.deliver()
        self.chat(api_error("authentication_failed"))
        self.assertEqual(self.deliver().code, WR.REPLY_AUTH_FAILED)
        self.chat(reply())
        self.assertEqual(self.deliver().ack, "confirmed")
        self.assertEqual(self.sent[1:], [CW.retry_text(self.w)] * 2)
        self.assertEqual(self.full_prompts(), 1)

    def test_a_chat_that_already_holds_the_prompt_is_sent_nothing(self) -> None:
        for after in ((), (reply(),)):
            with self.subTest(replied=bool(after)):
                self.path = self.transcript()
                write(self.path, socket_user(CW.wake_text(self.w)), *after)
                inbox = self.chat()
                result = self.deliver()
                self.assertEqual(
                    result,
                    WR.Delivery(
                        "sent", WR.TRANSCRIPT_ROUTE, ack="confirmed", note=WR.ALREADY_IN_CHAT
                    ),
                )
                self.assertFalse(inbox.done.wait(timeout=0.2))
                self.assertEqual((self.sent, self.runs), ([], []))

    def test_a_chat_that_carried_on_after_a_failed_reply_is_sent_nothing(self) -> None:
        # Review of PR 3241, finding 1:  the first reply failed, then a person carried on in the
        # chat and the prompt's work ran.  A retry line now could run it a second time.
        write(
            self.path,
            socket_user(CW.wake_text(self.w)),
            api_error("authentication_failed"),
            user("ok, the login is fixed, carry on"),
            reply("Done: answered the thread."),
        )
        inbox = self.chat(reply())
        result = self.deliver()
        self.assertEqual(
            result,
            WR.Delivery("sent", WR.TRANSCRIPT_ROUTE, ack="confirmed", note=WR.ALREADY_IN_CHAT),
        )
        self.assertFalse(inbox.done.wait(timeout=0.2))
        self.assertEqual((self.sent, self.runs), ([], []))

    def test_a_sub_agents_reply_after_a_failed_reply_is_not_the_chat_carrying_on(self) -> None:
        sidechain = reply("A sub-agent's answer.")
        sidechain["isSidechain"] = True
        write(self.path, socket_user(CW.wake_text(self.w)), api_error("rate_limit"), sidechain)
        inbox = self.chat(reply())
        self.assertEqual(self.deliver(), WR.Delivery("sent", "socket", ack="confirmed"))
        self.assertTrue(inbox.done.wait(timeout=5))
        self.assertEqual(self.sent, [CW.retry_text(self.w)])

    def test_a_review_alerts_retry_line_points_at_the_prompt_alone(self) -> None:
        line = CW.retry_text(replace(self.w, wake_id="ra-7", message_id=0))
        self.assertIn("(wake id ra-7)", line)
        self.assertNotIn("message_id", line)
        self.assertTrue(line.startswith(CW.PROMPT_PREFIX))

    def test_a_transcript_shape_it_cannot_read_confirms_as_before(self) -> None:
        # The wake id in what the transcript gains is still the proof of arrival, and with no
        # record this can read as the prompt there is no wait and no change.
        def record(_data: bytes) -> None:
            write(self.path, {"type": "user", "note": "w-claude"}, api_error())

        inbox = FakeInbox(str(Path(self.tmp) / "odd.sock"), record)
        self.addCleanup(inbox.close)
        self.holder_file(sock=inbox.path)
        self.assertEqual(self.deliver(), WR.Delivery("sent", "socket", ack="confirmed"))


class ResumeTruth(_Chat):
    def test_a_child_that_exits_nonzero_on_an_api_error_is_a_failed_try(self) -> None:
        self.exit_code = 1
        result = self.deliver(self.headless(api_error("authentication_failed")))
        self.assertEqual(
            result,
            WR.Delivery("failed", "resume", code=WR.REPLY_AUTH_FAILED, note="resume-exit-1"),
        )

    def test_a_child_that_exits_zero_on_an_api_error_did_not_complete(self) -> None:
        result = self.deliver(self.headless(api_error("rate_limit")))
        self.assertEqual(result, WR.Delivery("failed", "resume", code=WR.REPLY_RATE_LIMITED))

    def test_a_nonzero_exit_after_a_reply_that_ran_is_still_final(self) -> None:
        # The turn started, so it may have run:  never retried.
        self.exit_code = 1
        result = self.deliver(self.headless(reply(), api_error("rate_limit")))
        self.assertEqual(result, WR.Delivery("refused", "resume", code="resume-exit-1"))

    def test_a_nonzero_exit_with_nothing_in_the_record_is_still_final(self) -> None:
        self.exit_code = 3
        result = self.deliver()  # the plain runner writes nothing
        self.assertEqual(result, WR.Delivery("refused", "resume", code="resume-exit-3"))

    def test_a_turn_that_ran_is_completed(self) -> None:
        result = self.deliver(self.headless(reply()))
        self.assertEqual(result, WR.Delivery("completed", "resume", ack="confirmed"))

    def test_the_childs_reply_is_never_read_and_its_stderr_is_a_pipe_of_ours(self) -> None:
        pipes = []

        def runner(argv, **kwargs):
            pipes.append(stat.S_ISFIFO(os.fstat(kwargs["stderr"]).st_mode))
            return self.headless(api_error())(argv, **kwargs)

        self.deliver(runner)
        self.assertEqual(self.runs[0][1]["stdout"], CW.subprocess.DEVNULL)
        self.assertEqual(pipes, [True])

    def says(self, *lines: str):
        """A resume whose CLI writes `lines` to stderr and never reaches the chat's record."""

        def runner(argv, **kwargs):
            os.write(kwargs["stderr"], "".join(line + "\n" for line in lines).encode("utf-8"))
            return SimpleNamespace(returncode=self.exit_code, stdout=None, stderr=None)

        return runner

    def test_a_start_that_failed_says_why_in_a_fixed_word(self) -> None:
        # The CLI's own lines, as it wrote them on Dec 22, 2026.
        self.exit_code = 1
        cases = (
            ("No conversation found with session ID: %s" % SID_A, "no-conversation"),
            ("error: unknown option '--resume-now'", "unknown-option"),
            (
                "Error: --resume requires a valid session ID or session title when used with --print.",
                "bad-session-argument",
            ),
            ("Error: something new /home/someone/secret-file", CW.CHILD_ERROR_UNMAPPED),
            ("ERROR: loud", CW.CHILD_ERROR_UNMAPPED),
            ("a warning that names no error", ""),
        )
        for line, word in cases:
            with self.subTest(word=word, line=line[:12]):
                result = self.deliver(self.says(line))
                self.assertEqual(
                    result, WR.Delivery("refused", "resume", code="resume-exit-1", note=word)
                )

    def test_a_known_word_wins_over_an_unknown_error_line(self) -> None:
        self.exit_code = 1
        known = "No conversation found with session ID: %s" % SID_A
        for lines in ((known, "Error: and more"), ("Error: and more", known)):
            with self.subTest(first=lines[0][:5]):
                self.assertEqual(self.deliver(self.says(*lines)).note, "no-conversation")

    def test_a_clean_exit_ignores_what_stderr_said(self) -> None:
        result = self.deliver(self.says("Error: a hook complained"))
        self.assertEqual(result, WR.Delivery("completed", "resume", ack="confirmed"))

    def test_the_api_error_in_the_record_still_decides(self) -> None:
        self.exit_code = 1

        def runner(argv, **kwargs):
            os.write(kwargs["stderr"], b"Error: noise\n")
            return self.headless(api_error("authentication_failed"))(argv, **kwargs)

        self.assertEqual(
            self.deliver(runner),
            WR.Delivery("failed", "resume", code=WR.REPLY_AUTH_FAILED, note="resume-exit-1"),
        )

    def test_a_resume_with_no_pipe_to_read_has_not_run_and_is_tried_again(self) -> None:
        with mock.patch.object(WR, "ChildStderr", side_effect=OSError("no descriptors")):
            result = self.deliver()
        self.assertEqual(
            (result.outcome, result.code), ("failed", "resume-capture-OSError")
        )
        self.assertEqual(self.runs, [])

    def test_every_ending_closes_the_pipe(self) -> None:
        fds = []

        def ends(exc):
            def runner(argv, **kwargs):
                fds.append(kwargs["stderr"])
                raise exc

            return runner

        for exc, code in (
            (CW.subprocess.TimeoutExpired("claude", 1), "resume-timeout"),
            (FileNotFoundError("claude"), "resume-FileNotFoundError"),
            (RuntimeError("x"), "resume-error-RuntimeError"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.deliver(ends(exc)).code, code)
                with self.assertRaises(OSError):
                    os.fstat(fds[-1])

    def test_a_retry_resumes_on_the_retry_line(self) -> None:
        self.exit_code = 1
        self.assertEqual(self.deliver(self.headless(api_error())).outcome, "failed")
        self.exit_code = 0
        result = self.deliver(self.headless(reply()))
        self.assertEqual(result, WR.Delivery("completed", "resume", ack="confirmed"))
        texts = (CW.wake_text(self.w), CW.retry_text(self.w))
        self.assertEqual(self.sent, [WR.with_turn_limit(t, 900) for t in texts])
        self.assertEqual([run[0][-2] for run in self.runs], ["-p", "-p"])
        self.assertEqual(self.full_prompts(), 1)

    def test_a_retry_may_take_the_other_route(self) -> None:
        # The dedupe is made before the route is chosen, so it holds across routes.
        self.chat(api_error("rate_limit"))
        self.assertEqual(self.deliver().route, "socket")
        self.no_holder()
        result = self.deliver(self.headless(reply()))
        self.assertEqual(result, WR.Delivery("completed", "resume", ack="confirmed"))
        # The socket's turn has no limit to tell;  the resume's has.
        said = WR.with_turn_limit(CW.retry_text(self.w), 900)
        self.assertEqual(self.sent, [CW.wake_text(self.w), said])
        self.assertEqual(self.full_prompts(), 1)

    def test_a_chat_that_ran_the_prompt_is_not_resumed_again(self) -> None:
        write(self.path, user(CW.wake_text(self.w)), reply())
        result = self.deliver(self.headless(reply()))
        self.assertEqual(result.note, WR.ALREADY_IN_CHAT)
        self.assertEqual(self.runs, [])


class RouterRetry(_RouterBase):
    """The retry is the router's ordinary counted one:  no loop of its own."""

    def addressed(self) -> WR.Wake:
        self.registry.rows = [row(SID_A, "AA", "One"), row(SID_B, "BB", "Two")]
        self.registry.letters = {"AA": row(SID_A, "AA", "One")}
        return self.wake("w-1", letter="AA")

    def failed(self, code: str = WR.REPLY_API_ERROR) -> WR.Delivery:
        # A counted failure:  a rate limit waits for its reset instead (AFC-1115).
        return WR.Delivery("failed", "socket", code=code)

    def test_a_reply_failure_is_retried_to_the_same_chat_after_the_backoff(self) -> None:
        self.results = [self.failed(), WR.Delivery("sent", "socket", ack="confirmed")]
        router = self.router()
        router.accept(self.addressed())
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual((saved["failures"], saved["attempts"]), (1, 1))
        self.assertEqual(saved["next_at"], self.clock.now + WR.ROUTER_DEFAULTS["retry_backoff"][0])
        self.assertNotIn("in_flight", saved)
        self.assertFalse((self.state / "done" / "w-1.json").exists())

        self.clock.now += WR.ROUTER_DEFAULTS["retry_backoff"][0]
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_A, "w-1")])
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("delivered", True))
        self.assertEqual(receipt["attempts"], 2)

    def test_a_wake_whose_replies_keep_failing_ends_dead_with_the_code(self) -> None:
        tries = WR.ROUTER_DEFAULTS["max_attempts"]
        self.results = [self.failed(WR.REPLY_API_ERROR) for _ in range(tries)]
        router = self.router()
        router.accept(self.addressed())
        for _ in range(tries):
            self.drain(router)
            self.clock.now += max(WR.ROUTER_DEFAULTS["retry_backoff"])
        self.assertEqual(self.delivered, [(SID_A, "w-1")] * tries)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("dead", False))
        self.assertEqual((receipt["code"], receipt["attempts"]), (WR.REPLY_API_ERROR, tries))
        self.assertFalse(self.pending().exists())

    def test_a_mac_chats_reply_failure_reads_as_an_answer_from_the_route(self) -> None:
        # The Mac's own `wake-deliver` classifies, and its answer crosses as a code.
        crossed = WR.Delivery("failed", "ssh:socket", code=WR.REPLY_RATE_LIMITED)
        self.assertEqual(WR.route_answer(crossed), WR.ROUTE_ANSWERED)


class RouterThroughTheRealLastMile(_Chat):
    """The same boundary with nothing faked between the two:  the router settles
    (`Router._settle`) what Claude's own last mile answers once it has read the chat's record.

    A first reply that is an API error is the one proof that a turn ended before anything ran,
    so it alone is tried again, with the retry line and never the prompt.  A turn that may have
    run is final:  a `refused` is never retried, whatever time passes."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [row(SID_A, "AA", "One")]
        self.registry.letters = {"AA": row(SID_A, "AA", "One")}
        self.w = replace(self.w, letter="AA")
        self.resume = None  # the runner a resume uses, for a chat no process holds
        self.handed: list[WR.Wake] = []  # each wake as the router handed it over, link note and all

    def through(self, target: WR.Target, wake: WR.Wake, host: str = "") -> WR.Delivery:
        self.handed.append(wake)
        return CW.deliver_local(
            self.env,
            self.cfg,
            target.session_id,
            wake,
            runner=self.resume or self.runner,
            sleep=lambda s: None,
        )

    def turns_that_ran(self) -> int:
        """How many of the chat's replies did something:  every reply that is no API error."""
        return sum(
            1
            for record in records(self.path)
            if record.get("type") == "assistant" and record.get("isApiErrorMessage") is not True
        )

    def later(self, router: WR.Router) -> None:
        """Every backoff has passed and the queue was read again."""
        self.clock.now += max(WR.ROUTER_DEFAULTS["retry_backoff"])
        self.drain(router)

    def test_a_reply_that_failed_is_tried_again_and_the_turn_runs_once(self) -> None:
        router = self.router(deliver=self.through)
        # A counted failure:  a rate limit waits for its reset instead (AFC-1115).
        first = self.chat(api_error("overloaded_error"))
        router.accept(self.w)
        self.drain(router)
        self.assertTrue(first.done.wait(timeout=5))
        saved = json.loads(self.pending("w-claude").read_text(encoding="utf-8"))
        self.assertEqual((saved["failures"], saved["attempts"]), (1, 1))
        self.assertNotIn("in_flight", saved)
        self.assertFalse((self.state / "done" / "w-claude.json").exists())
        self.assertEqual(self.turns_that_ran(), 0)

        second = self.chat(reply())
        self.later(router)
        self.assertTrue(second.done.wait(timeout=5))
        receipt = self.done("w-claude")
        self.assertEqual((receipt["status"], receipt["delivered"]), ("delivered", True))
        self.assertEqual(receipt["attempts"], 2)
        # One prompt, one retry line, one turn that ran:  the first usable reply ends it.
        self.assertEqual([wake.wake_id for wake in self.handed], ["w-claude", "w-claude"])
        self.assertEqual(self.sent, [CW.wake_text(self.handed[0]), CW.retry_text(self.w)])
        self.assertEqual((self.full_prompts(), self.turns_that_ran()), (1, 1))
        self.later(router)
        self.assertEqual((len(self.sent), self.turns_that_ran()), (2, 1))

    def test_a_chat_that_carried_on_before_the_retry_ends_delivered_with_nothing_sent(self) -> None:
        router = self.router(deliver=self.through)
        first = self.chat(api_error("overloaded_error"))
        router.accept(self.w)
        self.drain(router)
        self.assertTrue(first.done.wait(timeout=5))
        self.assertFalse((self.state / "done" / "w-claude.json").exists())
        # A person carries on in the chat before the backoff has passed, and the work runs.
        write(self.path, user("carry on, please"), reply("Done: answered the thread."))
        later = self.chat(reply())
        self.later(router)
        self.assertFalse(later.done.wait(timeout=0.2))
        receipt = self.done("w-claude")
        self.assertEqual((receipt["status"], receipt["delivered"]), ("delivered", True))
        self.assertEqual(receipt["attempts"], 2)
        # The prompt once, no retry line, and the one turn that ran is the person's.
        self.assertEqual(self.sent, [CW.wake_text(self.handed[0])])
        self.assertEqual((self.full_prompts(), self.turns_that_ran()), (1, 1))

    def test_replies_that_keep_failing_end_dead_with_the_code_and_one_prompt(self) -> None:
        router = self.router(deliver=self.through)
        tries = WR.ROUTER_DEFAULTS["max_attempts"]
        router.accept(self.w)
        for _ in range(tries):
            inbox = self.chat(api_error("overloaded_error"))
            self.later(router)
            self.assertTrue(inbox.done.wait(timeout=5))
        receipt = self.done("w-claude")
        self.assertEqual((receipt["status"], receipt["delivered"]), ("dead", False))
        self.assertEqual((receipt["code"], receipt["attempts"]), (WR.REPLY_API_ERROR, tries))
        self.assertEqual(self.sent[1:], [CW.retry_text(self.w)] * (tries - 1))
        self.assertEqual((self.full_prompts(), self.turns_that_ran()), (1, 0))

    def test_a_refused_sign_in_is_held_and_its_probe_sends_the_retry_line(self) -> None:
        # AFC-1115:  held, no attempt spent, nothing sent until the probe, which is the retry line.
        router = self.router(deliver=self.through)
        first = self.chat(api_error("authentication_failed"))
        router.accept(self.w)
        self.drain(router)
        self.assertTrue(first.done.wait(timeout=5))
        saved = json.loads(self.pending("w-claude").read_text(encoding="utf-8"))
        self.assertEqual((saved["failures"], saved["held_reason"]), (0, WR.HELD_SIGN_IN))
        self.later(router)  # every counted backoff, still short of the probe:  nothing sent
        self.assertEqual(len(self.sent), 1)
        second = self.chat(reply())
        self.clock.now = saved["next_at"]
        self.drain(router)
        self.assertTrue(second.done.wait(timeout=5))
        self.assertEqual(self.done("w-claude")["status"], "delivered")
        self.assertEqual(self.sent, [CW.wake_text(self.handed[0]), CW.retry_text(self.w)])
        self.assertEqual((self.full_prompts(), self.turns_that_ran()), (1, 1))

    def test_a_turn_that_ran_and_then_failed_is_final(self) -> None:
        # The child exits nonzero after a reply that ran:  partial, so never tried again.
        self.exit_code = 1
        self.resume = self.headless(reply(), api_error("rate_limit"))
        router = self.router(deliver=self.through)
        router.accept(self.w)
        self.drain(router)
        self.later(router)
        receipt = self.done("w-claude")
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", "resume-exit-1"))
        self.assertIsNot(receipt["delivered"], True)
        self.assertEqual((receipt["attempts"], len(self.runs)), (1, 1))
        self.assertEqual((self.full_prompts(), self.turns_that_ran()), (1, 1))

    def test_a_child_that_failed_with_nothing_in_the_record_is_final(self) -> None:
        # Nobody can tell whether it ran:  unknown, so never tried again.
        self.exit_code = 3
        router = self.router(deliver=self.through)
        router.accept(self.w)
        self.drain(router)
        self.later(router)
        receipt = self.done("w-claude")
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", "resume-exit-3"))
        self.assertIsNot(receipt["delivered"], True)
        self.assertEqual((receipt["attempts"], len(self.runs)), (1, 1))


MAC_DEST = "owner-mac-tailnet-alias"
UNREACHABLE = WR.Delivery("unreachable", "ssh", code="ssh-unreachable")
ANSWERED = WR.Delivery("sent", "ssh:socket", ack="confirmed")


class MacRouteDegraded(_RouterBase):
    """A Mac that stops answering leaves the seat healthy and says degraded beside it."""

    def mac_router(self, route_runner=None, **config) -> WR.Router:
        config.setdefault("mac_unreachable_degraded_after", 3)
        router = self.router(route_runner=route_runner, **config)
        router.config["mac_ssh"] = MAC_DEST
        return router

    def seat(self, router: WR.Router) -> dict:
        status, answer = WR.Seats([router]).seat_health("CLAUDE")
        self.assertEqual((status, answer["healthy"]), (200, True), "never unhealthy for this")
        return answer

    def unreachable(self, router: WR.Router, times: int, note: str = "") -> None:
        for _ in range(times):
            router._route_answered(replace(UNREACHABLE, note=note))

    def test_health_says_degraded_after_that_many_unreachable_answers_in_a_row(self) -> None:
        router = self.mac_router()
        self.assertNotIn("degraded", self.seat(router))
        self.unreachable(router, 2)
        answer = self.seat(router)
        self.assertEqual(answer["mac_route_answer"], {"last": "unreachable", "in_a_row": 2})
        self.assertNotIn("degraded", answer)
        self.assertNotIn("degraded_reason", answer)
        self.unreachable(router, 1)
        answer = self.seat(router)
        self.assertEqual(
            (answer["degraded"], answer["degraded_reason"]), (True, WR.MAC_ROUTE_DEGRADED)
        )
        self.assertEqual(answer["degraded_reason"], "mac-route-unreachable")
        self.assertEqual(answer["mac_route_answer"], {"last": "unreachable", "in_a_row": 3})
        # Health needs no key:  nothing here names the Mac, a time or a wake.
        self.assertNotIn(MAC_DEST, json.dumps(answer))

    def test_the_whole_health_names_the_degraded_seats_and_stays_healthy(self) -> None:
        router = self.mac_router()
        state = Path(self.tmp) / "zc-state"
        state.mkdir(mode=0o700)
        platform = WR.Platform(
            seat="ZC",
            platform="zcode",
            mention="ZCode",
            target_re=CW.SESSION_RE,
            deliver=self.fake_deliver,
        )
        other = WR.Router(
            platform, self.router_env(), self.config(), state, self.key_source, clock=self.clock
        )
        seats = WR.Seats([router, other])
        status, every = seats.health()
        self.assertEqual((status, every["healthy"]), (200, True))
        self.assertNotIn("degraded", every)
        self.unreachable(router, 3)
        status, every = seats.health()
        self.assertEqual((status, every["healthy"], every["degraded"]), (200, True, ["CLAUDE"]))
        self.assertIs(every["seats"]["CLAUDE"]["degraded"], True)
        self.assertNotIn("degraded", every["seats"]["ZC"])
        # Another seat's route is its own:  its answers are counted apart.
        for _ in range(3):
            other._route_answered(UNREACHABLE)
        other.config["mac_ssh"] = MAC_DEST
        self.assertEqual(seats.health()[1]["degraded"], ["CLAUDE", "ZC"])

    def test_the_next_answer_that_is_not_unreachable_clears_it(self) -> None:
        cleared_by = (
            ANSWERED,
            WR.Delivery("failed", "ssh", code="ssh-preflight-exit-126"),
            WR.Delivery("refused", "ssh", code="ssh-timeout"),
            WR.Delivery("failed", "ssh:socket", code=WR.REPLY_RATE_LIMITED),
        )
        for delivery in cleared_by:
            with self.subTest(delivery=delivery):
                router = self.mac_router()
                self.unreachable(router, 4)
                self.assertIs(self.seat(router)["degraded"], True)
                router._route_answered(delivery)
                self.assertNotIn("degraded", self.seat(router))
                # And it takes the whole count again to come back.
                self.unreachable(router, 2)
                self.assertNotIn("degraded", self.seat(router))
                self.unreachable(router, 1)
                self.assertIs(self.seat(router)["degraded"], True)

    def test_a_delivery_on_this_host_neither_sets_nor_clears_it(self) -> None:
        router = self.mac_router()
        local = (
            WR.Delivery("completed", "resume", ack="confirmed"),
            WR.Delivery("sent", "socket", ack="confirmed"),
            WR.Delivery("unreachable", code=WR.HELD_FOR_REVIEW),
            WR.Delivery("refused", "", code="no-ssh-destination"),
        )
        for delivery in local * 3:
            router._route_answered(delivery)
        self.assertNotIn("degraded", self.seat(router))
        self.unreachable(router, 3)
        for delivery in local:
            router._route_answered(delivery)
        self.assertIs(self.seat(router)["degraded"], True)

    def test_the_count_is_the_setting_and_a_bad_one_is_the_default(self) -> None:
        self.assertEqual(WR.ROUTER_DEFAULTS["mac_unreachable_degraded_after"], 3)
        once = self.mac_router(mac_unreachable_degraded_after=1)
        self.unreachable(once, 1)
        self.assertIs(self.seat(once)["degraded"], True)
        for bad in (0, -1, None, "2", 2.0, True):
            with self.subTest(bad=bad):
                router = self.mac_router(mac_unreachable_degraded_after=bad)
                self.unreachable(router, 2)
                self.assertNotIn("degraded", self.seat(router))
                self.unreachable(router, 1)
                self.assertIs(self.seat(router)["degraded"], True)

    def test_a_changed_setting_is_read_at_the_next_health(self) -> None:
        router = self.mac_router(mac_unreachable_degraded_after=5)
        self.unreachable(router, 3)
        self.assertNotIn("degraded", self.seat(router))
        router.config["mac_unreachable_degraded_after"] = 2
        self.assertIs(self.seat(router)["degraded"], True)

    def test_why_is_one_word_of_the_closed_list_and_only_while_unreachable(self) -> None:
        router = self.mac_router()
        self.unreachable(router, 1, note="key-refused")
        self.assertEqual(
            self.seat(router)["mac_route_answer"],
            {"last": "unreachable", "in_a_row": 1, "why": "key-refused"},
        )
        # Anything that is not one of the words is dropped, never repeated.
        for note in ("Permission denied (publickey).", MAC_DEST, "resume-exit-1", ""):
            self.unreachable(router, 1, note=note)
            self.assertNotIn("why", self.seat(router)["mac_route_answer"], note)
        self.unreachable(router, 1, note="host-key-refused")
        router._route_answered(ANSWERED)
        self.assertEqual(self.seat(router)["mac_route_answer"], {"last": "answered", "in_a_row": 1})
        # A note on an answer that is not `unreachable` is not a why.
        router._route_answered(replace(ANSWERED, note="key-refused"))
        self.assertNotIn("why", self.seat(router)["mac_route_answer"])

    def probe(self, returncode: int, stderr: str = "", stdout: str = ""):
        return lambda *argv, **kwargs: SimpleNamespace(
            returncode=returncode, stdout=stdout, stderr=stderr
        )

    def test_a_gate_check_that_reaches_the_mac_clears_it_and_starts_the_count_again(self) -> None:
        # Review of PR 3241, finding 7:  one more unreachable answer used to bring it straight back.
        for reached in sorted(WR.ROUTE_CHECK_REACHED):
            with self.subTest(reached=reached):
                runners = {
                    CW.CHECK_GATED: self.probe(CW.GATE_REFUSED, CW.GATE_REFUSED_LINE),
                    CW.CHECK_UNRESTRICTED: self.probe(0, stdout=CW.GATE_PROBE + "\n"),
                    CW.CHECK_OTHER_COMMAND: self.probe(CW.GATE_REFUSED, "another command"),
                }
                router = self.mac_router(route_runner=runners[reached])
                self.unreachable(router, 3)
                self.assertIs(self.seat(router)["degraded"], True)
                status, answer = router.route_check()
                self.assertEqual((status, answer["check"]["answer"]), (200, reached))
                after = self.seat(router)
                self.assertNotIn("degraded", after)
                # The last delivery's word is still said;  the count starts again from the check.
                self.assertEqual(after["mac_route_answer"], {"last": "unreachable", "in_a_row": 0})
                self.unreachable(router, 1)
                answer = self.seat(router)
                self.assertNotIn("degraded", answer)
                self.assertEqual(answer["mac_route_answer"], {"last": "unreachable", "in_a_row": 1})
                self.unreachable(router, 1)
                self.assertNotIn("degraded", self.seat(router))
                self.unreachable(router, 1)
                self.assertIs(self.seat(router)["degraded"], True)

    def test_a_gate_check_leaves_a_run_of_other_answers_as_it_was(self) -> None:
        router = self.mac_router(route_runner=self.probe(CW.GATE_REFUSED, CW.GATE_REFUSED_LINE))
        for _ in range(2):
            router._route_answered(ANSWERED)
        router.route_check()
        self.assertEqual(self.seat(router)["mac_route_answer"], {"last": "answered", "in_a_row": 2})

    def test_a_gate_check_that_did_not_reach_the_mac_leaves_it(self) -> None:
        answers = {
            CW.CHECK_KEY_REFUSED: self.probe(255, "x@y: Permission denied (publickey)."),
            CW.CHECK_UNREACHABLE: self.probe(255, "ssh: connect to host y port 22: timed out"),
            CW.CHECK_FAILED: self.probe(1),
        }
        for want, runner in answers.items():
            with self.subTest(want=want):
                router = self.mac_router(route_runner=runner)
                self.unreachable(router, 3)
                self.assertEqual(router.route_check()[1]["check"]["answer"], want)
                self.assertIs(self.seat(router)["degraded"], True)

    def test_the_words_two_modules_share_are_kept_in_step(self) -> None:
        self.assertEqual(
            WR.ROUTE_CHECK_REACHED,
            {CW.CHECK_GATED, CW.CHECK_UNRESTRICTED, CW.CHECK_OTHER_COMMAND},
        )
        self.assertLess(WR.ROUTE_CHECK_REACHED, set(CW.ROUTE_CHECKS))
        self.assertEqual(
            WR.ROUTE_UNREACHABLE_WHYS, {word for _phrase, word in CW.SSH_FAILURE_PHRASES}
        )
        for word in WR.ROUTE_UNREACHABLE_WHYS:
            self.assertEqual(CW._short(word), word)

    def test_a_wake_for_a_mac_chat_that_cannot_be_reached_degrades_through_the_router(self) -> None:
        mac = row(SID_A, "AA", "Mac chat", host="mac")
        self.registry.rows = [mac]
        self.registry.letters = {"AA": mac}
        self.results = [replace(UNREACHABLE, note="key-refused") for _ in range(3)]
        router = self.mac_router()
        router.accept(self.wake("w-mac", letter="AA"))
        for _ in range(3):
            self.drain(router)
            self.clock.now += WR.ROUTER_DEFAULTS["unreachable_retry_seconds"]
        answer = self.seat(router)
        self.assertEqual((answer["degraded"], answer["degraded_reason"]), (True, WR.MAC_ROUTE_DEGRADED))
        self.assertEqual(answer["mac_route_answer"]["why"], "key-refused")
        # The wake is not failed for it:  it waits, with its pick, and spends no attempt.
        saved = json.loads(self.pending("w-mac").read_text(encoding="utf-8"))
        self.assertEqual((saved["waiting_code"], saved["failures"]), ("ssh-unreachable", 0))
        self.assertFalse((self.state / "done" / "w-mac.json").exists())


class SshFailureWord(_ClaudeBase):
    """Why ssh could not get through:  one word, from ssh's own fixed phrases."""

    LINES = {
        "u@mac: Permission denied (publickey,password,keyboard-interactive).": "key-refused",
        "Received disconnect from 192.0.2.1 port 22:2: Too many authentication failures": (
            "key-refused"
        ),
        "Host key verification failed.": "host-key-refused",
        "ssh: connect to host mac port 22: Connection refused": "connection-refused",
        "ssh: connect to host mac port 22: Connection timed out": "connection-timed-out",
        "ssh: connect to host mac port 22: Operation timed out": "connection-timed-out",
        "ssh: connect to host mac port 22: No route to host": "no-route",
        "ssh: connect to host mac port 22: Network is unreachable": "no-route",
        "ssh: Could not resolve hostname mac: Name or service not known": "name-unresolved",
        "Connection closed by 192.0.2.1 port 22": "connection-closed",
        "kex_exchange_identification: read: Connection reset by peer": "connection-closed",
    }

    def test_each_phrase_has_its_word(self) -> None:
        for line, word in self.LINES.items():
            self.assertEqual(CW.ssh_failure_word(line + "\n"), word, line)
        self.assertEqual({w for w in self.LINES.values()}, set(WR.ROUTE_UNREACHABLE_WHYS))

    def test_anything_else_is_no_word(self) -> None:
        for text in ("", None, 0, 7, "ssh: something new went wrong", "permission DENIED", "\n"):
            self.assertEqual(CW.ssh_failure_word(text), "", repr(text))

    def mac_delivery(self, returncode: int, stderr: str) -> WR.Delivery:
        target = WR.Target(session_id=SID_A, letter="AA", host="mac", generation=1)

        def runner(argv, **kwargs):
            self.runs.append((argv, kwargs))
            return SimpleNamespace(returncode=returncode, stdout="", stderr=stderr)

        cfg = {**self.cfg, "mac_ssh": MAC_DEST}
        delivery, answer, started = CW._remote(
            self.env, cfg, target, self.w, {"wake_id": self.w.wake_id}, platform="claude",
            runner=runner,
        )
        self.assertEqual((answer, started), (None, False), "nothing ran on the Mac")
        return delivery

    def test_the_preflight_keeps_the_outcome_and_the_code_and_adds_the_word(self) -> None:
        for line, word in self.LINES.items():
            with self.subTest(word=word, line=line):
                self.runs.clear()
                delivery = self.mac_delivery(255, line + "\n")
                self.assertEqual(
                    delivery, WR.Delivery("unreachable", "ssh", code="ssh-unreachable", note=word)
                )
                self.assertEqual(WR.route_answer(delivery), WR.ROUTE_UNREACHABLE)
                self.assertEqual(len(self.runs), 1, "the preflight alone:  no command was sent")
                for field in (delivery.code, delivery.note, delivery.route):
                    self.assertNotIn("mac", field.replace("mac-route", ""))

    def test_a_line_it_does_not_know_adds_nothing(self) -> None:
        delivery = self.mac_delivery(255, "ssh: an error nobody listed, on %s\n" % MAC_DEST)
        self.assertEqual(delivery, UNREACHABLE)

    def test_the_word_is_read_only_for_sshs_own_exit(self) -> None:
        # 126 is the gate's refusal, not ssh's:  its stderr is not ssh's line.
        delivery = self.mac_delivery(126, "Permission denied\n")
        self.assertEqual(delivery, WR.Delivery("failed", "ssh", code="ssh-preflight-exit-126"))

    def test_the_gate_check_reads_the_same_word(self) -> None:
        def check(returncode: int, stderr: str) -> str:
            proc = SimpleNamespace(returncode=returncode, stdout="", stderr=stderr)
            return CW.gate_check(MAC_DEST, runner=lambda *a, **k: proc)["answer"]

        self.assertEqual(check(255, "u@mac: Permission denied (publickey)."), CW.CHECK_KEY_REFUSED)
        self.assertEqual(
            check(255, "Received disconnect: Too many authentication failures"),
            CW.CHECK_KEY_REFUSED,
        )
        # Every other reason ssh gives stays `unreachable` to the check, as before.
        for line, word in self.LINES.items():
            if word != CW.CHECK_KEY_REFUSED:
                self.assertEqual(check(255, line), CW.CHECK_UNREACHABLE, line)


class HeadOfLine(_RouterBase):
    """A Mac that does not answer holds up its own chat's wakes and nobody else's."""

    def setUp(self) -> None:
        super().setUp()
        self.mac = row(SID_A, "AA", "Mac chat", host="mac")
        self.server = row(SID_B, "BB", "Server chat")
        self.registry.rows = [self.mac, self.server]
        self.registry.letters = {"AA": self.mac, "BB": self.server}
        self.mac_up = False

    def deliver(self, target: WR.Target, wake: WR.Wake, host: str = "") -> WR.Delivery:
        self.delivered.append((target.session_id, wake.wake_id))
        if target.session_id == SID_A and not self.mac_up:
            return replace(UNREACHABLE, note="connection-timed-out")
        route = "ssh:socket" if target.session_id == SID_A else "resume"
        return WR.Delivery("completed", route, ack="confirmed")

    def saved(self, wake_id: str) -> dict:
        return json.loads(self.pending(wake_id).read_text(encoding="utf-8"))

    def test_a_server_chat_behind_an_unreachable_mac_head_is_still_delivered(self) -> None:
        router = self.router(deliver=self.deliver, mac_unreachable_degraded_after=1)
        router.config["mac_ssh"] = MAC_DEST
        # The Mac chat's wake came first, then another for it, then the server chat's, in a
        # different topic and matched on its own.
        router.accept(self.wake("w-mac-1", letter="AA", topic="AFC-1 mac work"))
        self.clock.now += 1
        router.accept(self.wake("w-mac-2", letter="AA", topic="AFC-1 mac work"))
        self.clock.now += 1
        router.accept(self.wake("w-server", letter="BB", topic="AFC-2 server work"))
        self.drain(router)

        self.assertEqual(self.delivered, [(SID_A, "w-mac-1"), (SID_B, "w-server")])
        receipt = self.done("w-server")
        self.assertEqual(
            (receipt["status"], receipt["delivered"], receipt["session_id"]),
            ("delivered", True, SID_B),
        )
        # The head waits with its pick, not failed and not released to another chat.
        head = self.saved("w-mac-1")
        self.assertEqual((head["waiting_code"], head["failures"]), ("ssh-unreachable", 0))
        self.assertEqual(head["pick"]["target"]["session_id"], SID_A)
        self.assertNotIn("in_flight", head)
        # The wake behind it for the same chat is the only one held up:  untried, in its place.
        behind = self.saved("w-mac-2")
        self.assertEqual((behind["attempts"], behind["failures"]), (0, 0))
        for wake_id in ("w-mac-1", "w-mac-2"):
            self.assertFalse((self.state / "done" / (wake_id + ".json")).exists())
        # And health says the Mac route is why, while the seat stays healthy.
        status, health = WR.Seats([router]).seat_health("CLAUDE")
        self.assertEqual((status, health["healthy"], health["degraded"]), (200, True, True))

        # More server wakes keep flowing while the Mac stays away.
        self.clock.now += 1
        router.accept(self.wake("w-server-2", letter="BB", topic="AFC-2 server work"))
        self.drain(router)
        self.assertEqual(self.done("w-server-2")["status"], "delivered")
        self.assertEqual(self.delivered[-1], (SID_B, "w-server-2"))

        # The Mac comes back:  its wakes go in the order they came, each once.
        self.mac_up = True
        self.clock.now += WR.ROUTER_DEFAULTS["unreachable_retry_seconds"]
        self.drain(router)
        self.assertEqual(self.delivered[-2:], [(SID_A, "w-mac-1"), (SID_A, "w-mac-2")])
        self.assertEqual(
            [self.done(w)["status"] for w in ("w-mac-1", "w-mac-2")], ["delivered", "delivered"]
        )
        self.assertNotIn("degraded", WR.Seats([router]).seat_health("CLAUDE")[1])

    def test_an_unaddressed_wake_for_the_server_chat_is_not_held_up_either(self) -> None:
        # The server wake is matched by its own topic's issue, not by a letter.
        self.server["issues"] = [issue("AFC-2")]
        router = self.router(deliver=self.deliver)
        router.accept(self.wake("w-mac-1", letter="AA", topic="AFC-1 mac work"))
        self.clock.now += 1
        router.accept(self.wake("w-server", topic="AFC-2 server work"))
        self.drain(router)
        self.assertEqual(self.done("w-server")["session_id"], SID_B)
        self.assertEqual(self.saved("w-mac-1")["waiting_code"], "ssh-unreachable")


class _TwoHosts(_Chat):
    """A router on the server with Claude's own last mile (`make_deliver`), nothing faked
    between the two:  an open chat on the server (Claude AA, which the socket reaches) and a chat
    on another host (Claude BB).  Every child process the last mile starts goes through
    `child`, so a test can say exactly what ran."""

    FAR = "mac"

    def setUp(self) -> None:
        super().setUp()
        self.near = row(SID_A, "AA", "Server chat", issues=[issue("AFC-2")])
        self.far = row(SID_B, "BB", "Far chat", host=self.FAR)
        self.registry.rows = [self.far, self.near]
        self.registry.letters = {"BB": self.far}
        self.cfg["local_host"] = "server"
        self.cfg["mac_ssh"] = MAC_DEST
        self.children: list[list[str]] = []
        self.far_wake = replace(self.w, wake_id="w-far", letter="BB", topic="AFC-1 far work")
        self.near_wake = replace(self.w, wake_id="w-near", topic="AFC-2 server work")

    def child(self, argv, **kwargs):
        """ssh as it answers when nothing does:  its own exit status and its own line.  No
        other child is expected, because the server chat is open and takes its wake by socket."""
        self.children.append(list(argv))
        if argv[0] != "ssh":
            raise AssertionError("an unexpected child process: %r" % argv[0])
        line = "ssh: connect to host 192.0.2.1 port 22: Connection timed out\r\n"
        return SimpleNamespace(returncode=CW.SSH_UNREACHABLE, stdout="", stderr=line)

    def two_host_router(self, **config) -> WR.Router:
        last_mile = CW.make_deliver(self.env, self.cfg, runner=self.child, sleep=lambda s: None)
        router = self.router(deliver=last_mile, **config)
        router.config["mac_ssh"] = MAC_DEST
        return router

    def saved(self, wake_id: str) -> dict:
        return json.loads(self.pending(wake_id).read_text(encoding="utf-8"))

    def near_wake_went_once(self) -> None:
        """The server chat's wake reached it under its own id, once, matched on its own."""
        receipt = self.done("w-near")
        self.assertEqual(
            (receipt["status"], receipt["delivered"], receipt["session_id"], receipt["wake_id"]),
            ("delivered", True, SID_A, "w-near"),
        )
        self.assertEqual(
            (receipt["picked"], receipt["route"], receipt["attempts"]), ("linear-issue", "socket", 1)
        )
        self.assertEqual(len(self.sent), 1)
        self.assertIn("w-near", self.sent[0])
        self.assertNotIn("w-far", self.sent[0])
        self.assertEqual(self.full_prompts(), 1)


class ServerWakeBehindARealPreflight(_TwoHosts):
    """An unreachable Mac's wake first, then a healthy server chat's on another topic.

    The Mac's wake waits with its pick, tried again only by the preflight, which runs nothing
    on the Mac.  The server chat's wake goes under its own id meanwhile, once."""

    def test_the_server_wake_goes_and_the_mac_wake_waits_on_the_preflight_alone(self) -> None:
        router = self.two_host_router(mac_unreachable_degraded_after=1)
        inbox = self.chat(reply())
        router.accept(self.far_wake)
        self.clock.now += 1
        router.accept(self.near_wake)
        self.drain(router)
        self.assertTrue(inbox.done.wait(timeout=5))

        # ssh was asked one thing, the preflight, and the wake itself never left this host.
        preflight = CW._ssh_to(MAC_DEST) + [CW.PREFLIGHT_COMMAND]
        self.assertEqual(self.children, [preflight])
        head = self.saved("w-far")
        self.assertEqual((head["waiting_code"], head["failures"]), ("ssh-unreachable", 0))
        self.assertEqual(head["pick"]["target"]["session_id"], SID_B)
        self.assertNotIn("in_flight", head)
        self.assertEqual(head.get("rejected_targets", []), [])  # its chat was not given up
        self.assertFalse((self.state / "done" / "w-far.json").exists())
        self.near_wake_went_once()
        # Health says why the Mac's wake waits, in ssh's own word, and the seat stays healthy.
        status, health = WR.Seats([router]).seat_health("CLAUDE")
        self.assertEqual((status, health["healthy"], health["degraded"]), (200, True, True))
        self.assertEqual(
            router.route_answer_health(),
            {"last": WR.ROUTE_UNREACHABLE, "in_a_row": 1, "why": "connection-timed-out"},
        )

        # Every later try is that same question, and the server chat is told nothing again.
        for tries in (2, 3):
            self.clock.now += WR.ROUTER_DEFAULTS["unreachable_retry_seconds"]
            self.drain(router)
            self.assertEqual(self.children, [preflight] * tries)
        head = self.saved("w-far")
        self.assertEqual((head["waiting_code"], head["failures"]), ("ssh-unreachable", 0))
        self.assertEqual(head["pick"]["target"]["session_id"], SID_B)
        self.near_wake_went_once()


class NoWayToAnAwsChat(_TwoHosts):
    """A chat on AWS is one Claude's last mile has no way to, from the Mac or from the server.
    A cloud chat is not one of these:  Claude has a cloud route (`deliver_cloud`).

    Its refusal is `unknown-host` before anything runs, and a plain `refused` is final:  the
    router never tries it again, whatever time passes."""

    FAR = "aws"

    def test_the_last_mile_refuses_it_on_the_mac_and_on_the_server_and_touches_nothing(self) -> None:
        inbox = self.chat(reply())  # a chat of the same id is open on this very host
        for local in ("mac", "server"):
            self.cfg["local_host"] = local
            last_mile = CW.make_deliver(self.env, self.cfg, runner=self.child, sleep=lambda s: None)
            for far in ("aws", ""):
                for host in ("", local):  # as the router hands its own host over, and without it
                    with self.subTest(local=local, far=far, host=host):
                        answered = last_mile(WR.Target(SID_A, host=far), self.w, host)
                        self.assertEqual(answered, WR.Delivery("refused", code="unknown-host"))
        self.assertFalse(inbox.done.wait(timeout=0.2))
        self.assertEqual((self.sent, self.children), ([], []))
        self.assertIn("unknown-host", WR.NEVER_RAN & CW.NEVER_RAN)

    def test_what_a_take_asks_is_what_the_last_mile_answers(self) -> None:
        # `has_route` (the take's question) against the delivery itself, for every host a row
        # can name:  the two may not come apart.  Here Claude's real last mile answers;  every
        # platform's rule is held to the same in test_cloud_thread_wakes.EveryPlatformsWaysOut.
        for local in ("server", "mac"):
            self.cfg["local_host"] = local
            platform = CW.make_platform(
                self.env, self.cfg, runner=self.child, sleep=lambda s: None
            )
            for chat in ("server", "mac", "cloud", "aws", ""):
                with self.subTest(local=local, chat=chat):
                    answered = platform.deliver(WR.Target(SID_B, host=chat), self.w, local)
                    self.assertIs(
                        answered.code != "unknown-host",
                        WR.has_route(chat, local, platform.cloud_hosts),
                    )

    def test_its_wake_ends_refused_once_and_the_server_chats_wake_still_goes(self) -> None:
        router = self.two_host_router()
        inbox = self.chat(reply())
        router.accept(self.far_wake)
        self.clock.now += 1
        router.accept(self.near_wake)
        self.drain(router)
        self.assertTrue(inbox.done.wait(timeout=5))

        refused = self.done("w-far")
        self.assertEqual(
            (refused["status"], refused["delivered"], refused["code"], refused["attempts"]),
            ("dead", False, "unknown-host", 1),
        )
        self.assertEqual((refused["session_id"], refused["host"], refused["route"]), (SID_B, "aws", ""))
        self.assertFalse(self.pending("w-far").exists())
        self.near_wake_went_once()
        # Final:  every backoff passes and nothing is tried again, by ssh or by any child.
        self.clock.now += max(WR.ROUTER_DEFAULTS["retry_backoff"])
        self.drain(router)
        self.assertEqual(self.children, [])
        self.near_wake_went_once()
        self.assertNotIn("degraded", WR.Seats([router]).seat_health("CLAUDE")[1])


if __name__ == "__main__":
    unittest.main()
