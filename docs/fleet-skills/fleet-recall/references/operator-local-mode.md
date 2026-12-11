# Fleet Recall: Operator Local Mode

This is operator material for the `fleet-recall` skill.  A seat on the hosted route needs none of it: see
`docs/fleet-skills/fleet-recall/SKILL.md` for the route every seat uses.  Everything here runs only where a local
corpus is configured (`QDRANT_URL` set, with the operator's own scoped Infisical binding for the recall keys), except
the Claude Code hooks, which any Claude Code install may use, and `recall eval --offline`, which needs no corpus.

## Duplicate Guard (Local Mode Only)

`recall contribute` and the local MCP `recall_contribute` embed the candidate first and look for an existing agent
contribution scoring >= 0.92 cosine.  On a hit the CLI prints `similar lesson already exists: <doc_id> (score 0.95) —
use --force to add anyway` and exits 1; the local MCP tool returns `{"status": "duplicate", "existing": {...}}` and
stores nothing.  Pass `--force` / `force: true` only when the new text really adds something (a corrected number, a
changed ruling); otherwise open the existing doc_id and leave it.  The hosted route has no such guard: its MCP tool
has no `force` argument, and the CLI refuses `--force` in remote mode.

## Weekly Digest

`recall digest [--days 7] [--app X] [--json]` lists the agent contributions of the window grouped by app, then
category, one line per lesson (date, seat, title or first line, doc_id, url).  It runs only on the local route.  The
Sunday Oracle routine pastes it into its health note and the owner reads it in Apple Notes; use `--app` to scope a
per-app closeout.

## Local Doctor

`recall doctor --local [--json]` is the operator's local-mode pass (also the default when `QDRANT_URL` is set):
Infisical token file (mode 600, never the value), scoped read of the recall keys, TEI embedder, Qdrant reachability and
point count, Mac mirror `.complete` age when `FLEET_RAG_MIRROR` is set, nightly `last.json` when the server job is
configured, install completeness (`linear-board/`, `simple_tools/secretscan.py`), and `ingest.lock` when the exclusive
flock is still held and the pid is not running.  Rows the host does not need are SKIP; any FAIL exits 1.

## Platform Parity

`recall doctor --platforms [--box] [--json]` prints an OK/WARN/FAIL table: `fleet-recall` registered in every platform
config (Claude, Cursor, Gemini, Codex, Grok, grok-acp), the skill copied to each skills dir, the Claude Code hooks
installed, both BotFleet routines present, the last ingest younger than 30 h with `ok=true`, and the Qdrant sentinel
age; `--box` adds the server health rows over ssh.  Only file names, route names, ages, and booleans are printed.  Exit
1 on any FAIL.

## Tailscale Fallback (Mac Only)

Agents on the hosted route are unaffected by Tailscale.  An operator running a local corpus (`QDRANT_URL` set) falls
back to the public twin (hostname in `docs/RECALL-ACCESS-CHECK.md`) automatically when Tailscale is down on that Mac,
but `recall ingest`, `recall eval`, and the `doctor --platforms` sentinel row need the direct Qdrant/TEI path -- there is
no public route for ingest and the public twin drops the rerank/per_doc knobs eval needs.  Those three fail fast with
one actionable line instead of a multi-minute retry storm.  Fix it with `tailscale login`, or run `recall-tunnel up`
then `eval "$(recall-tunnel env)"` to forward Qdrant/TEI over SSH to the server and try the direct path first
regardless of Tailscale's status.

## Retrieval-Quality Eval

`recall eval --retrieval` scores `scripts/fleet_rag/retrieval_golden.json` against the live collection at recall@1,
recall@5, recall@10 and MRR.  `recall eval --offline` builds a small BM25 index from the repo files those queries name,
so CI can run it with no Qdrant credentials.  Save two JSON reports and pass them to `recall eval --compare BEFORE.json
AFTER.json` to see what a chunking or filter change did.  The weekly `recall eval` on `golden.jsonl` is unchanged.

## Claude Code Hooks (Claude Code Only)

`bash scripts/install-fleet-rag.sh --hooks` copies two hooks into `~/.claude/hooks/` and appends one entry each to
`hooks.SessionStart` and `hooks.Stop` in `~/.claude/settings.json` (existing entries untouched, backup first,
idempotent, `--uninstall` removes only ours).  SessionStart adds one line of context (`fleet recall corpus N points;
search before re-deriving, contribute at closeout`) from a cached count in well under a second.  Stop scans the
transcript once: a session with 25+ tool uses and no recorded contribution is nudged once to consider a useful lesson,
search for duplicates, and contribute only if appropriate; otherwise finish by saying `no lesson` (the two-word
acknowledgment the Stop hook accepts) and add nothing else.  A per-session marker under
`~/apps/fleet-rag/state/hook-nudged/` prevents repeats and `FLEET_RECALL_HOOKS=0` disables both hooks.
