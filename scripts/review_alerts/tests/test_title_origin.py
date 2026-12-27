"""AFC-1078:  a review alert finds its chat from the pull request's title when no claim names it.

The whole path runs on a real registry file:  the claim binder, the title binder, the registry's own
bind and release, and the alert service's cycle with a fake GitHub read and a fake router."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from simple_tools import listener_registry as LR
from simple_tools import operator_registry as OR

from review_alerts import events, github_read, service, title_origin
from review_alerts.operator_origin_bridge import RegistryOriginBinder
from review_alerts.operator_pr_origin import HOLD_REASONS, Held
from review_alerts.tests import test_review_alerts as fixtures
from review_alerts.title_origin import TitleMiss, read_title

REPO = "Simple-With-Us/AI-Fleet-Coordinator"
SEATS = {"claude": "CLAUDE", "codex": "CODEX", "opencode": "OPENCODE"}
PLATFORMS = {"CLAUDE": "claude", "CODEX": "codex", "OPENCODE": "opencode"}
HAIR = "\u200a" * 3


class Read(fixtures.FakeRead):
    """The fake GitHub read, with a title and a state for each pull request."""

    def __init__(self, titles, **kw):
        super().__init__(reviews=[fixtures.kody_review(50)], **kw)
        self.titles, self.states, self.failing = dict(titles), {}, set()

    def pull(self, repo, number):
        if number in self.failing:
            raise github_read.GithubReadError("down", "pull")
        return dict(
            super().pull(repo, number),
            title=self.titles.get(number, ""),
            state=self.states.get(number, "open"),
        )


class Census:
    def __init__(self, rows):
        self.rows = rows

    def lookup(self, repo, number):
        return next(
            (dict(r) for r in self.rows if (r["repo"], r["number"]) == (repo, number)), None
        )


class TitleHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "registry.db")
        OR.SessionRegistry(self.db).close_db()
        self.registry = LR.RegistryService(self.db, {})
        self.posted = []

    def chat(self, sid, title="", seat="CLAUDE", host="server", issues=()):
        row = OR.register_session(
            self.db,
            platform=PLATFORMS[seat],
            verified_host=host,
            profile_scope="default",
            native_session_id=sid,
            seat=seat,
            source="test",
            issuer="OPERATOR",
            letter_space="double",
            letter_pick="primary",
        )
        registry = OR.SessionRegistry(self.db)
        with registry._write_txn() as conn:
            conn.execute("UPDATE sessions SET title=? WHERE record_id=?", (title, row["record_id"]))
            if issues:
                OR._store_issues(
                    conn,
                    row["record_id"],
                    [{"id": i, "seen_at": "2026-12-20T00:00:00Z"} for i in issues],
                    OR._utcnow(),
                )
            letter, generation = registry._active_alias(conn, row["record_id"])
        registry.close_db()
        return {
            "sid": sid,
            "letter": letter,
            "gen": generation,
            "rid": row["record_id"],
            "seat": seat,
            "host": host,
        }

    def close(self, chat):
        registry = OR.SessionRegistry(self.db)
        with registry._write_txn() as conn:
            now = OR._utcnow()
            conn.execute(
                "UPDATE sessions SET closed_at=?, state='closed' WHERE record_id=?",
                (now, chat["rid"]),
            )
            conn.execute(
                "UPDATE alias_assignments SET retired_at=? WHERE record_id=?", (now, chat["rid"])
            )
        registry.close_db()

    @staticmethod
    def bracket(chat, seat=None, gen=None, host="S"):
        return "[%s:%s%s.%d.%s]" % (
            seat or chat["seat"],
            HAIR,
            chat["letter"],
            gen or chat["gen"],
            host,
        )

    @staticmethod
    def created(number=7, seat="claude", chat=None):
        row = dict(
            seat=seat,
            repo=REPO,
            number=number,
            confirmed=True,
            source="open_pr",
            corr="c%d" % number,
            ts="2026-11-21T00:00:00Z",
        )
        if chat:
            row.update(
                origin_session_claim=chat["sid"],
                origin_letter_claim=chat["letter"],
                origin_generation_claim=chat["gen"],
            )
        return row

    def call(self, op, payload):
        """operator_loop's registry_call:  the registry's refusal by its fixed code."""
        try:
            status, answer = getattr(self.registry, "_op_" + op.replace("-", "_"))(
                "OPERATOR", payload
            )
        except ValueError as exc:
            code = getattr(exc, "code", "")
            raise Held(code if code in HOLD_REASONS else "registry-bind-refused") from exc
        self.assertEqual(status, 200, answer)
        return answer

    def title_binder(self):
        return title_origin.TitleOriginBinder(self.call, self.registry.live_chats, SEATS, PLATFORMS)

    def bind(self, title, seat="claude", number=7):
        return self.title_binder().bind(self.created(number, seat), title)

    def miss(self, title, **kw):
        with self.assertRaises(TitleMiss) as caught:
            self.bind(title, **kw)
        return caught.exception.reason

    def service(self, rows, read):
        def post(owner, row, link):
            self.posted.append((row["repo"], row["number"]))
            return 900 + len(self.posted)

        census = Census(rows)
        return service.AlertService(
            events.EventStore(str(Path(self.tmp.name) / "events.jsonl")),
            read,
            fixtures.FakeRouter(),
            "",
            SEATS,
            {REPO},
            gate_seat="CLAUDE",
            owner_provider=lambda: [dict(r) for r in rows],
            message_poster=post,
            origin_binder=RegistryOriginBinder(census, self.call, SEATS, PLATFORMS).bind,
            title_binder=self.title_binder(),
            pr_releaser=self.registry.release_prs,
        )

    def bound(self, chat):
        registry = OR.SessionRegistry(self.db, read_only=True)
        try:
            return {
                (b["number"], b.get("bound_by", "claim"))
                for b in OR._bound_prs(registry._conn, chat["rid"])
            }
        finally:
            registry.close_db()


class ReadTitleTests(unittest.TestCase):
    def test_the_forms_the_fleet_writes(self):
        for title, want in (
            (
                "[CODEX:%sGG.1.S] Fix the thing" % HAIR,
                (("CODEX",), ("GG", 1, "S"), False, "Fix the thing"),
            ),
            (
                "[CLAUDE: BB.3.S \U0001f4c1AFC\u2192ZC] Fix",
                (("CLAUDE",), ("BB", 3, "S"), False, "Fix"),
            ),
            ("[MC] Fix", (("MC",), None, False, "Fix")),
            ("[ZC  \U0001f4c2 AFC, OPS] Fix", (("ZC",), None, False, "Fix")),
            (
                "[AG] [ANTIGRAVITY:%sHH.3.S] Fix" % HAIR,
                (("AG", "ANTIGRAVITY"), ("HH", 3, "S"), False, "Fix"),
            ),
            ("[AG] [P1] Fix", (("AG",), None, False, "[P1] Fix")),
            ("[AG: BB.1.S] [AG: CC.1.S] Fix", (("AG", "AG"), None, True, "Fix")),
            ("[P1] Fix", ((), None, False, "[P1] Fix")),
            ("[WIP do not merge] Fix", ((), None, False, "[WIP do not merge] Fix")),
            ("[P1] [CLAUDE: BB.3.S] Fix", (("CLAUDE",), ("BB", 3, "S"), False, "[P1] Fix")),
            ("Fix the thing", ((), None, False, "Fix the thing")),
            (None, ((), None, False, "")),
            ("", ((), None, False, "")),
        ):
            self.assertEqual(read_title(title), want, title)

    def test_letters_that_cannot_be_read_whole_are_not_taken_for_none(self):
        for title in (
            "[CLAUDE: BB] Fix",
            "[CLAUDE: BB.3] Fix",
            "[CLAUDE: BB.0.S] Fix",
            "[CLAUDE BB 3 S] Fix",
            "[CLAUDE: BB.3.X] Fix",
        ):
            tag, letters, unreadable, _ = read_title(title)
            self.assertEqual((tag, letters, unreadable), (("CLAUDE",), None, True), title)


class PlainTitleTests(unittest.TestCase):
    def test_a_ticket_or_a_letter_prefix_is_removed_only_from_the_front(self):
        for title, want in (
            ("AFC-12: Fix relay handling", "fix relay handling"),
            ("Fix relay AFC-12 handling", "fix relay afc 12 handling"),
            ("Fix relay (AFC-12) handling", "fix relay handling"),
            ("AA.1.S: Fix relay", "fix relay"),
            ("Fix UI: colour", "fix ui colour"),
        ):
            self.assertEqual(title_origin.plain_title(title), want, title)

    def test_seat_names_come_from_the_fleet_lists_and_labels_are_not_seats(self):
        for name in ("CODEX", "ROB", "WISE", "MiniMax", "GROK-BUILD", "GB-PUBLISHER", "BF-FIXER"):
            self.assertTrue(title_origin.is_seat_name(name), name)
        self.assertTrue(title_origin.is_seat_name("Muse", {"MUSE"}))
        for name in ("P1", "WIP", "RFC", "Draft", "DNM"):
            self.assertFalse(title_origin.is_seat_name(name, set(PLATFORMS)), name)


class LetterTests(TitleHarness):
    def test_the_bracket_finds_its_chat(self):
        chat, _other = self.chat("session-aaaa"), self.chat("session-bbbb")
        origin = self.bind(self.bracket(chat) + " Fix")
        self.assertEqual((origin["session"], origin["bound_by"]), ("session-aaaa", "title-letter"))
        self.assertEqual(self.bound(chat), {(7, "title-letter")})

    def test_another_seat_in_the_title_binds_nothing(self):
        claude, codex = self.chat("session-aaaa"), self.chat("session-cccc", seat="CODEX")
        self.assertEqual(claude["letter"], codex["letter"], "the two seats hold the same letters")
        self.assertEqual(self.miss(self.bracket(codex) + " Fix"), "title-other-seat")
        self.assertEqual(self.miss("[CODEX] Fix", seat="claude"), "title-other-seat")
        self.assertEqual((self.bound(claude), self.bound(codex)), (set(), set()))

    def test_a_closed_chat_or_a_wrong_generation_binds_nothing_and_never_tries_words(self):
        chat = self.chat("session-aaaa", "Relay deploy")
        self.chat("session-bbbb", "Relay deploy gateway")
        self.assertEqual(
            self.miss(self.bracket(chat, gen=chat["gen"] + 1) + " Relay deploy gateway"),
            "title-letter-not-live",
        )
        self.close(chat)
        self.assertEqual(
            self.miss(self.bracket(chat) + " Relay deploy gateway"), "title-letter-not-live"
        )
        self.assertEqual(self.miss("[CLAUDE: AA] Relay deploy gateway"), "title-letters-unreadable")

    def test_a_stacked_header_is_read_by_its_letters_and_every_name_must_be_the_seat(self):
        chat = self.chat("session-aaaa")
        self.assertEqual(
            self.bind("[CLAUDE] " + self.bracket(chat) + " Fix")["bound_by"], "title-letter"
        )
        self.assertEqual(
            self.miss("[CODEX] " + self.bracket(chat) + " Fix", number=8), "title-other-seat"
        )

    def test_the_host_must_match(self):
        chat = self.chat("session-aaaa")
        self.assertEqual(self.miss(self.bracket(chat, host="M") + " Fix"), "title-host-mismatch")


class TitleMatchTests(TitleHarness):
    LONG = "Relay deploy gateway health timers"

    def test_the_same_title_matches_however_it_is_dressed(self):
        chat = self.chat("session-aaaa", "AA.1.S: Relay Deploy, Gateway")
        self.chat("session-bbbb", "Relay deploy notes")
        origin = self.bind("[CLAUDE] AFC-12: relay deploy - gateway (AFC-12) #345")
        self.assertEqual((origin["session"], origin["bound_by"]), (chat["sid"], "title-match"))
        self.assertEqual(self.bound(chat), {(7, "title-match")})

    def test_containment_needs_every_word_of_the_shorter_and_enough_of_them(self):
        chat = self.chat("session-aaaa", self.LONG)
        self.assertEqual(
            self.bind("[CLAUDE] Fix the relay deploy gateway health timers")["session"], chat["sid"]
        )
        self.assertEqual(
            self.miss("[CLAUDE] Relay deploy gateway health checks today", number=8),
            "title-no-match",
        )
        self.assertEqual(
            self.miss("[CLAUDE] Relay deploy gateway health", number=9),
            "title-no-match",
            "four words were taken for enough",
        )

    def test_a_label_in_front_does_not_stop_a_title_match(self):
        chat = self.chat("session-aaaa", self.LONG)
        self.assertEqual(self.bind("[P1] " + self.LONG)["session"], chat["sid"])
        self.assertEqual(self.miss("[WISE] " + self.LONG, number=8), "title-other-seat")

    def test_a_seat_only_the_settings_name_is_still_a_seat(self):
        self.assertFalse(title_origin.is_seat_name("NOVA"), "NOVA is on the fleet's lists now")
        with mock.patch.dict(PLATFORMS, NOVA="testbed"):
            chat = self.chat("session-nova", "Relay deploy", seat="NOVA")
        binder = title_origin.TitleOriginBinder(
            self.call,
            self.registry.live_chats,
            {"claude": "CLAUDE", "nova": "NOVA"},
            {"CLAUDE": "claude", "NOVA": "testbed"},
        )
        origin = binder.bind(self.created(1, "nova"), "[NOVA] Relay deploy")
        self.assertEqual(origin["session"], chat["sid"])
        self.chat("session-aaaa", self.LONG)
        with self.assertRaises(TitleMiss) as caught:
            binder.bind(self.created(2), "[NOVA] " + self.LONG)
        self.assertEqual(caught.exception.reason, "title-other-seat")

    def nova(self, seat_map, platform_map):
        return title_origin.TitleOriginBinder(
            self.call, self.registry.live_chats, seat_map, platform_map
        )

    def test_both_titles_drop_a_header_only_the_settings_know(self):
        with mock.patch.dict(PLATFORMS, NOVA="testbed"):
            chat = self.chat("session-nova", "[NOVA] Relay deploy", seat="NOVA")
        binder = self.nova({"nova": "NOVA"}, {"NOVA": "testbed"})
        for number, title in enumerate(("[NOVA] Relay deploy", "Relay deploy"), 1):
            with self.subTest(title=title):
                origin = binder.bind(self.created(number, "nova"), title)
                self.assertEqual(origin["session"], chat["sid"])

    def test_a_seat_the_settings_spell_by_an_older_name_finds_its_chat(self):
        """From the settings to the registry's own row:  a known platform's chat is stored under
        the seat's canonical tag, whatever name it registered with or the settings use."""
        cases = (
            ("swu-grok-build", "Grok-Build", "GROK-BUILD", "GROK", "Grok"),
            ("swu-rob", "rob", "ROB", "MA", "testbed"),
            ("swu-rob", "MA", "Muse-Assist", "MA", "testbed"),
        )
        for case, (slug, named, keyed, tag, platform) in enumerate(cases):
            with mock.patch.dict(PLATFORMS, {tag: platform}):
                chat = self.chat("session-alias-%d" % case, "Relay deploy %d" % case, seat=tag)
            env = {
                "RA_SEAT_MAP_JSON": json.dumps({slug: named, "claude": "CLAUDE"}),
                "RA_PLATFORM_MAP_JSON": json.dumps({keyed: platform, "CLAUDE": "claude"}),
            }
            skipped = []
            maps = service.seat_map_from(env, skipped), service.platform_map_from(env, skipped)
            self.assertEqual(skipped, [])
            binder = self.nova(*maps)
            titles = (
                "[%s] Relay deploy %d" % (keyed, case),
                "[%s] Relay deploy %d" % (tag, case),
                "Relay deploy %d" % case,
                "[%s:%s%s.%d.S] Fix" % (keyed, HAIR, chat["letter"], chat["gen"]),
            )
            for number, title in enumerate(titles, 10 * case + 1):
                with self.subTest(title=title, settings=named):
                    origin = binder.bind(self.created(number, slug), title)
                    self.assertEqual((origin["session"], origin["seat"]), (chat["sid"], tag))
                    self.assertIn((number, origin["bound_by"]), self.bound(chat))
            with self.assertRaises(TitleMiss) as caught:
                binder.bind(self.created(99, slug), "[WISE] Relay deploy %d" % case)
            self.assertEqual(caught.exception.reason, "title-other-seat")
            # The claim binder reads the same maps, so it looks the seat up in the same form.
            row = self.created(10 * case + 9, slug, chat)
            origin = RegistryOriginBinder(Census([row]), self.call, *maps).bind(REPO, row["number"])
            self.assertEqual((origin["session"], origin["seat"]), (chat["sid"], tag))

    def test_two_names_of_one_seat_keep_the_first_platform(self):
        for table, kept, skips in (
            ({"MA": "muse", "ROB": "other"}, {"MA": "muse"}, ["RA_PLATFORM_MAP_JSON:ROB"]),
            ({"ROB": "muse", "MA": "Muse"}, {"MA": "muse"}, []),
        ):
            skipped = []
            env = {"RA_PLATFORM_MAP_JSON": json.dumps(table)}
            self.assertEqual(service.platform_map_from(env, skipped), kept)
            self.assertEqual(skipped, skips)

    def test_a_bad_map_value_costs_only_its_own_seat(self):
        chat = self.chat("session-aaaa", "Relay deploy")
        for bad in (None, 7, True, ["codex"], {"a": 1}, ""):
            with self.subTest(bad=bad):
                binder = self.nova(
                    {"claude": "CLAUDE", "codex": "CODEX"}, {"CLAUDE": "claude", "CODEX": bad}
                )
                self.assertEqual(
                    binder.bind(self.created(), "[CLAUDE] Relay deploy")["session"], chat["sid"]
                )
                with self.assertRaises(Held) as caught:
                    binder.bind(self.created(8, "codex"), "[CODEX] Relay deploy")
                self.assertEqual(str(caught.exception), "platform-not-configured")

    def test_one_shared_word_binds_nothing(self):
        chat = self.chat("session-aaaa", "Relay notes")
        self.assertEqual(self.miss("[CLAUDE] Deploy the relay"), "title-no-match")
        self.assertEqual(self.miss("[CLAUDE] Relay"), "title-no-match")
        self.assertEqual(self.bound(chat), set())

    def test_a_shared_ticket_alone_binds_nothing(self):
        chat = self.chat("session-aaaa", "Other work", issues=["AFC-123"])
        self.chat("session-bbbb", "AFC-123: Something else")
        self.assertEqual(self.miss("[CLAUDE] AFC-123: Relay deploy (AFC-123)"), "title-no-match")
        self.assertEqual(self.miss("[CLAUDE] AFC-123"), "title-no-match")
        self.assertEqual(self.bound(chat), set())

    def test_two_seats_on_one_platform_never_see_each_others_chats(self):
        # One cycle, one platform, two seats:  the rows read for the first must not answer for
        # the second.  Same letters and same title, so only the seat tells the chats apart.
        mine = self.chat("session-aaaa", self.LONG)
        binder = title_origin.TitleOriginBinder(
            self.call,
            self.registry.live_chats,
            {"claude": "CLAUDE", "other": "DUET"},
            {"CLAUDE": "claude", "DUET": "claude"},
        )
        title = "[CLAUDE:%s%s.%d.S] Fix" % (HAIR, mine["letter"], mine["gen"])
        self.assertEqual(binder.bind(self.created(1), title)["session"], mine["sid"])
        for number, other in (
            (2, self.LONG),
            (3, "[DUET:%s%s.%d.S] Fix" % (HAIR, mine["letter"], mine["gen"])),
        ):
            with self.assertRaises(TitleMiss, msg=other):
                binder.bind(self.created(number, "other"), other)
        # And the other way round, after the second seat's read.
        binder.begin()
        with self.assertRaises(TitleMiss):
            binder.bind(self.created(4, "other"), self.LONG)
        self.assertEqual(binder.bind(self.created(5), self.LONG)["session"], mine["sid"])
        self.assertEqual({n for n, _ in self.bound(mine)}, {1, 5})

    def test_two_matching_chats_bind_nothing(self):
        self.chat("session-aaaa", self.LONG)
        self.chat("session-bbbb", self.LONG + " again")
        self.assertEqual(self.miss("[CLAUDE] " + self.LONG), "title-match-tie")

    def test_only_open_chats_of_the_authenticated_seat_are_looked_at(self):
        closed = self.chat("session-aaaa", self.LONG)
        self.close(closed)
        self.chat("session-cccc", self.LONG, seat="CODEX")
        self.assertEqual(self.miss(self.LONG), "title-no-match")

    def test_titles_with_no_words_of_their_own_never_match(self):
        self.chat("session-aaaa", "")
        self.chat("session-bbbb", "AB.2.S: Claude")
        for title in ("", "[CLAUDE]", "[CLAUDE] AFC-12", "[CLAUDE] Claude", "[CLAUDE] #12"):
            self.assertEqual(self.miss(title), "title-no-match", title)

    def test_an_unreadable_registry_is_an_outage_not_a_miss(self):
        self.registry.live_chats = mock.Mock(side_effect=OR.RegistryUnavailable("locked"))
        with self.assertRaises(Held) as caught:
            self.bind("[CLAUDE] Relay")
        self.assertEqual(str(caught.exception), "resolve-unavailable")


