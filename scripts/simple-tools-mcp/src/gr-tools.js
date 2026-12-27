// GR-MCP front:  the Worker proxies the git-relay actions for bearer identities
// (owner direction 2026-10-22:  every Grok Bot is on ST-MCP and GR-MCP;  the
// relay itself stays tailnet-local on its host).  The relay sits behind the
// fleet tunnel on the existing Cloudflare Access app, exactly like recall
// (src/recall.js):  this client pins one https origin, sends the Access
// service-token headers, and passes the CALLER'S bearer through unchanged -
// the relay resolves it to the identity through the shared verifier
// (/internal/gr-bearer-verify) and enforces its own per-seat allowlist, so
// the Worker adds no policy of its own and never sees an App token.
//
// mint_token is NOT fronted:  raw App tokens never cross the Worker (the
// relay keeps it HTTP-only for seats on the tailnet, mirroring the stdio
// wrapper's rule).
//
// Failure shape:  fail closed.  No upstream URL, no Access credential, an
// unreachable or mis-answering relay - the tools answer not_configured or the
// relay's own error body;  no fallback, no retry storm, secrets never logged.

import { z } from "zod";
import { callTypedV1 } from "./gr-typed-v1.js";
import { ASSERTION_FAMILY_RE, GR_SECRETS_RETRY_DELAY_MS, GR_SIGNER_UNREADABLE, grNoCredential } from "./gr-assert.js";
import { WF_V1_READ_ACTIONS, WF_V1_ACTIONS, workflowInputLimit, validWfV1Args, boundedWorkflowInput, parseWfV1Args, validWfV1Response, utf8Bytes } from "./gr-workflow-v1.js";
import { resolveSecret } from "./infisical.js";
import { allowlistedGithubDiagnostics, classifyRelayRefusal, expectedReportName, movedRepository, scanCategoryFromError } from "./gr-refusal.js";

/** The relay's response envelope (kody discussion_r4372745180):  every body
 * is decoded as UNKNOWN and validated with RelayResponseSchema.parse before
 * any field is read, so malformed upstream data can never reach a caller
 * dressed as a successful response.  The envelope is a JSON object whose
 * error fields, when present, have these types;  success bodies carry
 * action-specific payloads alongside. */
export const RelayResponseSchema = z.looseObject({
  error: z.string().max(1000).optional(),
  outcome: z.literal("unknown").optional(),
  retryable: z.boolean().optional(),
});

export const GR_TIMEOUT_MS = 15_000;
export const GR_RESPONSE_LIMIT = 262_144; // bytes:  a relay answer is small JSON
export const GR_WORKFLOW_RESPONSE_LIMIT = 1048576; // bytes:  a workflow relay answer is bounded JSON
// The opt-in large-text blob read is the one workflow answer that may exceed
// that bound.  The relay writes JSON with every non-ASCII character escaped
// (6 or 12 bytes each), so a 2 MiB file's text can serialize to ~6 MiB;
// 8 MiB covers that worst case plus the envelope.
export const WF_GIT_BLOB_GET_RESPONSE_LIMIT = 8 * 1048576;
// A whole-tree answer is bounded by the validator at the relay's 2 MiB
// recursive-tree budget plus headroom;  the relay's escaped-JSON
// serialization expands non-ASCII paths on the wire, so the stream limit
// carries the same headroom as the large blob read's.
export const WF_TREE_RESPONSE_LIMIT = 8 * 1048576;
export const GRAPHQL_ERROR_CODES = Object.freeze([
  "graphql_forbidden", "graphql_not_found", "graphql_unprocessable", "graphql_rate_limited",
]);
export const GR_SECRETS = Object.freeze({
  accessId: "GR_ACCESS_CLIENT_ID",
  accessSecret: "GR_ACCESS_CLIENT_SECRET",
});

/** Stable machine-readable reasons when gr_* refuses before git-relay is reached. */
export const GR_UNAVAILABLE_REASON = Object.freeze({
  RELAY_ENV_MISSING: "gr_relay_env_missing",
  CONNECTION_NO_SEAT_RELAY_AUTH: "gr_connection_no_seat_relay_auth",
  RELAY_SIGNER_UNAVAILABLE: "gr_relay_signer_unavailable",
});

