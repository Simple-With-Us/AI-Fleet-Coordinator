// A small credential scanner for text that is about to be persisted or
// relayed to Zulip.
//
// The fleet already has one:  `scripts/simple_tools/secretscan.py` for the
// Python side and `scripts/simple-tools-mcp/src/contract.js` for the hosted MCP
// Worker.  This is the same list of kinds, kept next to the ingress that
// needs it, because this Worker ships without a bundler and cannot import
// across the repository without dragging the MCP tool contract into the
// bundle.  `secret-scan.test.js` runs the Python suite's own samples through
// this copy and through the MCP copy, so the three cannot drift apart
// silently.
//
// It reports the kind of match only, never the matched text:  a caller that
// logs the answer must not log the secret with it.

const SECRET_PATTERNS = [
  ["private key block", /-----BEGIN [A-Z ]*PRIVATE KEY-----/],
  ["AWS access key", /\b(AKIA|ASIA)[0-9A-Z]{16}\b/],
  ["GitHub token", /\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b/],
  ["Anthropic or OpenAI key", /\bsk-(ant-)?[A-Za-z0-9_-]{20,}\b/],
  ["Slack token", /\bxox[abposr]-[A-Za-z0-9-]{10,}\b/],
  ["GitLab token", /\bglpat-[A-Za-z0-9_-]{20,}\b/],
  ["Google API key", /\bAIza[0-9A-Za-z_-]{35}\b/],
  ["Stripe key", /\b(sk|rk)_(live|test)_[A-Za-z0-9]{16,}\b/],
  // The fleet's own services, in the same order as the Python scanner:  the
  // specific kinds before the generic assignment rows, so the answer names
  // the service.
  ["Linear API key", /\blin_(api|oauth|wh)_[A-Za-z0-9]{20,}/],
  ["Linear client secret", /\blinear[\w -]{0,24}secret\s*[=:]\s*['"]?[A-Za-z0-9]{24,}/i],
  ["Sentry token", /\bsntry[su]_[A-Za-z0-9+/=_-]{20,}/],
  ["xAI key", /\bxai-[A-Za-z0-9]{20,}/],
  ["Infisical service token", /\bst\.[A-Za-z0-9]{8,}\.[A-Za-z0-9]{8,}\.[A-Za-z0-9]{8,}/],
  [
    "Infisical credential",
    /\binfisical[\w .-]{0,40}?(token|secret)['"]?\s*[=:]\s*['"]?[A-Za-z0-9+/=._-]{24,}/i,
  ],
  ["access token (JWT)", /\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/],
  ["Cloudflare token", /\bcf(ut|at|k)_[A-Za-z0-9]{30,}/],
  ["Cloudflare token", /\bcloudflare[\w ]{0,24}(token|key)\s*[=:]\s*['"]?[A-Za-z0-9_-]{37,}/i],
  ["Coolify token", /(?<![A-Za-z0-9])\d{1,5}\|[A-Za-z0-9]{36,}(?![A-Za-z0-9])/],
  [
    "assigned credential",
    /\b[A-Z][A-Z0-9_]*(SECRET|TOKEN|PASSWORD|API_?KEY)\s*=\s*['"]?[A-Za-z0-9+/=._-]{16,}/,
  ],
  // A bearer token that is entirely an ALL-CAPS_SNAKE identifier names the
  // constant or environment variable the value is read from; it is not a
  // credential value. Same carve-out as the Python scanner and the MCP copy,
  // which move in lockstep with this one. The keyword letters are spelled as
  // case classes instead of the /i flag so the identifier lookahead stays
  // case-sensitive. Basic is unchanged.
  [
    "bearer token",
    /\bauthorization:\s*basic\s+[A-Za-z0-9+/=._-]{16,}/i,
  ],
  [
    "bearer token",
    /\b[Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn]:\s*[Bb][Ee][Aa][Rr][Ee][Rr]\s+(?![A-Z_][A-Z0-9_]*_[A-Z0-9_]*\.?(?![A-Za-z0-9+/=._-]))[A-Za-z0-9+/=._-]{16,}/,
  ],
  [
    "assigned secret",
    /\b(api[_-]?key|secret|token|password)\s*[=:]\s*['"]?[A-Za-z0-9+/=._-]{16,}/i,
  ],
];
const ZULIP_SHAPED_RE = /(?<![A-Za-z0-9])[A-Za-z0-9]{32}(?![A-Za-z0-9])/g;
const IDENTIFIER_SEGMENT_RE = /[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+/g;

/** A strict CamelCase identifier, not a key (OPS-1144):  word segments of at
 * least two letters each, digits as their own segments, at least two word
 * segments, at least three words of three or more letters, and at most two
 * digit segments, covering the whole token.  The same rule as the other copies (secretscan.py,
 * patch_secretscan.py and the MCP contract.js), which move in lockstep with
 * this one. */
function camelIdentifier(token) {
  if (!token || !/[A-Za-z]/.test(token[0])) return false;
  let pos = 0;
  let words = 0;
  let longWords = 0;
  let digitSegments = 0;
  for (const match of token.matchAll(IDENTIFIER_SEGMENT_RE)) {
    if (match.index !== pos) return false;
    pos += match[0].length;
    if (/^[A-Za-z]+$/.test(match[0])) {
      if (match[0].length < 2) return false;
      words += 1;
      if (match[0].length >= 3) longWords += 1;
    } else {
      digitSegments += 1;
    }
  }
  return pos === token.length && words >= 2 && longWords >= 3 && digitSegments <= 2;
}

function zulipShaped(token) {
  return /[A-Z]/.test(token) && /[a-z]/.test(token) && /[0-9]/.test(token) && !camelIdentifier(token);
}

// OPS-1151: an inline `scan:allow(reason)` on the flagged line or the line
// above waives that match, for every kind, like secretscan.py and the MCP
// copy.  Each use is logged (kind and line, never the value) and sent once per
// scan to a notifier the Worker entry registers.
const ALLOW_MARKER = /scan:allow\(\s*\S[^)]*\)/;
let overrideNotifier = null;
let overrideEvents = null;

export function setScanOverrideNotifier(fn) {
  overrideNotifier = typeof fn === "function" ? fn : null;
}

function overrideAllowed(text, pos, label) {
  const start = text.lastIndexOf("\n", pos - 1) + 1;
  const prev = start ? text.lastIndexOf("\n", start - 2) + 1 : 0;
  const nl = text.indexOf("\n", pos);
  const window = text.slice(prev, nl < 0 ? text.length : nl);
  if (!ALLOW_MARKER.test(window)) return false;
  const line = text.slice(0, pos).split("\n").length;
  console.warn(`scan override used: ${label} at line ${line} (reason is in the text)`);
  if (overrideEvents) overrideEvents.push({ label, line });
  return true;
}

/**
 * The kind of secret in `text`, or null.
 *
 * The same contract as the Python scanner and the MCP copy:  the kind only,
 * never the matched text, so the answer is safe to log.
 */
export function scanForCredential(text) {
  if (typeof text !== "string" || !text) return null;
  const outer = overrideEvents;
  const events = (overrideEvents = []);
  try {
    return scanInner(text);
  } finally {
    overrideEvents = outer;
    if (events.length && overrideNotifier) {
      try {
        overrideNotifier({ kind: "scan:allow", overrides: events });
      } catch (error) {
        console.warn(`scan override notifier failed: ${error && error.name}`);
      }
    }
  }
}

function scanInner(text) {
  for (const [kind, pattern] of SECRET_PATTERNS) {
    const all = new RegExp(pattern.source, pattern.flags.replace("g", "") + "g");
    for (const match of text.matchAll(all)) {
      if (!overrideAllowed(text, match.index, kind)) return kind;
    }
  }
  for (const match of text.matchAll(ZULIP_SHAPED_RE)) {
    const token = match[0];
    if (zulipShaped(token)) {
      if (!overrideAllowed(text, match.index, "a Zulip-shaped API key")) return "a Zulip-shaped API key";
    }
  }
  return null;
}

export const __testing = { SECRET_PATTERNS };
