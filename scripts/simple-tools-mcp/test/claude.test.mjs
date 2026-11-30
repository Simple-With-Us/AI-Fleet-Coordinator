import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { loadConfig, KNOWN_SEATS, SEAT_SECRETS, SEAT_LABELS, WAKE_SECRETS } from "../src/config.js";
import { clientBoundToSeat, preGateAuthorize } from "../src/policy.js";
import { HostedTools, seatProblem } from "../src/hosted-tools.js";
import { LINEAR_SEATS } from "../src/linear.js";
import { ROOT, testEnv, wranglerConfig, authorizeParams, CHATGPT_CLIENT, CHATGPT_REDIRECT } from "./helpers.mjs";

const REDIRECT = "https://claude.ai/api/mcp/auth_callback";
const CLIENT = "AbCdEf1234567890";
const cfg = loadConfig(testEnv({ HOSTED_SEATS: "JET,CLAUDE" }));
const client = { clientId: CLIENT, clientName: "Claude (manual form, CLAUDE)" };

test("hosted CLAUDE has an independent bot mapping and exact hosted callback", () => {
  const prod = loadConfig(wranglerConfig().vars);
  assert.ok(prod.hostedSeats.includes("CLAUDE"));
  assert.equal(prod.botEmails.CLAUDE, "claude-bot@simplewithus.zulipchat.com");
  assert.deepEqual(SEAT_SECRETS.CLAUDE, { key: "ZULIP_CLAUDE_API_KEY", email: "ZULIP_CLAUDE_EMAIL", infisical: { name: "CLAUDE_ZULIP_KEY", path: "/zulip" } });
  assert.equal(SEAT_LABELS.CLAUDE, "Claude");
  assert.deepEqual([...prod.seats.CLAUDE.redirectUris], [REDIRECT]);
  assert.deepEqual([...prod.seats.CLAUDE.cimdClientIds], []);
  // the Claude callback is shared by CLAUDE and DUET, so it has no single owner
  assert.equal(prod.redirectOwner.has(REDIRECT), false);
  // The ChatGPT callback is shared by the JET / JET-CHAT / CODEX cohort, so
  // it has no single owner;  JET's CIMD document stays JET's alone.
  assert.equal(prod.redirectOwner.has(CHATGPT_REDIRECT), false);
  assert.deepEqual([...prod.redirectSeats.get(CHATGPT_REDIRECT)], ["JET", "JET-CHAT", "CODEX"]);
  assert.equal(prod.cimdOwner.get(CHATGPT_CLIENT), "JET");
  assert.equal(prod.redirectOwner.get("https://www.cursor.com/agents/mcp/oauth/callback"), "CURSOR");
  assert.ok(!("CLAUDE" in WAKE_SECRETS));
  assert.ok(LINEAR_SEATS.includes("CLAUDE"));
  const installer = readFileSync(path.join(ROOT, "install_seat_key.py"), "utf8");
  assert.match(installer, /"CLAUDE": \("ZULIP_CLAUDE", "ZULIP_CLAUDE_API_KEY", "ZULIP_CLAUDE_EMAIL"\)/);
});

test("CLAUDE public manual client and JET clients cannot cross-bind", () => {
  assert.equal(clientBoundToSeat(client, "CLAUDE", REDIRECT, cfg), true);
  assert.equal(clientBoundToSeat(client, "JET", CHATGPT_REDIRECT, cfg), false);
  const cursor = { clientId: "CuRsOr1234567890", clientName: "Cursor Cloud (manual form, CURSOR)" };
  assert.equal(clientBoundToSeat(cursor, "CLAUDE", REDIRECT, cfg), false);
  assert.equal(clientBoundToSeat(client, "CURSOR", "https://www.cursor.com/agents/mcp/oauth/callback", cfg), false);
  const jet = { clientId: "ZyXwVu9876543210", clientName: "ChatGPT (manual form, JET)" };
  assert.equal(clientBoundToSeat(jet, "CLAUDE", REDIRECT, cfg), false);
  const cimd = { clientId: CHATGPT_CLIENT, clientName: "Claude (manual form, CLAUDE)" };
  assert.equal(clientBoundToSeat(cimd, "CLAUDE", REDIRECT, cfg), false);
  const pre = preGateAuthorize(authorizeParams({ client_id: CLIENT, redirect_uri: REDIRECT }), cfg);
  assert.equal(pre.ok, true);
  assert.equal(pre.seat, "CLAUDE");
  assert.equal(preGateAuthorize(authorizeParams({ client_id: CHATGPT_CLIENT, redirect_uri: REDIRECT }), cfg).ok, false);
});

test("Claude callback lookalikes, native callbacks, unlisted CIMD and missing/plain PKCE fail closed", () => {
  for (const redirect_uri of [REDIRECT + "/", REDIRECT + "?x=1", REDIRECT + "#x", "https://claude.ai.evil.example/api/mcp/auth_callback", "https://claude.ai:444/api/mcp/auth_callback", "http://localhost:3118/callback", "http://127.0.0.1:3118/callback"]) {
    assert.equal(preGateAuthorize(authorizeParams({ client_id: CLIENT, redirect_uri }), cfg).ok, false, redirect_uri);
  }
  for (const over of [{ code_challenge: undefined }, { code_challenge_method: "plain" }, { client_id: "https://claude.ai/unverified/client.json" }]) {
    assert.equal(preGateAuthorize(authorizeParams({ client_id: CLIENT, redirect_uri: REDIRECT, ...over }), cfg).ok, false);
  }
});

