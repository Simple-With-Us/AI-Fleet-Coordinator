"""Tests for zulip_linkifiers.py:  the plan diff, and that TARGET's patterns link what CHECKS expect.

Zulip runs re2 and wraps each pattern so a match starts after whitespace or `'"(,:<` (or at the
start) and is not followed by a word character;  `linkify` mimics that wrapper and realm order with
Python's `re`, which agrees with re2 on these patterns (no backreferences or lookarounds inside).
"""

import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import zulip_linkifiers as L
from fleet_knobs.tests._fake import store_token


def expand(template: str, groups: dict) -> str:
    return re.sub(r"\{\+?(\w+)\}", lambda m: groups[m.group(1)], template)


def linkify(text: str) -> str | None:
    """The href of the first TARGET rule that matches `text`, in realm order after `order`, or None."""
    rules = [r for r in L.TARGET if r[0] != L.GENERIC_ID] + [
        r for r in L.TARGET if r[0] == L.GENERIC_ID
    ]
    for _, pattern, url in rules:
        match = re.search(r"(?:^|(?<=[\s'\"(,:<]))(?:" + pattern + r")(?!\w)", text)
        if match:
            return expand(url, match.groupdict())
    return None


class TargetTest(unittest.TestCase):
    def test_checks_render_as_expected(self):
        for text, href in L.CHECKS:
            with self.subTest(text=text):
                self.assertEqual(linkify(text), href)

    def test_no_false_links(self):
        for text in ("UTF-8", "SHA-256", "C-3PO", "fleetlink/", "see CC-12x", "bc-12"):
            with self.subTest(text=text):
                self.assertIsNone(linkify(text))

    def test_linear_rule_does_not_claim_sentry_ids(self):
        for project in L.SENTRY_PROJECTS:
            with self.subTest(project=project):
                self.assertIn("sentry.io", linkify(f"{project}-1A"))

    def test_patterns_use_no_lookaround(self):
        # Zulip compiles with RE2 and answers HTTP 400 to `(?<!`, `(?<=`, `(?!` and `(?=`, which stops
        # --apply part way.  Python's `re` accepts them, so the render tests above cannot notice.
        for _, pattern, _ in L.TARGET:
            with self.subTest(pattern=pattern):
                self.assertNotRegex(pattern, r"\(\?(?!P<|:)")

    def test_existing_ids_are_unique(self):
        ids = [rule_id for rule_id, _, _ in L.TARGET if rule_id is not None]
        self.assertEqual(len(ids), len(set(ids)))


class OrderTest(unittest.TestCase):
    def test_generic_rule_moves_last(self):
        live = [{"id": i} for i in (5117, L.GENERIC_ID, 6001)]
        self.assertEqual(L.order(live), [5117, 6001, L.GENERIC_ID])

    def test_already_last_needs_nothing(self):
        self.assertIsNone(L.order([{"id": 5117}, {"id": L.GENERIC_ID}]))

    def test_generic_rule_is_found_by_pattern_under_a_new_id(self):
        pattern = next(p for i, p, _ in L.TARGET if i == L.GENERIC_ID)
        live = [
            {"id": 5117, "pattern": "SWU/x"},
            {"id": 7001, "pattern": pattern},
            {"id": 6001, "pattern": "Y#(?P<id>[0-9]+)"},
        ]
        self.assertEqual(L.order(live), [5117, 6001, 7001])


class TeamDriftTest(unittest.TestCase):
    def test_no_drift(self):
        self.assertEqual(L.team_drift(list(L.LINEAR_TEAMS)), ([], []))

    def test_new_and_removed_teams(self):
        keys = [k for k in L.LINEAR_TEAMS if k != "AR"] + ["NEW"]
        self.assertEqual(L.team_drift(keys), (["NEW"], ["AR"]))


