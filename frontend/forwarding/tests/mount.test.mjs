import test from "node:test";
import assert from "node:assert/strict";
import { api, consoleSocketURL, resolveTargets } from "../src/api.ts";
import { setPlace } from "../src/place.ts";

function admin(t, answer) {
  const calls = [];
  const onUnauthorized = t.mock.fn();
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push({ url, init });
    return answer();
  });
  setPlace({ telegram: false, api: "/api/admin/forwarding", token: "", onUnauthorized });
  return { calls, onUnauthorized };
}

test("in the admin every request goes through Hop with its cookie", async (t) => {
  const { calls } = admin(t, () => Response.json([]));
  await api.listNodes();
  await api.listRoutes();
  assert.deepEqual(calls.map((call) => call.url), ["/api/admin/forwarding/nodes", "/api/admin/forwarding/routes"]);
  assert.equal(calls[0].init.credentials, "same-origin");
  assert.equal(calls[0].init.headers.has("Authorization"), false);
});

test("a terminal opens under the same prefix, encrypted when the page is", (t) => {
  admin(t, () => Response.json({}));
  t.after(() => delete globalThis.window);
  globalThis.window = { location: new URL("https://panel.example:8443/admin") };
  assert.equal(consoleSocketURL(64), "wss://panel.example:8443/api/admin/forwarding/nodes/64/console");
  globalThis.window = { location: new URL("http://localhost:8765/admin") };
  assert.equal(consoleSocketURL(1), "ws://localhost:8765/api/admin/forwarding/nodes/1/console");
});

test("an ended session is reported to the admin, a wrong terminal password is not", async (t) => {
  const { onUnauthorized } = admin(t, () => Response.json({ error: "请先登录" }, { status: 401 }));
  await assert.rejects(api.listRoutes(), { status: 401, message: "请先登录" });
  await assert.rejects(resolveTargets(["192.0.2.1"]), { status: 401 });
  assert.equal(onUnauthorized.mock.callCount(), 2);
  await assert.rejects(api.consoleUnlock("wrong"), { status: 401 });
  assert.equal(onUnauthorized.mock.callCount(), 2);
});
