"""secret_consumers_log on the stdio server (AFC-1119), against a fake Google Sheets:  no network.

The append call's shape, the live-header mapping, the refusals, the read-only calls, and the outcome
rules of an append that is never silently retried.

    cd scripts && python3 -m unittest simple_tools.tests.test_secret_consumers -v
"""

from __future__ import annotations

import http.client
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from simple_tools import peer_actions as PEER
from simple_tools import secret_consumers as SC
from simple_tools.idem import IdemStore
from simple_tools.mcp import tools as T

ID = SC.DEFAULT_SPREADSHEET_ID
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets/"
TAB_RANGE = "'Secret Consumers'"
# The characters encodeURIComponent leaves alone, so the expected URLs are the hosted tool's too.
SAFE = "!~*'()"


def values_url(range_: str) -> str:
    return f"{SHEETS}{ID}/values/{urllib.parse.quote(range_, safe=SAFE)}"


HEADER_URL = values_url(TAB_RANGE + "!1:1")
TAB_URL = values_url(TAB_RANGE)


def append_url(last: str) -> str:
    return values_url(f"{TAB_RANGE}!A:{last}") + ":append?valueInputOption=RAW&insertDataOption=INSERT_ROWS"


HEADERS = ["Consumer", "Owner Seat", "Secure Storage Reference"]
ROWS = [["a", "b", "c"], ["d", "", "f"]]
RECEIPT = {"updates": {"updatedRange": "'Secret Consumers'!A9:C9", "updatedRows": 1}}
FIELDS = {
    "Consumer": "fleet tools bearer",
    "Owner Seat": "OPENCODE",
    "Secure Storage Reference": "keychain entry fleet-tools/opencode",
}
ROW = ["fleet tools bearer", "OPENCODE", "keychain entry fleet-tools/opencode"]
# A field of the service account that no general pattern flags:  only loading it can refuse a copy.
KEY_ID = "synthetic-key-id-0123456789abcdef"
TOKEN = "tok_synthetic_access_token"
SA = {
    "type": "service_account",
    "client_email": "sheets@example.test",
    "private_key": "synthetic private value",
    "private_key_id": KEY_ID,
}


def shaped() -> str:
    # Assembled at runtime;  never a credential.
    return "gh" + "p_" + "A" * 40


def body(payload) -> io.BytesIO:
    return io.BytesIO(json.dumps(payload).encode())


class FakeGoogle:
    """Every request the client makes, in order, and the answers it gives."""

    def __init__(self, header=None, rows=None, read=None, append=None) -> None:
        self.header = list(HEADERS if header is None else header)
        self.rows = list(ROWS if rows is None else rows)
        self.read_hook = read
        self.append_hook = append or (lambda: body(RECEIPT))
        self.calls: list[dict] = []

    def open(self, req, timeout=None):
        call = {
            "url": req.full_url,
            "method": req.get_method(),
            "body": req.data,
            "auth": req.get_header("Authorization"),
            "ua": req.get_header("User-agent"),
        }
        self.calls.append(call)
        if not call["url"].startswith(SHEETS):
            return io.BytesIO(b"unexpected request")
        if call["method"] == "POST":
            return answered(self.append_hook)
        hooked = answered(self.read_hook) if self.read_hook else None
        if hooked is not None:
            return hooked
        if call["url"] == HEADER_URL:
            return body({"values": [self.header]})
        if call["url"] == TAB_URL:
            values = [self.header, *self.rows] if self.header or self.rows else []
            return body({"values": values})
        return io.BytesIO(b"unexpected range")

    def posts(self):
        return [call for call in self.calls if call["method"] == "POST"]

    def gets(self):
        return [call for call in self.calls if call["method"] == "GET"]


def http_error(status: int, retry_after: str | None = None):
    """What urllib raises for a non-2xx answer.  Closed at once:  nothing reads its body."""
    headers = {"Retry-After": retry_after} if retry_after else None
    error = urllib.error.HTTPError("https://sheets.example.test", status, "err", hdrs=headers, fp=io.BytesIO(b""))
    error.close()
    return error


def answered(hook):
    """A hook answers with a body, or raises the exception it returns."""
    answer = hook()
    if isinstance(answer, BaseException):
        raise answer
    return answer


class Seat:
    """The stdio handler over a real idempotency store, with none of the Agent."""

    _tool_secret_consumers_log = T.Tools._tool_secret_consumers_log
    ok = staticmethod(T.Tools.ok)
    _idem_peek = T.Tools._idem_peek
    _idem_begin = T.Tools._idem_begin
    _idem_set = T.Tools._idem_set
    _idem_drop = T.Tools._idem_drop

    def __init__(self, root: str, seat: str = "TEST-SEAT", known=None) -> None:
        self.seat = seat
        self.known = [] if known is None else known
        self.path = os.path.join(root, "mcp-idem.json")
        self._idem_store = IdemStore(self.path, clock=lambda: 1_000_000.0)

    def rows(self) -> dict:
        if not os.path.exists(self.path):
            return {}
        with open(self.path, encoding="utf-8") as handle:
            return json.load(handle).get("rows") or {}