class LinearTeamKeysTest(unittest.TestCase):
    def run_with(self, **run):
        with (
            mock.patch.object(L.shutil, "which", return_value="/usr/bin/simple-board"),
            mock.patch.object(L.subprocess, "run", **run),
        ):
            return L.linear_team_keys()

    def test_keys_are_read_from_the_board_output(self):
        out = json.dumps({"teams": {"nodes": [{"key": "AFC"}, {"key": "C"}]}})
        proc = mock.Mock(stdout=out)
        self.assertEqual(self.run_with(return_value=proc), ["AFC", "C"])

    def test_runs_the_checked_simple_board_command(self):
        # #860 r4:  the guard checks shutil.which("simple-board"), so the subprocess must run
        # that command too — running the retired `board` would silently disable the team-drift check.
        out = json.dumps({"teams": {"nodes": [{"key": "AFC"}]}})
        with (
            mock.patch.object(L.shutil, "which", return_value="/usr/bin/simple-board"),
            mock.patch.object(L.subprocess, "run", return_value=mock.Mock(stdout=out)) as run,
        ):
            self.assertEqual(L.linear_team_keys(), ["AFC"])
        self.assertEqual(run.call_args[0][0][:3], ["simple-board", "api", "query"])

    def test_timeout_means_unavailable_not_a_crash(self):
        timeout = L.subprocess.TimeoutExpired(cmd="board", timeout=60)
        self.assertIsNone(self.run_with(side_effect=timeout))

    def test_unrunnable_board_means_unavailable(self):
        self.assertIsNone(self.run_with(side_effect=PermissionError("board")))

    def test_unparseable_output_means_unavailable(self):
        self.assertIsNone(self.run_with(return_value=mock.Mock(stdout="not json")))

    def test_missing_board_means_unavailable(self):
        with mock.patch.object(L.shutil, "which", return_value=None):
            self.assertIsNone(L.linear_team_keys())


class PlanTest(unittest.TestCase):
    def live(self, **overrides):
        rules = [
            #  A row with no id yet is a rule Zulip has numbered once it exists, so give it one here.
            {"id": i if i is not None else 9000 + n, "pattern": p, "url_template": u}
            for n, (i, p, u) in enumerate(L.TARGET)
        ]
        for rule in rules:
            rule.update(overrides.get(str(rule["id"]), {}))
        return rules

    def test_matching_live_rules_need_nothing(self):
        self.assertEqual(L.plan(self.live()), ([], []))

    def test_missing_rule_is_added(self):
        live = [r for r in self.live() if r["id"] != 5143]
        self.assertEqual([s[0] for s in L.plan(live)[0]], ["add"])

    def test_changed_rule_is_edited_and_extra_rule_reported(self):
        live = self.live(**{"5122": {"url_template": "https://example.invalid/{id}"}})
        live.append({"id": 9999, "pattern": "X#(?P<id>[0-9]+)", "url_template": "https://x/{id}"})
        steps, unlisted = L.plan(live)
        self.assertIn(("edit", 5122, *[(p, u) for i, p, u in L.TARGET if i == 5122][0]), steps)
        self.assertEqual([r["id"] for r in unlisted], [9999])

    def renumbered(self, old_id, new_id, **changes):
        live = self.live()
        rule = next(r for r in live if r["id"] == old_id)
        rule.update(id=new_id, **changes)
        return live

    def test_rule_renumbered_by_zulip_is_matched_by_pattern(self):
        self.assertEqual(L.plan(self.renumbered(5143, 7001)), ([], []))

    def test_renumbered_rule_with_a_stale_url_is_edited_under_its_new_id(self):
        live = self.renumbered(5122, 7002, url_template="https://example.invalid/{id}")
        steps, unlisted = L.plan(live)
        self.assertEqual([(s[0], s[1]) for s in steps], [("edit", 7002)])
        self.assertEqual(unlisted, [])

    def test_row_without_an_id_is_matched_by_pattern_not_added_again(self):
        row = (None, "NEW#(?P<id>[0-9]+)", "https://example.invalid/{id}")
        before = self.live()
        live = before + [{"id": 8000, "pattern": row[1], "url_template": row[2]}]
        with mock.patch.object(L, "TARGET", [*L.TARGET, row]):
            self.assertEqual(L.plan(live), ([], []))
            self.assertEqual([s[0] for s in L.plan(before)[0]], ["add"])


class FakeZulip:
    """Just enough of the realm API:  POST appends a rule, PATCH linkifiers reorders, and one POST can fail."""

    def __init__(self, live, fail_post=None):
        self.live = list(live)
        self.fail_post = fail_post
        self.posts = 0
        self.calls = []

    def linkifiers(self):
        return list(self.live)

    def call(self, method, path, data=None):
        self.calls.append((method, path))
        if method == "POST":
            self.posts += 1
            if self.posts == self.fail_post:
                raise L.ZulipError("POST realm/filters:  HTTP 400 refused")
            rule = {"id": 9000 + self.posts, **data}
            self.live.append(rule)
        elif method == "PATCH" and path == "realm/linkifiers":
            by_id = {rule["id"]: rule for rule in self.live}
            self.live = [by_id[i] for i in json.loads(data["ordered_linkifier_ids"])]
        return {}


