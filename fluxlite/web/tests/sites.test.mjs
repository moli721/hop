import test from "node:test";
import assert from "node:assert/strict";
import { siteOf, splitTarget } from "../src/lib/sites.ts";

test("names well-known hosts by who they belong to", () => {
  assert.equal(siteOf("rr4---sn-i3b7knzl.googlevideo.com").name, "YouTube");
  assert.equal(siteOf("x.com").name, "X");
  assert.equal(siteOf("netflix.com.example.org").name, undefined);
  assert.equal(siteOf("fox.com").name, undefined);
});

test("tells latency tests from visits, and says when it is only likely", () => {
  assert.equal(siteOf("cp.cloudflare.com", "80").probe, "yes");
  assert.equal(siteOf("www.gstatic.com", "80").probe, "yes");
  assert.equal(siteOf("www.gstatic.com", "443").probe, "maybe");
  assert.equal(siteOf("www.google.com", "443").probe, undefined);
});

test("splits host and port, keeping IPv6 brackets", () => {
  assert.deepEqual(splitTarget("example.com:8443"), ["example.com", "8443"]);
  assert.deepEqual(splitTarget("[2001:db8::1]:443"), ["[2001:db8::1]", "443"]);
  assert.deepEqual(splitTarget("[2001:db8::1]"), ["[2001:db8::1]", ""]);
});
