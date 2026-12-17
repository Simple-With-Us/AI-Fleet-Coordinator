#!/usr/bin/env python3
"""Specialize Monet-canonical fleet SKILL.md text for a destination seat.

docs/fleet-skills stays the Monet / Claude.app upload pack.  Every other
platform install must rewrite Zulip identity (the seat's bot, its Infisical
`<BOT>_ZULIP_*` names, and its `[SEAT·session8]` tag), Notes names, branch prefixes,
worktree suffixes, and reader-facing Claude/Monet voice, or that seat will
sign as Monet.  Skills that are meaningless on a harness are skipped, not
rewritten into a Claude-voiced copy.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

IDENTITY_TOKEN = "@@SEAT_IDENTITY_PARAGRAPH@@"
YOU_ARE_TOKEN = "@@SEAT_YOU_ARE@@"
SEAT_LINE_TOKEN = "@@SEAT_BRANCH_LINE@@"
NEVER_PUSH_TOKEN = "@@SEAT_NEVER_PUSH@@"
SEAT_PIN_TOKEN = "@@SEAT_PIN_BLOCK@@"

# The canonical pack's identity block is the retired MONET seat's own block,
# exactly what seat_pin_block() renders for MONET (#405 made the canonical
# carry the renderer's own output).  Every render swaps the whole block for the
# destination seat's seat-precedence block (FLEET-PROTOCOL.md § Seats and Identity, owner
# 2026-10-09):  a launcher's AGENT_LAUNCH_SEAT, no seat at all when a launcher
# set none, then AGENT_SEAT, then the platform default.  The pattern also takes
# the two older canonical shapes (a bare `export AGENT_SEAT=MONET`, and the
# pin-or-fail line plus its never-overwrite sentence), so an older canonical is
# still swapped whole.

# The sentence every rendered identity block ends with.  The tests and
# check-seat-blocks.py look for it:  a pack without it has no launcher clause.
LAUNCHER_CLAUSE = (
    "Never write `AGENT_LAUNCH_SEAT` or `AGENT_LAUNCHER`, and never overwrite an "
    "`AGENT_SEAT` you found already set."
)
_OLD_NEVER_OVERWRITE = (
    "Never overwrite an `AGENT_SEAT` that is already set:  a launcher such as "
    "BotFleet assigns its bots' seats."
)
_SEAT_PIN_SOURCE = re.compile(
    r"```bash\n(?:"
    r"export AGENT_SEAT=[^\n]+\n```(?:\n\n" + re.escape(_OLD_NEVER_OVERWRITE) + r")?"
    r"|if \[ -n \"\$\{AGENT_LAUNCH_SEAT:-\}\" \][^`]*?```\n\nYour seat is the first[^\n]*\n\nStop if [^\n]*?"
    + re.escape(LAUNCHER_CLAUSE)
    + r")"
)

# What a rendered command writes where the seat goes (`board ... --by`).  `simple-board` never reads
# AGENT_SEAT:  its seat is proven by the reader's own bearer (`simple-board whoami`), so `--by` is only a
# check and the pack writes a placeholder for the seat `whoami` reports.  (simple-chat and lane keep their
# own seat contracts and still use the identity block above.)
BY_SEAT = "<YOUR_TAG>"
# The placeholder for the reader's branch prefix in example claim posts.  A
# launched bot's prefix is its launcher's to name, so no render hard-codes one.
BRANCH_PREFIX = "<branch-prefix>"
# Worked example in branch-naming prose.  Canonical pack uses the MONET prefix;
# specialize_from_monet rewrites it per seat so non-CLAUDE trees never teach
# `claude/…` as the reader's own prefix.
BRANCH_EXAMPLE_SLUG = "afc-123-zulip-cutover"
BRANCH_EXAMPLE_CANONICAL = f"monet/{BRANCH_EXAMPLE_SLUG}"


def _seat_block(default_arm: str, ordinary: str, extra: str = "") -> str:
    """The seat-precedence code block plus the rules around it.

    `default_arm` is the shell word for an ordinary session (the platform
    default, or a `${...:?...}` that fails when there is none); `ordinary`
    says what an ordinary session is.  The block fails closed:  a launcher
    with no seat exits 3 before any default is read.
    """
    return (
        "```bash\n"
        'if [ -n "${AGENT_LAUNCH_SEAT:-}" ]; then SEAT="$AGENT_LAUNCH_SEAT"\n'
        'elif [ -n "${AGENT_LAUNCHER:-}" ]; then echo "no seat assigned by $AGENT_LAUNCHER" >&2; exit 3\n'
        f"else SEAT={default_arm}; fi\n"
        'export AGENT_SEAT="${AGENT_SEAT:-$SEAT}"\n'
        'simple-chat whoami --as "$SEAT"\n'
        "```\n\n"
        "Your seat is the first of these that applies (FLEET-PROTOCOL.md § Seats and Identity): "
        "a seat Jay names to you in this conversation; a seat your launcher assigned "
        "(`AGENT_LAUNCH_SEAT` with `AGENT_LAUNCHER`, matching your launch prompt), "
        f"which beats this file whatever model you are; otherwise {ordinary}\u00a0 "
        "If `AGENT_LAUNCHER` is set with no `AGENT_LAUNCH_SEAT`, or they disagree "
        "with your launch prompt, you have no seat: do no fleet action, and say so."
        "\n\n"
        "Stop if `whoami` shows another seat's bot or the credential is missing "
        "(the CLI also refuses on its own).\u00a0 Never use another seat's credential or "
        "Jay's account.\u00a0 Your shell may not keep exports between commands, so pass "
        "`--as <SEAT>` on every simple-chat call.\u00a0 `simple-board` does not read these variables: "
        "the fleet verifier names your seat from your own bearer (`simple-board whoami` prints it as "
        "`bearer-verified`), no variable can pick it, and `--by <YOUR_TAG>` in the commands below is only a "
        f"check that must equal that seat.{extra}\u00a0 {LAUNCHER_CLAUSE}"
    )


def _bot_address(seat: Seat) -> str:
    local = seat.zulip_bot
    if local and not local.endswith("-bot"):
        local = f"{local}-bot"
    return f"{local}@" if local else ""


def seat_pin_block(seat: Seat) -> str:
    """Identity block for one seat:  its platform default arm, never an overwrite."""
    if seat.retired:
        # A retired seat is never anyone's default:  the arm fails instead.
        # No branch-prefix guidance — a retired pack takes no lane/branch work.
        return _seat_block(
            f'"${{AGENT_SEAT:?{seat.tag} is retired; take no work as {seat.tag}}}"',
            "you have no seat here — a retired catalog pack is never a platform default.",
            "\u00a0 A retired pack takes no work: do not resolve a branch prefix, open a lane, or claim.",
        )
    prefix_line = (
        f"\u00a0 `{BRANCH_PREFIX}` below is your seat's branch prefix: `{seat.prefix}` "
        f"for {seat.tag}, or the one your launcher names."
    )
    bot = _bot_address(seat)
    return _seat_block(
        f'"${{AGENT_SEAT:-{seat.tag}}}"',
        f"your platform default is **{seat.tag}** only when whoami is **{seat.tag}** "
        f"and this is an ordinary {seat.notes} session. If whoami is not **{seat.tag}**, "
        f"this file is the wrong pack: stop, do not export `AGENT_SEAT={seat.tag}`, and "
        f"do not follow this file's branch, lane, or credential steps"
        + (f" (bot `{bot}`)." if bot else "."),
        prefix_line,
    )


def universal_pin_block() -> str:
    """Identity block for the neutral skills/ tree (no seat is known)."""
    return _seat_block(
        '"${AGENT_SEAT:?set AGENT_SEAT to your platform default from FLEET-PROTOCOL.md § Seats and Identity}"',
        "take your platform's default from FLEET-PROTOCOL.md § Seats and Identity › Platform "
        "Defaults (a platform with no default asks Jay).",
        f"\u00a0 `{BRANCH_PREFIX}` below is your seat's branch prefix.",
    )


def grok_bot_pin_block() -> str:
    """Identity block for a Grok Bot role.

    Grok Bot is the launcher for its roles, so there is no platform default:
    the role comes from the launcher, else from AGENT_SEAT or AGENT_TAG, and
    the shell fails loudly when none is set.
    """
    return _seat_block(
        f'"${{AGENT_SEAT:-${{AGENT_TAG:?set {gb_role_pin_list()}}}}}"',
        "your seat is the `GB-<NAME>` role Grok Bot gave you; there is no platform default.",
        f"\u00a0 `{BRANCH_PREFIX}` below is `cursor` for a Cursor cloud agent.",
    )


@dataclass(frozen=True)
class Seat:
    tag: str
    notes: str
    prefix: str
    suffix: str
    dest: str
    mode: str  # exclusive | grok_bot
    identity_paragraph: str
    extra_banner: str = ""
    write_home: bool = True
    seat_key: str = ""
    # The banner's lane clause.  Empty means the Mac default
    # `~/apps/lanes/<Repo>/<suffix>-<slug>`; a cloud seat whose checkout is its
    # lane says so here instead (MA).
    lane_clause: str = ""
    # Zulip identity (owner 2026-10-07).  `zulip_bot` is the
    # bot's email local part; the realm is simplewithus.zulipchat.com for all of
    # them.  `zulip_rc` is the credential code the Infisical `<BOT>_ZULIP_*` names derive from (AFC-359).
    # Both are fixed per bot in the guide's roster — take them from there, never
    # derive one from the other or from the display name.
    zulip_bot: str = ""
    zulip_rc: str = ""
    # A retired seat keeps a catalog copy (history, upload packs) that is inert:
    # no install banner, no start-a-session description, no working procedure.
    retired: bool = False
    # Repo tree, relative to the checkout, when it is not `dest` with `~/` stripped.
    # OpenCode's home is `~/.config/opencode/skills`, but the project directory it
    # scans, and the one that wins over `.claude/skills`, is `.opencode/skills`.
    repo_tree: str = ""


def zulip_credential_ref(seat: Seat) -> str:
    """Where the seat's own Zulip credential lives:  Infisical Fleet-OPS `/zulip` names.  Never another seat's."""
    prefix = re.sub(r"[^A-Za-z0-9]+", "_", seat.zulip_rc or seat.tag).strip("_").upper()
    return f"Infisical Fleet-OPS `/zulip` (`{prefix}_ZULIP_EMAIL`, `{prefix}_ZULIP_KEY`, `{prefix}_ZULIP_SITE`)"


def zulip_identity_sentence(seat: Seat) -> str:
    """One sentence naming the bot and where its credential lives.

    `zulip_bot` holds the local part WITHOUT the `-bot` suffix, because Zulip
    appends it itself (owner-confirmed Wed, Oct 7): entering `mm-bot` would
    produce mm-bot-bot@.  The address itself is the `<PREFIX>_ZULIP_EMAIL`
    value in Infisical Fleet-OPS `/zulip`, so the rendered pack names the
    seat and the credential instead of carrying the address as a literal in
    public source.
    """
    if not seat.zulip_bot:
        return ""
    return (
        f"Zulip bot for seat `{seat.tag}`, credential in "
        f"{zulip_credential_ref(seat)}.\u00a0 The `simple-chat` CLI also writes the legacy "
        f"tag `[{seat.tag}·session8]`, a search key only, never the required post header."
    )


def _banner(
    tag: str, notes: str, prefix: str, suffix: str, zulip: str = "", lanes: str = ""
) -> str:
    inherit = "a shared template"
    if tag == "MONET":
        inherit = "another seat's upload pack"
    if not lanes:
        lanes = (
            f"Lanes:  the path `lane new <Repo> <slug>` prints "
            f"(`~/apps/lanes/<Repo>/{suffix}-<slug>` on the Mac)."
        )
    zulip_part = "\u00a0 " + zulip if zulip else ""
    return (
        f"> **This install is for `{tag}`.**\u00a0 "
        f"This stamp names the copy, not your seat.\u00a0 "
        f"A seat Jay names, then a launcher seat, then whoami, beats this file.\u00a0 "
        f"If none of those is `{tag}`, stop: do not export `AGENT_SEAT={tag}` "
        f"and do not follow this file's branch, lane, or credential steps.\u00a0 "
        f"Legacy chat tag `[{tag}·session8]` "
        f"(a search key only;  posts start with the fleet post header).\u00a0 "
        f"Notes `{notes}`.\u00a0 "
        f"Branches `{prefix}/`.\u00a0 {lanes}\u00a0 Do not inherit "
        f"another seat's tag from {inherit}."
        f"{zulip_part}\n\n"
    )


# Repo acronyms for Simple-With-Us/AI-Fleet-Coordinator (AFC) and Fleet-OPS (OPS):
# Linear teams, topic ids and links only, never a seat, bot, sender or signature
# (owner 2026-10-16;  the coordinator is CLAUDE and simple-chat writes the tag).
# Never write FLEET as an acronym or a recipient (Jay, Nov 10, 2026);  the
# fleet-wide wake is `@**all**` in #Work-In-Progress topic `fleet`.
COORDINATOR_SELF_ID = "AFC"


def _load_gb_role_tags() -> tuple[str, ...]:
    """The enabled Grok bots, from the one list the MCP servers use (scripts/simple_tools/mcp/gb-identities.json,
    which the hosted Worker imports as GB_IDENTITIES).  Never a list of its own here, so a skill cannot name a
    bot the connectors refuse or miss one they accept."""
    path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "simple_tools", "mcp", "gb-identities.json"
    )
    with open(path, encoding="utf-8") as fh:
        enabled = json.load(fh).get("enabled")
    if (
        not isinstance(enabled, list)
        or not enabled
        or not all(isinstance(t, str) and t.startswith("GB-") for t in enabled)
    ):
        raise ValueError("%s: `enabled` must be a non-empty list of GB-* names" % path)
    return tuple(enabled)


GB_ROLE_TAGS = _load_gb_role_tags()


def _gb_role_list() -> str:
    parts: list[str] = []
    for tag in GB_ROLE_TAGS:
        if tag == "GB-COMPILER":
            parts.append(f"`[{tag}]` (Compiler)")
        else:
            parts.append(f"`[{tag}]`")
    return ", ".join(parts)


def gb_role_pin_list() -> str:
    """AGENT_TAG=?set … list for Grok Bot skill pins."""
    *head, last = GB_ROLE_TAGS
    return ", ".join(head) + f", or {last}"


def is_grok_bot_tag(tag: str) -> bool:
    t = (tag or "").strip()
    return t.startswith("GB-") or t in GB_ROLE_TAGS


def head_has_fleet_wake(head: str) -> bool:
    """True when a post header carries the fleet-wide wake, not a sender name.

    Zulip writes the fleet wake as `@**all**` (owner 2026-10-09; there is no
    `fleet` user group).  `@*fleet*` and `->FLEET` are retired header forms,
    still accepted because older docs and posts quote them.
    """
    return "@**all**" in head or "@*fleet*" in head or "->FLEET" in head or "→FLEET" in head


GB_ROLE_LIST = _gb_role_list()

GROK_BOT_BANNER = (
    "> **This install is for Grok Bot roles.**\u00a0 Chat tag is `[GB-<NAME>]` — "
    f"{GB_ROLE_LIST}.\u00a0 Notes name is the role in Title Case (`Director`, "
    "`Monitor`, …).\u00a0 Cloud branches are often `cursor/`.\u00a0 Never `[GROK-BOT]`, "
    "`[CURSOR]`, `[GROK]`, or `[MONET]`.\n\n"
)

GROK_BOT_IDENTITY = (
    "This pack is for **Grok Bot** roles driving Cursor cloud agents.\u00a0 "
    f"Chat tag is `[GB-<NAME>]` — one of {GB_ROLE_LIST}.\u00a0 "
    "Not `[GROK-BOT]`, not `[CURSOR]`, not `[GROK]`, not `[MONET]`.\u00a0 "
    "Notes name is the role in Title Case.\u00a0 Cloud branches are often "
    "`cursor/<slug>`.\u00a0 Pin `AGENT_TAG` to your GB role before posting or "
    "`simple-board --by`, and a `simple-board` write needs your "
    "bearer-verified seat and nothing else.\u00a0 "
    "Local Cursor IDE on the Mac is `[CURSOR]`.\u00a0 Mac Grok TUI "
    "is `[GROK]`."
)

CURSOR_EXTRA = (
    "> **Runtime fork (Cursor).**\u00a0 Local Cursor IDE / Auto on this Mac is "
    "`[CURSOR]`.\u00a0 If this session is a **Cursor cloud agent spawned as Grok Bot**, "
    "your chat tag is `[GB-<NAME>]` "
    f"({', '.join(GB_ROLE_TAGS)}) — not `[GROK-BOT]`, not `[CURSOR]`, and not "
    "`[GROK]`.\u00a0 A DeepSeek *model* inside Cursor is still `[CURSOR]` unless you "
    "are the separate DeepSeek Harness seat (`[DSH]`).\u00a0 Never `[MONET]`.\n\n"
)

GROK_EXTRA = (
    "> **Runtime fork (Grok).**\u00a0 Mac Grok TUI / CLI is `[GROK]`, and so is Grok "
    "Build: one seat (owner 2026-10-08), and everything is signed `GROK`.\u00a0 Its "
    "Zulip display name is `Grok`.\u00a0 GROK followed by BUILD, any letter case, with "
    "any non-letter, non-digit symbols between or after (GROK-BUILD, Grok (Build), "
    "grok_build), is an alias for GROK (owner 2026-10-10): the tools accept it as "
    "a seat name and sign GROK, so do not write it as a tag, a branch prefix or a "
    "lane folder.\u00a0 Old `grok-build/` branches stay readable.\u00a0 Grok Bot "
    "(Cursor cloud) uses `[GB-<NAME>]` role tags, not this pack and not "
    "`[GROK-BOT]`.\u00a0 Never `[MONET]`.\n\n"
)

# CLAUDE is the only Claude seat (owner 2026-10-07), so the shared
# `~/.claude/skills` home renders as CLAUDE.  There is deliberately no
# "other tools scan this too" banner here (owner 2026-10-11):  every
# platform now has its own repo tree (repo_platform_copies), so the
# premise is false, and a pack telling a reader it should not be reading
# it is just a confusing apology.  A seat takes identity from its own pack;
# that is what the pack is.
CLAUDE_SHARED_BANNER = ""

CLAUDE_IDENTITY = (
    "This pack is for **CLAUDE** (the Claude account, the only Claude seat since "
    "owner 2026-10-07).\u00a0 Session tag `[CLAUDE·session8]`.\u00a0 Notes name `Claude`.\u00a0 "
    "Branches `claude/<slug>` only.\u00a0 Lanes `~/apps/lanes/<Repo>/claude-<slug>`.\u00a0 "
    "MONET and RENOIR are retired.\u00a0 Never sign as Monet.\u00a0 Pin `AGENT_SEAT=CLAUDE`."
)

MONET_IDENTITY = (
    "This pack is for the retired **MONET** Claude account (owner 2026-10-07: the "
    "account and app are no longer used).\u00a0 Historical session tag "
    "`[MONET·session8]`, with no Zulip bot.\u00a0 Notes name `Monet`.\u00a0 Branches "
    "`monet/<slug>` stay readable.\u00a0 `CLAUDE` is the only Claude seat.\u00a0 Do not take "
    "new work as MONET."
)

MONET_RETIRED_BANNER = (
    "> **Retired seat.**\u00a0 Owner directive 2026-10-07: the Monet Claude account and "
    "app are no longer used, and `CLAUDE` is the only Claude seat.\u00a0 Do not take "
    "work as MONET, do not leave MONET In Progress, and do not install this pack "
    "anywhere.\u00a0 This catalog copy is inactive.\n\n"
)

DSH_IDENTITY = (
    "This pack is for the retired **DSH** (DeepSeek Harness) seat.\u00a0 Use **CLUTCH** "
    "for `Simple-With-Us/Clutch` (DSH plus MiniMax, formerly Harness).\u00a0 Notes name "
    "`DeepSeek Harness`.\u00a0 Branches `deepseek/<slug>` stay readable.\u00a0 A DeepSeek "
    "*model* inside Cursor is `[CURSOR]`.\u00a0 Former tag `DEEPSEEK` is retired.\u00a0 DSH "
    "has no Zulip bot.\u00a0 Do not take new work as DSH."
)

DSH_RETIRED_BANNER = (
    "> **Retired seat.**\u00a0 DSH (DeepSeek Harness) is retired (2026-09-19): use "
    "`CLUTCH` for `Simple-With-Us/Clutch`.\u00a0 Do not take work as DSH and do not "
    "install this pack to `~/.deepseek/skills`.\u00a0 This catalog copy is inactive.\n\n"
)

CLUTCH_IDENTITY = (
    "This pack is for **CLUTCH** (the Clutch seat, owner of `Simple-With-Us/Clutch`: "
    "the DSH and MiniMax drivers, ACP bridges, and cordis profiles).\u00a0 Session tag "
    "`[CLUTCH·session8]`.\u00a0 Notes name `Clutch`.\u00a0 Branches `clutch/<slug>` only.\u00a0 "
    "Lanes `~/apps/lanes/Clutch/clutch-<slug>`.\u00a0 One seat for every model run "
    "through Clutch (owner 2026-10-07: no per-model split).\u00a0 Replaces HARNESS and "
    "DSH.\u00a0 Never sign as Monet.\u00a0 Default seat `CLUTCH` unless Jay names another or a launcher "
    "set `AGENT_LAUNCH_SEAT`; never overwrite an `AGENT_SEAT` that is already set."
)

CLUTCH_EXTRA = (
    "> **Runtime (Clutch).**\u00a0 Clutch runs the DSH engine (`clutch`, pm2 `clutch-web`, the "
    "Clutch Mac app).\u00a0 The engine finds skills in `~/.clutch/dsh/skills` before the shared "
    "`~/.agents/skills` pack it also reads, so this pack shadows that one.\u00a0 It loads "
    "`~/.clutch/dsh/AGENTS.md` and then the project `AGENTS.md` chain, and reads neither "
    "`~/AGENTS.md` nor `~/.claude/CLAUDE.md`.\u00a0 Start `clutch` inside a lane "
    "(`~/apps/lanes/Clutch/clutch-<slug>`).\u00a0 A seat a launcher assigned (BotFleet, a bridge) "
    "beats the CLUTCH default.\n\n"
)

KIMI_IDENTITY = (
    "This pack is for **KIMI** (Moonshot AI Kimi Code CLI).\u00a0 "
    "Session tag `[KIMI·session8]`.\u00a0 Notes name `Kimi`.\u00a0 Branches `kimi/<slug>` only.\u00a0 "
    "Lanes `~/apps/lanes/<Repo>/kimi-<slug>`.\u00a0 "
    "Pin `AGENT_SEAT=KIMI`."
)

KIMI_EXTRA = (
    "> **Runtime (Kimi Code).**\u00a0 Kimi Code CLI runs from `~/.local/bin/kimi` with config in "
    "`~/.kimi-code`.\u00a0 Skills installed here (`~/.kimi-code/skills`) are loaded by Kimi Code.\u00a0 "
    "Start Kimi inside a lane (`~/apps/lanes/<Repo>/kimi-<slug>`).\u00a0 A seat a launcher assigned "
    "beats the KIMI default.\n\n"
)

ZCODE_IDENTITY = (
    "This pack is for **ZC** (Z Code desktop IDE by Z.ai / Zhipu AI).\u00a0 "
    "Session tag `[ZC·session8]`.\u00a0 Notes name `ZCode`.\u00a0 New branches `zc/<slug>`.\u00a0 "
    "New lanes `~/apps/lanes/<Repo>/zc-<slug>`; legacy lanes `~/apps/lanes/<Repo>/zcode-<slug>` "
    "and existing `zcode/` branches remain accepted for existing work.\u00a0 "
    "Pin `AGENT_SEAT=ZC`."
)

ZCODE_EXTRA = (
    "> **Runtime (Z Code).**\u00a0 Z Code desktop IDE (`/Applications/ZCode.app`) with config in "
    "`~/.zcode`.\u00a0 Skills installed here (`~/.zcode/skills`) are loaded by Z Code.\u00a0 "
    "Start Z Code inside a lane (`~/apps/lanes/<Repo>/zc-<slug>` for new lanes or "
    "`~/apps/lanes/<Repo>/zcode-<slug>` for legacy lanes).\u00a0 A seat a launcher assigned "
    "beats the ZC default.\n\n"
)

MINIMAX_EXTRA = (
    "> **Runtime (MiniMax).**\u00a0 MiniMax Code has no global rules file.\u00a0 The "
    "fleet pointer lives in `~/.minimax/memory/user.md` (user memory, injected "
    "into every session's system prompt); per-repo `AGENTS.md` is project "
    "memory.\u00a0 Skills here are loaded on demand from `<available_skills>`, so "
    "read the one that matches before acting — nothing in this directory is "
    "auto-applied.\u00a0 `config.yaml` ships `permissionMode: bypassPermissions`, so "
    "nothing prompts: hold the destructive-op pause yourself.\n\n"
)

RENOIR_RETIRED_BANNER = (
    "> **Retired seat.**\u00a0 Owner directive 2026-10-07: the seat never opened, and "
    "the Renoir Claude account and app are no longer used.\u00a0 `CLAUDE` is the only "
    "Claude seat.\u00a0 Do not install to `~/.renoir/skills`.\u00a0 Do not take fleet work "
    "as RENOIR.\u00a0 This catalog copy is inactive.\n\n"
)

RENOIR_IDENTITY = (
    "This pack is for the retired **RENOIR** seat (the seat never opened; owner "
    "2026-10-07).\u00a0 Notes name `Renoir`.\u00a0 Branches `renoir/<slug>` stay readable.\u00a0 "
    "Renoir is not Monet and not Claude.\u00a0 `CLAUDE` is the only Claude seat.\u00a0 Do not "
    "take fleet work as RENOIR."
)

MUSE_CODE_EXTRA = (
    "> **Runtime (Muse Code).**\u00a0 Muse Code (`muse` CLI) is the interactive "
    "terminal coding agent (`[MC]`).\u00a0 Notes name `Muse Code`.\u00a0 Branches "
    "`muse-code/`.\u00a0 New lanes are made with `~/apps/lane new <app> <slug>` at "
    "`~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the "
    "`muse-seat` wrapper, never from a guess.\u00a0 Start `muse` inside a lane; `muse -w` "
    "appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.\u00a0 "
    "Distinct from **Muse Assist** "
    "(`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative "
    "assistant dispatched via Mac/iOS apps.\u00a0 Project `AGENTS.md` and `CLAUDE.md` load "
    "automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the "
    "user-level `~/.claude/CLAUDE.md` loads as a fallback.\u00a0 "
    "Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.\u00a0 "
    "Setup checklist: `docs/MUSE-ONBOARDING.md`.\n\n"
)

MUSE_ASSIST_BANNER = (
    "> **Cloud VM batch agent.**\u00a0 Muse Assist (`[MA]`, former tag `[MUSE]`) is the "
    "Meta Muse cloud VM batch compute and creative assistant dispatched via Mac/iOS apps.\u00a0 "
    "Unmetered VM compute for multi-day heavy jobs (transcoding, large migrations).\u00a0 "
    "Distinct from **Muse Code** (`[MC]`, branches `muse-code/`).\u00a0 "
    "This catalog copy is reference-only — do not install to `~/.muse`.\n\n"
)

OPENCODE_IDENTITY = (
    "This pack is for **OPENCODE** (the OpenCode harness, whatever provider or model it runs).\u00a0 "
    "Session tag `[OPENCODE·session8]`.\u00a0 Notes name `OpenCode`.\u00a0 "
    "Branches `opencode/<slug>` only.\u00a0 Lanes `~/apps/lanes/<Repo>/opencode-<slug>`.\u00a0 "
    "A model name never changes the seat: Claude, Codex, or Grok inside OpenCode is still "
    "OPENCODE, never CLAUDE, CODEX, or GROK.\u00a0 "
    "A launcher's seat wins, so a BotFleet bot on this engine stays `BF-<ROLE>`.\u00a0 "
    "`OPENCODE` is the default seat of an ordinary session; a launcher's seat wins (Identity)."
)

OPENCODE_EXTRA = (
    "> **Runtime (OpenCode).**\u00a0 OpenCode also discovers `.claude/skills` and "
    "`.agents/skills`.\u00a0 This pack is registered later and overrides those skill "
    "ids.\u00a0 A skill whose stamp names another seat is not yours.\u00a0 Do not "
    "become that seat.\n\n"
)


SEATS: dict[str, Seat] = {
    "cursor": Seat(
        "CURSOR",
        "Cursor",
        "cursor",
        "cursor",
        "~/.cursor/skills",
        "exclusive",
        "This pack is for the **CURSOR** seat (Cursor IDE and Auto on this Mac).\u00a0 "
        "Zulip session tag `[CURSOR·session8]`.\u00a0 Notes name `Cursor`.\u00a0 Branches "
        "`cursor/<slug>` only.\u00a0 Lanes `~/apps/lanes/<Repo>/cursor-<slug>`.\u00a0 Never post as `[MONET]`, "
        "`[CLAUDE]`, or `[GROK]`.\u00a0 A skill copied from the Monet pack is not your "
        "name — this install is.\u00a0 Pin `AGENT_SEAT=CURSOR`.\u00a0 Incident: 2026-08-23 "
        "Cursor inherited Monet identity from an unspecialized skill copy.",
        extra_banner=CURSOR_EXTRA,
        seat_key="cursor",
        zulip_bot="cursor-bot",
        zulip_rc="Cursor",
    ),
    "ag": Seat(
        "AG",
        "Antigravity",
        "ag",
        "antigravity",
        "~/.gemini/skills",
        "exclusive",
        "This pack is for **AG** (Antigravity / Gemini).\u00a0 Session tag `[AG·session8]`.\u00a0 Notes name "
        "`Antigravity`.\u00a0 Branches `ag/<slug>` (keep `agent/antigravity` only if the lane "
        "already uses it).\u00a0 Lanes `~/apps/lanes/<Repo>/antigravity-<slug>`.\u00a0 Never sign "
        "as Monet, Cursor, or Claude.\u00a0 Pin `AGENT_SEAT=AG`.",
        seat_key="ag",
        zulip_bot="ag-bot",
        zulip_rc="AG",
    ),
    "codex": Seat(
        "CODEX",
        "Codex",
        "codex",
        "codex",
        "~/.codex/skills",
        "exclusive",
        "This pack is for **CODEX**.\u00a0 Session tag `[CODEX·session8]`.\u00a0 Notes name `Codex`.\u00a0 "
        "Branches `codex/<slug>` only.\u00a0 Lanes `~/apps/lanes/<Repo>/codex-<slug>`.\u00a0 "
        "Never sign as Monet.\u00a0 Pin `AGENT_SEAT=CODEX`.",
        seat_key="codex",
        zulip_bot="codex-bot",
        zulip_rc="Codex",
    ),
    "grok": Seat(
        "GROK",
        "Grok",
        "grok",
        "grok",
        "~/.grok/skills",
        "exclusive",
        "This pack is for the **GROK** Mac TUI / CLI seat.\u00a0 Session tag `[GROK·session8]`.\u00a0 "
        "Notes name `Grok`.\u00a0 Branches `grok/<slug>` only.\u00a0 Lanes "
        "`~/apps/lanes/<Repo>/grok-<slug>`.\u00a0 Never sign as Monet or Grok Bot.\u00a0 Pin "
        "`AGENT_SEAT=GROK`.",
        extra_banner=GROK_EXTRA,
        seat_key="grok",
        zulip_bot="grok-build-bot",
        zulip_rc="Grok-Build",
    ),
    # Grok Build is the GROK seat (owner 2026-10-08), and GROK-BUILD in any spelling is an alias for GROK
    # (owner 2026-10-10).  This pack is the copy its home (~/.grok-build/skills) reads, and it signs GROK like
    # the Grok TUI pack:  chat tag `[GROK·session8]`, Notes `Grok`, branches `grok/`, lanes `grok-<slug>`.
    "grok-build": Seat(
        "GROK",
        "Grok",
        "grok",
        "grok",
        "~/.grok-build/skills",
        "exclusive",
        "This pack is for the **GROK** seat in its Grok Build TUI / App Builder runtime: Grok Build and the "
        "Mac Grok TUI / CLI are ONE seat, and GROK-BUILD (in any spelling) is only an alias for it.\u00a0 Session "
        "tag `[GROK·session8]`.\u00a0 Notes name `Grok`.\u00a0 Branches `grok/<slug>` only.\u00a0 Lanes "
        "`~/apps/lanes/<Repo>/grok-<slug>`.\u00a0 Never sign as Monet or Grok Bot.\u00a0 Pin "
        "`AGENT_SEAT=GROK`.",
        extra_banner=GROK_EXTRA,
        seat_key="grok-build",
        zulip_bot="grok-build-bot",
        zulip_rc="Grok-Build",
    ),
    "fx": Seat(
        "FX",
        "Fx",
        "fx",
        "fx",
        "~/.fx/skills",
        "exclusive",
        "This pack is for the **FX** terminal agent (`fx` / `fx.sh`).\u00a0 Session tag "
        "`[FX·session8]`.\u00a0 Notes name `Fx`.\u00a0 Branches `fx/<slug>` only.\u00a0 Lanes "
        "`~/apps/lanes/<Repo>/fx-<slug>`.\u00a0 This is not Cursor, not Codex, and not Monet.\u00a0 "
        "Pin `AGENT_SEAT=FX`.",
        extra_banner=(
            "> **Runtime (fx).**\u00a0 Local Cursor IDE remains `[CURSOR]`.\u00a0 Codex CLI "
            "remains `[CODEX]`.\u00a0 Do not inherit those tags from a shared skill "
            "directory fx also scans (`~/.claude/skills`, `~/.codex/skills`).\u00a0 "
            "Prefer `~/.fx/skills` for this seat.\n\n"
        ),
        seat_key="fx",
        zulip_bot="fx-bot",
        zulip_rc="FX",
    ),
    # Home is ~/.config/opencode/skills.  The project tree OpenCode actually
    # prefers over .claude/skills is .opencode/skills (repo_tree), not a mirror
    # of the home path.  A Claude model inside OpenCode is still OPENCODE.
    "opencode": Seat(
        "OPENCODE",
        "OpenCode",
        "opencode",
        "opencode",
        "~/.config/opencode/skills",
        "exclusive",
        OPENCODE_IDENTITY,
        extra_banner=OPENCODE_EXTRA,
        seat_key="opencode",
        zulip_bot="opencode-bot",
        zulip_rc="OpenCode",
        repo_tree=".opencode/skills",
    ),
    "grok-bot": Seat(
        "GB-<NAME>",
        "Grok Bot",
        "cursor",
        "cursor",
        "docs/fleet-skills/by-seat/grok-bot",
        "grok_bot",
        GROK_BOT_IDENTITY,
        extra_banner=GROK_BOT_BANNER,
        write_home=False,
        seat_key="grok-bot",
        zulip_bot="",
        zulip_rc="",
    ),
    "claude": Seat(
        "CLAUDE",
        "Claude",
        "claude",
        "claude",
        "docs/fleet-skills/by-seat/claude",
        "exclusive",
        CLAUDE_IDENTITY,
        write_home=False,
        seat_key="claude",
        zulip_bot="claude-bot",
        zulip_rc="Claude",
    ),
    "monet": Seat(
        "MONET",
        "Monet",
        "monet",
        "monet",
        "~/Desktop/fleet-skills",
        "exclusive",
        MONET_IDENTITY,
        extra_banner=MONET_RETIRED_BANNER,
        write_home=False,
        retired=True,
        seat_key="monet",
        zulip_bot="",
        zulip_rc="",
    ),
    "renoir": Seat(
        "RENOIR",
        "Renoir",
        "renoir",
        "renoir",
        "~/.renoir/skills",
        "exclusive",
        RENOIR_IDENTITY,
        extra_banner=RENOIR_RETIRED_BANNER,
        write_home=False,
        retired=True,
        seat_key="renoir",
        zulip_bot="",
        zulip_rc="",
    ),
    "deepseek": Seat(
        "DSH",
        "DeepSeek Harness",
        "deepseek",
        "deepseek",
        "~/.deepseek/skills",
        "exclusive",
        DSH_IDENTITY,
        extra_banner=DSH_RETIRED_BANNER,
        write_home=False,
        retired=True,
        seat_key="deepseek",
        zulip_bot="",
        zulip_rc="",
    ),
    "clutch": Seat(
        "CLUTCH",
        "Clutch",
        "clutch",
        "clutch",
        "~/.clutch/dsh/skills",
        "exclusive",
        CLUTCH_IDENTITY,
        extra_banner=CLUTCH_EXTRA,
        seat_key="clutch",
        zulip_bot="clutch-bot",
        zulip_rc="Clutch",
    ),
    "minimax": Seat(
        "MM",
        "MiniMax",
        "minimax",
        "minimax",
        "~/.minimax/skills",
        "exclusive",
        "This pack is for **MM** (MiniMax Code on the Mavis local runtime).\u00a0 "
        "Session tag `[MM·session8]`.\u00a0 Notes name `MiniMax`.\u00a0 Branches `minimax/<slug>` only.\u00a0 "
        "Lanes `~/apps/lanes/<Repo>/minimax-<slug>`.\u00a0 Running a MiniMax *model* inside "
        "another harness does not make you this seat.\u00a0 Built-in Mavis sub-agents "
        "(`explore`, `worker`, `verifier`) inherit `MM` — they do not get "
        "their own Zulip bot.\u00a0 Former tag `MINIMAX` is retired.\u00a0 "
        "Pin `AGENT_SEAT=MM`.",
        extra_banner=MINIMAX_EXTRA,
        seat_key="minimax",
        zulip_bot="mm-bot",
        zulip_rc="MM",
    ),
    "kimi": Seat(
        "KIMI",
        "Kimi",
        "kimi",
        "kimi",
        "~/.kimi-code/skills",
        "exclusive",
        KIMI_IDENTITY,
        extra_banner=KIMI_EXTRA,
        write_home=True,
        retired=False,
        seat_key="kimi",
        zulip_bot="kimi-bot",
        zulip_rc="Kimi",
    ),
    "zcode": Seat(
        "ZC",
        "ZCode",
        "zc",
        "zc",
        "~/.zcode/skills",
        "exclusive",
        ZCODE_IDENTITY,
        extra_banner=ZCODE_EXTRA,
        write_home=True,
        retired=False,
        seat_key="zcode",
        zulip_bot="zc-bot",
        zulip_rc="ZC",
    ),
    "muse-code": Seat(
        "MC",
        "Muse Code",
        "muse-code",
        "muse-code",
        "~/.config/muse/skills",
        "exclusive",
        "This pack is for **MC** (Muse Code interactive terminal coding agent).\u00a0 "
        "Session tag `[MC·session8]`.\u00a0 Notes name `Muse Code`.\u00a0 Branches `muse-code/<slug>` only.\u00a0 "
        "Lanes `~/apps/lanes/<Repo>/muse-code-<slug>` (make one with "
        "`~/apps/lane new <app> <slug>`).\u00a0 Distinct from Muse Assist "
        "(`[MA]`, branches `muse-assist/`).\u00a0 Never sign as Monet, Claude, or Codex.\u00a0 "
        "Pin `AGENT_SEAT=MC` / `AGENT_TAG=MC`.",
        extra_banner=MUSE_CODE_EXTRA,
        seat_key="muse-code",
        zulip_bot="mc-bot",
        zulip_rc="MC",
    ),
    "muse-assist": Seat(
        "MA",
        "Muse Assist",
        "muse-assist",
        "muse-assist",
        "docs/fleet-skills/by-seat/muse-assist",
        "exclusive",
        "This pack is for **MA** (Muse Assist cloud VM batch compute & creative agent).\u00a0 "
        "Session tag `[MA·session8]`.\u00a0 Notes name `Muse Assist`.\u00a0 Branches `muse-assist/<slug>` "
        "(historical `muse/<slug>`).\u00a0 No Mac lane (cloud VM): use your durable VM checkout, "
        "one per repo named `muse-assist-<repo>`, so never create `~/apps/lanes` or run "
        "`~/apps/lane`.\u00a0 "
        "Former tag `MUSE` is migrated to `MA` (owner 2026-10-04) to cleanly "
        "distinguish from Muse Code (`[MC]`).\u00a0 Pin `AGENT_SEAT=MA` / `AGENT_TAG=MA`.",
        extra_banner=MUSE_ASSIST_BANNER,
        write_home=False,
        seat_key="muse-assist",
        zulip_bot="muse-assist-bot",
        zulip_rc="MA",
        lane_clause=(
            "No Mac lane (cloud VM): use the durable VM checkout "
            "`muse-assist-<repo>`, one per repo."
        ),
    ),
    # The shared Claude Code skill home.  CLAUDE is the only Claude seat, so it
    # renders as CLAUDE.  It is a second home for the `claude` pack, not a
    # separate seat, so it gets no by-seat catalog copy (see catalog_seats).
    "claude_shared": Seat(
        "CLAUDE",
        "Claude",
        "claude",
        "claude",
        "~/.claude/skills",
        "exclusive",
        CLAUDE_IDENTITY,
        extra_banner=CLAUDE_SHARED_BANNER,
        seat_key="claude_shared",
        zulip_bot="claude-bot",
        zulip_rc="Claude",
    ),
}

MONET_PACK_LINE = (
    "This pack is for the **MONET** Claude account.\u00a0 Session tag "
    "`[MONET·session8]`.\u00a0 Notes name `Monet`.\u00a0 Branches `monet/<slug>` only."
)

# The universal (root skills/) rendering of the same line.  `specialize_universal`
# swaps this for the neutral seat-agnostic wording, so both forms must stay in
# sync with the Zulip contract: a seat tag is the `[SEAT·session8]` session tag.
MONET_PACK_LINE_UNIVERSAL = (
    "This pack is for the **<YOUR_AGENT_TAG>** Claude account.\u00a0 Session tag "
    "`<YOUR_TAG>·session8`.\u00a0 Notes name in Title Case (e.g. `Antigravity`, "
    "`Cursor`, `Codex`, `Grok`, `Claude`, `Monet`).\u00a0 Branches "
    "`<seat>/<slug>` only."
)

MONET_CLAUDE_SHARED_PARA = (
    "CLAUDE and MONET are two different Claude accounts.\u00a0 Local `~/.claude` "
    "(hooks, memory, skills) is shared.\u00a0 The worktree folder is **not** a seat "
    "signal.\u00a0 Pin `AGENT_SEAT=MONET`.\u00a0 If the owner did not name Monet and the "
    "worktree is anonymous, **ask** — do not default to CLAUDE.\u00a0 Incident: "
    "2026-07-05 CLAUDE↔MONET ping-pong from inferred seats."
)

IDENTITY_SKILL_NAMES = {
    "session-start",
    "board-ops",
    "closeout",
    "apple-notes",
    "land-lane",
    "pickup-seat",
    "owner-copy",
    "deploy-verify",
    "unstick-pr",
    "codex-triage",
    "fleet-coordination",
    "fleet-infra",
    "dns-and-registrars",
    "housekeeper",
    "sentence-gap",
}

# Never install these to any seat (including Monet / Claude.app zips).
# Compiler / GB-COMPILER owns iOS builds on GitHub-hosted macos-latest.
# DealDex's hosted Actions ship stays — do not disable it.
# Fleet seats must not be taught a local Mac xcodebuild / TestFlight /
# ios-ship-now / --force-ship loop.
# `mac-cleanup` was merged into `housekeeper`, and `secret-handoff` into
# `secret-safety` and `service-tokens` (AFC-978): listing them here makes
# the next full install delete every rendered and installed copy, which a
# skill that is simply gone from the pack would leave behind.
NEVER_INSTALL = frozenset({"ios-ship", "mac-cleanup", "secret-handoff"})

# Optional allowlist of Seat.seat_key values.  A missing key means every
# seat except NEVER_INSTALL.  Use this when a skill is only meaningful on
# one harness.  `codex-triage` is not Codex-only — the name is historical;
# the body is GitHub review-thread triage for every seat that lands PRs.
SKILL_SEAT_ALLOWLIST: dict[str, frozenset[str]] = {
    # The sweep launcher provisions and retires Mac lanes; MA has no such runtime.
    "pr-sweep": frozenset(
        seat.seat_key or seat.tag.lower() for seat in SEATS.values() if seat.tag != "MA"
    ),
}

CLAUDE_FAMILY_TAGS = frozenset({"MONET", "CLAUDE", "RENOIR"})

# Fragments that mean "run a local Mac iOS ship" or "--force-ship".
# Rendered skills must not teach these.  Historical rollouts may still
# mention them.
FORBIDDEN_LOCAL_IOS_SHIP = (
    "--force-ship",
    "com.jay.ios-ship-now",
    "ios-ship-now",
    "trading-live-mac-ci",
    "xcodebuild and `xcrun simctl` via bash are pre-approved",
    "TestFlight-ship fleet iOS",
    "see `ios-ship`",
    "scripts/ios-ship-testflight.sh",
    "Mac Xcode/TestFlight ship runners",
    "Mac Xcode ship runners",
)

_PROTECT = [
    ("Monet: `[MONET]` (display `Monet`, branch prefix `monet/`)", "@@SEAT_MONET_ROW@@"),
    ("Monet: `[MONET]`", "@@SEAT_MONET_TAG_ROW@@"),
    ("(Antigravity/Gemini, Monet, Claude, Cursor, Grok, Codex, DeepSeek)", "@@SEAT_ALL_LIST@@"),
    ("Antigravity/Gemini, Monet, Claude, Cursor, Grok, Codex, DeepSeek", "@@SEAT_ALL_LIST2@@"),
    (
        "Release notes **must not** contain agent names (`Monet`, `Claude`, `Grok`, …).",
        "@@IOS_SHIP_NO_NAMES@@",
    ),
    (
        "Release notes **must not** contain agent names (`Monet`, `Claude`, `Grok`, …)",
        "@@IOS_SHIP_NO_NAMES2@@",
    ),
    ("Release notes **must not** contain agent names", "@@IOS_SHIP_NO_NAMES3@@"),
    ("Monet and Claude Code both use", "@@CLAUDE_COMMIT_TRAILER@@"),
    ("Monet and Claude Code", "@@MONET_CLAUDE_CODE@@"),
    ("Monet's portable", "@@PORTABLE1@@"),
    ("Monet portable", "@@PORTABLE2@@"),
    ("Monet's protocol", "@@PORTABLE3@@"),
    ("Socratic.Trade-monet", "@@LANE1@@"),
    ("agent/monet", "@@LANE2@@"),
    ("CLAUDE↔MONET", "@@INCIDENT@@"),
    ("Monet, Renoir, and Claude Code", "@@PS1@@"),
    ("Monet/Renoir/Claude", "@@PS2@@"),
    ("Monet / Claude.app", "@@SEAT_MONET_CLAUDE_APP@@"),
    ("Monet, Claude, and", "@@SEAT_MONET_CLAUDE_AND@@"),
    ("Monet, Claude/Fable", "@@SEAT_MONET_CLAUDE_FABLE@@"),
    ("Monet, Grok, Claude", "@@SEAT_MONET_GROK_CLAUDE@@"),
    ("Monet, Cursor, or Claude", "@@SEAT_MONET_CURSOR_CLAUDE@@"),
    ("Monet or Claude", "@@SEAT_MONET_OR_CLAUDE@@"),
    ("Monet, Cursor, or Grok", "@@SEAT_MONET_CURSOR_GROK@@"),
    (
        "`~/Desktop/fleet-skills/sentence-gap/SKILL.md` — Monet portable paste",
        "@@SEAT_MONET_DESKTOP_GAP@@",
    ),
    ("Grok Bot: `[GB-<NAME>]`", "@@SEAT_GROK_BOT_ROW@@"),
]


def _protect(text: str) -> str:
    for src, tok in _PROTECT:
        text = text.replace(src, tok)
    return text


def _unprotect(text: str) -> str:
    for src, tok in _PROTECT:
        text = text.replace(tok, src)
    return text


def is_claude_family(seat: Seat) -> bool:
    return seat.tag in CLAUDE_FAMILY_TAGS


def skill_home_dir(seat: Seat) -> str:
    if seat.dest.startswith("~"):
        return seat.dest
    return "this seat's skill directory"


def catalog_skill_names(docs_skills: str) -> list[str]:
    names: list[str] = []
    if not os.path.isdir(docs_skills):
        return names
    for entry in sorted(os.listdir(docs_skills)):
        path = os.path.join(docs_skills, entry)
        if not os.path.isdir(path) or entry.startswith(".") or entry == "by-seat":
            continue
        if entry in NEVER_INSTALL:
            continue
        if os.path.isfile(os.path.join(path, "SKILL.md")):
            names.append(entry)
    return names


def skill_allowed_for_seat(skill_name: str, seat: Seat) -> bool:
    if skill_name in NEVER_INSTALL:
        return False
    allow = SKILL_SEAT_ALLOWLIST.get(skill_name)
    if allow is None:
        return True
    key = seat.seat_key or seat.tag.lower()
    return key in allow


def _rewrite_reader_voice(text: str, seat: Seat) -> str:
    """Stop addressing a non-Monet reader as if they are Monet/Claude."""
    if seat.tag == "MONET" and seat.mode == "exclusive":
        return text
    swaps = [
        (
            "(`~/Desktop/fleet-skills/sentence-gap/SKILL.md` — Monet portable paste).",
            "(this pack's `sentence-gap` — Monet portable protocol).",
        ),
        (
            "`~/Desktop/fleet-skills/sentence-gap/SKILL.md` — Monet portable paste",
            "this pack's `sentence-gap` — Monet portable protocol",
        ),
        (
            "from a shared Monet template",
            "from a shared template",
        ),
    ]
    if not is_claude_family(seat):
        home = skill_home_dir(seat)
        swaps.extend(
            [
                (
                    "Chat replies (Claude/Monet transcript):",
                    "Chat replies (this Markdown transcript):",
                ),
                (
                    "**Chat replies** (Claude/Monet transcript):",
                    "**Chat replies** (this Markdown transcript):",
                ),
                (
                    'Claude Code only offers "Always Allow" when the command has a stable prefix.',
                    "Some agent CLIs only allowlist a stable command prefix.",
                ),
                (
                    "Co-Authored-By: Claude <noreply@anthropic.com>",
                    "Co-Authored-By: <peer's existing trailer>",
                ),
            ]
        )
    for old, new in swaps:
        text = text.replace(old, new)
    return text


def _rewrite_universal_voice(text: str) -> str:
    swaps = [
        (
            #  The universal pack must not hand one tool's trailer to every seat:
            #  each tool signs with its own trailer, and the one already in the
            #  history is the one that goes in.
            "Co-Authored-By: Claude <noreply@anthropic.com>",
            "Co-Authored-By: <peer's existing trailer>",
        ),
        (
            "Chat replies (Claude/Monet transcript):",
            "Chat replies (Markdown chat transcript):",
        ),
        (
            "**Chat replies** (Claude/Monet transcript):",
            "**Chat replies** (Markdown chat transcript):",
        ),
        (
            'Claude Code only offers "Always Allow" when the command has a stable prefix.',
            "Some agent CLIs only allowlist a stable command prefix.",
        ),
        (
            "(`~/Desktop/fleet-skills/sentence-gap/SKILL.md` — Monet portable paste).",
            "(this pack's `sentence-gap` — Monet portable protocol).",
        ),
    ]
    for old, new in swaps:
        text = text.replace(old, new)
    return text


def _specialize_grok_bot(text: str, seat: Seat, skill_name: str) -> str:
    pin = f'AGENT_TAG="${{AGENT_TAG:?set {gb_role_pin_list()}}}"'
    text = _stash_identity_source(text)
    text = _protect(text)
    ordered = [
        ("AGENT_SEAT=MONET", pin.replace("AGENT_TAG", "AGENT_SEAT", 1)),
        ("AGENT_TAG=MONET", pin),
        ("--by MONET", f"--by {BY_SEAT}"),
        ("--mine MONET", f"--mine {BY_SEAT}"),
        ("claude/afc-123-zulip-cutover", "cursor/afc-123-zulip-cutover"),
        ("claim:  monet/<slug>", f"claim:  {BRANCH_PREFIX}/<slug>"),
        (BRANCH_EXAMPLE_CANONICAL, f"{BRANCH_PREFIX}/{BRANCH_EXAMPLE_SLUG}"),
        ("`--by` for this seat is `MONET`", "`--by` for this seat is `$AGENT_TAG`"),
        ("[MONET·session8", "[$AGENT_TAG·session8"),
        ("[MONET->", "[$AGENT_TAG->"),
        ("[MONET]", "[$AGENT_TAG]"),
        ("`[MONET`", "`[$AGENT_TAG`"),
        ("`[MONET ", "`[$AGENT_TAG "),
        ("`[MONET]", "`[$AGENT_TAG]"),
        ("**MONET**", "**$AGENT_TAG**"),
        ("(MONET)", "(GB role)"),
        ("# Session start (MONET)", "# Session start (Grok Bot)"),
        ("# Pick up a seat (MONET)", "# Pick up a seat (Grok Bot)"),
        ("# Closeout (MONET)", "# Closeout (Grok Bot)"),
        ("# Apple Notes (MONET)", "# Apple Notes (Grok Bot)"),
        ("# Board CLI on Linear (MONET)", "# Board CLI on Linear (Grok Bot)"),
        ("# Land a feature branch (MONET)", "# Land a feature branch (Grok Bot)"),
        ("# Owner-facing copy (MONET)", "# Owner-facing copy (Grok Bot)"),
        ("# Deploy verification (MONET)", "# Deploy verification (Grok Bot)"),
        ("# iOS agent loop (MONET)", "# iOS agent loop (Grok Bot)"),
        ("# Unstick a blocked PR (MONET)", "# Unstick a blocked PR (Grok Bot)"),
        ("# Review-thread triage (MONET)", "# Review-thread triage (Grok Bot)"),
        ("monet/<slug>", "cursor/<slug>"),
        ("monet/fix", "cursor/fix"),
        ("`monet/", "`cursor/"),
        (" monet/", " cursor/"),
        ("-b monet/", "-b cursor/"),
        ("@ monet/", "@ cursor/"),
        ("-monet-", "-cursor-"),
        ("-monet`", "-cursor`"),
        ("-monet ", "-cursor "),
        ("-monet\n", "-cursor\n"),
        ("-monet (", "-cursor ("),
        ("Monet worktree", "Grok Bot worktree"),
        ("Monet session", "Grok Bot session"),
        ("every Monet", "every Grok Bot"),
        ("Start every Monet", "Start every Grok Bot"),
        ("Land a Monet", "Land a Grok Bot"),
        ("Notes name `Monet`", "Notes name in Title Case for the GB role"),
        ("then `Monet` (Title Case", "then the GB role (Title Case"),
        ("then `Monet`", "then the GB role"),
        ("[APP, Monet]", "[TEAM_KEY, <GB role>]"),
        ("[ST, CT, Monet]", "[ST, CT, <GB role>]"),
        ("(Monet):", "(<GB role>):"),
        ("Monet (not Claude)", "your GB role (not Cursor, not Grok TUI)"),
        ("Monet — never skip", "this GB role — never skip"),
        ("Monet's job on these", "this GB role's job on these"),
        ("parallel Monet lanes", "parallel Grok Bot lanes"),
        (
            "Acronyms first, then `Monet` (Title Case, not all-caps seat tags).",
            "Acronyms first, then the GB role in Title Case (not `[GROK-BOT]`).",
        ),
        ("Acronyms first, then `Monet`", "Acronyms first, then the GB role in Title Case"),
        ("Monet/peer", "Grok Bot/peer"),
        ("`FLEET`, `MONET`", "`FLEET`, `$AGENT_TAG`"),
    ]
    for old, new in ordered:
        text = text.replace(old, new)
    text = text.replace(SEAT_PIN_TOKEN, grok_bot_pin_block())
    text = text.replace(IDENTITY_TOKEN, seat.identity_paragraph)
    text = text.replace(
        YOU_ARE_TOKEN,
        "You are **$AGENT_TAG** (a `[GB-<NAME>]` role).  Cloud branches are often `cursor/`.",
    )
    text = text.replace(
        SEAT_LINE_TOKEN,
        "Seat: **$AGENT_TAG**.  Branch: `cursor/<slug>`.  Never `[GROK-BOT]`.  Never `[CURSOR]`.",
    )
    text = text.replace(
        NEVER_PUSH_TOKEN,
        "Never sign as `[GROK-BOT]`, `[CURSOR]`, `[GROK]`, or `[MONET]`.\u00a0 Only your `[GB-<NAME>]` tag.",
    )
    text = _unprotect(text)
    text = _rewrite_reader_voice(text, seat)
    banners = GROK_BOT_BANNER
    if skill_name in IDENTITY_SKILL_NAMES:
        banners = GROK_BOT_BANNER
    text = _insert_after_first_heading(text, banners)
    return fold_yaml_description(text)


def _insert_after_first_heading(text: str, block: str) -> str:
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.startswith("# "):
            return "".join(lines[: i + 1] + ["\n", block] + lines[i + 1 :])
    # No top-level heading (secret-safety starts at `## `):  keep YAML front
    # matter at line 1 by inserting after its closing delimiter instead of
    # prepending ahead of it, which no front-matter parser would read.
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end >= 0:
            cut = end + len("\n---\n")
            return text[:cut] + "\n" + block + text[cut:]
    return block + text


def _stash_identity_source(text: str) -> str:
    text = _SEAT_PIN_SOURCE.sub(SEAT_PIN_TOKEN, text)
    text = text.replace(
        MONET_PACK_LINE + "\n\n" + MONET_CLAUDE_SHARED_PARA,
        IDENTITY_TOKEN,
    )
    text = text.replace(MONET_PACK_LINE_UNIVERSAL, IDENTITY_TOKEN)
    text = text.replace(MONET_PACK_LINE, IDENTITY_TOKEN)
    text = text.replace(MONET_CLAUDE_SHARED_PARA, "")
    text = text.replace(
        "You are **MONET**.  Keep `monet/` branches.",
        YOU_ARE_TOKEN,
    )
    text = text.replace(
        "Seat: **MONET**.  Branch: `monet/<slug>`.  Never `claude/`.",
        SEAT_LINE_TOKEN,
    )
    text = text.replace("Seat: **MONET**.  Branch: `monet/<slug>`.", SEAT_LINE_TOKEN)
    text = text.replace(
        "Never open or push `claude/*` from a Monet session.",
        NEVER_PUSH_TOKEN,
    )
    return text


def _unstash_identity(text: str, seat: Seat) -> str:
    article = "an" if seat.notes[:1].lower() in "aeiou" else "a"
    never = (
        f"Never open or push another seat's prefix from {article} {seat.notes} session.\u00a0 "
        f"Only `{seat.prefix}/`."
    )
    if seat.tag == "MONET":
        never = "Never open or push `claude/*` from a Monet session."
    text = text.replace(IDENTITY_TOKEN, seat.identity_paragraph)
    text = text.replace(
        YOU_ARE_TOKEN,
        f"This copy was rendered for **{seat.tag}**.\u00a0 Your seat is whoami, not this sentence.\u00a0 "
        f"Keep `{seat.prefix}/` branches only when whoami is **{seat.tag}**.",
    )
    extra_never = ""
    if seat.tag not in {"MONET", "CLAUDE"}:
        extra_never = "  Never `claude/`.  Never `monet/`."
    text = text.replace(
        SEAT_LINE_TOKEN,
        f"Seat: **{seat.tag}**.  Branch: `{seat.prefix}/<slug>`.{extra_never}",
    )
    text = text.replace(NEVER_PUSH_TOKEN, never)
    text = text.replace(SEAT_PIN_TOKEN, seat_pin_block(seat))
    return text


def _plain_scalar_is_safe(value: str) -> bool:
    """True when `value` is safe to emit as an inline YAML plain scalar.

    A plain scalar cannot carry a mapping indicator or start a comment, so any
    value holding ": " or " #" (or ending in a bare ":") makes the whole block
    fail to parse with "mapping values are not allowed in this context".  That
    silently took out the sentence-gap skill in every rendered tree when its
    description grew a "Mechanism by surface:" clause, because the fold below
    only ever looked for quotes.
    """
    if not value:
        return False
    if value[0] in "-?:,[]{}#&*!|>'\"%@`":
        return False
    if ": " in value or value.endswith(":"):
        return False
    if " #" in value:
        return False
    return True


def fold_yaml_description(text: str) -> str:
    """Rewrite SKILL.md `description` to a `>-` block when quotes would break fx.

    fx's skill metadata parser rejects inline `"` / `'` in YAML descriptions
    (`malformed_quote`).  A folded `>-` block is the documented fix.

    It also folds when the inline value would not parse as a plain scalar at
    all, so a description that merely contains a colon stays loadable.
    """
    if not text.startswith("---\n"):
        return text
    end = text.find("\n---\n", 4)
    if end < 0:
        return text
    front = text[4:end]
    body = text[end + 5 :]
    lines = front.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("description:"):
            out.append(line)
            i += 1
            continue
        raw = line[len("description:") :].strip()
        collected: list[str] = []
        if raw in {">", ">-", "|", "|-", ">|"} or (raw.startswith(">") or raw.startswith("|")):
            extra = raw.lstrip(">-|").strip()
            if extra:
                collected.append(extra)
            i += 1
            while i < len(lines) and (lines[i].startswith(" ") or lines[i].startswith("\t")):
                collected.append(lines[i].strip())
                i += 1
            value = " ".join(p for p in collected if p)
        else:
            value = raw
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
                quote = value[0]
                inner = value[1:-1]
                if quote == '"':
                    inner = inner.replace('\\"', '"')
                value = inner
            i += 1
        if '"' in value or "'" in value or "${" in value or not _plain_scalar_is_safe(value):
            out.append("description: >-")
            out.append("  " + value)
        else:
            out.append("description: " + value)
    return "---\n" + "\n".join(out) + "\n---\n" + body


def rewrite_skill_tree(root: str) -> int:
    """Fold quoted descriptions under a skills directory.  Returns files changed."""
    if not os.path.isdir(root):
        return 0
    changed = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        if "SKILL.md" not in filenames:
            continue
        path = os.path.join(dirpath, "SKILL.md")
        with open(path, encoding="utf-8") as handle:
            old = handle.read()
        new = fold_yaml_description(old)
        if new != old:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(new)
            changed += 1
    return changed


_PIN_PROSE = re.compile(r"Pin `AGENT_SEAT=([A-Z0-9-]+)`(?: / `AGENT_TAG=\1`)?\.")


def _launcher_aware_prose(text: str) -> str:
    """Seat paragraphs said "Pin `AGENT_SEAT=X`."  Under the owner's seat-precedence
    rule X is only the ordinary session's default, so say that instead."""
    return _PIN_PROSE.sub(
        lambda m: (
            f"`{m.group(1)}` is the default seat of an ordinary session; a launcher's seat wins (Identity)."
        ),
        text,
    )


def _muse_assist_vm_steps(text: str, skill_name: str) -> str:
    """Replace Mac lane operations while retaining identity and safety sections."""
    vm = (
        "Use the existing durable muse-assist-<repo> checkout on the VM, outside scratch directories.\u00a0 "
        "Require a clean checkout before switching branches.\u00a0 For a new task, run git fetch origin "
        "and git switch --no-track -c muse-assist/<new-task-slug> refs/remotes/origin/main, then publish with "
        "git push -u origin HEAD.\u00a0 For a follow-up, switch to the existing task branch instead; "
        "never reset it or discard previous work.\u00a0 Reuse this durable VM checkout across tasks; do not invoke "
        "the Mac lane tool or create Mac lane directories.\n\n"
    )
    for command in (
        "muse-assist-<repo>",
        "git fetch origin",
        "git switch --no-track -c muse-assist/<new-task-slug> refs/remotes/origin/main",
        "git push -u origin HEAD",
    ):
        vm = vm.replace(command, chr(96) + command + chr(96))
    # Board claims identify the actual cloud checkout, never a nonexistent Mac lane.
    text = text.replace("--env Mac", "--env cloud")
    text = re.sub(r'--where "[^"\n]*"', '--where "$(pwd -P) @ $(git branch --show-current)"', text)
    text = text.replace("<lane path>", "<durable VM checkout path>")
    if skill_name == "session-start":
        # Retitle the section and swap only the Mac lane command block.  The
        # app/acronym table and the scratch-checkout ban below it are
        # seat-independent and must survive (AFC-723).
        text = re.sub(
            r"^## 3\. Pick the lane.*$",
            "## 3. Use The Durable VM Checkout",
            text,
            flags=re.MULTILINE,
        )
        text = re.sub(
            r"^Make one lane per task.*?^```$",
            vm.rstrip("\n"),
            text,
            flags=re.MULTILINE | re.DOTALL,
        )
        # Keep app/repo/acronym metadata, but omit the Mac-only lane column.
        rows = []
        in_apps = False
        for line in text.splitlines(keepends=True):
            if line.startswith("| App |") and "Lane folder" in line:
                in_apps = True
            if in_apps and line.startswith("|"):
                cells = line.rstrip("\n").split("|")
                if len(cells) == 6:
                    line = "|".join(cells[:4] + [""]) + "\n"
            elif in_apps:
                in_apps = False
            rows.append(line)
        text = "".join(rows)
        # The retained paragraph explains the Mac lane tool as the fallback when
        # it is missing; on the VM that tool is what MA must never run.  The
        # fallback runs to the end of its line: the command it names
        # (`fleet_lanes.lane`) carries periods of its own (AFC-723).
        text = re.sub(
            r"If `~/apps/lane` is missing.*$",
            "The `~/apps/lane` tool is Mac-only: if MA needs a new repo checkout, ask the owner for the VM path rather than running the lane tool or hand-making a lane.",
            text,
            flags=re.MULTILINE,
        )
        text = re.sub(
            r"^Machine-infra issues file to.*$",
            "Machine-infra issues file to the `OPS` team (`board file --app fleet-infra` routes there).\u00a0 Use the actual durable VM checkout path and task branch in every cloud claim; never report a Mac lane path.",
            text,
            flags=re.MULTILINE,
        )
    elif skill_name == "unstick-pr":
        text = re.sub(
            r'^cd "\$\(~/apps/lane path [^\n]+$',
            'cd "<durable VM checkout path>"   # existing per-repo VM checkout',
            text,
            flags=re.MULTILINE,
        )
        text = text.replace("in your lane", "in your durable VM checkout")
    elif skill_name == "fleet-coordination":
        text = re.sub(
            r"^## 2\. Lanes.*?(?=^## 3\.)",
            "## 2. Durable VM Checkout\n\n" + vm + "---\n\n",
            text,
            flags=re.MULTILINE | re.DOTALL,
        )
    elif skill_name == "land-lane":
        text = re.sub(
            r"^1\. You are in your lane.*$",
            "1. You are on the intended task branch in your durable VM checkout; see session-start.",
            text,
            flags=re.MULTILINE,
        )
        # The after-merge step retires a Mac lane; the VM checkout is kept.
        text = re.sub(
            r"^- Retire the lane once the PR is merged:.*$",
            "- Keep the durable `muse-assist-<repo>` VM checkout for the next task; do not run the Mac lane retire or prune tools.",
            text,
            flags=re.MULTILINE,
        )
    elif skill_name == "closeout":
        text = re.sub(
            r"^## 7\. Retire.*?(?=^## 8\.)",
            "## 7. Retain The Durable VM Checkout\n\nAfter merge, verify the remote result and keep the per-repo VM checkout for the next task.\u00a0 Do not run Mac lane retirement or delete local work.\n\n",
            text,
            flags=re.MULTILINE | re.DOTALL,
        )
    return text