class ApplyTest(unittest.TestCase):
    def two_missing(self):
        live = [
            {"id": i if i is not None else 9000 + n, "pattern": p, "url_template": u}
            for n, (i, p, u) in enumerate(L.TARGET)
            if i not in (5142, 5143)
        ]
        return FakeZulip(live, fail_post=2), live

    def test_failure_part_way_still_moves_the_generic_rule_last(self):
        zulip, live = self.two_missing()
        steps, _ = L.plan(live)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(L.ZulipError):
            L.apply_plan(zulip, steps, [])
        self.assertEqual(zulip.live[-1]["id"], L.GENERIC_ID)
        self.assertEqual(len(zulip.live), len(live) + 1)

    def test_rerun_after_a_failure_adds_only_what_is_left(self):
        zulip, live = self.two_missing()
        steps, _ = L.plan(live)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(L.ZulipError):
            L.apply_plan(zulip, steps, [])
        rerun, unlisted = L.plan(zulip.linkifiers())
        self.assertEqual([s[0] for s in rerun], ["add"])
        self.assertEqual(unlisted, [])
        zulip.fail_post = None
        with contextlib.redirect_stdout(io.StringIO()):
            L.apply_plan(zulip, rerun, [])
        self.assertEqual(L.plan(zulip.linkifiers()), ([], []))
        self.assertIsNone(L.order(zulip.linkifiers()))


