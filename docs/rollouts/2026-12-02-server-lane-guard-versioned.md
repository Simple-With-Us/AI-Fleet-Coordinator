# Server Lane Guard, Versioned

Jay (2026-12-02 8:10 PM CST, relayed by Wise): the lane guard "should be the same on Mac or analogous guard at least ... and should be versioned in GitHub like all other scripts".

Before this change the server lane guard family existed only on fleet-hetzner-nbg1 (fleet-hetzner-nbg1 `~/.codex`, `~/.claude`, `~/.gemini`). This change versions it.

## What is here

`scripts/server_lane_guard/`:

- `guard.py`, `README.md`, `test_guard.py`, `test_docs_guard.py`: the shared Codex guard (installed at `~/.codex/hooks/server-lane-guard/`). Copied unchanged from the server on 2026-12-02.
- `claude/server-lane-guard.py` and `claude/test_server_lane_guard.py`: the Claude Code PreToolUse adapter (installed at `~/.claude/hooks/`). Copied unchanged.
- `antigravity/server-lane-guard.py` and `antigravity/test_server_lane_guard.py`: the Antigravity PreToolUse adapter and its 34-case suite (installed at `~/.gemini/antigravity/hooks/`). Created 2026-12-02 after the original hook path was found missing and locked every Antigravity session out of `run_command`, `write_file` and `edit_file`.

Placement: a new folder, not `scripts/fleet_lanes/`. `scripts/fleet_lanes/` is the temp-checkout guard and lane CLI that ships as the fleet CLI bundle; this family is host-local hook adapters plus the integration-tree guard, installed by hand into each platform's hook folder, so it does not belong in that bundle.

## What is not versioned

- `vendor/fleet_lanes/`: the guard imports this package from `vendor/` next to `guard.py`. `guard.py` itself imports `.layout`, `.placement` and `.temp_build`, so the package is `__init__.py`, `guard.py`, `layout.py`, `placement.py`, `temp_build.py` and `placement-exceptions.json`, a snapshot of those files from `scripts/fleet_lanes/` as shipped in the fleet CLI. Copy them from `scripts/fleet_lanes/` at install time.
- `fleet-apps.json` next to `guard.py`: a snapshot of the root `fleet-apps.json` of this repository. Copy it at install time.
- Evidence files and `native_hooks.py` / `native_smoke.py` (one-off install evidence).

## Install (any host)

1. Back up the existing hook folder and the platform hook config.
2. Copy `guard.py` to `<home>/.codex/hooks/server-lane-guard/`, with the whole `vendor/fleet_lanes/` package (`__init__.py`, `guard.py`, `layout.py`, `placement.py`, `temp_build.py`, `placement-exceptions.json`) from `scripts/fleet_lanes/` and `fleet-apps.json` from the repository root.
3. Copy the Claude adapter to `<home>/.claude/hooks/` and the Antigravity adapter to `<home>/.gemini/antigravity/hooks/` (only when that platform is present).
4. On a host whose home is not `/home/jay`, replace `/home/jay` with the host's home in the copied files, and set the roots in `guard.py` (`CODE`, `LANES`, `CODE_ALIASES`) to that host's integration tree and lanes folder.
5. Register the hooks. Antigravity must use the documented grouped form:

```json
"server-lane-guard": {
  "PreToolUse": [
    {
      "matcher": "run_command|write_file|edit_file",
      "hooks": [
        {
          "type": "command",
          "command": "/usr/bin/python3 -I -S <home>/.gemini/antigravity/hooks/server-lane-guard.py",
          "timeout": 10
        }
      ]
    }
  ]
}
```

6. Run each suite with `/usr/bin/python3 -I -S <suite>`. Hooks load per session: start a fresh session for a live check.

## Behavior notes

- Any failure inside an adapter allows the call (a broken install cannot lock sessions out). A classification the shared guard cannot make is a deny.
- The Antigravity deny is `{"decision": "deny", "reason": ...}`. Allow is `{}`.
- The separate `lane-guard` entry in the Antigravity `hooks.json` (the temp-checkout guard, `lane-guard-hook --format antigravity`) was changed from a flat entry to the grouped form on 2026-12-02. That tool's antigravity payload fields are still marked unverified in its own source.

## Verification

The server suites passed when the files were copied (Antigravity 34 of 34). CI does not run these suites, because they need the host layout (`/home/jay/Code`, lanes folder). They are versioned for reproducibility, not wired into CI.
