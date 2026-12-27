// Per-call identity for every hosted grant (AFC-331, docs/protocols/per-call-identity.md sections 2-4).
//
// The verified credential assigns exactly one acting seat. A caller's identity
// argument is an assertion of that assignment, never permission to select another
// seat, including legacy CURSOR/GROK-WEB shared identities or GB bots.
// Every tool family passes through the same server-side allow-set check. Existing
// admin provisioning endpoints remain separate from acting as another agent.
//
// GB_IDENTITIES is read from scripts/simple_tools/mcp/gb-identities.json, the one list the stdio
// server reads too.  No other list of bots exists, here or anywhere.  It comes through
// infisical-manifest.js, which checks the table's shape once:  a malformed table enables no
// bot (an empty list and one logged event) instead of failing this module's load, which
// would stop the whole Worker (kody 4367022121).
import { GB_ENABLED_IDENTITIES } from "./infisical-manifest.js";
import RENAMED from "../../simple_tools/mcp/renamed-tools.json" with { type: "json" };
import { HOSTED_TOOL_LIST, HOSTED_TOOLS_BY_NAME, HOSTED_READ_TOOLS, HOSTED_WRITE_TOOLS, UnknownTool } from "./hosted-tools.js";
import { withToolHints } from "./tool-hints.js";
import { resolveSecret, infisicalMode } from "./infisical.js";
import { ToolError, errorResult, okResult, scanSecret, schemaProblem } from "./contract.js";
import { EVENTS_ONLY_SEATS, SHARED_IDENTITY_SEATS, SHARED_CLAUDE_SEATS } from "./config.js";
import { IDENTITIES_SPEC, GUIDE_SPEC } from "./zulip-tool-specs.js";
import { guideResult, GuideArgs, GUIDE_URL } from "./guide.js";
import { canonicalSeatName } from "./identity-aliases.js";
import { parseArgs } from "./args.js";
import { z } from "zod";
import { GUIDE_TEXT } from "./guide-body.js";

const GuideCall = GuideArgs.extend({ identity: z.unknown().optional() });
const CatalogCall = z.strictObject({ identity: z.unknown().optional(), cursor: z.string().max(24).optional() });

export const GB_IDENTITIES = GB_ENABLED_IDENTITIES;
const GB_SET = new Set(GB_IDENTITIES);
export const GB_CREDENTIAL_BUNDLE = "GB_IDENTITY_CREDENTIALS";
export const GB_CREDENTIAL_BUNDLE_MAX_BYTES = 5 * 1024;
export const RENAMED_TOOLS = Object.freeze({ ...RENAMED.renamed });
export { SHARED_IDENTITY_SEATS };

/** The identities a grant for `seat` may act as:  its own seat first. */
export function allowedIdentities(seat) {
  // CLAUDE and DUET are two Claude.ai apps that must share ONE connector (Claude.ai refuses a
  // second connector with the same server URL), so a grant for either may act as either.  Nothing
  // else joins them:  no other seat and no GB bot.
  if (SHARED_CLAUDE_SEATS.includes(seat)) return Object.freeze([seat, ...SHARED_CLAUDE_SEATS.filter((peer) => peer !== seat && !EVENTS_ONLY_SEATS.includes(peer))]);
  return Object.freeze([seat]);
}

/**
 * A caller's identity argument as a canonical name (trimmed, upper case, _ as -, published aliases resolved as the
 * stdio server does:  INSTINCT is WISE, MUSE-ASSIST is MA, GROK-BUILD is GROK), or null.  The grant's allowed set is
 * checked against the resolved name.
 */
export function canonicalIdentity(raw) {
  if (typeof raw !== "string") return null;
  const name = canonicalSeatName(raw.trim().replaceAll("_", "-"));
  return /^[A-Z0-9][A-Z0-9-]{0,31}$/.test(name) ? name : null;
}