class CycleTests(TitleHarness):
    def test_each_route_and_its_counts(self):
        letter = self.chat("session-aaaa", "First")
        same = self.chat("session-bbbb", "Relay deploy")
        claim = self.chat("session-dddd", "Third")
        rows = [self.created(n) for n in (1, 2, 3)] + [self.created(4, chat=claim)]
        read = Read(
            {
                1: self.bracket(letter) + " Fix",
                2: "[CLAUDE] Relay deploy",
                3: "[CLAUDE] Relay",
                4: "x",
            }
        )
        svc = self.service(rows, read)
        counts = svc.cycle()
        self.assertEqual(counts["binding_kinds"], {"claim": 1, "title-letter": 1, "title-match": 1})
        self.assertEqual(
            (counts["fallback_reasons"], counts["title_misses"], counts["mention_fallback"]),
            ({"no-native-origin": 1}, {"title-no-match": 1}, 1),
        )
        self.assertEqual(
            len(svc.router.submitted), 3, "an alert that matched a chat did not wake it"
        )
        found = {n: svc.store.get(REPO, n, "review_submitted", "50") for n in (1, 2, 3, 4)}
        self.assertEqual(
            [found[n].get("target_session") for n in (1, 2)], [letter["sid"], same["sid"]]
        )
        self.assertEqual(
            [found[n].get("bound_by") for n in (1, 2, 4)], ["title-letter", "title-match", None]
        )
        self.assertEqual((found[3]["status"], found[3]["wake_id"]), ("posted", None))
        status = svc.status_snapshot()
        self.assertEqual(status["title_bindings"][REPO + "#1"]["bound_by"], "title-letter")
        self.assertEqual(status["binding_kinds"], counts["binding_kinds"])

    def test_a_cycle_reads_the_open_chats_once(self):
        self.chat("session-aaaa", "First")
        rows = [self.created(n) for n in range(1, 6)]
        svc = self.service(rows, Read({n: "[CLAUDE] Nothing alike" for n in range(1, 6)}))
        with mock.patch.object(OR, "live_chats", wraps=OR.live_chats) as reads:
            svc.cycle()
            self.assertEqual(reads.call_count, 1)
            svc.cycle()
            self.assertEqual(reads.call_count, 2, "a new cycle used the last one's chats")

    def test_the_scan_reads_the_checks_of_the_newest_head(self):
        chat = self.chat("session-aaaa")
        old, new = "a" * 40, "c" * 40

        class Moving(Read):
            heads, checked = [old, new], []

            def pull(self, repo, number):
                pr = super().pull(repo, number)
                pr["head"] = {"sha": self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]}
                return pr

            def check_runs(self, repo, head):
                self.checked.append(head)
                return []

        read = Moving({7: self.bracket(chat) + " Fix"})
        self.service([self.created()], read).cycle()
        self.assertEqual(read.checked, [new], "a head pushed during the binding was missed")

    def test_a_closed_origin_chat_falls_back_to_the_mention_and_to_no_other_chat(self):
        chat = self.chat("session-aaaa", "Relay deploy")
        self.chat("session-bbbb", "Relay deploy gateway")
        self.close(chat)
        svc = self.service([self.created(chat=chat)], Read({7: "[CLAUDE] Relay deploy gateway"}))
        counts = svc.cycle()
        self.assertEqual((counts["held"], counts["posted"], svc.router.submitted), (0, 1, []))
        self.assertEqual(counts["fallback_reasons"], {"origin-closed": 1})
        self.assertEqual(self.posted, [(REPO, 7)])

    def test_a_later_claim_replaces_a_title_binding(self):
        named, claimed = self.chat("session-aaaa"), self.chat("session-bbbb")
        rows = [self.created()]
        svc = self.service(rows, Read({7: self.bracket(named) + " Fix"}))
        svc.cycle()
        self.assertEqual(self.bound(named), {(7, "title-letter")})
        rows[0] = self.created(chat=claimed)
        self.assertEqual(svc.cycle()["binding_kinds"], {"claim": 1})
        self.assertEqual((self.bound(named), self.bound(claimed)), (set(), {(7, "claim")}))
        # And the title never takes it back.
        self.assertEqual(self.miss(self.bracket(named) + " Fix"), "title-binding-conflict")
        self.assertEqual(self.bound(claimed), {(7, "claim")})

    def test_finished_pull_requests_free_their_slots(self):
        chat = self.chat("session-aaaa")
        for number in range(1, OR.MAX_BOUND_PRS + 1):
            self.call(
                "bind-pr",
                dict(
                    platform="claude",
                    verified_host="server",
                    profile_scope="default",
                    native_session_id=chat["sid"],
                    repo=REPO,
                    number=number,
                    generation=chat["gen"],
                ),
            )
        rows = [self.created(n, chat=chat) for n in range(1, 34)]
        read = Read({n: "x" for n in range(1, 34)})
        svc = self.service(rows, read)
        svc.cycle()
        self.assertEqual(
            svc.binding_holds,
            {REPO + "#33": "Held:binding-limit"},
            "the limit has no name of its own",
        )
        read.states = {n: "closed" for n in range(1, 31)}
        for row in svc.store.pending():
            svc._finish(row, "delivered", None)
        self.assertEqual(svc.cycle()["slots_freed"], 30)
        counts = svc.cycle()
        self.assertEqual((counts["hold_reasons"], counts["slots_freed"]), ({}, 0))
        self.assertEqual({n for n, _ in self.bound(chat)}, {31, 32, 33})

    def test_a_finished_pull_request_is_not_bound(self):
        chat = self.chat("session-aaaa")
        read = Read({7: self.bracket(chat) + " Fix"})
        read.states = {7: "closed"}
        svc = self.service([self.created()], read)
        self.assertEqual(svc.cycle()["binding_kinds"], {})
        self.assertEqual(self.bound(chat), set())

    def test_a_failed_read_binds_nothing_and_frees_nothing(self):
        chat = self.chat("session-aaaa")
        read = Read({7: self.bracket(chat) + " Fix"})
        svc = self.service([self.created()], read)
        svc.cycle()
        read.failing = {7}
        counts = svc.cycle()
        self.assertEqual((counts["read_errors"], counts["slots_freed"]), (1, 0))
        self.assertEqual(self.bound(chat), {(7, "title-letter")})


