import { assertDocumentBodyLength, assertDocumentStamp, assertPublicInputs, DOCUMENT_BODY_FENCE, DOCUMENT_STAMP_FENCE } from "./linear-public-inputs.js";
import { parse, Kind } from 'graphql';
import { ToolError, scanSecret } from './contract.js';
import { apiQuery, apiMutation } from './linear-api.js';
import { linearClean, linearFieldErrors } from './linear.js';
import { outboundGap } from "./outbound-gap.js";
import { LINEAR_NAMED_BY_NAME } from './linear-named-specs.js';
import {
  COMPACT_DEFAULT_LIMIT,
  LINEAR_LIST_SEARCH_PREFIX,
  splitFullArg,
} from './list-presentation.js';

function selectionDocument(value) {
  return parse(`fragment NamedSelection on NamedResource { ${value} }`, { maxTokens: 4000 });
}

function acceptSelection(document) {
  return document.definitions.length === 1 && document.definitions[0].kind === Kind.FRAGMENT_DEFINITION && document.definitions[0].name.value === 'NamedSelection';
}

function selectedFields(value) {
  // A field selection cannot escape its wrapper and append operations/roots.
  // One pair of wrapping braces is the selection set itself.
  const source = String(value).trim();
  let chosen = source;
  if (source.startsWith('{') && source.endsWith('}')) {
    const inner = source.slice(1, -1).trim();
    if (inner) {
      try {
        if (acceptSelection(selectionDocument(inner))) chosen = inner;
      } catch { /* the caller's text is checked below */ }
    }
  }
  let document;
  try { document = selectionDocument(chosen); }
  catch { throw new ToolError('invalid_argument', 'selection must contain only GraphQL response fields.'); }
  if (!acceptSelection(document)) throw new ToolError('invalid_argument', 'selection must contain only GraphQL response fields.');
  return chosen;
}

export function buildNamedOperation(name, args) {
  const entry = LINEAR_NAMED_BY_NAME[name];
  if (!entry) throw new ToolError('invalid_argument', 'Unknown named Linear command.');
  const command = entry.variants ? (args.id !== undefined ? entry.variants.update : entry.variants.create) : entry;
  if (entry.variants) {
    for (const key of Object.keys(entry.args)) {
      if (args[key] !== undefined && !Object.hasOwn(command.args, key)) {
        throw new ToolError('invalid_argument', `${key} is not supported for this save operation.  Use the matching create or update command.`);
      }
    }
  }
  const variables = {};
  const definitions = [];
  const parameters = [];
  for (const [key, arg] of Object.entries(command.args)) {
    if (args[key] === undefined) continue;
    variables[key] = args[key];
    definitions.push(`$${key}: ${arg.required && !arg.type.endsWith("!") ? `${arg.type}!` : arg.type}`);
    parameters.push(`${key}: $${key}`);
  }
  assertPublicInputs(command, variables);
  const fields = args.selection ?? command.selection;
  const operation = entry.write ? 'mutation' : 'query';
  const document = `${operation} SimpleToolsNamed${definitions.length ? `(${definitions.join(', ')})` : ''} { ${command.root}${parameters.length ? `(${parameters.join(', ')})` : ''}${fields ? ` { ${selectedFields(fields)} }` : ''} }`;
  return { entry, document, variables };
}

// The response budget applied when the caller omits max_chars, per tool.
// Only document reads differ:  one whole document routinely passes the
// shared 24,000 default (the 26.7K-char deficiency log did), and the
// document ceiling is 1,000,000 — raised from 64,000 on 2026-11-08, when
// 64,000 was both the default and the hard maximum, so a larger document
// could not be read in full at any setting.
export const NAMED_DEFAULT_MAX_CHARS = Object.freeze({ linear_get_document: 1000000 });