export function delegatedNames(identity) {
  if (!GB_SET.has(identity)) return null;
  const role = identity.slice(3).replaceAll("-", "_");
  return Object.freeze({
    zulipKey: `ZULIP_GB_${role}_API_KEY`,
    zulipEmail: `ZULIP_GB_${role}_EMAIL`,
    linearClientId: `LINEAR_GB_${role}_CLIENT_ID`,
    linearClientSecret: `LINEAR_GB_${role}_CLIENT_SECRET`,
  });
}

function completeRole(identity, fields) {
  if (!Array.isArray(fields) || fields.length !== 4 || fields.some((value) => typeof value !== "string" || !value.trim())) return null;
  const [email, zulipKey, linearClientId, linearClientSecret] = fields.map((value) => value.trim());
  const expectedEmail = `${identity.slice(3).toLowerCase()}-grok-bot@simplewithus.zulipchat.com`;
  if (email.toLowerCase() !== expectedEmail) return null;
  return Object.freeze({ email: expectedEmail, zulipKey, linearClientId, linearClientSecret });
}

/**
 * Parse once for this authenticated request.  The encrypted Worker secret is
 * {"v":1,"r":{"GB-ROLE":[email,zulipKey,linearClientId,linearClientSecret]}}.
 * A present but invalid bundle never falls back to legacy bindings.  Legacy
 * rows are accepted only when all four fields belong to the same fixed role.
 */
export function loadDelegatedCredentials(env) {
  const roles = new Map();
  const raw = env?.[GB_CREDENTIAL_BUNDLE];
  if (raw !== undefined && raw !== null) {
    try {
      if (typeof raw !== "string" || new TextEncoder().encode(raw).byteLength > GB_CREDENTIAL_BUNDLE_MAX_BYTES) throw new Error("invalid bundle");
      const bundle = JSON.parse(raw);
      if (bundle?.v !== 1 || !bundle.r || typeof bundle.r !== "object" || Array.isArray(bundle.r)
        || Object.keys(bundle.r).length !== GB_IDENTITIES.length) throw new Error("invalid bundle");
      for (const identity of GB_IDENTITIES) {
        const role = completeRole(identity, bundle.r[identity]);
        if (!role) throw new Error("invalid role");
        roles.set(identity, role);
      }
      return { source: "bundle", valid: true, roles };
    } catch {
      // Never include parsing errors or values in diagnostics.
      return { source: "bundle", valid: false, roles: new Map() };
    }
  }
  for (const identity of GB_IDENTITIES) {
    const names = delegatedNames(identity);
    const row = completeRole(identity, [env?.[names.zulipEmail], env?.[names.zulipKey], env?.[names.linearClientId], env?.[names.linearClientSecret]]);
    if (row) roles.set(identity, row);
  }
  return { source: "legacy", valid: true, roles };
}

/**
 * The GB credential set with Infisical resolution (paths /zulip + /linear).
 * Off mode is exactly loadDelegatedCredentials(env).  Every field of every
 * enabled bot is declared in INFISICAL_EXPECT:  in required mode a
 * missing declared field throws visibly instead of silently dropping a
 * configured bot.  In fallback each field's read falls back to its
 * legacy per-field env binding (observable in logs + stats);  when NO field
 * resolves at all the family falls back to the env bundle/legacy rows as a
 * whole, so a bundle-configured deployment is never silently emptied.  A
 * partial resolution in fallback keeps the bundle row of every bot the
 * Infisical path could not assemble completely (kody 4365622415).
 * completeRole validates every assembled row exactly as for the bundle.
 */
