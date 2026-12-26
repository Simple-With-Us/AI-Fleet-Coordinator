// Secret Consumers tab for hosted ST-MCP (AFC-1119).
//
// Append-only.  One row goes after the table through spreadsheets.values.append with
// valueInputOption=RAW and insertDataOption=INSERT_ROWS, so a cell that starts with "=" stays text and
// no existing row moves.  Nothing here updates a range or overwrites a cell:  the only writes this
// module makes are that one append.  The caller names fields by the tab's own header row, read at
// call time, so a renamed or reordered header is never a silent wrong-column write.
//
// The fleet Google service account is the one peer_actions.js resolves from Infisical Fleet-OPS
// /google-sheets-sa.  Pure module — fetch and WebCrypto only.

import { z } from "zod";
import SECRET_CONSUMERS_JSON from "../../simple_tools/mcp/secret-consumers-tools.json" with { type: "json" };
import { ToolError, okResult, scanSecret, sha256Hex, stableJson } from "./contract.js";
import { SHEETS_SA_TOKEN_BINDING, googleAccessToken, loadServiceAccount, loadedServiceAccountSecrets, retryAfterMs } from "./peer_actions.js";

export const SECRET_CONSUMERS_TOOLS = Object.freeze(SECRET_CONSUMERS_JSON.tools);
export const SECRET_CONSUMERS_WRITE_TOOLS = Object.freeze(new Set(["secret_consumers_log"]));

export const NAME = "secret_consumers_log";
export const TAB = "Secret Consumers";
const QUOTED_TAB = `'${TAB}'`;
const HEADER_RANGE = `${QUOTED_TAB}!1:1`;
// The default is the fleet's references workbook, the one scripts/sheet-read.mjs reads;  a runtime
// may name another with SECRET_CONSUMERS_SPREADSHEET_ID.
const DEFAULT_SPREADSHEET_ID = "1fyp76U-GnlRbm5GeevnPY5WxPekxualMiZW5M-5VlSY";
const TEXT_MAX = 4000;
const NAME_MAX = 120;
const SHOWN_MAX = 60;
const FIELDS_MAX = 64;
// The whole argument object is bounded before the schema walks it:  total UTF-8 bytes, nesting
// depth, and value count, counted iteratively in checkArgsLimits.  The caps sit above anything
// the content rules accept (64 fields of a 120-character name and a 4000-character value, in the
// widest encoding), so they refuse only what no valid call could contain.
const ARGS_BYTES_MAX = 2 * 1024 * 1024;
const ARGS_DEPTH_MAX = 8;
const ARGS_NODES_MAX = 512;
// Only HTTP 429 is retried.  A refused request wrote nothing, so asking again is safe;  any other
// failure of an append is reported, never retried.
const MAX_ATTEMPTS = 5;
const EXPLICIT_TTL_MS = 24 * 3600 * 1000;
const IMPLICIT_TTL_MS = 10 * 60 * 1000;
const SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets";

/**
 * `fields` is a record of strings.  The count is refused in a stage before the record is parsed, so
 * an oversized map is rejected by its key count alone and the record never walks its entries:  the
 * request limit otherwise lets a caller submit far more than FIELDS_MAX properties.  The value check
 * is a refinement on the parsed record and names the position of a bad value:  a name may be
 * credential-shaped, so it is never repeated.
 */
const FieldsRecordSchema = z.record(z.string(), z.unknown()).superRefine((fields, ctx) => {
  Object.values(fields).forEach((value, index) => {
    if (typeof value !== "string") ctx.addIssue({ code: "custom", message: `argument 'fields[${index}]' must be of type string` });
  });
});

const FieldsSchema = z.unknown().superRefine((fields, ctx) => {
  if (fields !== null && typeof fields === "object" && !Array.isArray(fields) && Object.keys(fields).length > FIELDS_MAX) {
    ctx.addIssue({ code: "custom", message: `argument 'fields' must have at most ${FIELDS_MAX} properties` });
  }
}).pipe(FieldsRecordSchema);

/**
 * The whole argument object, validated before any value of it is read.  The inputs are closed, as
 * the served schema says (additionalProperties false).  The content rules of `fields` (one line,
 * the length, the names, the secret scan) follow in checkedFields, on the parsed object.
 */
