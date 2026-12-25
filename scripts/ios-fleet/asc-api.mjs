#!/usr/bin/env node
/**
 * Minimal App Store Connect API client. No dependencies beyond Node's
 * built-in crypto (ES256 JWT signing) and fetch (Node 18+).
 *
 * Auth: resolves credentials from the first source that is present
 * (never prints values):
 *   1. APPLE_API_KEY_ID / APPLE_API_ISSUER_ID / APPLE_API_KEY_P8_BASE64
 *      (hosted ios-ship / Infisical; p8 is base64, decoded to a 0600 temp
 *      file and removed on exit)
 *   2. ASC_KEY_ID / ASC_ISSUER_ID / ASC_KEY_P8 in the environment
 *   3. Fleet-OPS prod /asc through fleet-secrets
 *
 * A path on disk is NOT a credential source (AFC-459):  the private key is a
 * secret, and the approved sources are the process environment, a captured
 * `fleet-secrets get NAME` and bootstrap-only Keychain credentials.  So
 * ASC_KEY_PATH is ignored wherever it appears:  the shell layer that owns the
 * credential hands the key over in the environment, and this client never
 * reads a key file.  The only file that may exist is a short-lived,
 * owner-only materialization for the Apple tools that can only read a key
 * from disk.
 *
 * Usage:
 *   node asc-api.mjs GET /v1/apps
 *   node asc-api.mjs GET "/v1/apps?filter[bundleId]=trade.socratic.app"
 *   node asc-api.mjs PATCH /v1/betaAppReviewDetails/<id> '{"data":{...}}'
 *   node asc-api.mjs latest-build-seq <bundleId> <prefix> [platform] [appleId]
 *   node asc-api.mjs latest-marketing-patch <bundleId> <prefix> [platform] [appleId]
 *   node asc-api.mjs build-floor <bundleId> <version> [platform] [appleId]
 *   node asc-api.mjs next-shared-build <bundleId> [pairedBundleId] [floor...] --merge-stamp <S>
 *   node asc-api.mjs plan-release-build <bundleId> [pairedBundleId] [floor...] --merge-stamp <S>
 *   node asc-api.mjs max-build <bundleId> [platform]
 *
 * The version-numbering rules live in ./version-plan.mjs (pure, no I/O); this
 * client only fetches the App Store Connect state they need.
 *
 * Prints the raw JSON response to stdout. Caller is responsible for not
 * echoing anything secret-shaped from the response (ASC responses don't
 * carry credentials, only app metadata, so this is safe to print as-is).
 */
import { readFileSync, writeFileSync, mkdtempSync, rmSync, chmodSync, realpathSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { createHash, createSign } from "node:crypto";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { normalizePrivateKey } from "./asc-key.mjs";
import { nextSharedBuild } from "./shared-build.mjs";
import {
  buildFloor,
  isDriftTrain,
  nextMarketingPatch
} from "./version-plan.mjs";

function base64url(input) {
  return Buffer.from(input).toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// ---------------------------------------------------------------------------
// CREDENTIAL RESOLUTION
// ---------------------------------------------------------------------------
// WHY THIS READS THE ENVIRONMENT, NOT A FILE (fixed 2026-10-02, AFC-359):
// .github/workflows/ios-ship.yml runs on a GitHub-hosted macos-latest runner,
// which has no home-directory secrets folder at all.  The credential reaches that
// runner as THREE ENVIRONMENT VARIABLES -- APPLE_API_KEY_ID,
// APPLE_API_ISSUER_ID and APPLE_API_KEY_P8_BASE64 -- exported into $GITHUB_ENV
// by .github/actions/infisical-secrets.  Reading only the file meant the key
// material could be present and correct while the client still refused to
// authenticate, and because asc_latest_seq() in ship-testflight.sh discarded
// this script's stderr, the resulting rc=2 was undiagnosable from the run log.
//
// APPLE_API_KEY_P8_BASE64 is base64, so it is decoded into a 0600 file inside a
// 0700 temp directory and unlinked on exit.  Values are never printed; only the
// source and the key-id LENGTH are logged.
//
// WHY THERE IS NO FILE BRANCH AT ALL (AFC-459):  the private key is a secret,
// and the approved secret sources are the process environment, a captured
// `fleet-secrets get NAME` and bootstrap-only Keychain credentials.  A path on
// disk is not one of them, so ASC_KEY_PATH is ignored wherever it appears:
// not as a fallback, not as a lower priority, not at all.  The shell layer
// that owns the credential resolves it and hands the key over in the
// environment; the only file that may exist is a short-lived, owner-only
// materialization for the Apple tools that can only read a key from disk.
const TEMP_KEY_DIRS = [];

function cleanupTempKeys() {
  while (TEMP_KEY_DIRS.length) {
    const dir = TEMP_KEY_DIRS.pop();
    try { rmSync(dir, { recursive: true, force: true }); } catch { /* best effort */ }
  }
}
process.on("exit", cleanupTempKeys);

// Accepts either a raw PEM (some callers store the .p8 body verbatim) or the
// base64 encoding GitHub Actions + Infisical use. Returns null when the input
// cannot be turned into a PEM, so the caller can fail with a real reason.
function decodeP8(b64) {
  const cleaned = String(b64 || "").trim();
  if (!cleaned) return null;
  if (cleaned.includes("-----BEGIN ")) return cleaned.endsWith("\n") ? cleaned : `${cleaned}\n`;
  let pem;
  try {
    pem = Buffer.from(cleaned, "base64").toString("utf8");
  } catch {
    return null;
  }
  return pem.includes("-----BEGIN ") ? pem : null;
}

function materializeP8(pem) {
  const dir = mkdtempSync(join(tmpdir(), "asc-key-"));
  try { chmodSync(dir, 0o700); } catch { /* best effort */ }
  const p = join(dir, "AuthKey.p8");
  writeFileSync(p, pem, { mode: 0o600 });
  TEMP_KEY_DIRS.push(dir);
  return p;
}

// Infisical Fleet-OPS through `fleet-secrets get` (AFC-359).  "" when absent.
// FLEET_SECRETS_BIN / FLEET_SECRETS override the binary (tests, and the same
// FLEET_SECRETS fallback ship-testflight.sh does).  Values stay in memory.
function fleetSecretsGet(name, folder) {
  const bin = process.env.FLEET_SECRETS_BIN || process.env.FLEET_SECRETS || join(homedir(), ".local", "bin", "fleet-secrets");
  try {
    return execFileSync(bin, ["get", name, "--path", folder], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 30000
    }).replace(/\n$/, "");
  } catch {
    return "";
  }
}

// Returns { keyId, issuerId, privateKeyPem, source } or { error } or { error: null }.
//
// The order is the rule:  the environment beats the network, and a file is not
// a source at all.  A path on disk is not an approved secret source, so
// ASC_KEY_PATH is never read here (AFC-459):  the shell layer that owns the
// credential resolves it and hands the key over in the environment.
function resolveCredential() {
  const envKeyId = String(process.env.ASC_KEY_ID || "").trim();
  const envIssuer = String(process.env.ASC_ISSUER_ID || "").trim();
  const envKeyPem = String(process.env.ASC_KEY_P8 || "").trim();

  // 1) The APPLE_API_* trio the ship workflow exports from Infisical.  The
  //    key itself is in the environment, so it wins over every other source.
  const keyId = String(process.env.APPLE_API_KEY_ID || "").trim();
  const issuerId = String(process.env.APPLE_API_ISSUER_ID || "").trim();
  if (keyId && issuerId && process.env.APPLE_API_KEY_P8_BASE64) {
    const pem = normalizePrivateKey(decodeP8(process.env.APPLE_API_KEY_P8_BASE64));
    if (!pem) return { error: "APPLE_API_KEY_P8_BASE64 is set but did not decode to a PEM private key" };
    materializeP8(pem);
    return { keyId, issuerId, privateKeyPem: pem, source: "APPLE_API_* environment (base64 p8)" };
  }

  // 2) The same secret as a plain environment variable.  This is the form
  //    fleet-secrets hands out, and the form the shell layer uses when it
  //    hands the credential to this client.  The PEM is parsed before it is
  //    accepted, so a truncated key is a credential error and not a signer
  //    stack trace.
  if (envKeyId && envIssuer && envKeyPem) {
    const pem = normalizePrivateKey(envKeyPem);
    if (!pem) return { error: "ASC_KEY_P8 is set but is not a PEM private key" };
    return { keyId: envKeyId, issuerId: envIssuer, privateKeyPem: pem, source: "ASC_KEY_P8 environment" };
  }

  // 3) No file is read here (AFC-359, and AFC-459).  A path on disk is not an
  //    approved secret source, so ASC_KEY_PATH is not a credential source
  //    here:  the shell layer that owns the credential resolves it and
  //    exports it as ASC_KEY_P8.  Step 4 reads Infisical directly, so a local
  //    operator needs nothing exported at all.

  // 4) Infisical Fleet-OPS /asc: key id and issuer (unless the environment already
  //    has them) and the PEM as ASC_KEY_P8 when the key id is the /asc one;  another
  //    key id falls back to AUTHKEY_<KEY_ID> in /authkey-<key id lower case>-p8.
  //    Kept in memory, never written to disk.
  const ascKeyId = fleetSecretsGet("ASC_KEY_ID", "/asc").trim();
  const infKeyId = envKeyId || ascKeyId;
  // The /asc issuer belongs to the /asc key id only.  Signing a per-key .p8
  // while claiming the /asc issuer would mint a token Apple rejects, so a
  // non-/asc key id without its own issuer fails closed.
  const infIssuer = envIssuer || (infKeyId === ascKeyId ? fleetSecretsGet("ASC_ISSUER_ID", "/asc").trim() : "");
  if (/^[A-Za-z0-9]+$/.test(infKeyId) && infIssuer) {
    let pem = "";
    if (infKeyId === ascKeyId) pem = fleetSecretsGet("ASC_KEY_P8", "/asc");
    if (!pem) pem = fleetSecretsGet(`AUTHKEY_${infKeyId}`, `/authkey-${infKeyId.toLowerCase()}-p8`);
    if (pem) {
      if (!pem.endsWith("\n")) pem += "\n";
      return { keyId: infKeyId, issuerId: infIssuer, privateKeyPem: pem, source: "Infisical /asc" };
    }
  }

  return { error: null };
}

function signJwt({ keyId, issuerId, privateKeyPem }) {
  const now = Math.floor(Date.now() / 1000);
  const header = { alg: "ES256", kid: keyId, typ: "JWT" };
  const payload = { iss: issuerId, iat: now, exp: now + 1190, aud: "appstoreconnect-v1" };
  const signingInput = `${base64url(JSON.stringify(header))}.${base64url(JSON.stringify(payload))}`;
  const signer = createSign("SHA256");
  signer.update(signingInput);
  signer.end();
  // ASC requires the JOSE (r||s) signature encoding, not DER.
  const signature = signer.sign({ key: privateKeyPem, dsaEncoding: "ieee-p1363" });
  const encodedSig = signature.toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  return `${signingInput}.${encodedSig}`;
}

// ---------------------------------------------------------------------------
// TestFlight "What to Test" (betaBuildLocalizations.whatsNew)
// ---------------------------------------------------------------------------
// Every build of every fleet app shipped with this EMPTY (24 builds checked
// 2026-08-13; `GET /v1/builds/<id>/betaBuildLocalizations` returns `data: []`,
// i.e. the en-US row is ABSENT, not blank -- so this must CREATE, not only
// PATCH). The Fleet-OPS handbook's "App Version and Build Numbers"
// (handbook/ops/app-versioning.md) defines a mandatory template that
// nothing implemented.
//
// PUBLISHING SAFETY. This is the only step in the ship pipeline that writes
// owner-facing copy every TestFlight tester reads, generated from commit
// subjects nobody reviewed. So it is OPT-IN:
//   IOS_TF_RELEASE_NOTES=1      upload the rendered notes to App Store Connect
//   IOS_TF_RELEASE_NOTES=0      disabled entirely (render nothing)
//   unset / anything else       DRY RENDER: print the exact body, write nothing
// The default is the dry render, so the owner can read the real output of real
// ships before a single character reaches a tester. Flipping it to 1 is the
// owner's call, not an agent's.
//
// A hard deny-list assertion runs on the FULLY RENDERED body: if any internal
// agent name survives, the upload is skipped entirely rather than publishing a
// violation (the fleet policy forbids agent names in release notes). Offending
// bullets are dropped whole -- never word-deleted in place, which yields
// mangled copy like "Fix:  lane".
const AGENT_NAMES = "grok|claude|monet|codex|antigravity|cursor|kimi|fable|gemini|deepseek|opus|sonnet|haiku";
// Bracketed agent markers, stripped ANYWHERE in the subject -- not only at
// position 0. The fleet's actual convention puts the tag at the END, e.g.
// "fix(ios): set App Category to Finance (#1030) [AG] (#1264)". Measured
// 2026-08-13: Congress.Trade has 48 subjects carrying a NON-leading [AG] and
// ZERO leading ones (Socratic.Trade: 2 and 2). An earlier version of this file
// stripped only /^\[[A-Za-z]+\]/ and left "AG" out of the deny-list below on
// the stated assumption that the strip covered it. It did not: every one of
// those 48 subjects would have published "[AG]" straight to TestFlight, which
// policy's STRICT no-agent-names rule names explicitly.
const AGENT_MARKER = new RegExp(`\\[\\s*(?:ag|${AGENT_NAMES})\\s*\\]`, "gi");
// Bare "AG" stays OUT of the word-boundary deny-list -- as a naked token it
// fires on ordinary English and on tickers. The bracketed form is unambiguous,
// so the final rendered-body assertion tests for that form specifically.
const AGENT_NAME_DENY = new RegExp(`(?:\\b(?:${AGENT_NAMES})\\b|\\[\\s*ag\\s*\\])`, "i");

function centralTimestamp(now = new Date()) {
  // Handbook template: "Wed, Aug 12, 2026 at 1:15am" -- the owner's clock
  // (America/Chicago, so DST is automatic), 12-hour, lower-case am or pm, and
  // NO timezone abbreviation.  Intl yields "1:15 PM" with a space or a narrow
  // no-break space (U+202F) before the meridiem, so fold both into "1:15pm".
  const d = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Chicago",
    weekday: "short", month: "short", day: "numeric", year: "numeric"
  }).format(now);
  const t = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Chicago",
    hour: "numeric", minute: "2-digit", hour12: true
  }).format(now).replace(/\s*([AP])M$/i, (_m, x) => `${x.toLowerCase()}m`);
  return `${d} at ${t}`;
}