export async function resolveDelegatedCredentials(env) {
  const mode = infisicalMode(env);
  if (mode === "off") return loadDelegatedCredentials(env);
  const roles = new Map();
  let resolvedAny = false;
  await Promise.all(GB_IDENTITIES.map(async (identity) => {
    const names = delegatedNames(identity);
    const [zulipEmail, zulipKey, linearClientId, linearClientSecret] = await Promise.all([
      resolveSecret(env, { name: names.zulipEmail, path: "/zulip", envName: names.zulipEmail, optional: true }),
      resolveSecret(env, { name: names.zulipKey, path: "/zulip", envName: names.zulipKey, optional: true }),
      resolveSecret(env, { name: names.linearClientId, path: "/linear", envName: names.linearClientId, optional: true }),
      resolveSecret(env, { name: names.linearClientSecret, path: "/linear", envName: names.linearClientSecret, optional: true }),
    ]);
    if (zulipEmail || zulipKey || linearClientId || linearClientSecret) resolvedAny = true;
    const row = completeRole(identity, [zulipEmail, zulipKey, linearClientId, linearClientSecret]);
    if (row) roles.set(identity, row);
  }));
  if (!resolvedAny) return loadDelegatedCredentials(env);
  if (mode === "fallback" && roles.size < GB_IDENTITIES.length) {
    // E.g. /zulip served while /linear was out of scope:  every row is
    // incomplete although the bundle still holds them all.  Each missing
    // field was already counted as a fallback by resolveSecret.
    const legacy = loadDelegatedCredentials(env);
    if (legacy.valid) for (const [identity, row] of legacy.roles) if (!roles.has(identity)) roles.set(identity, row);
  }
  return { source: "infisical", valid: true, roles };
}

// Admin diagnostics only: credential lookup failures are unknown, never absence.
export async function adminDelegatedReadiness(env, resolve = resolveDelegatedCredentials) {
  try {
    return { roles: (await resolve(env)).roles, credentialsUnavailable: false };
  } catch {
    return { roles: new Map(), credentialsUnavailable: true };
  }
}

export function delegatedStatus(credentials, identity) {
  if (!GB_SET.has(identity)) return null;
  const configured = Boolean(credentials?.valid && credentials.roles.has(identity));
  return { identity, zulip: configured ? "configured" : "missing", linear: configured ? "configured" : "missing" };
}

// ---------------------------------------------------------------- tools/list per connection

function identityProperty(allowed, seat) {
  return {
    type: "string",
    enum: [...allowed],
    description: `The bot this call acts as.  Writes must name it;  reads without it act as ${seat}.  identities lists the set.`,
  };
}

function decorate(spec, allowed, seat) {
  const write = HOSTED_WRITE_TOOLS.has(spec.name);
  const inputSchema = {
    ...spec.inputSchema,
    properties: { ...(spec.inputSchema?.properties ?? {}), identity: identityProperty(allowed, seat) },
    ...(write ? { required: [...(spec.inputSchema?.required ?? []), "identity"] } : {}),
  };
  if (FENCED_READS.has(spec.name)) {
    const { outputSchema: _counts, ...rest } = spec;
    return { ...rest, inputSchema };
  }
  return { ...spec, inputSchema };
}

// ---------------------------------------------------------------- fenced reads reach a client as text (AFC-637)

/**
 * Reads whose text is a fenced envelope (BEGIN_UNTRUSTED_* ... END_UNTRUSTED_*) and whose
 * structuredContent is only counts and ids.  A client that shows structuredContent in place of
 * the text (Claude Code does) saw those counts, or {}, and never the content.  structuredContent
 * may not carry the envelope (it holds integers only, a prompt-injection control), so these tools
 * advertise no outputSchema and textFirst drops their structuredContent:  the text is the result.
 * Fenced tools that never advertised an outputSchema (the linear_* passthrough, fleetlink_*,
 * whatsapp_*) need no entry here;  textFirst handles them from the result itself.
 */
export const FENCED_READS = Object.freeze(new Set([
  "zulip_topics", "zulip_read_topic", "zulip_inbox", "zulip_dm_list", "zulip_dm_read",
  "zulip_get_message", "zulip_message_history", "zulip_search", "zulip_channels", "zulip_channel_info",
  "zulip_channel_members", "zulip_users", "zulip_presence", "zulip_user_groups", "zulip_custom_emoji",
  "zulip_scheduled_list", "zulip_drafts_list",
  "recall_search", "linear_list", "linear_show",
  "eavesdropper_inbox", "operator_inbox_pending", "eavesdropper_owner_queue", "eavesdropper_wakes", "eavesdropper_held_back",
]));