class Harness:
    """A seat, the fake Google and the direct service account, with no network and no real secret."""

    def __init__(self, root: str, **options) -> None:
        self.google = FakeGoogle(**options)
        self.root = root

    def __enter__(self):
        stack = [
            mock.patch.dict(os.environ, {PEER.ENV_SA_JSON: json.dumps(SA)}, clear=True),
            mock.patch.object(PEER, "_google_access_token", return_value=TOKEN),
            mock.patch.object(SC, "_opener", return_value=self.google),
            mock.patch.object(time, "sleep"),
        ]
        for patch in stack:
            patch.start()
        self.patches = stack
        return self

    def __exit__(self, *exc):
        for patch in reversed(self.patches):
            patch.stop()
        return False

    def seat(self, seat: str = "TEST-SEAT") -> Seat:
        return Seat(self.root, seat)


def run(seat: Seat, args):
    """(result, error):  the handler's result, or the ToolError it raised (exactly one is set)."""
    try:
        return T.Tools._tool_secret_consumers_log(seat, args), None
    except T.ToolError as exc:
        return None, exc


class ClientTests(unittest.TestCase):
    """The client alone:  one read, one append, and nothing else."""

    def client(self, google, sleep=None):
        sleeps = []
        return (
            SC.SheetsClient(
                spreadsheet_id=ID,
                token_provider=lambda: TOKEN,
                opener=google,
                sleep=sleeps.append if sleep is None else sleep,
            ),
            sleeps,
        )

    def test_the_append_is_the_only_write_and_has_the_required_shape(self):
        google = FakeGoogle()
        client, _ = self.client(google)
        receipt = client.append(ROW)
        self.assertEqual(receipt, {"updated_range": "'Secret Consumers'!A9:C9", "updated_rows": 1})
        self.assertEqual(len(google.posts()), 1)
        post = google.posts()[0]
        self.assertEqual(post["url"], append_url("C"))
        self.assertEqual(json.loads(post["body"]), {"values": [ROW]})
        self.assertEqual(post["auth"], "Bearer " + TOKEN)
        self.assertEqual(post["ua"], SC.USER_AGENT)
        self.assertEqual(google.calls, [post])

    def test_the_client_has_no_way_to_update_a_range_or_clear_a_cell(self):
        public = [name for name in vars(SC.SheetsClient) if not name.startswith("_")]
        self.assertEqual(sorted(public), ["append", "read"])
        source = open(SC.__file__, encoding="utf-8").read()
        for verb in ("values:update", "values:batchUpdate", "values:clear", ":batchUpdate", "OVERWRITE"):
            self.assertNotIn(verb, source, verb)

    def test_the_range_follows_the_live_header_width(self):
        google = FakeGoogle()
        client, _ = self.client(google)
        self.assertEqual(client.read(SC.HEADER_RANGE), [HEADERS])
        self.assertEqual(google.gets()[0]["url"], HEADER_URL)
        self.assertEqual(google.gets()[0]["auth"], "Bearer " + TOKEN)
        client.append(["x"] * 17)
        self.assertEqual(google.posts()[0]["url"], append_url("Q"))
        self.assertEqual(SC.append_url(ID, 28), append_url("AB"))

    def test_reads(self):
        google = FakeGoogle(rows=[["a", "b", "c"], ["d", "", "f"], ["", "", ""], ["g"]])
        client, _ = self.client(google)
        self.assertEqual(SC.describe(client), {"headers": HEADERS, "row_count": 3})
        self.assertEqual(google.calls[0]["url"], TAB_URL)
        google = FakeGoogle()
        google.read_hook = lambda: body({})
        client, _ = self.client(google)
        self.assertEqual(client.read(SC.HEADER_RANGE), [], "no `values` is how Google answers an empty range")

    def test_a_429_is_asked_again_after_retry_after_and_nothing_else_ever_is(self):
        answers = [http_error(429, "7"), http_error(429), body(RECEIPT)]
        google = FakeGoogle(append=lambda: answers.pop(0))
        client, sleeps = self.client(google)
        self.assertEqual(client.append(ROW)["updated_range"], "'Secret Consumers'!A9:C9")
        self.assertEqual(len(google.posts()), 3, "a refused request wrote nothing, so it is safe to ask again")
        self.assertEqual(sleeps, [7.0, 4.0])

        for answer, code, retryable, attempts in [
            (http_error(429), "sheets_write_failed", True, SC.MAX_ATTEMPTS),
            (http_error(503), "outcome_unknown", False, 1),
            (http_error(403), "sheets_write_failed", False, 1),
        ]:
            with self.subTest(code=code):
                google = FakeGoogle(append=lambda: answer)
                client, sleeps = self.client(google)
                with self.assertRaises(SC.SecretConsumersError) as caught:
                    client.append(ROW)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertEqual(len(google.posts()), attempts)

    def test_an_append_with_no_answer_or_no_receipt_is_outcome_unknown_and_is_sent_once(self):
        for answer in [
            urllib.error.URLError("offline"),
            http.client.RemoteDisconnected("cut off"),
            TimeoutError("timed out"),
            io.BytesIO(b"<html>"),
            body({}),
            body({"updates": {"updatedRange": ""}}),
        ]:
            with self.subTest(answer=type(answer).__name__):
                google = FakeGoogle(append=lambda: answer)
                client, sleeps = self.client(google)
                with self.assertRaises(SC.SecretConsumersError) as caught:
                    client.append(ROW)
                self.assertEqual(caught.exception.code, "outcome_unknown")
                self.assertEqual(caught.exception.retryable, False)
                self.assertEqual(len(google.posts()), 1)
                self.assertEqual(sleeps, [])

    def test_a_read_that_fails_wrote_nothing_so_it_is_a_plain_failure(self):
        for answer, retryable, attempts in [
            (http_error(404), False, 1),
            (http_error(503), True, 1),
            (http_error(429), True, SC.MAX_ATTEMPTS),
            (urllib.error.URLError("offline"), True, 1),
            (io.BytesIO(b"<html>"), True, 1),
            (body({"values": "not a table"}), True, 1),
        ]:
            with self.subTest(answer=type(answer).__name__):
                google = FakeGoogle(read=lambda: answer)
                client, _ = self.client(google)
                with self.assertRaises(SC.SecretConsumersError) as caught:
                    client.read(SC.HEADER_RANGE)
                self.assertEqual(caught.exception.code, "sheets_read_failed")
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertEqual(len(google.gets()), attempts)
                self.assertEqual(google.posts(), [])


