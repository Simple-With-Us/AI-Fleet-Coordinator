"""AFC-972:  one chat of a seat waking a sibling chat of the same seat (AFC-949) holds on every platform.

The listener marks such a wake with the sending chat's pair (`sender_letter`).  The one wake router
reads it and the router alone:  a marked wake never picks the sending chat, goes by the tagged letter
alone, and waits (`own-seat-letter-not-live`) rather than fall through to a sibling nobody tagged.
Before any chat sees the wake the field must be gone, whichever platform's chat it is.

test_wake_router.OwnSeatSenderLetter and test_own_cross_chat_wake drive this for CLAUDE.  These tests
run the same checks over every platform in `wake_service.BUILDERS`, with `subTest(seat=...)`, so a
platform added later is covered by the pick, no-fallback and wire tests without a new test:

  pick       the tagged chat is picked, never the sender and never a more recent sibling
  fallback   the tagged chat gone:  nothing is picked and nothing is delivered
  text       a chat's prompt is built from fixed fields and does not depend on `sender_letter`
  wire       what the platform's Mac route sends over ssh carries no `sender_letter`
  local      what the platform's own-host delivery hands the chat carries no `sender_letter`
             (one fixture per platform, reused from that platform's own tests)

Each platform's real `router_platform` / `make_platform` builds its `Platform` for the wire tests, and
its real delivery functions run against fakes for the ssh runner, the chat's runtime store and the
child process.  Nothing here talks to a live service."""

from __future__ import annotations

import importlib
import inspect
import json
import socket
from collections.abc import Callable
from dataclasses import asdict, fields, replace
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from simple_tools import antigravity_wake as AGW
from simple_tools import claude_wake as CW
from simple_tools import grok_wake as GW
from simple_tools import minimax_wake as MMW
from simple_tools import muse_wake as MW
from simple_tools import opencode_wake as OCW
from simple_tools import wake_router as WR
from simple_tools import wake_service as SVC
from simple_tools import zcode_wake as ZCW
from simple_tools.tests import test_antigravity_wake as TAG
from simple_tools.tests import test_codex_wake as TCX
from simple_tools.tests import test_grok_wake as TGW
from simple_tools.tests import test_minimax_wake as TMM
from simple_tools.tests import test_muse_wake_delivery as TMW
from simple_tools.tests import test_opencode_wake as TOC
from simple_tools.tests import test_wake_router as TWR
from simple_tools.tests import test_zcode_wake as TZC
from simple_tools.tests.test_wake_router import NEWER, NEWEST, OLDER, issue, row

SEATS = ("AG", "CLAUDE", "CODEX", "CURSOR", "GROK", "MC", "MM", "OPENCODE", "ZC")
HAIR = " "
SENDER = "XY"
TARGET = "XX"
SIBLING = "XZ"

#: Shapes of a session id, one per pattern a platform in the table uses.  `#` stands for a digit that
#: tells three chats of one platform apart.
SESSION_SHAPES = (
    "eeeeeeee-0000-4000-8000-00000000000#",
    "mvs_" + "#" * 32,
    "ses_" + "#" * 26,
    "sess_zc0000bbbb#",
    "bc-00000000-0000-4000-8000-00000000000#",
)
NUMBERS = {TARGET: "5", SENDER: "4", SIBLING: "6"}


def module_of(seat: str) -> ModuleType:
    return importlib.import_module(SVC.BUILDERS[seat].module)


def session_id(seat: str, letter: str) -> str:
    """A session id of this platform's shape, one per letter."""
    pattern = SVC.BUILDERS[seat].session_pattern
    for shape in SESSION_SHAPES:
        sid = shape.replace("#", NUMBERS[letter])
        if pattern.fullmatch(sid):
            return sid
    raise AssertionError("no sample session id fits %s's pattern %s" % (seat, pattern.pattern))


def header(seat: str) -> str:
    """The first line of a post by chat XY of this seat that tags chat XX, with the fleet header's hair
    spaces, as the listener sends it in the wake's excerpt."""
    module = module_of(seat)
    return (
        "[%s:" % module.SEAT
        + HAIR * 3
        + "XY.1.S"
        + HAIR * 2
        + "\U0001f4c1"
        + HAIR
        + "ST → @**%s** %s]\n" % (module.MENTION, TARGET)
    )