const ArgsSchema = z.strictObject({
  fields: FieldsSchema.optional(),
  dry_run: z.boolean().optional(),
  idempotency_key: z.string().optional(),
});
// The rule the served schema's own check uses for a name that is safe to repeat to the caller.
const SAFE_NAME_RE = /^[A-Za-z0-9_]{1,40}$/;

/** One cell of a table Google Sheets answers with:  text, a number, a boolean, or empty. */
const CellSchema = z.union([z.string(), z.number(), z.boolean(), z.null()]);
/** The answer to a values.get:  `values` is a table, each row an array of cells. */
const ValuesSchema = z.object({ values: z.array(z.array(CellSchema)).optional() });
/** The answer to values.append, which carries the receipt:  the range Google wrote. */
const ReceiptSchema = z.object({
  updates: z.object({ updatedRange: z.string().min(1), updatedRows: z.number().int().nullable().optional().catch(null) }),
});

class SheetsUnreachable extends Error {}

/** A header, or a field name, as one matching key:  whitespace collapsed and trimmed, case-insensitive. */
export function headerKey(text) {
  return String(text ?? "").replace(/[\s\uFEFF]+/g, " ").trim().toLowerCase();
}

/** A header cell as a caller may see it:  one line, bounded, never a control character. */
export function headerText(cell) {
  if (typeof cell !== "string" && typeof cell !== "number") return "";
  const text = String(cell).replace(/[\u0000-\u001f\u007f-\u009f]/g, " ").replace(/[\s\uFEFF]+/g, " ").trim();
  return [...text].slice(0, NAME_MAX).join("");
}

const shown = (name) => ([...name].slice(0, SHOWN_MAX).join("") + ([...name].length > SHOWN_MAX ? "…" : ""));

/** A list of headers safe to repeat to the caller:  one line each, and never credential-shaped. */
function shownHeaders(headers) {
  return headers.filter((header) => header !== "" && !scanSecret(header)).map((header) => shown(headerText(header)));
}

function unknownField(name, headers) {
  return new ToolError("unknown_field", `no header of the ${TAB} tab matches '${shown(name)}'; headers lists the real ones`, {
    extra: { field: shown(name), headers: shownHeaders(headers) },
  });
}

/** 1 -> A, 17 -> Q, 28 -> AB. */
export function columnLetter(index) {
  let out = "";
  for (let n = index; n > 0; n = Math.floor((n - 1) / 26)) out = String.fromCharCode(65 + ((n - 1) % 26)) + out;
  return out;
}

/**
 * The caller's `fields` before any request:  an object of at most FIELDS_MAX single-line strings.
 * A name or a value that looks like a credential is refused by the scanner the Zulip post tools use
 * (against what the process already holds), and the refusal names the position, never the text.
 */
export function checkedFields(fields, known) {
  if (fields === undefined || fields === null) return [];
  if (typeof fields !== "object" || Array.isArray(fields)) throw new ToolError("invalid_argument", "argument 'fields' must be of type object");
  const entries = Object.entries(fields);
  if (entries.length > FIELDS_MAX) throw new ToolError("invalid_argument", `argument 'fields' must have at most ${FIELDS_MAX} properties`);
  return entries.map(([name, value], index) => {
    const at = `fields[${index}]`;
    if (typeof value !== "string") throw new ToolError("invalid_argument", `argument '${at}' must be of type string`);
    const text = value.replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim();
    if ([...text].length > TEXT_MAX) throw new ToolError("invalid_argument", `argument '${at}' must be at most ${TEXT_MAX} characters`);
    if (text.includes("\n")) throw new ToolError("invalid_argument", `argument '${at}' must be a single line`);
    const key = headerKey(name);
    if (!key) throw new ToolError("invalid_argument", "argument 'fields' has an empty name");
    if ([...name].length > NAME_MAX) throw new ToolError("invalid_argument", `argument 'fields' has a name longer than ${NAME_MAX} characters`);
    scanFields([{ name, text, at }], known);
    return { name, key, text, at };
  });
}

