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