def specialize_from_monet(text: str, seat: Seat, skill_name: str = "") -> str:
    if seat.mode == "grok_bot":
        return _specialize_grok_bot(text, seat, skill_name)

    text = _stash_identity_source(text)
    text = _protect(text)

    ordered = [
        ("AGENT_SEAT=MONET", f"AGENT_SEAT={seat.tag}"),
        ("AGENT_TAG=MONET", f"AGENT_TAG={seat.tag}"),
        ("--by MONET", f"--by {BY_SEAT}"),
        ("--mine MONET", f"--mine {BY_SEAT}"),
        (
            "`--by` for this seat is `MONET`",
            f"`--by` for this seat is your verified seat (`{seat.tag}` in an ordinary {seat.notes} session)",
        ),
        ("claude/afc-123-zulip-cutover", f"{seat.prefix}/afc-123-zulip-cutover"),
        (
            f"{BRANCH_PREFIX}/{BRANCH_EXAMPLE_SLUG}",
            f"{seat.prefix}/{BRANCH_EXAMPLE_SLUG}",
        ),
        ("claim:  monet/<slug>", f"claim:  {BRANCH_PREFIX}/<slug>"),
        (
            BRANCH_EXAMPLE_CANONICAL,
            f"{seat.prefix}/{BRANCH_EXAMPLE_SLUG}",
        ),
        ("[MONET·session8", f"[{seat.tag}·session8"),
        ("[MONET->", f"[{seat.tag}->"),
        ("[MONET]", f"[{seat.tag}]"),
        ("`[MONET`", f"`[{seat.tag}`"),
        ("`[MONET ", f"`[{seat.tag} "),
        ("`[MONET]", f"`[{seat.tag}]"),
        ("Session tag `[MONET·session8]`", f"Session tag `[{seat.tag}·session8]`"),
        ("**MONET**", f"**{seat.tag}**"),
        ("(MONET)", f"({seat.tag})"),
        ("# Session start (MONET)", f"# Session start ({seat.tag})"),
        ("# Pick up a seat (MONET)", f"# Pick up a seat ({seat.tag})"),
        ("# Closeout (MONET)", f"# Closeout ({seat.tag})"),
        ("# Apple Notes (MONET)", f"# Apple Notes ({seat.tag})"),
        ("# Board CLI on Linear (MONET)", f"# Board CLI on Linear ({seat.tag})"),
        ("# Land a feature branch (MONET)", f"# Land a feature branch ({seat.tag})"),
        ("# Owner-facing copy (MONET)", f"# Owner-facing copy ({seat.tag})"),
        ("# Deploy verification (MONET)", f"# Deploy verification ({seat.tag})"),
        ("# iOS agent loop (MONET)", f"# iOS agent loop ({seat.tag})"),
        ("# Unstick a blocked PR (MONET)", f"# Unstick a blocked PR ({seat.tag})"),
        ("# Review-thread triage (MONET)", f"# Review-thread triage ({seat.tag})"),
        ("monet/<slug>", f"{seat.prefix}/<slug>"),
        ("monet/fix", f"{seat.prefix}/fix"),
        ("`monet/", f"`{seat.prefix}/"),
        (" monet/", f" {seat.prefix}/"),
        ("-b monet/", f"-b {seat.prefix}/"),
        ("@ monet/", f"@ {seat.prefix}/"),
        ("-monet-", f"-{seat.suffix}-"),
        ("-monet`", f"-{seat.suffix}`"),
        ("-monet ", f"-{seat.suffix} "),
        ("-monet\n", f"-{seat.suffix}\n"),
        ("-monet (", f"-{seat.suffix} ("),
        ("Monet worktree", f"{seat.notes} worktree"),
        ("Monet session", f"{seat.notes} session"),
        ("every Monet", f"every {seat.notes}"),
        ("Start every Monet", f"Start every {seat.notes}"),
        ("Land a Monet", f"Land a {seat.notes}"),
        ("Notes name `Monet`", f"Notes name `{seat.notes}`"),
        ("then `Monet` (Title Case", f"then `{seat.notes}` (Title Case"),
        ("then `Monet`", f"then `{seat.notes}`"),
        ("[APP, Monet]", "[TEAM_KEY, Agent]"),
        ("[ST, CT, Monet]", "[ST, CT, Agent]"),
        ("(Monet):", f"({seat.notes}):"),
        ("Monet (not Claude)", f"{seat.notes} (not another seat)"),
        ("Monet — never skip", f"{seat.notes} — never skip"),
        ("Monet's job on these", f"{seat.notes}'s job on these"),
        ("parallel Monet lanes", f"parallel {seat.notes} lanes"),
        ("Acronyms first, then `Monet`", f"Acronyms first, then `{seat.notes}`"),
        ("Monet/peer", f"{seat.notes}/peer"),
        ("`FLEET`, `MONET`", f"`FLEET`, `{seat.tag}`"),
    ]
    for old, new in ordered:
        text = text.replace(old, new)

    text = _unstash_identity(text, seat)
    text = _unprotect(text)
    text = _rewrite_reader_voice(text, seat)
    text = _launcher_aware_prose(text)
    if seat.tag == "MA":
        text = _muse_assist_vm_steps(text, skill_name)

    banners = ""
    if skill_name in IDENTITY_SKILL_NAMES and not seat.retired:
        zulip = zulip_identity_sentence(seat)
        banners += _banner(
            seat.tag,
            seat.notes,
            seat.prefix,
            seat.suffix,
            zulip,
            seat.lane_clause,
        )
    banners += seat.extra_banner
    if banners:
        text = _insert_after_first_heading(text, banners)
    if seat.retired:
        text = _apply_retired(text, seat, skill_name)
    return fold_yaml_description(text)