/** Every field against what this call holds:  the scan list only grows as credentials load. */
export function scanFields(entries, known) {
  for (const { name, text, at } of entries) {
    const kind = scanSecret(name, known) ?? scanSecret(text, known);
    if (kind) throw new ToolError("refused_secret", `refusing to append:  ${at} looks like it contains ${kind}`);
  }
}

/**
 * The caller's whole argument object, validated first:  nothing is read from `args` before this
 * runs, nothing of it is read once the schema has refused it, and every value the tool uses comes
 * from what it returns.  The size limits of checkArgsLimits run before the schema walks anything.
 * A refusal is `invalid_argument` naming the argument or the position, never the value.
 */
/**
 * The argument object within its size limits, counted iteratively and before the schema walks
 * anything:  an oversized, deeply nested or sprawling value is refused by its size alone.  A
 * `fields` map over FIELDS_MAX is refused by its key count first, so none of its values is read.
 * A container that is reached again (a cycle, or one reference used twice) is refused as a cycle
 * the moment it is seen again.
 */
function checkArgsLimits(args) {
  if (args !== null && typeof args === "object" && !Array.isArray(args)) {
    const fields = args.fields;
    if (fields !== null && typeof fields === "object" && !Array.isArray(fields) && Object.keys(fields).length > FIELDS_MAX) {
      throw new ToolError("invalid_argument", `argument 'fields' must have at most ${FIELDS_MAX} properties`);
    }
  }
  const encoder = new TextEncoder();
  let bytes = 0;
  let nodes = 0;
  const seen = new WeakSet();
  const stack = [[args, 1]];
  while (stack.length) {
    const [value, depth] = stack.pop();
    if (depth > ARGS_DEPTH_MAX) throw new ToolError("invalid_argument", `arguments must be nested at most ${ARGS_DEPTH_MAX} levels deep`);
    if (Array.isArray(value) || (value !== null && typeof value === "object")) {
      if (seen.has(value)) throw new ToolError("invalid_argument", "arguments must not contain a cycle");
      seen.add(value);
    }
    nodes += 1;
    if (nodes > ARGS_NODES_MAX) throw new ToolError("invalid_argument", `arguments must contain at most ${ARGS_NODES_MAX} values`);
    if (typeof value === "string") {
      bytes += encoder.encode(value).length;
      if (bytes > ARGS_BYTES_MAX) throw new ToolError("invalid_argument", `arguments must be at most ${ARGS_BYTES_MAX} bytes`);
    } else if (Array.isArray(value)) {
      // The budget is spent before any child is queued, so a wide array never grows the pending stack past it.
      if (nodes + value.length > ARGS_NODES_MAX) throw new ToolError("invalid_argument", `arguments must contain at most ${ARGS_NODES_MAX} values`);
      for (const item of value) stack.push([item, depth + 1]);
    } else if (value !== null && typeof value === "object") {
      // Own keys are enumerated one at a time and the budget is spent as each child is queued,
      // so a wide object is refused before most of its values are read.
      let queued = 0;
      for (const key in value) {
        if (!Object.hasOwn(value, key)) continue;
        if (nodes + queued + 1 > ARGS_NODES_MAX) throw new ToolError("invalid_argument", `arguments must contain at most ${ARGS_NODES_MAX} values`);
        queued += 1;
        bytes += encoder.encode(key).length;
        if (bytes > ARGS_BYTES_MAX) throw new ToolError("invalid_argument", `arguments must be at most ${ARGS_BYTES_MAX} bytes`);
        stack.push([value[key], depth + 1]);
      }
    }
  }
}

export function checkedArgs(args) {
  checkArgsLimits(args);
  const parsed = ArgsSchema.safeParse(args);
  if (parsed.success) return parsed.data;
  const issue = parsed.error.issues[0];
  // A field value the schema named carries its own message.
  throw new ToolError("invalid_argument", issue.code === "custom" ? issue.message : argsProblem(issue));
}

