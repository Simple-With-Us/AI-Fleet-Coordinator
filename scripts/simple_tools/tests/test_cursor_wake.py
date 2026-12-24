"""Unit tests for Cursor Cloud's shared wake-router adapter (`cursor_wake.py`)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from simple_tools import cursor_chat_transport as CCT
from simple_tools import cursor_wake as CUR
from simple_tools import wake_router as WR
from simple_tools import wake_service as SVC

SID = "bc-12345678-abcd-ef01-2345-6789abcdef01"


class FakeTransport:
    def __init__(self, outcome: str = "accepted", api_key: str = "test-key") -> None:
        self.outcome = outcome
        self.calls: list[tuple[dict[str, str], str]] = []
        self.surfaces = SimpleNamespace(load_api_key=lambda: api_key)

    def send(self, binding: dict[str, str], text: str) -> str:
        self.calls.append((dict(binding), text))
        return self.outcome


class StubSurfaces:
    """In-memory stand-in for the Cursor Cloud API helper surface."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def load_api_key(self) -> str:
        return "test-key"

    def api_request(self, method: str, path: str, _api_key: str, _body=None, timeout=None):  # noqa: ANN001, ANN202
        self.calls.append((method, path))
        if method == "POST":
            return {"run": {"id": "run-1", "agentId": SID}}
        return {"id": SID, "status": "IDLE"}


