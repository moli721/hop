import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { api, apiPrefix, consoleSocketURL, getPublicOrigin, isSubpathMount, isTelegramMode, openMachines } from "../src/api.ts";
import { subscriptionURL } from "../src/lib/subscriptions.ts";

function browser(t, href) {
  const originalWindow = globalThis.window;
  globalThis.window = { location: new URL(href) };
  t.after(() => {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  });
}

test("only /fl and its descendants use the mounted API and console", (t) => {
  assert.equal(apiPrefix(), "/api");
  browser(t, "https://panel.example:8443/");
  for (const path of ["/", "/hop-forwarder", "/fluent/", "/telegram/"]) {
    window.location.pathname = path;
    assert.equal(isSubpathMount(), false);
    assert.equal(apiPrefix(), "/api");
    assert.equal(consoleSocketURL(64), "wss://panel.example:8443/api/nodes/64/console");
  }
  for (const path of ["/fl", "/fl/", "/fl/nodes"]) {
    window.location.pathname = path;
    assert.equal(isSubpathMount(), true);
    assert.equal(apiPrefix(), "/fl/api");
    assert.equal(consoleSocketURL(64), "wss://panel.example:8443/fl/api/nodes/64/console");
  }
  window.location.protocol = "http:";
  assert.equal(consoleSocketURL(1), "ws://panel.example:8443/fl/api/nodes/1/console");
});

test("a successful /me publishes the public origin only for external links", async (t) => {
  browser(t, "https://panel.example/fl/?embed=1");
  let response = {};
  const calls = t.mock.method(globalThis, "fetch", async () => Response.json(response));
  assert.equal(getPublicOrigin(), "https://panel.example");
  await api.me();
  assert.equal(getPublicOrigin(), "https://panel.example");
  response = { public_url: "https://public.example/" };
  await api.me();
  assert.equal(getPublicOrigin(), "https://public.example");
  assert.equal(subscriptionURL(getPublicOrigin(), "token", "clash"), "https://public.example/sub/token?format=clash");
  assert.equal(consoleSocketURL(2), "wss://panel.example/fl/api/nodes/2/console");
  response = { public_url: " " };
  await api.me();
  calls.mock.mockImplementationOnce(async () => Response.json({ public_url: "https://other.example" }, { status: 401 }));
  await assert.rejects(api.me(), { status: 401 });
  assert.equal(getPublicOrigin(), "https://public.example");
  for (const { arguments: [path, options] } of calls.mock.calls) {
    assert.equal(path, "/fl/api/me");
    assert.equal(options.credentials, "same-origin");
  }
});

test("only the Mini App address leaves the admin's frame", async (t) => {
  browser(t, "https://panel.example/fl/?embed=1&tab=console&node=64");
  assert.equal(isTelegramMode(), false);
  assert.equal((await import("../src/api.ts?embedded")).embedBrand(), "CONTROL PANEL");
  browser(t, "https://panel.example/fl/?embed=1&brand=Custom%20Console");
  assert.equal((await import("../src/api.ts?custom-brand")).embedBrand(), "Custom Console");
  browser(t, "https://panel.example/telegram/?embed=1");
  assert.equal(isTelegramMode(), true);
});

test("Hop owns machine management in embedded navigation and empty states", (t) => {
  browser(t, "https://panel.example:8443/fl/?embed=1&tab=nodes");
  window.parent = { postMessage: t.mock.fn() };
  openMachines();
  assert.deepEqual(window.parent.postMessage.mock.calls[0].arguments, [
    { type: "hop:open-nodes" }, "https://panel.example:8443",
  ]);

  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  assert.match(app, /return isTab\(wanted\) \? wanted : "routes"/);
  assert.match(app, /if \(!isTab\(data\.tab\)\) return/);
  assert.deepEqual(JSON.parse(app.match(/const TABS = (\[.*\]) as const/)[1]), ["routes", "singbox", "subscriptions", "traffic-audit", "console"]);
  for (const page of ["Routes", "SingBox"]) {
    const source = readFileSync(new URL(`../src/pages/${page}.tsx`, import.meta.url), "utf8");
    assert.match(source, /!isTelegramMode\(\) && nodes\.length === 0/);
    assert.match(source, /<MachinesButton \/>/);
  }
});

test("the first theme paint applies the Hop palette only on embedded pages", () => {
  const theme = readFileSync(new URL("../src/theme.ts", import.meta.url), "utf8");
  const css = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
  assert.match(theme, /if \(!isTelegramMode\(\)\) root\.dataset\.hopEmbed = "1"/);
  assert.match(css, /html\[data-hop-embed="1"\] \{[^}]*--background: #f6f7f6;/);
  assert.match(css, /html\[data-hop-embed="1"\]\.dark \{[^}]*--background: #0c100f;/);
});