const FENCE_LINE = /^BEGIN_UNTRUSTED_[A-Z]+ nonce=[0-9a-f]{16}$/m;

/**
 * A successful result as a client should get it.  When the served tool has no outputSchema and
 * the result is a fenced envelope or carries an empty structuredContent, structuredContent is dropped so the text is what the
 * client shows.  A tool that advertises an outputSchema always keeps its structuredContent, which
 * an SDK client requires.
 */
export function textFirst(result, spec) {
  if (!result || typeof result !== "object" || result.isError || spec?.outputSchema !== undefined) return result;
  const structured = result.structuredContent;
  if (structured === undefined) return result;
  const empty = structured !== null && typeof structured === "object" && !Array.isArray(structured) && Object.keys(structured).length === 0;
  const fenced = Array.isArray(result.content)
    && result.content.some((part) => part?.type === "text" && typeof part.text === "string" && FENCE_LINE.test(part.text));
  if (!empty && !fenced) return result;
  const { structuredContent: _dropped, ...rest } = result;
  return rest;
}

const LIST_CACHE = new Map();

/** What makes one tools/list differ from another. */
export function toolListCacheKey(seat, config = {}) {
  return `${seat}:${config.whatsappEnabled === true}:${config.grTypedEnabled === true}:${config.grWorkflowEnabled === true}:${config.eventsOnlySeats ? config.eventsOnlySeats.join(",") : ""}`;
}

/**
 * Which identity a Claude client names, for a connection shared by CLAUDE and DUET (owner, December 24, 2026).
 * The grant's own seat is only the read default, and either app may hold the grant, so the rule is stated by
 * where the client runs.  The connector name and prefix are the client's, so tools are named bare.
 */
export const SHARED_CLAUDE_IDENTITY_RULE =
  "Name the identity by where you run, never by this connection's default:  in Claude Duet name DUET;  in every " +
  "other Claude chat or session (claude.ai on the web, the Desktop and mobile apps, Cowork, and Claude Code on a Mac, " +
  "the server or cloud) name CLAUDE, on every call, reads included (only identities takes no arguments).  In Claude " +
  "this connector is named Fleet Tools;  its tools are the bare names (whoami, zulip_post), which a client lists under " +
  "its own prefix, so call each by the name your client lists, and a session that still lists an older connector name " +
  "started before it was replaced, so restart it.  ";

/** The identity rule for the MCP `instructions`. */
export function identityInstructions(seat, allowed) {
  const shared = allowed.includes("CLAUDE") && allowed.includes("DUET") ? SHARED_CLAUDE_IDENTITY_RULE : "";
  return `  Each call names the bot it acts as in its identity argument:  writes must name it;  reads without it act as ${seat}.  ` +
    shared +
    `This connection may act as ${allowed.join(", ")};  identities lists them with their status.  catalog pages this connection's tool catalog (names and descriptions);  tools/list accepts a cursor for paged schemas.  Tools are named by family:  ` +
    "zulip_*, linear_*, recall_*, notes_*, fleetlink_* and eavesdropper_*;  whoami, identities and guide stand alone.  " +
    `Call guide for the full tools guide (or one section), also at ${GUIDE_URL}.`;
}

const EMPTY_TOOL_SET = Object.freeze({ list: Object.freeze([]), byName: Object.freeze({}) });

// tools/list is one oversized event per response (AFC-641:  an intermittent cut of the
// ~470 KB event cost seats their catalog).  The full no-cursor response is unchanged for
// compatibility;  a cursor opts into bounded pages, and the catalog tool gives the same
// paging over names and descriptions through an ordinary tools/call.
export const TOOLS_LIST_PAGE = 100;
export const CATALOG_PAGE = 200;