class ZulipErrorTests(unittest.TestCase):
    def test_call_raises_zulip_error_not_system_exit(self):
        import urllib.error

        body = io.BytesIO(b'{"msg": "refused"}')
        err = urllib.error.HTTPError("https://x/api/v1/realm/filters", 400, "Bad Request", {}, body)
        zulip = L.Zulip("e", "k", L.REALM)
        with mock.patch.object(L.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(L.ZulipError) as caught:
                zulip.call("POST", "realm/filters", {"pattern": "P-X-1"})
        self.assertIsInstance(caught.exception, Exception)
        self.assertNotIsInstance(caught.exception, SystemExit)
        self.assertIn("HTTP 400", str(caught.exception))

    def test_main_reports_zulip_errors_with_exit_1_not_a_traceback(self):
        with (
            mock.patch.object(L, "credentials", return_value=("e", "k", L.REALM)),
            mock.patch.object(
                L.Zulip, "linkifiers", side_effect=L.ZulipError("GET x: HTTP 400 bad")
            ),
        ):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(L.main([]), 1)
            self.assertIn("zulip:", err.getvalue())


class CredentialTests(unittest.TestCase):
    """Writes use only the realm-admin bot (AFC-359);  no owner-key option exists."""

    @contextlib.contextmanager
    def real_reader(self, api, tokens=None):
        """The consumer's own store holds its scoped tokens;  the environment holds no copy.

        The store is the authority:  the account token comes from the host's approved store,  and
        a bound copy is used only when the token's own metadata proves the narrow grant.
        """
        client = L._infisical_reader()
        original = client.bounded_fetch_project
        folders = []
        home = pathlib.Path(tempfile.mkdtemp(prefix="linkifiers-store-"))
        self.addCleanup(shutil.rmtree, home, True)
        for account, token in (tokens or {}).items():
            store_token(home, account, token)

        def read(project, folder, env, **options):
            folders.append(folder)
            self.assertTrue(options["strict_records"])
            return original(
                project,
                folder,
                {**env, "FLEET_SECRETS_API": api.env["FLEET_SECRETS_API"]},
                **options,
            )

        with (
            mock.patch.dict(
                os.environ,
                {
                    "AGENT_SEAT": "CODEX",
                    "HOME": str(home),
                    "INFISICAL_FLEET_OPS_PROJECT_ID": api.project,
                },
                clear=True,
            ),
            mock.patch.object(client, "bounded_fetch_project", side_effect=read),
        ):
            yield folders

    def test_member_zulip_binding_reads_only_its_folder_with_the_real_worker(self):
        from fleet_knobs.tests._fake import ScopedReadAPI

        values = {
            "CODEX_ZULIP_EMAIL": "member@example.test",
            "CODEX_ZULIP_KEY": "public fixture",
            "CODEX_ZULIP_SITE": "https://realm.example.test/",
        }
        with ScopedReadAPI(values, project=str(uuid.uuid4()), path="/zulip") as api:
            with self.real_reader(api, {L.TOKEN_ACCOUNTS["/zulip"]: api.token}) as folders:
                self.assertEqual(
                    L.credentials(None),
                    (
                        values["CODEX_ZULIP_EMAIL"],
                        values["CODEX_ZULIP_KEY"],
                        "https://realm.example.test",
                    ),
                )
            self.assertEqual(folders, ["/zulip"] * 3)
            self.assertEqual(api.requests.count("/api/v2/service-token"), 3)
            self.assertEqual(len(api.requests), 6)
            self.assertTrue(
                all("secretPath=%2Fzulip&" in path for path in api.requests if "/raw/" in path)
            )

    def test_an_optional_secret_keeps_its_default_when_the_retry_grant_is_absent(self):
        """A retry folder with no grant on this host is not fatal:  the value is absent.

        The member grant is provisioned and carries the seat's email and key,  and the
        optional site secret is not in it.  The retry folder has no grant here,  so the
        site falls back to the documented default instead of the run ending.
        """
        from fleet_knobs.tests._fake import ScopedReadAPI

        values = {
            "CODEX_ZULIP_EMAIL": "member@example.test",
            "CODEX_ZULIP_KEY": "public fixture",
        }
        with ScopedReadAPI(values, project=str(uuid.uuid4()), path="/zulip") as api:
            with self.real_reader(api, {L.TOKEN_ACCOUNTS["/zulip"]: api.token}) as folders:
                self.assertEqual(
                    L.credentials(None),
                    (values["CODEX_ZULIP_EMAIL"], values["CODEX_ZULIP_KEY"], L.REALM),
                )
            # The retry folder is refused at its own binding,  so it is never read.
            self.assertEqual(folders, ["/zulip", "/zulip", "/zulip"])

    def test_a_missing_member_grant_is_fatal_and_names_the_account(self):
        """The first folder's grant is the one the consumer reads under:  it is required."""
        from fleet_knobs.tests._fake import ScopedReadAPI

        with ScopedReadAPI({}, project=str(uuid.uuid4()), path="/zulip") as api:
            with self.real_reader(api, {}) as folders:
                with self.assertRaises(SystemExit) as caught:
                    L.credentials(None)
                self.assertIn(L.TOKEN_ACCOUNTS["/zulip"], str(caught.exception))
                self.assertNotIn("public fixture", str(caught.exception))

    def test_a_partial_refusal_leaves_the_name_missing_and_not_the_account(self):
        """One folder refuses and the other answers empty:  the name is missing.

        The message then names the name the caller wanted,  not an account that did
        answer,  so the operator is never sent to provision the wrong grant.
        """
        from fleet_knobs.tests._fake import ScopedReadAPI

        with ScopedReadAPI({}, project=str(uuid.uuid4()), path="/") as api:
            with self.real_reader(api, {L.TOKEN_ACCOUNTS["/"]: api.token}) as folders:
                with self.assertRaises(SystemExit) as caught:
                    L.credentials(None)
                message = str(caught.exception)
                self.assertIn("CODEX_ZULIP_EMAIL", message)
                self.assertNotIn(L.TOKEN_ACCOUNTS["/zulip"], message)
                self.assertNotIn("public fixture", message)

    def test_member_root_binding_retries_with_the_same_real_reader(self):
        from fleet_knobs.tests._fake import ScopedReadAPI

        values = {
            "CODEX_ZULIP_EMAIL": "member@example.test",
            "CODEX_ZULIP_KEY": "public fixture",
            "CODEX_ZULIP_SITE": "https://realm.example.test/",
        }
        with ScopedReadAPI(values, project=str(uuid.uuid4()), path="/") as api:
            with self.real_reader(
                api,
                {
                    L.TOKEN_ACCOUNTS["/zulip"]: api.token,
                    L.TOKEN_ACCOUNTS["/"]: api.token,
                },
            ) as folders:
                self.assertEqual(
                    L.credentials(None),
                    (
                        values["CODEX_ZULIP_EMAIL"],
                        values["CODEX_ZULIP_KEY"],
                        "https://realm.example.test",
                    ),
                )
            self.assertEqual(folders, ["/zulip", "/"] * 3)
            self.assertEqual(api.requests.count("/api/v2/service-token"), 6)
            self.assertEqual(len(api.requests), 9)
            self.assertTrue(
                all("secretPath=%2F&" in path for path in api.requests if "/raw/" in path)
            )

    def test_member_retry_refuses_wrong_or_broader_grants_before_named_reads(self):
        from fleet_knobs.tests._fake import ScopedReadAPI

        cases = (
            {"workspace": str(uuid.uuid4())},
            {"scopes": [{"environment": "prod", "secretPath": "/other"}]},
            {
                "scopes": [
                    {"environment": "prod", "secretPath": folder} for folder in ("/zulip", "/")
                ]
            },
            {"permissions": ["read", "write"]},
            {"expiresAt": "2000-01-01T00:00:00Z"},
        )
        for metadata in cases:
            with (
                self.subTest(metadata=metadata),
                ScopedReadAPI(
                    {"CODEX_ZULIP_KEY": "public fixture"}, project=str(uuid.uuid4())
                ) as api,
            ):
                api.metadata_override = metadata
                with self.real_reader(
                    api,
                    {
                        L.TOKEN_ACCOUNTS["/zulip"]: api.token,
                        L.TOKEN_ACCOUNTS["/"]: api.token,
                    },
                ) as folders:
                    self.assertEqual(L._fleet_secret("CODEX_ZULIP_KEY"), "")
                self.assertEqual(folders, ["/zulip", "/"])
                self.assertEqual(api.requests, ["/api/v2/service-token"] * 2)

    def test_member_root_retry_requires_strict_named_row_proof(self):
        from fleet_knobs.tests._fake import ScopedReadAPI

        cases = (
            ({}, ("workspace",)),
            ({"secretPath": "/zulip"}, ()),
            ({"secretValueHidden": True}, ()),
        )
        for overrides, omissions in cases:
            with (
                self.subTest(overrides=overrides, omissions=omissions),
                ScopedReadAPI(
                    {"CODEX_ZULIP_KEY": "public fixture"}, project=str(uuid.uuid4())
                ) as api,
            ):
                api.record_override = overrides
                api.record_omissions = omissions
                with self.real_reader(
                    api,
                    {
                        L.TOKEN_ACCOUNTS["/zulip"]: api.token,
                        L.TOKEN_ACCOUNTS["/"]: api.token,
                    },
                ) as folders:
                    self.assertEqual(L._fleet_secret("CODEX_ZULIP_KEY"), "")
                self.assertEqual(folders, ["/zulip", "/"])
                self.assertEqual(api.requests.count("/api/v2/service-token"), 2)
                self.assertEqual(len(api.requests), 3)

    def run_main(self, *argv):
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                L.main(list(argv))
        return cm.exception.code

    def test_apply_without_admin_is_refused(self):
        self.assertEqual(self.run_main("--apply"), 2)

    def test_removed_owner_key_option_is_rejected(self):
        self.assertEqual(self.run_main("--apply", "--owner" + "-rc", "x"), 2)

    def test_admin_and_rc_are_mutually_exclusive(self):
        self.assertEqual(self.run_main("--admin", "--rc", "x"), 2)

    def test_the_environment_is_not_a_source_for_the_admin_credential(self):
        # The environment is never a source for a value:  the admin credential resolves from the
        # consumer's own scoped grant,  and a hand-set copy does not replace it.
        env = {
            "ZULIP_OPERATOR_EMAIL": "admin-bot@example.test",
            "ZULIP_OPERATOR_API_KEY": "k",
            "ZULIP_EMAIL": "member@example.test",
            "ZULIP_API_KEY": "m",
        }
        with (
            mock.patch.dict("os.environ", env),
            mock.patch.object(L, "_fleet_secret", return_value="") as fs,
        ):
            with self.assertRaises(SystemExit) as cm:
                L.credentials(None, admin=True)
        self.assertIn("/zulip_operator", str(cm.exception.code))
        # Every name resolves from the reader:  the environment supplied none of them.
        self.assertEqual(
            [call.args[0] for call in fs.call_args_list],
            ["ZULIP_OPERATOR_EMAIL", "ZULIP_OPERATOR_API_KEY", "ZULIP_OPERATOR_SITE"],
        )

    def test_admin_reads_only_its_exact_folder_with_the_real_bounded_worker(self):
        from fleet_knobs.tests._fake import ScopedReadAPI

        values = {
            "ZULIP_OPERATOR_EMAIL": "admin@example.test",
            "ZULIP_OPERATOR_API_KEY": "public fixture",
        }
        client = L._infisical_reader()
        original = client.bounded_fetch_project
        with ScopedReadAPI(values, project=str(uuid.uuid4()), path="/zulip_operator") as api:

            def read(project, folder, env, **options):
                return original(
                    project,
                    folder,
                    {**env, "FLEET_SECRETS_API": api.env["FLEET_SECRETS_API"]},
                    **options,
                )

            home = pathlib.Path(tempfile.mkdtemp(prefix="linkifiers-admin-"))
            self.addCleanup(shutil.rmtree, home, True)
            store_token(home, L.TOKEN_ACCOUNTS["/zulip_operator"], api.token)
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "HOME": str(home),
                        "INFISICAL_FLEET_OPS_PROJECT_ID": api.project,
                    },
                    clear=True,
                ),
                mock.patch.object(client, "bounded_fetch_project", side_effect=read),
            ):
                self.assertEqual(
                    L.credentials(None, admin=True)[:2],
                    (values["ZULIP_OPERATOR_EMAIL"], values["ZULIP_OPERATOR_API_KEY"]),
                )
                self.assertTrue(
                    all(
                        "secretPath=%2Fzulip_operator" in path
                        for path in api.requests
                        if "/raw/" in path
                    )
                )
                api.metadata_override = {"scopes": [{"environment": "prod", "secretPath": "/"}]}
                api.requests.clear()
                self.assertEqual(L._fleet_secret("ZULIP_OPERATOR_API_KEY"), "")
                self.assertEqual(api.requests, ["/api/v2/service-token"])

    def project_home(self, project=None):
        home = pathlib.Path(tempfile.mkdtemp(prefix="linkifiers-project-"))
        self.addCleanup(shutil.rmtree, home, True)
        if project:
            (home / ".simple-tools").mkdir()
            (home / ".simple-tools" / "fleet-ops-project-id").write_text(
                project + "\n", encoding="utf-8"
            )
        return home

    def test_the_project_id_comes_from_its_file_when_the_environment_has_none(self):
        project = str(uuid.uuid4())
        home = str(self.project_home(project))
        client = L._infisical_reader()
        reads = []

        def read(project_id, folder, _env, **options):
            reads.append((project_id, folder))
            return {"ZULIP_OPERATOR_EMAIL": "admin@example.test"}

        # Without HOME the account's own home folder is used, never `/`.
        for env in ({"HOME": home}, {}):
            reads.clear()
            with (
                self.subTest(env=sorted(env)),
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(os.path, "expanduser", return_value=home),
                mock.patch.object(L, "_own_token", return_value="public fixture"),
                mock.patch.object(client, "bounded_fetch_project", side_effect=read),
            ):
                self.assertEqual(L._fleet_secret("ZULIP_OPERATOR_EMAIL"), "admin@example.test")
                self.assertEqual(reads, [(project, "/zulip_operator")])

    def test_a_missing_project_id_is_not_reported_as_a_missing_credential(self):
        with mock.patch.dict(
            os.environ, {"HOME": str(self.project_home()), "AGENT_SEAT": "CODEX"}, clear=True
        ):
            for admin in (True, False):
                with self.subTest(admin=admin), self.assertRaises(SystemExit) as cm:
                    L.credentials(None, admin=admin)
                message = str(cm.exception.code)
                self.assertEqual(message.count("fleet-ops-project-id"), 1)
                self.assertIn("INFISICAL_FLEET_OPS_PROJECT_ID", message)
                self.assertNotIn("_ZULIP_EMAIL", message)
                self.assertNotIn("ZULIP_OPERATOR_EMAIL", message)

    def test_admin_without_credentials_exits_naming_the_folder(self):
        env = {
            k: "" for k in ("ZULIP_OPERATOR_EMAIL", "ZULIP_OPERATOR_API_KEY", "ZULIP_OPERATOR_SITE")
        }
        with (
            mock.patch.dict("os.environ", env),
            mock.patch.object(L, "_fleet_secret", return_value=""),
        ):
            with self.assertRaises(SystemExit) as cm:
                L.credentials(None, admin=True)
        self.assertIn("/zulip_operator", str(cm.exception.code))


if __name__ == "__main__":
    unittest.main()
