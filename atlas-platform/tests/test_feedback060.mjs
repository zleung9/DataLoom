import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../apps/web/feedback.js", import.meta.url), "utf8");
const detail = {
  id: 7, status: "已采纳", sync: "已关联", remote: "open",
  url: "https://github.com/zleung9/DataLoom/issues/88",
  events: [{id: 1, kind: "批准"}, {id: 2, kind: "已关联"}],
};

function fixture() {
  let seq = 0, observe;
  const calls = [], timers = new Map(), sync = {}, timeline = [];
  const root = Object.assign(new EventTarget(), {
    isConnected: true, dataset: {id: 7, watch: "pending", cursor: 1},
    querySelector(selector) {
      if (selector === "[data-feedback-sync]") return sync;
      if (selector === "[data-fb-events]") return {
        lastElementChild: {dataset: { event: 1 }},
        insertAdjacentHTML: (_, html) => timeline.push(html),
      };
      if (selector.endsWith("article:last-child")) return {};
    },
  });
  const env = vm.createContext({
    state: { user: {role: "member"}, token: "session" }, revision: 1,
    location: { hash: "#/feedback/7" }, window: new EventTarget(),
    document: Object.assign(new EventTarget(), { hidden: false }),
    AbortController, Event, setInterval() {},
    setTimeout(fn, ms) { timers.set(++seq, {fn, ms}); return seq; },
    clearTimeout(id) { timers.delete(id); },
    IntersectionObserver: class {
      constructor(cb) { observe = cb; }
      observe() {}
      disconnect() {}
    },
    $: selector => selector === "[data-cursor]" ? root : null,
    date: () => "", esc: value => value || "", json: body => ({body}),
    api: async (url, options) => { calls.push([url, options]); return detail; },
  });
  vm.runInContext(script, env);
  env.feedbackRead();
  const run = (ms) => {
    const [id, timer] = [...timers][0];
    timers.delete(id);
    assert.equal(timer.ms, ms);
    return timer.fn();
  };
  return { env, timers, run, calls, root, sync, timeline, observe };
}

test("patch only the visible job, preserve unread cursor and stop on success", async () => {
  const { run, calls, sync, timeline, observe, timers } = fixture();
  await run(1000);
  assert.match(sync.innerHTML, /Issue #88/);
  assert.equal(timeline.length, 1);
  assert.match(timeline[0], /data-event="2"/);
  assert.equal(timers.size, 0);
  assert.equal(calls.length, 1);
  await observe([{isIntersecting: true}]);
  assert.equal(calls[1][0], "/feedback/7/read");
  assert.equal(calls[1][1].body.cursor, 1);
});

test("do not follow arbitrary links", () => {
  const {env} = fixture();
  assert.doesNotMatch(env.fbSync({...detail, url: "https://example.invalid/issues/88"}), /href/);
});

test("feedback detail stays lightweight and points to GitHub", () => {
  const {env} = fixture();
  const html = env.fbDetail({
    ...detail,
    description: "合成反馈摘要",
    stage: "testing",
    resolution: "unknown",
    resolution_summary: "",
    github_issue_url: detail.url,
    github_issue_number: 88,
    github_state: "open",
  }, false);
  assert.match(html, /打开 GitHub 讨论/);
  assert.match(html, /合成反馈摘要/);
  assert.doesNotMatch(html, /处理记录|data-fb-events|发送回复/);
});

test("another administrator revoked the job: restore preview without touching the reply", async () => {
  const { env, root, run, timers } = fixture();
  env.state.user.role = "admin";
  root.dataset.version = 8;
  const reply = { value: "尚未提交的回复" };
  env.document.activeElement = reply;
  const job = { dataset: {}, contains: () => false, innerHTML: "重新核对 / 安全重试 撤销未完成任务" };
  const select = root.querySelector;
  root.querySelector = selector => selector === "[data-fb-job]" ? job : select(selector);
  env.api = async () => ({
    ...detail, version: 9, sync: "未提交", phase: null, watch: false, url: null, remote: null,
    draft: {title: "原有公开标题"}, preview: {title: "原有公开标题", body: "原有公开稿"}, enabled: true,
    events: [detail.events[0], {id: 2, kind: "撤销"}],
  });
  await run(1000);
  assert.match(job.innerHTML, /保存并预览/);
  assert.match(job.innerHTML, /公开预览 · 版本 9/);
  assert.match(job.innerHTML, /原有公开稿/);
  assert.doesNotMatch(job.innerHTML, /重新核对|撤销未完成任务/);
  assert.equal(Number(root.dataset.version), 9);
  assert.equal(root.dataset.watch, "");
  assert.equal(timers.size, 0);
  assert.equal(env.document.activeElement, reply);
  assert.equal(reply.value, "尚未提交的回复");
});

test("admin edits keep stale form versions, even after another job event", () => {
  const { env, root, sync } = fixture();
  env.state.user.role = "admin";
  root.dataset.version = 8;
  const job = { dataset: {}, contains: () => false };
  const select = root.querySelector;
  root.querySelector = selector => selector === "[data-fb-job]" ? job : select(selector);
  const update = {...detail, version: 9, phase: "create", watch: true, url: null,
    priority: "紧急", events: [detail.events[0], {id: 2, kind: "优先级", internal: true}]};
  env.fbUpdate(root, update);
  assert.equal(Number(root.dataset.version), 8);
  assert.match(sync.innerHTML, /刷新/);
  env.fbUpdate(root, {...detail, phase: "poll", version: 10, events: [...update.events, {id: 3, kind: "GitHub"}]});
  assert.equal(Number(root.dataset.version), 8);
  assert.match(sync.innerHTML, /刷新/);
  assert.match(sync.innerHTML, /Issue #88/);
});

test("hide cancels the request, resuming checks immediately", async () => {
  const { env, timers, run, sync } = fixture();
  let done, signal;
  const api = env.api;
  env.api = (_, opts) => new Promise(resolve => { done = resolve; signal = opts.signal; });
  const active = run(1000);
  env.document.hidden = true;
  env.document.dispatchEvent(new Event("visibilitychange"));
  assert.ok(signal.aborted);
  done(detail);
  await active;
  assert.equal(sync.innerHTML, undefined);
  assert.equal(timers.size, 0);
  env.api = api;
  env.document.hidden = false;
  env.document.dispatchEvent(new Event("visibilitychange"));
  await run(0);
  assert.match(sync.innerHTML, /Issue #88/);
});

for (const change of ["route", "session", "logout", "revision"]) {
  test(`ignore late updates on ${change}`, async () => {
    const { env, run, timers, sync } = fixture();
    let done;
    env.api = () => new Promise(resolve => { done = resolve; });
    const active = run(1000);
    if (change === "route") env.window.dispatchEvent(new Event("hashchange"));
    if (change === "session") env.state.token = "another";
    if (change === "logout") env.state.user = null;
    if (change === "revision") env.revision++;
    done(detail);
    await active;
    assert.equal(sync.innerHTML, undefined);
    assert.equal(timers.size, 0);
  });
}

test("back off during outages and stop after an expired session", async () => {
  const { env, run, timers } = fixture();
  env.api = async () => { throw new Error("network"); };
  for (let i = 0; i < 5; i++) await run(1000);
  env.api = async () => { throw Object.assign(new Error("expired"), {status: 401}); };
  await run(2000);
  assert.equal(timers.size, 0);
});
