"""code_main_sync with real git: the stale-lock failure the server job hit, and everything it must leave alone (AFC-618)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fleet_lanes import code_main_sync as S

GIT = shutil.which("git") or "/usr/bin/git"


def run(args: list[str], cwd: Path) -> str:
    env = {"HOME": os.environ.get("HOME", ""), "PATH": os.environ["PATH"], "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e"}
    return subprocess.run([GIT, *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


REMOTE = "https://github.com/example-org/example-repo.git"
# Split so no secret scan takes this fake header for a real one:  gr_wf_file_put and gr_wf_files_put refuse
# credential-shaped file content (git-relay workflow_verbs.py), and the gitleaks workflow reads the PR's files.
SCHEME = "Bear" "er"


class SyncCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(os.path.realpath(self.tmp.name))
        self.code = self.home / "Code"
        self.code.mkdir()
        self.upstream = self.home / "upstream.git"
        run(["init", "-q", "--bare", "-b", "main", str(self.upstream)], self.home)
        seed = self.home / "seed"
        run(["clone", "-q", str(self.upstream), str(seed)], self.home)
        run(["commit", "-q", "--allow-empty", "-m", "one"], seed)
        run(["push", "-q", "origin", "HEAD:main"], seed)
        self.seed = seed
        self.repo = self.code / "Example"
        run(["clone", "-q", str(self.upstream), str(self.repo)], self.home)
        # The origin is a local bare repo, so no network is needed;  this one check is what it cannot pass.
        patcher = mock.patch.object(S, "remote_is_fleet_github", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        (self.seed / "new.txt").write_text("new\n", encoding="utf-8")
        run(["add", "new.txt"], seed)
        run(["commit", "-q", "-m", "two"], seed)
        run(["push", "-q", "origin", "HEAD:main"], seed)
        self.vars = {"HOME": str(self.home), "FLEET_CODE_ROOT": str(self.code), "FLEET_HOST_KIND": "mac",
                     "FLEET_LANE_GUARD_STATE_DIR": str(self.home / "state"), "GITHUB_TOKEN": "x",
                     "FLEET_SYNC_RELAY_URL": str(self.upstream),
                     "FLEET_PLACEMENT_EXCEPTIONS": str(self.home / "no-rows.json")}
        # Transport seam for the real local bare fixture; explicit relay tests still call the real builders.
        relay_env, relay_url = S.relay_git_env, S.relay_fetch_url
        def fixture_env(env, remote=None):
            if env.get("FLEET_SYNC_RELAY_URL") == str(self.upstream) and remote in (None, str(self.upstream)):
                return {"GIT_TERMINAL_PROMPT": "0"}
            return relay_env(env, remote)
        def fixture_url(env, repo):
            if env.get("FLEET_SYNC_RELAY_URL") == str(self.upstream):
                return str(self.upstream)
            return relay_url(env, repo)
        for attribute, replacement in (("relay_git_env", fixture_env), ("relay_fetch_url", fixture_url)):
            patcher = mock.patch.object(S, attribute, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.home / "no-rows.json").write_text('{"exceptions": []}\n', encoding="utf-8")
        self.lock = self.repo / ".git" / "index.lock"

    def sync(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = S.main(list(args), env=self.vars)
        return code, out.getvalue()

    def head(self) -> str:
        return run(["rev-parse", "HEAD"], self.repo)

    def origin(self) -> str:
        return run(["rev-parse", "HEAD"], self.seed)

    def age(self, path: Path, hours: float) -> None:
        when = time.time() - hours * 3600
        os.utime(path, (when, when))


class Basics(SyncCase):
    def test_status_does_not_refresh_the_index_even_if_the_host_enables_optional_locks(self) -> None:
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        tracked = self.repo / "new.txt"
        info = tracked.stat()
        os.utime(tracked, ns=(info.st_atime_ns, info.st_mtime_ns + 2_000_000_000))
        index = self.repo / ".git" / "index"
        before = index.read_bytes()
        with mock.patch.dict(os.environ, {"GIT_OPTIONAL_LOCKS": "1"}):
            code, out, err = S.git_full(self.repo, "status", "--porcelain=v1")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "")
        self.assertEqual(index.read_bytes(), before, "a background status must not rewrite the index")

    def test_fast_forward_runs_the_existing_post_merge_hook(self) -> None:
        marker = self.home / "post-merge-ran"
        hook = self.repo / ".git" / "hooks" / "post-merge"
        hook.write_text('#!/bin/sh\nprintf "ran\\n" > "' + str(marker) + '"\n', encoding="utf-8")
        hook.chmod(0o755)
        config_before = (self.repo / ".git" / "config").read_bytes()
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), self.origin())
        self.assertEqual(marker.read_text(encoding="utf-8"), "ran\n")
        self.assertEqual((self.repo / ".git" / "config").read_bytes(), config_before)

    def test_a_clean_clone_moves(self) -> None:
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), self.origin())
        self.assertIn("updated Example", out)

    def test_a_finished_run_writes_the_optional_stamp_and_a_dry_run_does_not(self) -> None:
        stamp = self.home / "state" / "code-main-sync.json"
        self.vars[S.ENV_CODE_SYNC_STATE] = str(stamp)
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        body = json.loads(stamp.read_text(encoding="utf-8"))
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["exit"], 0)
        self.assertEqual(stat.S_IMODE(stamp.stat().st_mode), 0o644)
        stamp.unlink()
        code, out = self.sync("--dry-run")
        self.assertEqual(code, 0, out)
        self.assertFalse(stamp.exists())

    def test_dirty_work_is_never_touched(self) -> None:
        (self.repo / "mine.txt").write_text("keep\n", encoding="utf-8")
        before = self.head()
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertEqual(self.head(), before)
        self.assertEqual((self.repo / "mine.txt").read_text(encoding="utf-8"), "keep\n")
        self.assertIn("dirty", out)

    def test_local_commits_are_never_touched(self) -> None:
        run(["commit", "-q", "--allow-empty", "-m", "local"], self.repo)
        before = self.head()
        code, out = self.sync()
        self.assertEqual((code, self.head()), (0, before))
        self.assertIn("ahead of or diverged", out)

    def test_a_clone_on_another_branch_is_left_alone(self) -> None:
        run(["switch", "-q", "-c", "codex/x"], self.repo)
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertEqual(run(["branch", "--show-current"], self.repo), "codex/x")
        self.assertIn("expected main", out)

    def test_a_detached_clone_is_left_alone(self) -> None:
        run(["switch", "-q", "--detach"], self.repo)
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("a detached HEAD", out)

    def test_a_folder_that_is_no_repo_is_not_counted_or_failed(self) -> None:
        (self.code / "Docs").mkdir()
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("note Docs: not a Git checkout", out)
        self.assertIn("skipped=0", out)

    def test_dry_run_changes_nothing(self) -> None:
        run(["fetch", "-q", "origin"], self.repo)
        before = self.head()
        code, out = self.sync("--dry-run")
        self.assertEqual((code, self.head()), (0, before))
        self.assertIn("would_update=1", out)


class StaleLock(SyncCase):
    def test_the_server_failure_is_diagnosed_when_a_lock_cannot_be_cleared(self) -> None:
        self.lock.write_text("", encoding="utf-8")
        self.age(self.lock, 200)
        with mock.patch.object(S, "lock_is_held", return_value=None):
            code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("fail Example: fast-forward exit=", out)
        self.assertIn("index.lock", out)
        self.assertTrue(self.lock.exists())

    def test_an_old_unheld_lock_is_cleared_and_the_clone_moves(self) -> None:
        self.lock.write_text("", encoding="utf-8")
        self.age(self.lock, 200)
        with mock.patch.object(S, "lock_is_held", return_value=False):
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), self.origin())
        self.assertFalse(self.lock.exists())
        self.assertIn("cleared Example", out)

    def test_a_young_lock_stays(self) -> None:
        self.lock.write_text("", encoding="utf-8")
        with mock.patch.object(S, "lock_is_held", return_value=False):
            code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertTrue(self.lock.exists())
        self.assertIn("keep Example", out)

    def test_a_held_lock_stays_however_old(self) -> None:
        self.lock.write_text("", encoding="utf-8")
        self.age(self.lock, 200)
        with mock.patch.object(S, "lock_is_held", return_value=True):
            code, _ = self.sync()
        self.assertEqual(code, 1)
        self.assertTrue(self.lock.exists())

    def test_real_lsof_sees_a_held_lock(self) -> None:
        if not any(os.access(p, os.X_OK) for p in ("/usr/bin/lsof", "/usr/sbin/lsof", "/bin/lsof")):
            self.skipTest("no lsof here")
        self.lock.write_text("", encoding="utf-8")
        self.assertIs(S.lock_is_held(self.lock), False)
        with open(self.lock, encoding="utf-8"):
            self.assertIs(S.lock_is_held(self.lock), True)

    def test_a_dry_run_never_clears(self) -> None:
        run(["fetch", "-q", "origin"], self.repo)
        self.lock.write_text("", encoding="utf-8")
        self.age(self.lock, 200)
        with mock.patch.object(S, "lock_is_held", return_value=False):
            _, out = self.sync("--dry-run")
        self.assertTrue(self.lock.exists())
        self.assertIn("would clear", out)


class Exceptions(SyncCase):
    def test_a_service_pinned_clone_is_left_alone_with_its_reason(self) -> None:
        rows = self.home / "rows.json"
        rows.write_text("""{"exceptions": [{"id": "pinned", "pattern": "{code}/Example", "class": "service", "creator": "b",
            "reason": "r", "decided_by": "CLAUDE", "decided_on": "2026-11-04", "expires": "2099-01-01", "hosts": ["mac"]}]}""",
                        encoding="utf-8")
        self.vars["FLEET_PLACEMENT_EXCEPTIONS"] = str(rows)
        before = self.head()
        code, out = self.sync()
        self.assertEqual((code, self.head()), (0, before))
        self.assertIn("exception pinned", out)


class OneBadClone(SyncCase):
    def test_it_does_not_stop_the_others(self) -> None:
        second = self.code / "Zed"
        run(["clone", "-q", str(self.upstream), str(second)], self.home)
        real = S.process_repo

        def flaky(repo, *a, **k):
            if repo.name == "Example":
                raise RuntimeError("boom")
            return real(repo, *a, **k)

        with mock.patch.object(S, "process_repo", flaky):
            code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("fail Example: RuntimeError", out)
        self.assertIn("Zed", out)


class Errors(unittest.TestCase):
    def test_only_fleet_github_origins_count(self) -> None:
        self.assertTrue(S.remote_is_fleet_github("https://github.com/Simple-With-Us/X.git"))
        self.assertTrue(S.remote_is_fleet_github("git@github.com:Simple-With-Us/Fleet-OPS.git"))
        self.assertFalse(S.remote_is_fleet_github("https://github.com/someone/X.git"))
        self.assertFalse(S.remote_is_fleet_github("/local/path.git"))

    def test_a_credential_in_git_stderr_is_not_logged(self) -> None:
        line = S._first_line("\nfatal: unable to access 'https://user:secret@github.com/a/b.git/': failed\n")
        self.assertNotIn("secret", line)


class RelayRoute(SyncCase):
    def bearer_file(self, mode: int = 0o600) -> Path:
        path = self.home / "seat-bearer"
        path.write_text("seat-bearer-value\n", encoding="utf-8")
        path.chmod(mode)
        return path

    def test_relay_route_sends_github_fetches_with_only_the_seat_bearer(self) -> None:
        path = self.bearer_file()
        out = S.relay_git_env({"FLEET_SYNC_RELAY_URL": "http://127.0.0.1:8471/", "FLEET_SYNC_BEARER_FILE": str(path)}, REMOTE)
        config = [(out[f"GIT_CONFIG_KEY_{i}"], out[f"GIT_CONFIG_VALUE_{i}"]) for i in range(int(out["GIT_CONFIG_COUNT"]))]
        self.assertIn(("url.http://127.0.0.1:8471/git/example-org/example-repo.git.insteadOf", REMOTE), config)
        self.assertIn(("http.http://127.0.0.1:8471/.extraHeader", f"Authorization: {SCHEME} seat-bearer-value"), config)
        self.assertIn(("http.followRedirects", "false"), config)
        self.assertIn(("credential.helper", ""), config)
        self.assertEqual(out["GIT_TERMINAL_PROMPT"], "0")

    def header(self, out: dict) -> str:
        count = int(out["GIT_CONFIG_COUNT"])
        return next(out[f"GIT_CONFIG_VALUE_{i}"] for i in range(count) if out[f"GIT_CONFIG_KEY_{i}"].endswith(".extraHeader"))

    def test_the_environment_bearer_comes_first(self) -> None:
        path = self.bearer_file()
        out = S.relay_git_env({"FLEET_SYNC_RELAY_URL": "http://127.0.0.1:8471", "FLEET_SYNC_BEARER_FILE": str(path),
                               "SIMPLE_TOOLS_BEARER": "from-the-environment"}, REMOTE)
        self.assertEqual(self.header(out), f"Authorization: {SCHEME} from-the-environment")

    def test_a_bearer_with_an_equals_sign_is_kept_whole(self) -> None:
        path = self.home / "seat-bearer"
        for text, wanted in (("abc=def==\n", "abc=def=="), ("TOKEN=abc=def\n", "abc=def"), ("plain\n", "plain")):
            path.write_text(text, encoding="utf-8")
            path.chmod(0o600)
            out = S.relay_git_env({"FLEET_SYNC_RELAY_URL": "http://127.0.0.1:8471", "FLEET_SYNC_BEARER_FILE": str(path)}, REMOTE)
            self.assertEqual(self.header(out), f"Authorization: Bearer {wanted}", text)

    def test_relay_route_refuses_what_could_leak_the_bearer(self) -> None:
        path = self.bearer_file()
        cases = (
            {"FLEET_SYNC_RELAY_URL": "http://relay.example", "FLEET_SYNC_BEARER_FILE": str(path)},
            {"FLEET_SYNC_RELAY_URL": "", "FLEET_SYNC_BEARER_FILE": str(path)},
            {"FLEET_SYNC_RELAY_URL": "https://relay.example", "FLEET_SYNC_BEARER_FILE": ""},
            {"FLEET_SYNC_RELAY_URL": "https://relay.example", "FLEET_SYNC_BEARER_FILE": str(self.home / "missing")},
        )
        with contextlib.redirect_stdout(io.StringIO()):
            for case in cases:
                self.assertIsNone(S.relay_git_env(case, REMOTE), case)
            path.chmod(0o644)
            self.assertIsNone(S.relay_git_env({"FLEET_SYNC_RELAY_URL": "https://relay.example", "FLEET_SYNC_BEARER_FILE": str(path)}, REMOTE))

    def route_vars(self) -> None:
        self.vars.update({"FLEET_SYNC_RELAY_URL": "http://127.0.0.1:8471", "FLEET_SYNC_BEARER_FILE": str(self.bearer_file())})

    def with_github_origin(self):
        """The clone's origin is a local bare repo, so the route's view of it is patched, and real git keeps fetching locally."""
        patcher = mock.patch.object(S, "origin_repo", return_value="example-org/example-repo")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_fetch_takes_the_configured_route_and_the_bearer_is_never_logged(self) -> None:
        self.route_vars()
        self.with_github_origin()
        real = S.git_full
        seen: list[dict] = []

        def fake(repo, *args, **kwargs):
            if args[0] in ("fetch", "merge"):
                seen.append(dict(kwargs.pop("extra_env", None) or {}))  # the local bare origin needs no relay
            return real(repo, *args, **kwargs)

        with mock.patch.object(S, "git_full", fake):
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), self.origin())
        self.assertEqual(len(seen), 2, "one fetch, with no plain attempt first, and one merge")
        self.assertIn("seat-bearer-value", str(seen[0]))
        self.assertIn("seat-bearer-value", str(seen[1]), "the merge takes the same route as the fetch")
        self.assertNotIn("seat-bearer-value", out)

    def test_an_unusable_route_fails_the_clone_with_no_other_fetch(self) -> None:
        self.vars.update({"FLEET_SYNC_RELAY_URL": "http://127.0.0.1:8471", "FLEET_SYNC_BEARER_FILE": str(self.home / "missing")})
        self.with_github_origin()
        real = S.git_full

        def fake(repo, *args, **kwargs):
            self.assertNotEqual(args[0], "fetch", "no fetch may run outside the configured route")
            return real(repo, *args, **kwargs)

        with mock.patch.object(S, "git_full", fake):
            code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("configured but not usable", out)
        self.assertNotIn("github route: own-seat relay", out)
        self.assertNotEqual(self.head(), self.origin())

    def test_per_clone_unusable_origin_fails_inside_process_repo_when_job_preflight_passes(self) -> None:
        self.route_vars()
        real = S.git_full

        def fake(repo, *args, **kwargs):
            self.assertNotEqual(args[0], "fetch", "no fetch may run when per-clone origin_repo is None")
            return real(repo, *args, **kwargs)

        with mock.patch.object(S, "git_full", fake):
            code, out = self.sync()
        self.assertEqual(code, 1, out)
        self.assertIn("github route: own-seat relay configured", out)
        self.assertIn("configured but not usable", out)
        self.assertNotEqual(self.head(), self.origin())

    def test_bad_host_route_is_one_job_failure_without_clone_alerts(self) -> None:
        for route in ({}, {"FLEET_SYNC_RELAY_URL": "https://relay.example"},
                      {"FLEET_SYNC_RELAY_URL": "http://relay.example", "SIMPLE_TOOLS_BEARER": "fixture"}):
            with self.subTest(route=route):
                self.vars.pop("FLEET_SYNC_RELAY_URL", None)
                self.vars.update(route)
                stamp = self.home / "sync-state.json"
                self.vars[S.ENV_CODE_SYNC_STATE] = str(stamp)
                with mock.patch.object(S, "process_repo") as process, mock.patch.object(S, "alert_problems") as alert:
                    code, out = self.sync()
                self.assertEqual(code, 1, out)
                self.assertEqual(json.loads(stamp.read_text())["ok"], False)
                process.assert_not_called()
                alert.assert_not_called()
                self.assertNotIn("Agents must work in lanes", out)
                self.assertNotIn("github route: own-seat relay", out)
                self.assertEqual(out.count("fail job:"), 1)

    def test_dry_run_needs_no_host_route_and_reports_no_active_github_route(self) -> None:
        self.vars.pop("FLEET_SYNC_RELAY_URL")
        with mock.patch.object(S, "relay_git_env", side_effect=AssertionError("dry-run loaded a bearer")):
            code, out = self.sync("--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("github route: unused", out)

    def test_an_origin_git_will_not_resolve_to_the_route_fails_with_no_fetch(self) -> None:
        self.route_vars()
        self.with_github_origin()
        real = S.git_full

        def fake(repo, *args, **kwargs):
            self.assertNotEqual(args[0], "fetch", "no fetch may run outside the configured route")
            if args[0] == "ls-remote":
                return 0, "https://github.com/example-org/example-repo.git", ""
            return real(repo, *args, **kwargs)

        with mock.patch.object(S, "git_full", fake):
            code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("does not resolve to the relay route", out)

    def test_the_relay_route_never_looks_up_an_owner_token(self) -> None:
        self.route_vars()
        self.with_github_origin()
        real = S.git_full

        def fake(repo, *args, **kwargs):
            if args[0] in ("fetch", "-c"):
                kwargs.pop("extra_env", None)
            return real(repo, *args, **kwargs)

        with mock.patch.object(S, "resolve_github_token", side_effect=AssertionError("owner token looked up")), \
                mock.patch.object(S, "git_full", fake):
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertIn("github route: own-seat relay", out)

    def test_every_accepted_origin_form_resolves_to_the_route_in_real_git(self) -> None:
        """Including the forms a list of URL patterns misses:  an embedded login, a case-variant host, an explicit port."""
        route = {"FLEET_SYNC_RELAY_URL": "http://127.0.0.1:8471", "FLEET_SYNC_BEARER_FILE": str(self.bearer_file())}
        for origin in (
            "https://github.com/a/b.git",
            "https://github.com/a/b",
            "https://github.com/a/b.git/",
            "git@github.com:a/b.git",
            "ssh://git@github.com/a/b.git",
            "https://synthetic-login@github.com/a/b.git",
            "https://GitHub.com/a/b.git",
            "ssh://git@github.com:22/a/b.git",
        ):
            env = S.relay_git_env(route, origin)
            self.assertIsNotNone(env, origin)
            result = subprocess.run([GIT, "ls-remote", "--get-url", origin], capture_output=True, text=True, check=True,
                                    env={**os.environ, **env})
            self.assertEqual(result.stdout.strip(), "http://127.0.0.1:8471/git/a/b.git", origin)

    def test_an_origin_that_is_not_one_github_repo_is_refused(self) -> None:
        route = {"FLEET_SYNC_RELAY_URL": "http://127.0.0.1:8471", "FLEET_SYNC_BEARER_FILE": str(self.bearer_file())}
        with contextlib.redirect_stdout(io.StringIO()):
            for origin in ("https://example.com/a/b.git", "https://github.com/a", "https://github.com/a/b/c.git",
                           "https://github.com/../b.git", "git@example.com:a/b.git", "/a/local/path", "git@github.com"):
                self.assertIsNone(S.relay_git_env(route, origin), origin)

    def test_a_fleet_owner_reaches_the_relay_in_its_canonical_case(self) -> None:
        # The relay matches a seat's repos exactly, so a lower-case origin owner was refused before this.
        self.assertEqual(set(S.CANONICAL_OWNERS), S.FLEET_OWNERS)
        for key, canonical in S.CANONICAL_OWNERS.items():
            for spelled in (key, key.upper(), canonical):
                for origin in (f"https://github.com/{spelled}/Some-Repo.git", f"git@github.com:{spelled}/Some-Repo.git"):
                    self.assertEqual(S.origin_repo(origin), f"{canonical}/Some-Repo", origin)
        self.assertEqual(S.origin_repo("https://github.com/Other-Org/Some-Repo.git"), "Other-Org/Some-Repo")

    def test_without_the_relay_no_fetch_or_credential_lookup_can_start(self) -> None:
        self.vars.pop("FLEET_SYNC_RELAY_URL")
        real = S.git_full

        def fake(repo, *args, **kwargs):
            self.assertNotEqual(args[0], "fetch")
            return real(repo, *args, **kwargs)

        with mock.patch.object(S, "git_full", fake), mock.patch.object(
            S, "resolve_github_token", side_effect=AssertionError("credential lookup")
        ):
            code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("required own-seat relay route is not configured", out)
        self.assertNotEqual(self.head(), self.origin())


class Source(unittest.TestCase):
    def test_no_host_path_in_the_source(self) -> None:
        text = Path(S.__file__).read_text(encoding="utf-8")
        for mark in ("/mnt/", "/root/"):
            self.assertNotIn(mark, text)


class DirtyAlertTests(unittest.TestCase):
    """AFC-677:  dirty or failing Code clones are posted to Zulip, once per change or per day."""

    ENV = {"ZULIP_SITE": "https://z.example", "ZULIP_EMAIL": "bot@z.example", "ZULIP_API_KEY": "k" * 32,
           "FLEET_SYNC_ALERT_STREAM": "s", "FLEET_SYNC_ALERT_TOPIC": "t"}

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.posts: list[dict] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _alert(self, problems, now, env=None):
        def post(site, email, key, fields):
            self.posts.append(dict(fields))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return S.alert_problems(problems, self.ENV if env is None else env, self.state, now=now, post=post)

    def test_posts_on_change_and_daily_repeat_only(self) -> None:
        p = [("Clutch", "dirty (2 paths)")]
        self.assertTrue(self._alert(p, 1000))
        self.assertTrue(self.posts[0]["content"].startswith("[GB-ORACLE \U0001f4c1OPS]\n"))
        self.assertIn("`Clutch`: dirty (2 paths)", self.posts[0]["content"])
        self.assertIn("\u00a0 ", self.posts[0]["content"])
        self.assertEqual((self.posts[0]["to"], self.posts[0]["topic"]), ("s", "t"))
        self.assertFalse(self._alert(p, 2000))                      # same set, same day:  quiet
        self.assertTrue(self._alert(p + [("AI-Fleet-Coordinator", "dirty (1 path)")], 3000))  # set changed
        self.assertTrue(self._alert(p + [("AI-Fleet-Coordinator", "dirty (1 path)")], 3000 + S.ALERT_REPEAT_S))
        self.assertFalse(self._alert([], 4000 + S.ALERT_REPEAT_S))   # all clean:  nothing posted
        self.assertEqual(len(self.posts), 3)

    def test_unconfigured_or_failing_zulip_never_raises(self) -> None:
        self.assertFalse(self._alert([("X", "dirty (1 path)")], 1, env={}))
        def boom(*a):
            raise OSError("down")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(S.alert_problems([("X", "dirty (1 path)")], self.ENV, self.state, now=1, post=boom))

    def test_bad_state_file_or_unwritable_state_never_raises(self) -> None:
        for raw in ("null", "[1]", '{"problems": ["X"], "at": "soon"}', "{"):
            (self.state / S.ALERT_STATE).write_text(raw)
            self.assertTrue(self._alert([("X", "dirty (1 path)")], S.ALERT_REPEAT_S + 10))
        self.state = self.state / "missing" / "deeper"
        self.state.parent.mkdir()
        self.state.parent.chmod(0o500)
        try:
            self.assertTrue(self._alert([("Y", "dirty (1 path)")], 20))
        finally:
            self.state.parent.chmod(0o700)

    def test_zulip_post_refuses_redirects_and_plain_http(self) -> None:
        import urllib.error
        import urllib.request

        with self.assertRaises(ValueError):
            S._zulip_post("http://z.example", "e", "k", {})
        seen = []

        class Opener:
            def __init__(self, *handlers):
                seen.extend(handlers)

            def open(self, req, timeout=None):
                raise urllib.error.URLError("stop")

        orig = urllib.request.build_opener
        urllib.request.build_opener = lambda *h: Opener(*h)
        try:
            with self.assertRaises(urllib.error.URLError):
                S._zulip_post("https://z.example", "e", "k", {"a": "b"})
        finally:
            urllib.request.build_opener = orig
        handler = seen[0]()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/"))


if __name__ == "__main__":
    unittest.main()


class VanishedUpstream(SyncCase):
    """AFC-952:  a clone whose upstream is a remote branch that no longer exists."""

    def gone_upstream(self) -> None:
        run(["push", "-q", "origin", "HEAD:refs/heads/gone"], self.seed)
        run(["fetch", "-q", "origin"], self.repo)
        run(["branch", "--set-upstream-to=origin/gone", "main"], self.repo)
        run(["push", "-q", "origin", "--delete", "gone"], self.seed)
        run(["fetch", "-q", "--prune", "origin"], self.repo)

    def test_the_repair_the_doctor_points_at_clears_the_failure(self) -> None:
        self.gone_upstream()
        self.assertEqual(S.checkout_state(self.repo)[2], "", "the upstream should be gone")
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), self.origin(), "the clone should have moved to main")

    def test_a_dirty_tree_is_never_touched(self) -> None:
        self.gone_upstream()
        (self.repo / "dirty.txt").write_text("mine\n", encoding="utf-8")
        before = self.head()
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), before, "a dirty tree must not be moved")


class AgentConfig(SyncCase):
    """The managed agent config has to reach the host without a hand run (AFC-370)."""

    def afc_clone(self) -> Path:
        """A second clone that moves with the upstream, so the AFC checkout advances."""
        clone = self.code / S.AGENT_CONFIG_CLONE
        run(["clone", "-q", str(self.upstream), str(clone)], self.home)
        run(["commit", "-q", "--allow-empty", "-m", "three"], self.seed)
        run(["push", "-q", "origin", "HEAD:main"], self.seed)
        return clone

    def test_the_managed_config_is_reconciled_after_the_afc_checkout_moves(self) -> None:
        self.afc_clone()
        with mock.patch.object(S, "reconcile_agent_config", return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(reconcile.call_count, 1)
        self.assertEqual(reconcile.call_args.args[0], self.code)
        self.assertIn("agent-config: ok", out)

    def test_no_reconcile_when_the_afc_checkout_stays_put(self) -> None:
        self.afc_clone()
        with mock.patch.object(S, "reconcile_agent_config", return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
            self.assertEqual(code, 0, out)
            self.assertEqual(reconcile.call_count, 1)
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertEqual(reconcile.call_count, 1, "a checkout that did not move must not reconcile")
        self.assertNotIn("agent-config:", out)

    def test_a_reconcile_that_cannot_reconcile_fails_the_job(self) -> None:
        self.afc_clone()
        with mock.patch.object(S, "reconcile_agent_config", return_value=(False, "managed config still drifts (1 drift)")):
            code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("agent-config: fail", out)

    def test_a_dry_run_never_reconciles(self) -> None:
        self.afc_clone()
        with mock.patch.object(S, "reconcile_agent_config", return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync("--dry-run")
        self.assertEqual(code, 0, out)
        self.assertEqual(reconcile.call_count, 0)


class ReconcileCommand(unittest.TestCase):
    """The reconciler call itself:  the checkout is the import path, and every failure is a failure."""

    def scripts(self, root: Path) -> Path:
        scripts = root / S.AGENT_CONFIG_CLONE / "scripts"
        (scripts / "fleet_agent_config").mkdir(parents=True)
        return scripts

    def run_reconcile(self, root: Path, **kwargs) -> tuple[bool, str, mock.Mock]:
        runner = mock.Mock(**kwargs)
        with mock.patch.object(S.subprocess, "run", runner):
            ok, detail = S.reconcile_agent_config(root, env={"HOME": str(root), "PATH": os.environ["PATH"]})
        return ok, detail, runner

    def test_it_runs_the_reconciler_from_the_checkout_that_moved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = self.scripts(root)
            proc = mock.Mock(returncode=0, stdout=json.dumps({"ok": True, "applied": ["hooks:clutch"], "summary": "no drift"}).encode())
            ok, detail, runner = self.run_reconcile(root, return_value=proc)
        self.assertTrue(ok)
        self.assertIn("hooks:clutch", detail)
        command = runner.call_args.args[0]
        self.assertEqual(command[1:], ["-m", "fleet_agent_config", "reconcile", "--apply", "--json"])
        self.assertEqual(runner.call_args.kwargs["cwd"], str(scripts))
        self.assertEqual(runner.call_args.kwargs["env"]["PYTHONPATH"], str(scripts))

    def test_drift_that_survives_the_apply_is_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.scripts(root)
            proc = mock.Mock(returncode=1, stdout=json.dumps({"ok": False, "summary": "1 drift"}).encode())
            ok, detail, _runner = self.run_reconcile(root, return_value=proc)
        self.assertFalse(ok)
        self.assertIn("1 drift", detail)

    def test_an_unexpected_exit_is_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.scripts(root)
            proc = mock.Mock(returncode=64, stdout=b"")
            ok, detail, _runner = self.run_reconcile(root, return_value=proc)
        self.assertFalse(ok)
        self.assertIn("exit=64", detail)

    def test_a_result_that_cannot_be_read_is_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.scripts(root)
            proc = mock.Mock(returncode=0, stdout=b"not json")
            ok, detail, _runner = self.run_reconcile(root, return_value=proc)
        self.assertFalse(ok)
        self.assertIn("readable", detail)

    def test_a_timeout_is_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.scripts(root)
            ok, detail, _runner = self.run_reconcile(root, side_effect=subprocess.TimeoutExpired(cmd="x", timeout=1))
        self.assertFalse(ok)
        self.assertIn("timed out", detail)

    def test_a_reconciler_that_cannot_start_is_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.scripts(root)
            ok, detail, _runner = self.run_reconcile(root, side_effect=OSError("no python"))
        self.assertFalse(ok)
        self.assertIn("could not start", detail)

    def test_a_host_without_the_checkout_reconciles_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok, detail, runner = self.run_reconcile(root)
        self.assertTrue(ok)
        self.assertIn("nothing to reconcile", detail)
        runner.assert_not_called()


class FakeClock:
    """The sweep's clock, moved by hand, so a deadline is tested without waiting (AFC-957)."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class SweepDeadline(SyncCase):
    """AFC-957:  a slow sweep ends itself with its summary, problem record and stamp instead of being killed."""

    def setUp(self) -> None:
        super().setUp()
        self.clock = FakeClock()
        patcher = mock.patch.object(S, "_clock", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.second = self.code / "Zed"
        run(["clone", "-q", str(self.upstream), str(self.second)], self.home)
        run(["reset", "-q", "--hard", "HEAD~1"], self.second)
        self.stamp = self.home / "state" / "code-main-sync.json"
        self.vars[S.ENV_CODE_SYNC_STATE] = str(self.stamp)
        self.problems_file = self.home / "state" / S.PROBLEMS_STATE

    def slow(self, seconds: float):
        real = S.process_repo

        def slow(repo, *args, **kwargs):
            real(repo, *args, **kwargs)
            self.clock.now += seconds
        return mock.patch.object(S, "process_repo", slow)

    def test_a_spent_budget_stops_new_clones_but_still_reports(self) -> None:
        (self.home / "state").mkdir()
        self.problems_file.write_text(json.dumps({"problems": [{"clone": "Zed", "reason": "dirty (1 path)"},
                                                               {"clone": "Gone", "reason": "dirty (2 paths)"}]}))
        zed_before = run(["rev-parse", "HEAD"], self.second)
        with self.slow(S.SWEEP_BUDGET_S - S.TIMEOUT + 1), mock.patch.object(S, "alert_problems") as alert:
            code, out = self.sync()
        self.assertEqual(code, 1, "a clone the sweep never reached may have needed to move")
        self.assertEqual(self.head(), self.origin())
        self.assertEqual(run(["rev-parse", "HEAD"], self.second), zed_before, "no clone starts after the budget")
        self.assertIn("deadline: the sweep budget is spent;  1 clone(s) not started: Zed", out)
        self.assertIn("summary: updated=1 current=0 would_update=0 skipped=0 failed=0 unvisited=1\n", out)
        record = json.loads(self.problems_file.read_text(encoding="utf-8"))
        self.assertEqual((record["complete"], record["unvisited"]), (False, ["Zed"]))
        self.assertEqual(record["problems"], [{"clone": "Zed", "reason": "dirty (1 path)"}],
                         "an unreached clone keeps its saved problem, and only an unreached one does")
        self.assertEqual(alert.call_args.args[0], [("Zed", "dirty (1 path)")], "a short sweep never shrinks the alert set")
        self.assertEqual(json.loads(self.stamp.read_text(encoding="utf-8"))["exit"], 1)

    def test_a_complete_sweep_keeps_its_summary_line_unchanged(self) -> None:
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertIn("summary: updated=2 current=0 would_update=0 skipped=0 failed=0\n", out)
        self.assertNotIn("unvisited", out)
        self.assertNotIn("deadline:", out)
        record = json.loads(self.problems_file.read_text(encoding="utf-8"))
        self.assertEqual((record["complete"], record["unvisited"], record["problems"]), (True, [], []))

    def test_the_loops_deadline_shortens_the_budget(self) -> None:
        (self.code / "Docs").mkdir()  # a plain folder is never synced, so it is never counted as not reached
        self.vars[S.ENV_SWEEP_DEADLINE] = f"{time.time() + S.TIMEOUT - 30:.0f}"
        before = self.head()
        code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertEqual(self.head(), before)
        self.assertIn("2 clone(s) not started: Example, Zed", out)
        self.assertIn("unvisited=2", out)
        self.assertEqual(json.loads(self.stamp.read_text(encoding="utf-8"))["ok"], False)

    def test_an_unusable_loop_deadline_is_ignored(self) -> None:
        for raw in ("soon", "nan", "inf", f"{time.time() + 10 * S.SWEEP_KILL_S:.0f}"):
            with self.subTest(raw=raw):
                self.vars[S.ENV_SWEEP_DEADLINE] = raw
                code, out = self.sync()
                self.assertEqual(code, 0, out)
                self.assertIn("deadline: the loop's deadline is unusable", out)
                self.assertNotIn("unvisited", out)

    def timed_git(self, seconds: float, calls: list):
        """Make every git call of the sync seem to take `seconds`, and note each call's cut timeout and its limit."""
        real_run = subprocess.run

        def timed(args, *rest, **kwargs):
            if args and args[0] == S.GIT:
                self.assertIsNotNone(S._git_deadline, "every git call of a sweep is cut")
                limit = S._git_deadline + S.GIT_GRACE_S - self.clock.now
                calls.append((tuple(args[3:5]), kwargs["timeout"], limit))
                self.clock.now += seconds
            return real_run(args, *rest, **kwargs)
        return mock.patch.object(S.subprocess, "run", timed)

    def test_a_clone_in_flight_stops_before_its_write_once_the_cut_is_near(self) -> None:
        """A clone makes a dozen git calls, each allowed TIMEOUT:  each is cut, and the write never starts late."""
        self.assertEqual(S._git_timeout(S.TIMEOUT), S.TIMEOUT, "outside a sweep nothing is cut")
        self.vars[S.ENV_SWEEP_DEADLINE] = f"{time.time() + S.TIMEOUT + 30:.0f}"
        before = self.head()
        calls: list = []
        with self.timed_git(50, calls):
            code, out = self.sync()
        self.assertEqual(code, 1, out)
        self.assertEqual(calls[0][1], S.TIMEOUT)
        for _args, timeout, limit in calls:
            self.assertLessEqual(timeout, max(1.0, limit), calls)
        self.assertEqual(calls[-1][1], 1.0, "past the grace every read gets one second")
        self.assertNotIn(("merge", "--ff-only"), [args for args, _, _ in calls], "the fast-forward never started")
        self.assertIn("stop Example: too little of the sweep budget is left to fast-forward", out)
        self.assertEqual(self.head(), before)
        self.assertFalse(self.lock.exists())
        self.assertEqual(run(["status", "--porcelain"], self.repo), "")
        self.assertIn("2 clone(s) not finished or not started: Example, Zed", out)
        self.assertIn("summary: updated=0 current=0 would_update=0 skipped=0 failed=0 unvisited=2\n", out)
        record = json.loads(self.problems_file.read_text(encoding="utf-8"))
        self.assertEqual((record["complete"], record["unvisited"]), (False, ["Example", "Zed"]))
        self.assertIsNone(S._git_deadline, "the cut ends with the sweep")
        self.assertEqual(S._git_timeout(S.TIMEOUT), S.TIMEOUT)

    def test_a_write_that_starts_gets_at_least_the_write_minimum(self) -> None:
        self.vars[S.ENV_SWEEP_DEADLINE] = f"{time.time() + S.TIMEOUT + 30:.0f}"
        calls: list = []
        with self.timed_git(5, calls):
            code, out = self.sync()
        self.assertIn("updated Example", out)
        merges = [timeout for args, timeout, _ in calls if args == ("merge", "--ff-only")]
        self.assertEqual(len(merges), 1, calls)
        self.assertGreaterEqual(merges[0], S.WRITE_MIN_S)
        self.assertEqual(self.head(), self.origin())
        self.assertIn("1 clone(s) not started: Zed", out)
        self.assertEqual(code, 1, out)

    def test_a_git_call_the_cut_ends_stops_the_clone_instead_of_failing_it(self) -> None:
        def slow(*_args, **kwargs):
            raise subprocess.TimeoutExpired("git", kwargs["timeout"])

        with mock.patch.object(S, "_git_deadline", self.clock.now), mock.patch.object(S.subprocess, "run", slow):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(S.SweepOutOfTime):
                S.git_full(self.repo, "status")
            self.assertIn("stop Example: the sweep budget ran out during git status", out.getvalue())
        with mock.patch.object(S.subprocess, "run", slow):
            # Outside a sweep, or under a timeout the cut did not shorten, a slow git is still a failure.
            self.assertEqual(S.git_full(self.repo, "status"), (124, "", "timed out"))

    def test_outside_a_sweep_a_write_is_never_stopped(self) -> None:
        self.assertIsNone(S._git_deadline)
        S.ensure_time_for_write(self.repo, "fast-forward")

    def test_a_dry_run_writes_no_record(self) -> None:
        with self.slow(S.SWEEP_BUDGET_S):
            code, out = self.sync("--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("unvisited=1", out)
        self.assertFalse(self.problems_file.exists())
        self.assertFalse(self.stamp.exists())


class ProblemRecord(SyncCase):
    """AFC-957:  the problem clones are recorded for the doctor and Muster even with no Zulip route."""

    def test_a_dirty_clone_names_its_first_untracked_paths_and_never_their_contents(self) -> None:
        for name in ("d.txt", "c.txt", "b.txt", "a.txt"):
            (self.repo / name).write_text("private-sentinel content\n", encoding="utf-8")
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        reason = "dirty (4 paths, 4 untracked: `a.txt`, `b.txt`, `c.txt` and 1 more)"
        self.assertIn(f"skip Example: working tree is {reason}", out)
        self.assertIn("alert: Zulip is not configured", out)
        path = self.home / "state" / S.PROBLEMS_STATE
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(record["schema"], 1)
        self.assertEqual((record["complete"], record["unvisited"]), (True, []))
        self.assertEqual(record["problems"], [{"clone": "Example", "reason": reason}])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn("private-sentinel", out + path.read_text(encoding="utf-8"))
        self.assertEqual([p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_a_tracked_change_alone_names_no_path(self) -> None:
        tracked = self.repo / "tracked.txt"
        tracked.write_text("one\n", encoding="utf-8")
        run(["add", "tracked.txt"], self.repo)
        code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertIn("skip Example: working tree is dirty (1 path)\n", out)

    def test_an_unwritable_state_folder_never_fails_the_record(self) -> None:
        # Under a regular file, so the folder cannot be made by any user, root included.
        blocker = self.home / "not-a-folder"
        blocker.write_text("", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            S.write_problems_state(blocker / "state", [("X", "dirty (1 path)")], [])
            S.mark_reconcile_pending(blocker / "state")
            S.clear_reconcile_pending(blocker / "state")
        self.assertIn("problems: state write failed (NotADirectoryError)", out.getvalue())
        self.assertIn("agent-config: pending marker write failed", out.getvalue())
        self.assertIn("agent-config: pending marker removal failed", out.getvalue())
        self.assertFalse(S.reconcile_pending(blocker / "state"))

    def test_a_linked_state_folder_is_refused_and_nothing_is_written_through_it(self) -> None:
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        (self.home / "state").symlink_to(elsewhere, target_is_directory=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            S.write_problems_state(self.home / "state", [("X", "dirty (1 path)")], [])
            S.mark_reconcile_pending(self.home / "state")
        self.assertIn("problems: state write failed (OSError)", out.getvalue())
        self.assertIn("agent-config: pending marker write failed (OSError)", out.getvalue())
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_saved_problems_that_cannot_be_read_carry_nothing(self) -> None:
        state = self.home / "state"
        state.mkdir()
        for raw in ("{", "null", "[1]", '{"problems": "x"}', '{"problems": [1, {"clone": ["Zed"]}, {"clone": "Zed"}]}'):
            (state / S.PROBLEMS_STATE).write_text(raw, encoding="utf-8")
            self.assertEqual(S.carried_problems(state, ["Zed"]), [], raw)
        self.assertEqual(S.carried_problems(state, []), [])


class DirtyReason(unittest.TestCase):
    def test_paths_are_cleaned_cut_and_set_in_code(self) -> None:
        long = "x" * 300
        status = "\n".join(["M tracked.txt", "?? a`b\x07c.txt", "?? @**all**.md", f"?? {long}", "?? more.txt"])
        reason = S._dirty_reason(status)
        self.assertEqual(reason, "dirty (5 paths, 4 untracked: `abc.txt`, `@**all**.md`, `" + "x" * 117 + "...` and 1 more)")
        self.assertEqual(S._dirty_reason("M one.txt"), "dirty (1 path)")
        self.assertEqual(S._dirty_reason("?? only.txt"), "dirty (1 path, 1 untracked: `only.txt`)")


class ReconcileRetry(SyncCase):
    """AFC-957:  a reconcile a stopped or failed sweep left owed is retried, even when the checkout is current."""

    def setUp(self) -> None:
        super().setUp()
        self.marker = self.home / "state" / S.RECONCILE_PENDING
        self.afc = self.code / S.AGENT_CONFIG_CLONE
        run(["clone", "-q", str(self.upstream), str(self.afc)], self.home)
        run(["commit", "-q", "--allow-empty", "-m", "three"], self.seed)
        run(["push", "-q", "origin", "HEAD:main"], self.seed)

    def reconcile(self, **kwargs):
        return mock.patch.object(S, "reconcile_agent_config", **kwargs)

    def test_a_sweep_killed_during_the_reconcile_reconciles_on_the_next_sweep(self) -> None:
        with self.reconcile(side_effect=SystemExit(143)), self.assertRaises(SystemExit):
            self.sync()
        self.assertTrue(self.marker.is_file())
        with self.reconcile(return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertIn("current AI-Fleet-Coordinator", out)
        self.assertIn("agent-config: retrying a reconcile an earlier sweep did not finish", out)
        self.assertEqual(reconcile.call_count, 1)
        self.assertFalse(self.marker.exists())
        with self.reconcile(return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
        self.assertEqual((code, reconcile.call_count), (0, 0), "a reconcile that succeeded is not repeated")

    def test_the_marker_is_written_before_the_checkout_moves(self) -> None:
        real = S.process_repo

        def killed(repo, *args, **kwargs):
            if repo.name == S.AGENT_CONFIG_CLONE:
                self.assertTrue(self.marker.is_file(), "the marker must exist before the clone is touched")
                real(repo, *args, **kwargs)
                raise SystemExit(143)
            return real(repo, *args, **kwargs)

        with mock.patch.object(S, "process_repo", killed), self.assertRaises(SystemExit):
            self.sync()
        with self.reconcile(return_value=(True, "applied hooks:x")) as reconcile:
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertIn("current AI-Fleet-Coordinator", out)
        self.assertEqual(reconcile.call_count, 1)
        self.assertFalse(self.marker.exists())

    def test_a_failed_reconcile_stays_owed_and_reported_until_it_succeeds(self) -> None:
        with self.reconcile(return_value=(False, "managed config still drifts (1 drift)")):
            code, out = self.sync()
        self.assertEqual(code, 1)
        self.assertTrue(self.marker.is_file())
        with self.reconcile(return_value=(False, "managed config still drifts (1 drift)")) as reconcile:
            code, out = self.sync()
        self.assertEqual((code, reconcile.call_count), (1, 1))
        record = json.loads((self.home / "state" / S.PROBLEMS_STATE).read_text(encoding="utf-8"))
        self.assertIn(S.AGENT_CONFIG_CLONE, [row["clone"] for row in record["problems"]])
        with self.reconcile(return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
        self.assertEqual((code, reconcile.call_count), (0, 1))
        self.assertFalse(self.marker.exists())

    def test_a_checkout_that_stays_put_leaves_no_marker(self) -> None:
        with self.reconcile(return_value=(True, "no managed drift")):
            self.sync()
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        self.assertFalse(self.marker.exists())

    def test_a_dirty_checkout_never_runs_an_owed_reconcile(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            S.mark_reconcile_pending(self.home / "state")
        (self.afc / "stray.txt").write_text("mine\n", encoding="utf-8")
        with self.reconcile(return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        reconcile.assert_not_called()
        self.assertTrue(self.marker.is_file(), "the reconcile stays owed until the checkout is clean")

    def test_a_dry_run_neither_writes_nor_acts_on_the_marker(self) -> None:
        with self.reconcile(return_value=(True, "no managed drift")) as reconcile:
            self.sync("--dry-run")
            self.assertFalse(self.marker.exists())
            with contextlib.redirect_stdout(io.StringIO()):
                S.mark_reconcile_pending(self.home / "state")
            run(["fetch", "-q", "origin"], self.afc)
            run(["merge", "-q", "--ff-only", "origin/main"], self.afc)
            code, out = self.sync("--dry-run")
        self.assertEqual(code, 0, out)
        reconcile.assert_not_called()
        self.assertTrue(self.marker.is_file())

    def test_a_reconcile_without_time_left_is_deferred_and_stays_owed(self) -> None:
        clock = FakeClock()
        real = S.process_repo

        def slow(repo, *args, **kwargs):
            real(repo, *args, **kwargs)
            if repo.name == S.AGENT_CONFIG_CLONE:
                clock.now += S.SWEEP_BUDGET_S - S.RECONCILE_TIMEOUT_S + 1

        with mock.patch.object(S, "_clock", clock), mock.patch.object(S, "process_repo", slow), \
                self.reconcile(return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
        self.assertEqual(code, 1, out)
        reconcile.assert_not_called()
        self.assertIn("updated AI-Fleet-Coordinator", out)
        self.assertIn("agent-config: deferred", out)
        self.assertIn("1 clone(s) not started: Example", out, "the time an owed reconcile needs is held back from clones")
        self.assertTrue(self.marker.is_file())
        with self.reconcile(return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
        self.assertEqual((code, reconcile.call_count), (0, 1), out)
        self.assertFalse(self.marker.exists())

    def test_an_owed_reconcile_for_a_checkout_that_is_gone_is_dropped(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            S.mark_reconcile_pending(self.home / "state")
        shutil.rmtree(self.afc)
        with self.reconcile(return_value=(True, "no managed drift")) as reconcile:
            code, out = self.sync()
        self.assertEqual(code, 0, out)
        reconcile.assert_not_called()
        self.assertFalse(self.marker.exists())