// Slice a document read's content before the response budgets see it, so a
// document past the 1,000,000 ceiling still reads in full across calls:
// the caller walks content_offset by the returned slice length until it
// reaches content_total.  The offsets and total count the cleaned text.
// Only the linearCall result is rewritten;  every
// other tools method binds through to the real object unchanged.
function sliceDocumentContent(tools, offset, length) {
  return new Proxy(tools, {
    get(target, prop) {
      if (prop === "linearCall") {
        return async (fn, opts) => {
          const data = await target.linearCall(fn, opts);
          const doc = data?.document;
          if (doc && typeof doc.content === "string") {
            // Clean the whole document before slicing, the same way the
            // response pass cleans an unsliced read:  a secret that straddles
            // a slice boundary would otherwise pass the scan in both halves,
            // and the offsets would drift once a slice was rewritten.
            const scrubbed = target.scrub(doc.content);
            const full = scanSecret(scrubbed, target.known) ? "[redacted secret]" : linearClean(scrubbed)[0];
            const total = full.length;
            const slice = length === undefined ? full.slice(offset) : full.slice(offset, offset + length);
            const next = { ...data, document: { ...doc, content: slice, content_total: total, content_offset: offset } };
            const partial = data?.[linearFieldErrors];
            if (partial) Object.defineProperty(next, linearFieldErrors, { value: partial, enumerable: false });
            return next;
          }
          return data;
        };
      }
      const value = Reflect.get(target, prop, target);
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
}


// The length of a document body, measured the way the read path measures it,
// so the number a caller saw as content_total is the number the fence must
// carry.
function documentBodyLength(tools, text) {
  const scrubbed = tools.scrub(text);
  const cleaned = scanSecret(scrubbed, tools.known) ? "[redacted secret]" : linearClean(scrubbed)[0];
  return cleaned.length;
}

// The length of the body Linear actually receives.  The outbound formatter
// rewrites the body before the write, and it can shorten it:  the entity form
// of the sentence gap is longer than the character it becomes, so a body that
// looked long enough can arrive short enough to truncate the document.  The
// fence has to measure the body that is sent, not the one the caller typed.
function outgoingBodyLength(tools, text) {
  return documentBodyLength(tools, outboundGap(text));
}

// The live body of a document and the stamp of that body, read from Linear
// before a write.
async function liveDocumentBody(tools, id) {
  await tools.reserveLinear("read");
  const result = await tools.linearCall(() => tools.linear.call(
    "query SimpleToolsDocumentBody($id: String!) { document(id: $id) { content updatedAt } }", { id },
  ));
  const document = result?.document;
  if (typeof document?.content !== "string") {
    throw new ToolError("not_found", "The document has no readable body, so its length cannot be checked.");
  }
  return { length: documentBodyLength(tools, document.content), updatedAt: document.updatedAt ?? null };
}

// The stamp of a document alone:  a cheap re-read that catches an edit made
// while this update was being prepared.
async function liveDocumentStamp(tools, id) {
  await tools.reserveLinear("read");
  const result = await tools.linearCall(() => tools.linear.call(
    "query SimpleToolsDocumentStamp($id: String!) { document(id: $id) { updatedAt } }", { id },
  ));
  return result?.document?.updatedAt ?? null;
}

// A document update replaces the whole body, so a body shorter than the live
// body is refused unless the caller confirms the live length with the fence
// argument.  The fence rides on the command declaration, so every other
// command keeps its behaviour.
async function guardDocumentBody(tools, entry, args) {
  const command = entry.variants ? (args.id !== undefined ? entry.variants.update : entry.variants.create) : entry;
  const localArgs = command.localArgs || {};
  if (!Object.hasOwn(localArgs, DOCUMENT_BODY_FENCE) && !Object.hasOwn(localArgs, DOCUMENT_STAMP_FENCE)) return;
  const body = args.input && typeof args.input === "object" ? args.input.content : undefined;
  if (typeof body !== "string") return;
  if (typeof args.id !== "string" || !args.id) {
    throw new ToolError("invalid_argument", "A document update needs a document id.");
  }
  const live = await liveDocumentBody(tools, args.id);
  assertDocumentStamp({ liveStamp: live.updatedAt, fence: args[DOCUMENT_STAMP_FENCE] });
  assertDocumentBodyLength({ bodyLength: outgoingBodyLength(tools, body), liveLength: live.length, fence: args[DOCUMENT_BODY_FENCE] });
  // Linear's public documentUpdate takes no version precondition, so the write
  // cannot be made atomic with the read.  The closest guard the public API
  // allows is a cheap stamp re-read right before the write:  a document
  // edited in between is refused instead of overwritten.
  const stamp = await liveDocumentStamp(tools, args.id);
  if (stamp !== live.updatedAt) {
    throw new ToolError("document_changed", "document_changed:  the document was edited while this update was being prepared, so the body length check ran against stale content.  Read the document again and repeat the update.");
  }
}

export function callNamedLinear(tools, name, args, audit) {
  const { args: workArgs, full } = splitFullArg(args);
  if (!full && workArgs.first === undefined && name.startsWith(LINEAR_LIST_SEARCH_PREFIX)) {
    workArgs.first = COMPACT_DEFAULT_LIMIT;
  }
  const { entry, document, variables } = buildNamedOperation(name, workArgs);
  const shared = { variables, max_chars: workArgs.max_chars ?? NAMED_DEFAULT_MAX_CHARS[name], full };
  if (entry.write) {
    return guardDocumentBody(tools, entry, workArgs).then(() => apiMutation(
      tools, { ...shared, mutation: document, idempotency_key: args.idempotency_key, session: args.session }, audit,
    ));
  }
  if (name === "linear_get_document" && (workArgs.content_offset !== undefined || workArgs.content_length !== undefined)) {
    const offset = workArgs.content_offset ?? 0;
    if (!Number.isInteger(offset) || offset < 0) {
      throw new ToolError("invalid_argument", "content_offset must be a non-negative integer.");
    }
    if (workArgs.content_length !== undefined && (!Number.isInteger(workArgs.content_length) || workArgs.content_length < 1 || workArgs.content_length > 1000000)) {
      throw new ToolError("invalid_argument", "content_length must be an integer between 1 and 1,000,000.");
    }
    return apiQuery(sliceDocumentContent(tools, offset, workArgs.content_length), { ...shared, query: document, full: true }, { compactName: name });
  }
  return apiQuery(tools, { ...shared, query: document }, { compactName: name });
}
