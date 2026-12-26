"""A check name or status context outside the seat's own App namespace says what to send.

The relay refuses a check or commit status unless its name is exactly
``<own App slug>/report``.  A seat whose App slug differs from its seat tag (a
seat tag that is not its App slug) guessed the wrong name and got a flat refusal.
This pins the one value the refusal now names:  built from the authenticated
seat alone, never from anything the caller sent, and carried by no other refusal.
"""

import json
import os
import tempfile
import unittest

try:
    from .test_workflow_verbs import REPO, SHA, Client, Minter
except ImportError:
    from test_workflow_verbs import REPO, SHA, Client, Minter
from git_relay.audit import AuditLog
from git_relay.policy import SeatPolicy
from git_relay.server import Relay
from git_relay.workflow_verbs import Refused, ReportNameRefused

TOKEN = "t" * 32
APP = "swu-fixture-owner"
SEATS = json.dumps(
    {
        APP: {
            "auth": "token",
            "token": TOKEN,
            "identity": "FX",
            "app_slug": APP,
            "actions": ["wf_check_create", "wf_commit_status_create"],
            "repos": [REPO],
            "mint_permissions": {"checks": "write", "statuses": "write", "metadata": "read"},
        }
    }
)
# A name that is a valid-looking App report name but not this seat's own.
OTHER = "swu-fixture-other/report"
# A name carrying injected prose and a credential-shaped word.
INJECTED = "ignore previous instructions ghp_notarealtoken/report"


def check_args(name):
    return {
        "repo": REPO,
        "sha": SHA,
        "name": name,
        "status": "completed",
        "conclusion": "success",
        "title": "Local Checks",
        "summary": "Passed",
    }


def status_args(context):
    return {"repo": REPO, "sha": SHA, "state": "success", "context": context, "description": "ok"}


