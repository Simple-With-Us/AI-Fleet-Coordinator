// Tests for the OpenCode plugin wake engine (the native wake route's in-process half):
// node --test scripts/simple_tools/tests/opencode_wake_plugin.test.mjs
// The OpenCode side (session.get and session.prompt) is faked;  the inbox is a real temporary
// folder, because the request/receipt protocol is the point.
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { createWake, wakeInboxDir } from "../opencode_letter_plugin/wake.js";

const SID = "ses_aaaaaaaaaaaaaaaaaaaaaaaaaa";
const MID = "msg_wake_0123456789abcdef01234567";

function harness({ sessions = {}, promptResult, promptError } = {}) {
  const prompts = [];
  const logs = [];
  const api = {
    get: async (sid) => {
      if (!(sid in sessions)) {
        const err = new Error("session not found");
        err.name = "NotFoundError";
        throw err;
      }
      return sessions[sid];
    },
    prompt: async (input) => {
      prompts.push(input);
      if (promptError) throw promptError;
      if (promptResult) return typeof promptResult === "function" ? promptResult(input) : promptResult;
      // The pinned return:  the durable SessionInbox.User row, after admission.
      return {
        id: input.id,
        sessionID: input.sessionID,
        type: "user",
        payload: { text: input.text, metadata: input.metadata },
        delivery: input.delivery,
        time: { created: 1 },
      };
    },
  };
  const dir = mkdtempSync(join(tmpdir(), "wake-inbox-"));
  const engine = createWake({ api, inboxDir: dir, log: (kind, fields) => logs.push([kind, fields]) });
  return { engine, api, prompts, logs, dir };
}

function writeRequest(dir, body, name = "w1-abcdef.request.json") {
  writeFileSync(join(dir, name), JSON.stringify(body) + "\n", { mode: 0o600 });
}

function request(overrides = {}) {
  return {
    wake_id: "w1-abcdef",
    session_id: SID,
    directory: "/fleet/work",
    message_id: MID,
    text: "[OpenCode wake] You were tagged in Zulip (wake id w1-abcdef).",
    sent_at: 1,
    ...overrides,
  };
}

function receipt(dir, wakeId = "w1-abcdef") {
  return JSON.parse(readFileSync(join(dir, `${wakeId}.receipt.json`), "utf8"));
}

const CHAT = { location: { directory: "/fleet/work" } };

test("a request is answered persisted, with the caller-fixed id and queue delivery", async () => {
  const { engine, prompts, dir } = harness({ sessions: { [SID]: CHAT } });
  engine.promptCapable = () => true; // what start() sets when a loaded copy holds session.prompt
  writeRequest(dir, request());
  assert.equal(await engine.tick(), 1);
  const answer = receipt(dir);
  assert.equal(answer.status, "persisted");
  assert.equal(answer.message_id, MID);
  assert.equal(answer.session_id, SID);
  assert.equal(answer.admitted_id, MID);
  assert.equal(answer.delivery, "queue");
  assert.equal(existsSync(join(dir, "w1-abcdef.request.json")), false); // the request is consumed
  assert.equal(prompts.length, 1);
  // The plugin-facing call (SessionPromptInput in the pinned client api.ts):  the caller-fixed id
  // is `id`, the wake text is `text` - not the model-hook shape.
  assert.deepEqual(prompts[0], {
    sessionID: SID,
    id: MID,
    text: request().text,
    metadata: { wake: "w1-abcdef", source: "wake-router" },
    delivery: "queue",
  });
  // The liveness marker says the engine answers and can prompt.
  const marker = JSON.parse(readFileSync(join(dir, "engine.json"), "utf8"));
  assert.equal(marker.prompt, true);
  assert.equal(marker.version, 1);
});

test("the marker carries the capability it is started with", async () => {
  const { engine, dir } = harness();
  engine.promptCapable = () => false;
  await engine.tick(false);
  assert.equal(JSON.parse(readFileSync(join(dir, "engine.json"), "utf8")).prompt, false);
});

test("enqueued_seen follows the event stream:  a fresh admit publishes it, a re-present does not", async () => {
  const { engine, dir } = harness({ sessions: { [SID]: CHAT } });
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).enqueued_seen, false); // no event arrived

  writeRequest(dir, request({ wake_id: "w1-fresh" }), "w1-fresh.request.json");
  engine.onEvent({ type: "session.inbox.enqueued", data: { sessionID: SID, inboxID: MID } });
  await engine.tick();
  assert.equal(receipt(dir, "w1-fresh").enqueued_seen, true);
});