/** A refused argument, in the words the served schema's own check uses. */
function argsProblem(issue) {
  if (issue.code === "unrecognized_keys") {
    const shown = issue.keys.map((key) => (SAFE_NAME_RE.test(key) ? `'${key}'` : "(name not shown)")).join(", ");
    return `unknown argument ${shown}; this tool takes ${Object.keys(ArgsSchema.shape).sort().join(", ")}`;
  }
  // Zod names the schema's `object` a `record`.
  const expected = issue.expected === "record" ? "object" : (issue.expected ?? "a valid value");
  return issue.path.length ? `argument '${issue.path.join(".")}' must be of type ${expected}` : "arguments must be of type object";
}

/** The first row of the tab, trailing empty cells dropped. */
export function headerRow(values) {
  const first = Array.isArray(values) && Array.isArray(values[0]) ? values[0] : [];
  const headers = first.map(headerText);
  while (headers.length && headers[headers.length - 1] === "") headers.pop();
  return headers;
}

/**
 * `fields` against the live header row:  the positional row, and each field with its column.
 * A name that matches no header is `unknown_field` and lists the real ones;  a name that matches two
 * headers, or two names for one header, is `ambiguous_field` or `invalid_argument`, never a guess.
 */
export function mapFields(headers, entries) {
  if (headers.length === 0) {
    throw new ToolError("not_configured", `the first row of the ${TAB} tab is empty, so there is no header to map fields to`);
  }
  const columnsOf = new Map();
  headers.forEach((header, index) => {
    const key = headerKey(header);
    if (key) columnsOf.set(key, [...(columnsOf.get(key) ?? []), index]);
  });
  const row = new Array(headers.length).fill("");
  const taken = new Map();
  const columns = [];
  for (const { name, key, text } of entries) {
    const at = columnsOf.get(headerKey(key));
    if (!at) throw unknownField(name, headers);
    if (at.length > 1) {
      throw new ToolError("ambiguous_field", `the header '${shown(name)}' appears more than once in the ${TAB} tab (columns ${at.map((i) => columnLetter(i + 1)).join(", ")}), so no column was chosen`, {
        extra: { field: shown(name), columns: at.map((i) => columnLetter(i + 1)) },
      });
    }
    const index = at[0];
    if (taken.has(index)) {
      throw new ToolError("invalid_argument", `two fields map to the ${TAB} header '${shown(headers[index])}' (${columnLetter(index + 1)}):  '${shown(taken.get(index))}' and '${shown(name)}'`);
    }
    taken.set(index, name);
    row[index] = text;
    columns.push({ column: columnLetter(index + 1), header: shown(headerText(headers[index])), value: text });
  }
  return { headers, row, columns };
}

/** The header row and how many rows under it hold any text. */
export function tabFacts(values) {
  const rows = Array.isArray(values) ? values : [];
  const filled = (cell) => (typeof cell === "string" ? cell.trim() !== "" : cell !== null && cell !== undefined);
  let rowCount = 0;
  for (const row of rows.slice(1)) {
    if (Array.isArray(row) && row.some(filled)) rowCount++;
  }
  return { headers: headerRow(rows), row_count: rowCount };
}

export function spreadsheetIdFrom(env) {
  const spreadsheetId = String(env?.SECRET_CONSUMERS_SPREADSHEET_ID ?? DEFAULT_SPREADSHEET_ID).trim();
  if (!/^[A-Za-z0-9_-]+$/.test(spreadsheetId)) throw new ToolError("invalid_argument", "SECRET_CONSUMERS_SPREADSHEET_ID is invalid");
  return spreadsheetId;
}

const valuesUrl = (spreadsheetId, range) => `${SHEETS_API}/${spreadsheetId}/values/${encodeURIComponent(range)}`;

/**
 * One Google Sheets request.  HTTP 429 is asked again after Google's Retry-After, up to MAX_ATTEMPTS;
 * the caller sees the last refusal.  The answer carries no body unless it is 2xx.
 */
async function sheetsRequest(fetchImpl, token, url, init, sleep) {
  for (let attempt = 1; ; attempt++) {
    let res;
    try {
      res = await fetchImpl(url, {
        ...init,
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        redirect: "manual",
      });
    } catch {
      throw new SheetsUnreachable();
    }
    if (res.status === 429 && attempt < MAX_ATTEMPTS) {
      await sleep(retryAfterMs(res.headers, attempt));
      continue;
    }
    let data = null;
    if (res.ok) {
      try {
        data = await res.json();
      } catch {
        data = null;
      }
    }
    return { status: res.status, ok: res.ok, data };
  }
}