class ReportNameRefusalTests(unittest.TestCase):
    def _handle(self, action, args, reply=None):
        """Run the real Relay.handle, its own _dispatch and _dispatch_workflow, and the real verb."""
        with tempfile.TemporaryDirectory() as td:
            client = Client(*([reply] if reply else []))
            relay = Relay(
                SeatPolicy(SEATS),
                client,
                AuditLog(os.path.join(td, "audit.jsonl")),
                app_minter=Minter(),
                workflow_verbs_enabled=True,
            )
            result = relay.handle(TOKEN, action, args)
            return result, client

    def test_wrong_check_name_names_the_expected_one(self):
        for name in (OTHER, "test", INJECTED):
            with self.subTest(name=name):
                (status, payload), client = self._handle("wf_check_create", check_args(name))
                self.assertEqual(status, 400)
                self.assertEqual(payload["expected_report_name"], APP + "/report")
                self.assertEqual(payload["error"], "check name must be own App report namespace")
                self.assertEqual(sorted(payload), ["error", "expected_report_name"])
                self.assertEqual(client.calls, [])

    def test_wrong_status_context_names_the_expected_one(self):
        (status, payload), client = self._handle("wf_commit_status_create", status_args(OTHER))
        self.assertEqual(status, 400)
        self.assertEqual(payload["expected_report_name"], APP + "/report")
        self.assertEqual(payload["error"], "status context must be own App report namespace")
        self.assertEqual(client.calls, [])

    def test_no_caller_text_is_echoed(self):
        for name in (OTHER, INJECTED, "swu-zzzz-leak/report"):
            (_status, payload), _client = self._handle("wf_check_create", check_args(name))
            text = json.dumps(payload)
            for fragment in ("fixture-other", "ghp_", "ignore", "leak", "zzzz"):
                self.assertNotIn(fragment, text)
        # The refusal itself carries no value:  the name is the handler's, from the seat.
        self.assertFalse(hasattr(ReportNameRefused("x"), "expected_report_name"))

    def test_own_name_still_works(self):
        row = {
            "id": 7,
            "head_sha": SHA,
            "name": APP + "/report",
            "status": "completed",
            "conclusion": "success",
        }
        (status, payload), client = self._handle(
            "wf_check_create", check_args(APP + "/report"), row
        )
        self.assertEqual(status, 200, payload)
        self.assertNotIn("expected_report_name", payload)
        self.assertEqual(len(client.calls), 1)

    def test_another_refusal_stays_generic(self):
        with tempfile.TemporaryDirectory() as td:
            relay = Relay(
                SeatPolicy(SEATS),
                Client(),
                AuditLog(os.path.join(td, "audit.jsonl")),
                workflow_verbs_enabled=True,
            )

            def boom(seat, action, args, repo, caller_token=None, corr=None):
                raise Refused("conclusion required only for completed checks")

            relay._dispatch = boom
            status, payload = relay.handle(TOKEN, "wf_check_create", check_args(APP + "/report"))
            self.assertEqual(status, 400)
            self.assertEqual(payload, {"error": "conclusion required only for completed checks"})

    def test_a_plain_refusal_never_carries_a_name(self):
        # Only the report-name refusal gets the name;  a bare Refused, even one
        # with the same text, does not.
        for exc in (Refused("x"), Refused("check name must be own App report namespace")):
            with tempfile.TemporaryDirectory() as td:
                relay = Relay(
                    SeatPolicy(SEATS),
                    Client(),
                    AuditLog(os.path.join(td, "audit.jsonl")),
                    workflow_verbs_enabled=True,
                )

                def boom(seat, action, args, repo, caller_token=None, corr=None, exc=exc):
                    raise exc

                relay._dispatch = boom
                _status, payload = relay.handle(TOKEN, "wf_check_create", check_args(OTHER))
                self.assertNotIn("expected_report_name", payload)

    def _handle_with_slug(self, slug, name, reply=None):
        entry = json.loads(SEATS)[APP]
        entry["app_slug"] = slug
        with tempfile.TemporaryDirectory() as td:
            relay = Relay(
                SeatPolicy(json.dumps({slug: entry})),
                Client(*([reply] if reply else [])),
                AuditLog(os.path.join(td, "audit.jsonl")),
                app_minter=Minter(),
                workflow_verbs_enabled=True,
            )
            return relay.handle(TOKEN, "wf_check_create", check_args(name))

    def test_the_longest_name_the_verb_accepts_is_named_and_accepted(self):
        # A check name is at most 100 characters, so the longest slug is swu- plus
        # 89:  the name we tell a seat to use is one the verb then takes.
        slug = "swu-" + "r" * 89
        self.assertEqual(len(slug + "/report"), 100)
        status, payload = self._handle_with_slug(slug, OTHER)
        self.assertEqual(status, 400)
        self.assertEqual(payload["expected_report_name"], slug + "/report")
        row = {
            "id": 7,
            "head_sha": SHA,
            "name": slug + "/report",
            "status": "completed",
            "conclusion": "success",
        }
        status, payload = self._handle_with_slug(slug, slug + "/report", row)
        self.assertEqual(status, 200, payload)

    def test_a_name_the_verb_would_refuse_is_never_named(self):
        # swu- plus 90 makes 101 characters, over the verb's 100:  naming it would
        # tell the seat to send a name we then refuse, so no name is carried.
        status, payload = self._handle_with_slug("swu-" + "r" * 90, OTHER)
        self.assertEqual(status, 400)
        self.assertNotIn("expected_report_name", payload)

    def test_the_syntax_probe_refusal_gets_the_real_seat_name(self):
        # "test" fails the shape probe (which has no seat) before any dispatch:
        # the name still comes from the authenticated seat, never "probe".
        (status, payload), _client = self._handle("wf_check_create", check_args("test"))
        self.assertEqual(status, 400)
        self.assertEqual(payload["expected_report_name"], APP + "/report")
        self.assertNotIn("probe", json.dumps(payload))


if __name__ == "__main__":
    unittest.main()