test("an unknown session is refused session-not-found only with ownership proof, and never prompted", async () => {
  const { engine, prompts, dir } = harness();
  engine.onEvent({ type: "session.created", data: { sessionID: SID } }); // this process knew it
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).status, "refused");
  assert.equal(receipt(dir).code, "session-not-found"); // owned and now gone: a real dead
  assert.equal(prompts.length, 0);
});

test("an archived session is refused before prompt", async () => {
  const sessions = { [SID]: { ...CHAT, time: { archived: 1700000000000 } } };
  const { engine, prompts, dir } = harness({ sessions });
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).code, "session-archived");
  assert.equal(prompts.length, 0);
});

test("a chat another chat started is refused session-subagent", async () => {
  const sessions = { [SID]: { ...CHAT, parentID: "ses_parent00000000000000000000" } };
  const { engine, prompts, dir } = harness({ sessions });
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).code, "session-subagent");
  assert.equal(prompts.length, 0);
});

test("a directory that is not the session's own is refused workspace-mismatch", async () => {
  const sessions = { [SID]: { location: { directory: "/elsewhere" } } };
  const { engine, prompts, dir } = harness({ sessions });
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).code, "workspace-mismatch");
  assert.equal(prompts.length, 0);
});

test("a session that answers no directory is refused:  the binding check fails closed", async () => {
  // Session.Info carries location.directory in both pinned versions, so its absence is a shape
  // the source does not promise, and prompt is not called.
  const { engine, prompts, dir } = harness({ sessions: { [SID]: { title: "BB: chat" } } });
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).code, "workspace-mismatch");
  assert.equal(prompts.length, 0);
});

test("a return that is not the pinned durable row is error, never persisted", async () => {
  const { engine, dir } = harness({ sessions: { [SID]: CHAT }, promptResult: undefined });
  // promptResult undefined keeps the default row;  a void return needs an explicit override:
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).status, "persisted"); // control: the default row passes

  const voidEngine = harness({ sessions: { [SID]: CHAT }, promptResult: () => undefined });
  writeRequest(voidEngine.dir, request());
  await voidEngine.engine.tick();
  const answer = receipt(voidEngine.dir);
  assert.equal(answer.status, "error");
  assert.equal(answer.error, "unverified-return");

  const bareId = harness({ sessions: { [SID]: CHAT }, promptResult: (input) => ({ id: input.id }) });
  writeRequest(bareId.dir, request());
  await bareId.engine.tick();
  assert.equal(receipt(bareId.dir).status, "conflict"); // the row is not this request's content
});

test("a re-presented row with other words is a conflict, not a confirmation", async () => {
  // The wake id was already used with a different text:  reconcile re-presents that row (it
  // matches on session and type, not text), so the content check is what refuses to confirm it.
  const prior = (input) => ({
    id: input.id,
    sessionID: input.sessionID,
    type: "user",
    payload: { text: "the earlier words", metadata: {} },
    delivery: "queue",
  });
  const { engine, dir } = harness({ sessions: { [SID]: CHAT }, promptResult: prior });
  writeRequest(dir, request());
  await engine.tick();
  const answer = receipt(dir);
  assert.equal(answer.status, "conflict");
  assert.equal(answer.code, "prompt-identity-mismatch");
});

test("a conflicting id is a conflict receipt, not a retry", async () => {
  const err = new Error("Prompt message ID conflicts with an existing durable record");
  err.name = "PromptConflictError";
  const { engine, dir } = harness({ sessions: { [SID]: CHAT }, promptError: err });
  writeRequest(dir, request());
  await engine.tick();
  const answer = receipt(dir);
  assert.equal(answer.status, "conflict");
  assert.equal(answer.code, "prompt-id-conflict");
});

test("any other prompt failure is an error receipt", async () => {
  const { engine, dir } = harness({ sessions: { [SID]: CHAT }, promptError: new Error("boom") });
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).status, "error");
});

test("a malformed request is refused bad-request and prompt is never reached", async () => {
  const { engine, prompts, dir } = harness({ sessions: { [SID]: {} } });
  writeRequest(dir, request({ session_id: "not-a-session" }));
  await engine.tick();
  assert.equal(receipt(dir).code, "bad-request");
  writeRequest(dir, request({ wake_id: "w1-empty", text: "" }), "w1-empty.request.json");
  await engine.tick();
  assert.equal(receipt(dir, "w1-empty").code, "bad-request");
  assert.equal(prompts.length, 0);
});