def wake_for(seat: str, **over: Any) -> WR.Wake:
    """The wake the router builds from the body the listener POSTs for XY's tag of XX:  the
    sending chat's pair and the pair the listener validated, bound in `letter` (AFC-972)."""
    module = module_of(seat)
    payload = {
        "wake_id": "w-own-" + seat.lower(),
        "seat": module.SEAT,
        "message_id": 645874199,
        "channel": "simple-tools",
        "topic": "ST-4692 forward review",
        "sender_full_name": "Some One",
        "zulip_link": "https://zulip.example/#narrow/near/645874199",
        "excerpt": header(seat) + "Forward for ST-4692, please pick this up.",
        "sender_letter": SENDER,
        "letter": TARGET,
        **over,
    }
    return WR.wake_from_payload(payload, module.MENTION)


def live_chats(seat: str, *, tagged: bool = True) -> list[dict]:
    """Three live chats of the seat:  XY the sender (newest, holds the issue), XZ a sibling nobody
    tagged (newer than XX, same issue and topic words), and XX the tagged chat (oldest, nothing else
    to say for it).  Without `tagged`, XX is gone."""
    tag = module_of(seat).SEAT
    rows = [
        row(session_id(seat, SENDER), SENDER, "ST-4692 forward review", seat=tag,
            assigned_at=NEWEST, issues=[issue("ST-4692")]),
        row(session_id(seat, SIBLING), SIBLING, "ST-4692 forward review", seat=tag,
            assigned_at=NEWER, issues=[issue("ST-4692")]),
    ]
    if tagged:
        rows.append(row(session_id(seat, TARGET), TARGET, "Other work", seat=tag, assigned_at=OLDER))
    return rows


def text_of(module: ModuleType, target: WR.Target, wake: WR.Wake) -> str:
    """The prompt text a chat of this platform is given for the wake, from the module's own builder."""
    builder = module.wake_text
    if "target" in inspect.signature(builder).parameters:
        return builder(target, wake)
    return builder(wake)


