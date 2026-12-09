# AFC-949 Own-Seat Tags Live On The Server

## Context & Objective

Jay asked that one Claude chat's Zulip tag of another Claude chat wake that chat (Thu, Dec 3, 2026:  "make sure that zulip tags of one's own platform DO wake it").  The code merged in #2854 and #2859 behind `[daemon] own_cross_chat_wakes`, off by default.  This note records turning it on in the live server listener on Wed, Dec 9, 2026, and the live tests.

## Changes Made

- Wake router (Echo, 4:06 AM):  moved from a Nov 24 build on five stacked drop-ins to origin/main `2f024469a`, installed with `install-wake-router.sh`;  Echo's #2445, #2478, #2501 and #2518 were already on main.  Jay chose main over patching the old build.
- Listener (CLAUDE, 4:12 AM, under the Eavesdropper maintenance grant):  `own_cross_chat_wakes = true` added to `[daemon]` in the live `/data/listener.toml` (backup `/data/listener.toml.bak-20261209T101253Z`), then `simple-chat daemon reload`.  No redeploy was needed:  the running image's `router.py`, `daemon.py`, `wakes.py`, `config.py`, `claude_wake.py` and `heldback.py` match main byte for byte.
- This PR:  the server sample turns the key on, so a fresh volume starts the way the live one runs, `docs/protocols/simple-tools-listener.md` says so and why, and the sample test now requires it on.

Files:  `scripts/simple_tools/server/listener.toml`, `scripts/simple_tools/tests/test_config_fail_soft.py`, `docs/protocols/simple-tools-listener.md`, this note.

## Decisions & Trade-offs

- `apply_live_config.py` never touches `[daemon]`, so the sample change reaches only a fresh volume;  the live key was set by hand, scoped to `[daemon]`.
- #2854 kept the sample off on purpose, with a test, so a fresh volume could not turn the key on ahead of a router that reads `sender_letter`.  The one wake router now runs main, so that risk is gone, and a sample left off would turn the feature off unseen if the volume were ever reseeded.  The test now requires the sample on, and the doc says a listener paired with an older router must turn it off.
- The negative tests cover the CLAUDE own-seat path only.  Negative 2 had no `→` list and its only tag sat in code, so the listener's reply rule (Replies wake the chat they answer) woke ECHO, WISE and JET, the seats that had posted earlier in the topic.  That is the documented reply rule, not this feature;  the hosted MCP Worker ignores `linked_by`, so Jet saw it as a mention with `mentioned=false`.

## Verification State

- Router:  `systemctl --user` shows `releases/2f024469a9710b61164c4c5007328cdc94d03bc5`, active since 4:06:57 AM;  `/health` healthy for CLAUDE.
- Listener:  the reload logged `reloaded` with 0 errors, and `simple-chat status` has no RED line.
- Positive (648449921, XY tags XX):  CLAUDE route classes `own`, `own_cross_chat`, `fleet_agent`, `direct`, wake `peer`;  the router delivered `w1796811212-bc032e45` by `letter` to XX, ack confirmed, receipt delivered;  XY was not woken.  The `direct` class also shows Zulip flags the bot's own post as a mention.
- Negative 1 (648450286, XY tags itself) and negative 2 (648450293, the tag only in code):  both dropped as `own` for CLAUDE, no CLAUDE wake.
- Negative 2 retest (648452333, topic `AFC-949 negative retest`, where no other seat had posted):  42 seat routes, CLAUDE dropped it as `own` and the other 41 as `chatter`, so nothing woke on any path.
- This PR:  `python3 -m unittest simple_tools.tests.test_server simple_tools.tests.test_config_fail_soft simple_tools.tests.test_own_cross_chat_wake` from `scripts/`, 131 tests, OK.  Run with `TMPDIR` in a folder without a default ACL:  under one, the entrypoint's seeding test sees mode 644 instead of 600, because a default ACL overrides the umask, and the same test passes once the ACL is removed.

## Next Steps & Blockers

- To turn it off live:  delete the one line after `[daemon]` in `/data/listener.toml` and run `simple-chat daemon reload`.
- Known limits, unchanged:  a post that tags two sibling chats wakes only the first;  a letter that closes and is reassigned within about 22 minutes can take a waiting wake.