/** A read of the tab.  A read writes nothing, so every failure of it is a plain failure. */
async function readRange(fetchImpl, token, spreadsheetId, range, sleep) {
  const failed = (what, retryable) => new ToolError("sheets_read_failed", `${what} reading the ${TAB} tab`, { retryable });
  let reply;
  try {
    reply = await sheetsRequest(fetchImpl, token, valuesUrl(spreadsheetId, range), { method: "GET" }, sleep);
  } catch (error) {
    if (error instanceof SheetsUnreachable) throw failed("could not reach Google Sheets", true);
    throw error;
  }
  if (!reply.ok) throw failed(`Google Sheets answered HTTP ${reply.status}`, reply.status === 429 || reply.status >= 500);
  if (!reply.data || typeof reply.data !== "object" || Array.isArray(reply.data)) throw failed("Google Sheets answered without a readable body", true);
  const parsed = ValuesSchema.safeParse(reply.data);
  // An empty range comes back with no `values` at all;  anything else that is not a table, each row
  // an array of scalars and empty cells, is a failure:  the one the stdio transport raises too.
  if (!parsed.success) throw failed("Google Sheets answered without a table", true);
  return parsed.data.values ?? [];
}

/** The append URL:  the table's own width, from the live header. */
export function appendUrl(spreadsheetId, width) {
  return `${valuesUrl(spreadsheetId, `${QUOTED_TAB}!A:${columnLetter(width)}`)}:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS`;
}

function uncertain(what, status = null) {
  return new ToolError(
    "outcome_unknown",
    `Google Sheets ${what}, so the row may or may not have been appended to the ${TAB} tab.  It was not retried.  Read the tab before appending again.`,
    { extra: status === null ? {} : { status } },
  );
}

/**
 * The one write:  values.append with RAW and INSERT_ROWS.  Sent once.  HTTP 429 that outlasts its
 * retries is a refusal (nothing was written);  a 5xx, a lost answer or a 2xx with no receipt is
 * `outcome_unknown`.
 */
export async function appendRow(fetchImpl, token, spreadsheetId, row, sleep) {
  let reply;
  try {
    reply = await sheetsRequest(fetchImpl, token, appendUrl(spreadsheetId, row.length), { method: "POST", body: JSON.stringify({ values: [row] }) }, sleep);
  } catch (error) {
    if (error instanceof SheetsUnreachable) throw uncertain("did not answer the append");
    throw error;
  }
  if (reply.status === 429) throw new ToolError("sheets_write_failed", "Google Sheets quota retries exhausted", { retryable: true });
  if (reply.status >= 500) throw uncertain(`answered HTTP ${reply.status}`, reply.status);
  if (!reply.ok) throw new ToolError("sheets_write_failed", `Google Sheets answered HTTP ${reply.status}`, { retryable: false });
  const parsed = ReceiptSchema.safeParse(reply.data);
  // A 2xx whose body is not this receipt says nothing about what was written.
  if (!parsed.success) throw uncertain("answered without a receipt for the append", reply.status);
  const { updatedRange, updatedRows } = parsed.data.updates;
  return { updated_range: updatedRange, updated_rows: updatedRows ?? null };
}

const defaultSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function bestEffort(fn) {
  try {
    await fn();
  } catch {
    // The idempotency row guards the write;  losing it never turns a landed append into a failure.
  }
}

/**
 * The idempotency row this append runs under, in the store the Zulip posts and the recall writes
 * already use.  An explicit key lasts a day;  without one the same row from the same seat is one
 * append for ten minutes.  The prefixes are this tool's own, so no key meets a Zulip or recall row.
 */
export async function idemKey(explicit, seat, row) {
  if (explicit) return { key: `ck:${explicit}`, ttlMs: EXPLICIT_TTL_MS };
  return { key: `ci:${await sha256Hex(stableJson([NAME, seat, row]))}`, ttlMs: IMPLICIT_TTL_MS };
}