/** Name every missing relay-front setting (never values). */
export function grFrontMissing({ accessId, accessSecret }, env) {
  const missing = [];
  if (!grUpstreamUrl(env?.GR_UPSTREAM_URL)) missing.push("GR_UPSTREAM_URL");
  if (!accessId) missing.push(GR_SECRETS.accessId);
  if (!accessSecret) missing.push(GR_SECRETS.accessSecret);
  return missing;
}

/** Why there is no GrRelayClient on this connection when wiring finished. */
export function grUnavailableWhenNoClient(resolvedSecrets, env, { relayAuthAvailable }) {
  const missing = grFrontMissing(resolvedSecrets, env);
  if (missing.length) {
    return { reason: GR_UNAVAILABLE_REASON.RELAY_ENV_MISSING, missing };
  }
  if (!relayAuthAvailable) {
    return { reason: GR_UNAVAILABLE_REASON.CONNECTION_NO_SEAT_RELAY_AUTH, missing: [] };
  }
  return { reason: GR_UNAVAILABLE_REASON.RELAY_ENV_MISSING, missing: ["GR_UPSTREAM_URL"] };
}

export function grNotConfiguredMessage({ reason, missing }) {
  if (reason === GR_UNAVAILABLE_REASON.CONNECTION_NO_SEAT_RELAY_AUTH) {
    // ToolError.asObject keeps 300 code points (contract.js MESSAGE_LIMIT).
    // The cause, the seat-bearer shapes, and the "not the cause" line all have
    // to land inside that cap; a longer sentence is cut off before the caller
    // sees it.  The env var name stays out of this text so the refusal cannot
    // be read as a request to set it.
    return (
      "GR-MCP is not available on this connection.  "
      + "No sbt_* or gbb_* seat bearer is sent, and this connection has no OAuth assertion path for gr_*.  "
      + "Use a seat-bearer MCP connection or GR-MCP over stdio (`git-relay mcp`).  "
      + "The relay URL and Access pair are not the cause.  "
      + "The other tools still work."
    );
  }
  if (reason === GR_UNAVAILABLE_REASON.RELAY_SIGNER_UNAVAILABLE) {
    return (
      "GR-MCP is not configured on this server right now (the relay front or the hosted-OAuth assertion signer is unavailable).  "
      + "Nothing was sent to git-relay;  the other tools still work."
    );
  }
  const vars = missing.length
    ? missing.join(", ")
    : `GR_UPSTREAM_URL and ${Object.values(GR_SECRETS).join(", ")}`;
  return (
    `GR-MCP relay front is not configured on this server.  Missing: ${vars} (scripts/simple-tools-mcp/DEPLOY.md).  The other tools still work.`
  );
}

// The fronted actions, in the order the admin panel and docs name them.
// open_pr is the only one the relay still runs under the owner (PR-only)
// token;  the rest run as the calling seat's own GitHub App.
export const GR_ACTIONS = Object.freeze([
  "open_pr",
  "edit_pr",
  "reply_thread",
  "comment_pr",
  "merge_pr",
  "workflow_dispatch",
  "resolve_thread",
  "create_repo",
]);

/** The upstream origin when it is a bare https origin (a trailing slash
 * allowed), else null.  Same rule as listenerBaseUrl:  any path, query,
 * credentials or non-https scheme reads as unset. */
export function grUpstreamUrl(raw) {
  if (typeof raw !== "string" || !raw.trim()) return null;
  let url;
  try {
    url = new URL(raw.trim());
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash) return null;
  if (url.pathname !== "/" && url.pathname !== "") return null;
  return url.origin;
}

export { GR_SECRETS_RETRY_DELAY_MS };

/** The Access service-token pair, resolved from the Worker-only Fleet-OPS
 * folder /gr-front (never /tools:  the relay host reads /tools for its own
 * keys and must never gain this pair);  both absent reads as capability-off,
 * never a throw.  An empty first resolution is re-read exactly once, after
 * a short delay and bypassing the negative caches:  a transient Infisical
 * failure is indistinguishable from absence at this layer - in fallback
 * mode a failed /gr-front listing or per-name read serves the legacy
 * binding, which by design never holds this pair, and the negative caches
 * can hold that answer for a whole isolate (a failed listing for 60
 * seconds, a remembered 404 for the cache TTL) - so without the re-read
 * one transient takes every gr tool on the connection down as
 * not_configured.  A genuinely absent pair answers empty again and stays
 * capability-off, exactly as before. */
