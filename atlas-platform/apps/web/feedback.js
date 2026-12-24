const fbCategories = [
    "Bug",
    "功能建议",
    "体验优化",
    "数据纠错",
    "账户问题",
    "其他",
  ],
  fbModules = [
    "全站",
    "文献库",
    "数据集",
    "Data Studio",
    "评测集",
    "传输中心",
    "账户",
  ],
  fbStates = [
    "待处理",
    "处理中",
    "待补充",
    "已采纳",
    "已解决",
    "不采纳",
    "已合并",
  ],
  fbPriorities = ["低", "普通", "高", "紧急"];
function feedbackContext() {
  const mod = parts.includes("studio")
    ? "Data Studio"
    : {
        literature: "文献库",
        polymer: "数据集",
        bench: "评测集",
        transfers: "传输中心",
        center: "传输中心",
        account: "账户",
        keys: "账户",
      }[parts[0]] || "全站";
  return new URLSearchParams({
    module: mod,
    page_type:
      mod === "Data Studio"
        ? "编辑"
        : mod === "传输中心"
          ? "管理"
          : parts[2]
            ? mod === "文献库"
              ? "阅读"
              : "详情"
            : mod === "全站"
              ? "总览"
              : "列表",
  }).toString();
}
const fbAdmin = () => state.user.role === "admin";
async function feedbackCount() {
  const node = $("#fbcount");
  if (!node || !state.user) return;
  try {
    let d = await api("/feedback/count");
    node.hidden = !d.unread;
    node.textContent = d.unread;
    node.title = d.unread + " 条反馈未读";
    node.href = fbAdmin() ? "#/feedback/all" : "#/feedback";
    if (node.isConnected && $("#fbpending"))
      $("#fbpending").textContent = "待处理 " + d.pending;
  } catch {}
}
setInterval(() => {
  if (!document.hidden) feedbackCount();
}, 60000);
let fbStop;
function feedbackRead() {
  fbStop?.();
  const root = $("[data-cursor]");
  if (!root) return feedbackCount();
  const session = state.token, page = revision, hash = location.hash;
  const path = "/feedback/" + root.dataset.id;
  const lifetime = new AbortController();
  const { signal } = lifetime;
  let timer, request, observer, attempts = 0;
  const current = () => !signal.aborted && root.isConnected && page === revision &&
    hash === location.hash && session === state.token && !!state.user;
  function pause() {
    clearTimeout(timer);
    request?.abort();
    request = null;
  }
  fbStop = () => {
    pause();
    observer?.disconnect();
    lifetime.abort();
    fbStop = null;
  };
  function schedule(immediate = false) {
    pause();
    if (!current() || document.hidden || !root.dataset.watch) return;
    const delay = root.dataset.watch === "pending"
      ? Math.min(30000, 1000 * 2 ** Math.floor(attempts / 5))
      : 5000;
    timer = setTimeout(refresh, immediate ? 0 : delay);
  }
  async function refresh() {
    if (!current() || document.hidden) return;
    const controller = request = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const f = await api(path, {signal: controller.signal, cache: "no-store"});
      if (controller.signal.aborted || !current() || document.hidden) return;
      if (fbAdmin() !== (f.version != null)) return reset("权限已变化，请重新登录");
      const mode = fbWatch(f, fbAdmin());
      if (mode !== root.dataset.watch) attempts = 0;
      root.dataset.watch = mode;
      fbUpdate(root, f);
    } catch (err) {
      if (!current() || controller !== request) return;
      if ([401, 403, 404].includes(err.status)) {
        fbStop();
        if (err.status === 403) reset("当前账号已无法访问反馈，请重新登录");
        return;
      }
    } finally {
      clearTimeout(timeout);
    }
    if (controller === request && current()) {
      attempts++;
      schedule();
    }
  }
  const resume = () => {
    attempts = 0;
    if (!document.hidden && observer) {
      observer.disconnect();
      observer.observe(last);
    }
    schedule(true);
  };
  window.addEventListener("hashchange", fbStop, { signal });
  window.addEventListener("pagehide", pause, { signal });
  window.addEventListener("pageshow", resume, { signal });
  document.addEventListener("visibilitychange", resume, { signal });
  root.addEventListener("feedback-approved", resume, { signal });
  // Only acknowledge the event present at initial render, once it enters view.
  // Later events stay unread until the reader explicitly revisits the detail.
  const last = root.querySelector("[data-fb-events] article:last-child");
  if (last) {
    observer = new IntersectionObserver(async ([entry]) => {
      if (!observer || !entry.isIntersecting || !current() || document.hidden) return;
      observer.disconnect();
      observer = null;
      try {
        await api(path + "/read", { ...json({cursor: +root.dataset.cursor}), signal });
        if (current()) feedbackCount();
      } catch {
        if (current()) toast("已读状态未保存，请刷新");
      }
    });
    observer.observe(last);
  }
  schedule();
}
function fbWatch(f, admin) {
  if (f.watch) return "pending";
  // A submitter may have opened the detail before the administrator approved it.
  return !admin && f.sync === "未提交" && ["待处理", "处理中", "已合并"].includes(f.status)
    ? "waiting" : "";
}
function fbSync(f) {
  const number = /^https:\/\/github\.com\/zleung9\/DataLoom\/issues\/([1-9]\d*)$/.exec(f.url)?.[1];
  const approved = f.events.findLast((x) => ["批准", "关联", "撤销"].includes(x.kind))?.kind === "批准";
  const sync = f.sync === "待同步" && approved ? "已批准，正在创建 Issue" : f.sync;
  return `<b>${esc(f.status)}</b>　${esc(sync)} ${number ? `<a target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" href="${esc(f.url)}">Issue #${number} ↗</a> · ${esc(f.remote)} ${esc(f.reason)}<small>上次同步 ${date(f.synced_at)}</small>` : ""}
    ${f.review ? `<p class="fbtip">${f.remote === "closed" ? "GitHub 已关闭，待管理员确认" : "待管理员复核"}</p>` : ""}`;
}
function fbEvent(x) {
  return `<article data-event="${x.id}" class="${x.internal ? "fbnote" : ""}"><small>${date(x.created_at)} ${x.internal ? " · 仅管理员可见" : ""}</small><strong>${esc(x.kind)} ${x.before_status !== x.after_status ? " · " + esc(x.after_status) : ""}</strong><div class="fbtext">${esc(x.message)}</div></article>`;
}
function fbTarget(k, label, disabled = false) {
  return `<form data-fb="action" class="fbline"><input required type="number" name="target" min="1" placeholder="${label}">${fbButton(k, k === "关联" ? "关联已有 Issue" : "合并至主反馈", false, disabled)}</form>`;
}
function fbJob(f) {
  if (f.phase)
    return `<p>${esc(f.sync)} ${f.number ? "#" + f.number : ""} ${esc(f.error)}</p><small>${esc(f.code)}</small>${f.merged_into ? "" : `<form data-fb="action">${fbButton("核对", "重新核对 / 安全重试", false, !f.enabled)} ${!f.url && ["create", "poll"].includes(f.phase) ? fbButton("撤销", "撤销未完成任务") : ""}</form>`}`;
  if (f.restricted || !["待处理", "处理中", "已采纳"].includes(f.status))
    return "<p>当前仅限站内处理</p>";
  return `${fbTarget("关联", "已有 Issue 编号", !f.enabled)}<p class="fbtip">${f.preview_invalid ? "旧预览已失效，请重新脱敏。" : ""}独立撰写脱敏稿。请剔除身份、路径、日志、研究数据和私下讨论。保存不会发布。</p>
  <form data-fb="draft">${[
    ["title", "公开标题", 120, true],
    ["summary", "问题摘要", 2000, true],
    ["steps", "复现步骤", 1500, false],
    ["expected", "期望行为", 1500, false],
    ["criteria", "验收标准", 1500, true],
  ]
    .map(([k, l, n, r]) => fbInput(k, l, n, r, f.draft?.[k]))
    .join("")}${fbButton("保存", "保存并预览")}
  ${f.preview ? `<div id="fbpreview"><h3>公开预览 · 版本 ${f.version}</h3><strong>${esc(f.preview.title)}</strong><pre>${esc(f.preview.body)}</pre>${fbButton("批准", "批准并创建 GitHub Issue", true, !f.enabled)}</div>` : ""}</form>`;
}
function fbUpdate(root, f) {
  const events = root.querySelector("[data-fb-events]");
  const cursor = Number(events.lastElementChild?.dataset.event || 0);
  const additions = f.events.filter(x => x.id > cursor);
  const sync = root.querySelector("[data-feedback-sync]");
  // Polls only refresh the Issue panel and the timeline. Never advance the
  // optimistic lock of untouched forms across other administrators' edits.
  if (f.version && f.version !== Number(root.dataset.version)) {
    const jobOnly = additions.every(x => ["批准", "关联", "关联编号", "撤销", "核对", "GitHub"].includes(x.kind));
    if (!root.dataset.stale && jobOnly && f.version === Number(root.dataset.version) + additions.length)
      root.dataset.version = f.version;
    else
      root.dataset.stale = "1";
  }
  const html = fbSync(f) + (root.dataset.stale
    ? '<p class="fbtip">反馈已有其他修改。请保留未提交的内容，刷新并复核后再操作。</p>' : "");
  if (sync.innerHTML !== html) sync.innerHTML = html;
  if (additions.length) {
    events.insertAdjacentHTML("beforeend", additions.map(fbEvent).join(""));
    feedbackCount();
  }
  if (f.version) {
    const job = root.querySelector("[data-fb-job]");
    const content = fbJob(f);
    if (job.dataset.rendered !== content) {
      const focused = job.contains(document.activeElement) && document.activeElement.value;
      job.innerHTML = content;
      if (f.phase) job.dataset.rendered = content;
      else delete job.dataset.rendered;
      if (focused) {
        const buttons = [...job.querySelectorAll("button")];
        (buttons.find(button => button.value === focused) || buttons[0])?.focus({preventScroll: true});
      }
    }
  }
}
function fbSelect(name, values, selected, label = "") {
  return `<select aria-label="${label || name}" name="${name}">${label ? `<option value="">${label}</option>` : ""}${values.map((x) => `<option ${x === selected ? "selected" : ""}>${x}</option>`).join("")}</select>`;
}
function fbInput(name, label, max, required = false, value = "") {
  return `<label>${label}${required ? " *" : ""}${max <= 150 ? `<input maxlength="${max}" name="${name}" value="${esc(value)}" ${required ? "required" : ""}>` : `<textarea rows="${max > 3000 ? 4 : 2}" maxlength="${max}" name="${name}" ${required ? "required" : ""}>${esc(value)}</textarea>`}</label>`;
}
const fbButton = (kind, label = kind, primary = false, disabled = false) =>
  `<button class="${primary ? "primary" : "secondary"}" value="${kind}" ${disabled ? "disabled" : ""}>${label}</button>`;
async function feedbackPage() {
  let id = parts[1],
    admin = fbAdmin(),
    all = admin && ["all", "pending"].includes(id),
    q = new URLSearchParams(query),
    offset = +q.get("offset") || 0;
  let nav = `<nav>${link("feedback", "我的反馈", !id ? "on" : "")}${admin ? `${link("feedback/all", "全部反馈", id === "all" ? "on" : "")}<a id="fbpending" href="#/feedback/pending" class="${id === "pending" ? "on" : ""}">待处理</a>` : ""}</nav>`;
  let html = "";
  if (id === "new") {

    html = `<form class="fbcard single" data-fb="new"><h2>提交反馈</h2><p class="fbtip">原文仅本人和平台管理员可见。获批的脱敏摘要可能公开到 GitHub。请勿粘贴密钥、个人信息或非公开研究数据。</p>
 ${fbInput("title", "标题", 150, true)}<div class="fbline"><label>分类${fbSelect("category", fbCategories)}</label><label>模块${fbSelect("module", fbModules, q.get("module"))}</label><label>页面类型${fbSelect("page_type", ["总览", "列表", "详情", "阅读", "编辑", "管理"], q.get("page_type"))}</label></div>${fbInput("description", "描述", 8000, true)}${fbInput("steps", "复现步骤", 3000)}${fbInput("expected", "期望结果", 3000)}${fbButton("提交", "提交反馈", true)}</form>`;
  } else if (/^\d+$/.test(id)) {
    let f = await api("/feedback/" + id);
    html = fbDetail(f, admin);
  } else {
    let kw = q.get("q") || "";
    q.delete("q");
    q.set("all", all);
    q.set("pending", id === "pending");
    q.set("limit", 15);
    let d = await api("/feedback?" + q, {
      headers: { "X-Feedback-Search": e(kw) },
    });
    const filter = (n, a, l) => fbSelect(n, a, q.get(n), l),
      page = (n) =>
        path +
        "?" +
        new URLSearchParams({ ...Object.fromEntries(query), offset: n });
    html = `<section class="fbcard"><form data-fb="search" class="fbline"><input type="search" name="q" placeholder="搜索编号、标题或描述" maxlength="120" value="${esc(kw)}">${filter("status", fbStates, "所有状态")}${filter("module", fbModules, "所有模块")}${filter("category", fbCategories, "所有分类")}${all ? `${filter("priority", fbPriorities, "优先级")}<input type="number" name="hours" min="0" max="87600" placeholder="等待小时 ≥" value="${esc(q.get("hours"))}"><label><input type="checkbox" name="failed" value="true" ${q.get("failed") ? "checked" : ""}>同步异常</label>` : ""}<label><input type="checkbox" name="oldest" value="true" ${q.get("oldest") ? "checked" : ""}>最早更新优先</label>${fbButton("筛选", "筛选", true)}${link(path, "重置")}</form>
 ${d.items.map((f) => `<a class="fbrow" href="#/feedback/${f.id}"><div><small>F-${f.id}　${f.module} · ${f.category}　${f.priority || ""}</small><strong>${f.unread ? "<b>未读</b> " : ""}${esc(f.title)}</strong></div><div><b>${f.status}</b> ${f.review ? "待复核" : ""} ${f.sync === "未提交" ? "" : f.sync}<small>${date(f.updated_at)}</small></div></a>`).join("") || `<div class="fbempty">暂无匹配的反馈　${link("feedback/new", "提交反馈 →")}</div>`}
 <footer>共 ${d.total} 条　${offset ? link(page(Math.max(0, offset - 15)), "上一页") : ""}　${offset + 15 < d.total ? link(page(offset + 15), "下一页") : ""}</footer></section>`;
  }
  return `<div class="fb"><div class="fbhead"><h1>反馈中心</h1>${id === "new" ? "" : link("feedback/new", "＋ 提交反馈", "primary")}</div>${nav}${html}</div>`;
}
function fbDetail(f, admin) {
  let active = fbStates.slice(0, 4).includes(f.status),
    content = (k, l) =>
      f[k] ? `<h4>${l}</h4><div class="fbtext">${esc(f[k])}</div>` : "";
  return `<div class="${admin ? "fbgrid" : "single"}" data-id="${f.id}" data-version="${f.version}" data-watch="${fbWatch(f, admin)}" data-cursor="${f.events.at(-1).id}"><div><section class="fbcard"><small>F-${f.id}　${f.module} / ${f.page_type} · ${f.category}</small><h2>${esc(f.title)}</h2><div data-feedback-sync role="status">${fbSync(f)}</div>
 ${content("description", "描述")}${content("steps", "复现步骤")}${content("expected", "期望结果")}</section>
 <section class="fbcard"><h3>处理记录</h3><div data-fb-events>${f.events.map(fbEvent).join("")}</div>
 ${admin ? `<form data-fb="action">${fbInput("message", "对用户可见的回复或处理说明", 5000, true)}<div class="fbline">${fbButton("回复", "发送回复", true)}${active || f.review ? ["要求补充", "解决", "不采纳"].map((k) => fbButton(k, k === "解决" ? "确认解决" : k)).join("") : ""}</div></form><form class="fbnote" data-fb="action">${fbInput("message", "内部备注 · 仅管理员可见", 5000, true)}${fbButton("备注", "添加内部备注")}</form>` : `<form data-fb="reply">${fbInput("message", "我的补充 · 请勿填写敏感信息", 5000, true)}${fbButton("回复", "提交补充", true)}</form>`}</section></div>
 ${
   admin
      ? `<div><section class="fbcard"><h3>站内处理</h3><form class="fbline" data-fb="action">${active || f.review ? fbButton("受理") : ""}${fbSelect("message", fbPriorities, f.priority)}${fbButton("优先级", "调整优先级")}</form>${f.merged_into ? link("feedback/" + f.merged_into, "主反馈 F-" + f.merged_into) : active || f.review ? fbTarget("合并", "主反馈编号") : ""}</section>
 <section class="fbcard"><h3>将公开到 GitHub 的内容</h3><p>${f.repo} · 任何人可见</p>${f.enabled ? "" : '<p class="fbtip">GitHub 同步已暂停，无法审批或外发。</p>'}
  <div data-fb-job>${fbJob(f)}</div></section></div>`
     : ""
 }</div>`;
}
// randomUUID requires HTTPS. getRandomValues also works on the intranet HTTP origin.
function fbNonce() {
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    let n = crypto.getRandomValues(new Uint8Array(1))[0];
    return (c === "x" ? n & 15 : (n & 3) | 8).toString(16);
  });
}
document.addEventListener("input", (ev) => {
  if (ev.target.closest('[data-fb="draft"]')) $("#fbpreview")?.remove();
});
document.addEventListener("submit", async (ev) => {
  let form = ev.target,
    mode = form.dataset.fb;
  if (!mode) return;
  ev.preventDefault();
  if (form.dataset.busy) return;
  const page = revision, session = state.token, hash = location.hash;
  const current = () => form.isConnected && page === revision && session === state.token && hash === location.hash;
  let d = Object.fromEntries(new FormData(form)),
    root = form.closest("[data-cursor]"),
    id = root?.dataset.id,
    kind = ev.submitter?.value;
  if (root?.dataset.stale) return toast("反馈已变化，请保留未提交的内容，刷新并复核后再操作");
  if (mode === "search")
    return navigate(
      path + "?" + new URLSearchParams(Object.entries(d).filter(([k, v]) => v)),
    );
  if (
    kind === "批准" &&
    !confirm("确认以当前预览内容公开发布至 zleung9/DataLoom？")
  )
    return;
  form.dataset.busy = "1";
  try {
    form.dataset.nonce ||= fbNonce();
    if (mode === "new") {
      let f = await api("/feedback", json({ ...d, nonce: form.dataset.nonce }));
      if (current()) navigate("feedback/" + f.id);
      return;
    }
    if (mode === "reply")
      await api(
        "/feedback/" + id + "/replies",
        json({ ...d, nonce: form.dataset.nonce }),
      );
    else
      await api(
        "/admin/feedback/" + id + "/actions",
        json({
          kind,
          version: +root.dataset.version,
          ...(mode === "draft"
            ? { draft: d }
            : { ...d, target: +d.target || 0 }),
        }),
      );
    if (current()) {
      if (kind === "批准") {
        root.dataset.watch = "pending";
        root.querySelector("[data-feedback-sync]").textContent = "已采纳　已批准，正在创建 Issue";
        root.querySelector("[data-fb-job]").textContent = "已批准，正在创建 Issue";
        root.dispatchEvent(new Event("feedback-approved"));
        return;
      }
      await renderPage();
      if (session !== state.token || hash !== location.hash) return;
      if (kind === "保存") $("#fbpreview")?.scrollIntoView({ block: "center" });
      toast("已保存");
    }
  } catch (err) {
    if (current()) toast(err.message);
  } finally {
    delete form.dataset.busy;
  }
});