class HintTests(TitleHarness):
    """A hint finds the same chat the poll does."""

    HINT = {"subject": "pr", "repo": REPO, "number": 7, "hint_kind": "pr_review"}

    def alert(self, svc):
        return svc.store.get(REPO, 7, "review_submitted", "50")

    def test_a_hint_binds_from_the_title(self):
        chat = self.chat("session-aaaa")
        svc = self.service([self.created()], Read({7: self.bracket(chat) + " Fix"}))
        counts = svc.reconcile_hint(self.HINT)
        self.assertEqual((counts["outcome"], counts["held"]), ("reconciled", 0))
        self.assertEqual(
            (self.alert(svc)["target_session"], self.alert(svc)["bound_by"]),
            (chat["sid"], "title-letter"),
        )
        self.assertEqual(len(svc.router.submitted), 1)
        self.assertEqual(
            svc.status_snapshot()["binding_kinds"], {}, "a hint changed the cycle's counts"
        )

    def test_a_hint_leaves_the_cycles_list_of_title_matches_alone(self):
        first, second = self.chat("session-aaaa"), self.chat("session-bbbb")
        read = Read({7: self.bracket(first) + " Fix"})
        svc = self.service([self.created()], read)
        svc.cycle()
        before = svc.status_snapshot()
        self.assertEqual(before["title_bindings"][REPO + "#7"]["letter"], first["letter"])
        for title in (self.bracket(second) + " Fix", "[CLAUDE] Nothing alike"):
            read.titles[7] = title
            svc.reconcile_hint(self.HINT)
            after = svc.status_snapshot()
            for view in ("title_bindings", "binding_kinds", "fallback_reasons", "title_misses"):
                self.assertEqual(after[view], before[view], (title, view))

    def test_a_hint_with_no_match_or_a_closed_chat_is_posted_not_held(self):
        chat = self.chat("session-aaaa")
        self.close(chat)
        for row in (self.created(), self.created(chat=chat)):
            with self.subTest(claimed="origin_session_claim" in row):
                self.posted.clear()
                Path(self.tmp.name, "events.jsonl").unlink(missing_ok=True)
                svc = self.service([row], Read({7: "[CLAUDE] Nothing alike"}))
                self.assertEqual(svc.reconcile_hint(self.HINT)["outcome"], "reconciled")
                self.assertEqual((self.posted, self.alert(svc)["status"]), ([(REPO, 7)], "posted"))

    def test_a_hint_for_a_mention_only_seat_is_posted(self):
        svc = self.service([self.created(seat="echo")], Read({7: "[ECHO] Fix"}))
        self.assertEqual(svc.reconcile_hint(self.HINT)["outcome"], "reconciled")
        self.assertEqual(self.posted, [(REPO, 7)])

    def test_a_hint_sees_a_chat_opened_since_the_last_cycle(self):
        svc = self.service([self.created()], Read({7: "[CLAUDE] Relay deploy"}))
        svc.title_binder.begin()
        with self.assertRaises(TitleMiss):
            svc.title_binder.bind(self.created(), "[CLAUDE] Relay deploy")
        chat = self.chat("session-aaaa", "Relay deploy")
        svc.reconcile_hint(self.HINT)
        self.assertEqual(self.alert(svc)["target_session"], chat["sid"])

    def test_a_held_hint_names_its_reason(self):
        svc = self.service([self.created()], Read({7: "[CLAUDE] Relay"}))
        svc.title_binder.live_chats = mock.Mock(side_effect=OR.RegistryUnavailable("locked"))
        self.assertEqual(svc.reconcile_hint(self.HINT)["outcome"], "held:bind:Held")
        self.assertEqual(
            svc.status_snapshot()["targeted_holds"], {REPO + "#7": "Held:resolve-unavailable"}
        )

    def test_a_hint_that_cannot_read_the_pull_request_is_retried_and_a_finished_one_is_not_bound(
        self,
    ):
        chat = self.chat("session-aaaa")
        read = Read({7: self.bracket(chat) + " Fix"})
        svc = self.service([self.created()], read)
        read.failing = {7}
        with self.assertRaises(service.RetryHint):
            svc.reconcile_hint(self.HINT)
        read.failing, read.states = set(), {7: "closed"}
        self.assertEqual(svc.reconcile_hint(self.HINT)["outcome"], "reconciled")
        self.assertEqual(self.bound(chat), set())


if __name__ == "__main__":
    unittest.main()
