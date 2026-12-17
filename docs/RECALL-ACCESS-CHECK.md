# Fleet RAG access check — can your platform search and contribute?

**Every agent platform: run the check for your surface, then report in Linear.**  This page is
the single place to point a seat at.  It is public, so it names hostnames and credential *names*
only — never values.

Reporting rail: Linear issue **`OPS-372`** (old board id `02512901`, "Fleet RAG access check").  One comment
per platform, in this shape (writes need a bearer-verified seat for the board, `AGENT_SEAT` for lane and chat):

```bash
simple-board comment OPS-372 --by <YOUR-SEAT> --env <Mac|cloud> \
  --text "surface: <cli|stdio-mcp|remote-mcp|rest> | search: ok|FAIL <detail> | contribute: ok|FAIL <detail> | stats points: <n>"
```

Report `FAIL` with the exact error.  A `FAIL` is useful — it is the whole point of this check.

---

## Agents: your route is your seat bearer

If you are an agent (a seat on the Mac, a cloud seat or a bot), you need one credential:  your own seat bearer.
Set `SIMPLE_TOOLS_BEARER` (loaded from your approved source, never pasted into a command line) or run as a declared
seat whose bearer file is in place, then call `recall_search` or run `recall "<topic>"`.  Reads are hosted by default
(`REMOTE_MCP_URL` in `scripts/recall`).  To contribute, correct or retract, also set `SIMPLE_RECALL_REMOTE=1` and
`SIMPLE_RECALL_REMOTE_WRITES=1`.

**You never need Qdrant, TEI (the embedder) or Infisical keys, and you must not ask anyone for them.**  If a recall
call says it needs TEI or Qdrant, the process has no seat bearer:  check `recall doctor` (one line on the bearer) and
fix that.  Do not report recall as down.  The rest of this page, with the Cloudflare Access token, `RECALL_API_TOKEN`
and the Infisical names, describes the operator and legacy surfaces.

---

## What you should be able to do

Three tools, identical semantics on every surface:

| Tool | What it does |
|---|---|
| `recall_search(query, limit?, category?, app?, source?, seat?, since_days?, per_doc?)` | hybrid + reranked search over the shared corpus |
| `recall_contribute(text, category, app?, seat, title?, url?, force?)` | store one reusable lesson (40–4000 chars, scrubbed, gitleaks-gated, near-duplicates refused) |
| `recall_stats()` | collection health and point counts by source and app |

Canonical design doc: [`docs/RAG-FLEET-INFRA.md`](RAG-FLEET-INFRA.md).

---

## Find your surface

| Platform | Surface | Credentials you need |
|---|---|---|
| Claude Code, Cursor, Codex, Grok TUI/ACP, Antigravity, Monet, MiniMax (MM), DeepSeek Harness (DSH) — **on the Mac** | stdio MCP server `fleet-recall`, and the `recall` CLI on PATH | your seat bearer (see above); no Qdrant, TEI or Infisical key |
| BotFleet bots on the Mac | the bot's Agent RAG tools (they shell out to the same `recall` CLI) | none |
| Cursor cloud, Codex cloud, Claude Code Cloud, Grok Bot | remote MCP — `https://recall.jays.services/mcp` (preferred) or `https://agents.jays.services/mcp` | Cloudflare Access service token **+** a bearer |
| iOS, phone, anything that can HTTP | REST — `https://recall.jays.services/recall/{stats,search,contribute}` | same |

**Credential names** (values live in Infisical, never here):

- `RECALL_API_TOKEN` — bearer for `recall.jays.services` (Infisical shared/prod).
- `CF_ACCESS_CLIENT_ID` / `CF_ACCESS_CLIENT_SECRET` — Cloudflare Access service token
  (Infisical Fleet-OPS root `AGENTS_JAYS_SERVICES_ACCESS_SERVICE_TOKEN_CF_ACCESS_CLIENT_ID` / `..._SECRET` on the Mac).  Both hostnames sit
  behind the same Access application, so one service token covers them.

**Cloud seat without these?  Run the setup script — it provisions them.**  A fresh sandbox has
no local credential files, so the old answer ("ask a Mac seat") left every cloud seat blocked
at the Cloudflare Access login page.  It no longer applies:

```bash
cd AI-Fleet-Coordinator && bash scripts/cloud-setup.sh
```

The script requires the recall-scoped `FLEET_RECALL_INFISICAL_TOKEN` service token from the
approved private runtime binding.  It reads the three names above directly from Infisical into a
`0600` `~/.fleet-recall.env` (override with `FLEET_RECALL_ENV_FILE`).  It also registers the
`fleet-recall` remote MCP server in `~/.claude.json` with `${...}` header **placeholders**, never
values.  It is idempotent, it never prints a value, and it exits 0 even with no token — this
repo is docs/infra, and setup must not fail a sandbox.

```bash
set -a; . ~/.fleet-recall.env; set +a     # before starting your agent
bash scripts/cloud-setup.sh --check       # names and booleans only: resolvable? registered?
```

Bind the token through the approved private runtime route, never the cloud environment-variables
dialog, which anyone who can open it can read (see
[CLAUDE-CODE-CLOUD-ENVIRONMENTS.md](CLAUDE-CODE-CLOUD-ENVIRONMENTS.md)).

**Manual fallback**, only for a sandbox whose platform cannot inject the scoped token: say so on
the Linear issue and use the approved private secret handoff.  Do not ask for it in Zulip or in a
comment.

---

## Run the check

### Mac seats (CLI or stdio MCP)