function gitSubjects(repoRoot, prevSha) {
  // Returns { subjects, note }. Never throws: notes must not fail a ship.
  const run = (args) => execFileSync("git", ["-C", repoRoot, ...args], {
    encoding: "utf8", stdio: ["ignore", "pipe", "pipe"], timeout: 30000
  }).trim();
  try {
    if (prevSha) {
      let reachable = true;
      try { run(["merge-base", "--is-ancestor", prevSha, "HEAD"]); }
      catch { reachable = false; }
      if (!reachable) {
        // Shallow clone, force-push, or a squash-merge orphan. One deepen attempt.
        try { run(["fetch", "--deepen=200"]); } catch { /* offline is fine */ }
        try { run(["merge-base", "--is-ancestor", prevSha, "HEAD"]); reachable = true; }
        catch { reachable = false; }
      }
      if (reachable) {
        const out = run(["log", "--no-merges", "--format=%s", `${prevSha}..HEAD`]);
        return { subjects: out ? out.split("\n") : [], note: "" };
      }
      return {
        subjects: [run(["log", "-1", "--format=%s"])],
        note: `previous ship sha ${prevSha.slice(0, 10)} unreachable from HEAD; using HEAD subject only`
      };
    }
    return { subjects: [run(["log", "-1", "--format=%s"])], note: "no previous ship recorded; using HEAD subject only" };
  } catch (err) {
    return { subjects: [], note: `git unavailable (${err && err.message ? err.message.split("\n")[0] : err})` };
  }
}