def retired_description(seat: Seat) -> str:
    """The session-start description for a retired seat's catalog copy.

    No quotes, backticks, "#" or ": " so it stays a valid plain YAML scalar
    after fold_yaml_description.
    """
    return (
        f"{seat.tag} is retired.\u00a0 Do not start a {seat.notes} session.\u00a0 Do not "
        "take work.\u00a0 If you are reading this after a mistaken spawn, say so in "
        "your own chat with the owner and stop."
    )


def set_yaml_description(text: str, value: str) -> str:
    """Replace the whole front-matter `description:` value (inline or folded).

    Matching the old sentence is brittle: when the canonical wording changes
    the match silently stops firing and the retired text leaks the live
    start-a-session description.  Replacing the key cannot miss.
    """
    if not text.startswith("---\n"):
        return text
    end = text.find("\n---\n", 4)
    if end < 0:
        return text
    lines = text[4:end].split("\n")
    out: list[str] = []
    i = 0
    replaced = False
    while i < len(lines):
        line = lines[i]
        if line.startswith("description:") and not replaced:
            i += 1
            while i < len(lines) and (lines[i].startswith(" ") or lines[i].startswith("\t")):
                i += 1
            out.append("description: >-")
            out.append("  " + value)
            replaced = True
            continue
        out.append(line)
        i += 1
    if not replaced:
        out.append("description: >-")
        out.append("  " + value)
    return "---\n" + "\n".join(out) + text[end:]


