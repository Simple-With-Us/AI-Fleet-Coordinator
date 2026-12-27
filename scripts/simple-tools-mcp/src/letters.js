// Operator session letters for a chat that runs no fleet hook (AFC-1084):  letter_request.
// A Claude Code cloud session reaches only the hosted fleet tools, so it asks the Operator's
// registry for its own letter here, once, in its first turn.  The registry's `request` op
// (scripts/simple_tools/listener_registry.py) takes the seat from the signature, files the session
// under that seat whatever the body says, and issues through the same register path every issued
// letter takes:  the Operator still issues.  The call is signed with the seat's own wake key, which
// the registry already knows as that seat's routine key, so no new secret exists.
//
// Pure module:  no fetch of its own (the ListenerClient signs and sends), so `node --test` loads it.

import LETTERS_JSON from "../../simple_tools/mcp/letter-tools.json" with { type: "json" };
import { z } from "zod";
import { ToolError, clean, okResult, scanSecret } from "./contract.js";

export const LETTERS_TOOLS = Object.freeze(LETTERS_JSON.tools);
export const LETTERS_WRITE_TOOLS = Object.freeze(new Set(["letter_request"]));

/** The registry's op this tool calls, and the one host a seat may ask a letter for. */
export const LETTER_REQUEST_PATH = "/registry/v1/request";
export const LETTER_HOST = "cloud";
export const LETTER_HOST_CODE = "C";
/** Every registry session is filed under one profile scope;  a cloud session has no other. */
export const LETTER_SCOPE = "default";
/** The most title words the registry keeps (listener_registry.REQUEST_TITLE_LIMIT). */
export const LETTER_TITLE_LIMIT = 120;

/** The seats whose cloud sessions ask by request, and the registry platform each is filed under.
 * Duet is not here yet:  whether its cloud sessions are lettered this way is the owner's decision
 * (AFC-1084), and a Duet call is refused with a plain code rather than filed under Claude's name. */
export const LETTER_PLATFORMS = Object.freeze({ CLAUDE: "claude" });

// A cloud session's id as the vendor hands it out:  cse_<id> in CLAUDE_CODE_REMOTE_SESSION_ID, and
// session_<id> in the transcript URL.  The two are one session with two prefixes, so both are
// filed under the session_ form and a session never holds two rows.
const SESSION_RE = /^(?:cse|session)_[A-Za-z0-9][A-Za-z0-9_-]{5,120}$/;

/** This session's own id, in the one form the registry keeps. */
export function letterSessionId(value) {
  if (typeof value !== "string" || !SESSION_RE.test(value.trim())) {
    throw new ToolError("invalid_argument", "session must be this cloud session's own id:  cse_ or session_ followed by its characters, as CLAUDE_CODE_REMOTE_SESSION_ID holds it");
  }
  return value.trim().replace(/^cse_/, "session_");
}

/** The request's title words:  whitespace folded, cut to the registry's limit, never secret-shaped. */
export function letterTitle(value, known = []) {
  if (value === undefined || value === null) return "";
  if (typeof value !== "string") throw new ToolError("invalid_argument", "title must be a string");
  const words = value.replace(/\s+/g, " ").trim().slice(0, LETTER_TITLE_LIMIT).trim();
  if (scanSecret(words, known)) throw new ToolError("refused_secret", "title contains credential-shaped text");
  return words;
}

/** The body the registry's `request` op takes for `seat`:  no field in it reaches the letter picker. */
export function letterRequestBody(seat, session, title) {
  return JSON.stringify({
    platform: LETTER_PLATFORMS[seat],
    location: LETTER_HOST,
    scope: LETTER_SCOPE,
    session_id: session,
    ...(title ? { title } : {}),
  });
}

/** The letters a session writes:  <PAIR>.<GEN>.<HOST>, the form every fleet header starts with. */
export function letterPrefix(label, generation) {
  return `${label}.${generation}.${LETTER_HOST_CODE}`;
}

/** The registry's placeholder for a session with no words yet (operator_registry.UNTITLED). */
const UNTITLED = "New Chat";

/** A session's words with its letters' form taken off the front;  none when it sent none. */
function wordsOf(text, form) {
  return typeof text === "string" ? text.replace(form, "").trim() : "";
}

/** The registry's answer to `request`, parsed before a letter is read from it.  The registry is
 *  another service, so an answer out of shape is a precise failure and never a half answer:  no
 *  default for an outcome, no composed stand-in for a malformed identity.  Loose, not strict:  the
 *  op also sends its own record fields (record_id, created, placed_after), which this tool does
 *  not read.  `identity` is absent only from a registry that predates it;  one that is sent must
 *  be the fleet's form of the same letter and generation.  `title` carries the identity in front
 *  of the words, so it is longer than the word limit alone. */