const CURSOR_PATTERN = /^\d{1,12}(?:\.[0-9a-f]{8})?$/;

/** FNV-1a over the tool names:  binds an issued cursor to the exact list it paged, so a deploy or config flip fails closed instead of mixing pages. */
function listTag(list) {
  let hash = 0x811c9dc5;
  const names = list.map((tool) => tool.name).join("\n");
  for (let i = 0; i < names.length; i++) {
    hash ^= names.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(16).padStart(8, "0");
}

/** A cursor is the opaque offset.list-tag value this server issued;  anything else is an invalid argument, so a stale list can never shift a page walk.  The one bare entry point is "0":  no page precedes it, so there is nothing a changed list could shift, and page one's nextCursor carries the tag. */
export function parseCursor(raw, length, tag) {
  if (raw === undefined) return 0;
  if (typeof raw !== "string" || !CURSOR_PATTERN.test(raw)) throw new ToolError("invalid_argument", "invalid cursor:  pass the nextCursor value unchanged");
  const [offsetText, cursorTag] = raw.split(".");
  if (cursorTag !== tag && !(cursorTag === undefined && offsetText === "0")) throw new ToolError("invalid_argument", "invalid cursor:  pass the nextCursor value unchanged");
  const offset = Number(offsetText);
  if (!Number.isSafeInteger(offset) || offset >= Math.max(length, 1)) throw new ToolError("invalid_argument", "invalid cursor:  pass the nextCursor value unchanged");
  return offset;
}

/** One bounded page of a frozen tool list;  nextCursor appears only when more follows and carries the list's tag. */
export function pageOf(list, cursor, size) {
  const tag = listTag(list);
  const start = parseCursor(cursor, list.length, tag);
  const tools = list.slice(start, start + size);
  const end = start + size;
  return end < list.length ? { tools, nextCursor: `${end}.${tag}` } : { tools };
}

/** The catalog tool:  paged names and one-line descriptions, schemas stay with tools/list. */
export const CATALOG_SPEC = Object.freeze({
  name: "catalog",
  description: "This connection's own tool catalog in bounded pages:  names and one-line descriptions only (full schemas come from tools/list, which accepts the same cursor).  Call with no arguments for the first page;  pass the returned nextCursor as cursor for the next page.",
  inputSchema: Object.freeze({ type: "object", properties: Object.freeze({ cursor: Object.freeze({ type: "string", maxLength: 24 }) }), additionalProperties: false }),
});

/** The tools/list a grant for `seat` gets:  every hosted tool with its identity enum, then identities after whoami. */
export function toolListFor(seat, config = {}) {
  // An events-only seat advertises no tools;  the call path refuses every
  // name too (IdentityRouter.call), so this is never discovery-only hiding.
  // `eventsOnlySeats` overrides the production set in tests only.
  const eventsOnlySeats = config.eventsOnlySeats ?? EVENTS_ONLY_SEATS;
  if (eventsOnlySeats.includes(seat)) return EMPTY_TOOL_SET;
  const cacheKey = toolListCacheKey(seat, config);
  const cached = LIST_CACHE.get(cacheKey);
  if (cached) return cached;
  const allowed = allowedIdentities(seat);
  const decorated = HOSTED_TOOL_LIST.filter(spec => (!spec.name.startsWith("whatsapp_") || (seat === "JET-CHAT" && config.whatsappEnabled === true)) && (!spec.name.startsWith("gr_v1_pr_") || config.grTypedEnabled === true) && (!spec.name.startsWith("gr_wf_") || config.grWorkflowEnabled === true)).map((spec) => decorate(spec, allowed, seat));
  const at = decorated.findIndex((spec) => spec.name === "whoami") + 1;
  const list = Object.freeze([...decorated.slice(0, at), ...[IDENTITIES_SPEC, decorate(GUIDE_SPEC, allowed, seat), decorate(CATALOG_SPEC, allowed, seat)].map((spec) => withToolHints(spec, HOSTED_READ_TOOLS)), ...decorated.slice(at)]);
  const byName = Object.freeze(Object.fromEntries(list.map((spec) => [spec.name, spec])));
  const entry = Object.freeze({ list, byName });
  LIST_CACHE.set(cacheKey, entry);
  return entry;
}

// ---------------------------------------------------------------- the router

/**
 * One router per authenticated request, for every grant.  `callerTools` is the grant's own
 * HostedTools;  `createIdentity(identity)` builds the HostedTools of another allowed identity from
 * that identity's own credentials (server owned, never from arguments);  `identityStatus(identity)`
 * says whether a peer seat's Zulip and Linear credentials are installed (names only).
 */
export class IdentityRouter {
  constructor({ callerTools, credentials = null, createIdentity = null, identityStatus = null, guideText = GUIDE_TEXT, eventsOnlySeats = callerTools.config?.eventsOnlySeats ?? EVENTS_ONLY_SEATS }) {
    this.guideText = guideText;
    this.callerTools = callerTools;
    this.seat = callerTools.seat;
    this.credentials = credentials;
    this.createIdentity = createIdentity;
    this.identityStatus = identityStatus;
    // Test-only override for the events-only mechanism;  production reads the
    // seats.js constant through the default.
    this.eventsOnlySeats = eventsOnlySeats;
    this.eventsOnly = eventsOnlySeats.includes(this.seat);
    this.allowed = allowedIdentities(this.seat);
    const { list, byName } = toolListFor(this.seat, { ...(callerTools.config ?? {}), eventsOnlySeats });
    this.toolList = list;
    this.toolsByName = byName;
    this.built = new Map();
  }

  /** The identity rule for the MCP `instructions`. */
  instructions() {
    return identityInstructions(this.seat, this.allowed);
  }

  async audit(row) {
    await this.callerTools.safely(() => this.callerTools.auditRow(this.callerTools.gate, {
      seat: this.seat, authenticated_seat: this.seat, grant_ref: this.callerTools.grantRef, client_id: this.callerTools.clientId,
      outcome: "error", retryable: false, ...row,
    }));
  }

  async refuse(name, actingIdentity, error) {
    await this.audit({ acting_identity: actingIdentity, tool: name, error_code: error.code, error_message: error.message.slice(0, 120) });
    return errorResult(error);
  }

  /** One tools/call, its result as the client gets it (textFirst, AFC-637). */
  async call(name, rawArgs, invocation = null) {
    return textFirst(await this.dispatch(name, rawArgs, invocation), typeof name === "string" && Object.hasOwn(this.toolsByName, name) ? this.toolsByName[name] : undefined);
  }

  async dispatch(name, rawArgs, invocation = null) {
    // An events-only seat serves notifications only:  every name is unknown
    // to the connection, the same protocol error as any unknown name
    // (buildServer maps UnknownTool), audited like one.
    if (this.eventsOnly) {
      // The requested name is client-controlled:  audit it secret-scanned and
      // length-capped, the same hygiene seat-state applies to error messages.
      // Bound before scanning (kody 4365544427):  an unbounded client string
      // must not reach scanSecret.  The cap is a plain string slice
      // (kody 4365848075):  spreading first would materialize one array
      // element per code point of the unbounded input.
      // Same bound as the seat-state path:  64 code units caps the encoded
      // size at 192 UTF-8 bytes (kody 4366019266), and a trailing lone high
      // surrogate is trimmed (kody 4366019481).
      const requested = (typeof name === "string" ? name : "").slice(0, 64).replace(/[\uD800-\uDBFF]$/, "");
      const audited = scanSecret(requested) ? "<omitted after secret scan>" : requested;
      await this.audit({ acting_identity: "none", tool: audited, error_code: "unknown_tool", error_message: "This connection delivers event notifications only;  it has no tools." });
      // The thrown error carries the AUDITED name too:  a secret-shaped tool
      // name must never echo back to the caller (kody 4363581984).
      throw new UnknownTool(audited);
    }
    if (typeof name === "string" && Object.hasOwn(RENAMED_TOOLS, name)) {
      const replacement = RENAMED_TOOLS[name];
      return this.refuse(name, "none", new ToolError("unknown_tool", `${name} was renamed ${replacement} (AFC-331):  call ${replacement} instead`, { extra: { replacement } }));
    }
    if (name === "identities") return this.identities(rawArgs);
    if (name === "guide") return this.guide(rawArgs);
    if (name === "catalog") return this.catalog(rawArgs);
    // Unknown names stay protocol errors, audited by the grant's own tools.
    if (!Object.hasOwn(HOSTED_TOOLS_BY_NAME, name)) return this.callerTools.call(name, rawArgs, invocation);
    // The grant's scope comes first:  a read-only grant learns it cannot write before it learns how to
    // name an identity, and the challenge is the same whichever identity a call names.
    try {
      this.callerTools.requireScope(name);
    } catch (error) {
      const mapped = error instanceof ToolError ? error : new ToolError("unavailable", `The ${this.seat} authorization check failed.`);
      await this.audit({ acting_identity: "none", tool: name, error_code: mapped.code, error_message: `${this.seat} authorization refused.` });
      return errorResult(mapped);
    }
    const args = rawArgs ?? {};
    const isObject = args && typeof args === "object" && !Array.isArray(args);
    const named = isObject && Object.hasOwn(args, "identity");
    const write = HOSTED_WRITE_TOOLS.has(name);
    let identity;
    if (!named) {
      if (write) {
        return this.refuse(name, "none", new ToolError("identity_required", `${name} is a write:  name the bot it acts as in identity (one of ${this.allowed.join(", ")};  identities lists them)`, { extra: { allowed: [...this.allowed] } }));
      }
      identity = this.seat;
    } else {
      identity = canonicalIdentity(args.identity);
      if (!identity || !this.allowed.includes(identity)) {
        return this.refuse(name, "rejected", new ToolError("identity_not_allowed", `That identity is not in this connection's allowed set:  ${this.allowed.join(", ")}`, { extra: { allowed: [...this.allowed] } }));
      }
    }
    // Only the identity property is removed;  inner schemas never see it.  Non-object arguments reach the
    // inner validator unchanged.
    const innerArgs = named ? Object.fromEntries(Object.entries(args).filter(([key]) => key !== "identity")) : rawArgs;
    if (identity === this.seat) return this.callerTools.call(name, innerArgs, invocation);
    // The grant's pause applies before another identity is built (its scope was checked above).
    try {
      if (this.callerTools.paused) throw new ToolError("paused", `The ${this.seat} seat is paused.`);
    } catch (error) {
      const mapped = error instanceof ToolError ? error : new ToolError("unavailable", `The ${this.seat} authorization check failed.`);
      await this.audit({ seat: identity, acting_identity: identity, tool: name, error_code: mapped.code, error_message: `${this.seat} authorization refused.` });
      return errorResult(mapped);
    }
    let tools = this.built.get(identity);
    if (!tools) {
      try {
        if (!this.createIdentity) throw new ToolError("not_configured", `This server cannot act as ${identity}.`);
        tools = await this.createIdentity(identity);
        this.built.set(identity, tools);
      } catch (error) {
        const mapped = error instanceof ToolError ? error : new ToolError("unavailable", "Could not load the selected identity.");
        await this.audit({ seat: identity, acting_identity: identity, tool: name, error_code: mapped.code, error_message: "Selected identity unavailable." });
        return errorResult(mapped, (message) => this.callerTools.scrub(message));
      }
    }
    return tools.call(name, innerArgs, invocation);
  }

  /** The guide tool:  no identity, no credential, nothing written.  A supplied `identity` is ignored. */
  async guide(rawArgs) {
    const name = "guide";
    try {
      // `identity` is accepted (every tool takes it) and ignored;  anything else must be the guide's own argument.
      const { identity: _ignored, ...inner } = parseArgs(GuideCall, rawArgs);
      this.callerTools.requireScope(name);
      if (this.callerTools.paused) throw new ToolError("paused", `The ${this.seat} seat is paused.`);
      return guideResult(this.guideText, inner);
    } catch (error) {
      const mapped = error instanceof ToolError ? error : new ToolError("unavailable", "The guide is unavailable.");
      await this.audit({ acting_identity: this.seat, tool: name, error_code: mapped.code, error_message: mapped.message.slice(0, 120) });
      return errorResult(mapped);
    }
  }

  async catalog(rawArgs) {
    const name = "catalog";
    // A failed execution writes exactly one scrubbed audit row, from finally
    // (the audit helper swallows its own failures via safely()).  A
    // successful one is a read and writes none (owner ruling 2026-11-06).
    let row;
    try {
      const { identity: _ignored, ...inner } = parseArgs(CatalogCall, rawArgs);
      this.callerTools.requireScope(name);
      if (this.callerTools.paused) throw new ToolError("paused", `The ${this.seat} seat is paused.`);
      await this.callerTools.reserve("read");
      const page = pageOf(this.toolList, inner.cursor, CATALOG_PAGE);
      const result = { tools: page.tools.map((spec) => ({ name: spec.name, description: spec.description ?? "" })), ...(page.nextCursor ? { nextCursor: page.nextCursor } : {}) };
      row = { acting_identity: this.seat, tool: name, outcome: "ok", error_code: "ok", error_message: "" };
      return okResult(JSON.stringify(result), result);
    } catch (error) {
      const mapped = error instanceof ToolError ? error : new ToolError("unavailable", "The catalog is unavailable.");
      row = { acting_identity: this.seat, tool: name, error_code: mapped.code, error_message: mapped.message.slice(0, 120) };
      return errorResult(mapped);
    } finally {
      if (row.outcome === "ok") this.logOk(name);
      else await this.audit(row);
    }
  }

  /** The Workers Logs "tool" line for a successful router read (no audit row). */
  logOk(name) {
    const tools = this.callerTools;
    tools.log?.({ event: "tool", seat: this.seat, authenticated_seat: this.seat, acting_identity: this.seat, tool: name, outcome: "ok", grant_ref: tools.grantRef });
  }

  status(identity) {
    const recall = this.callerTools.recall ? "configured" : "missing";
    if (identity === this.seat) {
      return { identity, zulip: this.callerTools.zulip ? "configured" : "missing", linear: this.callerTools.linear ? "configured" : "missing", recall };
    }
    if (GB_SET.has(identity)) return { ...delegatedStatus(this.credentials, identity), recall };
    const peer = this.identityStatus ? this.identityStatus(identity) : null;
    return { identity, zulip: peer?.zulip ?? "missing", linear: peer?.linear ?? "missing", recall };
  }

  async identities(rawArgs) {
    const name = "identities";
    try {
      const problem = schemaProblem(IDENTITIES_SPEC.inputSchema, rawArgs ?? {});
      if (problem) throw new ToolError("invalid_argument", problem);
      this.callerTools.requireScope(name);
      if (this.callerTools.paused) throw new ToolError("paused", `The ${this.seat} seat is paused.`);
      await this.callerTools.reserve("read");
    } catch (error) {
      const mapped = error instanceof ToolError ? error : new ToolError("unavailable", "Identity discovery is unavailable.");
      await this.audit({ acting_identity: this.seat, tool: name, error_code: mapped.code, error_message: "Identity discovery unavailable." });
      return errorResult(mapped);
    }
    const info = {
      default_identity: this.seat,
      authenticated_seat: this.seat,
      transport: "hosted",
      identities: this.allowed.map((identity) => this.status(identity)),
    };
    // A successful read writes no audit row (owner ruling 2026-11-06), only
    // the Workers Logs line every hosted call gets.
    this.logOk(name);
    return okResult(JSON.stringify(info), info);
  }
}
