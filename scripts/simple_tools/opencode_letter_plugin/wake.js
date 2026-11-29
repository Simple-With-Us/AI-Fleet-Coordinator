// OpenCode plugin: a native wake inbox, the in-process half of the OpenCode native wake route
// (the wake-router buildout, other-platform parity).  The other half is `opencode_wake.py`, which
// writes one request file here per wake and reads one receipt back;  this file is the part that has
// to run inside OpenCode:  it owns the session.prompt call, because only a plugin holds the v2
// context (`ctx.session.prompt`) of the shared service the fleet's chats live in.
//
// Why this exists.  The route before it ran `opencode run --session <id>` as a child and took the
// exit code:  a 0 says the prompt reached the session and nothing more, so every receipt read
// ack "unknown".  A plugin can call `session.prompt` with a caller-fixed message id and keep the
// answer.  In the pinned server source (v2.2.2 and v2.1.1, packages/core/src/session/session.ts
// and session/inbox.ts) prompt first reconciles the id against durable records:  a matching one is
// returned as-is (idempotent re-present, no second write, no second event), a conflicting one
// (same id, another session or type) is a LifecycleConflict that the HTTP layer answers 409, and
// only otherwise is the item admitted - and `prompt` returns after the durable admission, so a
// success return means the wake text is persisted.  The reconcile check runs against the durable
// store before anything is written, so a retry of the same wake with the same id either presents
// the original row or admits fresh:  no path duplicates.
//
// The protocol.  One private folder (0700), the adapter's state dir + /wake-inbox:
// - the engine keeps `engine.json` there, rewritten every poll:  {pid, version, prompt, at}.
//   `prompt` says whether any loaded plugin copy was given a context with session.prompt.  The
//   adapter calls the engine live only while this file is fresh;  a missing, stale or incapable
//   marker is the one case it falls back to the CLI child, because that is a definite pre-send
//   state:  no request was written, so nothing can duplicate.
// - a request `<wake_id>.request.json`:  {wake_id, session_id, directory, message_id, text,
//   sent_at}.  The adapter writes it O_EXCL 0600, so one wake has at most one request in flight.
// - a receipt `<wake_id>.receipt.json`, written 0600 by tmp-and-rename after the request's file is
//   read:  {wake_id, session_id, message_id, status, ...}.  Statuses:
//     persisted  prompt returned the durable row and every proof field matches the request:  id,
//                sessionID, type "user", and payload.text exactly.  The pinned source
//                (SessionPromptOutput = SessionInbox.User, returned after the durable admission)
//                is what makes the return that proof;  a void, partial or mismatched return is
//                NOT persisted - it is `error` (shape not the pinned one) or `conflict` (the id's
//                durable row carries another session or another text, e.g. a retried wake id with
//                changed words).  `enqueued_seen` says the engine also saw the
//                session.inbox.enqueued event for the pair, which a fresh admit publishes and a
//                re-present does not.
//     refused    a definite pre-send rejection:  bad-request, session-not-found,
//                session-archived, session-subagent, workspace-mismatch.  prompt was never
//                reached.  session-not-found is answered only on ownership proof (the session
//                came through this process's own handles or its own event stream);  without it
//                the request stays in the folder for the owning process, and a wake whose
//                session simply does not exist ends through the adapter's await as unknown
//                rather than as a dead answer from a stranger.
//     conflict   prompt refused the id (the 409 path), or the returned row is not this request's
//                content.  Something was persisted under that id, so the adapter records
//                delivered-null (the router's `unknown` outcome), and never falls back or retries.
//     error      anything else, including a return shape the pinned source does not promise.  The
//                send's state is not known:  same router `unknown`, no fallback;  a later retry
//                of the same wake re-presents the same id, which cannot duplicate.
// - the request file is deleted once its receipt is written.  A request whose adapter stopped
//    waiting is still answered:  the receipt waits for the retry that asks for it.
//
// The rules (the same as the letter engine's, in index.js).
// - Nothing here blocks a chat:  the poll is a timer, every failure ends as a receipt, nothing is
//   printed.  One engine on globalThis, shared with the letter engine's process-wide slot:  every
//   plugin copy feeds its events in and the engine handles each request once.
// - The workspace check is double-sided.  The adapter has already matched the session's recorded
//   directory against the configured workspace from the runtime store;  the engine refuses a
//   request whose directory is not the session's own when the session answers one.  A session
//   shape without a directory field is not refused here:  the store-side preflight is the binding
//   of record and the receipt says the field was absent.
// - Wake text is untrusted data:  it is read from the request file and passed to prompt as a
//   string, never through a shell, and the adapter has already refused a wake whose fields carry
//   credential material.  Receipts and the log record ids and statuses only, never the text.