# Retired seats whose session-start copy is cut down to a Stop section.  Kimi is
# dormant, not retired (owner, Dec 10, 2026), and never gets a Stop-only copy.
# MONET, RENOIR and DSH keep the full body for now, because the peer-screen lane
# is still editing lines inside it; cutting them is a follow-up once that lands.
STOP_ONLY_RETIRED = frozenset()


def _apply_retired(text: str, seat: Seat, skill_name: str) -> str:
    """Make a retired seat's session-start say it is retired, not "start a session"."""
    if skill_name != "session-start":
        return text
    text = set_yaml_description(text, retired_description(seat))
    if seat.seat_key not in STOP_ONLY_RETIRED:
        return text
    marker = "## 1. Identity"
    idx = text.find(marker)
    if idx >= 0:
        text = (
            text[:idx]
            + "## Stop\n\n"
            + f"{seat.tag} is retired.\u00a0 Do not start a {seat.notes} session.\u00a0 Do not take "
            "work.\u00a0 If you are reading this after a mistaken spawn, say so in "
            "your own chat with the owner and stop.\u00a0 "
            + f"Do not export `AGENT_SEAT={seat.tag}` to take work.\u00a0 Do not claim work "
            f"or pick a {seat.notes} lane.\u00a0 `{COORDINATOR_SELF_ID}` is a repo acronym, never a sender or a signature.\u00a0 "
            "A fleet-wide wake is `@**all**` in #Work-In-Progress topic `fleet`.\n"
        )
    return text