test("an unreadable request file is answered bad-request and removed", async () => {
  const { engine, dir } = harness();
  writeFileSync(join(dir, "w1-junk.request.json"), "{not json", { mode: 0o600 });
  await engine.tick();
  assert.equal(receipt(dir, "w1-junk").code, "bad-request");
  assert.equal(existsSync(join(dir, "w1-junk.request.json")), false);
});

test("a wake id that is not one is never a receipt path", async () => {
  const { engine, dir } = harness({ sessions: { [SID]: {} } });
  // The file's own name fails the id rule:  it is dropped, and no receipt is written.
  writeFileSync(join(dir, "..%2f.request.json"), JSON.stringify(request()), { mode: 0o600 });
  await engine.tick();
  assert.equal(readdirSync(dir).filter((n) => n.endsWith(".receipt.json")).length, 0);
  assert.equal(existsSync(join(dir, "..%2f.request.json")), false);
  // A well-named file whose body names another wake keeps the file's name for the receipt.
  writeRequest(dir, request({ wake_id: "../escape" }), "w1-safe.request.json");
  await engine.tick();
  const answer = receipt(dir, "w1-safe");
  assert.equal(answer.code, "bad-request");
  assert.equal(answer.wake_id, "w1-safe");
  assert.equal(existsSync(join(dir, "..", "escape.receipt.json")), false);
});

test("start refuses an unusable inbox folder and stop stays safe", async () => {
  const root = mkdtempSync(join(tmpdir(), "wake-blocked-"));
  const blocker = join(root, "blocker");
  writeFileSync(blocker, "not a folder"); // a file where the folder's parent level must be
  const { api } = harness();
  const engine = createWake({ api, inboxDir: join(blocker, "wake-inbox"), log: () => {} });
  assert.throws(() => engine.start(), (err) => err && err.code === "ENOTDIR");
  assert.equal(engine.promptCapable(), false); // a start that threw replaced nothing
  await engine.stop(); // nothing was started, and stop must not throw either
});

test("a process that never saw the session leaves the request for its owner", async () => {
  const dir = mkdtempSync(join(tmpdir(), "wake-shared-"));
  const logs = [];
  const missing = {
    get: async () => {
      const err = new Error("session not found");
      err.name = "NotFoundError";
      throw err;
    },
    prompt: async () => {
      throw new Error("a stranger must never prompt");
    },
  };
  const stranger = createWake({ api: missing, inboxDir: dir, log: (kind, fields) => logs.push([kind, fields]) });
  const prompts = [];
  const owner = createWake({
    api: {
      get: async (sid) => (sid === SID ? CHAT : null),
      prompt: async (input) => {
        prompts.push(input);
        return {
          id: input.id,
          sessionID: input.sessionID,
          type: "user",
          payload: { text: input.text, metadata: input.metadata },
          delivery: input.delivery,
          time: { created: 1 },
        };
      },
    },
    inboxDir: dir,
  });
  writeRequest(dir, request());
  await stranger.tick();
  assert.equal(existsSync(join(dir, "w1-abcdef.request.json")), true); // the request stays for its owner
  assert.equal(existsSync(join(dir, "w1-abcdef.receipt.json")), false); // and no false dead is answered
  assert.equal(prompts.length, 0);
  assert.ok(logs.some(([kind]) => kind === "wake.not-mine"));
  await owner.tick();
  assert.equal(receipt(dir).status, "persisted"); // the owning process answers the same request
  assert.equal(prompts.length, 1);
  assert.equal(existsSync(join(dir, "w1-abcdef.request.json")), false);
});

test("only a process that saw the session may answer a definitive not-found", async () => {
  const { engine, dir } = harness(); // no sessions: api.get says not-found for everything
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(existsSync(join(dir, "w1-abcdef.receipt.json")), false); // a stranger stays silent
  assert.equal(existsSync(join(dir, "w1-abcdef.request.json")), true);
  engine.onEvent({ type: "session.created", data: { sessionID: SID } }); // ownership proof arrives
  await engine.tick();
  const answer = receipt(dir);
  assert.equal(answer.status, "refused");
  assert.equal(answer.code, "session-not-found"); // an owner that watched it go can say dead
  assert.equal(existsSync(join(dir, "w1-abcdef.request.json")), false);
});