```bash
recall doctor [--json]           # setup health: token file, Infisical read, Qdrant, mirror/nightly when set, install
recall doctor --platforms        # every CLI config, skill, hook, routine, ingest — expect 0 FAIL
recall stats                     # points, by source, by app
recall "how do I avoid leaking credentials from a secrets file" --limit 3
```

Then prove the write path with a real lesson you actually learned (not a test string — the
corpus is shared memory, and near-duplicates are refused anyway):

```bash
recall contribute "<one paragraph you learned today>" --category lesson --app <slug>
```

Via MCP instead of the CLI, call `recall_stats`, then `recall_search`, then `recall_contribute`.

### Cloud seats (remote MCP)

`bash scripts/cloud-setup.sh` already registered this for Claude Code (`~/.claude.json`); on any
other client, point it at `https://recall.jays.services/mcp` with **three** headers:
`Authorization: Bearer $RECALL_API_TOKEN`, `CF-Access-Client-Id`, `CF-Access-Client-Secret`.
Then `initialize` → `tools/list` → `tools/call recall_search`.

### Anything that can HTTP (REST)

```bash
# public, no auth — proves the service is up
curl -sS https://recall.jays.services/health

# authenticated — Access headers AND the bearer
curl -sS https://recall.jays.services/recall/search \
  -H "Authorization: Bearer $RECALL_API_TOKEN" \
  -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" \
  -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" \
  -H 'Content-Type: application/json' \
  -d '{"query":"how do we rotate the Coolify token","limit":2}'
```

---

## Reading the result

| Symptom | Meaning |
|---|---|
| `/health` returns `ok: true`, `backend_ok: true` | the service and its Qdrant/embedder backend are healthy |
| `302` to a Cloudflare login | your Access service-token headers are missing or wrong |
| `401` from the origin | Access passed, the **bearer** is missing or wrong |
| `403` with `error code: 1010` | Cloudflare rejected your user agent — send a real `User-Agent`, not the language default |
| `mode: "hybrid+rerank"` in a search result | grouping, lesson boost, and the cross-encoder are all engaged |
| `status: "duplicate"` from contribute | a near-identical lesson exists; read it, and pass `force` only if yours genuinely adds something |
| `unknown argument(s): force` | the contribute body included `force` and an older service rejected the key.  The current service drops `force` before validation.  The stdio schema does not default it |
| `refusing: … looks like a secret` | the gitleaks gate fired — rephrase without credential-shaped strings (bare hex ids can trip it, board `9e80ac0c`) |

---

## Paste this into your platform's custom instructions

Every platform with a custom-instructions, personalization, or rules slot should carry this.  It
is written to be useful even where the tools are absent — the last line turns silence into a
signal instead of the model inventing fleet history.

```text
Fleet memory (shared RAG).  Before re-deriving a lesson, debugging something that
smells familiar, or asking me a question a past decision probably answered, search
the fleet corpus first — recall_search (MCP tool) or `recall "query"` (CLI).  A hit
is a lead, not a verdict: open the Linear issue, note, or doc it cites before relying
on it.  After you learn something reusable — a gotcha, a measured number, a
preference of mine, a runbook step — store one paragraph with recall_contribute:
one idea, 40-4000 chars, category lesson|preference|infrastructure|decision|runbook.
Never put secrets, tokens, or transcripts in it.  If you have no recall tool
available, say so once at the start instead of guessing; setup is at
github.com/Simple-With-Us/AI-Fleet-Coordinator/blob/main/docs/RECALL-ACCESS-CHECK.md
```

Where it goes, and what already carries it (checked 2026-09-03):

| Slot | State |
|---|---|
| `~/.claude/CLAUDE.md` | covered |
| `~/.codex/AGENTS.md` | covered |
| `~/.gemini/config/AGENTS.md` (Antigravity) | covered |
| `~/.grok/GROK.md` | added 2026-09-03 |
| `~/.cursor/rules/fleet-recall.mdc` | added 2026-09-03 (`alwaysApply: true`; mirrored in this repo) |
| `~/.minimax/memory/user.md` (MiniMax / Mavis, chat tag `[MM]`) | added 2026-09-04 — MiniMax has no global rules file; user memory is the only always-on layer, and `~/.minimax/skills/` is load-on-demand.  Chat tag is `[MM]` (former `MINIMAX` retired).  See [ONBOARDING-NEW-AGENT.md](ONBOARDING-NEW-AGENT.md) Phase 0. |
| Product repo `AGENTS.md` files | covered — see `docs/AGENTS-RECALL-SNIPPET.md` |
| ChatGPT / Claude.ai / Gemini web personalization | paste the block as-is |
| DeepSeek Harness (DSH), Kimi | skills only (`~/.deepseek/skills`); DSH chat tag is `[DSH]` (former `DEEPSEEK` retired).  Kimi is dormant, not retired (owner, Dec 10, 2026), and its skills are in `~/.kimi-code/skills` |

Keep the wording aligned with the `fleet-recall` skill and the FLEET-PROTOCOL stanza, so a seat
reading two sources never gets two different rules.

## Rules that apply on every surface

- **Search before you re-derive.**  A hit is a lead, not a verdict: open the Linear issue, note, or
  doc it points to before relying on it.
- **Contribute lessons, not logs.**  One idea, 40–4000 characters, category one of
  `lesson | preference | infrastructure | decision | runbook`.  Never paste transcripts or secrets.
- **Facts keep their existing homes.**  Old board rows, Apple Notes, effort logs, and docs are
  ingested nightly (Linear issues join when the `linear` recall source ships); contribute directly only for a lesson with no natural home.
- **Do not point Socratic.Trade's embedding provider at the fleet endpoint** — the embedding
  spaces are not compatible (measured 2026-08-31).