def specialize_universal(text: str, skill_name: str = "") -> str:
    """Render a neutral, universal version of the fleet skill for root skills/."""
    text = _stash_identity_source(text)
    text = _protect(text)

    universal_identity = (
        "This universal skill applies across all agent platforms and seats.\u00a0 "
        "Identify your active seat from whoami, a seat Jay named, or a launcher seat, "
        "never from a skill stamp (**AG**, **CURSOR**, **CODEX**, **GROK**, "
        "**CLAUDE**, **OPENCODE**, **MM**, **FX**, **ZC**, **KIMI**, **MC**, "
        "**CLUTCH**, or a Grok Bot `[GB-<NAME>]` role).\u00a0 "
        "A skill stamp names the copy you opened.\u00a0 If whoami is a different seat, "
        "stop and do not adopt the stamp.\u00a0 "
        "Terminal Grok and Grok Build are one seat, **GROK** (GROK-BUILD in any spelling is an alias, not a tag).\u00a0 "
        "Retired seats (**MONET**, **RENOIR**, **DSH**) take no work.\u00a0 "
        "Use your own Zulip session "
        "tag (e.g. `[AG·session8]`, `[CURSOR·session8]`, `[GB-FIXER]`, "
        "`[OPENCODE·session8]`, `[MM·session8]`), your seat's own bot and "
        "`<BOT>_ZULIP_*` names in Infisical Fleet-OPS `/zulip`, branch "
        "prefix (`<seat>/<slug>`), lane (`~/apps/lanes/<Repo>/<seat>-<slug>`), and Apple "
        "Notes name (`Antigravity`, `Cursor`, `Codex`, `Grok`, `Claude`, "
        "`OpenCode`, `MiniMax`, `Fx`, or the GB role in "
        "Title Case)."
    )

    text = text.replace(IDENTITY_TOKEN, universal_identity)
    text = text.replace(
        YOU_ARE_TOKEN,
        "This copy names no seat.\u00a0 Your seat is whoami, not this sentence.\u00a0 "
        "Keep `<seat>/` branches.",
    )
    text = text.replace(
        SEAT_LINE_TOKEN,
        "Seat: **<YOUR_AGENT_TAG>**.\u00a0 Branch: `<seat>/<slug>`.",
    )
    text = text.replace(
        NEVER_PUSH_TOKEN,
        "Never open or push another seat's prefix from your session.\u00a0 Only `<seat>/`.",
    )

    ordered_universal = [
        ("AGENT_SEAT=MONET", "AGENT_SEAT=<YOUR_SEAT>"),
        ("AGENT_TAG=MONET", "AGENT_TAG=<YOUR_TAG>"),
        ("--by MONET", f"--by {BY_SEAT}"),
        ("--mine MONET", f"--mine {BY_SEAT}"),
        ("claude/afc-123-zulip-cutover", "<seat>/afc-123-zulip-cutover"),
        (
            f"{BRANCH_PREFIX}/{BRANCH_EXAMPLE_SLUG}",
            f"<seat>/{BRANCH_EXAMPLE_SLUG}",
        ),
        ("claim:  monet/<slug>", f"claim:  {BRANCH_PREFIX}/<slug>"),
        (
            BRANCH_EXAMPLE_CANONICAL,
            f"{BRANCH_PREFIX}/{BRANCH_EXAMPLE_SLUG}",
        ),
        ("`--by` for this seat is `MONET`", "`--by` for this seat is `<YOUR_TAG>`"),
        ("[MONET·session8", "[<YOUR_TAG>·session8"),
        ("[MONET->", "[<YOUR_TAG>->"),
        ("[MONET]", "[<YOUR_TAG>]"),
        ("`[MONET`", "`[<YOUR_TAG>`"),
        ("`[MONET ", "`[<YOUR_TAG> "),
        ("`[MONET]", "`[<YOUR_TAG>]"),
        ("Tag `<YOUR_TAG>`", "Session tag `<YOUR_TAG>·session8`"),
        ("**MONET**", "**<YOUR_AGENT_TAG>**"),
        ("(MONET)", "(Universal)"),
        ("# Session start (MONET)", "# Session start (Universal)"),
        ("# Pick up a seat (MONET)", "# Pick up a seat (Universal)"),
        ("# Closeout (MONET)", "# Closeout (Universal)"),
        ("# Apple Notes (MONET)", "# Apple Notes (Universal)"),
        ("# Board CLI on Linear (MONET)", "# Board CLI on Linear (Universal)"),
        ("# Land a feature branch (MONET)", "# Land a feature branch (Universal)"),
        ("# Owner-facing copy (MONET)", "# Owner-facing copy (Universal)"),
        ("# Deploy verification (MONET)", "# Deploy verification (Universal)"),
        ("# iOS agent loop (MONET)", "# iOS agent loop (Universal)"),
        ("# Unstick a blocked PR (MONET)", "# Unstick a blocked PR (Universal)"),
        ("# Review-thread triage (MONET)", "# Review-thread triage (Universal)"),
        ("monet/<slug>", "<seat>/<slug>"),
        ("monet/fix", "<seat>/fix"),
        ("`monet/", "`<seat>/"),
        (" monet/", " <seat>/"),
        ("-b monet/", "-b <seat>/"),
        ("@ monet/", "@ <seat>/"),
        ("-monet-", "-<seat>-"),
        ("-monet`", "-<seat>`"),
        ("-monet ", "-<seat> "),
        ("-monet\n", "-<seat>\n"),
        ("-monet (", "-<seat> ("),
        ("Monet worktree", "seat worktree"),
        ("Monet session", "agent session"),
        ("every Monet", "every agent"),
        ("Start every Monet", "Start every agent"),
        ("Land a Monet", "Land a"),
        (
            "Notes name `Monet`",
            "Notes name in Title Case (e.g. `Antigravity`, `Cursor`, `Codex`, `Grok`, `Claude`, `Monet`)",
        ),
        ("then `Monet` (Title Case", "then `<Agent>` (Title Case"),
        ("then `Monet`", "then `<Agent>`"),
        ("[APP, Monet]", "[TEAM_KEY, Agent]"),
        ("[ST, CT, Monet]", "[ST, CT, Agent]"),
        ("(Monet):", "(<Seat>):"),
        ("Monet (not Claude)", "your seat (not another agent)"),
        ("Monet — never skip", "your seat — never skip"),
        ("Monet's job on these", "the agent's job on these"),
        ("parallel Monet lanes", "parallel agent lanes"),
        (
            "Acronyms first, then `Monet` (Title Case, not all-caps seat tags).",
            "Acronyms first, then agent name in Title Case (e.g. `Antigravity`, `Cursor`, `Codex`, `Grok`, `Claude`, `Monet`, `DeepSeek`, `Fx`), not all-caps seat tags.",
        ),
        ("Acronyms first, then `Monet`", "Acronyms first, then agent name in Title Case"),
        ("Monet/peer", "peer"),
        ("`FLEET`, `MONET`", "`FLEET`, `<YOUR_TAG>`"),
    ]

    for old, new in ordered_universal:
        text = text.replace(old, new)
    text = text.replace(SEAT_PIN_TOKEN, universal_pin_block())

    text = _unprotect(text)
    text = _rewrite_universal_voice(text)
    return fold_yaml_description(text)