test("CLAUDE accepts only its own member or admin bot, never JET or an owner", () => {
  const expected = { seat: "CLAUDE", email: "claude-bot@simplewithus.zulipchat.com" };
  const me = { email: expected.email, full_name: "Claude", is_bot: true, role: 400, is_admin: false, is_owner: false };
  assert.equal(seatProblem(me, expected), null);
  assert.equal(seatProblem({ ...me, role: 200, is_admin: true }, expected), null);
  for (const override of [{ email: "openai-dot-bot@simplewithus.zulipchat.com", full_name: "Jet" }, { role: 100, is_owner: true }, { is_bot: false }]) {
    assert.ok(seatProblem({ ...me, ...override }, expected));
  }
});

test("unprovisioned CLAUDE key fails closed for identity and writes", async () => {
  const tools = new HostedTools({
    seat: "CLAUDE", scopes: ["zulip:read", "zulip:write"], clientId: CLIENT,
    grantRef: "abc123", paused: false, config: cfg, zulip: null, key: "",
    gate: { auditCall: async () => {} }, log: () => {},
  });
  for (const [name, args] of [["whoami", {}], ["zulip_post", { topic: "sandbox", text: "probe" }]]) {
    const result = await tools.call(name, args);
    assert.equal(result.isError, true);
    assert.equal(result._meta["simple-tools/error"].code, "not_authorized");
    assert.match(result._meta["simple-tools/error"].message, /No Zulip key is installed for CLAUDE/);
    assert.equal(result.structuredContent, undefined);
  }
});

test("CLAUDE canonical email is required; other seats keep their existing binding names", () => {
  assert.throws(() => loadConfig(testEnv({ HOSTED_SEATS: "CLAUDE", ZULIP_CLAUDE_EMAIL: "", ZULIP_EMAIL_CLAUDE: "claude-bot@simplewithus.zulipchat.com" })), /ZULIP_CLAUDE_EMAIL/);
  assert.deepEqual(Object.fromEntries(Object.entries(SEAT_SECRETS).filter(([seat]) => seat !== "CLAUDE")), {
    CURSOR: { key: "ZULIP_KEY_CURSOR", email: "ZULIP_EMAIL_CURSOR", infisical: { name: "CURSOR_ZULIP_KEY", path: "/zulip" } },
    JET: { key: "ZULIP_KEY_JET", email: "ZULIP_EMAIL_JET", infisical: { name: "JET_ZULIP_KEY", path: "/zulip" } },
    "JET-CHAT": { key: "ZULIP_KEY_JET_CHAT", email: "ZULIP_EMAIL_JET_CHAT", infisical: { name: "JET_ZULIP_KEY", path: "/zulip" } },
    "GROK-WEB": { key: "ZULIP_KEY_GROK_WEB", email: "ZULIP_EMAIL_GROK_WEB", infisical: { name: "GROK_WEB_ZULIP_KEY", path: "/zulip" } },
    ECHO: { key: "ZULIP_KEY_ECHO", email: "ZULIP_EMAIL_ECHO", infisical: { name: "ECHO_ZULIP_KEY", path: "/zulip" } },
    WISE: { key: "ZULIP_KEY_WISE", email: "ZULIP_EMAIL_WISE", infisical: { name: "WISE_ZULIP_KEY", path: "/zulip" } },
    MA: { key: "ZULIP_KEY_MA", email: "ZULIP_EMAIL_MA", infisical: { name: "MA_ZULIP_KEY", path: "/zulip" } },
    CODEX: { key: "ZULIP_KEY_CODEX", email: "ZULIP_EMAIL_CODEX", infisical: { name: "CODEX_ZULIP_KEY", path: "/zulip" } },
    DUET: { key: "ZULIP_KEY_DUET", email: "ZULIP_EMAIL_DUET", infisical: { name: "DUET_ZULIP_KEY", path: "/zulip" } },
  });
});

test("DUET shares the Claude callback with CLAUDE through its own tagged manual client", () => {
  const prod = loadConfig(wranglerConfig().vars);
  assert.ok(prod.hostedSeats.includes("DUET"));
  assert.equal(prod.botEmails.DUET, "duet-bot@simplewithus.zulipchat.com");
  assert.deepEqual([...prod.redirectSeats.get(REDIRECT)], ["CLAUDE", "DUET"]);
  assert.equal(prod.redirectOwner.has(REDIRECT), false);
  assert.deepEqual([...prod.seats.DUET.cimdClientIds], []);
  const duetCfg = loadConfig(testEnv({ HOSTED_SEATS: "CLAUDE,DUET", ZULIP_EMAIL_DUET: "duet-bot@simplewithus.zulipchat.com", SEATS: { CLAUDE: { redirect_uris: [REDIRECT], cimd_client_ids: [] }, DUET: { redirect_uris: [REDIRECT], cimd_client_ids: [] } } }));
  const duet = { clientId: "DuEtCl1234567890", clientName: "Claude (manual form, DUET)" };
  assert.equal(clientBoundToSeat(duet, "DUET", REDIRECT, duetCfg), true);
  assert.equal(clientBoundToSeat(duet, "CLAUDE", REDIRECT, duetCfg), false);
  assert.equal(clientBoundToSeat(client, "DUET", REDIRECT, duetCfg), false);
  // an untagged hand client is refused on the shared callback
  assert.equal(clientBoundToSeat({ clientId: "UnTaGgEd123456789", clientName: "Claude" }, "DUET", REDIRECT, duetCfg), false);
  // no other seat may share the Claude callback
  assert.throws(() => loadConfig(testEnv({ SEATS: { CLAUDE: { redirect_uris: [REDIRECT], cimd_client_ids: [] }, JET: { redirect_uris: [REDIRECT], cimd_client_ids: [] } } })), /two seats/);
});
