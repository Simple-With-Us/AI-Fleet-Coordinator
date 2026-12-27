"""The runtime sync transport:  a host without the operator's approval file still updates.

The fixed public-source retrieval is the operator-approved transport for
``scripts/simple-tools-runtime-sync.sh``.  Before the approval file exists the job keeps the
transport it used before (the runtime's own ``origin``), so a host without the file never
stands still behind main with nothing but a log line (AFC-906).

The behaviour is checked against a scratch runtime, a scratch published repository and a
scratch ``HOME``:  the real runtime worktree, the real state directory and the real log are
never touched, and no test run reaches the network.

The same file covers how the public-source retrieval starts (one alternates entry and one
ref at what the runtime already holds, never a local copy, AFC-1070) and what the job does
with a smoke test that does not finish in time (it goes back and tries again, does not
remember a good revision as bad, and finishes a return it could not make before anything
runs from the checkout).
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "simple-tools-runtime-sync.sh"
PUBLIC_URL = "https://github.com/Simple-With-Us/AI-Fleet-Coordinator.git"
# The one command a scratch runtime cannot run honestly, so a test may replace exactly it.
SMOKE = (
    "perl -e 'alarm 60; exec @ARGV' /opt/homebrew/bin/python3 "
    '"$RUNTIME/scripts/simple-chat" --version'
)
# The return to the installed commit after a smoke test that did not pass.
RETURN = 'if ! rgit checkout -q --detach "$old"; then'


def object_counts(repo: Path) -> dict[str, int]:
    """What ``git count-objects -v`` says the repository holds itself, alternates aside."""
    fields = dict(
        line.split(": ", 1) for line in git("-C", str(repo), "count-objects", "-v", cwd=repo).splitlines()
    )
    return {key: int(fields[key]) for key in ("count", "in-pack")}


def ref_value(repo: Path, ref: str) -> str:
    """The id a ref names, or an empty string when the repository has no such ref."""
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "-q", ref],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result.stdout.strip()


def git(*arguments: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *arguments],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        timeout=60,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(arguments)} failed: {result.stderr}")
    return result.stdout.strip()


def shell_branch(text: str, opener: str) -> tuple[str, str]:
    """The shell branch that `opener` opens, and the text before it.

    The branch closes on the shell's own `fi` keyword, which the script writes on a
    line of its own.  Cutting on a bare `fi` substring would end the branch at any
    word that happens to hold those two letters, and the assertions would then
    enforce only a fragment of the branch.
    """
    assert text.count(opener) == 1, "the opener must appear exactly once"
    before, after = text.split(opener)
    lines = after.splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "fi" or stripped.startswith("fi ") or stripped.startswith("fi;"):
            return before, "\n".join(lines[:index])
    raise AssertionError("the branch that %r opens never closes" % opener)


NESTED_FUNCTION = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\(\) \{$")


def function_body(text: str, name: str) -> str:
    """The body of a shell function, up to its own closing brace or paren on a line of its own.

    A shell function body is not a branch, so it closes on `}` or `)` rather than on
    `fi`;  a subshell function carries `(` in place of `{`.  A function defined inside this
    one closes on a brace of its own too, and that one is not the outer function's:  the
    body runs to the closer that matches the opener, nested functions whole.  The function
    is found by its whole name on its own line, so `main` is not read inside `content_on_main`.
    """
    opener_line = re.search(rf"(?m)^[ \t]*{re.escape(name)}\(\) ", text)
    if opener_line is None:
        raise AssertionError("the function %s is not defined" % name)
    start = opener_line.start()
    lines = text[start:].splitlines()
    opener = lines[0].rstrip()
    if opener.endswith("{"):
        closer = "}"
    elif opener.endswith("("):
        closer = ")"
    else:
        raise AssertionError("the function %s does not open on its own line" % name)
    nested = 0
    for index, line in enumerate(lines[1:], start=1):
        stripped = line.strip()
        if NESTED_FUNCTION.fullmatch(stripped):
            nested += 1
        elif stripped in ("}", ")"):
            if nested and stripped == "}":
                nested -= 1
            elif stripped == closer:
                return "\n".join(lines[1:index])
            else:
                raise AssertionError("the function %s closes on %r, not %r" % (name, stripped, closer))
    raise AssertionError("the function %s never closes" % name)


class ShellBranchTests(unittest.TestCase):
    """The branch parser, on its own:  the shell's `fi` is the only boundary."""

    OPENER = 'if [ ! -f "$STATE_DIR/runtime-public-source.approved" ]; then'

    def test_a_word_holding_fi_inside_the_branch_does_not_cut_it(self) -> None:
        script = (
            "#!/bin/bash\n"
            "main() {\n"
            '  if [ ! -f "$STATE_DIR/runtime-public-source.approved" ]; then\n'
            '    retrieval="origin"   # the verified file name\n'
            "    fetch_public_runtime() { rgit fetch -q origin; }\n"
            "  fi\n"
            "}\n"
            "main \"$@\"\n"
        )
        before, branch = shell_branch(script, self.OPENER)
        self.assertIn('retrieval="origin"', branch)
        self.assertIn("fetch -q origin", branch)
        # The text before the opener keeps the rest of the script, never the branch.
        self.assertNotIn("fetch -q origin", before)

    def test_the_branch_ends_at_the_shells_own_fi(self) -> None:
        script = (
            "main() {\n"
            '  if [ ! -f "$STATE_DIR/runtime-public-source.approved" ]; then\n'
            "    true\n"
            "  fi\n"
            "  after_the_branch\n"
            "}\n"
        )
        before, branch = shell_branch(script, self.OPENER)
        self.assertIn("true", branch)
        # The branch stops at the closing fi, so what follows it is not part of it.
        self.assertNotIn("after_the_branch", branch)
        self.assertIn("main() {", before)

    def test_a_branch_that_never_closes_is_refused(self) -> None:
        script = (
            "main() {\n"
            '  if [ ! -f "$STATE_DIR/runtime-public-source.approved" ]; then\n'
            "    true\n"
            "}\n"
        )
        with self.assertRaises(AssertionError):
            shell_branch(script, self.OPENER)

    def test_a_function_that_never_closes_is_refused(self) -> None:
        with self.assertRaises(AssertionError):
            function_body("rgit() {\n  true\n", "rgit")

    def test_a_function_defined_inside_another_does_not_close_it(self) -> None:
        script = "outer() (\n  inner() {\n    true\n  }\n  after_inner\n)\n"
        # The nested function's brace is not the outer function's, and it is not skipped either.
        self.assertEqual(function_body(script, "outer"), "  inner() {\n    true\n  }\n  after_inner")
        self.assertEqual(function_body(script, "inner"), "    true")

    def test_a_function_is_found_by_its_whole_name_on_its_own_line(self) -> None:
        script = "content_on_main() {\n  true\n}\n\nmain() {\n  run\n}\n\nmain \"$@\"\n"
        self.assertEqual(function_body(script, "main"), "  run")
        with self.assertRaises(AssertionError):
            function_body(script, "missing")


class RuntimeSyncTransportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="runtime-sync-transport-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)], check=False)

        self.home = self.tmp / "home"
        self.home.mkdir()
        self.state = self.home / ".simple-tools"
        self.state.mkdir()
        self.log = self.tmp / "sync.log"

        # The published repository the runtime follows, as a local bare remote.
        self.origin = self.tmp / "origin.git"
        git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.tmp)
        self.seed = self.tmp / "seed"
        git("init", "-q", "-b", "main", str(self.seed), cwd=self.tmp)
        git("config", "user.email", "seat@example.invalid", cwd=self.seed)
        git("config", "user.name", "seat", cwd=self.seed)
        (self.seed / "README.md").write_text("one\n", encoding="utf-8")
        git("add", "README.md", cwd=self.seed)
        git("commit", "-q", "-m", "one", cwd=self.seed)
        git("remote", "add", "origin", str(self.origin), cwd=self.seed)
        git("push", "-q", "origin", "main", cwd=self.seed)
        self.first = git("rev-parse", "HEAD", cwd=self.seed)

        # The runtime worktree the job updates.
        self.runtime = self.tmp / "runtime"
        git("clone", "-q", str(self.origin), str(self.runtime), cwd=self.tmp)
        git("config", "user.email", "seat@example.invalid", cwd=self.runtime)
        git("config", "user.name", "seat", cwd=self.runtime)

        # A commit the published repository moved to, which the runtime has not seen.
        (self.seed / "README.md").write_text("two\n", encoding="utf-8")
        git("commit", "-q", "-am", "two", cwd=self.seed)
        git("push", "-q", "origin", "main", cwd=self.seed)
        self.second = git("rev-parse", "HEAD", cwd=self.seed)

    def run_sync(self, script: Path = SCRIPT) -> subprocess.CompletedProcess[str]:
        environment = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "SIMPLE_TOOLS_RUNTIME": str(self.runtime),
            "SIMPLE_TOOLS_RUNTIME_SYNC_LOG": str(self.log),
        }
        return subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            env=environment,
            timeout=180,
        )

    def run_seed(
        self, stage: Path, home: Path, runtime: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        """The script's real ``seed_public_stage`` and ``rgit``, run against a scratch stage."""
        text = SCRIPT.read_text(encoding="utf-8")
        harness = self.tmp / "seed-harness.sh"
        harness.write_text(
            "set -u\n"
            f"RUNTIME={shlex.quote(str(runtime or self.runtime))}\n"
            "GIT_TIMEOUT=60\n"
            "rgit() {\n" + function_body(text, "rgit") + "\n}\n"
            "seed_public_stage() {\n" + function_body(text, "seed_public_stage") + "\n}\n"
            f"seed_public_stage {shlex.quote(str(stage))} {shlex.quote(str(home))}\n",
            encoding="utf-8",
        )
        return subprocess.run(
            ["bash", str(harness)], capture_output=True, text=True, timeout=60
        )

    def new_stage(self, prefix: str) -> tuple[Path, Path]:
        """A fresh bare stage and the empty HOME its isolated Git runs under."""
        stage = self.tmp / f"{prefix}.git"
        home = self.tmp / f"{prefix}-home"
        home.mkdir()
        git("init", "-q", "--bare", str(stage), cwd=self.tmp)
        return stage, home

    def script_with_smoke(self, replacement: str, name: str) -> Path:
        """The real script with only its smoke-test command replaced.

        The smoke test starts the real ``simple-chat``, which a scratch runtime does not
        have, so a test swaps that one command for one that behaves as the step under test
        does:  a run that outlasts its alarm, or one that fails outright.
        """
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(text.count(SMOKE), 1)
        copy = self.tmp / f"sync-{name}.sh"
        copy.write_text(text.replace(SMOKE, replacement), encoding="utf-8")
        return copy

    def with_failing_return(self, script: Path, name: str) -> Path:
        """The same script with the return after the smoke test made to fail, as a starved one can."""
        text = script.read_text(encoding="utf-8")
        self.assertEqual(text.count(RETURN), 1)
        copy = self.tmp / f"sync-{name}.sh"
        copy.write_text(text.replace(RETURN, "if ! false; then"), encoding="utf-8")
        return copy

    def rollback_note(self) -> str:
        return (self.state / "runtime-sync.rollback").read_text(encoding="utf-8").strip()

    def log_text(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def test_without_the_approval_file_the_job_still_retrieves(self) -> None:
        """The finding this fixes:  a host with no approval file must not stand still."""
        self.assertFalse((self.state / "runtime-public-source.approved").exists())
        self.run_sync()

        # The retrieval really happened:  the runtime's origin/main moved to the new commit.
        # Under the old gate the run exited before any fetch and this stayed at the first commit.
        self.assertEqual(
            git("rev-parse", "refs/remotes/origin/main", cwd=self.runtime),
            self.second,
        )
        self.assertIn("PUBLIC-SOURCE-NOT-APPROVED", self.log_text())
        self.assertNotIn("adoption is held", self.log_text())

    def test_the_approval_file_is_what_selects_the_public_source_transport(self) -> None:
        """The public-source transport is the approved default;  the origin one is the fallback."""
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('local retrieval="public-source"', text)
        before, branch = shell_branch(
            text, 'if [ ! -f "$STATE_DIR/runtime-public-source.approved" ]; then'
        )
        self.assertIn('retrieval="origin"', branch)
        # The transport is chosen before the run lock is taken, so the fetch itself stays
        # inside the lock and the branch itself carries no fetch.
        self.assertIn('if [ "$retrieval" = "origin" ]; then', text)
        self.assertIn("if ! rgit fetch -q origin", text)
        self.assertEqual(text.count("fetch -q origin"), 1)
        self.assertNotIn("fetch -q origin", before)

    def test_the_public_source_transport_is_fixed_and_never_falls_back(self) -> None:
        """The approved transport is one fixed public source, and its failure does not fall back."""
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(text.count(PUBLIC_URL), 1)
        self.assertIn(
            'log "FETCH-FAILED  fixed public-source retrieval failed; no credential fallback"',
            text,
        )
        # Nothing after the approved branch reaches the origin transport.
        approved = text.index("elif ! fetch_public_runtime; then")
        self.assertNotIn("fetch -q origin", text[approved:])

    def test_the_origin_transport_closes_every_prompt_path(self) -> None:
        """A launchd run has no terminal, so every prompt must be closed.

        Git's own prompt is one of several:  an SSH passphrase, an SSH host key and a GCM
        interaction each ask on their own, and each one would hold the whole alarm on
        every tick.  The guards live in the git wrapper, so every call is closed and a
        later call site cannot drop one silently.
        """
        text = SCRIPT.read_text(encoding="utf-8")
        wrapper = function_body(text, "rgit")
        for guard in (
            "GIT_TERMINAL_PROMPT=0",
            "GCM_INTERACTIVE=never",
            "GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=yes'",
        ):
            self.assertIn(guard, wrapper)

    def test_the_origin_transport_keeps_the_host_credential_helper(self) -> None:
        """A credential helper is how an origin that needs one authenticates.

        Clearing it in the wrapper would make that fetch fail instead of updating, so the
        helper is cleared in the isolated public-source path instead, where no host
        credential is wanted at all.
        """
        text = SCRIPT.read_text(encoding="utf-8")
        wrapper = function_body(text, "rgit")
        self.assertNotIn("credential.helper", wrapper)
        isolated = function_body(text, "fetch_public_runtime")
        self.assertIn("-c credential.helper=", isolated)

    def test_the_origin_transport_refuses_a_redirect_and_scopes_the_protocol(self) -> None:
        """The helper may stay, but the credential must not follow a redirect off the origin.

        A redirect to another host makes git ask the host credential helper for that
        host's credential, so the origin transport refuses redirects and allows only the
        transports an origin really uses.  The helper itself stays, because the origin
        needs one to authenticate at all.
        """
        text = SCRIPT.read_text(encoding="utf-8")
        wrapper = function_body(text, "rgit")
        self.assertIn("-c http.followRedirects=false", wrapper)
        self.assertIn("-c protocol.allow=never", wrapper)
        for allowed in (
            "protocol.https.allow=always",
            "protocol.ssh.allow=always",
            "protocol.file.allow=always",
        ):
            self.assertIn(f"-c {allowed}", wrapper)

    def test_the_approved_transport_reads_no_host_credential(self) -> None:
        """The approved transport sees no host Git config, no credential and no agent."""
        text = SCRIPT.read_text(encoding="utf-8")
        body = function_body(text, "fetch_public_runtime")
        for guard in (
            "env -i HOME=",
            "GIT_CONFIG_NOSYSTEM=1",
            "GIT_CONFIG_GLOBAL=/dev/null",
            "GIT_TERMINAL_PROMPT=0",
            "-c credential.helper=",
            "-c core.hooksPath=/dev/null",
        ):
            self.assertIn(guard, body)

    def test_the_public_source_retrieval_starts_from_the_runtime_without_a_local_copy(self) -> None:
        text = SCRIPT.read_text(encoding="utf-8")
        retrieval = function_body(text, "fetch_public_runtime")
        self.assertIn('seed_public_stage "$stage/repo" "$stage/home" || true', retrieval)
        self.assertNotIn("seed_local_objects", text)
        seed = function_body(text, "seed_public_stage")
        # The stage's own Git is as isolated here as it is for the retrieval itself.
        for guard in (
            "env -i HOME=",
            "GIT_CONFIG_NOSYSTEM=1",
            "GIT_CONFIG_GLOBAL=/dev/null",
            "-c credential.helper=",
            "-c core.hooksPath=/dev/null",
        ):
            self.assertIn(guard, seed)
        # The runtime is only asked where its objects are and which commits it holds.
        reads = [line.strip() for line in seed.splitlines() if re.search(r"\brgit\b", line)]
        self.assertEqual(len(reads), 2)
        for line in reads:
            self.assertIn("rgit rev-parse", line)

    def test_the_stage_starts_from_the_runtime_without_copying_its_objects(self) -> None:
        """The finding this fixes:  the start of the retrieval must not be a local copy.

        That copy packed and indexed everything reachable from the runtime's origin/main on
        every run, about 14 seconds of CPU, which a job launchd starts at about 1% of a core
        never finished inside its alarm (AFC-1070).
        """
        stage, home = self.new_stage("stage")

        result = self.run_seed(stage, home)

        self.assertEqual(result.returncode, 0, result.stderr)
        # One ref at a commit the runtime already holds:  the "have" the retrieval starts from.
        self.assertEqual(ref_value(stage, "refs/heads/approved-main"), self.first)
        # Nothing was copied:  the stage's own object store is empty.
        self.assertEqual(object_counts(stage), {"count": 0, "in-pack": 0})
        # It reads the runtime's objects through one alternates entry instead.
        objects = git(
            "-C", str(self.runtime), "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.tmp
        ) + "/objects"
        entry = (stage / "objects/info/alternates").read_text(encoding="utf-8").strip()
        self.assertEqual(os.path.realpath(entry), os.path.realpath(objects))

    def test_a_started_stage_carries_only_the_change_and_the_import_leaves_the_runtime_self_reliant(
        self,
    ) -> None:
        stage, home = self.new_stage("stage")
        self.assertEqual(self.run_seed(stage, home).returncode, 0)

        # The published repository moved, and the retrieval into the stage carries the change.
        git(
            "-C", str(stage), "fetch", "-q", "--no-tags", "--no-recurse-submodules", str(self.origin),
            "+refs/heads/main:refs/heads/approved-main", cwd=self.tmp,
        )
        self.assertEqual(ref_value(stage, "refs/heads/approved-main"), self.second)
        change = git("rev-list", "--objects", self.second, "--not", self.first, cwd=self.seed).splitlines()
        whole = git("rev-list", "--objects", self.second, cwd=self.seed).splitlines()
        self.assertLess(len(change), len(whole))
        held = object_counts(stage)
        self.assertEqual(held["count"] + held["in-pack"], len(change))

        # The import into the runtime is the local fetch it always was.  Afterwards the
        # runtime holds the change itself:  it takes nothing from the stage, which is gone.
        git(
            "-C", str(self.runtime), "fetch", "-q", "--no-tags", "--no-recurse-submodules", str(stage),
            "+refs/heads/approved-main:refs/remotes/origin/main", cwd=self.tmp,
        )
        self.assertEqual(ref_value(self.runtime, "refs/remotes/origin/main"), self.second)
        self.assertFalse((self.runtime / ".git/objects/info/alternates").exists())
        shutil.rmtree(stage)
        held = git("-C", str(self.runtime), "rev-list", "--objects", self.second, cwd=self.tmp).splitlines()
        self.assertEqual(len(held), len(whole))

    def test_a_runtime_without_origin_main_starts_the_stage_from_its_head(self) -> None:
        git("update-ref", "-d", "refs/remotes/origin/main", cwd=self.runtime)
        stage, home = self.new_stage("stage")

        result = self.run_seed(stage, home)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(ref_value(stage, "refs/heads/approved-main"), ref_value(self.runtime, "HEAD"))

    def test_a_runtime_that_is_a_linked_worktree_starts_from_the_common_object_directory(self) -> None:
        """The Mac's runtime is a linked worktree:  its objects are not under its own git directory."""
        holder = self.tmp / "holder"
        git("clone", "-q", str(self.origin), str(holder), cwd=self.tmp)
        worktree = self.tmp / "runtime-worktree"
        git("-C", str(holder), "worktree", "add", "-q", "--detach", str(worktree), self.first, cwd=self.tmp)
        stage, home = self.new_stage("stage")

        result = self.run_seed(stage, home, runtime=worktree)

        self.assertEqual(result.returncode, 0, result.stderr)
        entry = (stage / "objects/info/alternates").read_text(encoding="utf-8").strip()
        self.assertEqual(os.path.realpath(entry), os.path.realpath(holder / ".git" / "objects"))
        # The worktree is one commit behind what its repository already holds, and the
        # stage starts from that newer commit:  more "have", less to carry.
        self.assertEqual(ref_value(worktree, "HEAD"), self.first)
        self.assertEqual(ref_value(stage, "refs/heads/approved-main"), self.second)

    def test_a_runtime_that_cannot_be_read_leaves_the_stage_unseeded(self) -> None:
        """A host with nothing to start from fetches the history once, as it always did."""
        empty = self.tmp / "empty-runtime"
        empty.mkdir()
        stage, home = self.new_stage("stage")

        result = self.run_seed(stage, home, runtime=empty)

        self.assertEqual(result.returncode, 1)
        self.assertFalse((stage / "objects/info/alternates").exists())
        self.assertEqual(ref_value(stage, "refs/heads/approved-main"), "")

    def test_a_smoke_test_that_does_not_finish_is_tried_again_and_not_remembered_as_bad(self) -> None:
        """A run that outlasts its alarm says nothing about the code (AFC-1070).

        The job launchd starts receives about 1% of a core on a busy Mac, and there even
        ``--version`` can outlast the minute.  Remembering that as a bad revision would keep
        a good one off the Mac until main moved again, and a non-zero exit is what the fleet
        doctor reports about this job.
        """
        script = self.script_with_smoke("perl -e 'alarm 1; exec @ARGV' /bin/sleep 30", "alarm")

        first_run = self.run_sync(script)
        second_run = self.run_sync(script)

        self.assertEqual(
            (first_run.returncode, second_run.returncode), (0, 0), first_run.stderr + second_run.stderr
        )
        self.assertEqual(self.log_text().count("SMOKE-TIMEOUT"), 2)
        self.assertNotIn("SMOKE-FAILED", self.log_text())
        self.assertFalse((self.state / "runtime-sync.bad-sha").exists())
        # Each run went back to the installed commit, after the retrieval itself had happened.
        self.assertEqual(ref_value(self.runtime, "HEAD"), self.first)
        self.assertEqual(ref_value(self.runtime, "refs/remotes/origin/main"), self.second)

    def test_a_smoke_test_that_fails_is_still_remembered_as_bad(self) -> None:
        script = self.script_with_smoke("false", "fails")

        first_run = self.run_sync(script)
        second_run = self.run_sync(script)

        self.assertEqual((first_run.returncode, second_run.returncode), (1, 0))
        self.assertEqual(self.log_text().count("SMOKE-FAILED"), 1)
        bad = (self.state / "runtime-sync.bad-sha").read_text(encoding="utf-8").strip()
        self.assertEqual(bad, self.second)
        self.assertEqual(ref_value(self.runtime, "HEAD"), self.first)

    def test_a_return_the_smoke_test_needs_is_finished_by_the_next_run(self) -> None:
        """Kody's finding on the first head of PR #3238 (AFC-1070).

        A run whose return fails leaves the runtime on a revision the smoke test did not
        clear, and its HEAD then equals origin/main, so the next run would read that
        revision as installed.  The return is written down before it is attempted, the run
        that could not make it fails, and the next run finishes it before anything else.
        """
        failing = self.with_failing_return(self.script_with_smoke("false", "fails"), "fails-return")

        first_run = self.run_sync(failing)
        note_after_first = self.rollback_note()
        head_after_first = ref_value(self.runtime, "HEAD")
        second_run = self.run_sync()

        self.assertEqual(first_run.returncode, 1)
        self.assertIn("ROLLBACK-FAILED", self.log_text())
        # The note names the return, and the uncleared revision is what is still installed.
        self.assertEqual(note_after_first, f"{self.first} {self.second}")
        self.assertEqual(head_after_first, self.second)
        # The next run finishes the return first;  a revision remembered as bad is not tried again.
        self.assertEqual(second_run.returncode, 0)
        self.assertIn("ROLLED-BACK", self.log_text())
        self.assertEqual(ref_value(self.runtime, "HEAD"), self.first)
        self.assertFalse((self.state / "runtime-sync.rollback").exists())
        self.assertEqual((self.state / "runtime-sync.bad-sha").read_text(encoding="utf-8").strip(), self.second)

    def test_a_starved_run_whose_return_fails_is_not_a_clean_run(self) -> None:
        timing_out = self.script_with_smoke("perl -e 'alarm 1; exec @ARGV' /bin/sleep 30", "alarm")
        failing = self.with_failing_return(timing_out, "alarm-return")

        first_run = self.run_sync(failing)
        log_after_first = self.log_text()
        head_after_first = ref_value(self.runtime, "HEAD")
        second_run = self.run_sync(timing_out)

        # The run that could not make the return fails, whatever the smoke test's own result was.
        self.assertEqual(first_run.returncode, 1)
        self.assertIn("ROLLBACK-FAILED", log_after_first)
        self.assertNotIn("SMOKE-TIMEOUT", log_after_first)
        self.assertEqual(head_after_first, self.second)
        self.assertFalse((self.state / "runtime-sync.bad-sha").exists())
        # The next run finishes the return first, then goes on and tries the revision again.
        self.assertEqual(second_run.returncode, 0)
        self.assertIn("ROLLED-BACK", self.log_text())
        self.assertEqual(self.log_text().count("SMOKE-TIMEOUT"), 1)
        self.assertEqual(ref_value(self.runtime, "HEAD"), self.first)
        self.assertFalse((self.state / "runtime-sync.rollback").exists())

    def test_a_return_note_that_names_no_two_commits_is_dropped(self) -> None:
        (self.state / "runtime-sync.rollback").write_text("not a note\n", encoding="utf-8")
        script = self.script_with_smoke("perl -e 'alarm 1; exec @ARGV' /bin/sleep 30", "alarm")

        result = self.run_sync(script)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ROLLED-BACK", self.log_text())
        self.assertNotIn("ROLLBACK-FAILED", self.log_text())
        self.assertFalse((self.state / "runtime-sync.rollback").exists())

    def watch_the_runtime(self) -> Path:
        """Make every step that starts a script from the checkout say which revision it ran under.

        The repair tick, the GitOps check and the Coolify sync each start a file in the runtime
        worktree.  Each of those files here writes its own name and the checkout's HEAD to one
        probe file, so a test can see which revision each step ran under, and in what order.
        The files are untracked, as the steps ignore an untracked worktree.
        """
        seen = self.tmp / "probe-ran"
        shell_probe = (
            "#!/bin/sh\n"
            'git -C "$SIMPLE_TOOLS_RUNTIME" rev-parse HEAD > "$HOME/probe-head"\n'
            'echo "{name} $(cat "$HOME/probe-head")" >> "{seen}"\n'
        )
        python_probe = (
            "import os\n"
            "import pathlib\n"
            "import subprocess\n"
            "head = subprocess.run(\n"
            "    [\"git\", \"-C\", os.environ[\"SIMPLE_TOOLS_RUNTIME\"], \"rev-parse\", \"HEAD\"],\n"
            "    capture_output=True,\n"
            "    text=True,\n"
            ").stdout.strip()\n"
            "with pathlib.Path({seen!r}).open(\"a\", encoding=\"utf-8\") as probe:\n"
            "    probe.write({name!r} + \" \" + head + \"\\n\")\n"
        )
        probes = [
            (self.home / ".local/bin/platform-letter", "repair", shell_probe),
            (self.runtime / "scripts/mac-gitops-reconcile.py", "gitops", python_probe),
            (self.runtime / "scripts/fleet-cli-sync.py", "coolify", python_probe),
        ]
        for path, name, program in probes:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(program.format(name=name, seen=str(seen)), encoding="utf-8")
            path.chmod(0o755)
        (self.runtime / "deploy/mac").mkdir(parents=True, exist_ok=True)
        (self.runtime / "deploy/mac/manifest.toml").write_text("", encoding="utf-8")
        (self.state / "mac-gitops-check.enabled").write_text("", encoding="utf-8")
        (self.state / "coolify-cli-sync.enabled").write_text("", encoding="utf-8")
        return seen

    def test_nothing_from_the_runtime_runs_before_a_pending_return_is_finished(self) -> None:
        """Kody's finding on the second head of PR #3238 (AFC-1070).

        The return an earlier run could not make used to wait for steps that start scripts
        from the checkout, so a later run could run the revision the smoke test did not clear
        before it went back.  Every such step now runs under the installed commit.
        """
        seen = self.watch_the_runtime()
        # What the run that could not make its return leaves behind:  the note, and the runtime
        # still on the revision the smoke test did not clear.
        note = self.state / "runtime-sync.rollback"
        note.write_text(f"{self.first} {self.second}\n", encoding="utf-8")
        git("fetch", "-q", "origin", cwd=self.runtime)
        git("checkout", "-q", "--detach", self.second, cwd=self.runtime)

        result = self.run_sync(self.script_with_smoke("true", "passes"))

        self.assertEqual(result.returncode, 0, result.stderr)
        # The return came first, and the run then went on to try the revision again.
        self.assertLess(self.log_text().index("ROLLED-BACK"), self.log_text().index("UPDATED"))
        runs = [line.split() for line in seen.read_text(encoding="utf-8").splitlines()]
        names = [name for name, _ in runs]
        self.assertIn("repair", names)
        if os.path.exists("/opt/homebrew/bin/python3"):
            self.assertEqual(names, ["repair", "gitops", "coolify"])
        for name, head in runs:
            self.assertEqual(head, self.first, name)

    def test_a_pending_return_is_finished_before_any_script_of_the_runtime_runs(self) -> None:
        body = function_body(SCRIPT.read_text(encoding="utf-8"), "main")
        lock = "trap 'rmdir \"$LOCK_DIR\" 2>/dev/null' EXIT"
        block = "local pending return_to leaving installed"
        self.assertLess(body.index(lock), body.index(block))
        # Nothing but the comment stands between the lock and the return.
        between = body[body.index(lock) + len(lock) : body.index(block)]
        commands = [
            line for line in between.splitlines() if line.strip() and not line.strip().startswith("#")
        ]
        self.assertEqual(commands, [])
        for step in (
            'platform-letter" repair --location mac',
            "mac-gitops-reconcile.py",
            "fleet-cli-sync.py",
            "rgit fetch -q origin",
            "fetch_public_runtime; then",
            "deploy_tick",
        ):
            self.assertLess(body.index(block), body.index(step), step)

    def test_the_return_after_the_smoke_test_is_written_down_before_it_is_made(self) -> None:
        text = SCRIPT.read_text(encoding="utf-8")
        written = text.index("""printf '%s %s\\n' "$old" "$new" > "$ROLLBACK_FILE\"""")
        attempted = text.index(RETURN)
        struck_out = text.index('rm -f "$ROLLBACK_FILE"', attempted)
        self.assertLess(written, attempted)
        self.assertLess(attempted, struck_out)
        # The next run reads the note before it retrieves anything.
        self.assertLess(text.index('pending="$(cat "$ROLLBACK_FILE"'), text.index("elif ! fetch_public_runtime; then"))

    def test_the_script_parses(self) -> None:
        result = subprocess.run(
            ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