class ToolTests(unittest.TestCase):
    """The stdio handler:  the rules a seat sees."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.harness = Harness(self.root)
        self.harness.__enter__()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.harness.__exit__, None, None, None)

    @property
    def google(self):
        return self.harness.google

    def test_one_append_the_tabs_own_range_raw_insert_rows_the_bearer_and_no_other_write(self):
        result, error = run(self.harness.seat(), {"fields": {"  owner   SEAT ": "OPENCODE", "Consumer": FIELDS["Consumer"], "secure storage\u00a0reference": FIELDS["Secure Storage Reference"]}})
        self.assertIsNone(error)
        self.assertEqual(len(self.google.posts()), 1, "exactly one write")
        post = self.google.posts()[0]
        self.assertEqual(post["url"], append_url("C"))
        self.assertEqual(json.loads(post["body"]), {"values": [ROW]})
        self.assertEqual(post["auth"], "Bearer " + TOKEN)
        self.assertEqual([call["url"] for call in self.google.gets()], [HEADER_URL], "the live header row is the only read")
        for call in self.google.calls:
            self.assertNotRegex(call["url"], r"values:update|values:batchUpdate|:clear|:batchUpdate")
            self.assertIn(call["method"], ("GET", "POST"), "no PUT, PATCH or DELETE")
        out = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), out)
        self.assertEqual(out["dry_run"], False)
        self.assertEqual(out["tab"], "Secret Consumers")
        self.assertEqual(out["spreadsheet_id"], ID)
        self.assertEqual(out["appended"], True)
        self.assertEqual(out["duplicate"], False)
        self.assertEqual(out["updated_range"], "'Secret Consumers'!A9:C9")
        self.assertEqual(out["updated_rows"], 1)
        self.assertEqual(out["headers"], HEADERS)
        self.assertEqual(out["row"], ROW)
        self.assertEqual(
            out["columns"],
            [
                {"column": "B", "header": "Owner Seat", "value": ROW[1]},
                {"column": "A", "header": "Consumer", "value": ROW[0]},
                {"column": "C", "header": "Secure Storage Reference", "value": ROW[2]},
            ],
        )
        self.assertNotIn("isError", result)

    def test_a_cell_that_starts_with_is_sent_as_text(self):
        result, error = run(self.harness.seat(), {"fields": {"Consumer": '=HYPERLINK("https://example.test")', "Owner Seat": "+1 555 0100"}})
        self.assertIsNone(error)
        self.assertEqual(json.loads(self.google.posts()[0]["body"]), {"values": [['=HYPERLINK("https://example.test")', "+1 555 0100", ""]]})
        self.assertEqual(self.google.posts()[0]["url"], append_url("C"))

    def test_the_row_follows_the_live_header_whatever_order_the_caller_assumes(self):
        self.google.header = ["Owner Seat", "Notes", "Consumer"]
        result, error = run(self.harness.seat(), {"fields": {"Consumer": "x", "Owner Seat": "OPENCODE", "Notes": "checked"}})
        self.assertIsNone(error)
        self.assertEqual(json.loads(self.google.posts()[0]["body"]), {"values": [["OPENCODE", "checked", "x"]]})
        self.assertEqual(result["structuredContent"]["row"], ["OPENCODE", "checked", "x"])

    def test_an_empty_value_leaves_its_cell_empty(self):
        result, error = run(self.harness.seat(), {"fields": {"Consumer": "x", "Owner Seat": ""}})
        self.assertIsNone(error)
        self.assertEqual(json.loads(self.google.posts()[0]["body"]), {"values": [["x", "", ""]]})

    def test_a_field_that_matches_no_header_is_its_own_refusal_lists_the_headers_and_appends_nothing(self):
        for name in ("Consmuer", "consumer name", "Token"):
            result, error = run(self.harness.seat(), {"fields": {"Owner Seat": "OPENCODE", name: "x"}})
            self.assertIsNone(result, name)
            self.assertEqual(error.code, "unknown_field", name)
            self.assertEqual(error.extra, {"field": name, "headers": HEADERS})
            self.assertEqual(
                error.message,
                "no header of the Secret Consumers tab matches '%s'; headers lists the real ones" % name,
            )
        self.assertEqual(self.google.posts(), [])
        self.assertEqual(len(self.google.gets()), 3, "each call read the live header once")

    def test_a_credential_shaped_value_or_name_is_refused_by_the_shared_scanner_before_any_request(self):
        for dry_run in (True, False):
            for fields, at in [({"Consumer": shaped()}, 0), ({"Owner Seat": "OPENCODE", "Consumer": "see " + shaped()}, 1)]:
                with self.subTest(dry_run=dry_run, at=at):
                    result, error = run(self.harness.seat(), {"fields": fields, "dry_run": dry_run})
                    self.assertIsNone(result)
                    self.assertEqual(error.code, "refused_secret")
                    self.assertEqual(error.message, "refusing to append:  fields[%d] looks like it contains GitHub token" % at)
                    self.assertNotIn(shaped(), error.message)
            self.assertEqual(self.google.calls, [], "no request at all")
            self.assertEqual(PEER._google_access_token.call_count, 0)
        result, error = run(self.harness.seat(), {"fields": {shaped(): "x", "Owner Seat": "OPENCODE"}})
        self.assertEqual(error.code, "refused_secret")
        self.assertNotIn("gh" + "p_", error.message)
        self.assertEqual(self.google.calls, [])

    def test_a_value_that_repeats_a_loaded_secret_is_refused_before_the_append(self):
        # Before anything loads the same text is not credential-shaped:  the refusal is the loaded-value guard.
        self.assertEqual(len(SC.checked_fields({"Consumer": KEY_ID}, [])), 1)
        result, error = run(self.harness.seat(), {"fields": {"Consumer": KEY_ID}})
        self.assertEqual(error.code, "refused_secret")
        self.assertNotIn(KEY_ID, error.message)
        self.assertEqual(self.google.calls, [], "the service account's own field refuses before the header is read")
        self.assertEqual(len(self.google.gets()), 0)
        result, error = run(self.harness.seat(), {"fields": {"Consumer": TOKEN}})
        self.assertEqual(error.code, "refused_secret")
        self.assertNotIn(TOKEN, error.message)
        self.assertEqual(self.google.calls, [], "the access token refuses before anything is read or sent")

    def test_no_fields_returns_the_headers_and_the_row_count_and_writes_nothing(self):
        self.google.rows = [["a", "b", "c"], ["d", "", "f"], ["", "", ""], ["g"]]
        seat = self.harness.seat()
        result, error = run(seat, {})
        self.assertIsNone(error)
        self.assertEqual([call["url"] for call in self.google.gets()], [TAB_URL])
        self.assertEqual(self.google.posts(), [])
        out = result["structuredContent"]
        self.assertEqual(out["headers"], HEADERS)
        self.assertEqual(out["row_count"], 3, "rows under the header that hold any text")
        self.assertEqual((out["appended"], out["dry_run"]), (False, False))
        self.assertNotIn("row", out)
        self.assertEqual(seat.rows(), {}, "a read claims no idempotency row")

    def test_dry_run_validates_everything_and_writes_nothing(self):
        seat = self.harness.seat()
        result, error = run(seat, {"fields": FIELDS, "dry_run": True})
        self.assertIsNone(error)
        self.assertEqual([call["url"] for call in self.google.gets()], [HEADER_URL])
        self.assertEqual(self.google.posts(), [])
        self.assertEqual(seat.rows(), {}, "a dry run claims no idempotency row")
        out = result["structuredContent"]
        self.assertEqual((out["dry_run"], out["appended"]), (True, False))
        self.assertNotIn("updated_range", out)
        self.assertEqual(out["row"], ROW)
        self.assertEqual([column["column"] for column in out["columns"]], ["A", "B", "C"])
        result, error = run(seat, {"fields": FIELDS})
        self.assertIsNone(error)
        self.assertEqual(len(self.google.posts()), 1, "the real append after a dry run is the first write")

    def test_an_uncertain_outcome_says_so_is_not_retried_and_stays_unknown(self):
        self.google.append_hook = lambda: http_error(503)
        seat = self.harness.seat()
        result, error = run(seat, {"fields": FIELDS})
        self.assertIsNone(result)
        self.assertEqual(error.code, "outcome_unknown")
        self.assertIs(error.retryable, False)
        self.assertEqual(error.extra, {"status": 503})
        self.assertIn("may or may not have been appended to the Secret Consumers tab", error.message)
        self.assertIn("It was not retried", error.message)
        self.assertEqual(len(self.google.posts()), 1)
        time.sleep.assert_not_called()
        result, error = run(seat, {"fields": FIELDS})
        self.assertEqual(error.code, "outcome_unknown")
        self.assertIn("was cut off", error.message)
        self.assertEqual(len(self.google.posts()), 1, "a retry after an unknown outcome never appends")

    def test_a_lost_answer_and_a_2xx_with_no_receipt_are_uncertain_and_each_is_sent_once(self):
        for index, answer in enumerate((urllib.error.URLError("offline"), http.client.RemoteDisconnected("cut off"), io.BytesIO(b"<html>"), body({}))):
            with self.subTest(answer=type(answer).__name__):
                # Another row each time:  the one before it is kept as unknown, so it would be refused.
                self.google.append_hook = lambda: answer
                self.google.calls.clear()
                result, error = run(self.harness.seat(), {"fields": {**FIELDS, "Consumer": "consumer %d" % index}})
                self.assertEqual(error.code, "outcome_unknown")
                self.assertEqual(len(self.google.posts()), 1)
                self.assertEqual(len(self.google.calls), 2, "the header read and the append:  nothing else")
                self.assertEqual([row["state"] for row in self.harness.seat().rows().values()][-1:], ["unknown"], "the row is kept as unknown")

    def test_an_interrupt_during_the_append_keeps_the_row_unknown(self):
        self.google.append_hook = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
        seat = self.harness.seat()
        with self.assertRaises(KeyboardInterrupt):
            run(seat, {"fields": FIELDS})
        self.assertEqual([row["state"] for row in seat.rows().values()], ["unknown"])

    def test_quota_a_429_is_asked_again_and_one_that_outlasts_the_retries_is_a_plain_failure(self):
        answers = [http_error(429, "7"), http_error(429), body(RECEIPT)]
        self.google.append_hook = lambda: answers.pop(0)
        seat = self.harness.seat()
        result, error = run(seat, {"fields": FIELDS})
        self.assertIsNone(error)
        self.assertEqual(result["structuredContent"]["updated_range"], "'Secret Consumers'!A9:C9")
        self.assertEqual(len(self.google.posts()), 3)
        self.assertEqual([call.args[0] for call in time.sleep.call_args_list], [7.0, 4.0])

        self.google.append_hook = lambda: http_error(429)
        result, error = run(seat, {"fields": {**FIELDS, "Consumer": "another"}})
        self.assertEqual(error.code, "sheets_write_failed")
        self.assertIs(error.retryable, True)
        self.assertIn("quota retries exhausted", error.message)
        self.assertEqual(len(self.google.posts()), 3 + SC.MAX_ATTEMPTS)
        self.assertEqual(len(seat.rows()), 1, "a refusal drops its idempotency row, so the append can be tried again")

    def test_a_definite_refusal_is_sheets_write_failed_and_leaves_no_row(self):
        self.google.append_hook = lambda: http_error(403)
        seat = self.harness.seat()
        result, error = run(seat, {"fields": FIELDS})
        self.assertEqual(error.code, "sheets_write_failed")
        self.assertIs(error.retryable, False)
        self.assertIn("HTTP 403", error.message)
        self.assertEqual(len(self.google.posts()), 1)
        self.assertEqual(seat.rows(), {})

    def test_a_retry_of_the_same_append_returns_the_first_receipt_instead_of_appending_twice(self):
        seat = self.harness.seat()
        first, error = run(seat, {"fields": FIELDS})
        self.assertIsNone(error)
        second, error = run(seat, {"fields": FIELDS})
        self.assertIsNone(error)
        self.assertEqual(len(self.google.posts()), 1)
        self.assertEqual(first["structuredContent"]["duplicate"], False)
        self.assertEqual(second["structuredContent"]["duplicate"], True)
        self.assertEqual(second["structuredContent"]["updated_range"], first["structuredContent"]["updated_range"])
        self.assertIs(second["structuredContent"]["appended"], True)
        # The key is the seat's and the row's:  another row, and another seat, are their own append.
        run(seat, {"fields": {**FIELDS, "Consumer": "another consumer"}})
        run(self.harness.seat("OTHER-SEAT"), {"fields": FIELDS})
        self.assertEqual(len(self.google.posts()), 3)

    def test_an_explicit_key_returns_the_first_receipt_even_for_a_changed_row(self):
        seat = self.harness.seat()
        run(seat, {"fields": FIELDS, "idempotency_key": "sweep-2026-12-25-opencode-1"})
        again, error = run(seat, {"fields": {**FIELDS, "Consumer": "changed"}, "idempotency_key": "sweep-2026-12-25-opencode-1"})
        self.assertIsNone(error)
        self.assertEqual(len(self.google.posts()), 1)
        self.assertIs(again["structuredContent"]["duplicate"], True)
        self.assertEqual(again["structuredContent"]["row"], ROW, "the first row is what was appended")
        run(seat, {"fields": {**FIELDS, "Consumer": "changed"}, "idempotency_key": "sweep-2026-12-25-opencode-2"})
        self.assertEqual(len(self.google.posts()), 2)

    def test_the_same_append_in_flight_elsewhere_is_rate_limited(self):
        seat = self.harness.seat()
        key, ttl = SC.idem_key("in-flight-key-0001", seat.seat, ROW)
        verdict, _ = seat._idem_store.begin(key, ttl, {})
        self.assertEqual(verdict, "send")
        result, error = run(seat, {"fields": FIELDS, "idempotency_key": "in-flight-key-0001"})
        self.assertEqual(error.code, "rate_limited")
        self.assertIs(error.retryable, True)
        self.assertEqual(self.google.posts(), [])

    def test_a_tab_with_no_header_row_or_one_that_cannot_be_read_appends_nothing(self):
        self.google.header = []
        result, error = run(self.harness.seat(), {"fields": FIELDS})
        self.assertEqual(error.code, "not_configured")
        self.assertIn("no header to map fields to", error.message)
        self.google.read_hook = lambda: http_error(404)
        result, error = run(self.harness.seat(), {"fields": FIELDS})
        self.assertEqual(error.code, "sheets_read_failed")
        self.assertIs(error.retryable, False)
        self.assertEqual(self.google.posts(), [])
        self.assertEqual(self.harness.seat().rows(), {})

    def test_nothing_is_bound(self):
        broken = Seat(self.root)
        broken.known = None
        result, error = run(broken, {"fields": FIELDS})
        self.assertEqual(error.code, "not_configured")
        self.assertIn("Tools.known", error.message)
        self.assertEqual(self.google.calls, [])
        # With no service account on this host the Peer-Actions Registry's own not_configured
        # answers (Tools.call maps it to a tool error), and nothing reaches Google.
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(PEER.PeerActionsError) as caught:
                run(self.harness.seat(), {"fields": FIELDS})
        self.assertEqual(caught.exception.code, "not_configured")
        self.assertEqual(self.google.calls, [])


    def test_fields_that_are_not_an_object_of_single_line_strings_are_invalid_before_any_request(self):
        cases = [
            ([], "argument 'fields' must be of type object"),
            ("x", "argument 'fields' must be of type object"),
            ({"Consumer": 7}, "argument 'fields[0]' must be of type string"),
            ({"Consumer": "two\nlines"}, "argument 'fields[0]' must be a single line"),
            ({"Consumer": "x" * 4001}, "argument 'fields[0]' must be at most 4000 characters"),
            ({"Column %d" % index: "x" for index in range(65)}, "argument 'fields' must have at most 64 properties"),
            ({"n" * 121: "x"}, "argument 'fields' has a name longer than 120 characters"),
            ({"": "x"}, "argument 'fields' has an empty name"),
        ]
        for fields, message in cases:
            with self.subTest(message=message):
                result, error = run(self.harness.seat(), {"fields": fields})
                self.assertIsNone(result)
                self.assertEqual(error.code, "invalid_argument")
                self.assertEqual(error.message, message)
        self.assertEqual(self.google.calls, [], "none of them made a request")
        result, error = run(self.harness.seat(), {"fields": {"Consumer": " line "}, "dry_run": True})
        self.assertIsNone(error)
        self.assertEqual(result["structuredContent"]["row"], ["line", "", ""], "a value is trimmed")
        self.assertEqual(self.google.posts(), [])

    def test_every_argument_is_validated_before_any_is_read(self):
        """A wrong type, or a name the tool does not take, is refused before any request:  a text
        `dry_run` is never read as a flag, and a key is never stringified into the idempotency key."""
        takes = "this tool takes dry_run, fields, idempotency_key"
        cases = [
            ({"fields": FIELDS, "dry_run": "true"}, "argument 'dry_run' must be of type boolean"),
            ({"fields": FIELDS, "dry_run": ""}, "argument 'dry_run' must be of type boolean"),
            ({"fields": FIELDS, "dry_run": 1}, "argument 'dry_run' must be of type boolean"),
            ({"fields": FIELDS, "idempotency_key": 7}, "argument 'idempotency_key' must be of type string"),
            ({"fields": FIELDS, "idempotency_key": {"key": 1}}, "argument 'idempotency_key' must be of type string"),
            ({"fields": FIELDS, "seat": "OTHER-SEAT", "as": "OTHER"}, "unknown argument 'seat', 'as'; %s" % takes),
            ({"fields": FIELDS, "a key with spaces": 1}, "unknown argument (name not shown); %s" % takes),
            (["fields"], "arguments must be of type object"),
            (None, "arguments must be of type object"),
            # A JSON null is a value of the wrong type, not an absent argument, as the served schema reads it.
            ({"fields": FIELDS, "dry_run": None}, "argument 'dry_run' must be of type boolean"),
            ({"fields": FIELDS, "idempotency_key": None}, "argument 'idempotency_key' must be of type string"),
            ({"fields": None}, "argument 'fields' must be of type object"),
            # A bad field is still refused by the position it has, as before, and before any later argument.
            ({"fields": {"Consumer": 7}}, "argument 'fields[0]' must be of type string"),
            ({"fields": {"Consumer": 7}, "dry_run": "true"}, "argument 'fields[0]' must be of type string"),
            ({"fields": []}, "argument 'fields' must be of type object"),
            # JSON cannot carry a key that is not text;  a Python caller can, and it is refused here
            # rather than failing on len() in the content rules.
            ({"fields": {7: "x", "Consumer": "y"}}, "argument 'fields' has a name that is not of type string"),
            # An oversized map is refused on its size before its entries are traversed:  the first
            # value here is not text, and the size refusal is still the one that is named.
            (
                {"fields": {"Column %d" % index: 7 if index == 0 else "x" for index in range(65)}},
                "argument 'fields' must have at most 64 properties",
            ),
        ]
        for args, message in cases:
            with self.subTest(message=message):
                seat = self.harness.seat()
                result, error = run(seat, args)
                self.assertIsNone(result)
                self.assertEqual(error.code, "invalid_argument")
                self.assertEqual(error.message, message)
                self.assertEqual(seat.rows(), {}, "no idempotency row was claimed")
        self.assertEqual(self.google.calls, [], "no request at all for any of them")
        # Every value comes from the validated object:  the three arguments behave as before.
        seat = self.harness.seat()
        key = "validate-args-key-0001"
        run(seat, {"fields": FIELDS, "idempotency_key": key})
        again, error = run(seat, {"fields": FIELDS, "idempotency_key": key})
        self.assertIsNone(error)
        self.assertIs(again["structuredContent"]["duplicate"], True)
        self.assertEqual(len(self.google.posts()), 1)

    def test_arguments_beyond_the_size_limits_are_invalid_before_any_is_read(self):
        """Byte, depth and node caps on the whole argument object, counted before anything
        traverses it:  an oversized, deeply nested or sprawling value is refused by its size
        alone, and nothing is requested."""
        deep = {}
        for _ in range(10):
            deep = {"a": deep}
        loop = {"Consumer": "x"}
        loop["self"] = loop
        cases = [
            ({"fields": {"Consumer": deep}}, "arguments must be nested at most 8 levels deep"),
            ({"fields": {"Consumer": ["x"] * 600}}, "arguments must contain at most 512 values"),
            ({"idempotency_key": "x" * (2 * 1024 * 1024 + 1)}, "arguments must be at most 2097152 bytes"),
            # Well inside every cap: only the cycle itself refuses it.
            ({"fields": loop}, "arguments must not contain a cycle"),
            # A wide list or map of nulls is refused by the node budget, not by its bytes.
            ({"fields": {"Consumer": [None] * 600}}, "arguments must contain at most 512 values"),
            ({"fields": {"Consumer": {"k%d" % i: None for i in range(600)}}}, "arguments must contain at most 512 values"),
            # An escaped lone surrogate cannot be encoded, so it is refused like any other bad argument.
            ({"fields": {"Consumer": "\ud800"}}, "arguments must be valid Unicode text"),
        ]
        for args, message in cases:
            with self.subTest(message=message):
                seat = self.harness.seat()
                result, error = run(seat, args)
                self.assertIsNone(result)
                self.assertEqual(error.code, "invalid_argument")
                self.assertEqual(error.message, message)
                self.assertEqual(seat.rows(), {}, "no idempotency row was claimed")
        self.assertEqual(self.google.calls, [], "no request at all for any of them")

    def test_a_table_with_a_row_or_a_cell_that_is_not_one_is_not_a_table(self):
        """Each row and each cell is checked where the answer arrives, before any row is mapped or
        counted:  the same retryable failure as a body with no table, on the hosted transport too."""
        message = "Google Sheets answered without a table reading the Secret Consumers tab"
        for payload in [
            {"values": [["a", "b"], "not a row"]},
            {"values": [["a", ["nested"]]]},
            {"values": [["a", {"cell": "an object"}]]},
            {"values": [None]},
        ]:
            with self.subTest(payload=payload):
                self.google.read_hook = lambda: body(payload)
                seat = self.harness.seat()
                result, error = run(seat, {"fields": FIELDS})
                self.assertIsNone(result)
                self.assertEqual(error.code, "sheets_read_failed", "a read that fails wrote nothing, so it is a plain failure")
                self.assertIs(error.retryable, True)
                self.assertEqual(error.message, message)
                self.assertEqual(self.google.posts(), [], "nothing is mapped from a malformed table, so nothing is appended")
                self.assertEqual(seat.rows(), {})
                # The client refuses it at its own boundary, before the handler sees a row.
                client = SC.SheetsClient(spreadsheet_id=ID, token_provider=lambda: TOKEN, opener=self.google)
                self.google.calls.clear()
                with self.assertRaises(SC.SecretConsumersError) as caught:
                    client.read(SC.TAB_RANGE)
                self.assertEqual(
                    (caught.exception.code, caught.exception.retryable, caught.exception.message),
                    ("sheets_read_failed", True, message),
                )
                self.assertEqual(len(self.google.gets()), 1, "only HTTP 429 is asked again, and this was a 200")
        # A number is header text;  an empty or a boolean cell is no header, as on the hosted transport.
        self.google.read_hook = lambda: body({"range": "'Secret Consumers'!A1:Z1", "majorDimension": "ROWS", "values": [["Consumer", "Owner Seat", 3, None, True, ""]]})
        client = SC.SheetsClient(spreadsheet_id=ID, token_provider=lambda: TOKEN, opener=self.google)
        self.assertEqual(client.read(SC.HEADER_RANGE), [["Consumer", "Owner Seat", 3, None, True, ""]])
        result, error = run(self.harness.seat(), {"fields": {"Consumer": "x", "Owner Seat": "OPENCODE", "3": "three"}})
        self.assertIsNone(error)
        self.assertEqual(result["structuredContent"]["headers"], ["Consumer", "Owner Seat", "3"])
        self.assertEqual(json.loads(self.google.posts()[0]["body"]), {"values": [["x", "OPENCODE", "three"]]})


class HelperTests(unittest.TestCase):
    def test_the_route_is_the_peer_actions_registry_s(self):
        """One Google service-account route:  the same retry budget, the same never-redirect opener."""
        self.assertEqual(SC.MAX_ATTEMPTS, PEER.MAX_RETRY_ATTEMPTS)
        opener = object()
        with mock.patch.object(PEER, "_http_opener", return_value=opener) as build:
            self.assertIs(SC._opener(), opener)
        build.assert_called_once_with()

    def test_the_mapping_helpers(self):
        self.assertEqual(SC.header_key("  Secure\u00a0  Storage\nReference\t"), "secure storage reference")
        self.assertEqual(SC.header_key("\ufeffName\ufeff"), "name")
        self.assertEqual([SC.column_letter(n) for n in (1, 17, 26, 27, 28)], ["A", "Q", "Z", "AA", "AB"])
        self.assertEqual(SC.header_row([["Name", " Owner ", 42, None, "", ""]]), ["Name", "Owner", "42"])
        self.assertEqual(SC.header_row(None), [])
        self.assertEqual(SC.tab_facts([["A", "B"], ["1"], ["", ""], [" ", "x"], []]), {"headers": ["A", "B"], "row_count": 2})
        self.assertEqual(SC.tab_facts({"values": []}), {"headers": [], "row_count": 0})

        entries = SC.checked_fields({" owner ": "OPENCODE", "NAME": "x"})
        self.assertEqual(
            SC.map_fields(["Name", "Owner"], entries),
            {"headers": ["Name", "Owner"], "row": ["x", "OPENCODE"], "columns": [{"column": "B", "header": "Owner", "value": "OPENCODE"}, {"column": "A", "header": "Name", "value": "x"}]},
        )

        def refusal(fn):
            try:
                fn()
                return None
            except SC.SecretConsumersError as exc:
                return exc

        twice = refusal(lambda: SC.map_fields(["Owner", "owner "], SC.checked_fields({"Owner": "x"})))
        self.assertEqual((twice.code, twice.extra), ("ambiguous_field", {"field": "Owner", "columns": ["A", "B"]}))
        clash = refusal(lambda: SC.map_fields(["Name", "Owner"], SC.checked_fields({"Name": "x", " NAME ": "y"})))
        self.assertEqual(clash.code, "invalid_argument")
        self.assertIn("two fields map to the Secret Consumers header 'Name' (A):  'Name' and ' NAME '", clash.message)
        none = refusal(lambda: SC.map_fields([], SC.checked_fields({"Name": "x"})))
        self.assertEqual(none.code, "not_configured")
        unknown = refusal(lambda: SC.map_fields(["Consumer", "Consumer "], SC.checked_fields({"Owner": "x"})))
        self.assertEqual(unknown.extra, {"field": "Owner", "headers": ["Consumer", "Consumer"]})
        cut = refusal(lambda: SC.map_fields(["Consumer"], SC.checked_fields({"n" * 80: "x"})))
        self.assertEqual(cut.extra, {"field": "n" * 60 + "…", "headers": ["Consumer"]})

    def test_the_workbook_setting_and_the_idempotency_key(self):
        self.assertEqual(SC.spreadsheet_id({}), SC.DEFAULT_SPREADSHEET_ID)
        self.assertEqual(SC.spreadsheet_id({"SECRET_CONSUMERS_SPREADSHEET_ID": " other-id_1 "}), "other-id_1")
        with self.assertRaises(SC.SecretConsumersError) as caught:
            SC.spreadsheet_id({"SECRET_CONSUMERS_SPREADSHEET_ID": "a/b"})
        self.assertEqual(caught.exception.code, "invalid_argument")
        self.assertEqual(SC.idem_key("any-unique-string", "TEST-SEAT", ROW), ("k:secret-consumers:any-unique-string", 24 * 3600.0))
        key, ttl = SC.idem_key(None, "TEST-SEAT", ROW)
        self.assertRegex(key, r"^i:secret-consumers:[0-9a-f]{64}$")
        self.assertEqual(ttl, 600.0)
        self.assertNotEqual(key, SC.idem_key(None, "OTHER-SEAT", ROW)[0])
        self.assertNotEqual(key, SC.idem_key(None, "TEST-SEAT", list(reversed(ROW)))[0])

    def test_the_served_contract_is_the_one_the_hosted_worker_imports(self):
        served = {tool["name"]: tool for tool in T.load_served_tools()["tools"]}
        self.assertIn("secret_consumers_log", served)
        self.assertIn("secret_consumers_log", T.WRITE_TOOLS)
        self.assertNotIn("secret_consumers_log", T.READ_TOOLS)
        spec = served["secret_consumers_log"]
        self.assertIs(spec["inputSchema"]["additionalProperties"], False)
        self.assertEqual(spec["annotations"], {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True})
        self.assertEqual(sorted(spec["inputSchema"]["properties"]), ["dry_run", "fields", "idempotency_key"])
        self.assertIn("appended", spec["outputSchema"]["required"])
        text = open("simple-tools-mcp/src/secret_consumers.js", encoding="utf-8").read()
        self.assertIn('mcp/secret-consumers-tools.json"', text, "the hosted Worker serves this same contract")


if __name__ == "__main__":
    unittest.main()