export async function resolveGrSecrets(env, { retryDelayMs = GR_SECRETS_RETRY_DELAY_MS } = {}) {
  const read = async (name, options = {}) => (await resolveSecret(env, { name, path: "/gr-front", envName: name, optional: true, ...options })).trim();
  const resolve = async (options) => {
    const [accessId, accessSecret] = await Promise.all([read(GR_SECRETS.accessId, options), read(GR_SECRETS.accessSecret, options)]);
    return { accessId, accessSecret };
  };
  const pair = await resolve();
  if (pair.accessId && pair.accessSecret) return pair;
  if (retryDelayMs > 0) await new Promise((done) => setTimeout(done, retryDelayMs));
  return resolve({ bypassNegativeCache: true });
}

export class GrRelayClient {
  #base;
  #headers;
  #secrets;

  #bearer;
  #minter;

  /** `bearer` is the caller's own admin-minted bearer, forwarded verbatim on
   * every call;  the relay authenticates it.  `minter` instead mints a fresh
   * per-call assertion (src/gr-assert.js) bound to the action and the exact
   * serialized body;  exactly one of the two is set. */
  constructor({ baseUrl, accessId, accessSecret, bearer, minter = null, fetch: fetchImpl = globalThis.fetch?.bind(globalThis), timeoutMs = GR_TIMEOUT_MS }) {
    this.#base = baseUrl;
    this.#bearer = bearer ?? null;
    this.#minter = minter;
    this.#headers = {
      "CF-Access-Client-Id": accessId,
      "CF-Access-Client-Secret": accessSecret,
      ...(this.#bearer ? { "Authorization": `Bearer ${this.#bearer}` } : {}),
      "Content-Type": "application/json",
      "User-Agent": "simple-tools-mcp/2.0",
    };
    this.#secrets = [accessId, accessSecret, ...(this.#bearer ? [this.#bearer] : [])];
    this.fetch = fetchImpl;
    this.timeoutMs = timeoutMs;
  }

  /** The credential for one call:  the static bearer, or a freshly minted
   * assertion bound to this action and body.  A mint that fails closed (null,
   * or GR_SIGNER_UNREADABLE) is answered here by grNoCredential, never with an
   * unauthenticated shot at the relay. */
  async #credential(action, body) {
    if (this.#bearer) return this.#bearer;
    const token = await this.#minter({ action, body });
    if (token === GR_SIGNER_UNREADABLE) return token;
    return typeof token === "string" && token ? token : null;
  }

