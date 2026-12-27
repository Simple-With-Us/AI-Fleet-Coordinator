"""The third part of the rendered OpenCode plugin:  the built-ins are judged, OpenCode's own
worktrees land on the lane map, and a session off the map is told so.

OpenCode's own tools carry no shell command, so the guard's command walk never saw them.  The
plugin now judges them by their effective tool id, registers a worktree strategy that puts a
worktree of a fleet repo in the repo's lane, and tells a session whose directory is in the Code
tree so, once, by pushing a system text onto the parts its next model call sends (the `context`
hook).  The plugin text is generated, so the invariant tests here pin it;
the behavioral dry run drives the real rendered text under Node with a fake OpenCode context, a
recording fake lane tool, real throwaway git fixtures and a recording guard stub.  Everything is
hermetic:  HOME, the Code root and the lanes root are a throwaway tree, no volume or home path is
written in this file, and the git config is the fixture's own.

The dry run needs `node` (>= 18) and a way to turn TypeScript into JavaScript:  this node's own
type stripper when it has one, else `amaro`, `esbuild` or `typescript` resolvable through
NODE_PATH (`OPENCODE_DRYRUN_NODE_MODULES`, the variable the lane-move dry run reads).  Without
them the dry run skips, as the other dry runs of this plugin do, and the invariant tests still
pin the text.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from fleet_lanes import guard as G
from fleet_lanes import lane as lane_module
from fleet_lanes.install_tools import render_opencode_plugin

TEXT = render_opencode_plugin()
REGISTRY_FILE = Path(__file__).resolve().parents[2].parent / "fleet-apps.json"
SCRIPTS_DIR = Path(__file__).resolve().parents[2]

# The remote of the fleet fixture repo:  a URL the log must never come to hold.
FLEET_ORIGIN = "https://lanes.example.invalid/Simple-With-Us/Clutch.git"

GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_AUTHOR_NAME": "OpenCode Plugin Dry Run",
    "GIT_AUTHOR_EMAIL": "dry-run@example.invalid",
    "GIT_COMMITTER_NAME": "OpenCode Plugin Dry Run",
    "GIT_COMMITTER_EMAIL": "dry-run@example.invalid",
}


def render_slice(start_marker: str, end_marker: str) -> str:
    """The rendered text between two markers, so an assertion reads the function it names."""
    start = TEXT.index(start_marker)
    end = TEXT.index(end_marker, start)
    return TEXT[start:end]


def hook_body() -> str:
    """The body of the execute.before hook, from its registration to the end of the plugin."""
    return TEXT[TEXT.index('await ctx.tool.hook("execute.before"') :]


# --------------------------------------------------------------------------------------------------
# The hook.
# --------------------------------------------------------------------------------------------------


class HookJudgesTheBuiltins(unittest.TestCase):
    def test_a_tool_without_a_command_is_no_longer_waved_through(self):
        # The old hook returned as soon as the walk found no command, which is every built-in.
        self.assertNotIn("if (!command) return;", TEXT)
        hook = hook_body()
        self.assertLess(hook.index("if (command) {"), hook.index("const builtin = builtinTool(tool);"))
        # A command is still judged first and its branch returns before the built-ins are read.
        self.assertLess(hook.index("if (reason) throw new Error(reason);"), hook.index("const builtin = builtinTool(tool);"))

    def test_the_guard_half_is_untouched_for_a_command(self):
        # A tool with no shell-like name is still judged exactly as before, under `Bash`.
        self.assertIn("reason = shellTool\n", TEXT)
        self.assertIn(": await runGuard(command, cwdFrom(payload, fallbackCwd));", TEXT)
        self.assertIn('toolName: string = "Bash"', TEXT)
        self.assertIn("{ tool_name: toolName, tool_input: { command }, cwd }", TEXT)
        self.assertNotIn('tool_name: "Bash", tool_input', TEXT)

    def test_the_real_tool_name_is_forwarded_only_for_a_shell_like_tool(self):
        # The guard reads a tool name without a shell hint as "not a shell call" and skips the
        # command (guard._extract), so forwarding any other real name would wave it through.
        hints = render_slice("const SHELL_TOOL_HINTS = [", "];")
        for hint in G._SHELL_TOOL_HINTS:
            self.assertIn('"%s"' % hint, hints)
        named = render_slice("function shellToolName", "// The Code root")
        self.assertIn("SHELL_TOOL_HINTS.some((hint) => low.includes(hint))", named)
        self.assertIn(': "";', named)
        self.assertIn("? await runGuard(command, cwdFrom(payload, fallbackCwd), shellTool)", hook_body())
        self.assertIn("const shellTool = shellToolName(tool);", hook_body())

    def test_the_builtins_are_matched_by_effective_tool_id(self):
        body = render_slice("function builtinTool", "// The shell tool hints")
        for name in ("worktree_create", "worktree_remove", "session_move"):
            self.assertIn('"%s"' % name, body)
        self.assertIn('id === name || id.endsWith("_" + name) || id.endsWith("." + name)', body)
        self.assertIn('return ""', body)

    def test_worktree_create_is_denied_while_the_strategy_is_not_registered(self):
        self.assertIn('if (!worktreeStrategyReady) throw new Error(worktreeCreateRefusal());', hook_body())
        refusal = render_slice("function worktreeCreateRefusal", "function codeTreeRefusal")
        self.assertIn("off the lane map", refusal)
        self.assertIn("laneNewHint()", refusal)
        hint = render_slice("function laneNewHint", "function worktreeCreateRefusal")
        self.assertIn("`~/apps/lane new <app> <slug>`", hint)
        # ... and it names the lanes root the environment names.
        self.assertIn("const roots = lanesRoots();", hint)
        self.assertIn('"; lanes live under " + roots[0] + "/<Repo>/"', hint)

    def test_the_strategy_is_registered_before_the_hook_can_allow_anything(self):
        # The mover still goes first, then the strategy, then the hook;  setup awaits only the
        # strategy, so an allowed worktree_create always finds it in place.
        mover_at = TEXT.index("void startLaneMove(context);")
        strategy_at = TEXT.index("await registerWorktreeStrategy(context);")
        hook_at = TEXT.index('await ctx.tool.hook("execute.before"')
        self.assertLess(mover_at, strategy_at)
        self.assertLess(strategy_at, hook_at)
        self.assertEqual(TEXT.count("await registerWorktreeStrategy(context);"), 1)

    def test_session_move_is_judged_by_its_destination(self):
        hook = hook_body()
        self.assertIn('else if (builtin === "session_move") {', hook)
        self.assertIn("refusal = await sessionMoveRefusal(context, args, sid);", hook)
        self.assertIn("if (refusal) throw new Error(refusal);", hook)
        # The session named by the call is moved, else the session that called.
        self.assertIn('const named = typeof args.sessionID === "string" && args.sessionID ? args.sessionID : "";', hook)
        self.assertIn("const sid = named || (typeof record.sessionID === \"string\" ? record.sessionID : \"\");", hook)

    def test_a_judge_that_breaks_does_not_strand_a_session(self):
        # The known condition (no readable session) is a refusal;  an unexpected fault is
        # logged and the call goes on, the way the guard itself fails open on the unexpected.
        branch = hook_body()
        branch = branch[branch.index('else if (builtin === "session_move") {') :]
        self.assertIn("let refusal: string | null = null;", branch)
        self.assertIn("} catch (error) {", branch)
        self.assertIn('laneMoveLog("session-move", { session: sid, error:', branch)
        self.assertIn("if (refusal) throw new Error(refusal);", branch)

    def test_worktree_remove_is_judged_by_its_directory(self):
        # The strategy's remove only ever sees the lanes OpenCode hands it, so a lane that already
        # existed when the strategy was registered would be removed by OpenCode's bundled git
        # strategy, which takes any seat's.  The hook judges the directory itself, whoever removes it.
        hook = hook_body()
        self.assertIn('else if (builtin === "worktree_remove") {', hook)
        self.assertIn("const refusal = await worktreeRemoveRefusal(context, args, sid);", hook)
        self.assertIn("if (refusal) throw new Error(refusal);", hook)
        self.assertIn('parts[1].startsWith(LANE_SEAT_FOLDER)', TEXT)


# --------------------------------------------------------------------------------------------------
# The session_move judge.
# --------------------------------------------------------------------------------------------------


class SessionMoveJudge(unittest.TestCase):
    def test_the_code_root_is_read_from_the_environment_then_the_home(self):
        body = render_slice("function codeRoots", "// The temp directories")
        self.assertIn("process.env.FLEET_CODE_ROOT", body)
        self.assertIn('resolve(home, "Code")', body)
        self.assertEqual(body.count("process.env."), 1)

    def test_temp_is_the_lane_map_s_list_plus_tmpdir(self):
        body = render_slice("function tempRoots", "// `true` when `path` is a root")
        for root in ('"/tmp"', '"/private/tmp"', '"/var/tmp"', '"/var/folders"'):
            self.assertIn(root, body)
        self.assertIn("process.env.TMPDIR", body)
        # A TMPDIR naming the whole filesystem would read every directory as temp.
        self.assertIn('if (named !== "/") roots.push(named);', body)

    def test_a_root_is_matched_spelled_and_resolved(self):
        body = render_slice("function underRoot", "function underAny")
        self.assertIn("for (const spelling of [resolve(path), realOf(path)])", body)
        self.assertIn("for (const under of [resolve(root), realOf(root)])", body)
        self.assertIn("spelling === under || spelling.startsWith(under + sep)", body)

    def test_the_destination_is_resolved_the_way_opencode_resolves_it(self):
        body = render_slice("function sessionMoveTarget", "// Why a session may not move")
        self.assertIn('directory === "~"', body)
        self.assertIn('directory.startsWith("~/")', body)
        self.assertIn("if (isAbsolute(directory)) return resolve(directory);", body)
        self.assertIn('return base ? resolve(base, directory) : "?";', body)

    def test_the_code_tree_and_temp_are_refused_and_everything_else_is_allowed(self):
        body = render_slice("function sessionMoveRefusalFor", "async function sessionMoveRefusal")
        self.assertIn("if (roots.length > 0) {", body)
        self.assertIn("if (code !== null) return codeTreeRefusal(target, code);", body)
        self.assertIn('return underAny(target, tempRoots()) !== null ? tempRefusal(target) : null;', body)

    def test_a_code_root_that_cannot_be_named_fails_open(self):
        # With no root to compare against nothing is under the Code tree, and only temp is left
        # to refuse:  the judge reads the Code tree only inside this guard.
        body = render_slice("function sessionMoveRefusalFor", "async function sessionMoveRefusal")
        self.assertIn("if (roots.length > 0) {", body)
        self.assertEqual(body.count("underAny(target, roots)"), 1)
        self.assertIn("A Code root that cannot be named is not a\n// reason to refuse anything.", TEXT)

    def test_a_destination_under_another_name_is_judged_too(self) -> None:
        body = render_slice("const DESTINATION_KEYS", "// Why a session may not move")
        for key in ("directory", "dir", "path", "destination", "target"):
            self.assertIn('"' + key + '"', body)
        # A value that reads like a path under an unknown name is never read as "nothing was asked".
        self.assertIn('return "?";', body)
        self.assertIn("Object.values(payload", body)

    def test_a_repo_the_map_places_is_never_detached_for_a_name_that_makes_no_lane(self) -> None:
        body = render_slice("async function lanePlacement(", "// Create.")
        refusal = body.index("if (app.rooted || (await isTheLaneRepo(app)))")
        self.assertLess(refusal, body.rindex('return { kind: "detach" }'))
        self.assertIn("does not make a lane folder for", body)

    def test_a_third_party_worktree_is_never_put_inside_the_code_root(self) -> None:
        body = render_slice("async function fleetWorktreeCreate(", "// List.")
        self.assertIn("underAny(suggested, codeRoots())", body)
        self.assertIn("where no worktree belongs", body)

    def test_a_requested_starting_revision_is_carried_to_lane_new_as_base(self) -> None:
        create = render_slice("async function fleetWorktreeCreate(", "// List.")
        self.assertIn("ensureLane(app, slug, requested)", create)
        lane = render_slice("function ensureLane(", "function laneSlug(")
        self.assertIn('["new", repo, slug, "--base", base] : ["new", repo, slug]', lane)

    def test_a_relative_destination_with_no_readable_session_asks_for_an_absolute_one(self):
        body = render_slice("async function sessionMoveRefusal", "// ---------------------------------------------------------------------------\n// The worktree strategy.")
        self.assertIn('if (target === "?") {', body)
        self.assertIn("the destination came under a name this guard cannot read", TEXT)
        self.assertIn("or one that starts with ~.", body)

    def test_both_refusals_give_the_lane_command(self):
        for start, end in (
            ("function codeTreeRefusal", "function tempRefusal"),
            ("function tempRefusal", "// The directory of one session"),
        ):
            self.assertIn("laneNewHint()", render_slice(start, end))
        self.assertIn("no session lives there", render_slice("function codeTreeRefusal", "function tempRefusal"))
        self.assertIn("no session lives in temp", render_slice("function tempRefusal", "// The directory of one session"))

    def test_one_directory_lookup_per_session_is_shared_by_every_copy(self):
        body = render_slice("async function sessionDirectoryOf", "// Where a session_move would put")
        self.assertIn("engine.lookups?.get(sid)", body)
        self.assertIn("anyHandle(engine.handles, (handle) => handle.get(sid))", body)
        self.assertIn("LANE_MOVE_HANDLE_TIMEOUT_MS", body)
        self.assertIn("const read = (value: unknown): string => sessionDirectoryIn(value);", body)

    def test_a_session_s_directory_is_read_from_where_its_info_keeps_it(self):
        # The live V2 build answers session.get with Session.Info, which keeps the directory
        # under `location` and holds nothing of it at the top level;  an answer flattened
        # the older way is read as well.
        body = render_slice("function sessionDirectoryIn", "async function sessionDirectoryOf")
        self.assertIn('if (typeof location?.directory === "string") return location.directory;', body)
        self.assertIn('return typeof record.directory === "string" ? record.directory : "";', body)
        # The judge and the notice both read a session through that one reader and nothing
        # else.  (The lane mover above keeps the reader it has always had, on purpose;  this
        # pins the built-in judges and the notice.)
        judges = TEXT[TEXT.index("// The built-ins, the worktree strategy and the off-map notice.") :]
        self.assertNotRegex(judges, r"\binfo\.directory\b")
        self.assertNotRegex(judges, r"\binfo\.time_archived\b")
        self.assertIn("const read = (value: unknown): string => sessionDirectoryIn(value);", judges)
        self.assertEqual(judges.count("sessionDirectoryIn("), 2)
        self.assertIn("directory = await sessionDirectoryOf(context, sid);", judges)

    def test_no_host_path_is_baked_in(self):
        self.assertNotRegex(TEXT, r"[/']home/jay")
        self.assertNotIn("/Users/", TEXT)
        self.assertNotIn("/mnt/", TEXT)
        self.assertNotIn("/Volumes/", TEXT)
        self.assertNotIn("/root/", TEXT)


# --------------------------------------------------------------------------------------------------
# The worktree_remove judge.
# --------------------------------------------------------------------------------------------------


class WorktreeRemoveJudge(unittest.TestCase):
    def judge(self) -> str:
        return render_slice("async function worktreeRemoveRefusal(", "// The tree a lane's removal runs from")

    def test_the_directory_is_read_the_way_a_session_move_destination_is_read(self):
        # One resolver for both judges:  the remove judge has no parser of its own.
        body = self.judge()
        self.assertIn('const base = sid ? await sessionDirectoryOf(context, sid) : "";', body)
        self.assertIn("const target = sessionMoveTarget(payload, base);", body)
        self.assertEqual(TEXT.count("function sessionMoveTarget("), 1)
        self.assertIn("sessionMoveTarget(payload, base)", render_slice("async function sessionMoveRefusal", "function unplacedRefusal"))

    def test_only_a_lane_under_a_lanes_root_that_is_not_this_seat_s_is_refused(self):
        body = self.judge()
        self.assertIn("const roots = lanesRoots();", body)
        self.assertIn("if (underAny(target, roots) === null) return null;", body)
        self.assertIn("componentsUnder(target, root, 2)", body)
        self.assertIn("if (parts !== null && parts[1].startsWith(LANE_SEAT_FOLDER)) return null;", body)
        self.assertIn("return foreignLaneRefusal(target);", body)
        # This seat's own lanes pass by their folder name (`opencode-<slug>`), and the lanes root
        # itself is the one the strategy reads too.
        self.assertIn('const LANE_SEAT_FOLDER = "opencode-";', TEXT)
        self.assertEqual(TEXT.count("function lanesRoots("), 1)

    def test_a_directory_outside_every_lanes_root_and_a_call_that_names_none_are_untouched(self):
        # OpenCode's own worktree root is under no lanes root, so it passes as it always did;  a
        # call that names no directory is left to OpenCode's own validation.
        body = self.judge()
        self.assertIn("if (!target) return null;", body)
        self.assertIn("if (underAny(target, roots) === null) return null;", body)
        self.assertNotIn("codeRoots()", body)

    def test_a_directory_that_cannot_be_placed_is_refused(self):
        # A relative directory with no readable session, or a path under a name this guard cannot
        # read, is never an allow:  the call removes a worktree.
        body = self.judge()
        self.assertIn('if (target === "?") return unplacedRefusal();', body)
        self.assertEqual(TEXT.count("function unplacedRefusal("), 1)
        unplaced = render_slice("function unplacedRefusal(", "// ---------------------------------------------------------------------------\n// The worktree strategy.")
        self.assertIn("the destination came under a name this guard cannot read", unplaced)
        self.assertIn("or one that starts with ~.", unplaced)

    def test_the_refusal_is_the_strategy_s_own_words(self):
        refusal = render_slice("function foreignLaneRefusal(", "async function worktreeRemoveRefusal(")
        self.assertIn("is not this seat's lane", refusal)
        self.assertIn("so it is another seat's lane or a review checkout", refusal)
        self.assertIn("`~/apps/lane retire <slug>`", refusal)
        self.assertIn("Nothing was removed.", refusal)
        # One sentence, in one place:  the strategy's remove throws it and the hook's judge returns it.
        self.assertEqual(TEXT.count("function foreignLaneRefusal("), 1)
        self.assertEqual(TEXT.count("is not this seat's lane"), 1)
        self.assertIn("throw strategyRefusal(foreignLaneRefusal(lane));", TEXT)
        self.assertIn("return foreignLaneRefusal(target);", TEXT)


# --------------------------------------------------------------------------------------------------
# The worktree strategy.
# --------------------------------------------------------------------------------------------------


class WorktreeStrategy(unittest.TestCase):
    def test_the_strategy_api_is_feature_detected_and_a_failure_never_breaks_setup(self):
        body = render_slice("async function registerWorktreeStrategy", "// ---------------------------------------------------------------------------\n// The off-map notice.")
        self.assertIn('if (typeof worktree?.transform !== "function") {', body)
        self.assertIn("return false;", body)
        # The whole registration is inside one try, whose catch only logs.
        self.assertLess(body.index("try {"), body.index("worktree.transform"))
        self.assertIn("} catch (error) {", body)
        self.assertEqual(body.count("} catch (error) {"), 1)
        self.assertIn("worktreeStrategyReady = false;", body)
        # A registration that hangs cannot hold setup.
        self.assertIn('sleep(LANE_MOVE_HANDLE_TIMEOUT_MS).then(() => "timeout")', body)

    def test_the_three_operations_are_what_opencode_calls(self):
        body = render_slice("async function registerWorktreeStrategy", "// ---------------------------------------------------------------------------\n// The off-map notice.")
        self.assertIn("id: WORKTREE_STRATEGY_ID", body)
        self.assertIn("create: fleetWorktreeCreate", body)
        self.assertIn("remove: fleetWorktreeRemove", body)
        self.assertIn("list: fleetWorktreeList", body)
        self.assertIn('const WORKTREE_STRATEGY_ID = "fleet-lane";', TEXT)

    def test_the_worktree_import_is_guarded(self):
        # A named import of an export a build lacks fails to link and takes the guard with it.
        self.assertNotRegex(TEXT, r"import \{[^}]*\bWorktree\b[^}]*\} from")
        self.assertIn('import * as Sdk from "@opencode/plugin";', TEXT)
        self.assertIn('const OperationError = ((Sdk as AnyRecord).Worktree as AnyRecord | undefined)?.OperationError', TEXT)
        refusal = render_slice("function strategyRefusal", "type BuiltinTool")
        self.assertIn('typeof OperationError === "function"', refusal)
        self.assertIn(": new Error(message);", refusal)

    def test_the_lane_tool_is_asked_where_the_lane_would_go_and_nothing_else(self):
        body = render_slice("async function lanePlacement", "// Create.  A fleet repo gets its lane")
        self.assertIn('["path", app.app, slug]', body)
        self.assertIn("LANE_PATH_TIMEOUT_MS, laneChildEnv()", body)
        self.assertNotIn('["new", app', body)

    def test_only_a_refusal_about_the_app_reads_as_a_third_party_repo(self):
        body = render_slice("async function lanePlacement", "// Create.  A fleet repo gets its lane")
        # Three ways a repo is not one of the fleet's:  no name the lane tool can take, a lane
        # of another repo than the one asked about, and a refusal about the app.
        self.assertEqual(body.count('return { kind: "detach" };'), 4)  # no repo, a name that makes no lane for a repo the map does not place, and a refusal about the app
        self.assertRegex(body, r'if \(NOT_OUR_APP\.test\(out\)\) return \{ kind: "detach" \};')
        self.assertIn('if (code === 64) {', body)
        # Every other refusal, and a tool that could not answer, refuses the worktree.
        self.assertIn('return { kind: "refuse", reason: "the lane tool refused: "', body)
        self.assertIn('reason: "the lane tool could not answer (exit " + code + "): "', body)

    def test_the_lane_tool_s_answer_must_be_this_repo_s_lane(self):
        body = render_slice("async function lanePlacement", "// Create.  A fleet repo gets its lane")
        self.assertIn('if (parts !== null && parts[0] !== app.app) return { kind: "detach" };', body)

    def test_a_fork_or_namesake_of_a_fleet_repo_is_not_handed_the_fleet_s_lane(self):
        # A source outside the Code and lanes roots is known by its remote's name only, which a
        # fork shares;  so the remote's identity is compared with the integration tree's.
        self.assertIn("return { app, rooted: false, identity: remoteIdentity(origin) ?? undefined };", TEXT)
        body = render_slice("async function isTheLaneRepo", "// The <Repo> and the folder of a lane path")
        self.assertIn("if (app.rooted || app.identity === undefined) return true;", body)
        self.assertIn("const tree = integrationTreeOf(app.app);", body)
        self.assertIn("return identity === null || identity === app.identity;", body)
        self.assertIn('return { kind: await isTheLaneRepo(app) ? "lane" : "detach" };', TEXT)

    def test_a_remote_is_reduced_to_an_identity_and_its_url_is_never_kept(self):
        body = render_slice("function remoteIdentity", "// The integration tree the lane tool")
        self.assertIn('toLowerCase().replace(/\\.git$/, "")', body)
        self.assertIn("if (user >= 0 && slash > user) body = body.slice(user + 1);", body)
        self.assertIn('return segments.length >= 3 ? segments.join("/") : null;', body)
        # No log line carries a remote URL:  only identities, names and paths are logged.
        for call in re.findall(r"laneMoveLog\((.*?)\);\n", TEXT, re.S):
            self.assertNotRegex(call, r"\borigin\b|\burl\b", call[:200])

    def test_a_fleet_repo_gets_the_lane_the_seat_s_lane_tool_makes(self):
        body = render_slice("async function fleetWorktreeCreate", "// List.  The repository root")
        self.assertIn("const slug = laneSlug(basename(resolve(suggested)), \"worktree\");", body)
        self.assertIn("const lanePath = await ensureLane(app, slug, requested);", body)
        self.assertIn("if (lanePath === null) {", body)
        self.assertIn("return { directory: lanePath };", body)
        # Both refusals give the command to run instead, with the repo and the slug filled in.
        self.assertEqual(body.count("`~/apps/lane new "), 2)
        self.assertIn("app +", body)
        self.assertIn("slug +", body)
        self.assertIn("and work in the lane it prints.", body)

    def test_a_third_party_repo_keeps_opencode_s_own_detached_worktree(self):
        body = render_slice("async function fleetWorktreeCreate", "// List.  The repository root")
        self.assertIn('["-C", source, "worktree", "add", "--detach", "--", suggested, ref]', body)
        self.assertIn(': "HEAD";', body)
        self.assertIn("if (added.code !== 0) {", body)
        self.assertIn("git could not add the worktree: ", body)
        self.assertIn("return { directory: suggested };", body)

    def test_the_app_comes_from_the_code_root_a_lane_or_the_origin_remote(self):
        body = render_slice("async function laneAppOf", "// The origin remote of a checkout")
        self.assertIn('if (parts !== null) return { app: parts[0], rooted: true };', body)
        self.assertEqual(body.count("rooted: true"), 2)
        self.assertIn("const origin = await originOf(source);", body)
        self.assertIn("repoFromRemoteUrl(origin)", body)
        self.assertIn("if (origin === null || app === null) return null;", body)
        # A lane under a lanes root is read at depth two and an integration tree at depth one.
        self.assertLess(body.index("componentsUnder(source, root, 1)"), body.index("componentsUnder(source, root, 2)"))

    def test_the_seat_is_the_one_the_lane_children_run_as(self):
        self.assertIn('AGENT_SEAT: "OPENCODE"', TEXT)
        self.assertIn('const LANE_SEAT_FOLDER = "opencode-";', TEXT)
        self.assertEqual(TEXT.count('function laneChildEnv'), 1)
        self.assertIn("LANE_PATH_TIMEOUT_MS, laneChildEnv()", TEXT)
        self.assertIn(
            "runBounded(laneCommand(), base ? [\"new\", repo, slug, \"--base\", base] : [\"new\", repo, slug], 180000, childEnv)",
            TEXT,
        )
        self.assertIn("const childEnv = laneChildEnv();", TEXT)

    def test_list_names_the_root_and_the_lanes_of_the_repo_and_nothing_else(self):
        body = render_slice("async function fleetWorktreeList", "// The folder prefix")
        self.assertIn('["-C", source, "worktree", "list", "--porcelain"]', body)
        self.assertIn('entries.push({ directory, type: "root" });', body)
        self.assertIn("componentsUnder(directory, root, 2) !== null", body)
        self.assertIn('entries.push({ directory, type: "worktree" });', body)
        self.assertEqual(body.count("entries.push("), 2)

    def test_remove_only_removes_this_seat_s_lane_and_only_with_git(self):
        body = render_slice("async function fleetWorktreeRemove", "// Whether an outcome under")
        self.assertIn("This strategy only removes lanes", body)
        self.assertIn("if (parts === null) throw strategyRefusal(onlyLanes);", body)
        self.assertIn("if (!parts[1].startsWith(LANE_SEAT_FOLDER)) {", body)
        # The words live in one place, which the hook's judge returns too.
        self.assertIn("throw strategyRefusal(foreignLaneRefusal(lane));", body)
        refusal = render_slice("function foreignLaneRefusal(", "async function worktreeRemoveRefusal(")
        self.assertIn("is not this seat's lane", refusal)
        self.assertIn("retires ", refusal)
        self.assertIn("`~/apps/lane retire <slug>`", refusal)
        # --force only on a second attempt and only when the call asked for it.
        self.assertIn('if (removal.code !== 0 && input.force === true) {', body)
        self.assertIn('["-C", base, "worktree", "remove", "--", lane]', body)
        self.assertIn('["-C", base, "worktree", "remove", "--force", "--", lane]', body)
        self.assertEqual(body.count('"--force"'), 1)
        self.assertIn('["-C", base, "branch", "-d", "--", branch]', body)
        self.assertIn("if (deleted.code !== 0) laneMoveLog(", body)

    def test_nothing_is_ever_forced_or_removed_by_hand(self):
        self.assertNotIn('"-D"', TEXT)
        self.assertNotIn('"-df"', TEXT)
        self.assertNotRegex(TEXT, r'"rm",\s*"-\w*[rf]')
        self.assertNotIn('"rm -rf"', TEXT)
        self.assertNotIn("rmSync(", TEXT)
        self.assertNotIn("rmdirSync(", TEXT)
        self.assertNotIn("unlinkSync(", TEXT)

    def test_a_forced_removal_is_offered_only_when_git_says_the_tree_has_changes(self):
        body = render_slice("async function fleetWorktreeRemove", "// Whether an outcome under")
        self.assertIn("/contains modified or untracked files|is dirty/i.test(removal.out)", body)
        self.assertIn("dirty && input.force !== true", body)
        self.assertIn("discards uncommitted work and is only for a user who confirmed it", body)

    def test_the_removal_reads_what_it_needs_before_the_lane_is_gone(self):
        body = render_slice("async function fleetWorktreeRemove", "// Whether an outcome under")
        self.assertLess(body.index("const base = await worktreeBase(lane);"), body.index('"worktree", "remove", "--", lane'))
        self.assertLess(body.index("const branch = await checkedOutBranch(lane);"), body.index('"worktree", "remove", "--", lane'))


# --------------------------------------------------------------------------------------------------
# The off-map notice.
# --------------------------------------------------------------------------------------------------


class OffMapNotice(unittest.TestCase):
    def notice_callback(self) -> str:
        return render_slice("async function contextNotice", "// Register the context hook for this copy")

    def notice_registration(self) -> str:
        return render_slice("function startOffMapNotice", "// The V2 registration.")

    def test_one_system_text_is_pushed_for_a_session_in_the_code_tree(self):
        callback = self.notice_callback()
        self.assertIn('event.system.push({ type: "text", text: offMapNotice(directory) });', callback)
        self.assertEqual(callback.count("event.system.push("), 1)
        self.assertEqual(TEXT.count("event.system.push("), 1)
        self.assertIn("if (!inCodeTree(directory)) {", callback)
        self.assertIn("if (state.told.get(sid) === directory) return;", callback)

    def test_it_is_pushed_once_per_session_and_again_after_the_directory_changes(self):
        # The mark is the directory the session was told about:  the same directory again
        # says nothing, another one in the Code tree is told again, and leaving the Code
        # tree clears the mark so a return is told afresh.
        callback = self.notice_callback()
        self.assertIn("state.told.delete(sid);", callback)
        self.assertIn("state.told.set(sid, directory);", callback)
        state = render_slice("type NoticeState", "function inCodeTree")
        self.assertIn("told: Map<string, string>; // the Code-tree directory each session was last told about", state)
        self.assertIn("readFor: WeakMap<object, string>;", state)
        self.assertIn("forgetOldestIn(state.told);", callback)
        self.assertLess(callback.index("state.told.delete(sid);"), callback.index("state.told.set(sid, directory);"))

    def test_the_hook_is_the_context_event_and_is_registered_by_every_copy(self):
        registration = self.notice_registration()
        self.assertIn('if (typeof session?.hook !== "function") {', registration)
        self.assertIn('session.hook("context", (event: unknown) => contextNotice(ctx, event as AnyRecord))', registration)
        self.assertIn("{ supported: false, reason: \"this OpenCode build exposes no session.hook for the context event\" }", registration)
        # The marks are the process's, not a copy's, or every copy would push its own notice.
        self.assertIn('Symbol.for("fleet-lane-guard.off-map-notice.state")', TEXT)
        self.assertIn("const slots = sharedSlots();", render_slice("function noticeState", "// A Map kept to the mover"))
        setup = TEXT[TEXT.index("export default Plugin.define(") :]
        self.assertEqual(setup.count("void startOffMapNotice(context);"), 1)

    def test_a_registration_that_fails_is_logged_and_never_thrown(self):
        registration = self.notice_registration()
        self.assertLess(registration.index("try {"), registration.index('session.hook("context"'))
        self.assertIn("} catch (error) {", registration)
        self.assertRegex(registration, r"Promise\.resolve\(registered\)\.then\(\s*registeredOnce,")
        self.assertEqual(registration.count("throw "), 0)

    def test_nothing_in_the_callback_can_break_the_model_call(self):
        # OpenCode runs the context hooks one after another and does not catch what one
        # throws, so the callback reads the event only where it is sure of it, and every
        # fault ends in the seat's log.
        callback = self.notice_callback()
        self.assertIn('sid = typeof event?.sessionID === "string" ? event.sessionID : "";', callback)
        self.assertIn('if (!sid || !Array.isArray(event.system)) return;', callback)
        self.assertEqual(sorted(set(re.findall(r"event\.([A-Za-z]+)", callback))), ["sessionID", "system"])
        self.assertLess(callback.index("try {"), callback.index("state.readFor.get(event)"))
        self.assertIn("} catch (error) {", callback)
        self.assertEqual(callback.count("} catch (error) {"), 1)
        self.assertIn('laneMoveLog("notice", { session: sid, error:', callback)
        self.assertEqual(callback.count("throw "), 0)

    def test_one_directory_read_per_model_call(self):
        callback = self.notice_callback()
        self.assertIn("let directory = state.readFor.get(event);", callback)
        self.assertIn("directory = await sessionDirectoryOf(context, sid);", callback)
        self.assertIn("state.readFor.set(event, directory);", callback)

    def test_the_notice_says_what_the_directory_is_and_gives_the_lane_command(self):
        body = render_slice("function offMapNotice", "async function contextNotice")
        self.assertIn("is an integration tree: it mirrors origin's main and is never edited", body)
        self.assertIn("is the Code root, which holds the integration trees", body)
        self.assertIn('". Reads there are fine; to change anything, run `~/apps/lane new "', body)
        self.assertIn('(repo ?? "<app>")', body)
        self.assertIn("and do the work in the lane it ", body)

    def test_the_entries_api_is_no_longer_a_second_path(self):
        for leftover in ("instructions", "LaneNoticeHandle", "OffMapNotifier", "noticer", "recheckOffMapNotice", "fleet-lane-map"):
            self.assertNotIn(leftover, TEXT)
        self.assertNotIn("recheckOffMapNotice(sid);", hook_body())

    def test_the_mover_s_field_reads_are_left_unfixed_on_purpose(self):
        body = render_slice("async consider(", "// Join the one engine")
        # Two comment lines, and the second one is indented in the file.
        self.assertIn(
            "// Left unfixed on purpose: v2.1.1 answers session.get with location.directory and time.archived, so these",
            body,
        )
        self.assertIn(
            "// top-level reads are always empty and the mover never moves; the `fleet-lane` worktree strategy replaces it (AFC-1020).",
            body,
        )
        # The reads themselves are exactly as they were.
        self.assertIn('const directory = typeof info.directory === "string" ? info.directory : "";', body)
        self.assertIn("const archived = info.time_archived;", body)


# --------------------------------------------------------------------------------------------------
# The plugin's reading of two tools it does not own:  the guard's shell hints and the lane
# tool's refusal wording.  Both are keyed on in the rendered text, so they are read from the
# real modules here, and a change to either fails this test instead of the fleet's guard.
# --------------------------------------------------------------------------------------------------


class ToolsThePluginReads(unittest.TestCase):
    def test_every_shell_hint_the_guard_keys_on_is_forwarded(self):
        hints = render_slice("const SHELL_TOOL_HINTS = [", "];")
        forwarded = re.findall(r'"([^"]+)"', hints)
        self.assertEqual(sorted(forwarded), sorted(G._SHELL_TOOL_HINTS))

    def test_the_names_without_a_shell_hint_are_what_the_guard_skips(self):
        # The premise of forwarding only shell-like names:  the guard judges a command under a
        # name with a hint and does not under one without, and under `Bash` it always does.
        command = "git clone https://github.com/Simple-With-Us/HogHunter /tmp/hh-never-there"
        for tool, judged in (("Bash", True), ("shell", True), ("bash", True), ("write", False), ("edit", False)):
            with self.subTest(tool=tool):
                decision = G.evaluate({"tool_name": tool, "tool_input": {"command": command}, "cwd": "/"}, None)
                self.assertEqual(decision.action, G.DENY if judged else G.ALLOW, decision)

    def test_the_lane_tool_s_unknown_app_refusal_reads_as_a_third_party_repo(self):
        pattern = re.search(r"const NOT_OUR_APP = /(.+?)/;", TEXT).group(1)
        with tempfile.TemporaryDirectory(prefix="plugin-lane-path-") as home:
            out, err = io.StringIO(), io.StringIO()
            code = lane_module.main(
                ["path", "zz-not-an-app-of-the-fleet", "some-slug"],
                env={"HOME": home, "FLEET_APPS_JSON": str(REGISTRY_FILE), "AGENT_SEAT": "OPENCODE"},
                stdout=out,
                stderr=err,
            )
        self.assertEqual(code, lane_module.EXIT_USAGE)
        self.assertEqual(out.getvalue(), "")
        self.assertRegex(err.getvalue(), r"unknown app")
        self.assertIsNotNone(re.search(pattern, err.getvalue()), (pattern, err.getvalue()))


# --------------------------------------------------------------------------------------------------
# The behavioral dry run.
# --------------------------------------------------------------------------------------------------

DRIVER = r"""
import { chmodSync, existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { resolve as resolvePath } from "node:path";

// argv: the work tree, the mode (env: FLEET_CODE_ROOT names the Code root; home: only ~/Code
// does), the SDK (worktree: it exports Worktree; plain: it does not), and the context hook
// (hook: session.hook is there; no-hook: it is not).
const [work, mode, sdk, contextHook] = process.argv.slice(2);
const code = work + "/code";
const lanes = work + "/lanes";
const home = work + "/home";
const tmpdir = work + "/tmpdir";
const stable = work + "/stable";
const pluginDir = stable + "/opencode-plugin";
const CODE_TREE = code + "/Clutch";
const hasWorktree = sdk === "worktree";
const hasHook = contextHook === "hook";

const checks = [];
const fail = (name, detail) => checks.push("FAIL " + name + (detail ? ": " + detail : ""));
const ok = (name) => checks.push("ok " + name);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const real = (path) => {
  try {
    return realpathSync(path);
  } catch {
    return path;
  }
};
const LANE_HINT = "`~/apps/lane new <app> <slug>`";

// ---- TypeScript to JavaScript, by whatever this host has -------------------------------
const require = createRequire(pluginDir + "/index.ts");
function strip(source) {
  try {
    const stripped = require("node:module").stripTypeScriptTypes(source, { mode: "strip" });
    if (typeof stripped === "string") return stripped;
  } catch (error) {
    if (!error || error.code !== "ERR_NO_TYPESCRIPT") throw error;
  }
  for (const name of ["amaro", "esbuild", "typescript"]) {
    let tool;
    try {
      tool = require(name);
    } catch {
      continue;
    }
    if (name === "amaro") return tool.transformSync(source, {}).code;
    if (name === "esbuild") {
      return tool.transformSync(source, { loader: "ts", format: "esm", target: "es2022" }).code;
    }
    return tool.transpileModule(source, {
      compilerOptions: { target: tool.ScriptTarget.ES2022, module: tool.ModuleKind.ESNext },
    }).outputText;
  }
  return null;
}

const javascript = strip(readFileSync(pluginDir + "/index.ts", "utf8"));
if (javascript === null) {
  console.log("SKIP nothing on this node turns TypeScript into JavaScript");
  process.exit(0);
}
mkdirSync(stable + "/node_modules/@opencode/plugin", { recursive: true });
writeFileSync(
  stable + "/node_modules/@opencode/plugin/package.json",
  JSON.stringify({ name: "@opencode/plugin", version: "0.0.0", type: "module", main: "index.js" }),
);
writeFileSync(
  stable + "/node_modules/@opencode/plugin/index.js",
  hasWorktree
    ? [
        "export class OperationError extends Error {",
        "  constructor(args) { super(args.message); this.name = 'Worktree.OperationError';",
        "    this._tag = 'Worktree.OperationError'; this.forceRequired = args.forceRequired; }",
        "}",
        "export const Worktree = { OperationError };",
        "export const Plugin = { define(definition) { return definition; } };",
      ].join("\n") + "\n"
    : "export const Plugin = { define(definition) { return definition; } };\n",
);
writeFileSync(pluginDir + "/index.js", javascript);

// ---- the fake lane tool:  it records every call and answers by rule --------------------
writeFileSync(
  work + "/fake-lane",
  [
    "#!/usr/bin/env node",
    "const fs = require('node:fs');",
    "const work = process.env.OPENCODE_DRYRUN_WORK;",
    "const argv = process.argv.slice(2);",
    "fs.appendFileSync(work + '/lane-calls.log',",
    "  'CALL ' + argv.join(' ') + ' SEAT=' + (process.env.AGENT_SEAT || '<unset>') + '\\n');",
    "let rules = {};",
    "try { rules = JSON.parse(fs.readFileSync(work + '/lane-rules.json', 'utf8')); } catch {}",
    "const rule = rules[argv[0] + ' ' + argv[1]] || rules[argv[0] + ' *'] || null;",
    "if (!rule) {",
    "  console.error(\"lane: refused: unknown app '\" + argv[1] + \"'; candidates:\\n  DealDex  (folder DealDex, prefix dealdex)\");",
    "  process.exit(64);",
    "}",
    "const fill = (text) => text.replace(/<app>/g, argv[1]).replace(/<slug>/g, argv[2] || '');",
    "if (rule.out) process.stdout.write(fill(rule.out) + '\\n');",
    "if (rule.err) process.stderr.write(fill(rule.err) + '\\n');",
    "process.exit(rule.code === undefined ? 0 : rule.code);",
    "",
  ].join("\n"),
);
chmodSync(work + "/fake-lane", 0o755);

// The fleet's lane tool as the plugin should find it:  it serves the fleet's repos and refuses
// any other app (the fake refuses with exit 64 and the lane tool's own words).  A case that
// needs another answer swaps the rules for as long as it runs.
const L = JSON.stringify(lanes).slice(1, -1);
const SERVED = { code: 0, out: L + "/<app>/opencode-<slug>" };
const DEFAULT_RULES = {
  "path Clutch": SERVED,
  "path Broken": SERVED,
  "new Clutch": {
    code: 0,
    out: "lane: created " + L + "/<app>/opencode-<slug> (branch opencode/<slug>)\n" + L + "/<app>/opencode-<slug>",
  },
};
const rules = (next) => writeFileSync(work + "/lane-rules.json", JSON.stringify(next));
const laneCalls = () => {
  try {
    return readFileSync(work + "/lane-calls.log", "utf8").split("\n").filter(Boolean);
  } catch {
    return [];
  }
};
const guardCalls = () => {
  try {
    return readFileSync(work + "/guard-calls.log", "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line));
  } catch {
    return [];
  }
};
rules(DEFAULT_RULES);

// ---- the fake OpenCode:  sessions, a push-able event stream, and the plugin's copies ----
// session.get answers in the shape of the live V2 build (Session.Info):  the directory under
// `location`.  One session is answered in the older, flat shape, and one cannot be read at all.
const at = (directory) => ({ location: { directory }, title: "", slug: "quiet" });
const sessions = {
  ses_root00000000001: at(code),
  ses_tree00000000002: at(CODE_TREE),
  ses_inside000000003: at(CODE_TREE + "/packages/web"),
  ses_lanes0000000004: at(lanes),
  ses_lane00000000005: at(lanes + "/Clutch/opencode-here"),
  ses_home00000000006: at(home),
  ses_temp00000000007: at("/tmp/quiet-elsewhere"),
  ses_flat00000000008: { directory: CODE_TREE + "/flat", title: "", slug: "quiet-flat" },
  ses_boom00000000009: at(CODE_TREE + "/unreadable"),
};
const unreadable = new Set();
const subscribers = [];
const push = (event) => {
  for (const subscriber of subscribers) {
    subscriber.queue.push(event);
    if (subscriber.wake) {
      subscriber.wake();
      subscriber.wake = null;
    }
  }
};
const subscribe = () => {
  const subscriber = { queue: [], wake: null };
  subscribers.push(subscriber);
  return (async function* () {
    for (;;) {
      while (subscriber.queue.length) yield subscriber.queue.shift();
      await new Promise((resolve) => {
        subscriber.wake = resolve;
      });
    }
  })();
};
const registrations = [];
const sessionHooks = {};
const strategies = [];
const moved = [];

function context(withStrategy) {
  const session = {
    get: async ({ sessionID }) => {
      if (unreadable.has(sessionID)) throw new Error("session " + sessionID + " could not be read");
      const found = sessions[sessionID];
      return found ? { ...found } : null;
    },
    move: async (args) => {
      moved.push(args);
      return args;
    },
  };
  // The v2 context:  session.hook(name, callback) registers for one kind of event, and
  // OpenCode later calls every registered callback for an event, in order, on one object.
  if (hasHook) {
    session.hook = async (name, callback) => {
      sessionHooks[name] = sessionHooks[name] || [];
      sessionHooks[name].push(callback);
      return {};
    };
  }
  return {
    location: { directory: lanes },
    tool: {
      hook: async (name, callback) => {
        registrations.push({ name, callback });
        return {};
      },
    },
    session,
    event: { subscribe },
    ...(withStrategy
      ? {
          worktree: {
            transform: async (edit) => {
              await edit({
                add: (strategy) => {
                  strategies.push(strategy);
                },
              });
              return {};
            },
          },
        }
      : {}),
  };
}

const definition = (await import(pathToFileURL(pluginDir + "/index.js").href)).default;
const hooks = () => registrations.filter((entry) => entry.name === "execute.before").map((entry) => entry.callback);
const attempt = async (hook, event) => {
  try {
    await hook(event);
    return null;
  } catch (error) {
    return error;
  }
};
const message = (error) => String(error && error.message ? error.message : error);
const allows = async (hook, name, event) => {
  const error = await attempt(hook, event);
  if (error) fail(name, "refused: " + message(error).slice(0, 260));
  else ok(name);
};
// An "allowed" expectation whose destination is inside the fixture tree.  On a host whose temp
// folder is the base of the fixture (CI, with TMPDIR unset), every such destination lies inside a
// temp root and the judge refuses it as temp, as it should;  there the same check proves that
// refusal instead.  It is one check either way, so the counts the test expects do not move.
const TEMP_ROOTS = ["/tmp", "/private/tmp", "/var/tmp", "/var/folders", process.env.TMPDIR].filter(
  (root) => typeof root === "string" && root.trim() && root.trim() !== "/",
);
const insideTemp = (path) => {
  if (typeof path !== "string" || !path) return false;
  let spelled;
  try {
    if (path === "~") spelled = resolvePath(home);
    else if (path.startsWith("~/")) spelled = resolvePath(home + path.slice(1));
    else if (path.startsWith("/")) spelled = resolvePath(path);
    else spelled = resolvePath(lanes, path);
  } catch {
    return false;
  }
  return TEMP_ROOTS.some((root) => {
    const under = resolvePath(root.trim());
    return spelled === under || spelled.startsWith(under + "/");
  });
};
const allowsOutsideTemp = async (hook, name, event) => {
  const destination = (event.input || {}).directory;
  return insideTemp(destination) ? refuses(hook, name, event, "temp") : allows(hook, name, event);
};
const refuses = async (hook, name, event, ...needles) => {
  const error = await attempt(hook, event);
  if (!error) {
    fail(name, "it was allowed");
    return null;
  }
  const text = message(error);
  const missing = needles.filter((needle) => !text.includes(needle));
  if (missing.length) fail(name, "the message lacks " + JSON.stringify(missing) + ": " + text.slice(0, 260));
  else ok(name);
  return error;
};

// ---- 1. a copy of a build without the strategy API --------------------------------------
await definition.setup(context(false));
const bare = hooks()[0];
await refuses(
  bare,
  "worktree_create is denied without the strategy",
  { tool: "opencode_worktree_create", input: { name: "UI Improvement" } },
  LANE_HINT,
  "off the lane map",
);
await refuses(
  bare,
  "the bare tool name is denied too",
  { tool: "worktree_create", input: { name: "UI Improvement" } },
  LANE_HINT,
);
{
  const error = await attempt(bare, { tool: "opencode_worktree_create", input: { name: "x" } });
  if (error && message(error).includes(lanes)) ok("the denial names the lanes root the environment names");
  else fail("the denial names the lanes root the environment names", lanes);
}
// A lane the strategy never made — in this copy there is no strategy at all — is refused by the
// hook's own judge, because OpenCode's bundled git strategy would take any seat's.
const judged = await refuses(
  bare,
  "worktree_remove of another seat's lane is refused without the strategy",
  { tool: "opencode_worktree_remove", input: { directory: lanes + "/Clutch/claude-peer", force: true } },
  "is not this seat's lane",
  "`~/apps/lane retire <slug>`",
  "Nothing was removed",
);
await allows(bare, "worktree_remove of this seat's own lane passes the hook without the strategy", {
  tool: "opencode_worktree_remove",
  input: { directory: lanes + "/Clutch/opencode-src" },
});
await allows(bare, "worktree_remove inside OpenCode's own worktree root passes the hook", {
  tool: "opencode_worktree_remove",
  input: { directory: home + "/.local/share/opencode/worktree/abc123/UI Improvement B" },
});
await allows(bare, "worktree_remove of a directory outside every lanes root passes the hook", {
  tool: "opencode_worktree_remove",
  input: { directory: home + "/src/left-pad" },
});
await allows(bare, "a tool with no command and no built-in id is still not judged", {
  tool: "write",
  input: { filePath: "/repo/src/a.ts", content: "x".repeat(200000) },
});

// ---- 2. a copy with the strategy --------------------------------------------------------
await definition.setup(context(true));
const hook = hooks()[1];
if (strategies.length !== 1) {
  fail("the strategy reaches the editor once", "strategies: " + strategies.length);
}
await allows(hook, "worktree_create is allowed with the strategy registered", {
  tool: "opencode_worktree_create",
  input: { name: "UI Improvement" },
});
await refuses(
  hook,
  "worktree_remove of another seat's lane is refused with the strategy registered too",
  { tool: "opencode_worktree_remove", input: { directory: lanes + "/Clutch/claude-peer", force: true } },
  "is not this seat's lane",
);
await allows(hook, "worktree_remove of this seat's own lane still passes the hook to the strategy", {
  tool: "opencode_worktree_remove",
  input: { directory: lanes + "/Clutch/opencode-merged" },
});
await allows(hook, "an unrelated built-in is not judged", {
  tool: "opencode_session_list",
  input: {},
});

// ---- 3. the guard is asked with the real name only for a shell-like tool ----------------
const before = guardCalls().length;
for (const event of [
  { tool: "bash", input: { command: "echo hello" } },
  { tool: "shell", input: { command: "echo hello" } },
  { tool: "mcp__fleet__start_process", input: { command: "echo hello" } },
  { tool: "write", input: { command: "echo hello" } },
  { tool: "edit", input: { filePath: "/repo/a.ts", oldText: "a", newText: "b" } },
]) {
  await attempt(hook, event);
}
{
  const names = guardCalls().slice(before).map((call) => call.tool_name);
  const expected = ["bash", "shell", "mcp__fleet__start_process", "Bash"];
  if (JSON.stringify(names) === JSON.stringify(expected)) {
    ok("a shell-like tool is forwarded under its real name and every other tool under Bash");
  } else {
    fail("a shell-like tool is forwarded under its real name and every other tool under Bash", JSON.stringify(names));
  }
}

// ---- 4. session_move --------------------------------------------------------------------
const tag = mode === "home" ? "[home root] " : "";
const move = (sessionID, input, tool = "opencode_session_move") => ({ tool, sessionID, input });
const LANE = "ses_lane00000000005";
const TREE = "ses_tree00000000002";
await refuses(hook, tag + "session_move to the Code root is refused", move(LANE, { directory: code }), LANE_HINT, "is the Code root");
await refuses(hook, tag + "session_move into an integration tree is refused", move(LANE, { directory: CODE_TREE }), LANE_HINT, "under the Code root");
await refuses(
  hook,
  tag + "session_move inside an integration tree is refused",
  move(LANE, { directory: CODE_TREE + "/packages/web" }),
  LANE_HINT,
  "under the Code root",
);
await refuses(
  hook,
  tag + "session_move to a folder that does not exist yet under the Code root is refused",
  move(LANE, { directory: code + "/New-Repo/nested/deeper" }),
  LANE_HINT,
  "under the Code root",
);
await refuses(
  hook,
  tag + "a relative destination that climbs into the Code tree is refused",
  move(LANE, { directory: "../../../code/Clutch" }),
  LANE_HINT,
  "under the Code root",
);
await refuses(hook, tag + "a ~-spelled destination in the Code tree is refused", move(LANE, { directory: "~/Code/Clutch" }), LANE_HINT);
await refuses(
  hook,
  tag + "the named session's directory is where a relative destination starts",
  move(LANE, { sessionID: TREE, directory: "../Other-Repo" }),
  LANE_HINT,
  "under the Code root",
);
await refuses(
  hook,
  tag + "a relative destination for the calling session is read from where it is",
  { tool: "session_move", sessionID: TREE, input: { directory: "." } },
  LANE_HINT,
  "under the Code root",
);
await refuses(hook, tag + "session_move to /tmp is refused", move(LANE, { directory: "/tmp/x-session" }), LANE_HINT, "temp");
await refuses(hook, tag + "session_move to /private/tmp is refused", move(LANE, { directory: "/private/tmp/x-session" }), LANE_HINT, "temp");
await refuses(hook, tag + "session_move to /var/tmp is refused", move(LANE, { directory: "/var/tmp/x-session" }), LANE_HINT, "temp");
await refuses(hook, tag + "session_move under TMPDIR is refused", move(LANE, { directory: tmpdir + "/scratch-session" }), LANE_HINT, "temp");
await refuses(
  hook,
  tag + "a relative destination that lands in temp is refused",
  move("ses_temp00000000007", { directory: "../x-session" }),
  LANE_HINT,
  "temp",
);
await refuses(
  hook,
  tag + "a relative destination with no readable session is refused with the remedy",
  move("ses_unknown00000009", { directory: "../x" }),
  "absolute directory",
);
await refuses(hook, tag + "the dotted tool id is judged too", move(LANE, { directory: code }, "opencode.session_move"), LANE_HINT);
await refuses(
  hook,
  tag + "a session answered in the older flat shape is judged from its directory too",
  move("ses_flat00000000008", { directory: "." }),
  LANE_HINT,
  "under the Code root",
);
await allowsOutsideTemp(hook, tag + "session_move to the lanes root is allowed", move(TREE, { directory: lanes }));
await allowsOutsideTemp(hook, tag + "session_move into a lane that exists is allowed", move("ses_root00000000001", { directory: lanes + "/Clutch/opencode-here" }));
await allowsOutsideTemp(hook, tag + "session_move into a lane that does not exist yet is allowed", move(LANE, { directory: lanes + "/Clutch/opencode-next" }));
await allowsOutsideTemp(hook, tag + "session_move to the home folder is allowed", move(LANE, { directory: home }));
await allowsOutsideTemp(hook, tag + "session_move to scratch under the home is allowed", move(LANE, { directory: home + "/scratch/x" }));
await allowsOutsideTemp(hook, tag + "session_move to a third-party repo is allowed", move(LANE, { directory: home + "/src/left-pad" }));
await allowsOutsideTemp(
  hook,
  tag + "session_move to OpenCode's own worktree root is allowed",
  move(LANE, { directory: home + "/.local/share/opencode/worktree/abc123/UI Improvement" }),
);
await allowsOutsideTemp(hook, tag + "a relative destination inside the lanes root is allowed", move("ses_lanes0000000004", { directory: "Clutch/opencode-next" }));
await allowsOutsideTemp(hook, tag + "~ alone is allowed", move(LANE, { directory: "~" }));
await allows(hook, tag + "an absolute destination needs no readable session", move("ses_unknown00000009", { directory: "/opt/anywhere" }));
await allows(hook, tag + "a call with no destination is left to OpenCode's own validation", move(LANE, {}));
await allowsOutsideTemp(hook, tag + "a session already in the Code tree may leave it", move(TREE, { directory: lanes + "/Clutch/opencode-here" }));

const strategy = strategies[0];
if (strategy) {
  // ---- 5. create -----------------------------------------------------------------------
  const suggestedFor = (name) => home + "/.local/share/opencode/worktree/abc123/" + name;
  const laneOf = (repo, slug) => lanes + "/" + repo + "/opencode-" + slug;
  const refusalOf = async (name, run, ...needles) => {
    try {
      await run();
    } catch (error) {
      const text = message(error);
      const missing = needles.filter((needle) => !text.includes(needle));
      if (missing.length) fail(name, "the message lacks " + JSON.stringify(missing) + ": " + text.slice(0, 260));
      else ok(name);
      return error;
    }
    fail(name, "it did not refuse");
    return null;
  };
  const callsBefore = laneCalls().length;

  let made = await strategy.create({ sourceDirectory: CODE_TREE, directory: suggestedFor("UI Improvement") });
  if (made && made.directory === laneOf("Clutch", "ui-improvement")) ok("a fleet repo's worktree becomes its lane");
  else fail("a fleet repo's worktree becomes its lane", JSON.stringify(made));
  const first = laneCalls().slice(callsBefore);
  if (
    first.includes("CALL path Clutch ui-improvement SEAT=OPENCODE") &&
    first.includes("CALL new Clutch ui-improvement SEAT=OPENCODE")
  ) {
    ok("the lane tool is asked where the lane goes and then to make it, as OPENCODE");
  } else {
    fail("the lane tool is asked where the lane goes and then to make it, as OPENCODE", JSON.stringify(first));
  }

  made = await strategy.create({ sourceDirectory: lanes + "/Clutch/opencode-src", directory: suggestedFor("From Lane") });
  if (made && made.directory === laneOf("Clutch", "from-lane")) ok("a source that is a lane names its repo");
  else fail("a source that is a lane names its repo", JSON.stringify(made));

  made = await strategy.create({
    sourceDirectory: home + "/.local/share/opencode/worktree/abc123/UI Improvement B",
    directory: suggestedFor("Elsewhere"),
  });
  if (made && made.directory === laneOf("Clutch", "elsewhere")) ok("a source anywhere else names its repo by its origin remote");
  else fail("a source anywhere else names its repo by its origin remote", JSON.stringify(made));

  made = await strategy.create({ sourceDirectory: CODE_TREE, directory: suggestedFor("UI Improvement-2") });
  if (made && made.directory === laneOf("Clutch", "ui-improvement-2")) ok("OpenCode's collision suffix names a lane of its own");
  else fail("OpenCode's collision suffix names a lane of its own", JSON.stringify(made));

  const detachedAt = home + "/.local/share/opencode/worktree/def456/left-pad-fix";
  made = await strategy.create({ sourceDirectory: home + "/src/left-pad", directory: detachedAt });
  if (made && made.directory === detachedAt && existsSync(detachedAt + "/README.md")) {
    ok("a third-party repo keeps OpenCode's own detached worktree");
  } else {
    fail("a third-party repo keeps OpenCode's own detached worktree", JSON.stringify(made));
  }
  if (readFileSync(detachedAt + "/.git", "utf8").startsWith("gitdir:")) ok("the detached worktree is a linked worktree of its repo");
  else fail("the detached worktree is a linked worktree of its repo", "no gitdir");
  {
    const calls = laneCalls();
    if (calls.includes("CALL path left-pad left-pad-fix SEAT=OPENCODE") && !calls.some((line) => line.startsWith("CALL new left-pad"))) {
      ok("no lane is made for a third-party repo");
    } else {
      fail("no lane is made for a third-party repo", JSON.stringify(calls.filter((line) => line.includes("left-pad"))));
    }
  }

  {
    const before = laneCalls().length;
    made = await strategy.create({ sourceDirectory: CODE_TREE, directory: suggestedFor("On Branch"), branch: "origin/feature-x" });
    const calls = laneCalls().slice(before);
    if (
      made &&
      made.directory === laneOf("Clutch", "on-branch") &&
      calls.includes("CALL new Clutch on-branch --base origin/feature-x SEAT=OPENCODE")
    ) {
      ok("a requested starting revision is carried to lane new as --base");
    } else {
      fail("a requested starting revision is carried to lane new as --base", JSON.stringify([made, calls]));
    }
  }
  await refusalOf(
    "a third-party worktree is never put inside the Code root",
    () => strategy.create({ sourceDirectory: home + "/src/left-pad", directory: code + "/left-pad-wt" }),
    "inside the Code root",
  );

  rules({ ...DEFAULT_RULES, "path trading": { code: 0, out: lanes + "/Socratic-Trade/opencode-<slug>" } });
  const collidingAt = home + "/.local/share/opencode/worktree/aaa111/trading-fix";
  made = await strategy.create({ sourceDirectory: home + "/src/trading", directory: collidingAt });
  rules(DEFAULT_RULES);
  if (made && made.directory === collidingAt && existsSync(collidingAt + "/README.md")) {
    ok("a third-party repo that shares an app's prefix is not handed that app's lane");
  } else {
    fail("a third-party repo that shares an app's prefix is not handed that app's lane", JSON.stringify(made));
  }

  const namesakeAt = home + "/.local/share/opencode/worktree/bbb222/namesake-fix";
  made = await strategy.create({ sourceDirectory: home + "/src/namesake", directory: namesakeAt });
  if (made && made.directory === namesakeAt && existsSync(namesakeAt + "/README.md")) {
    ok("a fork or namesake of a fleet repo keeps its own worktree, not the fleet's lane");
  } else {
    fail("a fork or namesake of a fleet repo keeps its own worktree, not the fleet's lane", JSON.stringify(made));
  }

  rules({
    ...DEFAULT_RULES,
    "path Clutch": {
      code: 64,
      err:
        "lane: refused: slug 'claude-x' would make the lane name 'opencode-claude-x' read as seat " +
        "'claude' and slug 'x', not seat 'opencode'.  Pick a slug that does not start with a seat name.",
    },
  });
  const refused = await refusalOf(
    "a fleet repo the lane tool will not name a lane for is refused, with the lane command",
    () => strategy.create({ sourceDirectory: CODE_TREE, directory: suggestedFor("claude x") }),
    "lane tool refused",
    "read as seat 'claude'",
    "`~/apps/lane new Clutch claude-x`",
  );
  rules(DEFAULT_RULES);
  if (refused) {
    const tagged = refused._tag === "Worktree.OperationError";
    if (tagged === hasWorktree) {
      ok(
        hasWorktree
          ? "a refusal is a Worktree.OperationError where the SDK exports Worktree"
          : "a refusal is a plain Error where the SDK does not export Worktree",
      );
    } else {
      fail("the refusal is the error class the SDK allows", "tagged: " + tagged);
    }
  }

  rules({ ...DEFAULT_RULES, "new Broken": { code: 69, err: "lane: error: fetch failed" } });
  await refusalOf(
    "a lane new that fails is refused, with the lane command",
    () => strategy.create({ sourceDirectory: home + "/src/broken", directory: suggestedFor("Broken Thing") }),
    "did not make a lane",
    "`~/apps/lane new Broken broken-thing`",
  );
  rules(DEFAULT_RULES);

  const laneCommand = process.env.OPENCODE_LANE_CMD;
  process.env.OPENCODE_LANE_CMD = work + "/no-such-lane";
  await refusalOf(
    "a lane tool that cannot answer is refused, never a worktree off the map",
    () => strategy.create({ sourceDirectory: home + "/src/broken", directory: suggestedFor("Broken Again") }),
    "could not answer (exit 127)",
  );
  process.env.OPENCODE_LANE_CMD = laneCommand;
  if (!existsSync(suggestedFor("claude x")) && !existsSync(home + "/.local/share/opencode/worktree/abc123/Broken Thing")) {
    ok("a refused worktree is not made anywhere");
  } else {
    fail("a refused worktree is not made anywhere", "a directory exists");
  }

  // ---- 6. list -------------------------------------------------------------------------
  const listed = await strategy.list(CODE_TREE);
  const roots = listed.filter((entry) => entry.type === "root").map((entry) => real(entry.directory));
  const worktrees = listed.filter((entry) => entry.type === "worktree").map((entry) => real(entry.directory)).sort();
  if (JSON.stringify(roots) === JSON.stringify([real(CODE_TREE)])) ok("list names the integration tree as the root");
  else fail("list names the integration tree as the root", JSON.stringify(roots));
  const expected = ["claude-peer", "opencode-dirty", "opencode-merged", "opencode-own", "opencode-src", "review-pr-12"]
    .map((name) => real(lanes + "/Clutch/" + name))
    .sort();
  if (JSON.stringify(worktrees) === JSON.stringify(expected)) {
    ok("list names every lane of the repo under the lanes root, other seats' included");
  } else {
    fail("list names every lane of the repo under the lanes root, other seats' included", JSON.stringify(worktrees));
  }
  if (JSON.stringify(await strategy.list(home + "/not-a-repo")) === "[]") ok("list of a folder that is not a repo is empty");
  else fail("list of a folder that is not a repo is empty", "not empty");

  // ---- 7. remove -----------------------------------------------------------------------
  const remove = (input) => strategy.remove(input);
  const still = (path) => existsSync(path);
  const strategyRefused = await refusalOf(
    "remove refuses another seat's lane and leaves it",
    () => remove({ directory: lanes + "/Clutch/claude-peer", force: true }),
    "is not this seat's lane",
    "`~/apps/lane retire <slug>`",
    "Nothing was removed",
  );
  if (judged && strategyRefused && message(judged) === message(strategyRefused)) {
    ok("the hook's refusal is the strategy's own words");
  } else {
    fail(
      "the hook's refusal is the strategy's own words",
      JSON.stringify([message(judged), message(strategyRefused)]),
    );
  }
  if (still(lanes + "/Clutch/claude-peer")) ok("the other seat's lane is still there");
  else fail("the other seat's lane is still there", "it is gone");
  await refusalOf(
    "remove refuses a review checkout",
    () => remove({ directory: lanes + "/Clutch/review-pr-12" }),
    "is not this seat's lane",
  );
  await refusalOf("remove refuses the integration tree", () => remove({ directory: CODE_TREE, force: true }), "only removes lanes");
  await refusalOf("remove refuses a folder in temp", () => remove({ directory: "/tmp/anything", force: true }), "only removes lanes");
  await refusalOf("remove refuses the lanes root itself", () => remove({ directory: lanes }), "only removes lanes");
  await refusalOf(
    "remove refuses a tool-managed worktree that is not a lane",
    () => remove({ directory: lanes + "/_codex/some-slug/Clutch", force: true }),
    "only removes lanes",
  );
  if (still(CODE_TREE) && still(lanes + "/_codex/some-slug/Clutch") && still(lanes)) ok("what remove refused is untouched");
  else fail("what remove refused is untouched", "something is gone");

  const branches = () =>
    execFileSync("git", ["-C", CODE_TREE, "branch", "--list"], { encoding: "utf8" })
      .split("\n")
      .map((line) => line.trim().replace(/^\*\s+/, ""))
      .filter(Boolean);
  await remove({ directory: lanes + "/Clutch/opencode-merged" });
  if (!still(lanes + "/Clutch/opencode-merged")) ok("remove takes this seat's clean lane away with git");
  else fail("remove takes this seat's clean lane away with git", "it is still there");
  if (!branches().includes("opencode/merged")) ok("a merged branch goes with its lane");
  else fail("a merged branch goes with its lane", JSON.stringify(branches()));

  await remove({ directory: lanes + "/Clutch/opencode-own" });
  if (!still(lanes + "/Clutch/opencode-own")) ok("remove takes away a lane whose work is not merged");
  else fail("remove takes away a lane whose work is not merged", "it is still there");
  if (branches().includes("opencode/own")) ok("a branch git keeps for being unmerged is kept, never forced");
  else fail("a branch git keeps for being unmerged is kept, never forced", JSON.stringify(branches()));

  writeFileSync(lanes + "/Clutch/opencode-dirty/untracked.txt", "x\n");
  const dirty = await refusalOf(
    "remove refuses a lane with changes while force was not asked for",
    () => remove({ directory: lanes + "/Clutch/opencode-dirty" }),
    "git did not remove the lane",
    "contains modified or untracked files",
    "`~/apps/lane retire <slug>`",
  );
  if (still(lanes + "/Clutch/opencode-dirty/untracked.txt")) ok("the lane with changes is still there");
  else fail("the lane with changes is still there", "it is gone");
  if (dirty) {
    const offered = dirty.forceRequired === true;
    if (offered === hasWorktree) ok(hasWorktree ? "only then is a forced removal offered" : "a plain Error offers no forced removal");
    else fail("only then is a forced removal offered", "forceRequired: " + dirty.forceRequired);
  }
  await remove({ directory: lanes + "/Clutch/opencode-dirty", force: true });
  if (!still(lanes + "/Clutch/opencode-dirty")) ok("a confirmed forced removal takes the lane with changes away");
  else fail("a confirmed forced removal takes the lane with changes away", "it is still there");
}

// ---- 8. the off-map notice, through the context hook ------------------------------------
// OpenCode calls every callback registered for the `context` event, one after another, on
// one event object, and sends that object's system parts to the model.
const contextHooks = sessionHooks.context || [];
// One model call for a session:  what the hooks added to the system parts it sends.
const modelCall = async (sessionID, event = {}) => {
  const call = {
    sessionID,
    model: {},
    system: [{ type: "text", text: "the system prompt" }],
    messages: [],
    options: {},
    agent: "build",
    tools: {},
    ...event,
  };
  for (const callback of contextHooks) await callback(call);
  return Array.isArray(call.system) ? call.system.slice(1) : [];
};
const told = (parts) => parts.filter((part) => part.type === "text" && part.text.includes("~/apps/lane new"));

if (hasHook) {
  if (contextHooks.length === 2) ok("each copy registers the context hook");
  else fail("each copy registers the context hook", "hooks: " + contextHooks.length);

  let added = await modelCall(TREE);
  if (told(added).length === 1) ok("a session in the Code tree is told once per model call, by one copy only");
  else fail("a session in the Code tree is told once per model call, by one copy only", JSON.stringify(added));
  const notice = told(added)[0];
  if (
    notice &&
    notice.text.includes(CODE_TREE) &&
    notice.text.includes("is an integration tree") &&
    notice.text.includes("`~/apps/lane new Clutch <slug>`") &&
    notice.text.includes("Reads there are fine")
  ) {
    ok("the notice says what the directory is, that reads are fine, and the lane command");
  } else {
    fail("the notice says what the directory is, that reads are fine, and the lane command", JSON.stringify(notice));
  }
  added = await modelCall(TREE);
  if (told(added).length === 0) ok("and not again while the session stays where it is");
  else fail("and not again while the session stays where it is", JSON.stringify(added));

  added = await modelCall("ses_root00000000001");
  if (told(added).length === 1 && told(added)[0].text.includes("is the Code root") && told(added)[0].text.includes("`~/apps/lane new <app> <slug>`")) {
    ok("a session at the Code root itself is told the generic command");
  } else {
    fail("a session at the Code root itself is told the generic command", JSON.stringify(added));
  }
  added = await modelCall("ses_inside000000003");
  if (told(added).length === 1 && told(added)[0].text.includes(CODE_TREE + "/packages/web") && told(added)[0].text.includes("`~/apps/lane new Clutch <slug>`")) {
    ok("a session inside an integration tree is told its repo");
  } else {
    fail("a session inside an integration tree is told its repo", JSON.stringify(added));
  }
  added = await modelCall("ses_flat00000000008");
  if (told(added).length === 1) ok("a session answered in the older flat shape is told too");
  else fail("a session answered in the older flat shape is told too", JSON.stringify(added));

  let quiet = 0;
  for (const sid of ["ses_lanes0000000004", "ses_lane00000000005", "ses_home00000000006", "ses_temp00000000007"]) {
    quiet += told(await modelCall(sid)).length;
  }
  if (quiet === 0) ok("the lanes root, a lane, the home folder and temp are told nothing");
  else fail("the lanes root, a lane, the home folder and temp are told nothing", String(quiet));

  added = await modelCall(undefined);
  if (told(added).length === 0) ok("an event with no session is skipped, and quietly");
  else fail("an event with no session is skipped, and quietly", JSON.stringify(added));
  added = await modelCall("ses_inside000000003", { system: undefined });
  if (told(added).length === 0) ok("an event with no system array is skipped, and quietly");
  else fail("an event with no system array is skipped, and quietly", JSON.stringify(added));

  unreadable.add("ses_boom00000000009");
  added = await modelCall("ses_boom00000000009");
  if (told(added).length === 0) ok("a session that cannot be read is told nothing, and the model call is not broken");
  else fail("a session that cannot be read is told nothing, and the model call is not broken", JSON.stringify(added));

  sessions[TREE].location.directory = CODE_TREE + "/packages/other";
  added = await modelCall(TREE);
  if (told(added).length === 1 && told(added)[0].text.includes(CODE_TREE + "/packages/other")) {
    ok("a session is told again when its directory changes inside the Code tree");
  } else {
    fail("a session is told again when its directory changes inside the Code tree", JSON.stringify(added));
  }
  sessions[TREE].location.directory = lanes + "/Clutch/opencode-here";
  added = await modelCall(TREE);
  if (told(added).length === 0) ok("and nothing once it has left the Code tree");
  else fail("and nothing once it has left the Code tree", JSON.stringify(added));
  sessions[TREE].location.directory = CODE_TREE;
  added = await modelCall(TREE);
  if (told(added).length === 1) ok("and afresh when it comes back");
  else fail("and afresh when it comes back", JSON.stringify(added));
} else {
  if (contextHooks.length === 0) ok("the context hook is not registered where session.hook is absent");
  else fail("the context hook is not registered where session.hook is absent", "hooks: " + contextHooks.length);
}
if (moved.length === 0) ok("nothing was moved:  a session only moves when it starts in OpenCode's own worktree root");
else fail("nothing was moved", JSON.stringify(moved));

// ---- 9. the seat's own log --------------------------------------------------------------
const logText = readFileSync(home + "/.local/state/fleet-lanes/lane-move.log", "utf8");
const strategyLines = logText.split("\n").filter((line) => line.includes('"worktree-strategy"'));
if (strategyLines.some((line) => line.includes('"registered":true'))) ok("the strategy's registration is logged");
else fail("the strategy's registration is logged", logText.slice(0, 300));
if (strategyLines.filter((line) => line.includes('"registered":true')).length === 1) {
  ok("and a once-registered strategy is logged once for the whole process");
} else {
  fail("and a once-registered strategy is logged once for the whole process", String(strategyLines.length));
}
if (!logText.includes("example.invalid") && !logText.includes("git@") && !logText.includes("github.com/someone")) {
  ok("the log never comes to hold a remote URL");
} else {
  fail("the log never comes to hold a remote URL", logText.slice(0, 300));
}
for (const kind of ["worktree-lane", "worktree-detached", "lane-removed", "lane-removed-branch-kept"]) {
  if (logText.includes('"' + kind + '"')) ok("the log has " + kind);
  else fail("the log has " + kind, "");
}
const noticeLines = logText.split("\n").filter((line) => line.includes('"notice-pushed"'));
if (hasHook) {
  if (noticeLines.length === 6) ok("each of the six notices is in the seat's log");
  else fail("each of the six notices is in the seat's log", String(noticeLines.length));
  if (logText.includes('"supported":true')) ok("a build with the context hook is logged once as supported");
  else fail("a build with the context hook is logged once as supported", logText.slice(0, 300));
} else {
  if (logText.includes('"supported":false') && logText.includes("no session.hook for the context event")) {
    ok("a build without the context hook is logged once as unsupported");
  } else {
    fail("a build without the context hook is logged once as unsupported", logText.slice(0, 300));
  }
}

// ---- 10. a context with neither the session API nor the strategy API --------------------
await definition.setup({
  location: { directory: lanes },
  tool: {
    hook: async (name, callback) => {
      registrations.push({ name, callback });
      return {};
    },
  },
});
const last = hooks()[hooks().length - 1];
if (last === undefined) fail("setup survives a context with no session and no worktree API", "no hook was registered");
else {
  await allows(last, "setup survives a context with no session and no worktree API", {
    tool: "write",
    input: { filePath: "/repo/a.ts", content: "x" },
  });
  await refuses(last, "such a copy denies worktree_create with the lane command", { tool: "opencode_worktree_create", input: { name: "x" } }, LANE_HINT);
}

const failures = checks.filter((line) => line.startsWith("FAIL"));
if (failures.length) {
  console.log("FAIL " + failures.length + " of " + checks.length);
  for (const line of checks) console.log(line);
  process.exit(1);
}
console.log("PASS " + checks.length + " checks");
for (const line of checks) console.log(line);
process.exit(0);
"""

GUARD_STUB = """#!/bin/sh
input=$(cat)
printf '%s\\n' "$input" >> {log}
exit 0
"""


def node_at_least(major: int) -> bool:
    try:
        out = subprocess.run(["node", "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return False
    parts = out.lstrip("v").split(".")
    return len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) >= major


def git(args: list[str], cwd: Path, env: dict[str, str]) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "init.defaultBranch=main", *args], capture_output=True, text=True, timeout=60, check=True, env=env)


def make_world(work: Path, home: Path) -> None:
    """A throwaway fleet:  an integration tree with lanes of two seats, a tool-managed worktree,
    a detached worktree in OpenCode's own root, and three third-party repos."""
    env = {**GIT_ENV, "HOME": str(home)}
    code = work / "code"
    lanes = work / "lanes"
    tree = code / "Clutch"
    tree.mkdir(parents=True)
    git(["init", "-q"], tree, env)
    (tree / "README.md").write_text("clutch\n", encoding="utf-8")
    git(["add", "README.md"], tree, env)
    git(["commit", "-q", "-m", "init"], tree, env)
    git(["remote", "add", "origin", FLEET_ORIGIN], tree, env)

    def linked(relative: str, *args: str) -> Path:
        target = lanes / relative
        git(["worktree", "add", "-q", *args, str(target)], tree, env)
        return target

    linked("Clutch/opencode-src", "-b", "opencode/src")
    linked("Clutch/claude-peer", "-b", "claude/peer")
    own = linked("Clutch/opencode-own", "-b", "opencode/own")
    (own / "own.txt").write_text("work that is not merged\n", encoding="utf-8")
    git(["add", "own.txt"], own, env)
    git(["commit", "-q", "-m", "own"], own, env)
    linked("Clutch/opencode-merged", "-b", "opencode/merged")
    linked("Clutch/opencode-dirty", "-b", "opencode/dirty")
    linked("Clutch/review-pr-12", "--detach")
    linked("_codex/some-slug/Clutch", "-b", "codex/slug")

    opencode_root = home / ".local" / "share" / "opencode" / "worktree" / "abc123"
    opencode_root.mkdir(parents=True)
    git(["worktree", "add", "-q", "--detach", str(opencode_root / "UI Improvement B")], tree, env)

    for name, repo in (("left-pad", "left-pad"), ("trading", "trading"), ("broken", "Broken"), ("namesake", "Clutch")):
        third = home / "src" / name
        third.mkdir(parents=True)
        git(["init", "-q"], third, env)
        (third / "README.md").write_text(name + "\n", encoding="utf-8")
        git(["add", "README.md"], third, env)
        git(["commit", "-q", "-m", "init"], third, env)
        git(["remote", "add", "origin", "https://github.com/someone/" + repo + ".git"], third, env)

    # The home spelling of the Code root, as a Mac has it and as the jay account has it on a
    # server host:  a link to the same tree.
    (home / "Code").symlink_to(code, target_is_directory=True)
    (work / "tmpdir").mkdir()
    (work / "stable" / "opencode-plugin").mkdir(parents=True)
    (work / "stable" / "opencode-plugin" / "index.ts").write_text(TEXT, encoding="utf-8")
    guard = work / "stable" / "fleet-guard-hook"
    guard.write_text(GUARD_STUB.format(log=shlex.quote(str(work / "guard-calls.log"))), encoding="utf-8")
    guard.chmod(0o755)


class OpenCodePluginBuiltinsDryRun(unittest.TestCase):
    def require_runtime(self) -> None:
        """The dry run needs the runtime the plugin itself runs on:  node and git.  A host
        without them cannot run the artifact, so the test skips."""
        if shutil.which("node") is None or not node_at_least(18):
            self.skipTest("node >= 18 is not on PATH")
        if shutil.which("git") is None:
            self.skipTest("git is not on PATH")

    def run_dry_run(self, mode: str, sdk: str, hook: str) -> tuple[list[str], subprocess.CompletedProcess]:
        """Drive the rendered plugin under Node and return its printed lines and the process."""
        with tempfile.TemporaryDirectory(prefix="plugin-builtins-dryrun-") as work:
            work = Path(os.path.realpath(work))
            home = work / "home"
            home.mkdir()
            make_world(work, home)
            driver = work / "driver.mjs"
            driver.write_text(DRIVER, encoding="utf-8")
            roots = {"FLEET_LANES_ROOT": str(work / "lanes")}
            if mode == "env":
                roots["FLEET_CODE_ROOT"] = str(work / "code")
            env = {
                **os.environ,
                "HOME": str(home),
                "TMPDIR": str(work / "tmpdir"),
                "OPENCODE_LANE_CMD": str(work / "fake-lane"),
                "OPENCODE_DRYRUN_WORK": str(work),
                "OPENCODE_LANE_MOVE_FALLBACK_MS": "60000",
                "NODE_PATH": os.environ.get("OPENCODE_DRYRUN_NODE_MODULES", ""),
                **roots,
            }
            proc = subprocess.run(
                ["node", str(driver), str(work), mode, sdk, hook],
                capture_output=True,
                text=True,
                timeout=180,
                env=env,
            )
        out = (proc.stdout or "").strip().splitlines()
        self.assertTrue(out, "the dry run printed nothing: " + proc.stderr[-1500:])
        if out[0].startswith("SKIP"):
            self.skipTest(out[0])
        return out, proc

    def check(self, mode: str, sdk: str, hook: str, expected: int) -> None:
        out, proc = self.run_dry_run(mode, sdk, hook)
        self.assertNotIn("FAIL", proc.stdout + proc.stderr, proc.stdout[-4000:] + proc.stderr[-1500:])
        self.assertEqual(out[0], "PASS %d checks" % expected, proc.stdout[-4000:] + proc.stderr[-1500:])
        # Every check is one of the dry run's own, each reported once.
        self.assertEqual(len(out) - 1, expected, proc.stdout[-4000:])
        self.assertTrue(all(line.startswith("ok ") for line in out[1:]), proc.stdout[-4000:])

    def test_a_build_with_every_api_places_worktrees_in_lanes_and_judges_the_builtins(self) -> None:
        self.require_runtime()
        self.check("env", "worktree", "hook", 104)

    def test_a_build_without_the_worktree_export_or_the_context_hook_keeps_its_guard(self) -> None:
        # Older builds:  no Worktree to throw (a plain Error is thrown instead) and no context
        # hook to tell a session where it is (the hook is not registered, and that is logged),
        # and every refusal still names the lane command.
        self.require_runtime()
        self.check("env", "plain", "no-hook", 90)

    def test_the_code_root_is_found_through_the_home_when_the_environment_does_not_name_it(self) -> None:
        self.require_runtime()
        self.check("home", "worktree", "hook", 104)


if __name__ == "__main__":
    unittest.main()