export const SECRET_CONSUMERS_METHODS = {
  async tool_secret_consumers_log(args, audit) {
    if (!Array.isArray(this.known)) throw new ToolError("not_configured", "secret-consumers credential scan list this.known is not configured");
    const env = this.workerEnv;
    const known = [...this.known, env?.[SHEETS_SA_TOKEN_BINDING]].filter((value) => typeof value === "string");
    // The whole argument object is validated before any value of it is read;  then everything the
    // caller wrote in `fields` is scanned before any request or output.
    const parsed = checkedArgs(args);
    const entries = checkedFields(parsed.fields, known);
    const spreadsheetId = spreadsheetIdFrom(env);
    const dryRun = parsed.dry_run === true;
    const base = { dry_run: dryRun, spreadsheet_id: spreadsheetId, tab: TAB };
    if (!env) throw new ToolError("not_configured", "secret-consumers logging is not bound on this Worker");
    const fetchImpl = globalThis.fetch.bind(globalThis);
    const sleep = this.sleep ?? defaultSleep;
    await this.reserve("read");
    const sa = await loadServiceAccount(env);
    const loaded = [...known, ...loadedServiceAccountSecrets(sa)];
    scanFields(entries, loaded);
    const token = await googleAccessToken(sa, fetchImpl);
    scanFields(entries, [...loaded, token]);

    // No fields:  the caller learns the columns and the size of the tab, and nothing is written.
    if (entries.length === 0) {
      const facts = tabFacts(await readRange(fetchImpl, token, spreadsheetId, QUOTED_TAB, sleep));
      const structured = { ...base, ...facts, appended: false };
      return okResult(JSON.stringify(structured), structured);
    }

    const headers = headerRow(await readRange(fetchImpl, token, spreadsheetId, HEADER_RANGE, sleep));
    const mapped = mapFields(headers, entries);
    if (dryRun) {
      const structured = { ...base, ...mapped, appended: false };
      return okResult(JSON.stringify(structured), structured);
    }

    // The same idempotency rows the Zulip posts and the recall writes use (the seat's SeatGate).
    const idem = await idemKey(parsed.idempotency_key, this.seat, mapped.row);
    audit.idem_ref = (await sha256Hex(idem.key)).slice(0, 12);
    const again = (row) => {
      const first = row?.result ?? { ...base, ...mapped, updated_range: typeof row?.id === "string" ? row.id : null, updated_rows: null };
      const structured = { ...first, duplicate: true };
      return okResult(JSON.stringify(structured), structured);
    };
    const prior = await this.gate.idemPeek({ key: idem.key });
    if (prior) return again(prior);
    const begun = await this.gate.idemBegin({ key: idem.key, ttlMs: idem.ttlMs, fields: { kind: NAME } });
    if (begun.verdict === "busy") throw new ToolError("rate_limited", "the same append is already in flight in another chat of this seat", { retryable: true, retryAfterS: 30 });
    if (begun.verdict === "duplicate") return again(begun.row);
    if (begun.verdict === "reconcile") {
      // An earlier attempt with this key was cut off:  nobody can say whether it landed, so it is not sent again.
      await bestEffort(() => this.gate.idemSet({ key: idem.key, changes: { state: "unknown" } }));
      throw new ToolError("outcome_unknown", `an earlier append with this key was cut off, so the row may or may not be in the ${TAB} tab.  It was not sent again.  Read the tab before appending again.`);
    }
    try {
      await this.reserve("write");
    } catch (error) {
      await bestEffort(() => this.gate.idemDrop({ key: idem.key }));
      throw error;
    }
    let receipt;
    try {
      receipt = await appendRow(fetchImpl, token, spreadsheetId, mapped.row, sleep);
    } catch (error) {
      const unknown = error instanceof ToolError && error.code === "outcome_unknown";
      await bestEffort(() => (unknown ? this.gate.idemSet({ key: idem.key, changes: { state: "unknown" } }) : this.gate.idemDrop({ key: idem.key })));
      throw error;
    }
    const structured = { ...base, ...mapped, appended: true, ...receipt, duplicate: false };
    await bestEffort(() => this.gate.idemSet({ key: idem.key, changes: { state: "sent", id: receipt.updated_range, result: structured } }));
    audit.row_len = mapped.row.join("").length;
    return okResult(JSON.stringify(structured), structured);
  },
};