import {
  existsSync,
  lstatSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

export const WAKE_PLUGIN_VERSION = 1;
const ENGINE_FILE = "engine.json";
const REQUEST_SUFFIX = ".request.json";
const RECEIPT_SUFFIX = ".receipt.json";
const POLL_MS = 2000; // a wake waits at most about this long for the engine to notice it
const PER_TICK = 8; // requests answered in one poll; the rest wait for the next
const SEEN_BOUND = 512; // enqueued pairs remembered for receipt correlation
const TEXT_CHARS = 8192; // the adapter's own wake text is far shorter; this only bounds a bad file
const SESSION_RE = /^ses_[A-Za-z0-9]{8,64}$/;
const MESSAGE_RE = /^msg_[A-Za-z0-9_]{8,80}$/;
const WAKE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/; // WR.WAKE_ID_RE in wake_router.py

function text(value) {
  return typeof value === "string" ? value.trim() : "";
}

// The same folder opencode_wake.py's `state_dir(env)` computes:  $OPENCODE_ROUTER_STATE, or the
// default under HOME, then /wake-inbox.
export function wakeInboxDir(env = process.env) {
  const explicit = text(env.OPENCODE_ROUTER_STATE);
  const base = explicit || join(homedir(), ".local", "state", "wake-router", "opencode");
  return join(base, "wake-inbox");
}

// mkdir -p with 0700 on the levels this module makes, refusing a symlinked level:  the folder
// holds wake text in flight, so another user must not list it, and a symlink would send the
// receipts somewhere else.
function privateDir(folder) {
  const missing = [];
  let probe = folder;
  for (;;) {
    if (existsSync(probe)) {
      if (lstatSync(probe).isSymbolicLink()) throw new Error("refusing a symlinked inbox folder");
      break;
    }
    missing.push(probe);
    const parent = join(probe, "..");
    if (parent === probe) break;
    probe = parent;
  }
  for (const part of missing.reverse()) mkdirSync(part, { mode: 0o700 });
}

function readJson(file) {
  try {
    const body = JSON.parse(readFileSync(file, "utf8"));
    return body && typeof body === "object" ? body : null;
  } catch {
    return null;
  }
}

// A receipt is written next to its final name and renamed over it, so the adapter never reads a
// half-written one.
function writeReceipt(dir, wakeId, receipt) {
  const tmp = join(dir, `.${wakeId}.${process.pid}.${Date.now()}.tmp`);
  writeFileSync(tmp, JSON.stringify(receipt) + "\n", { mode: 0o600 });
  renameSync(tmp, join(dir, wakeId + RECEIPT_SUFFIX));
}

export function createWake({ api, log = () => {}, inboxDir, pollMs = POLL_MS } = {}) {
  const dir = inboxDir || wakeInboxDir();
  const seen = new Set(); // "sessionID\ninboxID" of session.inbox.enqueued events, for enqueued_seen
  const owned = new Set(); // session ids this process's own events or handles carried:  proof
  let cursor = null; // the request name the last tick ended on:  round-robin service
  let timer = null;

  function note(kind, fields) {
    try {
      log("wake." + kind, fields);
    } catch {
      /* a log line never stops a wake */
    }
  }

  function remember(key) {
    seen.add(key);
    if (seen.size > SEEN_BOUND) seen.delete(seen.values().next().value);
  }

  // The event stream the letter engine already subscribes to feeds this too:  a fresh admit
  // publishes session.inbox.enqueued with the caller-fixed id, a re-present does not, which is
  // what lets a receipt say which of the two a success was.  Every session.* event also records
  // ownership:  this folder is shared by every OpenCode process using the same state dir, and a
  // process may answer a definitive session-not-found only for a session it has positive
  // knowledge of - one its own event stream carried or its own handles returned.  A process
  // that never saw the session cannot tell "deleted" from "owned by another process sharing this
  // inbox".
  function onEvent(event) {
    if (!event || typeof event !== "object") return;
    const data = event.data && typeof event.data === "object" ? event.data : {};
    if (String(event.type || "").startsWith("session.")) {
      const sid = text(data.sessionID) || text(data.info && data.info.id);
      if (sid) owned.add(sid);
    }
    if (event.type !== "session.inbox.enqueued") return;
    if (text(data.sessionID) && text(data.inboxID)) remember(data.sessionID + "\n" + data.inboxID);
  }

  function writeMarker(promptCapable) {
    const tmp = join(dir, `.${ENGINE_FILE}.${process.pid}.tmp`);
    const body = { pid: process.pid, version: WAKE_PLUGIN_VERSION, prompt: promptCapable, at: Date.now() };
    try {
      writeFileSync(tmp, JSON.stringify(body) + "\n", { mode: 0o600 });
      renameSync(tmp, join(dir, ENGINE_FILE));
    } catch {
      /* a marker that cannot be written reads as no engine:  the adapter falls back */
    }
  }

  // Answers a request, or returns null when this process has no positive knowledge of the
  // session:  the request then stays in the folder for the process that owns it (or for the
  // adapter's own await to end as the safe unknown).  A definitive session-not-found is answered
  // only on ownership proof:  api.get returned the session through one of this process's own
  // handles (recorded at the time, so a later silent deletion is still this process's to
  // answer), or this process's event stream carried the session, and it is gone now (a deletion
  // is visible to every attached process, so an owner that watched it can say dead).  Any other process must stay silent:  it cannot tell a
  // deleted session from one another OpenCode process sharing this inbox owns.
  async function answer(request) {
    const wakeId = request.wake_id;
    const sessionId = request.session_id;
    const messageId = request.message_id;
    const base = { wake_id: wakeId, session_id: sessionId, message_id: messageId, at: Date.now() };

    // The request's own shape, checked here as it is on the adapter's side:  a file in this
    // folder is private but it is still data, and prompt is never called on a malformed one.
    if (
      !WAKE_ID_RE.test(wakeId) ||
      !SESSION_RE.test(sessionId) ||
      !MESSAGE_RE.test(messageId) ||
      !text(request.directory) ||
      typeof request.text !== "string" ||
      !request.text.length ||
      request.text.length > TEXT_CHARS
    ) {
      return { ...base, status: "refused", code: "bad-request" };
    }

    let session;
    try {
      session = await api.get(sessionId);
    } catch (err) {
      if (/not.?found/i.test(String((err && err.name) || "") + " " + String((err && err.message) || ""))) {
        if (owned.has(sessionId)) return { ...base, status: "refused", code: "session-not-found" };
        return null; // not this process's session to pronounce dead
      }
      return { ...base, status: "error", error: String((err && err.name) || "error").slice(0, 80) };
    }
    if (!session || typeof session !== "object") {
      if (owned.has(sessionId)) return { ...base, status: "refused", code: "session-not-found" };
      return null;
    }
    // A session this process's own handles returned is ownership proof as much as an event is:
    // record it, so a later deletion - even one this process's event stream missed while
    // disconnected - is still this process's to answer dead, not a timeout unknown.
    owned.add(sessionId);
    if (owned.size > SEEN_BOUND) owned.delete(owned.values().next().value);
    if (session.time && session.time.archived) return { ...base, status: "refused", code: "session-archived" };
    if (session.parentID) return { ...base, status: "refused", code: "session-subagent" }; // a chat another chat started

    // The double-sided binding, fail-closed:  Session.Info carries location.directory in both
    // pinned versions (schema session.ts: `location: Location.Ref`; location.ts: Ref.directory),
    // so a session that does not answer its own directory is a shape the source does not promise,
    // and prompt is not called for it.  The comparison is byte-exact after trimming the request
    // and dropping trailing slashes on both sides;  any deeper difference in how the two sides
    // spell the same directory (symlinks, unicode form) is a live-service adoption check, not
    // something source can settle.
    const own = text(session.location && session.location.directory).replace(/\/+$/, "");
    const want = request.directory.trim().replace(/\/+$/, "");
    if (!own || own !== want) {
      return { ...base, status: "refused", code: "workspace-mismatch" };
    }

    let admitted;
    try {
      admitted = await api.prompt({
        sessionID: sessionId,
        id: messageId, // the caller-fixed id:  reconcile re-presents a matching durable row
        text: request.text,
        metadata: { wake: wakeId, source: "wake-router" },
        delivery: "queue",
      });
    } catch (err) {
      const name = String((err && err.name) || "");
      const message = String((err && err.message) || "");
      const tag = String((err && err._tag) || "");
      if (/conflict/i.test(name + " " + message + " " + tag) || /\b409\b/.test(message))
        return { ...base, status: "conflict", code: "prompt-id-conflict" };
      if (/not.?found/i.test(name + " " + message)) return { ...base, status: "refused", code: "session-not-found" };
      return { ...base, status: "error", error: (name || "error").slice(0, 80) };
    }

    // The exact persisted-row proof.  The pinned source types the return as the durable
    // SessionInbox.User row, answered after the admission completes, so identity, session and
    // content are all checked against the request before "persisted" is claimed:  a re-present of
    // a row an earlier attempt wrote passes the same checks, and a row with the same id but other
    // words (a retried wake id with changed text) is a conflict, never a confirmation.  A return
    // that is not that row at all is a shape the source does not promise:  error, unknown state.
    const row = admitted && typeof admitted === "object" ? admitted : null;
    const payload = row && row.payload && typeof row.payload === "object" ? row.payload : null;
    if (!row || text(row.id) !== messageId) {
      return { ...base, status: "error", error: "unverified-return", admitted_id: (row && row.id) || null };
    }
    if (text(row.sessionID) !== sessionId || row.type !== "user" || !payload || payload.text !== request.text) {
      return { ...base, status: "conflict", code: "prompt-identity-mismatch" };
    }
    return {
      ...base,
      status: "persisted",
      admitted_id: row.id,
      delivery: text(row.delivery) || null,
      enqueued_seen: seen.has(sessionId + "\n" + messageId),
    };
  }

  async function handle(name) {
    const wakeId = name.slice(0, -REQUEST_SUFFIX.length);
    const file = join(dir, name);
    if (!WAKE_ID_RE.test(wakeId)) {
      // A receipt is named after its wake id, so an id that is not one can never be written to:
      // the file goes unanswered rather than the name becoming a path.
      note("bad-name", { name: name.slice(0, 80) });
      rmSync(file, { force: true });
      return;
    }
    const request = readJson(file);
    let receipt;
    if (request === null) {
      // An unreadable request is answered so it does not block its wake forever;  the adapter's
      // own write is atomic, so this is a foreign or truncated file, and nothing was sent for it.
      receipt = { wake_id: wakeId, message_id: "", status: "refused", code: "bad-request", at: Date.now() };
    } else {
      try {
        receipt = await answer(request);
      } catch (err) {
        receipt = {
          wake_id: request.wake_id || wakeId,
          message_id: request.message_id || "",
          status: "error",
          error: String((err && err.name) || "error").slice(0, 80),
          at: Date.now(),
        };
      }
      if (receipt === null) {
        // Another process sharing this inbox may own the session:  the request stays, unanswered
        // by us, for its owner's next poll.  If no owner exists the adapter's own await ends the
        // wake as unknown, which is the safe direction next to a false dead.
        note("not-mine", { wake_id: request.wake_id || wakeId });
        return;
      }
    }
    // The receipt is written under the request file's own name when the body's id is not one:
    // a wake id is a name, never a path.
    const receiptId = WAKE_ID_RE.test(String(receipt.wake_id || "")) ? receipt.wake_id : wakeId;
    receipt.wake_id = receiptId;
    try {
      writeReceipt(dir, receiptId, receipt);
      rmSync(file, { force: true });
      note("receipt", { wake_id: receipt.wake_id, status: receipt.status, code: receipt.code || "" });
    } catch (err) {
      note("receipt.error", { wake_id: receipt.wake_id, error: String(err).slice(0, 120) });
    }
  }

  // One poll:  refresh the liveness marker, then answer the oldest requests.  Exported for tests:
  // a test calls tick() itself and never starts the timer.
  //
  // Fairness:  the slice rotates across ALL pending names instead of always taking the sorted
  // prefix.  A fixed prefix starves twice over:  more than PER_TICK stranded requests (kept for
  // their owning process under the not-mine rule) would keep every later name out of the slice
  // forever, and a sustained full slice of new arrivals would keep every stranded name out.
  // The cursor remembers the last name served and the next poll starts after it, wrapping
  // around, so every pending name - declined, fresh, or behind a full slice of either - is
  // reached within ceil(count / PER_TICK) polls for a fixed backlog. Dynamic arrivals can extend
  // that bound; this does not promise a deadline under unbounded input. Custody is unchanged: names are only read
  // here, and a request is still consumed only by the process that answers it.  The cursor is
  // in-process memory;  a restart begins at the beginning, the same bounded delay.
  async function tick(promptCapable = engine.promptCapable()) {
    writeMarker(promptCapable);
    let names;
    try {
      names = readdirSync(dir)
        .filter((name) => name.endsWith(REQUEST_SUFFIX))
        .sort();
    } catch {
      return 0;
    }
    const after = cursor === null ? names : names.filter((name) => name > cursor);
    const ordered = [...after, ...names.slice(0, names.length - after.length)];
    let done = 0;
    for (const name of ordered.slice(0, PER_TICK)) {
      if (!existsSync(join(dir, name))) continue; // another tick of a shutting-down copy took it
      await handle(name);
      cursor = name;
      done++;
    }
    return done;
  }

  const engine = {
    dir,
    onEvent,
    tick,
    promptCapable: () => false, // replaced by start(): the value the marker carries
    start(capable = () => true) {
      try {
        privateDir(dir);
        writeMarker(capable());
        timer = setInterval(() => {
          tick().catch((err) => note("tick.error", { error: String(err).slice(0, 120) }));
        }, pollMs);
        timer.unref();
        engine.promptCapable = capable;
      } catch (err) {
        if (timer) clearInterval(timer);
        timer = null;
        engine.promptCapable = () => false;
        try { rmSync(join(dir, ENGINE_FILE), { force: true }); } catch { /* unusable marker path */ }
        throw err;
      }
      // No start line in the letter log:  the marker file is the liveness record, and the log
      // stays the letters' own plus wake receipts.
      return engine;
    },
    async stop() {
      if (timer) clearInterval(timer);
      timer = null;
      try {
        rmSync(join(dir, ENGINE_FILE), { force: true });
      } catch {
        /* a marker that stays behind is stale within seconds and reads as no engine */
      }
    },
  };
  return engine;
}

// The liveness window the adapter allows the marker:  a few polls.  Kept here and in
// opencode_wake.py (_NATIVE_STALE_SECONDS);  the two must agree, and the python value is the one
// the delivery decision reads.
export const MARKER_STALE_MS = 30 * 1000;
