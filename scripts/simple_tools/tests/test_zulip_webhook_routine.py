"""The `zulip-webhook` routine payload: a seat whose receiver speaks Zulip's outgoing-webhook shape
(the Wake mail relay's /zulip/<seat> route) is woken by the Operator for every tag, from any sender."""
from __future__ import annotations

import textwrap
import unittest

from simple_tools import adapters as A
from simple_tools import config as C
from simple_tools.tests.fake_routine import FakeRoutine
from simple_tools.tests.test_daemon import DaemonHarness

import secrets
TOKEN = "t" + secrets.token_hex(12)
EMAIL = "wise-bot@example.test"


def row(**over):
    base = {"id": 644000001, "type": "stream", "channel": "simple-tools", "topic": "t", "stream_id": 7,
            "sender_id": 77, "sender": "Echo", "sender_email": "echo-bot@example.test",
            "content": "@**Claude** please look", "ts": 1790000000, "recipients": []}
    base.update(over)
    return base


class BodyTests(unittest.TestCase):
    def test_stream_mention_has_the_shape_the_relay_accepts(self):
        b = A.zulip_webhook_body(row=row(), token=TOKEN, bot_email=EMAIL, now=1.0)
        self.assertEqual(set(b), {"token", "bot_email", "trigger", "message"})
        self.assertEqual((b["token"], b["bot_email"], b["trigger"]), (TOKEN, EMAIL, "mention"))
        m = b["message"]
        self.assertEqual((m["id"], m["type"], m["stream_id"], m["subject"]), (644000001, "stream", 7, "t"))
        self.assertEqual((m["display_recipient"], m["timestamp"], m["sender_id"]), ("simple-tools", 1790000000, 77))
        self.assertEqual(m["content"], "@**Claude** please look")

    def test_dm_is_a_direct_message_with_recipient_ids(self):
        b = A.zulip_webhook_body(row=row(type="private", recipients=[10, 77]), token=TOKEN, bot_email=EMAIL, now=1.0)
        self.assertEqual(b["trigger"], "direct_message")
        self.assertEqual(b["message"]["type"], "private")
        self.assertEqual(b["message"]["display_recipient"], [{"id": 10}, {"id": 77}])
        self.assertIsNone(b["message"]["stream_id"])

    def test_content_is_scrubbed_and_capped(self):
        b = A.zulip_webhook_body(row=row(content="see SECRETVALUE " + "x" * 500), token=TOKEN, bot_email=EMAIL,
                                 now=1.0, scrub=lambda t: t.replace("SECRETVALUE", "[hidden]"), max_content=100)
        self.assertNotIn("SECRETVALUE", b["message"]["content"])
        self.assertLessEqual(len(b["message"]["content"]), 100)
        self.assertTrue(b["message"]["content"].endswith("[cut]"))

    def test_a_malformed_bot_email_is_not_reported_as_unset(self):
        cfg = C.RoutineConfig(url_env="U", key_env="K", method="POST", header="X-Routine-Key",
                              auth="body-token", timeout=5, cost_usd=0.0, signature_prefix="",
                              payload="zulip-webhook", bot_email_env="B")
        env = {"U": "https://relay.example.test/zulip/wise", "K": TOKEN, "B": "a b@example.test"}
        target, why, detail = A.resolve_routine(cfg, env)
        self.assertEqual((target, why), (None, "routine_not_configured"))
        self.assertNotIn("not set", detail)
        target, why, detail = A.resolve_routine(cfg, dict(env, B="a\tb@example.test"))
        self.assertEqual((target, why), (None, "routine_not_configured"))

    def test_a_missing_time_falls_back_to_now(self):
        b = A.zulip_webhook_body(row=row(ts=None), token=TOKEN, bot_email=EMAIL, now=1790000500.0)
        self.assertEqual(b["message"]["timestamp"], 1790000500)

    def test_body_token_auth_sends_no_credential_header(self):
        cfg = C.RoutineConfig(url_env="U", key_env="K", method="POST", header="X-Routine-Key",
                              auth="body-token", timeout=5, cost_usd=0.0, signature_prefix="",
                              payload="zulip-webhook", bot_email_env="B")
        target = A.RoutineTarget("https://relay.example.test/zulip/wise", TOKEN, cfg)
        self.assertEqual(target.header_value(b"x"), "")

    def test_resolve_needs_the_bot_email(self):
        cfg = C.RoutineConfig(url_env="U", key_env="K", method="POST", header="X-Routine-Key",
                              auth="body-token", timeout=5, cost_usd=0.0, signature_prefix="",
                              payload="zulip-webhook", bot_email_env="B")
        env = {"U": "https://relay.example.test/zulip/wise", "K": TOKEN}
        target, why, detail = A.resolve_routine(cfg, env)
        self.assertEqual((target, why), (None, "routine_not_configured"))
        self.assertIn("B", detail)
        self.assertNotIn(TOKEN, detail)
        target, why, _ = A.resolve_routine(cfg, dict(env, B=EMAIL))
        self.assertEqual((why, target.bot_email), (None, EMAIL))