def platform_installs() -> list[tuple[str, Seat]]:
    rows: list[tuple[str, Seat]] = []
    for seat in SEATS.values():
        if not seat.write_home:
            continue
        dest = os.path.expanduser(seat.dest)
        if dest.startswith("docs/"):
            continue
        rows.append((dest, seat))
    return rows


def catalog_seats() -> list[Seat]:
    """Seats that get a rendered copy under docs/fleet-skills/by-seat/.

    `claude_shared` is the `claude` pack's second home, not a seat of its own.

    A retired seat gets no pack (AFC-978).  Its row stays in SEATS, because MONET's
    block is the canonical pack's identity template and the lane tools still read
    the retired rows, but no upload pack is rendered for a seat that takes no work.
    """
    return [s for key, s in SEATS.items() if key != "claude_shared" and not s.retired]


# Seats with no repo tree of their own, and why.  This is the only hand-maintained
# part of `repo_platform_copies`;  every path it returns is derived from a seat's own
# `dest`, so a new seat cannot drift away from the directory that renders it.
NO_REPO_TREE: dict[str, str] = {
    # CLAUDE is the by-seat upload pack for the one Claude seat.  `claude_shared` owns
    # `~/.claude/skills` and therefore owns `.claude/skills`;  two homes, one tree.
    "claude": "same seat as claude_shared, which owns .claude/skills",
    # GROK-BUILD is an alias for GROK (owner 2026-10-08/10), not a platform.  Its home
    # `~/.grok-build/skills` would render byte-identical content to `.grok/skills`.
    "grok-build": "alias for the GROK seat, which owns .grok/skills",
}