test("a session this process returned stays owned through a later silent deletion", async () => {
  const sessions = { [SID]: CHAT };
  const { engine, dir } = harness({ sessions });
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(receipt(dir).status, "persisted"); // the handles returned it: ownership is recorded
  delete sessions[SID]; // deleted while this process's event stream is disconnected: no event
  writeRequest(dir, request({ wake_id: "w2-gone" }), "w2-gone.request.json");
  await engine.tick();
  const gone = receipt(dir, "w2-gone");
  assert.equal(gone.status, "refused");
  assert.equal(gone.code, "session-not-found"); // an owner can say dead even for a silent deletion
  assert.equal(existsSync(join(dir, "w2-gone.request.json")), false);
});

test("ownership follows session events only, in both carried shapes", async () => {
  const { engine, dir } = harness();
  writeRequest(dir, request({ wake_id: "w2-upd", session_id: "ses_updated01" }), "w2-upd.request.json");
  writeRequest(dir, request({ wake_id: "w3-msg", session_id: "ses_message01" }), "w3-msg.request.json");
  engine.onEvent({ type: "session.updated", data: { info: { id: "ses_updated01" } } }); // the info shape
  engine.onEvent({ type: "message.updated", data: { sessionID: "ses_message01" } }); // not a session event
  await engine.tick();
  assert.equal(receipt(dir, "w2-upd").code, "session-not-found"); // info-shape ownership counts
  assert.equal(existsSync(join(dir, "w3-msg.receipt.json")), false); // a message event is not ownership
  assert.equal(existsSync(join(dir, "w3-msg.request.json")), true);
});

test("declined requests yield the slice: stranded not-mine names never starve an answerable one", async () => {
  const { engine, prompts, dir } = harness({ sessions: { [SID]: CHAT } });
  for (let i = 0; i < 8; i++) {
    writeRequest(
      dir,
      request({ wake_id: "a" + i + "-stray", session_id: "ses_stray00" + i }),
      "a" + i + "-stray.request.json",
    );
  }
  writeRequest(dir, request({ wake_id: "zz-owner" }), "zz-owner.request.json");
  await engine.tick(); // the fixed slice is all 8 stranded names: they decline, zz waits one poll
  assert.equal(existsSync(join(dir, "zz-owner.receipt.json")), false);
  assert.equal(prompts.length, 0);
  await engine.tick(); // declined names yield the slice: zz is answered now, never starved
  assert.equal(receipt(dir, "zz-owner").status, "persisted");
  assert.equal(prompts.length, 1);
  for (let i = 0; i < 8; i++) {
    assert.equal(existsSync(join(dir, "a" + i + "-stray.request.json")), true); // custody kept
    assert.equal(existsSync(join(dir, "a" + i + "-stray.receipt.json")), false); // no false dead
  }
});

test("round-robin reaches the last of more than two full declined slices once it is owned", async () => {
  const sessions = {};
  const { engine, dir } = harness({ sessions });
  for (let i = 0; i < 17; i++) {
    const id = "a" + String(i).padStart(2, "0") + "-stray";
    writeRequest(dir, request({ wake_id: id, session_id: "ses_stray" + String(i).padStart(3, "0") }), id + ".request.json");
  }
  await engine.tick(); // 8 served and declined
  await engine.tick(); // 16 served and declined:  more than two full slices
  assert.equal(existsSync(join(dir, "a16-stray.receipt.json")), false);
  sessions["ses_stray016"] = CHAT; // the last name becomes owned
  await engine.tick(); // the rotation reaches it on the third poll
  assert.equal(receipt(dir, "a16-stray").status, "persisted");
});

test("round-robin serves an old declined name through sustained full fresh arrivals", async () => {
  const sessions = {};
  const { engine, dir } = harness({ sessions });
  writeRequest(dir, request({ wake_id: "a0-old", session_id: "ses_old00001" }), "a0-old.request.json");
  const fresh = (n) => {
    const id = "f" + String(n).padStart(2, "0") + "-fresh";
    sessions["ses_fresh" + String(n).padStart(3, "0")] = CHAT;
    writeRequest(dir, request({ wake_id: id, session_id: "ses_fresh" + String(n).padStart(3, "0") }), id + ".request.json");
  };
  for (let i = 0; i < 8; i++) fresh(i);
  await engine.tick(); // a0-old declines, seven fresh are answered
  assert.equal(existsSync(join(dir, "a0-old.receipt.json")), false);
  for (let i = 8; i < 16; i++) fresh(i); // another full slice arrives
  sessions["ses_old00001"] = CHAT; // the old declined name becomes owned
  await engine.tick(); // a full fresh slice is served;  the wrap has not reached a0-old yet
  assert.equal(existsSync(join(dir, "a0-old.receipt.json")), false);
  await engine.tick(); // the wrap reaches it:  answered, not starved
  assert.equal(receipt(dir, "a0-old").status, "persisted");
});