  /** Echo guard for every response/error path:  REQUEST-SCOPED - the exact
   * credential this call sent (its own minted assertion or the bearer) -
   * plus the assertion family pattern as the fallback for any OTHER live
   * assertion (an interleaved call's token, which no per-client history can
   * reliably name).  The fixed Access pair stays in #secrets' guard in
   * callWorkflow/callTyped;  here the response is raw text, so the pair is
   * checked too.  No history retention:  nothing here can be evicted while
   * its call is still in flight. */
  #echoed(text, credential) {
    if (typeof credential === "string" && credential && text.includes(credential)) return true;
    if (ASSERTION_FAMILY_RE.test(text)) return true;
    return this.#secrets.filter(Boolean).some((secret) => text.includes(secret));
  }

  async callTyped(action, args, expectedPrincipal) {
    return callTypedV1({action,args,baseUrl:this.#base,bearer:this.#bearer,minter:this.#minter,
      accessId:this.#secrets[0],accessSecret:this.#secrets[1],fetchImpl:this.fetch,expectedPrincipal});
  }

  // Workflow verbs get a bounded stream, longer deadline and conservative write
  // uncertainty.  No automatic retries.  Existing seven-action transport is unchanged.
  async callWorkflow(action, args) {
    if (action === "wf_pr_create") return {status:403,body:{error:"forbidden"},localFailure:true};
    // Bound depth/nodes/cycles before serialization, then cap raw JSON bytes
    // before recursive Zod parsing. Keep the normalized payload check below.
    const limit = workflowInputLimit(action);
    if (
      typeof action !== "string"
      || !WF_V1_ACTIONS.includes(action)
      || !boundedWorkflowInput(args, {maxBytes: workflowInputLimit(action), maxString: workflowInputLimit(action)})
    ) {
      return {status: 400, body: {error: "invalid_workflow_args"}};
    }
    if (utf8Bytes(JSON.stringify(args)) > limit) return {status:400,body:{error:"workflow_request_too_large"}};
    const parsedArgs=parseWfV1Args(action,args);
    if(parsedArgs===null)return {status:400,body:{error:"invalid_workflow_args"}};
    args=parsedArgs;
    const serialized = JSON.stringify(args);
    if (utf8Bytes(serialized) > limit) return {status:400,body:{error:"workflow_request_too_large"}};
    const write = !WF_V1_READ_ACTIONS.includes(action);
    const unavailable = () => ({status:502,body:{error:"upstream_unavailable", ...(write ? {outcome:"unknown",retryable:false} : {retryable:true})}});
    const credential = await this.#credential(action, serialized);
    if (typeof credential !== "string") return grNoCredential(credential);
    try {
      const response = await this.fetch(`${this.#base}/v1/${action}`, {
        method:"POST", headers:{...this.#headers, "Authorization": `Bearer ${credential}`}, body:serialized,
        redirect:"manual", signal:AbortSignal.timeout(110000),
      });
      if (!response.body) return unavailable();
      const reader = response.body.getReader(); const chunks=[]; let size=0;
      const responseLimit = action==="wf_git_blob_get" ? WF_GIT_BLOB_GET_RESPONSE_LIMIT : action==="wf_tree" ? WF_TREE_RESPONSE_LIMIT : GR_WORKFLOW_RESPONSE_LIMIT;
      for (;;) {
        const {done,value}=await reader.read(); if(done) break;
        size+=value.byteLength;
        if(size>responseLimit) { await reader.cancel(); return unavailable(); }
        chunks.push(value);
      }
      const bytes=new Uint8Array(size); let at=0;
      for(const chunk of chunks){bytes.set(chunk,at);at+=chunk.byteLength;}
      const body=JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(bytes));
      const encoded=JSON.stringify(body);
      if(this.#echoed(encoded, credential)) return unavailable();
      if(response.status===200) {
        if(!validWfV1Response(action,body,args)) return unavailable();
        return {status:200,body};
      }
      if (response.status < 400 || response.status > 599 || !body || typeof body!=="object" || Array.isArray(body)) return unavailable();
      const errorShape = z.object({error:z.string().max(1000),retryable:z.boolean().optional(),outcome:z.enum(['pending','unknown','refused']).optional()}).safeParse(body);
      if(!errorShape.success) return unavailable();
      const parsed=errorShape.data;
      // The relay's github_code is external data:  validate it with zod before
      // any use.  A code outside the allowlist (or of the wrong type) is
      // dropped, never reflected.
      const githubCodeShape=z.enum(GRAPHQL_ERROR_CODES).optional().safeParse(body.github_code);
      const githubCode=githubCodeShape.success?githubCodeShape.data:undefined;
      const outcomeUnknown=()=>({status:502,body:{error:"workflow_outcome_unknown",outcome:"unknown",retryable:false,...(githubCode?{github_code:githubCode}:{})}});
      // Never reflect upstream error prose; a duplicate can be pending/unknown.
      if(response.status===409 && ['pending','unknown'].includes(parsed.outcome)) return outcomeUnknown();
      // The relay's read body cap is a deterministic pre-result refusal, not
      // a transient upstream failure. Preserve that one bounded machine code
      // so callers get the existing read_too_large guidance instead of a
      // generic retryable 502. Never apply this mapping to writes.
      if (
        response.status === 502
        && !write
        && parsed.retryable === false
        && parsed.error === "github response failed deterministic validation"
        && body.github_status === 0
        && body.github_code === "response_too_large"
      ) {
        return {status:400,body:{error:"workflow_request_refused",reason:"read_too_large"}};
      }
      if (parsed.error === "verifier_unavailable") {
        return {status: response.status, body: {error: "workflow_request_refused", reason: "verifier_unavailable", retryable: true}};
      }
      if(response.status>=500 && parsed.retryable!==true) {
        if (response.status === 502 && parsed.outcome === "unknown" && githubCode) return outcomeUnknown();
        return unavailable();
      }
      // Preserve the relay's credential-scan verdict as a machine-readable
      // marker:  the collapsed prose stays fixed, but without the marker the
      // hosted front cannot tell a credential refusal from any other 4xx, so
      // gr_wf_file_put/gr_wf_files_put callers lost their refused_secret reason.
      // The vouched family is the relay's fixed credential refusals:  the
      // workflow verbs' "credential-shaped ..." strings, the pre-dispatch
      // scanner's anchored field/pattern tail, and the credential-only
      // environment-name refusal.  Three stay OUT:  the secrets-API variable
      // refusal and "invalid asset content" also fire for over-limit or
      // non-string values (not credential verdicts), and the commit-message
      // refusal is post-write - the commit already exists, so the hosted
      // "Nothing was written" guidance would be false.
      const credentialMarker = typeof parsed.error === "string"
        && parsed.error !== "credential-shaped commit message refused"
        && (parsed.error.startsWith("credential-shaped")
          || parsed.error === "environment name contains credential pattern"
          || /^[^\n]{1,200} looks like it contains a credential \([A-Za-z0-9_]{1,60}\); refusing to relay it$/.test(parsed.error));
      // The cause class, from the relay's exact fixed strings and numeric
      // github_status only (src/gr-refusal.js):  a closed reason or nothing,
      // never the relay's prose.  An unmatched refusal keeps the flat answer.
      // A credential verdict also carries its scan category when the relay
      // named one in the vouched anchored shape:  a closed-vocabulary member
      // (src/gr-refusal.js), so the caller learns WHICH credential shape
      // matched - the detail whose absence froze publications undiagnosed.
      const scanCategory = credentialMarker ? scanCategoryFromError(parsed.error) : null;
      const classified=credentialMarker?{reason:"credential_scan", ...(scanCategory ? {scan_category: scanCategory} : {})}:classifyRelayRefusal(parsed.error, body.github_status);
      // A moved repository carries only its validated details (a strict
      // owner/name and a numeric id), never the relay's prose.
      const moved=classified?.reason==="repository_moved"?movedRepository(body):{};
      // A refused check name or status context names the one value the relay
      // would have accepted (the authenticated seat's own App slug plus
      // /report):  validated to that exact shape, never the relay's prose.
      const reportName=classified?.reason==="check_name_not_own_app"?expectedReportName(body):{};
      const diagnostics=write?allowlistedGithubDiagnostics(body.github_diagnostics):null;
      return {status:response.status,body:{error:"workflow_request_refused", ...(classified ? classified : {}), ...moved, ...reportName, ...(diagnostics ? {github_diagnostics:diagnostics} : {}), ...(githubCode ? {github_code:githubCode} : {}), ...(parsed.retryable===true ? {retryable:true} : {})}};
    } catch {return unavailable();}
  }

  secrets() {
    return this.#secrets;
  }

  /** POST /v1/<action> with the tool's args;  returns the relay's parsed JSON
   * and HTTP status.  Never throws on a relay refusal - a 4xx body is data
   * the tool caller should see (its own allowlist answer). */
  async call(action, args) {
    if (action === "open_pr" && args && Object.hasOwn(args, "draft")) {
      if (typeof args.draft !== "boolean") return { status: 400, body: { error: "draft_must_be_boolean" } };
      if (args.draft === false) {
        args = { ...args };
        delete args.draft;
      }
    }
    const body = JSON.stringify(args ?? {});
    const credential = await this.#credential(action, body);
    if (typeof credential !== "string") return grNoCredential(credential);
    let response;
    try {
      response = await this.fetch(`${this.#base}/v1/${action}`, {
        method: "POST",
        headers: { ...this.#headers, "Authorization": `Bearer ${credential}` },
        body,
        redirect: "manual",
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch {
      return { status: 0, body: { error: "upstream_unreachable" } };
    }
    let text;
    try {
      text = await response.text();
    } catch {
      return { status: 0, body: { error: "upstream_unreachable" } };
    }
    // A REAL 5xx (relay crash, edge error) can follow an accepted write, so
    // an unreadable 5xx body stays outcome-unknown rather than "unreadable
    // answer" (kody discussion_r4372747157);  the caller's own synthetic 502s
    // for sub-5xx statuses keep the plain unreadable mapping.
    const realServerError = response.status >= 500;
    if (text.length > GR_RESPONSE_LIMIT) {
      return { status: 502, body: realServerError ? { error: "upstream_oversize", outcome: "unknown" } : { error: "upstream_oversize" } };
    }
    // No credential - the Access pair, this call's bearer or minted
    // assertion, or ANY assertion-family string - may come back in a
    // response body (same guard callWorkflow/callTyped run, request-scoped).
    if (this.#echoed(text, credential)) {
      return { status: 502, body: realServerError ? { error: "upstream_echo", outcome: "unknown" } : { error: "upstream_echo" } };
    }
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch {
      return { status: 502, body: realServerError ? { error: "upstream_bad_json", outcome: "unknown" } : { error: "upstream_bad_json" } };
    }
    // The relay always answers the RelayResponseSchema envelope;  anything
    // else is malformed upstream data and must not reach the caller as a
    // successful shape.
    const result = RelayResponseSchema.safeParse(parsed);
    if (!result.success) {
      return { status: 502, body: realServerError ? { error: "upstream_bad_shape", outcome: "unknown" } : { error: "upstream_bad_shape" } };
    }
    return { status: response.status, body: result.data };
  }
}

/** A configured client, or null when the front is not configured (no upstream
 * URL, or the Access pair is absent).  Exactly one credential form:  `bearer`
 * (the caller's own admin-minted bearer, forwarded verbatim) or `minter` (a
 * per-call assertion minter for a verified OAuth seat, src/gr-assert.js). */
export function grClientFromResolved({ accessId, accessSecret }, env, { bearer, minter = null } = {}) {
  const baseUrl = grUpstreamUrl(env?.GR_UPSTREAM_URL);
  const hasBearer = typeof bearer === "string" && !!bearer;
  if (!baseUrl || !accessId || !accessSecret || hasBearer === (typeof minter === "function")) return null;
  return new GrRelayClient({ baseUrl, accessId, accessSecret, bearer: hasBearer ? bearer : undefined, minter: hasBearer ? null : minter });
}

const REPO = { type: "string", description: "owner/name" };
const NUMBER = { type: "integer", description: "pull request number" };
const REVIEW_REF = { anyOf: [{ type: "string", maxLength: 140 }, { type: "integer", minimum: 1 }], description: "PRRT_ thread id, or a review comment id (numeric or PRRC_)" };
const obj = (required, properties) => ({ type: "object", additionalProperties: false, required, properties });

/** The hosted GR tool specs (names gr_<action>).  Descriptions name the
 * identity the action runs as;  the relay's per-seat allowlist is the real
 * policy boundary, this server only fronts it. */
export const GR_TOOLS = Object.freeze([
  {
    name: "gr_open_pr",
    title: "Open Pull Request",
    description: "Open a pull request through git-relay.  Runs under the owner's scoped PR-only token (the only action that token performs);  the title and body are scanned for credential-shaped text before anything is sent.  After creating the pull request, the relay reads it back from the provider and confirms number, repository, base, head, draft state and url before answering;  a successful answer carries verified: true.  When the create appeared to succeed but the read-back fails or does not match, this hosted tool answers an outcome_unknown error (no number or url is reported, and no readback_status or other relay detail reaches the caller), and the idempotency key is held as unknown, so a retry does not create a duplicate pull request.",
    inputSchema: obj(["repo", "base", "head", "title", "body"], { repo: REPO, base: { type: "string" }, head: { type: "string" }, title: { type: "string" }, body: { type: "string" }, draft: { type: "boolean" },
      // Seat self-attestation from a native proxy, not per-chat authentication.
      // The relay fixes these in its protected first-confirmed receipt; only
      // Operator may bind after checking the exact current registry row.
      origin_session_claim: { type: "string", pattern: "^[A-Za-z0-9][A-Za-z0-9._:-]{3,127}$" },
      origin_letter_claim: { type: "string", pattern: "^[A-Z]{2}$" },
      origin_generation_claim: { type: "integer", minimum: 1 },
    }),
  },
  {
    name: "gr_edit_pr",
    title: "Edit Pull Request",
    description: "Edit a pull request's title and/or body through git-relay, as your own GitHub App.  At least one of title or body is required.",
    inputSchema: {
      ...obj(["repo", "number"], { repo: REPO, number: NUMBER, title: { type: "string" }, body: { type: "string" } }),
      // An edit with neither field can only fail;  refuse it at the schema
      // boundary (the relay's _validate_args refuses it too, as a 400).
      anyOf: [{ required: ["title"] }, { required: ["body"] }],
    },
  },
  {
    name: "gr_reply_thread",
    title: "Reply to Review Comment",
    description: "Reply to a pull request review comment through git-relay, as your own GitHub App.",
    inputSchema: obj(["repo", "number", "comment_id", "body"], { repo: REPO, number: NUMBER, comment_id: { type: "integer" }, body: { type: "string" } }),
  },
  {
    name: "gr_comment_pr",
    title: "Comment on Pull Request",
    description: "Add a conversation comment to a pull request through git-relay, as your own GitHub App.",
    inputSchema: obj(["repo", "number", "body"], { repo: REPO, number: NUMBER, body: { type: "string" }, intent_id: {type:"string",pattern:"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,99}$"} }),
  },
  {
    name: "gr_merge_pr",
    title: "Merge Pull Request",
    description: "Merge a pull request through git-relay, as your own GitHub App, when your seat's allowlist covers it.  method is squash (default), merge or rebase.",
    inputSchema: obj(["repo", "number"], { repo: REPO, number: NUMBER, method: { type: "string", enum: ["squash", "merge", "rebase"] } }),
  },
  {
    name: "gr_workflow_dispatch",
    title: "Dispatch Workflow",
    description: "Trigger a workflow_dispatch run through git-relay, as your own GitHub App.  inputs is a flat object of scalar values.  Optional intent_id binds idempotency for a branch-shaped ref and does not read the branch.  Add expected_head_sha with the same intent_id to pin the branch head before send.",
    inputSchema: obj(["repo", "workflow", "ref"], { repo: REPO, workflow: { type: "string" }, ref: { type: "string" }, inputs: { type: "object", maxProperties: 32, additionalProperties: { anyOf: [{ type: "string", maxLength: 1024 }, { type: "number" }, { type: "boolean" }] } }, intent_id: {type:"string",pattern:"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,99}$"}, expected_head_sha: {type:"string",pattern:"^[0-9a-f]{40}$"} }),
  },
  {
    name: "gr_resolve_thread",
    title: "Resolve Review Thread",
    description: "Resolve a pull request review thread through git-relay, as your own GitHub App.  thread_id is the PRRT_ review-thread id.  A review comment id (numeric, or the PRRC_ node id) is accepted too:  the relay resolves the thread that holds that comment.  Issue-comment, review and commit ids are refused.",
    inputSchema: obj(["repo", "thread_id"], { repo: REPO, thread_id: REVIEW_REF }),
  },
  {
    name: "gr_create_repo",
    title: "Create Repository",
    description: "Create a repository through git-relay, as your own GitHub App. Authenticated seats must get Jay's explicit permission for this specific repository before calling. Owners are Simple-With-Us and jaywedgeworth22. Visibility defaults to private; select public explicitly. An existing repository returns already_exists and is not created again.",
    inputSchema: obj(["repo"], {
      repo: REPO,
      visibility: { type: "string", enum: ["private", "public"] },
      description: { type: "string", maxLength: 350 },
      license_template: { type: "string", enum: ["apache-2.0"] },
    }),
  },
]);
export const GR_TOOL_NAMES = Object.freeze(GR_TOOLS.map((tool) => tool.name));