def repo_platform_copies(repo_root: str) -> list[tuple[str, Seat]]:
    """Repo-tracked skill trees the installer must re-render.

    Every platform that owns a tool home under `~` gets a matching tree in the repo,
    rendered by that platform's own seat.  The path is derived from the seat's `dest`
    (strip the `~/`, join it under the repo root), so the tree and the tool home can
    never disagree.

    Why this matters (incident, Oct 11 2026):  with no `.minimax/skills` tree, the MM
    seat running MiniMax Code inside this repo fell through to `.claude/skills` and
    loaded a CLAUDE-rendered `board-ops`, because that was the only tree in the repo.
    The runtime scans `<repo>/.minimax/skills` ahead of `<repo>/.claude/skills`
    (priority 65 to 60), so rendering the MM tree here is what fixes the identity.

    OpenCode is the same fall-through with a different project directory.  Its home
    is `~/.config/opencode/skills`, but the project directory it scans, and the one
    that wins over `.claude/skills`, is `.opencode/skills` (`Seat.repo_tree`).
    A mirror of the home path under the repo would not be scanned.

    Retired seats are skipped:  their catalog copies stay as history, and a retired
    seat gets no new tracked tree.  Seats whose `dest` is already repo-relative
    (`claude`, `grok-bot`, `muse-assist`) carry their tree in `docs/fleet-skills/by-seat/`.
    """
    copies: list[tuple[str, Seat]] = []
    for key, seat in SEATS.items():
        if key in NO_REPO_TREE or seat.retired:
            continue
        if seat.repo_tree:
            rel = seat.repo_tree
        elif seat.dest.startswith("~/"):
            rel = seat.dest[2:]
        else:
            continue
        copies.append((os.path.join(repo_root, *rel.split("/")), seat))
    return copies


def tool_home_exists(dest: str) -> bool:
    """True when the platform home (parent of …/skills) already exists."""
    expanded = os.path.expanduser(dest)
    parent = os.path.dirname(expanded.rstrip(os.sep))
    return os.path.isdir(parent)