class FakeSsh:
    """The ssh runner the Mac route uses:  the preflight answers 0, and the one real command is read
    off its stdin and answered as a Mac that took the wake."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> Any:
        self.calls.append((list(argv), dict(kwargs)))
        if "input" not in kwargs:
            return mock.Mock(returncode=0, stdout="", stderr="")
        request = json.loads(kwargs["input"])
        answer = {
            "wake_id": request["wake"]["wake_id"],
            "session_id": request["target"]["session_id"],
            "generation": request["target"]["generation"],
            "delivery": {"outcome": "sent", "route": "socket", "ack": "unknown", "code": "", "note": ""},
        }
        return mock.Mock(returncode=0, stdout=json.dumps(answer) + "\n", stderr="")

    def requests(self) -> list[str]:
        """Every stdin text sent to the Mac, as sent."""
        return [kwargs["input"] for _, kwargs in self.calls if "input" in kwargs]


class OwnSeatDeliveryTests(TWR.Base):
    def setUp(self) -> None:
        super().setUp()
        self.home = Path(self.tmp) / "home"
        self.home.mkdir(mode=0o700)

    # The router for one seat, built the way the one wake router service builds it, with its own state.

    def router_for(self, seat: str, **config: Any) -> tuple[WR.Router, Path, list[tuple[str, str]]]:
        module = module_of(seat)
        builder = SVC.BUILDERS[seat]
        state = Path(self.tmp) / ("state-" + seat)
        state.mkdir(mode=0o700)
        delivered: list[tuple[str, str]] = []

        def deliver(target: WR.Target, wake: WR.Wake, host: str = "") -> WR.Delivery:
            delivered.append((target.session_id, wake.wake_id))
            return WR.Delivery("completed", "fake", ack="confirmed")

        platform = WR.Platform(
            seat=module.SEAT,
            platform=builder.platform,
            mention=module.MENTION,
            target_re=builder.session_pattern,
            deliver=deliver,
        )
        router = WR.Router(
            platform, self.router_env(), self.config(**config), state, self.key_source, clock=self.clock
        )
        return router, state, delivered

    # The platform table.

    def test_the_table_holds_exactly_the_eight_platforms(self) -> None:
        self.assertEqual(sorted(SVC.BUILDERS), sorted(SEATS))
        for seat in SVC.BUILDERS:
            with self.subTest(seat=seat):
                self.assertEqual(module_of(seat).SEAT, seat)
                for letter in (TARGET, SENDER, SIBLING):
                    self.assertTrue(SVC.BUILDERS[seat].session_pattern.fullmatch(session_id(seat, letter)))
                wake = wake_for(seat)
                self.assertEqual((wake.letter, wake.sender_letter), (TARGET, SENDER))

    # 1. Pick.

    def test_the_tagged_chat_is_picked_never_the_sender_or_a_recent_sibling(self) -> None:
        for seat in SVC.BUILDERS:
            with self.subTest(seat=seat):
                self.registry.rows = live_chats(seat)
                router, _, _ = self.router_for(seat)
                pick = router.pick(wake_for(seat))
                self.assertIsNotNone(pick.target)
                self.assertEqual(pick.target.session_id, session_id(seat, TARGET))
                self.assertEqual((pick.picked, pick.reason), ("letter", "letter"))
                self.assertNotIn(pick.target.session_id, (session_id(seat, SENDER), session_id(seat, SIBLING)))

    # 2. No fallback.

    def test_a_gone_tagged_chat_picks_nobody_and_delivers_nothing(self) -> None:
        for seat in SVC.BUILDERS:
            with self.subTest(seat=seat):
                self.registry.rows = live_chats(seat, tagged=False)
                router, state, delivered = self.router_for(seat, max_attempts=2)
                pick = router.pick(wake_for(seat))
                self.assertIsNone(pick.target)
                self.assertEqual((pick.reason, pick.retry), (WR.OWN_SEAT_LETTER_NOT_LIVE, True))
                self.assertEqual(WR.OWN_SEAT_LETTER_NOT_LIVE, "own-seat-letter-not-live")
                # Through every retry the wake has:  neither XY (the newest, holding the issue) nor
                # XZ (newer than XX, the topic's chat) is ever woken.
                wake = wake_for(seat)
                router.accept(wake)
                for _ in range(3):
                    self.drain(router)
                    self.clock.now += 2000
                receipt = json.loads((state / "done" / (wake.wake_id + ".json")).read_text(encoding="utf-8"))
                self.assertEqual((receipt["status"], receipt["reason"]), ("dead", WR.OWN_SEAT_LETTER_NOT_LIVE))
                self.assertIs(receipt["delivered"], False)
                self.assertEqual(delivered, [])

    # 3. Wire:  the prompt text.

    def test_a_chats_prompt_never_depends_on_the_sender_letter(self) -> None:
        for seat in SVC.BUILDERS:
            with self.subTest(seat=seat):
                module = module_of(seat)
                target = WR.Target(session_id(seat, TARGET), letter=TARGET, host="server", generation=1)
                base = replace(wake_for(seat), picked="letter", reason="letter", link_note=WR.LINK_NOTES["letter"])
                marked = replace(base, sender_letter=SENDER)
                text = text_of(module, target, marked)
                self.assertIn(base.wake_id, text)
                self.assertEqual(text, text_of(module, target, replace(base, sender_letter="")))
                self.assertNotIn("sender_letter", text)

    # 3. Wire:  the Mac route.

    def mac_request(self, seat: str) -> tuple[str, WR.Delivery, FakeSsh]:
        """What this platform's own `Platform.deliver` sends to a chat on the Mac through the faked
        remote runner:  the one stdin text sent to the Mac, the delivery, and the runner."""
        module = module_of(seat)
        builder = SVC.BUILDERS[seat]
        config = {
            "resume_timeout_seconds": 900,
            **dict(getattr(module, "DEFAULTS", {})),
            "mac_ssh": "mac-host",
            "local_host": "server",
            "delivery_enabled": True,
        }
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        ssh = FakeSsh()
        parameters = inspect.signature(getattr(module, builder.function)).parameters
        kwargs: dict[str, Any] = {}
        # ZCode has a second runner for its local child;  the ssh one is `remote_runner`.
        if "remote_runner" in parameters:
            kwargs["remote_runner"] = ssh
        elif "runner" in parameters:
            kwargs["runner"] = ssh
        patches: list[Any] = []
        if not kwargs:
            # GROK's platform has no runner seam:  `deliver_remote`'s own default is the one it uses.
            patches.append(mock.patch.dict(CW.deliver_remote.__kwdefaults__, {"runner": ssh}))
        target = WR.Target(session_id(seat, TARGET), letter=TARGET, host="mac", generation=1)
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        platform = getattr(module, builder.function)(env, config, **kwargs)
        delivery = platform.deliver(target, wake_for(seat), "")
        requests = ssh.requests()
        self.assertEqual(len(requests), 1, "one wake is one request to the Mac")
        return requests[0], delivery, ssh

    def test_the_sender_letter_never_goes_to_the_mac(self) -> None:
        wire_fields = {f.name for f in fields(WR.Wake)} - {"sender_letter"}
        for seat in SVC.BUILDERS:
            if seat == "CURSOR":
                continue  # Cursor Cloud has no Mac ssh route.
            with self.subTest(seat=seat):
                self.assertEqual(wake_for(seat).sender_letter, SENDER)
                text, delivery, ssh = self.mac_request(seat)
                self.assertEqual((delivery.outcome, delivery.route), ("sent", "ssh:socket"))
                request = json.loads(text)
                self.assertEqual(request["platform"], SVC.BUILDERS[seat].platform)
                self.assertEqual(request["target"]["letter"], TARGET)
                self.assertNotIn("sender_letter", request["wake"])
                self.assertLessEqual(set(request["wake"]), wire_fields)
                # The key is gone from the text as sent, and so is the value:  the sender's pair
                # is named nowhere else in this wake (it addresses XX, and carries no excerpt).
                self.assertNotIn("sender_letter", text)
                self.assertNotIn('"%s"' % SENDER, text)
                # Nothing but the fixed ssh command and the stdin text goes out.
                for argv, _ in ssh.calls:
                    self.assertNotIn(SENDER, " ".join(argv))
                    self.assertNotIn("sender_letter", " ".join(argv))

    def test_grok_delivers_a_chat_on_the_routers_own_host_and_sends_nothing_over_ssh(self) -> None:
        # GROK reaches a Mac chat over ssh and a chat on the router's own host here (AFC-1047),
        # so a local chat still produces no ssh request at all.
        ssh = FakeSsh()
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        sent: list[dict[str, Any]] = []

        def deliver_request(request: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            sent.append(request)
            return {"delivery": {"outcome": "sent", "route": "grok-server", "ack": "unknown", "code": "", "note": ""}}

        with mock.patch.dict(CW.deliver_remote.__kwdefaults__, {"runner": ssh}), mock.patch.object(
            GW, "deliver_request", deliver_request
        ):
            platform = GW.router_platform(env, {**GW.DEFAULTS, "mac_ssh": "mac-host"})
            target = WR.Target(session_id("GROK", TARGET), letter=TARGET, host="server", generation=1)
            delivery = platform.deliver(target, wake_for("GROK"), "")
        self.assertEqual((delivery.outcome, delivery.route), ("sent", "grok-server"))
        self.assertEqual(ssh.calls, [])
        self.assertEqual(len(sent), 1)

    # 3. Wire:  each platform's own-host delivery.  The fixtures are the platform's own tests'.

    def fixture(self, case: type, method: str) -> Any:
        """One of another module's test cases, set up here (its setUp, and its cleanups at our end)."""
        instance = case(method)
        instance.setUp()
        self.addCleanup(instance.doCleanups)
        return instance

    def local_ag(self) -> str:
        case = self.fixture(TAG.BaseTest, "setUp")
        case._insert(TAG.SID_VALID)
        ran: list[Any] = []

        def runner(argv: list[str], **kwargs: Any) -> Any:
            ran.append((list(argv), kwargs.get("input")))
            return mock.Mock(returncode=0, stdout="", stderr="")

        wake = replace(case.wake(letter=TARGET), sender_letter=SENDER)
        with mock.patch.object(AGW, "_find_agy_binary", return_value="/bin/agy"):
            delivery = AGW.deliver_local(case.env, AGW.DEFAULTS, TAG.SID_VALID, wake, runner=runner)
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(len(ran), 1)
        return repr(ran)

    def local_claude(self) -> str:
        case = self.fixture(TWR.Socket, "test_a_live_chat_gets_one_user_line_and_no_auth")
        case.w = replace(case.w, sender_letter=SENDER)
        inbox = case.inbox()
        case.holder_file(sock=inbox.path)
        case.transcript()
        result = case.deliver()
        self.assertTrue(inbox.done.wait(timeout=5))
        self.assertEqual((result.outcome, result.route), ("sent", "socket"))
        return inbox.received.decode("utf-8")

    def local_codex(self) -> str:
        case = self.fixture(TCX.CodexWakeTests, "setUp")
        case.wake = replace(case.wake, sender_letter=SENDER)
        result = case.deliver()
        self.assertEqual(result.outcome, "sent")
        sent = [call for call in case.transport.calls if call[0] == "send"]
        self.assertEqual(len(sent), 1)
        return repr(sent[0])

    def local_mc(self) -> str:
        case = self.fixture(TMW.MuseWakeDeliveryTest, "setUp")
        request = TMW._request(sender_letter=SENDER)
        answer = case._deliver(request)
        self.assertEqual(answer["delivery"]["outcome"], "sent", answer)
        self.assertEqual(len(case.calls), 1)
        return repr(case.calls[0]["argv"])

    def local_mm(self) -> str:
        case = self.fixture(TMM.Base, "setUp")
        wake = WR.Wake(
            wake_id="w1-abcdef", seat="MM", message_id=639428919, channel="Work-In-Progress",
            topic="AFC-804 MiniMax wake delivery platform", zulip_link="https://zulip.example.test/narrow/topic/1",
            sender="ZCode", letter="CC", picked="letter", reason="letter", link_note=WR.LINK_NOTES["letter"],
            sender_letter=SENDER,
        )
        delivery = case._deliver_local(wake=wake)
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(len(case.calls), 1)
        return repr((case.calls[0], case.inputs[0]))

    def local_opencode(self) -> str:
        case = self.fixture(TOC.Base, "setUp")
        delivery = case._deliver_local(wake=case._wake(sender_letter=SENDER))
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(len(case.calls), 1)
        return repr((case.calls[0], case.inputs[0]))

    def local_grok(self) -> str:
        """A server chat of GROK, injected through the platform's own server route."""
        case = self.fixture(TGW.GrokWake, "setUp")
        proc = case._spawn_grok()
        case._active(proc.pid)
        # An idle chat:  its last turn ended, so the server route injects.  Turn history that cannot
        # be read is refused as `turn-unknown`, which test_grok_wake pins;  this fixture is a chat
        # that is known to be idle, the same one that module's own injection test writes.
        folder = Path(case.tmp) / ".grok" / "sessions" / "cwd" / TGW.SID
        folder.mkdir(parents=True)
        (folder / "events.jsonl").write_text(
            json.dumps({"type": "turn_started", "ts": "2026-12-02T06:50:14Z"}) + "\n"
            + json.dumps({"type": "turn_ended", "ts": "2026-12-02T06:51:14Z"}) + "\n"
        )
        seen: list[tuple[int, str]] = []

        def inject(pid: int, text: str) -> bool:
            seen.append((pid, text))
            return True

        answer = GW.deliver_request(
            TGW.request(host="server", sender_letter=SENDER),
            env=case.env,
            runner=TGW.Drive([TGW.row()]),
            injector=inject,
        )
        self.assertEqual(answer["delivery"]["outcome"], "sent", answer)
        self.assertEqual(len(seen), 1)
        return repr(seen[0][1])

    def local_zcode(self) -> str:
        case = self.fixture(TZC.Base, "setUp")
        wake = WR.Wake(
            wake_id="w1-abcdef", seat="ZC", message_id=639428919, channel="Work-In-Progress",
            topic="OPS-1048 ZCode letters and wakes", zulip_link="https://zulip.example.test/narrow/topic/1",
            sender="Claude", letter="BB", picked="letter", reason="letter", link_note=WR.LINK_NOTES["letter"],
            sender_letter=SENDER,
        )
        config = {"workspace": str(case.workspace), "local_host": "server"}
        with mock.patch.object(
            ZCW.WR.registry_api, "call", side_effect=case._registry([TZC._holding_row(TZC.SID)])
        ):
            delivery = ZCW.deliver_local(
                case.env, config, TZC.SID, wake, target=None, recheck_registry=False, runner=case._runner(0)
            )
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(len(case.calls), 1)
        return repr((case.calls[0], case.calls_kwargs[0].get("input")))

    def local_cursor(self) -> str:
        from simple_tools import cursor_wake as CUR

        seen: list[str] = []

        class FakeCursor:
            surfaces = type("S", (), {"load_api_key": staticmethod(lambda: "k")})()

            def send(self, _binding: dict[str, str], text: str) -> str:
                seen.append(text)
                return "accepted"

        plat = CUR.router_platform({}, {}, transport=FakeCursor())
        target = WR.Target(session_id("CURSOR", TARGET), letter=TARGET, host="cloud", generation=1)
        delivery = plat.deliver(target, wake_for("CURSOR"), "server")
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_the_sender_letter_never_reaches_a_chat_on_the_routers_own_host(self) -> None:
        local = {
            "AG": self.local_ag,
            "CLAUDE": self.local_claude,
            "CODEX": self.local_codex,
            "CURSOR": self.local_cursor,
            "GROK": self.local_grok,
            "MC": self.local_mc,
            "MM": self.local_mm,
            "OPENCODE": self.local_opencode,
            "ZC": self.local_zcode,
        }
        # Every platform in the table has an own-host route now (GROK's server route is AFC-1047);
        # a platform added later needs its fixture here.
        self.assertEqual(sorted(local), sorted(SVC.BUILDERS))
        for seat, run in local.items():
            with self.subTest(seat=seat):
                text = run()
                self.assertNotIn("sender_letter", text)
                self.assertNotIn("sender_letter", text.lower())

    # 4. MC:  the one platform whose local chat receives the whole wake.

    def test_mc_sends_the_whole_wake_to_its_receiver_and_the_receiver_drops_the_field(self) -> None:
        module = module_of("MC")
        config = {**MW.DEFAULTS, "local_host": "server"}
        sent: list[dict[str, Any]] = []

        def deliver_request(request: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            sent.append(request)
            return {"delivery": {"outcome": "sent", "route": "exec", "ack": "unknown", "code": "", "note": ""}}

        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        wake = wake_for("MC")
        target = WR.Target(session_id("MC", TARGET), letter=TARGET, host="server", generation=1)
        with mock.patch.object(MW, "deliver_request", deliver_request):
            delivery = module.router_platform(env, config).deliver(target, wake, "")
        self.assertEqual(delivery.outcome, "sent")
        (request,) = sent
        # `asdict(wake)` is what the receiver is handed, so the field travels this far.
        self.assertEqual(request["wake"]["sender_letter"], SENDER)
        # The receiver reads a fixed list of fields:  it accepts the body and the Wake it builds has
        # no sender, so the prompt it builds is the same with or without the field.
        rebuilt = MW._wake_from(request["wake"])
        self.assertEqual(rebuilt.sender_letter, "")
        self.assertEqual(rebuilt.wake_id, wake.wake_id)
        without = {k: v for k, v in request["wake"].items() if k != "sender_letter"}
        self.assertEqual(MW.wake_text(rebuilt), MW.wake_text(MW._wake_from(without)))
        self.assertNotIn("sender_letter", MW.wake_text(rebuilt))
        # The whole body, the field included, is not refused as a bad request.
        self.assertEqual(asdict(rebuilt), asdict(MW._wake_from(asdict(replace(wake, sender_letter="")))))