function buildReleaseNotes({ marketing, displayName, title, subjects, iosPathPrefix, repoRoot, prevSha }) {
  // PR numbers are harvested only from bullets that SURVIVE filtering, so the
  // header line and the body describe the same set of changes.
  const prByBullet = new Map();
  const bullets = [];
  const seen = new Set();

  for (const raw of subjects) {
    let s = String(raw || "").trim();
    if (!s) continue;
    // 1. structured agent markers first, so a bracketed tag never survives as
    //    prose. AGENT_MARKER is global and unanchored because the fleet writes
    //    the tag at the END far more often than at the start.
    s = s.replace(AGENT_MARKER, " ")
         .replace(/^\[[A-Za-z]+\]\s*/, "")
         .replace(/\bAgent:\s*\S+\b/gi, "")
         .replace(/\bCo-Authored-By:.*$/gi, "");
    // 2. conventional-commit prefix
    s = s.replace(/^(feat|fix|chore|docs|refactor|perf|test|build|ci|style|revert)(\([^)]*\))?!?:\s*/i, "");
    // 3. harvest + strip the trailing PR ref; the numbers go in the header line
    const pr = s.match(/\s*\(#(\d+)\)\s*$/);
    let prNum = "";
    if (pr) {
      prNum = pr[1];
      s = s.replace(/\s*\(#\d+\)\s*$/, "");
    }
    s = s.replace(/\s+/g, " ").trim();
    if (!s) continue;
    // 4. noise
    if (/^(merge|bump|wip|revert)\b/i.test(s)) continue;
    if (s.length < 12) continue;
    // 5. agent names -> drop the whole bullet
    if (AGENT_NAME_DENY.test(s)) continue;
    s = s.charAt(0).toUpperCase() + s.slice(1);
    const key = s.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    if (prNum) prByBullet.set(s, prNum);
    bullets.push(s);
  }

  let kept = bullets;
  if (bullets.length > 10) {
    // Over the cap: prefer commits that touched this app's iOS tree, then backfill.
    let iosFirst = [];
    if (iosPathPrefix && repoRoot && prevSha) {
      try {
        const touched = execFileSync("git", [
          "-C", repoRoot, "log", "--no-merges", "--format=%s", `${prevSha}..HEAD`, "--", iosPathPrefix
        ], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"], timeout: 30000 })
          .trim().toLowerCase();
        iosFirst = bullets.filter((b) => touched.includes(b.slice(0, 20).toLowerCase()));
      } catch { /* tie-break only */ }
    }
    kept = [...iosFirst, ...bullets.filter((b) => !iosFirst.includes(b))].slice(0, 10);
  }
  if (kept.length === 0) kept = ["Maintenance and reliability updates"];

  const LIMIT = 4000;
  const heading = `[${marketing || "unversioned"}] ${title || `${displayName || "App"} Update`}`;

  const render = (keptBullets) => {
    const prNumbers = [];
    for (const b of keptBullets) {
      const n = prByBullet.get(b);
      if (n && !prNumbers.includes(n)) prNumbers.push(n);
    }
    let released = `Released: ${centralTimestamp()}`;
    if (prNumbers.length === 1) released += ` · PR #${prNumbers[0]}`;
    else if (prNumbers.length > 1 && prNumbers.length <= 5) {
      released += ` · PRs ${prNumbers.map((n) => `#${n}`).join(", ")}`;
    } else if (prNumbers.length > 5) {
      released += ` · PRs ${prNumbers.slice(0, 5).map((n) => `#${n}`).join(", ")} +${prNumbers.length - 5} more`;
    }
    return `${heading}\n${released}\n\nWhat's New:\n`;
  };

  const header = render(kept);
  const lines = [];
  let used = header.length;
  for (const b of kept) {
    const line = `- ${b}`;
    if (used + line.length + 1 > LIMIT) break;   // truncate at a bullet boundary
    lines.push(line);
    used += line.length + 1;
  }
  if (lines.length === 0) lines.push("- Maintenance and reliability updates");
  return `${header}${lines.join("\n")}`;
}

// ---------------------------------------------------------------------------
// TestFlight tester groups (shared by ensure-standing-testers and ensure-tf-ready)
// ---------------------------------------------------------------------------
// WHY THIS EXISTS (found 2026-10-09, GH #1018): moving a fleet iOS app to a new
// bundle ID means a NEW App Store Connect app record, and a new record starts
// with no TestFlight groups at all.  The ship uploaded 14 VALID builds to
// app.botfleet.ios and every run was green, while the owner saw nothing: the
// legacy record had an internal group ("BotFleet Testers", all builds) and the
// new one had none, so no internal tester existed, and the external group's
// testers were never invited because no build had cleared Beta App Review.
// Internal testers are App Store Connect users; they need no review and get
// every build the moment it finishes processing, so the internal group is the
// path that must always exist.
//
// These helpers take the caller's `api(method, path, jsonBody)` so a test can
// drive them with a fake and so main() keeps one authenticated client.
export const INTERNAL_GROUP_NAME = "Internal Testers";

// A resource row is { id: <string>, attributes: <object>, ... }.  This client is
// dependency-free on purpose (the hosted ios-ship workflow runs it with plain
// `node` before any `pnpm install`, so `import "zod"` fails with
// ERR_MODULE_NOT_FOUND and breaks every ship; a test pins that), so the shape is
// checked by hand.  `String(x) === x` is true only for a string primitive, and the
// toString tag is "[object Object]" only for a plain object, so a malformed row is
// dropped here instead of crashing a caller that reads row.id or row.attributes.
const isAscRow = (row) =>
  Boolean(row) && String(row.id) === row.id && Object.prototype.toString.call(row.attributes) === "[object Object]";

const ascRows = (res) => (res && res.ok && Array.isArray(res.parsed?.data) ? res.parsed.data.filter(isAscRow) : []);

const ASC_ORIGIN = "https://api.appstoreconnect.apple.com/";
const ASC_MAX_PAGES = 50;

// ---------------------------------------------------------------------------
// UNTRUSTED BOUNDARY DATA: size, complexity and shape
// ---------------------------------------------------------------------------
// An App Store Connect answer is untrusted input: it is read into memory and
// parsed before anything else looks at it.  The raw body is capped BEFORE
// JSON.parse, and the parsed value is then checked for depth and node count, so
// a hostile or broken answer cannot exhaust memory or the stack.  The limits sit
// far above any real answer: the largest page this client asks for is 200 rows
// with their includes, a few hundred kilobytes.
const MAX_RESPONSE_BYTES = 32 * 1024 * 1024;
const MAX_JSON_DEPTH = 64;
const MAX_JSON_NODES = 500000;

// Visit one child at a time.  The depth cap also bounds the call stack.
export function assertJsonBounds(value) {
  let nodes = 0;
  function visit(node, depth) {
    if (depth > MAX_JSON_DEPTH) throw new Error("App Store Connect response is nested too deeply");
    nodes += 1;
    if (nodes > MAX_JSON_NODES) throw new Error("App Store Connect response has too many nodes");
    if (Array.isArray(node)) {
      if (node.length > MAX_JSON_NODES - nodes) throw new Error("App Store Connect response has too many nodes");
      for (let i = 0; i < node.length; i++) visit(node[i], depth + 1);
    } else if (node !== null && typeof node === "object") {
      for (const key in node) {
        if (Object.hasOwn(node, key)) visit(node[key], depth + 1);
      }
    }
  }
  visit(value, 1);
  return value;
}

// A JSON:API envelope from App Store Connect: the shared byte cap first, then
// the parse, then the bounds, then the top-level shape.  Everything downstream
// (including the generic command, which prints the answer) reads a value that
// has already been through this.
export function parseAndValidateAscEnvelope(text) {
  const raw = String(text ?? "");
  if (Buffer.byteLength(raw, "utf8") > MAX_RESPONSE_BYTES) {
    throw new Error("App Store Connect response exceeds the byte limit");
  }
  let parsed;
  try { parsed = JSON.parse(raw); } catch { throw new Error("App Store Connect returned invalid JSON"); }
  assertJsonBounds(parsed);
  const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
  if (!isObject(parsed)) throw new Error("App Store Connect returned a body that is not a JSON object");
  // A member that is present but null reads as absent (JSON:API allows it); a
  // member of the WRONG type is a malformed envelope, never a usable one.
  const present = (v) => v !== undefined && v !== null;
  if (present(parsed.data) && !isObject(parsed.data) && !Array.isArray(parsed.data)) {
    throw new Error("App Store Connect envelope has a malformed data member");
  }
  if (present(parsed.errors) && !Array.isArray(parsed.errors)) {
    throw new Error("App Store Connect envelope has a malformed errors member");
  }
  if (present(parsed.included) && !Array.isArray(parsed.included)) {
    throw new Error("App Store Connect envelope has a malformed included member");
  }
  if (present(parsed.meta) && !isObject(parsed.meta)) {
    throw new Error("App Store Connect envelope has a malformed meta member");
  }
  return parsed;
}

// The next-page cursor of a collection.  ONLY an absent or null next link ends
// a walk: an empty string, a non-string value or a links member that is not an
// object is a malformed page, never the end of the inventory, so it fails closed
// instead of silently truncating the collection into a low answer.
export function readNextCursor(links) {
  if (links !== undefined && (links === null || typeof links !== "object" || Array.isArray(links))) {
    throw new TypeError("malformed pagination links");
  }
  const value = links?.next;
  if (value !== undefined && value !== null && (typeof value !== "string" || value.length === 0)) {
    throw new TypeError("malformed pagination cursor");
  }
  if (value == null) return "";
  if (!value.startsWith("/") && !/^https?:\/\//i.test(value)) {
    throw new TypeError("malformed pagination cursor");
  }
  resolveAscUrl(value);
  return value;
}

// ---------------------------------------------------------------------------
// THE AUTHENTICATED REQUEST
// ---------------------------------------------------------------------------
// The bearer token may only ever reach ONE origin.  Every path is resolved
// against it, an absolute URL naming another origin is refused before the
// request is built, redirects are never followed (fetch is asked for them
// manually) and a 3xx answer is a failure, so nothing can replay the credential
// to another host.  ASC_API_BASE re-pins that origin for the offline suites,
// which drive this client at a local server; it is the only override and it is
// already part of the client environment allowlist in ./asc-key.mjs.
function ascBaseOrigin() {
  const override = process.env.ASC_API_BASE;
  const apple = new URL(ASC_ORIGIN).origin;
  if (!override || override === apple || override === ASC_ORIGIN) return apple;
  let url;
  try { url = new URL(override); } catch { throw new Error("ASC_API_BASE is not a URL"); }
  if (!["http:", "https:"].includes(url.protocol) ||
      !["127.0.0.1", "[::1]"].includes(url.hostname) ||
      (override !== url.origin && override !== url.origin + "/")) {
    throw new Error("ASC_API_BASE must be the Apple HTTPS origin or a canonical loopback origin");
  }
  return url.origin;
}

export function resolveAscUrl(apiPath) {
  const base = ascBaseOrigin();
  let url;
  try { url = new URL(String(apiPath), `${base}/`); } catch { throw new Error("malformed App Store Connect path"); }
  if (url.origin !== base || url.username || url.password) {
    throw new Error("refusing to send the App Store Connect credential to another origin");
  }
  return url;
}

// Fetch exposes decoded bytes, even when the response was compressed or had
// no Content-Length.  Keep a single growing buffer bounded by the byte limit.
export async function readAscResponseText(body, limit = MAX_RESPONSE_BYTES) {
  if (!Number.isSafeInteger(limit) || limit < 0 || limit > MAX_RESPONSE_BYTES) {
    throw new RangeError("invalid App Store Connect response byte limit");
  }
  if (!body) return "";
  const reader = body.getReader();
  let bytes = new Uint8Array(0);
  let length = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return new TextDecoder().decode(bytes.subarray(0, length));
      const end = length + value.byteLength;
      if (end > limit) {
        await reader.cancel().catch(() => {});
        return null;
      }
      if (end > bytes.length) {
        const grown = new Uint8Array(Math.min(limit, Math.max(end, 4096, bytes.length * 2)));
        grown.set(bytes.subarray(0, length));
        bytes = grown;
      }
      bytes.set(value, length);
      length = end;
    }
  } finally {
    reader.releaseLock();
  }
}

// One authenticated request, with the raw answer.  The caller parses it.
async function ascFetch({ method, apiPath, jsonBody, token }) {
  const url = resolveAscUrl(apiPath);
  const res = await fetch(url, {
    method,
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json"
    },
    body: jsonBody ? jsonBody : undefined,
    redirect: "manual"
  });
  // A 3xx is never followed and never treated as an answer: the credential
  // stays on this origin and the caller sees a failure.
  const redirectRefused = res.status >= 300 && res.status < 400;
  const text = await readAscResponseText(res.body);
  return { status: res.status, ok: Boolean(res.ok) && !redirectRefused, redirectRefused, text };
}

// The parsed body of an answer, or a failure the caller must treat as
// unreadable: a refused redirect, a body over the byte limit, one that is not
// JSON, or one outside the bounds.  An EMPTY body is a real answer (a
// relationship POST answers 204), so it keeps its status and its ok.
function readAscBody({ status, ok, redirectRefused, text }) {
  if (redirectRefused) {
    return { status, ok: false, parsed: {}, text: "", error: "refusing to follow an App Store Connect redirect" };
  }
  if (text === null) {
    return { status, ok: false, parsed: {}, text: "", error: "App Store Connect response exceeds the byte limit" };
  }
  const raw = String(text ?? "");
  if (raw.trim() === "") return { status, ok, parsed: {}, text: raw };
  try {
    return { status, ok, parsed: parseAndValidateAscEnvelope(raw), text: raw };
  } catch (err) {
    return { status, ok: false, parsed: {}, text: "", error: err && err.message ? err.message : "unreadable App Store Connect response" };
  }
}

// What a failed WRITE means for the caller.  A write that never got an answer,
// a 408 and a 5xx may all have been applied, so they are ONE classification:
// outcome_unknown.  Any other non-success answer was refused, and an answer
// this client could not read is unknown too.  Reads are not classified.
const OUTCOME_UNKNOWN = "outcome_unknown";
function classifyWrite(method, { httpOk, status, bodyOk }) {
  if (String(method || "GET").toUpperCase() === "GET") return null;
  if (httpOk && bodyOk) return "applied";
  if (httpOk) return OUTCOME_UNKNOWN;
  if (!status || status === 408 || status >= 500) return OUTCOME_UNKNOWN;
  return "refused";
}

// An error that carries its own outcome, so a caller can say what a failed
// write means instead of guessing from a raw status.
function classifiedError(message, { outcome = null, status = 0, code = "" } = {}) {
  const error = new Error(message);
  error.name = "AscClientError";
  if (outcome) error.outcome = outcome;
  error.status = status;
  if (code) error.code = code;
  return error;
}

// Only the NAME of a caught error is ever recorded: a message can carry request
// data or a value from the answer, an error name cannot.
export function scrubbedErrorName(err) {
  const name = err && typeof err.name === "string" ? err.name : "";
  return /^[A-Za-z][A-Za-z0-9_]{0,39}$/.test(name) ? name : "network_error";
}

// ---------------------------------------------------------------------------
// CREDENTIAL SCAN FOR USER-SUPPLIED TEXT
// ---------------------------------------------------------------------------
// Release notes are rendered from commit subjects nobody reviewed and are then
// logged and (opt in) published to TestFlight, so the FULLY RENDERED body is
// scanned before the first log line and before any write.  A hit refuses the
// text with one field-specific code; the suspected value, and any prefix of it,
// is never echoed.  These are credential SHAPES, not entropy guesses: a commit
// subject is full of hashes and long identifiers, and a generic high-entropy
// rule would drop ordinary notes.
const CREDENTIAL_SHAPES = [
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/,
  /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/,
  /\bgh[pousr]_[A-Za-z0-9]{20,}\b/,
  /\bgithub_pat_[A-Za-z0-9_]{20,}\b/,
  /\bxox[abprs]-[A-Za-z0-9-]{10,}\b/,
  /\bsk-[A-Za-z0-9_-]{20,}\b/,
  /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/,
  /\bBearer\s+[A-Za-z0-9._~+/=-]{16,}/i,
  /\b(?:api[_-]?key|apikey|secret|token|password|passwd|pwd|credential|authorization|auth[_-]?token)\b\s*[:=]\s*["']?[A-Za-z0-9._~+/=-]{16,}/i,
  /\b[a-z][a-z0-9+.-]*:\/\/[^\s/@]+:[^\s/@]{6,}@[^\s/]+/i
];

// The refusal code for one field, or null when the text carries nothing
// credential-shaped.  The code names the FIELD and nothing else.
export function credentialRefusalCode(field, text) {
  const value = String(text ?? "");
  for (const shape of CREDENTIAL_SHAPES) {
    if (shape.test(value)) return `secret:${field}`;
  }
  return null;
}

// Every row of a collection, following links.next.  Never returns a partial list
// as if it were whole: a failed page, a malformed pager, a next link that leaves
// App Store Connect (the bearer token must not follow it), or more than
// ASC_MAX_PAGES pages all answer { ok: false }, and callers treat that as
// "unreadable".
export async function ascAllRows({ api, url }) {
  const rows = [];
  let next = url;
  for (let page = 0; page < ASC_MAX_PAGES && next; page++) {
    const res = await api("GET", next);
    if (!res.ok) return { ok: false, error: ascErrorText(res), rows: [] };
    rows.push(...ascRows(res));
    try {
      next = readNextCursor(res.parsed?.links);
    } catch {
      // A malformed pager is an unreadable collection, never the end of it.
      return { ok: false, error: "malformed pagination", rows: [] };
    }
  }
  if (next) return { ok: false, error: `more than ${ASC_MAX_PAGES} pages`, rows: [] };
  return { ok: true, rows };
}

// What may be said about a failed App Store Connect call: the HTTP status and
// Apple's stable error code, nothing else.  Free-form detail and title fields
// are not on the allowlist (they can carry request data), and a missing or
// non-token code reads as unknown_error.
export function ascErrorText(res) {
  const errors = Array.isArray(res?.parsed?.errors) ? res.parsed.errors : [];
  const e = errors.find((item) => item && typeof item === "object") || {};
  const code = typeof e.code === "string" && /^[A-Za-z0-9_.-]{1,64}$/.test(e.code) ? e.code : "unknown_error";
  return `HTTP ${res?.status ?? "unknown"} ${code}`;
}

export function maskEmail(email) {
  const [user, domain] = String(email).split("@");
  return `${String(user).slice(0, 1)}***@${domain}`;
}

// Put one email into one beta group.  Returns { ok, existing, res }.
//
// Tester records are PER APP on Apple's side: filter[email] on its own returns
// every record that email has across the team's apps, and adding another app's
// record to this app's group answers 409 STATE_ERROR "Tester(s) cannot be
// assigned" (seen live on 2026-10-09 for the owner's own address).  So:
//   - createFirst (the internal group path): POST /v1/betaTesters with the group
//     relationship.  For an existing address on THIS app Apple answers with that
//     app's own record, and for an App Store Connect user it makes an internal
//     tester.  Falls back to the lookup below if the create is refused.
//   - lookup: prefer a record already tied to this app (filter[apps]), then any
//     record with the address, then create.  filter[email] is an exact match, so
//     a tester stored with different letter case is missed and the create
//     answers 409; the case-insensitive search over the app's testers recovers it.
export async function addTesterToGroup({ api, appId, groupId, email, createFirst = false }) {
  const wanted = String(email).toLowerCase();
  const create = () => api("POST", "/v1/betaTesters", JSON.stringify({
    data: {
      type: "betaTesters",
      attributes: { email },
      relationships: { betaGroups: { data: [{ type: "betaGroups", id: groupId }] } }
    }
  }));
  let firstCreate = null;
  if (createFirst) {
    firstCreate = await create();
    if (firstCreate.ok) return { ok: true, existing: false, res: firstCreate };
  }
  const sameEmail = (t) => String(t.attributes?.email || "").toLowerCase() === wanted;
  let existing = ascRows(await api("GET", `/v1/betaTesters?filter[email]=${encodeURIComponent(email)}&filter[apps]=${appId}&limit=5`)).find(sameEmail);
  if (!existing) {
    existing = ascRows(await api("GET", `/v1/betaTesters?filter[email]=${encodeURIComponent(email)}&limit=5`)).find(sameEmail);
  }
  const addExisting = (tester) => api("POST", `/v1/betaGroups/${groupId}/relationships/betaTesters`,
    JSON.stringify({ data: [{ type: "betaTesters", id: tester.id }] }));
  const recoverFromCrossApp = async () => {
    const appTesters = await ascAllRows({ api, url: `/v1/betaTesters?filter[apps]=${appId}&limit=200&fields[betaTesters]=email` });
    const appScoped = appTesters.rows.find(sameEmail);
    if (!appScoped) return null;
    existing = appScoped;
    return addExisting(appScoped);
  };
  let res;
  if (existing) {
    res = await addExisting(existing);
    if (res.status === 409) {
      // The record we found is for another app; Apple refused to assign it.
      // Try the app-scoped lookup before giving up.
      const recovered = await recoverFromCrossApp();
      if (recovered) res = recovered;
    }
  } else if (firstCreate) {
    // createFirst already POSTed and failed.  A transient answer (429 or 5xx)
    // is worth one retry after a short wait - a permanent failure reuses the
    // outcome, and a 409 (either attempt) still gets the app-scoped recovery.
    res = firstCreate;
    if (res.status === 429 || res.status >= 500) {
      await new Promise((r) => setTimeout(r, 1500));
      res = await create();
      if (res.ok) return { ok: true, existing: false, res };
    }
    if (res.status === 409) {
      const recovered = await recoverFromCrossApp();
      if (recovered) res = recovered;
    }
  } else {
    res = await create();
    if (res.status === 409) {
      const recovered = await recoverFromCrossApp();
      if (recovered) res = recovered;
    }
  }
  return { ok: Boolean(res.ok || res.status === 204), existing: Boolean(existing), res };
}

// How many testers can install every build of the app without Beta App Review:
// the members of internal groups that have access to all builds.  Never throws;
// { ok:false } means the count could not be read, which is not the same as zero.
export async function countInternalTesters({ api, appId }) {
  const groupsRes = await api("GET", `/v1/apps/${appId}/betaGroups?limit=200&fields[betaGroups]=name,isInternalGroup,hasAccessToAllBuilds`);
  if (!groupsRes.ok) return { ok: false, error: ascErrorText(groupsRes), groups: 0, testers: 0 };
  const groups = ascRows(groupsRes).filter(
    (g) => g.attributes?.isInternalGroup === true && g.attributes?.hasAccessToAllBuilds === true
  );
  // One Set across ALL groups: a tester in two all-builds groups is one person.
  const seen = new Set();
  for (const g of groups) {
    const members = await ascAllRows({ api, url: `/v1/betaGroups/${g.id}/betaTesters?limit=200&fields[betaTesters]=email` });
    if (!members.ok) return { ok: false, error: members.error, groups: groups.length, testers: seen.size };
    for (const t of members.rows) seen.add(String(t.attributes?.email || "").toLowerCase());
  }
  return { ok: true, groups: groups.length, testers: seen.size };
}

// Make sure the app has an internal group with access to all builds, and that
// every standing email that is an App Store Connect user is in it.  Idempotent,
// ADD-ONLY (never removes a tester or a group), prints emails masked.  An
// existing all-builds internal group is reused whatever its name.  Emails that
// are not ASC users stay external-only: Apple refuses them in an internal group.
// Returns { groupId, created, added, alreadyIn, external, testers, warnings }.
export async function ensureInternalTesterGroup({ api, appId, emails, log, warn }) {
  const out = { groupId: null, created: false, added: 0, alreadyIn: 0, external: 0, testers: 0, warnings: 0 };
  const fail = (msg) => { out.warnings += 1; warn(msg); return out; };

  const groupsRes = await api("GET", `/v1/apps/${appId}/betaGroups?limit=200&fields[betaGroups]=name,isInternalGroup,hasAccessToAllBuilds`);
  if (!groupsRes.ok) return fail(`internal group list failed (${ascErrorText(groupsRes)})`);
  let group = ascRows(groupsRes).find(
    (g) => g.attributes?.isInternalGroup === true && g.attributes?.hasAccessToAllBuilds === true
  );
  if (group) {
    log(`reusing internal group "${group.attributes?.name}" id=${group.id}`);
  } else {
    const created = await api("POST", "/v1/betaGroups", JSON.stringify({
      data: {
        type: "betaGroups",
        attributes: { name: INTERNAL_GROUP_NAME, isInternalGroup: true, hasAccessToAllBuilds: true, feedbackEnabled: true },
        relationships: { app: { data: { type: "apps", id: appId } } }
      }
    }));
    if (created.ok) {
      group = created.parsed.data;
      out.created = true;
      log(`created internal group "${INTERNAL_GROUP_NAME}" id=${group.id} (all builds)`);
    } else {
      // A concurrent run can win the create between our list and our POST;
      // Apple then refuses ours with a name conflict.  Re-read and adopt the
      // group that landed rather than failing the sync (and orphaning the
      // loser's group).  Only a real failure still falls through to fail().
      const retry = await api("GET", `/v1/apps/${appId}/betaGroups?limit=200&fields[betaGroups]=name,isInternalGroup,hasAccessToAllBuilds`);
      group = retry.ok ? ascRows(retry).find(
        (g) => g.attributes?.isInternalGroup === true && g.attributes?.hasAccessToAllBuilds === true
      ) : null;
      if (!group) {
        return fail(`could not create internal group "${INTERNAL_GROUP_NAME}" (${ascErrorText(created)}); create it by hand in App Store Connect > TestFlight > Internal Testing`);
      }
      log(`internal group "${INTERNAL_GROUP_NAME}" created by a concurrent run; reusing id=${group.id}`);
    }
  }
  out.groupId = group.id;

  // Internal testers must be App Store Connect users.  Read the team's users to
  // know which standing emails qualify; when the list is unreadable, try them
  // all and let Apple answer.  Paginate so teams with >200 users are not silently
  // truncated (GH #1018: the internal group must hold every ASC standing email).
  // A failure on ANY page (or an oversized list) makes the list incomplete, so it
  // reads as unreadable (try every standing email), never as "everyone else is
  // not a user".
  const users = await ascAllRows({ api, url: "/v1/users?limit=200&fields[users]=username" });
  const usersReadable = users.ok;
  const ascUsers = new Set(users.rows.map((u) => String(u.attributes?.username || "").toLowerCase()));
  if (!usersReadable) log(`could not read App Store Connect users; trying every standing email`);

  const members = await ascAllRows({ api, url: `/v1/betaGroups/${group.id}/betaTesters?limit=200&fields[betaTesters]=email` });
  if (!members.ok) return fail(`could not list testers in internal group (${members.error}); not re-adding anyone`);
  const inGroup = new Set(members.rows.map((t) => String(t.attributes?.email || "").toLowerCase()));

  for (const email of emails) {
    const key = email.toLowerCase();
    if (inGroup.has(key)) {
      out.alreadyIn += 1;
      log(`${maskEmail(email)} already in internal group`);
      continue;
    }
    if (usersReadable && !ascUsers.has(key)) {
      out.external += 1;
      log(`${maskEmail(email)} is not an App Store Connect user; external group only`);
      continue;
    }
    // One tester's failure must never abort the batch: the remaining standing
    // emails are independent work, so a thrown request error is recorded (by
    // its scrubbed NAME only) and the loop continues.
    let added;
    try {
      added = await addTesterToGroup({ api, appId, groupId: group.id, email, createFirst: true });
    } catch (err) {
      fail(`could not add ${maskEmail(email)} to internal group (${scrubbedErrorName(err)})`);
      continue;
    }
    if (added.ok) {
      out.added += 1;
      inGroup.add(key);
      log(`added ${maskEmail(email)} to internal group`);
    } else {
      fail(`could not add ${maskEmail(email)} to internal group (${ascErrorText(added.res)})`);
    }
  }
  out.testers = inGroup.size;
  if (out.testers === 0) {
    fail("the internal group has no tester: none of the standing emails is an App Store Connect user, so nobody can install builds without Beta App Review.  Add an App Store Connect user to ASC_STANDING_TESTERS or to TestFlight > Internal Testing by hand");
  }
  return out;
}

// A failed or unreadable release-note write is THROWN, never swallowed: the
// caller has to be able to say the notes did not land, or may not have.  The
// message carries the HTTP status and the outcome, and nothing from Apple's
// answer.
function releaseNotesFailure(what, res) {
  const status = Number(res?.status) || 0;
  const outcome = res?.outcome || (!status || status === 408 || status >= 500 ? OUTCOME_UNKNOWN : "refused");
  return classifiedError(`release-notes: ${what} (HTTP ${status || "unknown"}, ${outcome})`, { outcome, status });
}

async function setWhatToTest({ api, buildId, appId, marketing }) {
  const mode = process.env.IOS_TF_RELEASE_NOTES;
  if (mode === "0") {
    console.error("release-notes: disabled (IOS_TF_RELEASE_NOTES=0)");
    return;
  }
  const repoRoot = process.env.IOS_TF_NOTES_REPO || "";
  const prevSha = process.env.IOS_TF_NOTES_PREV_SHA || "";
  const displayName = process.env.IOS_TF_NOTES_APP || "";
  const title = process.env.IOS_TF_RELEASE_TITLE || "";
  const iosPathPrefix = process.env.IOS_TF_NOTES_IOS_PREFIX || "";
  if (!repoRoot) {
    console.error("release-notes: IOS_TF_NOTES_REPO not set; skipping");
    return;
  }

  const { subjects, note } = gitSubjects(repoRoot, prevSha);
  if (note) console.error(`release-notes: ${note}`);
  const bodyText = buildReleaseNotes({
    marketing, displayName, title, subjects, iosPathPrefix, repoRoot, prevSha
  });

  // Scan the FULLY RENDERED body before the first log line and before any
  // write.  Commit subjects are user-supplied text, so a credential-shaped one
  // must never reach a log or TestFlight; the refusal names the field only, and
  // never the suspected value or a prefix of it.
  const refusal = credentialRefusalCode("release_notes", bodyText);
  if (refusal) {
    throw classifiedError(
      `release-notes: refused (${refusal}); the rendered body was not logged or written`,
      { code: refusal, outcome: "refused" }
    );
  }

  console.error("release-notes: rendered body follows");
  for (const line of bodyText.split("\n")) console.error(`release-notes:   ${line}`);

  // Final assertion on the FULLY RENDERED body. Skip the upload rather than
  // publish a violation; never fail the ship over it.
  if (AGENT_NAME_DENY.test(bodyText)) {
    console.error("release-notes: ERROR - an internal agent name survived into the rendered body; NOT uploading");
    return;
  }

  if (mode !== "1") {
    console.error("release-notes: DRY RENDER only (set IOS_TF_RELEASE_NOTES=1 to publish this to TestFlight)");
    return;
  }

  const existing = await api("GET", `/v1/builds/${buildId}/betaBuildLocalizations`);
  if (!existing.ok) {
    throw releaseNotesFailure("could not read localizations", existing);
  }
  const enUs = (existing.parsed.data || []).find((x) => x.attributes?.locale === "en-US");
  if (enUs) {
    const res = await api("PATCH", `/v1/betaBuildLocalizations/${enUs.id}`, JSON.stringify({
      data: { type: "betaBuildLocalizations", id: enUs.id, attributes: { whatsNew: bodyText } }
    }));
    if (!res.ok) throw releaseNotesFailure("update failed", res);
    console.error(`release-notes: updated en-US What to Test (${bodyText.length} chars)`);
    return;
  }
  // No row exists yet -- CREATE it. This POST shape was NOT verified against a
  // live write (no ASC write was performed while implementing this); treat the
  // first real run as the verification, and read the printed HTTP status.
  let res = await api("POST", "/v1/betaBuildLocalizations", JSON.stringify({
    data: {
      type: "betaBuildLocalizations",
      attributes: { locale: "en-US", whatsNew: bodyText },
      relationships: { build: { data: { type: "builds", id: buildId } } }
    }
  }));
  if (!res.ok && appId) {
    // Some apps are not localized to en-US; fall back to a locale the app has.
    const locales = await api("GET", `/v1/apps/${appId}/betaAppLocalizations`);
    const alt = (locales.parsed?.data || [])[0]?.attributes?.locale;
    if (alt && alt !== "en-US") {
      console.error(`release-notes: en-US rejected (HTTP ${res.status}); retrying with ${alt}`);
      res = await api("POST", "/v1/betaBuildLocalizations", JSON.stringify({
        data: {
          type: "betaBuildLocalizations",
          attributes: { locale: alt, whatsNew: bodyText },
          relationships: { build: { data: { type: "builds", id: buildId } } }
        }
      }));
    }
  }
  if (!res.ok) throw releaseNotesFailure("create failed", res);
  console.error(`release-notes: created What to Test (${bodyText.length} chars)`);
}

async function main() {
  const cred = resolveCredential();
  if (cred.error) {
    console.error(`asc-auth: ${cred.error}`);
    process.exit(1);
  }
  if (!cred.privateKeyPem) {
    console.error(
      "asc-auth: no App Store Connect credential found. Tried, in order:\n" +
      "  1) APPLE_API_KEY_ID / APPLE_API_ISSUER_ID / APPLE_API_KEY_P8_BASE64 in the environment\n" +
      "  2) ASC_KEY_ID / ASC_ISSUER_ID / ASC_KEY_P8 in the environment\n" +
      "  3) Fleet-OPS prod /asc through fleet-secrets\n" +
      "  A path in ASC_KEY_PATH is not a credential source:  the shell layer that owns the\n" +
      "  credential hands the key over in ASC_KEY_P8"
    );
    process.exit(1);
  }
  console.error(`asc-auth: using ${cred.source} (key id length ${cred.keyId.length})`);
  const token = signJwt({ keyId: cred.keyId, issuerId: cred.issuerId, privateKeyPem: cred.privateKeyPem });

  const [method, path, body, arg4, arg5] = process.argv.slice(2);
  if (!method || !path) {
    console.error("Usage: node asc-api.mjs <METHOD> <PATH> [JSON_BODY]");
    console.error("       node asc-api.mjs ensure-tf-ready <bundleId> <buildVersion> [marketingVersion] [appleId]");
    console.error("       node asc-api.mjs ensure-appstore-profiles <path-to-appstore-profiles.json>");
    console.error("       node asc-api.mjs ensure-standing-testers <appleId> [buildVersion]   (emails from ASC_STANDING_TESTERS)");
    console.error("       node asc-api.mjs latest-build-seq <bundleId> <prefix> [platform] [appleId]");
    console.error("       node asc-api.mjs latest-marketing-patch <bundleId> <prefix> [platform] [appleId]");
    console.error("       node asc-api.mjs build-floor <bundleId> <version> [platform] [appleId]");
    console.error("       node asc-api.mjs next-shared-build <bundleId> [pairedBundleId] [floor...] --merge-stamp <S>");
    console.error("       node asc-api.mjs plan-release-build <bundleId> [pairedBundleId] [floor...] --merge-stamp <S>");
    console.error("       node asc-api.mjs max-build <bundleId> [platform]");
    process.exit(1);
  }

  // One authenticated call.  The credential only ever reaches the pinned
  // origin, redirects are refused (ascFetch), the answer is capped and
  // validated before anything reads it (readAscBody), and a WRITE that may or
  // may not have been applied carries outcome_unknown.
  async function api(methodName, apiPath, jsonBody) {
    const verb = String(methodName || "GET").toUpperCase();
    let res;
    try {
      res = await ascFetch({ method: verb, apiPath, jsonBody, token });
    } catch (err) {
      if (verb === "GET") throw err;
      // A write whose answer never arrived may still have been applied.
      throw classifiedError(`App Store Connect ${verb} failed before an answer (network error)`, {
        outcome: OUTCOME_UNKNOWN,
        status: 0
      });
    }
    const out = readAscBody(res);
    const outcome = classifyWrite(verb, { httpOk: res.ok, status: res.status, bodyOk: out.ok });
    if (outcome) out.outcome = outcome;
    return out;
  }

  // The next page of a walk, or a refusal.  Only an absent or null cursor ends
  // a walk: a malformed pager must never truncate an inventory into a low
  // answer, so it exits "could not determine" instead.
  function nextPage(command, res) {
    try {
      return readNextCursor(res.parsed?.links);
    } catch {
      console.error(`${command}: malformed pagination; cannot verify the train`);
      process.exit(2);
    }
  }

  // filter[bundleId] is a PREFIX match on Apple's side (app.botfleet also
  // returns app.botfleet.macos), so always exact-match attributes.bundleId.
  // When the registry bundle is not registered yet but appleId is known, fall
  // back to GET /v1/apps/<appleId>.
  async function resolveAscAppId(bundleId, appleIdHint, logPrefix) {
    const hint = String(appleIdHint || process.env.ASC_APPLE_ID || "").trim();
    let appId = null;

    const apps = await ascGet(`/v1/apps?filter[bundleId]=${encodeURIComponent(bundleId)}&limit=50`);

    // A rejected key is not "app not found":  exit 4 so the ship refuses it.

    if (apps.status === 401 || apps.status === 403) {

      console.error(`${logPrefix || method}: App Store Connect rejected the API key (HTTP ${apps.status})`);

      process.exit(4);

    }
    if (apps.ok) {
      const exact = (apps.parsed.data || []).find(
        (a) => a?.attributes?.bundleId === bundleId
      );
      if (exact) {
        appId = exact.id;
      } else if ((apps.parsed.data || []).length) {
        console.error(
          `${logPrefix}: filter[bundleId]=${bundleId} returned ${apps.parsed.data.length} row(s) but no exact match` +
          ` (${apps.parsed.data.map((a) => a.attributes?.bundleId).join(", ")})`
        );
      }
    } else {
      console.error(`${logPrefix}: apps query failed (HTTP ${apps.status})`);
      return { appId: null, appsStatus: apps.status };
    }

    if (!appId && hint) {
      const byId = await ascGet(`/v1/apps/${encodeURIComponent(hint)}`);
      if (byId.ok && byId.parsed.data?.id) {
        appId = byId.parsed.data.id;
        const resolvedBundle = byId.parsed.data.attributes?.bundleId || "(unknown)";
        console.error(
          `${logPrefix}: bundle ${bundleId} not in ASC; using appleId ${hint} (${resolvedBundle})`
        );
      } else {
        console.error(
          `${logPrefix}: appleId fallback ${hint} failed (HTTP ${byId.status})`
        );
      }
    }

    // appsStatus is the HTTP code ONLY when the apps query itself failed (early
    // return above).  Reaching here means the query succeeded, so a null appId
    // is "not in ASC", not an HTTP error.
    return { appId, appsStatus: null };
  }

  // Highest N already used by the "<prefix>.N" MARKETING version train
  // (e.g. 1.0.7). This is what makes App Store Connect -- not a single unbacked
  // local file -- the source of truth for "what has already shipped", so a
  // lost/reset counter cannot silently reuse a version that ASC rejects as a
  // duplicate.
  //
  // WHICH ASC FIELD IS WHICH (verified against live data 2026-08-12):
  //   preReleaseVersions[].attributes.version = CFBundleShortVersionString
  //                                             (the MARKETING version, "1.0.7")
  //   builds[].attributes.version             = CFBundleVersion
  //                                             (the BUILD number, "202608120521")
  // ship-testflight.sh sequences the MARKETING version, so this must read
  // preReleaseVersions. Reading builds[].version only ever worked by accident,
  // during the window when the ship script wrote the same dotted string into
  // both fields. It was already silently wrong for socratic, whose newest
  // marketing version is 1.0.1 but whose build numbers are "2" / "1" /
  // "202608120212" -- none of which match "1.0.N", so ASC contributed 0 and
  // "verification" verified nothing.
  //
  // Build numbers are still scanned afterwards, purely so this can never report
  // a LOWER floor than the old behaviour did for an app whose build numbers do
  // happen to be dotted (congress 1.0.7/1.0.1, usage 1.0.1).
  //
  // stdout: the integer N (0 when the train has no versions yet). stderr: notes.
  // exit 0 = authoritative answer; exit 2 = could not determine (caller must
  // treat that as "unverified", NOT as zero).
  if (method === "latest-build-seq") {
    const bundleId = path;
    const prefix = body;
    if (!bundleId || !prefix) {
      console.error("Usage: node asc-api.mjs latest-build-seq <bundleId> <prefix> [platform] [appleId]");
      process.exit(2);
    }

    const appleIdHint = String(arg5 || process.env.ASC_APPLE_ID || "").trim();
    const { appId, appsStatus } = await resolveAscAppId(bundleId, appleIdHint, "latest-build-seq");
    if (!appId) {
      console.error(`latest-build-seq: app not found for bundle${appsStatus ? ` (HTTP ${appsStatus})` : ""}`);
      process.exit(2);
    }

    // Escape the prefix so "1.0" cannot match "120" via the regex dot.
    const escaped = prefix.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp(`^${escaped}\\.(\\d+)$`);

    let best = 0;
    const consider = (value) => {
      const m = re.exec(value || "");
      if (!m) return;
      const n = parseInt(m[1], 10);
      if (Number.isFinite(n) && n > best) best = n;
    };

    const platformArg = (arg4 || "").toUpperCase();
    const wantPlatform = (platformArg === "MACOS" || platformArg === "MAC_OS") ? "MAC_OS" : (platformArg === "IOS" ? "IOS" : null);

    // 1) Marketing version trains -- the authoritative record.
    let url = `/v1/preReleaseVersions?filter[app]=${appId}&limit=200`;
    let seenVersions = 0;
    for (let page = 0; page < 10 && url; page++) {
      const res = await api("GET", url);
      if (!res.ok) {
        console.error(`latest-build-seq: preReleaseVersions query failed (HTTP ${res.status})`);
        process.exit(2);
      }
      for (const v of res.parsed.data || []) {
        // If a specific platform is requested, filter by it. Default to IOS if unspecified.
        const plat = v.attributes?.platform || "IOS";
        if (wantPlatform ? plat !== wantPlatform : plat !== "IOS") continue;
        seenVersions++;
        consider(v.attributes?.version);
      }
      url = nextPage("latest-build-seq", res);
    }
    // A cursor still pending at the cap means the inventory is incomplete, and
    // an incomplete inventory must never authorize a duplicate build number.
    if (url) {
      console.error("latest-build-seq: incomplete preReleaseVersions pagination; cannot verify the train");
      process.exit(2);
    }

    // 2) Build numbers, so the floor can never regress below what the previous
    //    implementation reported.
    url = `/v1/builds?filter[app]=${appId}&sort=-uploadedDate&limit=200`;
    let seenBuilds = 0;
    for (let page = 0; page < 10 && url; page++) {
      const res = await api("GET", url);
      if (!res.ok) {
        console.error(`latest-build-seq: builds query failed (HTTP ${res.status})`);
        process.exit(2);
      }
      for (const b of res.parsed.data || []) {
        seenBuilds++;
        consider(b.attributes?.version);
      }
      url = nextPage("latest-build-seq", res);
    }
    if (url) {
      console.error("latest-build-seq: incomplete builds pagination; cannot verify the train");
      process.exit(2);
    }

    console.error(
      `latest-build-seq: ${seenVersions} marketing version(s) + ${seenBuilds} build(s) inspected; highest ${prefix}.N is N=${best}`
    );
    console.log(String(best));
    process.exit(0);
  }

  // Highest CFBundleVersion (build number) already uploaded to App Store
  // Connect for ONE EXACT marketing version (e.g. "1.0.5"), not a train.
  // latest-build-seq answers "highest N of the <prefix>.N train"; it discards
  // plain-integer build numbers, so it cannot see a legacy 12-digit UTC build
  // sitting inside a train. The --version override path needs exactly that
  // answer: Apple rejects a CFBundleVersion at or below one already uploaded
  // for the same CFBundleShortVersionString, and it rejects AFTER the full
  // archive+upload.
  //
  // stdout: the integer max build number (0 when the version has no builds
  // yet). stderr: notes. exit 0 = authoritative answer; exit 2 = could not
  // determine (caller must treat that as "unverified", NOT as zero).
  if (method === "latest-build-in-train") {
    const bundleId = path;
    const exactVersion = body;
    if (!bundleId || !exactVersion) {
      console.error("Usage: node asc-api.mjs latest-build-in-train <bundleId> <exactVersion> [platform] [appleId]");
      process.exit(2);
    }

    const appleIdHint = String(arg5 || process.env.ASC_APPLE_ID || "").trim();
    const { appId, appsStatus } = await resolveAscAppId(bundleId, appleIdHint, "latest-build-in-train");
    if (!appId) {
      console.error(`latest-build-in-train: app not found for bundle${appsStatus ? ` (HTTP ${appsStatus})` : ""}`);
      process.exit(2);
    }

    // Platform discipline: an explicit platform must be IOS or MAC_OS (anything
    // else is a caller bug, not an empty train -> exit 2). When it is omitted,
    // accept BOTH platforms: an empty answer must never come from a filter the
    // caller did not ask for, and over-raising the build number is the safe
    // direction to be wrong in.
    const platformArg = (arg4 || "").toUpperCase();
    let wantPlatform = null;
    if (platformArg) {
      if (platformArg === "MACOS" || platformArg === "MAC_OS") wantPlatform = "MAC_OS";
      else if (platformArg === "IOS") wantPlatform = "IOS";
      else {
        console.error(`latest-build-in-train: unknown platform "${arg4}" (want IOS or MACOS); cannot verify the train`);
        process.exit(2);
      }
    }

    // Segment-wise build ordering, because Apple compares CFBundleVersion by
    // integer segments and legacy fleet builds include dotted values ("1.0.7").
    // parseInt would truncate those to their first segment and under-report the
    // train maximum. Non-numeric segments compare 0.
    const segs = (v) => String(v || "").split(".").map((s) => {
      const n = parseInt(s, 10);
      return Number.isFinite(n) ? n : 0;
    });
    const cmpVersions = (a, b) => {
      const as = segs(a), bs = segs(b);
      for (let i = 0; i < Math.max(as.length, bs.length); i++) {
        const d = (as[i] || 0) - (bs[i] || 0);
        if (d) return d;
      }
      return 0;
    };

    let best = null;
    let seenBuilds = 0;
    let matchedTrain = 0;
    let url = `/v1/builds?filter[app]=${appId}&filter[preReleaseVersion.version]=${encodeURIComponent(exactVersion)}&include=preReleaseVersion&limit=200`;
    for (let page = 0; page < 10 && url; page++) {
      const res = await api("GET", url);
      if (!res.ok) {
        console.error(`latest-build-in-train: builds query failed (HTTP ${res.status})`);
        process.exit(2);
      }
      // Validate the page shape before trusting it: a malformed page must read
      // as "unverified" (exit 2), never as "train empty" (a false 0 floor).
      const body2 = res.parsed;
      if (!body2 || !Array.isArray(body2.data) || (body2.included !== undefined && !Array.isArray(body2.included))) {
        console.error("latest-build-in-train: malformed builds page from App Store Connect; cannot verify the train");
        process.exit(2);
      }
      const included = new Map();
      for (const inc of body2.included || []) {
        if (inc && inc.type === "preReleaseVersions" && inc.id) included.set(inc.id, inc.attributes || {});
      }
      for (const b of body2.data) {
        if (!b || typeof b !== "object") {
          console.error("latest-build-in-train: malformed build row from App Store Connect; cannot verify the train");
          process.exit(2);
        }
        seenBuilds++;
        // The exact-version check and the platform BOTH come from the included
        // preReleaseVersion, so an unresolvable one means this build cannot be
        // verified at all. Defaulting its platform to IOS could turn a Mac
        // train into a false "empty" answer; refuse instead.
        const prvId = b.relationships?.preReleaseVersion?.data?.id;
        const prv = prvId ? included.get(prvId) : null;
        if (!prv) {
          console.error(`latest-build-in-train: build ${b.id || "?"} has no verifiable preReleaseVersion; cannot verify the train`);
          process.exit(2);
        }
        // A preReleaseVersion of ANOTHER train is a known mismatch, not an
        // unverifiable answer: skip it.  The query already filters on the
        // exact version, so this only fires when that filter is looser than
        // exact, and a build from another train must never be counted.
        if (prv.version !== exactVersion) continue;
        const plat = prv.platform;
        if (!plat) {
          console.error(`latest-build-in-train: preReleaseVersion ${prvId} carries no platform; cannot verify the train`);
          process.exit(2);
        }
        if (wantPlatform && plat !== wantPlatform) continue;
        matchedTrain++;
        const v = String(b.attributes?.version || "");
        if (!v) continue;
        if (best === null || cmpVersions(v, best) > 0) best = v;
      }
      url = nextPage("latest-build-in-train", res);
    }
    // A cursor still pending at the cap means the train was not read whole, and
    // an unread train must never answer "no build yet".
    if (url) {
      console.error("latest-build-in-train: incomplete builds pagination; cannot verify the train");
      process.exit(2);
    }

    // The answer must be a plain integer the caller can bump: Apple orders
    // segment-wise, so first-segment+1 clears any dotted legacy value
    // ([2] > [1,0,7] under segment comparison).
    let out = "0";
    if (best !== null) {
      const first = parseInt(String(best).split(".")[0], 10);
      out = String(Number.isFinite(first) ? first : 0);
    }
    console.error(
      `latest-build-in-train: ${seenBuilds} build(s) inspected, ${matchedTrain} in train ${exactVersion}; highest CFBundleVersion is ${best ?? "none"}`
    );
    console.log(out);
    process.exit(0);
  }

  // -------------------------------------------------------------------------
  // VERSION NUMBERING (owner directive 2026-10-24, AFC-517)
  // -------------------------------------------------------------------------
  // These two commands feed scripts/ios-fleet/ship-testflight.sh.  The RULES
  // live in ./version-plan.mjs (pure, no I/O); this client only reads the App
  // Store Connect state they need.
  //
  //   latest-marketing-patch  one less than the next FREE patch on a train (P, so P + 1 is free);
  //                          drift trains (a <prefix>.N train holding build
  //                          "N") ignored
  //   build-floor             the build number the next ship has to exceed
  //
  // Both take the same optional platform and appleId hint latest-build-seq
  // takes:  the bundle in apps.json is the ASC record, and the hint is the
  // fallback for a bundle the filter does not resolve.

  // The App Store Connect platform key.  "MACOS" and "MAC_OS" are the same
  // platform; anything else is a caller bug, not an empty train, so it must
  // never be guessed into a filter that answers "nothing there".
  function ascPlatform(arg) {
    const key = String(arg || "").toUpperCase();
    if (!key) return "IOS";
    if (key === "MACOS" || key === "MAC_OS") return "MAC_OS";
    if (key === "IOS") return "IOS";
    return null;
  }

  // The trains of an app: the TestFlight version strings and the builds each
  // one holds.  `include=builds` puts the build records in `included`.

  // Every App Store Connect read below goes through ascGet:  a throttled (429),
  // 5xx or network-failed answer is retried with backoff, because these
  // queries gate every ship and one rate-limit blip must not fail it.
  async function ascGet(url) {
    // A dropped connection or DNS failure makes fetch throw rather than
    // return a status, so a throw counts as a retryable failure too; the last
    // one is re-thrown.
    const once = async (last) => {
      try {
        return await api("GET", url);
      } catch (err) {
        if (last) throw err;
        return { ok: false, status: 0, networkError: true, parsed: {} };
      }
    };
    let res = await once(false);
    for (let attempt = 1; attempt <= 3 && !res.ok && (!res.status || res.status === 429 || res.status >= 500); attempt++) {
      await new Promise((resolve) => setTimeout(resolve, 500 * 2 ** attempt));
      res = await once(attempt === 3);
    }
    return res;
  }

  // A rejected credential (401/403) exits 4, not 2, so the ship script can
  // refuse it even under --allow-unverified-seq.
  const failExit = (status) => process.exit(status === 401 || status === 403 ? 4 : 2);

  // App Store Connect data is checked before it is used:  a version string
  // that is not dotted integers would misclassify drift trains, so a
  // malformed record fails the query instead of being guessed at.
  const ASC_VERSION_RE = /^\d+(\.\d+)*$/;
  // v === String(v) admits only a primitive string (a number or null fails).
  const validVersion = (v) => v === String(v) && ASC_VERSION_RE.test(v);

  // Every build of one train, page by page.  Used when the train's inline
  // build list is truncated, so a drift train is never mistaken for an
  // empty one.
  async function trainBuildVersions(trainId) {
    const out = [];
    let url = `/v1/preReleaseVersions/${encodeURIComponent(trainId)}/builds?limit=200`;
    for (let page = 0; page < 50 && url; page++) {
      const res = await ascGet(url);
      if (!res.ok) return { ok: false, status: res.status, builds: out };
      for (const b of res.parsed.data || []) {
        const bv = b?.attributes?.version;
        if (!validVersion(bv)) return { ok: false, status: `malformed build ${b?.id || "?"}`, builds: out };
        out.push(bv);
      }
      let next;
      try {
        next = readNextCursor(res.parsed?.links);
      } catch {
        return { ok: false, status: "malformed pagination", builds: out };
      }
      url = next;
    }
    if (url) return { ok: false, status: "build list longer than 50 pages", builds: out };
    return { ok: true, status: 200, builds: out };
  }
  async function fetchTrains(appId, platform) {
    const trains = [];
    const buildVersionById = new Map();
    let url =
      `/v1/preReleaseVersions?filter[app]=${appId}` +
      `&filter[platform]=${encodeURIComponent(platform)}` +
      `&include=builds&limit=200&limit[builds]=50`;
    for (let page = 0; page < 10 && url; page++) {
      const res = await ascGet(url);
      if (!res.ok) return { ok: false, status: res.status, trains };
      for (const inc of res.parsed.included || []) {
        if (inc && inc.type === "builds") {
          if (!validVersion(inc.attributes?.version)) {
            return { ok: false, status: `malformed build ${inc.id || "?"}`, trains };
          }
          buildVersionById.set(inc.id, inc.attributes.version);
        }
      }
      for (const v of res.parsed.data || []) {
        if (!validVersion(v?.attributes?.version)) {
          return { ok: false, status: `malformed preReleaseVersion ${v?.id || "?"}`, trains };
        }
        const rel = v.relationships?.builds;
        const ids = (rel?.data || []).map((b) => b && b.id).filter(Boolean);
        let builds = ids.map((id) => buildVersionById.get(id)).filter((x) => x !== undefined);
        // The inline list stops at limit[builds]; when it is cut short (or a
        // build record is missing from `included`), read the whole train.
        const total = rel?.meta?.paging?.total;
        if (builds.length < ids.length || (Number.isInteger(total) && total > ids.length)) {
          const full = await trainBuildVersions(v.id);
          if (!full.ok) return { ok: false, status: full.status, trains };
          builds = full.builds;
        }
        trains.push({ version: v.attributes.version, builds });
      }
      let next;
      try {
        next = readNextCursor(res.parsed?.links);
      } catch {
        return { ok: false, status: "malformed pagination", trains };
      }
      url = next;
    }
    if (url) return { ok: false, status: "more than 10 pages of trains", trains };
    return { ok: true, status: 200, trains };
  }

  // Highest patch already used on the <prefix> train, drift trains ignored.
  if (method === "latest-marketing-patch") {
    const bundleId = path;
    const prefix = body;
    const platform = ascPlatform(arg4);
    if (!bundleId || !prefix) {
      console.error("Usage: node asc-api.mjs latest-marketing-patch <bundleId> <prefix> [platform=IOS] [appleId]");
      process.exit(2);
    }
    if (!platform) {
      console.error(`latest-marketing-patch: unknown platform "${arg4}" (want IOS or MACOS)`);
      process.exit(2);
    }

    const appleIdHint = String(arg5 || process.env.ASC_APPLE_ID || "").trim();
    const { appId, appsStatus } = await resolveAscAppId(bundleId, appleIdHint, "latest-marketing-patch");
    if (!appId) {
      console.error(`latest-marketing-patch: app not found for bundle${appsStatus ? ` (HTTP ${appsStatus})` : ""}`);
      process.exit(2);
    }

    // 1) The App Store versions.  They are never ignored:  a version that is
    //    on sale counts even when no TestFlight train carries it.
    const storeRes = await ascGet(`/v1/apps/${appId}/appStoreVersions?filter[platform]=${encodeURIComponent(platform)}&limit=200`
    );
    if (!storeRes.ok) {
      console.error(`latest-marketing-patch: appStoreVersions query failed (HTTP ${storeRes.status})`);
      failExit(storeRes.status);
    }
    const appStoreVersions = (storeRes.parsed.data || [])
      .map((v) => v?.attributes?.versionString);
    const badStore = appStoreVersions.findIndex((v) => !validVersion(v));
    if (badStore !== -1) {
      console.error(`latest-marketing-patch: malformed App Store version ${JSON.stringify(appStoreVersions[badStore] ?? null)}`);
      process.exit(2);
    }

    // 2) The TestFlight trains and their builds.
    const trainRes = await fetchTrains(appId, platform);
    if (!trainRes.ok) {
      console.error(`latest-marketing-patch: preReleaseVersions query failed (HTTP ${trainRes.status})`);
      failExit(trainRes.status);
    }
    const trains = trainRes.trains;

    // Print one less than the next FREE patch, so the caller's P + 1 never
    // lands on a patch a drift train already holds (see nextMarketingPatch).
    const patch = nextMarketingPatch({ prefix, appStoreVersions, trains }) - 1;
    const drift = trains.filter((t) => isDriftTrain(t.version, t.builds, prefix)).map((t) => t.version);

    console.error(
      `latest-marketing-patch: ${appStoreVersions.length} App Store version(s) + ${trains.length} train(s) ` +
      `inspected on ${platform}; next free ${prefix}.N is N=${patch + 1} (printed as ${patch}, so the caller's P + 1 lands on it)`
    );
    if (drift.length) {
      const shown = drift.slice(0, 5).join(", ");
      console.error(
        `latest-marketing-patch: ignored ${drift.length} drift train(s) (a ${prefix}.N train holding build "N"): ${shown}` +
        (drift.length > 5 ? ", ..." : "")
      );
    }
    console.log(String(patch));
    process.exit(0);
  }

  // The build number the next ship has to exceed:  every build already in the
  // target train, plus the app's plain-integer builds below 1000000000 (every
  // build on macOS, where build numbers grow across all trains).
  if (method === "build-floor") {
    const bundleId = path;
    const version = body;
    const platform = ascPlatform(arg4);
    if (!bundleId || !version) {
      console.error("Usage: node asc-api.mjs build-floor <bundleId> <version> [platform=IOS] [appleId]");
      process.exit(2);
    }
    if (!platform) {
      console.error(`build-floor: unknown platform "${arg4}" (want IOS or MACOS)`);
      process.exit(2);
    }

    const appleIdHint = String(arg5 || process.env.ASC_APPLE_ID || "").trim();
    const { appId, appsStatus } = await resolveAscAppId(bundleId, appleIdHint, "build-floor");
    if (!appId) {
      console.error(`build-floor: app not found for bundle${appsStatus ? ` (HTTP ${appsStatus})` : ""}`);
      process.exit(2);
    }

    const trainBuilds = [];
    let url =
      `/v1/builds?filter[app]=${appId}` +
      `&filter[preReleaseVersion.version]=${encodeURIComponent(version)}` +
      `&filter[preReleaseVersion.platform]=${encodeURIComponent(platform)}&limit=200`;
    for (let page = 0; page < 10 && url; page++) {
      const res = await ascGet(url);
      if (!res.ok) {
        console.error(`build-floor: train builds query failed (HTTP ${res.status})`);
        failExit(res.status);
      }
      for (const b of res.parsed.data || []) {
        if (!validVersion(b?.attributes?.version)) {
          console.error(`build-floor: malformed build ${b?.id || "?"}`);
          process.exit(2);
        }
        trainBuilds.push(b.attributes.version);
      }
      url = nextPage("build-floor", res);
    }
    // A cursor still pending at the cap means the train was not read whole.
    if (url) {
      console.error("build-floor: incomplete train builds pagination; cannot verify the floor");
      process.exit(2);
    }

    const appBuilds = [];
    url =
      `/v1/builds?filter[app]=${appId}` +
      `&filter[preReleaseVersion.platform]=${encodeURIComponent(platform)}` +
      `&sort=-uploadedDate&limit=200`;
    for (let page = 0; page < 10 && url; page++) {
      const res = await ascGet(url);
      if (!res.ok) {
        console.error(`build-floor: app builds query failed (HTTP ${res.status})`);
        failExit(res.status);
      }
      for (const b of res.parsed.data || []) {
        if (!validVersion(b?.attributes?.version)) {
          console.error(`build-floor: malformed build ${b?.id || "?"}`);
          process.exit(2);
        }
        appBuilds.push(b.attributes.version);
      }
      url = nextPage("build-floor", res);
    }
    // A cursor still pending at the cap means the app inventory was not read
    // whole, and a partial inventory must never raise the floor.
    if (url) {
      console.error("build-floor: incomplete app builds pagination; cannot verify the floor");
      process.exit(2);
    }

    const floor = buildFloor({ trainBuilds, appBuilds, platform });
    const trainFloor = buildFloor({ trainBuilds, appBuilds: [], platform });
    const appFloor = buildFloor({ trainBuilds: [], appBuilds, platform });
    // The note is machine-readable:  the shell layer splits it into the two
    // floors it prints in the version-plan log line.
    console.error(`build-floor: train=${trainFloor} app=${appFloor} -> floor=${floor}`);
    console.log(String(floor));
    process.exit(0);
  }

  // Every build of one app on one platform, fully paged (expired builds are
  // still builds:  the endpoint returns them and they join the inventory).
  // Shared by the release planner below and by max-build.  Never returns a
  // partial list as if it were whole:  a failed page, a malformed pager, or
  // more than 100 pages fails the query, never truncates the inventory into
  // a low build.
  async function allBuilds(forAppId, platform, command) {
    const out = [];
    let url = `/v1/builds?filter[app]=${forAppId}&filter[preReleaseVersion.platform]=${platform}&limit=200`;
    for (let page = 0; page < 100 && url; page++) {
      const res = await ascGet(url);
      if (!res.ok || !Array.isArray(res.parsed?.data)) {
        console.error(`${command}: inventory unavailable`);
        failExit(res.status);
      }
      for (const b of res.parsed.data) out.push(b?.attributes?.version);
      // The pager shape is checked before links.next is read:  a malformed
      // page must fail the query, never truncate the inventory into a low
      // build.  Only an absent or null cursor ends the walk.
      const parsed = res.parsed;
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        console.error(`${command}: malformed pagination`);
        process.exit(2);
      }
      let next = "";
      try {
        next = readNextCursor(parsed.links);
      } catch {
        console.error(`${command}: malformed pagination`);
        process.exit(2);
      }
      url = next;
    }
    if (url) {
      console.error(`${command}: incomplete pagination`);
      process.exit(2);
    }
    return out;
  }

  // Read-only, fully paged shared merge-timestamp build (owner, Oct 29 2026):
  // build = max(S, M + 1), where S is the --merge-stamp (the HEAD committer
  // date in America/Chicago as YYYYMMDDHHMM) and M is the highest first
  // numeric component among EVERY build of the app on iOS and of its paired
  // macOS app (all trains, expired included, old timestamp-style builds
  // included) plus every extra floor.  The rule lives in ./shared-build.mjs;
  // this client only reads the App Store Connect state it needs.
  //
  // plan-release-build is the release planner:  the release workflow runs it
  // ONCE per release (the plan-build job) and hands the one value to every
  // platform ship job.  next-shared-build is the same command under its
  // original name.
  if (method === "next-shared-build" || method === "plan-release-build") {
    const rawArgs = process.argv.slice(3);
    let mergeStamp = "";
    const positional = [];
    for (let i = 0; i < rawArgs.length; i++) {
      if (rawArgs[i] === "--merge-stamp") {
        mergeStamp = rawArgs[i + 1] || "";
        i++;
      } else {
        positional.push(rawArgs[i]);
      }
    }
    const bundleId = positional[0] || "";
    const rest = positional.slice(1);
    if (!bundleId) {
      console.error(`Usage: node asc-api.mjs ${method} <bundleId> [pairedBundleId] [floor...] --merge-stamp <S>`);
      process.exit(2);
    }
    if (!/^[1-9][0-9]{11}$/.test(mergeStamp)) {
      console.error(`${method}: --merge-stamp <S> is required (12 digits ^[1-9][0-9]{11}$: the HEAD committer date in America/Chicago as %Y%m%d%H%M)`);
      process.exit(2);
    }
    // A pure-integer second arg is a floor, not a bundle id (bundle ids are
    // never bare integers), so a caller with no paired app passes only floors.
    let macBundleId = "";
    let floorArgs = [];
    if (rest.length > 0) {
      if (/^[0-9]+$/.test(rest[0])) floorArgs = rest;
      else { macBundleId = rest[0] || ""; floorArgs = rest.slice(1); }
    }
    const extraFloors = [];
    for (const f of floorArgs) {
      if (!/^[0-9]+$/.test(f) || !Number.isSafeInteger(Number(f))) {
        console.error(`${method}: floor ${JSON.stringify(f)} is not a non-negative safe integer`);
        process.exit(2);
      }
      extraFloors.push(Number(f));
    }
    const resolved = await resolveAscAppId(bundleId, "", method);
    if (!resolved.appId) {
      console.error(`${method}: app not found`);
      process.exit(2);
    }
    let macAppId = "";
    if (macBundleId && macBundleId !== bundleId) {
      const macResolved = await resolveAscAppId(macBundleId, "", method);
      if (!macResolved.appId) {
        console.error(`${method}: paired app not found`);
        process.exit(2);
      }
      macAppId = macResolved.appId;
    }
    // One build per app across iOS and macOS:  when the paired bundle id
    // resolves to a different app, both platforms of both apps join it
    // (iosBuilds = IOS(app)+IOS(paired), macBuilds = MAC_OS(app)+
    // MAC_OS(paired)).  The inventories are independent, so they are fetched
    // concurrently; each keeps the 100-page cap and fails closed past it
    // (see allBuilds), never truncates.
    let iosBuilds;
    let macBuilds;
    if (macAppId) {
      const [appIos, appMac, pairedIos, pairedMac] = await Promise.all([
        allBuilds(resolved.appId, "IOS", method),
        allBuilds(resolved.appId, "MAC_OS", method),
        allBuilds(macAppId, "IOS", method),
        allBuilds(macAppId, "MAC_OS", method)
      ]);
      iosBuilds = appIos.concat(pairedIos);
      macBuilds = appMac.concat(pairedMac);
    } else {
      const [appIos, appMac] = await Promise.all([
        allBuilds(resolved.appId, "IOS", method),
        allBuilds(resolved.appId, "MAC_OS", method)
      ]);
      iosBuilds = appIos;
      macBuilds = appMac;
    }
    try {
      const planned = nextSharedBuild({ iosBuilds, macBuilds, extraFloors, complete: true, mergeStamp });
      console.error(`${method}: ${iosBuilds.length} iOS build(s) + ${macBuilds.length} macOS build(s) inspected; merge stamp ${mergeStamp}; next is ${planned.build}`);
      console.log(planned.build);
    } catch (error) {
      console.error(`${method}: ${error.message}`);
      process.exit(3);
    }
    process.exit(0);
  }

  // The highest first numeric component among the builds of ONE app record on
  // ONE platform (all trains, expired included).  Fixed-mode --build
  // validation:  the planned value may equal the paired platform's build, but
  // it must exceed this platform's max.  Prints the max, or 0 when the app
  // has no build on the platform yet.  stdout is the answer; exit 0 is
  // authoritative, anything else is "unverified", never zero.
  if (method === "max-build") {
    const bundleId = path;
    const platform = ascPlatform(body);
    if (!bundleId) {
      console.error("Usage: node asc-api.mjs max-build <bundleId> [platform=IOS]");
      process.exit(2);
    }
    if (!platform) {
      console.error(`max-build: unknown platform "${body}" (want IOS or MACOS)`);
      process.exit(2);
    }
    const resolved = await resolveAscAppId(bundleId, "", "max-build");
    if (!resolved.appId) {
      console.error("max-build: app not found");
      process.exit(2);
    }
    const builds = await allBuilds(resolved.appId, platform, "max-build");
    let max = -1n;
    for (const value of builds) {
      if (!validVersion(value)) {
        console.error(`max-build: malformed build ${JSON.stringify(value ?? null)}; cannot verify the max`);
        process.exit(2);
      }
      const first = BigInt(String(value).split(".")[0]);
      if (first > max) max = first;
    }
    const out = max < 0n ? "0" : String(max);
    console.error(`max-build: ${builds.length} ${platform} build(s) inspected; max is ${out}`);
    console.log(out);
    process.exit(0);
  }

  // After upload: find THE BUILD THIS RUN JUST UPLOADED, declare export
  // compliance on it, set its TestFlight "What to Test" notes, and wait until
  // internal testers can actually install it.
  //
  // WHY THE BUILD VERSION IS A REQUIRED ARGUMENT (defect found 2026-08-13):
  // this used to do
  //     GET /v1/builds?filter[app]=<id>&sort=-uploadedDate&limit=1
  // and assume "newest" was the build the run had just uploaded. It never is.
  // ASC ingestion is asynchronous, so for the first minutes after an upload the
  // new build has NO record at all -- the newest build is the PREVIOUS ship,
  // which is already VALID and already IN_BETA_TESTING. So the compliance PATCH
  // was a no-op on an old build and the readiness poll returned success on poll
  // 1, printing "TestFlight internal testers can install this build" about a
  // build it had never inspected.
  //
  // Reproduced from two ships on 2026-08-13:
  //   usage       archive CURRENT_PROJECT_VERSION=202608131759
  //               ensure-tf-ready.json version=202608130439  (13h older)
  //   usage-local archive CURRENT_PROJECT_VERSION=202608131801
  //               ensure-tf-ready.json version=202608130441  (previous ship)
  //
  // CFBundleVersion is known exactly at archive time (ship-testflight.sh passes
  // it to xcodebuild as CURRENT_PROJECT_VERSION) and ASC ingests it verbatim as
  // builds[].attributes.version, so it is an exact key. There is deliberately NO
  // "newest build" fallback: that fallback IS the defect.
  //
  // Exit codes: 0 ready | 2 usage/API error | 3 readiness timeout (build found,
  // still processing) | 4 the uploaded build never appeared within the discovery
  // budget, so compliance was NOT declared on it | 5 the build is ready but the
  // app has no internal tester who could install it (see countInternalTesters) |
  // 6 the build is ready but the internal-tester count could not be read, so
  // whether anyone can install it is unverified.
  if (method === "ensure-appstore-profiles") {
    const mapPath = path;
    if (!mapPath) {
      console.error("Usage: node asc-api.mjs ensure-appstore-profiles <path-to-appstore-profiles.json>");
      process.exit(2);
    }
    // Hand-written boundary checks rather than zod, on purpose: this client is
    // dependency-free (see header) and hosted ios-ship runs it with plain
    // `node` before any `pnpm install`, so `import "zod"` would fail with
    // ERR_MODULE_NOT_FOUND and break every ship.  Same reasoning as
    // scripts/ci-build-resolver.mjs and scripts/update-botfleet-mac.mjs.
    /* oxlint-disable anti-slop/no-runtime-typeof -- hand-written boundary parse; zod is not installed on the ios-ship runner (see comment above). */
    const BUNDLE_ID_RE = /^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/;
    const isPlainObject = (v) => Object.prototype.toString.call(v) === "[object Object]";
    const isNonEmptyString = (v) => typeof v === "string" && v.trim().length > 0;
    const apiRows = (res, key) => {
      const rows = isPlainObject(res.parsed) ? res.parsed[key] : undefined;
      if (rows === undefined) return [];
      if (!Array.isArray(rows)) {
        console.error(`ensure-appstore-profiles: unexpected App Store Connect response shape (${key} is not an array)`);
        process.exit(2);
      }
      return rows.filter(isPlainObject);
    };
    let want;
    try {
      want = JSON.parse(readFileSync(mapPath, "utf8"));
    } catch (err) {
      console.error(`ensure-appstore-profiles: cannot read map: ${err && err.message ? err.message : err}`);
      process.exit(2);
    }
    if (!isPlainObject(want) || !Object.keys(want).length) {
      console.error("ensure-appstore-profiles: map must be a non-empty {bundleId: profileName} object");
      process.exit(2);
    }
    for (const [bundleId, profileName] of Object.entries(want)) {
      if (!BUNDLE_ID_RE.test(bundleId) || !isNonEmptyString(profileName)) {
        console.error(
          `ensure-appstore-profiles: invalid map entry ${JSON.stringify(bundleId)}: keys must be bundle ids and values non-empty profile names`
        );
        process.exit(2);
      }
    }
    /* oxlint-enable anti-slop/no-runtime-typeof */

    function installedCodesigningSha1s() {
      try {
        const out = execFileSync("security", ["find-identity", "-v", "-p", "codesigning"], {
          encoding: "utf8",
          stdio: ["ignore", "pipe", "pipe"],
          timeout: 30000
        });
        const shas = [];
        for (const line of out.split("\n")) {
          const m = line.match(/^\s*\d+\)\s+([0-9A-F]{40})\s+"/i);
          if (m) shas.push(m[1].toUpperCase());
        }
        return shas;
      } catch {
        return [];
      }
    }

    function certSha1FromContent(b64) {
      if (!b64) return null;
      try {
        const der = Buffer.from(b64, "base64");
        return createHash("sha1").update(der).digest("hex").toUpperCase();
      } catch {
        return null;
      }
    }

    const installed = new Set(installedCodesigningSha1s());
    if (installed.size === 0) {
      console.error("ensure-appstore-profiles: no codesigning identities in keychain (import IOS_CERT_* first)");
      process.exit(2);
    }

    const certRes = await api("GET", "/v1/certificates?filter[certificateType]=DISTRIBUTION&limit=200");
    if (!certRes.ok) {
      console.error(`ensure-appstore-profiles: certificate list failed (HTTP ${certRes.status})`);
      process.exit(2);
    }
    let distCertId = null;
    for (const row of apiRows(certRes, "data")) {
      const sha = certSha1FromContent(row.attributes?.certificateContent);
      if (sha && installed.has(sha)) {
        distCertId = row.id;
        console.error(`ensure-appstore-profiles: using distribution certificate id=${distCertId} (sha1=${sha})`);
        break;
      }
    }
    if (!distCertId) {
      console.error("ensure-appstore-profiles: no App Store Connect DISTRIBUTION certificate matches an installed identity");
      process.exit(2);
    }

    const profRes = await api("GET", "/v1/profiles?filter[profileType]=IOS_APP_STORE&limit=200&include=bundleId");
    if (!profRes.ok) {
      console.error(`ensure-appstore-profiles: profile list failed (HTTP ${profRes.status})`);
      process.exit(2);
    }
    const bundleIdByResource = new Map();
    for (const inc of apiRows(profRes, "included")) {
      if (inc.type === "bundleIds") {
        bundleIdByResource.set(inc.id, inc.attributes?.identifier);
      }
    }
    const activeByBundleAndName = new Map();
    for (const row of apiRows(profRes, "data")) {
      const rel = row.relationships?.bundleId?.data?.id;
      const identifier = bundleIdByResource.get(rel);
      const attrs = row.attributes || {};
      if (!identifier || attrs.profileState !== "ACTIVE") continue;
      activeByBundleAndName.set(`${identifier}\0${attrs.name}`, row);
    }

    for (const [bundleId, profileName] of Object.entries(want)) {
      const key = `${bundleId}\0${profileName}`;
      if (activeByBundleAndName.has(key)) {
        console.error(`ensure-appstore-profiles: reusing ACTIVE profile name=${profileName} bundle=${bundleId}`);
        continue;
      }

      const bidRes = await api("GET", `/v1/bundleIds?filter[identifier]=${encodeURIComponent(bundleId)}&limit=5`);
      if (!bidRes.ok) {
        console.error(`ensure-appstore-profiles: bundleId lookup failed for ${bundleId} (HTTP ${bidRes.status})`);
        process.exit(2);
      }
      const bundleRow = apiRows(bidRes, "data").find((r) => r.attributes?.identifier === bundleId);
      if (!bundleRow) {
        console.error(`ensure-appstore-profiles: bundle id ${bundleId} not registered in App Store Connect`);
        process.exit(2);
      }

      const body = JSON.stringify({
        data: {
          type: "profiles",
          attributes: {
            name: profileName,
            profileType: "IOS_APP_STORE"
          },
          relationships: {
            bundleId: { data: { type: "bundleIds", id: bundleRow.id } },
            certificates: { data: [{ type: "certificates", id: distCertId }] }
          }
        }
      });
      const created = await api("POST", "/v1/profiles", body);
      if (!created.ok) {
        const err = (created.parsed.errors || [])[0] || {};
        console.error(
          `ensure-appstore-profiles: create failed for ${bundleId} name=${profileName} (HTTP ${created.status} ${err.code || err.title || ""})`
        );
        process.exit(2);
      }
      console.error(`ensure-appstore-profiles: created profile name=${profileName} bundle=${bundleId}`);
    }
    process.exit(0);
  }

  // ensure-standing-testers <appleId> [buildVersion]
  //
  // The fleet's standing TestFlight testers (asc-standing-testers skill) must
  // sit in an EXTERNAL beta group of every fleet iOS app and get each new
  // build.  The emails come from ASC_STANDING_TESTERS (comma/space separated,
  // a GitHub secret), never from a file in this public repo, and are printed
  // masked only.  Idempotent: reuses the external group, existing tester
  // records and existing group/build links.  Only ever ADDS the listed
  // emails; never removes or invites anyone else.  When the build needs Beta
  // App Review for external testing it submits it (real submission, nothing
  // faked) and reports Apple's error verbatim if the app record is missing
  // review data.
  //
  // Exit codes: 0 everything in place | 3 partial (warnings printed) |
  // 2 usage / config error.  The ship workflow treats non-zero as a loud
  // warning and never fails the TestFlight ship on it.
  if (method === "ensure-standing-testers") {
    const appId = String(path || "").trim();
    const wantBuild = String(body || "").trim();
    const prefix = "standing-testers";
    // Hand-written parse, not zod: see ensure-appstore-profiles above.
    const EMAIL_RE = /^[^\s@,]+@[^\s@,]+\.[^\s@,]+$/;
    const raw = String(process.env.ASC_STANDING_TESTERS || "");
    let emails = [...new Set(raw.split(/[\s,;]+/).map((e) => e.trim().toLowerCase()).filter(Boolean))];
    const mask = maskEmail;
    if (!/^\d+$/.test(appId)) {
      console.error(`${prefix}: usage: node asc-api.mjs ensure-standing-testers <appleId> [buildVersion]`);
      process.exit(2);
    }
    const rows = ascRows;
    const errText = ascErrorText;
    let warnings = 0;
    const warn = (msg) => { warnings += 1; console.error(`${prefix}: WARNING ${msg}`); };
    // The email list is never REQUIRED: the external group already holds the
    // standing people, so an empty list is not a failure.  The build still has
    // to reach that group and Beta App Review.  A bad list is a warning about
    // the list, never a reason to exit before the build is assigned.
    if (!emails.length) {
      console.error(`${prefix}: no tester list; the members of the external group stay as they are`);
    }
    const badEmails = emails.filter((e) => !EMAIL_RE.test(e));
    if (badEmails.length) {
      warn(`ASC_STANDING_TESTERS has ${badEmails.length} malformed entr${badEmails.length === 1 ? "y" : "ies"}; they are ignored`);
    }
    emails = emails.filter((e) => EMAIL_RE.test(e));
    if (emails.length > 5) {
      warn(`ASC_STANDING_TESTERS lists ${emails.length} valid emails; the standing list is three, and only the first five are added`);
    }
    emails = emails.slice(0, 5);

    // 1) External beta group: reuse "Public Beta" or the first external group;
    //    create a private "Public Beta" (public link off) only when none exists.
    const groupsRes = await api("GET", `/v1/apps/${appId}/betaGroups?limit=200&fields[betaGroups]=name,isInternalGroup,publicLinkEnabled`);
    if (!groupsRes.ok) {
      console.error(`${prefix}: beta group list failed (${errText(groupsRes)})`);
      process.exit(3);
    }
    const external = rows(groupsRes).filter((g) => g.attributes?.isInternalGroup === false);
    let group = external.find((g) => g.attributes?.name === "Public Beta") || external[0];
    if (group) {
      console.error(`${prefix}: reusing external group "${group.attributes?.name}" id=${group.id} publicLink=${group.attributes?.publicLinkEnabled ? "on" : "off"}`);
    } else {
      const created = await api("POST", "/v1/betaGroups", JSON.stringify({
        data: {
          type: "betaGroups",
          attributes: { name: "Public Beta" },
          relationships: { app: { data: { type: "apps", id: appId } } }
        }
      }));
      if (!created.ok) {
        console.error(`${prefix}: could not create external group "Public Beta" (${errText(created)})`);
        process.exit(3);
      }
      group = created.parsed.data;
      console.error(`${prefix}: created external group "Public Beta" id=${group.id} (public link off)`);
    }

    // 2) Testers: add each standing email to the group, reusing tester records.
    // Only touch the group's testers when there is a list to add.  A failed
    // tester listing is a warning, never a reason to skip the build assignment.
    let inGroup = new Set();
    let listable = emails.length > 0;
    if (listable) {
      const inGroupRes = await api("GET", `/v1/betaGroups/${group.id}/betaTesters?limit=200&fields[betaTesters]=email`);
      if (!inGroupRes.ok) {
        warn(`could not list testers in group "${group.attributes?.name}" (${errText(inGroupRes)}); not re-adding anyone`);
        listable = false;
      } else {
        inGroup = new Set(rows(inGroupRes).map((t) => String(t.attributes?.email || "").toLowerCase()));
      }
    }
    for (const email of (listable ? emails : [])) {
      if (inGroup.has(email)) {
        console.error(`${prefix}: ${mask(email)} already in group`);
        continue;
      }
      // One tester's failure must never abort the batch: the remaining
      // standing emails are independent work, so a thrown request error is
      // recorded by its scrubbed NAME only and the loop continues.
      let added;
      try {
        added = await addTesterToGroup({ api, appId, groupId: group.id, email });
      } catch (err) {
        warn(`could not add ${mask(email)} to group (${scrubbedErrorName(err)})`);
        continue;
      }
      const res = added.res;
      const existing = added.existing;
      if (res.ok || res.status === 204) {
        console.error(`${prefix}: added ${mask(email)} to group (${existing ? "existing tester" : "new tester"})`);
      } else {
        warn(`could not add ${mask(email)} to group (${errText(res)})`);
      }
    }

    // No internal group: iOS TestFlight uses the external group only (owner,
    // 2026-11-24).  An internal group an app record already has is left alone.

    // 3) Build: the given CFBundleVersion, else the newest upload.
    const buildQuery = wantBuild
      ? `/v1/builds?filter[app]=${appId}&filter[version]=${encodeURIComponent(wantBuild)}&limit=5`
      : `/v1/builds?filter[app]=${appId}&sort=-uploadedDate&limit=1`;
    const buildRes = await api("GET", buildQuery);
    const build = rows(buildRes)[0];
    if (!build) {
      warn(`no build found for app ${appId}${wantBuild ? ` version ${wantBuild}` : ""} (${buildRes.ok ? "empty" : errText(buildRes)})`);
      process.exit(3);
    }
    const buildLabel = `build ${build.attributes?.version} id=${build.id}`;
    if (build.attributes?.processingState !== "VALID") {
      warn(`${buildLabel} processingState=${build.attributes?.processingState}; not distributing yet`);
      process.exit(3);
    }
    const link = await api("POST", `/v1/betaGroups/${group.id}/relationships/builds`,
      JSON.stringify({ data: [{ type: "builds", id: build.id }] }));
    if (link.ok || link.status === 204) {
      console.error(`${prefix}: ${buildLabel} assigned to group "${group.attributes?.name}"`);
    } else {
      warn(`could not assign ${buildLabel} to group (${errText(link)})`);
    }

    // 4) Beta App Review: external testers only get a build Apple approved.
    const detail = await api("GET", `/v1/builds/${build.id}/buildBetaDetail`);
    if (!detail.ok) {
      warn(`could not read buildBetaDetail for ${buildLabel} (${errText(detail)}); Beta App Review submission skipped`);
      process.exit(3);
    }
    const ext = detail.parsed?.data?.attributes?.externalBuildState || "unknown";
    console.error(`${prefix}: ${buildLabel} externalBuildState=${ext}`);
    if (ext === "READY_FOR_BETA_SUBMISSION") {
      const sub = await api("POST", "/v1/betaAppReviewSubmissions", JSON.stringify({
        data: { type: "betaAppReviewSubmissions", relationships: { build: { data: { type: "builds", id: build.id } } } }
      }));
      if (sub.ok) {
        console.error(`${prefix}: submitted ${buildLabel} for Beta App Review; testers are notified when Apple approves`);
      } else {
        // Apple's free-form detail and title are not on the log allowlist: the
        // status and the stable error code are all that is said.
        warn(`Beta App Review submission failed (${errText(sub)}).  Fill the TestFlight Test Information (beta app description, feedback email, review contact) in App Store Connect for app ${appId}`);
      }
    } else if (["BETA_REJECTED", "MISSING_EXPORT_COMPLIANCE", "PROCESSING_EXCEPTION", "EXPIRED"].includes(ext)) {
      warn(`${buildLabel} cannot reach external testers (externalBuildState=${ext})`);
    }

    console.error(`${prefix}: done (${emails.length} standing tester(s), ${warnings} warning(s))`);
    process.exit(warnings ? 3 : 0);
  }

  if (method === "ensure-tf-ready") {
    const bundleId = path;
    const wantBuildVersion = body;
    const wantMarketing = arg4;
    const appleIdHint = String(arg5 || process.env.ASC_APPLE_ID || "").trim();
    if (!bundleId || !wantBuildVersion) {
      console.error("Usage: node asc-api.mjs ensure-tf-ready <bundleId> <buildVersion> [marketingVersion] [appleId]");
      console.error("  <buildVersion> is CFBundleVersion (CURRENT_PROJECT_VERSION) of the build");
      console.error("  this run uploaded. It is required: without it there is no way to tell the");
      console.error("  new build from the previous ship, and ASC has no record of the new build");
      console.error("  for the first minutes after upload.");
      process.exit(2);
    }

    const recheck = String(process.env.IOS_TF_READY_RECHECK || "").trim() === "1";
    const totalTimeoutSec = (() => {
      const raw = process.env.IOS_TF_READY_TIMEOUT_SEC;
      const n = raw ? parseInt(raw, 10) : NaN;
      if (Number.isFinite(n) && n > 0) return n;
      return recheck ? 90 : 900;
    })();
    const deadline = Date.now() + totalTimeoutSec * 1000;
    const POLL_MS = recheck ? 5000 : 15000;
    if (recheck) {
      console.error(
        `ensure-tf-ready: recheck mode (short budget ${totalTimeoutSec}s, ${POLL_MS}ms poll; no compliance patch or release notes)`
      );
    }
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

    const { appId, appsStatus } = await resolveAscAppId(bundleId, appleIdHint, "ensure-tf-ready");
    if (!appId) {
      console.error(`ensure-tf-ready: app not found for bundle${appsStatus ? ` (HTTP ${appsStatus})` : ""}`);
      process.exit(2);
    }

    // ---- Phase A: discovery. Poll until the uploaded build has an ASC record.
    let query = `/v1/builds?filter[app]=${appId}&filter[version]=${encodeURIComponent(wantBuildVersion)}`;
    if (wantMarketing) {
      query += `&filter[preReleaseVersion.version]=${encodeURIComponent(wantMarketing)}`;
    }
    query += "&limit=2&include=buildBetaDetail,preReleaseVersion";

    let build = null;
    let attempt = 0;
    let transientErrors = 0;
    while (Date.now() < deadline) {
      attempt++;
      const res = await api("GET", query);
      if (!res.ok) {
        // A rate-limit or a 5xx is exactly what a ~60-poll loop against a
        // third-party API should expect, and the whole export-compliance fix
        // hangs off this loop -- so one transient blip must not abandon it.
        // Genuine client errors (400/401/403/404) still fail fast.
        if (res.status === 429 || res.status >= 500) {
          transientErrors++;
          console.error(`ensure-tf-ready: discovery query transient HTTP ${res.status} (attempt ${attempt}); retrying`);
          await sleep(POLL_MS);
          continue;
        }
        console.error(`ensure-tf-ready: discovery query failed (HTTP ${res.status})`);
        process.exit(2);
      }
      const rows = res.parsed.data || [];
      if (rows.length > 1) {
        console.error(`ensure-tf-ready: ${rows.length} builds match version ${wantBuildVersion} -- ambiguous, refusing to guess`);
        process.exit(2);
      }
      if (rows.length === 1) {
        build = rows[0];
        build.__included = res.parsed.included || [];
        console.error(`ensure-tf-ready: discovered build ${wantBuildVersion} after ${attempt} attempt(s)`);
        break;
      }
      console.error(`ensure-tf-ready: build ${wantBuildVersion} not visible yet (attempt ${attempt}); waiting`);
      await sleep(POLL_MS);
    }

    if (!build) {
      // Name what IS present, so the log answers "then what did ASC have?".
      let newest = "unknown";
      try {
        const probe = await api("GET", `/v1/builds?filter[app]=${appId}&sort=-uploadedDate&limit=1`);
        newest = probe.parsed?.data?.[0]?.attributes?.version || "none";
      } catch { /* diagnostic only */ }
      console.error(
        `ensure-tf-ready: build version ${wantBuildVersion} never appeared for ${bundleId} within ${totalTimeoutSec}s; ` +
        `newest present is ${newest}. Export compliance was NOT declared on the build this run uploaded.` +
        (transientErrors ? ` (${transientErrors} transient API error(s) during discovery)` : "")
      );
      console.log(JSON.stringify({
        ok: false, wanted: wantBuildVersion, newestPresent: newest,
        discoveryTimedOut: true, transientErrors
      }));
      process.exit(4);
    }

    const buildId = build.id;
    const version = build.attributes?.version;
    const enc = build.attributes?.usesNonExemptEncryption;
    const beta = (build.__included || []).find((x) => x.type === "buildBetaDetails")?.attributes || {};
    console.error(`ensure-tf-ready: build=${version} id=${buildId} enc=${enc} internal=${beta.internalBuildState || "unknown"}`);

    // ---- Phase B: export compliance, on the DISCOVERED build (ship only).
    if (!recheck && enc !== false) {
      const patch = await api("PATCH", `/v1/builds/${buildId}`, JSON.stringify({
        data: { type: "builds", id: buildId, attributes: { usesNonExemptEncryption: false } }
      }));
      if (!patch.ok) {
        console.error(`ensure-tf-ready: compliance patch failed HTTP ${patch.status}`);
        process.exit(2);
      }
      console.error("ensure-tf-ready: declared usesNonExemptEncryption=false");
    }

    // ---- Phase B2: TestFlight "What to Test". Before the readiness wait, so a
    // Phase C timeout cannot lose the notes. Never fails the caller.  Skipped on
    // post-sync recheck: the ship step already published notes.
    if (!recheck) {
      try {
        await setWhatToTest({ api, buildId, appId, marketing: wantMarketing });
      } catch (err) {
        console.error(`ensure-tf-ready: release-notes step failed (non-fatal): ${err && err.message ? err.message : err}`);
      }
    }

    // ---- Phase C: readiness, drawing from the same overall deadline. Always
    // polls at least once: if discovery consumed nearly the whole budget, a
    // zero-poll "timed out" line would be misleading, and by this point the
    // compliance PATCH (the part that actually matters) has already landed.
    let pollNo = 0;
    while (pollNo === 0 || Date.now() < deadline) {
      pollNo++;
      const again = await api("GET", `/v1/builds/${buildId}?include=buildBetaDetail`);
      const attrs = again.parsed.data?.attributes || {};
      const detail = (again.parsed.included || []).find((x) => x.type === "buildBetaDetails")?.attributes || {};
      const state = detail.internalBuildState || "";
      console.error(`ensure-tf-ready: poll ${pollNo} enc=${attrs.usesNonExemptEncryption} internal=${state}`);
      if (state === "IN_BETA_TESTING" || state === "READY_FOR_BETA_TESTING") {
        // READY_FOR_BETA_TESTING only says Apple finished processing.  It does
        // not say anyone can install the build: a new app record has no internal
        // group, and that is how 14 green ships reached nobody (GH #1018).
        const internalTesters = await countInternalTesters({ api, appId });
        if (internalTesters.ok) {
          console.error(`ensure-tf-ready: internal testers with access to all builds=${internalTesters.testers} (groups=${internalTesters.groups})`);
        } else {
          console.error(`ensure-tf-ready: could not count internal testers (${internalTesters.error})`);
        }
        const nobody = internalTesters.ok && internalTesters.testers === 0;
        console.log(JSON.stringify({
          ok: true,
          buildId,
          version,
          internalBuildState: state,
          usesNonExemptEncryption: attrs.usesNonExemptEncryption,
          internalTesterCount: internalTesters.ok ? internalTesters.testers : null
        }));
        // 5 = read and zero; 6 = could not be read, so installability is unverified.
        process.exit(nobody ? 5 : internalTesters.ok ? 0 : 6);
      }
      await sleep(POLL_MS);
    }
    console.error("ensure-tf-ready: timed out waiting for IN_BETA_TESTING (upload may still be processing)");
    console.log(JSON.stringify({ ok: false, buildId, version, timedOut: true }));
    process.exit(3);
  }

  // The generic command.  The answer is untrusted boundary data even when it is
  // only printed, so it is capped, parsed and validated before it reaches
  // stdout; the credential never leaves the pinned origin and a redirect is
  // never followed (ascFetch).
  const verb = String(method || "GET").toUpperCase();
  let res;
  try {
    res = await ascFetch({ method: verb, apiPath: path, jsonBody: body, token });
  } catch (err) {
    console.error(`asc: ${err && err.message ? err.message : err}`);
    const failed = classifyWrite(verb, { httpOk: false, status: 0, bodyOk: false });
    if (failed) console.error(`asc: outcome=${failed}`);
    process.exit(2);
  }
  console.error(`HTTP ${res.status}`);
  const answer = readAscBody(res);
  const outcome = classifyWrite(verb, { httpOk: res.ok, status: res.status, bodyOk: answer.ok });
  if (answer.error) {
    console.error(`asc: ${answer.error}`);
    if (outcome && outcome !== "applied") console.error(`asc: outcome=${outcome}`);
    process.exit(2);
  }
  console.log(answer.text.trim() === "" ? answer.text : JSON.stringify(answer.parsed));
  if (!res.ok) {
    if (outcome && outcome !== "applied") console.error(`asc: outcome=${outcome}`);
    process.exit(2);
  }
}

// Run only when invoked as a script, so a test can import the helpers above.
if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  main().catch((err) => {
    console.error(String(err && err.stack ? err.stack : err));
    process.exit(1);
  });
}
