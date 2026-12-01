// OPS-1151: the alert-ingress scanner honors scan:allow(reason).
import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { scanForCredential, setScanOverrideNotifier } from "./secret-scan.js";

// Scanner fixture only, never a credential: built at runtime so no key-shaped literal is committed.
const KEY = "ghp_" + createHash("sha256").update("ops-1151-ingress-override").digest("hex").slice(0, 36);

test("refused without the marker, waived with it, logged without the value", () => {
  assert.equal(scanForCredential("token: " + KEY), "GitHub token");
  const logs = [];
  const warn = console.warn;
  console.warn = (m) => logs.push(String(m));
  const sent = [];
  setScanOverrideNotifier((e) => sent.push(e));
  try {
    assert.equal(scanForCredential("fixture scan:allow(test fixture)\n" + KEY), null);
  } finally {
    console.warn = warn;
    setScanOverrideNotifier(null);
  }
  assert.equal(sent.length, 1);
  assert.ok(logs.length >= 1 && !logs.join("").includes(KEY));
});

test("a second unmarked copy is still refused, and a marker two lines away does not waive", () => {
  assert.equal(scanForCredential(`a ${KEY} scan:allow(x)\n\nb ${KEY}`), "GitHub token");
  assert.equal(scanForCredential(`scan:allow(x)\n\n${KEY}`), "GitHub token");
});