const LETTER_FORM = /^[A-Z]{2}$/;
const IDENTITY_FORM = /^[A-Z]{2}\.\d+\.[A-Z]$/;
export const LetterAnswer = z.looseObject({
  label: z.string().regex(LETTER_FORM),
  generation: z.number().int().positive(),
  outcome: z.enum(["registered", "resumed", "reopened"]),
  identity: z.string().regex(IDENTITY_FORM).optional(),
  title: z.string().max(LETTER_TITLE_LIMIT + 16).optional(),
  title_display: z.string().max(200).optional(),
});

/** The registry's own answer, narrowed to what a session needs to write its header and name itself. */
export function letterAnswer(out, session, title) {
  const parsed = LetterAnswer.safeParse(out);
  if (!parsed.success) throw new ToolError("upstream_error", "the registry's answer named no letters");
  const answer = parsed.data;
  const composed = letterPrefix(answer.label, answer.generation);
  if (answer.identity !== undefined && answer.identity !== composed) throw new ToolError("upstream_error", "the registry's answer named no letters");
  // The registry composes the fleet's form where it issued the letter (operator_registry.identity_prefix);
  // a registry from before it did is composed here, from the same three parts.
  const prefix = answer.identity ?? composed;
  let words = title || wordsOf(answer.title, /^[A-Z]{2}\.\d+\.[A-Z]: /) || wordsOf(answer.title_display, /^[A-Z]{2}: /);
  if (words === UNTITLED) words = "";
  return {
    outcome: answer.outcome,
    label: answer.label,
    generation: answer.generation,
    host: LETTER_HOST,
    prefix,
    session,
    ...(answer.title_display !== undefined ? { title_display: clean(answer.title_display, 200)[0] } : {}),
    // The one way a claude.ai thread is named:  the owner types it.  A session cannot title itself.
    rename: words ? `/rename ${prefix}: ${words}` : `/rename ${prefix}: `,
  };
}

/** The tool's arguments, parsed whole before any field is read:  MCP arguments are untrusted
 *  boundary data, so the complete shape is validated first and only the parsed fields reach the
 *  per-field helpers. */
const LetterRequestArgs = z.object({ session: z.string(), title: z.string().nullable().optional() }).strict();

export const LETTERS_METHODS = {
  async tool_letter_request(args, audit) {
    if (!Object.hasOwn(LETTER_PLATFORMS, this.seat)) {
      throw new ToolError("unsupported_seat", `letters by request are for ${Object.keys(LETTER_PLATFORMS).join(", ")} cloud sessions only; ${this.seat} is lettered another way`);
    }
    const client = this.listener;
    if (!client) {
      throw new ToolError("not_configured", "The Operator's registry is not reachable from this server for this seat.  Nothing was requested:  tell the owner, and write no letters of your own.");
    }
    const parsedArgs = LetterRequestArgs.safeParse(args);
    if (!parsedArgs.success) throw new ToolError("invalid_argument", "letter_request takes only a session id and an optional title");
    const session = letterSessionId(parsedArgs.data.session);
    const title = letterTitle(parsedArgs.data.title, Array.isArray(this.known) ? this.known : []);
    await this.reserve("write");
    // The registry refuses (409 request_lettered_elsewhere) a session that already holds a letter
    // on the Mac or the server, so a session lettered there keeps that letter.
    let out;
    try {
      out = await client.registryCall({ method: "POST", path: LETTER_REQUEST_PATH, body: letterRequestBody(this.seat, session, title), principal: this.seat });
    } catch (error) {
      if (error instanceof ToolError && error.code === "not_configured") {
        // A 404 is a registry from before the op:  the eavesdropper on that host is not redeployed yet.
        throw new ToolError("not_configured", "The Operator's registry on this host does not serve `request` yet (AFC-1084): the eavesdropper there has not been redeployed. Nothing was requested. Tell the owner, and write no letters of your own.");
      }
      if (error instanceof ToolError && error.code === "principal_unknown") {
        // A registry that does not know this seat's key:  the cause stays, and so does the guidance
        // the keyless case carried before this code existed.
        throw new ToolError("principal_unknown", `${error.message}  Nothing was requested:  the registry does not know this seat's key.  Tell the owner, and write no letters of your own.`, { extra: error.extra });
      }
      if (error instanceof ToolError && error.code === "outcome_unknown") {
        // The client never replays a write it could not see the end of.  This op is idempotent by session
        // identity:  the registry files one row per session and hands back that row's letter, so asking again
        // is the reconcile and writes nothing new.
        throw new ToolError("outcome_unknown", `${error.message}  Ask again with the same session id: the registry resumes the same row and returns the same letters.`, { extra: error.extra });
      }
      throw error;
    }
    const structured = letterAnswer(out, session, title);
    audit.letter = structured.prefix;
    const text = {
      ...structured,
      how_to_use: `Start every post, PR title and comment with these letters:  [${this.seat}:\u200a\u200a\u200a${structured.prefix}] in a PR title or comment, and the full header in a post.  Ask again after a resume and the same letters come back.`,
    };
    return okResult(JSON.stringify(text), structured);
  },
};
