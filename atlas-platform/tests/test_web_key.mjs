import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import test from "node:test";

const script = readFileSync(
  new URL("../apps/web/app.js", import.meta.url),
  "utf8",
);
const helper = script.slice(
  script.indexOf("async function authorized("),
  script.indexOf("function renderShell("),
);
for (const behavior of ["success", "interrupted", "retry", "throw"]) {
  test("temporary transfer key cleanup on " + behavior, async () => {
    const window = new EventTarget(),
      state = { token: "session-before" };
    const calls = [];
    const api = async (url, options, token) => {
      if (url === "/auth/api-keys") return { id: "test", api_key: "once" };
      calls.push([url, options.method, options.keepalive, token]);
      if (behavior === "retry" && calls.length === 1) throw Error("network");
    };
    const run = runInNewContext(helper + "\nauthorized", {
      api,
      window,
      state,
      json: (x) => x,
      toast: assert.fail,
    });
    const request = run("literature:download", async (key) => {
      assert.equal(key, "once");
      state.token = "new-session";
      if (behavior === "interrupted")
        window.dispatchEvent(new Event("pagehide"));
      if (behavior === "throw") throw Error("aborted");
      return 42;
    });
    if (behavior === "throw") await assert.rejects(request, /aborted/);
    else assert.equal(await request, 42);
    window.dispatchEvent(new Event("pagehide"));
    assert.equal(calls.length, behavior === "retry" ? 2 : 1);
    for (const args of calls)
      assert.deepEqual(args, [
        "/auth/api-keys/test/revoke",
        "POST",
        true,
        "session-before",
      ]);
  });
}
