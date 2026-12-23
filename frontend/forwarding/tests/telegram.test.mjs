import test from "node:test";
import assert from "node:assert/strict";
import { api } from "../src/api.ts";
import { setPlace } from "../src/place.ts";
import { telegramTab, singleUseExchange } from "../src/lib/telegram.ts";

test("Mini App only accepts the four operational tabs", () => {
  for (const value of ["dashboard", "routes", "nodes", "singbox"]) assert.equal(telegramTab(value), value);
  for (const value of ["console", "account", "audit", "https://example.com", undefined]) assert.equal(telegramTab(value), "dashboard");
});

test("the Mini App sends its own session and never a cookie", async (t) => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push({ url, init });
    return Response.json({ token: "test-session", expires_at: "2030-01-01T00:00:00Z" });
  });
  setPlace({ telegram: true, api: "/api/telegram", token: "", onUnauthorized() {} });
  await api.telegramAuth("raw-signed-data");
  assert.equal(calls[0].url, "/api/telegram/auth");
  assert.equal(calls[0].init.headers.has("Authorization"), false);
  assert.deepEqual(JSON.parse(calls[0].init.body), { init_data: "raw-signed-data" });
  setPlace({ token: "test-session" });
  await api.listNodes();
  assert.equal(calls[1].url, "/api/telegram/nodes");
  assert.equal(calls[1].init.headers.get("Authorization"), "Bearer test-session");
  for (const { init } of calls) assert.equal(init.credentials, "omit");
});

test("StrictMode shares single-use authentication and does not retry a spent payload", async () => {
  let calls = 0;
  const exchange = singleUseExchange(async (data) => { calls++; return data; });
  const first = exchange("signed-data");
  const replay = exchange("signed-data");
  assert.equal(first, replay);
  assert.equal(await replay, "signed-data");
  assert.equal(calls, 1);
  assert.equal(await exchange("fresh-signed-data"), "fresh-signed-data");
  assert.equal(calls, 2);
  let failures = 0;
  const rejected = singleUseExchange(async () => { failures++; throw new Error("expired"); });
  await assert.rejects(rejected("spent"), /expired/);
  await assert.rejects(rejected("spent"), /expired/);
  assert.equal(failures, 1);
});
