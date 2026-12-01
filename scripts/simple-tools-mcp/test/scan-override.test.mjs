// OPS-1151: the Worker's scanner honors the inline scan:allow(reason) override, like secretscan.py.
import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { scanSecret, setScanOverrideNotifier } from "../src/contract.js";

// Scanner fixture only, never a credential: built at runtime from a hash so no key-shaped literal is committed.
const KEY = "ghp_" + createHash("sha256").update("ops-1151-worker-override").digest("hex").slice(0, 36);

test("a credential shape is refused without the marker", () => {
  assert.equal(scanSecret("token: " + KEY), "GitHub token");
});

test("the marker waives it, logs without the value, and notifies once per scan", () => {
  const sent = [];
  const logs = [];
  const warn = console.warn;
  console.warn = (line) => logs.push(String(line));
  setScanOverrideNotifier((event) => sent.push(event));
  try {
    const text = Array.from({ length: 4 }, (_, i) => KEY.slice(0, -1) + i + "  scan:allow(fixture)").join("\n");
    assert.equal(scanSecret(text), null);
  } finally {
    console.warn = warn;
    setScanOverrideNotifier(null);
  }
  assert.equal(sent.length, 1);
  assert.equal(sent[0].overrides.length, 4);
  assert.ok(logs.some((line) => line.includes("scan override used: GitHub token")));
  assert.ok(!logs.join("\n").includes(KEY.slice(0, 12)));
});

test("a marker two lines away does not waive; a loaded credential can be waived", () => {
  assert.equal(scanSecret("scan:allow(far away)\nother\n" + KEY), "GitHub token");
  const warn = console.warn;
  console.warn = () => {};
  try {
    assert.equal(scanSecret("note abcdefghijkl  scan:allow(example)", ["abcdefghijkl"]), null);
  } finally {
    console.warn = warn;
  }
  assert.equal(scanSecret("note abcdefghijkl", ["abcdefghijkl"]), "a loaded credential");
});

test("a loaded credential that appears twice needs a marker on every copy", () => {
  const loaded = "loaded-" + createHash("sha256").update("ops-1151-loaded").digest("hex").slice(0, 24);
  assert.equal(scanSecret(`a ${loaded} scan:allow(fixture)\n\nb ${loaded}`, [loaded]), "a loaded credential");
  assert.equal(scanSecret(`a ${loaded} scan:allow(fixture)\nb ${loaded} scan:allow(fixture)`, [loaded]), null);
});