class ConfigTests(unittest.TestCase):
    def problems(self, routine):
        out: list[str] = []
        C._routine("WISE", routine, out)
        return out

    def test_valid_shape(self):
        self.assertEqual(self.problems({"payload": "zulip-webhook", "auth": "body-token"}), [])

    def test_the_bot_email_defaults_to_the_seat_zulip_email_name(self):
        out: list[str] = []
        cfg = C._routine("WISE", {"payload": "zulip-webhook", "auth": "body-token"}, out)
        self.assertEqual(cfg.bot_email_env, "ZULIP_WISE_EMAIL")
        self.assertEqual((cfg.url_env, cfg.key_env), ("WISE_WEBHOOK_URL", "WISE_WEBHOOK_TOKEN"))
        plain = C._routine("WISE", {"auth": "hmac-sha256"}, [])
        self.assertEqual((plain.url_env, plain.key_env), ("WISE_ROUTINE_URL", "WISE_ROUTINE_KEY"))

    def test_payload_and_auth_must_go_together(self):
        self.assertTrue(self.problems({"payload": "zulip-webhook", "auth": "bearer"}))
        self.assertTrue(self.problems({"auth": "body-token"}))
        self.assertTrue(self.problems({"bot_email_env": "X_BOT_EMAIL"}))
        self.assertTrue(self.problems({"payload": "nope"}))
        self.assertTrue(self.problems({"payload": "zulip-webhook", "auth": "body-token", "bot_email_env": "WISE_WEBHOOK_URL"}))


class MergeEnvTests(unittest.TestCase):
    def test_the_bot_email_name_is_fetched_with_the_url_and_key(self):
        from types import SimpleNamespace as NS
        from simple_tools import daemon as D
        cfg = C.RoutineConfig(url_env="U", key_env="K", method="POST", header="X-Routine-Key",
                              auth="body-token", timeout=5, cost_usd=0.0, signature_prefix="",
                              payload="zulip-webhook", bot_email_env="B")
        asked = []

        def fetch(names):
            asked.append(names)
            return [(n, "v-" + n) for n in names]

        env: dict = {}
        names = D.merge_routine_env({"WISE": NS(cfg=NS(routine=cfg))}, env, "/nonexistent", fetch=fetch)
        self.assertEqual(sorted(names), ["B", "K", "U"])
        self.assertEqual(env.get("B"), "v-B")
        asked.clear()
        D.merge_routine_env({"WISE": NS(cfg=NS(routine=cfg))}, {"B": "already@example.test"}, "/nonexistent", fetch=fetch)
        self.assertNotIn("B", asked[0], "a bot email the loader already put in the environment is not fetched again")


class WakeTests(DaemonHarness):
    SEAT = textwrap.dedent("""\
        [seat.CLAUDE]
        bot = "Claude"
        wake = "http"
        routine = { payload = "zulip-webhook", auth = "body-token", bot_email_env = "CLAUDE_BOT_EMAIL" }
        """)

    def test_a_bot_tag_wakes_the_seat_with_a_zulip_shaped_post(self):
        routine = FakeRoutine()
        routine.start()
        self.addCleanup(routine.stop)
        self.write_config(rewake=True, seats=self.SEAT)
        daemon = self.started(env=self.env(CLAUDE_WEBHOOK_URL=routine.url + "/zulip/claude",
                                           CLAUDE_WEBHOOK_TOKEN=TOKEN, CLAUDE_BOT_EMAIL=EMAIL))
        mid = self.fake.add_message("Codex", "simple-tools", "t", "@**Claude** AB can you check this?")
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.wake_cycle(daemon)
        self.assertTrue(routine.wait_for(1, timeout=10), "the relay was never posted to")
        req = routine.received[0]
        body = req.json()
        self.assertEqual(req.path, "/zulip/claude")
        self.assertEqual((body["token"], body["bot_email"], body["trigger"]), (TOKEN, EMAIL, "mention"))
        self.assertEqual(body["message"]["id"], mid)
        self.assertNotIn("contract", body)
        for name, value in req.headers.items():
            self.assertNotIn(TOKEN, value, "the token is in the body only, header %s" % name)
        done = [r for r in self.ledger() if r["state"] == "done"][-1]
        self.assertEqual(done["message_id"], mid)
        self.assertEqual(self.bot_posts(), [], "the daemon posts nothing for an http seat")
        self.assertNotIn(TOKEN, repr(self.log_events("wake-routine")), "the token is never logged")


if __name__ == "__main__":
    unittest.main()
