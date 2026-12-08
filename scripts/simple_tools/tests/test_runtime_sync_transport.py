"""The runtime sync transport:  a host without the operator's approval file still updates.

The fixed public-source retrieval is the operator-approved transport for
``scripts/simple-tools-runtime-sync.sh``.  Before the approval file exists the job keeps the
transport it used before (the runtime's own ``origin``), so a host without the file never
stands still behind main with nothing but a log line (AFC-906).

The behaviour is checked against a scratch runtime, a scratch published repository and a
scratch ``HOME``:  the real runtime worktree, the real state directory and the real log are
never touched, and no test run reaches the network.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "simple-tools-runtime-sync.sh"
PUBLIC_URL = "https://github.com/Simple-With-Us/AI-Fleet-Coordinator.git"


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


def function_body(text: str, name: str) -> str:
    """The body of a shell function, up to its closing brace or paren on a line of its own.

    A shell function body is not a branch, so it closes on `}` or `)` rather than on
    `fi`;  a subshell function carries `(` in place of `{`.
    """
    start = text.index(f"{name}() ")
    lines = text[start:].splitlines()
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() in ("}", ")"):
            return "\n".join(lines[1:index])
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


class ScratchRuntimeMixin:
    """Drive the job against a scratch runtime, a scratch HOME and a scratch log.

    The real runtime worktree, the real state directory and the real log are never touched,
    and no run reaches the network:  the published repository is a local bare remote.
    """

    def run_sync(self, **extra_environment: str) -> subprocess.CompletedProcess[str]:
        environment = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "SIMPLE_TOOLS_RUNTIME": str(self.runtime),
            "SIMPLE_TOOLS_RUNTIME_SYNC_LOG": str(self.log),
        }
        environment.update(extra_environment)
        return subprocess.run(
            ["bash", str(SCRIPT)],
            capture_output=True,
            text=True,
            env=environment,
            timeout=180,
        )

    def log_text(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


class RuntimeSyncTransportTests(ScratchRuntimeMixin, unittest.TestCase):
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

    def test_the_script_parses(self) -> None:
        result = subprocess.run(
            ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class RuntimeSyncAdvanceTests(ScratchRuntimeMixin, unittest.TestCase):
    """A runtime installed from a pull request's head must still reach main (AFC-950).

    The runtime checkout sits on a commit main never received:  the head of a pull request
    merged with a squash, whose content is on main but whose commit is not.  The old gate
    wanted the installed commit to be an ancestor of main, so it refused the move on every
    tick and the runtime stayed stale for good;  the doctor then reported the runtime and
    every tool that links into it as stale.

    The worktree is clean, so there is no local work to lose, and the job smoke-tests the new
    commit and rolls back when the smoke fails.  So the job moves onto main, and says in the
    log that the move was not a fast-forward.

    The scratch runtime, the scratch published repository and the scratch HOME are the only
    things this touches:  the real runtime worktree, the real state directory and the real
    log are never touched, and no test run reaches the network.
    """

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="runtime-sync-advance-"))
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
        # The smoke test runs the code the checkout holds, so the runtime needs a simple-chat.
        (self.seed / "scripts").mkdir()
        (self.seed / "scripts" / "simple-chat").write_text(
            'print("simple-chat 0.0.0")\n', encoding="utf-8"
        )
        git("add", "README.md", "scripts/simple-chat", cwd=self.seed)
        git("commit", "-q", "-m", "one", cwd=self.seed)
        git("remote", "add", "origin", str(self.origin), cwd=self.seed)
        git("push", "-q", "origin", "main", cwd=self.seed)

        # The pull request head:  a commit on a branch, never merged into main.
        git("checkout", "-q", "-b", "pr-head", cwd=self.seed)
        (self.seed / "README.md").write_text("pull request\n", encoding="utf-8")
        git("commit", "-q", "-am", "pull request", cwd=self.seed)
        self.pr_head = git("rev-parse", "HEAD", cwd=self.seed)
        git("push", "-q", "origin", "pr-head", cwd=self.seed)

        # Main moves on without that commit, the way a squash merge leaves it behind.
        git("checkout", "-q", "main", cwd=self.seed)
        (self.seed / "README.md").write_text("two\n", encoding="utf-8")
        git("commit", "-q", "-am", "two", cwd=self.seed)
        git("push", "-q", "origin", "main", cwd=self.seed)
        self.main_tip = git("rev-parse", "HEAD", cwd=self.seed)

        # The runtime sits on the pull request head, as it does after a squash merge.
        self.runtime = self.tmp / "runtime"
        git("clone", "-q", str(self.origin), str(self.runtime), cwd=self.tmp)
        git("checkout", "-q", "--detach", self.pr_head, cwd=self.runtime)

    def test_a_clean_runtime_on_a_commit_main_never_received_reaches_main(self) -> None:
        """The finding this fixes:  a clean runtime must not stand still behind main."""
        self.run_sync(SIMPLE_TOOLS_RUNTIME_SYNC_PYTHON=sys.executable)

        # The runtime advanced onto main's tip.
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.runtime), self.main_tip)
        # The move is named as the move it is, and the move line says so too.
        self.assertIn("NON-ANCESTOR-ADVANCE", self.log_text())
        self.assertIn("UPDATED", self.log_text())
        # The refusal line is gone:  it left the runtime untouched, on every tick, for good.
        self.assertNotIn("NON-FAST-FORWARD", self.log_text())
        # The checkout is of the validated object, detached, not of a remote-tracking name.
        self.assertEqual(
            git("rev-parse", "--symbolic-full-name", "HEAD", cwd=self.runtime), "HEAD"
        )

    def test_a_dirty_runtime_is_still_left_untouched(self) -> None:
        """The move needs a clean worktree:  uncommitted tracked work is never lost."""
        (self.runtime / "README.md").write_text("work in progress\n", encoding="utf-8")
        self.run_sync(SIMPLE_TOOLS_RUNTIME_SYNC_PYTHON=sys.executable)

        self.assertEqual(git("rev-parse", "HEAD", cwd=self.runtime), self.pr_head)
        self.assertIn("SKIP-DIRTY", self.log_text())
        self.assertNotIn("UPDATED", self.log_text())
        self.assertNotIn("NON-ANCESTOR-ADVANCE", self.log_text())

    def test_a_failed_smoke_test_still_rolls_back_and_records_the_bad_commit(self) -> None:
        """The safety the move keeps:  a smoke failure rolls back and is not retried."""
        failing = self.tmp / "failing-python3"
        failing.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        failing.chmod(0o755)
        self.run_sync(SIMPLE_TOOLS_RUNTIME_SYNC_PYTHON=str(failing))

        # The runtime is back on the commit it was installed from.
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.runtime), self.pr_head)
        self.assertIn("SMOKE-FAILED", self.log_text())
        # The failed commit is remembered, so the next tick does not retry it.
        self.assertEqual(
            (self.state / "runtime-sync.bad-sha").read_text(encoding="utf-8").strip(),
            self.main_tip,
        )


if __name__ == "__main__":
    unittest.main()
