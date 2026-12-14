import { test } from "node:test";
import assert from "node:assert/strict";
// Formatting intentionally does not change stored SI values.
// Importing api also creates a per-tab client, so provide minimal storage.
Object.assign(globalThis, { sessionStorage: { getItem: () => null, setItem: () => {} } });
const { fmt, requestId } = await import("../src/api.ts");
test("SI prefixes preserve sign and scale without fabricated unavailable values", () => {
  assert.equal(fmt(0.0004, "A"), "400 uA");
  assert.equal(fmt(0.003, "W"), "3 mW");
  assert.equal(fmt(-0.000002, "A"), "-2 uA");
  assert.equal(fmt(4, "V"), "4 V");
  assert.equal(fmt(0, "A"), "0 A");
  assert.equal(fmt(null, "A"), "—");
  assert.equal(fmt(Number.NaN, "V"), "—");
});

test("browser IDs are UUIDs without secure-context-only randomUUID", () => {
  const ids = new Set(Array.from({ length: 100 }, requestId));
  assert.equal(ids.size, 100);
  for (const id of ids)
    assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
});