class CursorWakeTests(unittest.TestCase):
    def wake(self, **over) -> WR.Wake:
        data = {
            "wake_id": "w-cur-1",
            "seat": "CURSOR",
            "message_id": 42,
            "channel": "Work-In-Progress",
            "topic": "Cursor cloud wake test",
            "zulip_link": "https://zulip.example/#narrow/near/42",
            "sender": "Claude",
            "dm": False,
            "letter": "AA",
            "picked": "letter",
            "reason": "letter",
            "link_note": WR.LINK_NOTES["letter"],
        }
        data.update(over)
        return WR.Wake(**data)

    def target(self, **over) -> WR.Target:
        data = {"session_id": SID, "letter": "AA", "host": "cloud", "generation": 2}
        data.update(over)
        return WR.Target(**data)

    def test_builder_registration(self) -> None:
        self.assertIn("CURSOR", SVC.BUILDERS)
        entry = SVC.BUILDERS["CURSOR"]
        self.assertEqual(entry.platform, CUR.PLATFORM)
        self.assertEqual(entry.session_re, CUR.SESSION_RE.pattern)
        self.assertEqual(WR.MENTION_NAMES["CURSOR"], CUR.MENTION)

    def test_deliver_maps_transport_outcomes(self) -> None:
        cases = (
            ("accepted", "sent", "confirmed", ""),
            ("deferred", "busy", "unknown", "agent-busy"),
            ("failed", "failed", "unknown", "cursor-send-unknown"),
            ("unknown", "unknown", "unknown", "cursor-send-unknown"),
        )
        for raw, outcome, ack, code in cases:
            with self.subTest(raw=raw):
                transport = FakeTransport(outcome=raw)
                plat = CUR.router_platform({}, {}, transport=transport)
                delivery = plat.deliver(self.target(), self.wake(), "server")
                self.assertEqual((delivery.outcome, delivery.route, delivery.ack, delivery.code), (outcome, "cursor-cloud", ack, code))
                self.assertEqual(len(transport.calls), 1)
                binding, text = transport.calls[0]
                self.assertEqual(binding["session_id"], SID)
                self.assertEqual(binding["platform"], "cursor-cloud")
                self.assertIn("w-cur-1", text)
                self.assertNotIn("sender_letter", text)

    def test_refuses_non_cloud_host_and_missing_key(self) -> None:
        transport = FakeTransport()
        plat = CUR.router_platform({}, {}, transport=transport)
        self.assertEqual(plat.deliver(self.target(host="server"), self.wake(), "server").code, "unknown-host")
        self.assertEqual(transport.calls, [])

        no_key = FakeTransport(api_key="")
        plat2 = CUR.router_platform({}, {}, transport=no_key)
        d = plat2.deliver(self.target(), self.wake(), "server")
        self.assertEqual((d.outcome, d.code), ("failed", "missing-cursor-api-key"))
        self.assertEqual(d.note, "CURSOR_API_KEY")
        self.assertTrue(SVC.NEVER_RAN_CODE.fullmatch(d.code))
        self.assertEqual(no_key.calls, [])

    def test_recheck_sends_generation(self) -> None:
        seen: list[tuple[str, dict]] = []

        def fake_read(_env, op, params=None, *, timeout=25):
            seen.append((op, dict(params or {})))
            if "generation" not in (params or {}):
                return {"found": False, "ambiguous": True}
            return {
                "found": True,
                "label": "AA",
                "letter": "AA",
                "generation": 2,
                "native_session_id": SID,
                "verified_host": "cloud",
                "seat": "CURSOR",
                "retired_at": None,
            }

        with mock.patch.object(WR, "registry_read", side_effect=fake_read):
            self.assertIsNone(CUR._recheck({"OPERATOR_REGISTRY_URL": "https://r", "WAKE_ROUTER_KEY": "k"}, self.target()))
        self.assertEqual(seen, [("resolve", {"platform": "cursor", "letter": "AA", "generation": 2})])

    def test_deliver_request_round_trip(self) -> None:
        transport = FakeTransport(outcome="accepted")
        req = {
            "platform": "cursor",
            "target": {"session_id": SID, "letter": "AA", "host": "cloud", "generation": 2},
            "wake": {"wake_id": "w-cur-2", "message_id": 99, "channel": "Work-In-Progress", "topic": "t"},
        }
        row = {
            "found": True,
            "label": "AA",
            "letter": "AA",
            "generation": 2,
            "native_session_id": SID,
            "verified_host": "cloud",
            "seat": "CURSOR",
            "retired_at": None,
        }
        with mock.patch.object(WR, "registry_read", return_value=row):
            answer = CUR.deliver_request(req, env={"OPERATOR_REGISTRY_URL": "https://r", "WAKE_ROUTER_KEY": "k"}, transport=transport)
        self.assertEqual((answer["wake_id"], answer["session_id"], answer["generation"]), ("w-cur-2", SID, 2))
        self.assertEqual(answer["delivery"]["outcome"], "sent")

    def test_preflight_unsupported_is_agent_unavailable(self) -> None:
        transport = FakeTransport(outcome="accepted")
        transport.preflight = lambda _binding: "unsupported"  # type: ignore[attr-defined]
        plat = CUR.router_platform({}, {}, transport=transport)
        d = plat.deliver(self.target(), self.wake(), "server")
        self.assertEqual((d.outcome, d.code), ("refused", "agent-unavailable"))
        self.assertEqual(transport.calls, [])

    def test_preflight_readiness_is_reused_by_send(self) -> None:
        seen: dict[str, object] = {"preflight": 0, "readiness": None}

        class ReusingTransport(FakeTransport):
            def preflight(self, _binding: dict[str, str]) -> str:
                seen["preflight"] = int(seen["preflight"]) + 1
                return "ready"

            def send(self, binding: dict[str, str], text: str, readiness: str | None = None) -> str:  # type: ignore[override]
                seen["readiness"] = readiness
                return super().send(binding, text)

        transport = ReusingTransport(outcome="accepted")
        plat = CUR.router_platform({}, {}, transport=transport)
        d = plat.deliver(self.target(), self.wake(), "server")
        self.assertEqual(d.outcome, "sent")
        self.assertEqual(seen, {"preflight": 1, "readiness": "ready"})
        self.assertEqual(len(transport.calls), 1)

    def test_unintrospectable_send_falls_back_to_plain_call(self) -> None:
        class UnintrospectableSend:
            def __init__(self) -> None:
                self.calls: list[tuple[dict[str, str], str]] = []

            def __call__(self, binding: dict[str, str], text: str) -> str:
                self.calls.append((dict(binding), text))
                return "accepted"

            @property
            def __signature__(self):  # noqa: ANN202 - raising is the point of the fake
                raise ValueError("no signature available")

        transport = FakeTransport(outcome="accepted")
        transport.preflight = lambda _binding: "ready"  # type: ignore[attr-defined]
        plain_send = UnintrospectableSend()
        transport.send = plain_send  # type: ignore[method-assign]
        plat = CUR.router_platform({}, {}, transport=transport)
        d = plat.deliver(self.target(), self.wake(), "server")
        self.assertEqual(d.outcome, "sent")
        self.assertEqual(len(plain_send.calls), 1)

    def test_send_with_readiness_still_validates_binding(self) -> None:
        good = {"platform": "cursor-cloud", "host": "cursor-cloud", "session_id": SID, "cwd": f"cursor-cloud://{SID}"}
        for bad in (
            {**good, "cwd": "cursor-cloud://bc-other"},
            {**good, "session_id": "not-a-bc-id", "cwd": "cursor-cloud://not-a-bc-id"},
            {**good, "platform": "cursor-local"},
            {**good, "host": "server"},
        ):
            with self.subTest(bad=bad):
                surfaces = StubSurfaces()
                transport = CCT.CursorCloudTransport(surfaces=surfaces)
                self.assertEqual(transport.send(bad, "wake text", readiness="ready"), "failed")
                self.assertEqual(surfaces.calls, [])
        surfaces = StubSurfaces()
        transport = CCT.CursorCloudTransport(surfaces=surfaces)
        self.assertEqual(transport.send(good, "wake text", readiness="ready"), "accepted")
        self.assertEqual(surfaces.calls, [("POST", f"/v1/agents/{SID}/runs")])

    def test_exclude_drops_non_cloud_targets(self) -> None:
        plat = CUR.router_platform({}, {}, transport=FakeTransport())
        targets = [self.target(), self.target(session_id="bc-local1", host="server"), self.target(session_id="bc-cloud1", host="cursor-cloud")]
        self.assertEqual(plat.exclude(targets, "server"), {"bc-local1"})

    def test_wake_from_rejects_malformed_fields(self) -> None:
        good = {"wake_id": "w-cur-9", "message_id": 7, "dm": True, "letter": "AA"}
        self.assertEqual(CUR._wake_from(good).message_id, 7)
        for bad in (
            {"wake_id": 9},
            {"wake_id": "w-cur-9", "message_id": "7"},
            {"wake_id": "w-cur-9", "dm": "yes"},
            {"wake_id": "w-cur-9", "letter": 3},
            {"wake_id": "w-cur-9", "bogus": 1},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                CUR._wake_from(bad)


if __name__ == "__main__":
    unittest.main()