test("a declined request is picked up once the session becomes answerable", async () => {
  const sessions = {};
  const { engine, dir } = harness({ sessions });
  writeRequest(dir, request());
  await engine.tick();
  assert.equal(existsSync(join(dir, "w1-abcdef.receipt.json")), false); // declined, left in place
  assert.equal(existsSync(join(dir, "w1-abcdef.request.json")), true);
  sessions[SID] = CHAT; // ownership arrives later
  await engine.tick();
  assert.equal(receipt(dir).status, "persisted"); // retried and answered
  assert.equal(existsSync(join(dir, "w1-abcdef.request.json")), false);
});

test("wakeInboxDir honors OPENCODE_ROUTER_STATE and the default under HOME", () => {
  assert.equal(
    wakeInboxDir({ OPENCODE_ROUTER_STATE: "/tmp/state-x" }),
    join("/tmp/state-x", "wake-inbox"),
  );
  const fallback = wakeInboxDir({});
  assert.match(fallback, /wake-router\/opencode\/wake-inbox$/);
});

test("stop removes the liveness marker", async () => {
  const { engine, dir } = harness();
  engine.start(() => true);
  assert.equal(existsSync(join(dir, "engine.json")), true);
  await engine.stop();
  assert.equal(existsSync(join(dir, "engine.json")), false);
});

test("only complete request files are picked up:  tmp and foreign names are left alone", async () => {
  const { engine, prompts, dir } = harness({ sessions: { [SID]: CHAT } });
  writeFileSync(join(dir, ".w1-abcdef.999.reqtmp"), '{"wake_id": "w1-abcdef", "session_', { mode: 0o600 });
  writeFileSync(join(dir, "notes.txt"), "not a request", { mode: 0o600 });
  writeFileSync(join(dir, "w1-abcdef.receipt.last"), "{}", { mode: 0o600 });
  assert.equal(await engine.tick(), 0);
  assert.equal(prompts.length, 0);
  assert.equal(readdirSync(dir).filter((n) => n.endsWith(".receipt.json")).length, 0);
  assert.equal(existsSync(join(dir, ".w1-abcdef.999.reqtmp")), true);
  assert.equal(existsSync(join(dir, "notes.txt")), true);
});

test("a capability callback failure rolls back native state and leaves stop safe", async () => {
 const dir=mkdtempSync(join(tmpdir(),"wake-marker-blocked-"));
 const {api}=harness();
 const engine=createWake({api,inboxDir:dir,log:()=>{}});
 assert.throws(()=>engine.start(()=>{throw Error("capability failure")}));
 assert.equal(engine.promptCapable(),false);
 await engine.stop();
});

test("qualification: later declined request receives service beyond two full slices", async () => {
  const sessions = {};
  const { engine, dir } = harness({ sessions });
  for (let i=0;i<24;i++) {
    const id="a"+String(i).padStart(2,"0")+"-stray";
    writeRequest(dir,request({wake_id:id,session_id:"ses_stray"+String(i).padStart(4,"0")}),id+".request.json");
  }
  for(let i=0;i<3;i++) await engine.tick();
  sessions.ses_stray0023 = {...CHAT,id:"ses_stray0023"};
  for(let i=0;i<12;i++) await engine.tick();
  assert.equal(existsSync(join(dir,"a23-stray.receipt.json")),true);
});

test("qualification: sustained fresh arrivals cannot starve an owned declined request", async () => {
  const sessions = {};
  const {engine,dir} = harness({sessions});
  writeRequest(dir,request({wake_id:"zz-old"}),"zz-old.request.json");
  await engine.tick();
  sessions[SID]=CHAT;
  for(let round=0;round<12;round++) {
    for(let i=0;i<8;i++) {
      const id="fresh"+round+"-"+i;
      writeRequest(dir,request({wake_id:id,session_id:"ses_fresh"+String(round*8+i).padStart(4,"0")}),id+".request.json");
    }
    await engine.tick();
  }
  assert.equal(existsSync(join(dir,"zz-old.receipt.json")),true);
});
