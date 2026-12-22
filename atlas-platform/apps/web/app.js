function toast(message) {
  const node = document.createElement("div");
  node.className = "toast";
  node.textContent = message;
  document.body.appendChild(node);
  setTimeout(() => node.remove(), 2800);
}

function renderLogin(message = "") {
  app.innerHTML = `<div class="auth-shell"><div class="auth-card">
    <div class="brand"><div class="brand-mark">A</div><span>Atlas Platform</span></div>
    <p class="auth-subtitle">统一科研数据平台</p>
    <div class="auth-tabs"><button class="auth-tab active" data-auth-tab="login">登录</button><button class="auth-tab" data-auth-tab="register">创建账户</button></div>
    <form id="auth-form"><div class="field"><label>用户名</label><input name="username" autocomplete="username" required></div>
    <div class="field"><label>Passphrase</label><input name="passphrase" type="password" autocomplete="current-password" required></div>
    <div id="email-field" class="field hidden"><label>邮箱</label><input name="email" type="email" autocomplete="email"></div>
    <button class="primary" type="submit">登录</button><div id="auth-notice" class="notice ${message ? "" : "hidden"}">${esc(message)}</div></form>
    <p class="hint">网页传输会申请临时 API Key。脚本使用的密钥可在登录后创建。</p>
  </div></div>`;

  let mode = "login";
  document.querySelectorAll("[data-auth-tab]").forEach((tab) =>
    tab.addEventListener("click", () => {
      mode = tab.dataset.authTab;
      const registering = mode === "register";
      const input = $("[name=passphrase]");
      input.minLength = registering ? 12 : 1;
      input.autocomplete = registering ? "new-password" : "current-password";
      input.placeholder = registering ? "至少 12 个字符" : "";
      $("[name=email]").required = registering;
      $("#auth-notice").classList.add("hidden");
      document
        .querySelectorAll("[data-auth-tab]")
        .forEach((x) => x.classList.toggle("active", x === tab));
      $("#email-field").classList.toggle("hidden", mode !== "register");
      $("#auth-form button[type=submit]").textContent =
        mode === "login" ? "登录" : "创建账户";
    }),
  );
  $("#auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const body = Object.fromEntries(form.entries());
    try {
      if (mode === "register") {
        const created = await api("/auth/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        toast(
          created.approved
            ? "账户已创建，请登录"
            : "注册成功，可登录查看审批状态",
        );
        mode = "login";
        document.querySelector("[data-auth-tab=login]").click();
        return;
      }
      const result = await api("/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: body.username,
          passphrase: body.passphrase,
        }),
      });
      state.token = result.access_token;
      sessionStorage.setItem("atlas_token", state.token);
      await loadApp();
    } catch (error) {
      const notice = $("#auth-notice");
      notice.textContent = error.message;
      notice.classList.remove("hidden");
    }
  });
}

const $ = (s) => document.querySelector(s),
  app = $("#app"),
  state = { token: sessionStorage.getItem("atlas_token") || "", user: null };
const labels = {
  overview: "总览",
  bench: "评测集",
  polymer: "数据集",
  literature: "文献集",
  center: "传输中心",
  keys: "API Keys",
  transfers: "传输记录",
  account: "账户设置",
};
const modules = ["bench", "polymer", "literature"],
  icons = ["⌂", "◇", "⬡", "▤", "⇄", "⌁", "⇅", "◎"];
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (x) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        x
      ],
  );
const e = encodeURIComponent,
  fmt = (v) => (v == null || v === "" ? "—" : esc(v)),
  date = (v) => (v ? new Date(v).toLocaleString("zh-CN") : "—"),
  num = (n) => Number(n).toLocaleString();
const size = (n) =>
  n == null
    ? "—"
    : n < 1024
      ? n + " B"
      : n < 1048576
        ? (n / 1024).toFixed(1) + " KiB"
        : n < 1073741824
          ? (n / 1048576).toFixed(1) + " MiB"
          : (n / 1073741824).toFixed(2) + " GiB";
const json = (body, method = "POST") => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
let path,
  parts,
  query,
  view,
  revision = 0;
function reset(msg = "") {
  clearSensitive();
  state.user = null;
  state.token = "";
  revision++;
  sessionStorage.removeItem("atlas_token");
  renderLogin(msg);
}
async function api(endpoint, options = {}, key = "", raw = false) {
  const auth = key || state.token;
  const res = await fetch("/api/v1" + endpoint, {
    ...options,
    headers: {
      ...options.headers,
      ...(auth ? { Authorization: "Bearer " + auth } : {}),
    },
  });
  if (res.status === 204) return;
  if (!res.ok) {
    const d = await res.json().catch(() => ({}));
    if (res.status === 401 && !key && auth && auth === state.token)
      reset("登录会话已失效，请重新登录");
    throw Error(
      (d.detail || "请求失败") +
        (d.request_id ? " · " + d.request_id.slice(0, 8) : ""),
    );
  }
  return raw ? res : res.json();
}
const empty = (s = "没有匹配记录，请调整搜索条件") =>
  `<div class="empty">${esc(s)}</div>`;
const title = (name, sub = "", actions = "") =>
  `<div class="page-title"><div><h1>${esc(name)}</h1><p>${esc(sub)}</p></div>${actions}</div>`;
const panel = (heading, content) =>
  `<section class="panel"><div class="panel-head"><h2>${esc(heading)}</h2></div><div class="inside">${content}</div></section>`;
const link = (to, label, cls = "") =>
  `<a class="${cls}" href="#/${esc(to)}">${esc(label)}</a>`;
const params = (data = {}, base = query) => {
  let q = new URLSearchParams(base);
  for (const [k, v] of Object.entries(data))
    if (v == null || v === "") q.delete(k);
    else q.set(k, v);
  return q.toString();
};
const here = (data = {}, base = path) => base + "?" + params(data);
const table = (headers, rows, cls = "") =>
  rows.length
    ? `<div class="table-wrap"><table class="table ${cls}"><thead><tr>${headers.map((h) => "<th>" + h + "</th>").join("")}</tr></thead><tbody>${rows.map((row) => "<tr>" + row.map((c) => "<td>" + c + "</td>").join("") + "</tr>").join("")}</tbody></table></div>`
    : empty();
const get = (k) => query.get(k) || "";
const opts = (values, current) =>
  values
    .map((x) => {
      let [v, label] = Array.isArray(x) ? x : [x, x];
      return `<option value="${esc(v)}" ${String(v) === current ? "selected" : ""}>${esc(label)}</option>`;
    })
    .join("");
const select = (key, name, values, current = get(key)) =>
  `<select name="${key}" aria-label="${esc(name)}"><option value="">${esc(name)}</option>${opts(values, current)}</select>`;
const input = (key, label) =>
  `<input name="${key}" aria-label="${label}" placeholder="${label}" value="${esc(get(key))}">`;
const filters = (placeholder, extra = "") =>
  `<form class="filters" data-search>${placeholder ? input("q", placeholder) : ""}${extra}<button class="primary">搜索</button>${link(path, "清除")}</form>`;
const offset = () => Math.max(0, parseInt(get("offset")) || 0);
const pager = (d) =>
  `<footer>共 ${num(d.total)} 条 · 第 ${Math.floor(d.offset / d.limit) + 1} / ${Math.max(1, Math.ceil(d.total / d.limit))} 页 ${d.offset ? link(here({ offset: Math.max(0, d.offset - d.limit) }), "上一页", "secondary") : ""} ${d.offset + d.limit < d.total ? link(here({ offset: d.offset + d.limit }), "下一页", "secondary") : ""}</footer>`;
const tabs = (entries) =>
  `<nav class="tabs">${entries.map(([to, label]) => link(to, label, to.split("?")[0] === path ? "on" : "")).join("")}</nav>`;
const rich = (v) => window.BenchRich.render(v ?? "—").outerHTML;
const visibleModule = (m) =>
  state.user.modules[m] && state.user.modules[m] !== "none";
const roleNames = {
  none: "无权限",
  viewer: "只读",
  contributor: "贡献者",
  admin: "管理员",
};
const canUpload = (m) =>
  state.user.allow_upload &&
  ["admin", "contributor"].includes(state.user.modules[m]);
const note = `<p class="meta">点击预览、上传或下载即授权本次传输使用单一作用域的临时 API Key。操作后自动撤销，最长有效期 10 分钟。${link("transfers", "查看记录")}</p>`;
const action = (name, endpoint, filename = "", kind = "save") =>
  `<button class="secondary" data-endpoint="${esc(endpoint)}" data-file="${esc(filename)}" data-kind="${kind}">${esc(name)}</button>`;
async function authorized(scope, job) {
  const session = state.token;
  const key = await api(
    "/auth/api-keys",
    json({ scopes: [scope], temporary: true }),
  );
  // The page can disappear while PDF.js is drawing, after the bytes arrived.
  // Use the issuing session and share cleanup between pagehide and finally.
  let cleanup;
  const revoke = () => {
    cleanup ??= (async () => {
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          await api(
            "/auth/api-keys/" + key.id,
            { method: "DELETE", keepalive: true },
            session,
          );
          return;
        } catch {
          if (attempt) toast("自动撤销失败，临时密钥将在 10 分钟内到期");
        }
      }
    })();
    return cleanup;
  };
  window.addEventListener("pagehide", revoke, { once: true });
  try {
    return await job(key.api_key);
  } finally {
    window.removeEventListener("pagehide", revoke);
    await revoke();
  }
}
function renderShell() {
  const user = esc(state.user.username),
    mod = parts[0];
  app.innerHTML = `<div class="shell"><aside class="sidebar"><div class="side-brand"><div class="brand-mark">A</div><span>Atlas Platform</span></div>${Object.entries(
    labels,
  )
    .map(([m, l], i) =>
      modules.includes(m) && !visibleModule(m)
        ? ""
        : (i === 0 || i === 4
            ? '<div class="side-section">' +
              (i ? "平台管理" : "科研工作台") +
              "</div>"
            : "") +
          `<a href="#/${m}" aria-label="${l}" class="nav-item ${m === mod ? "active" : ""}"><b class="nav-icon">${icons[i]}</b><span>${l}</span></a>`,
    )
    .join(
      "",
    )}<div class="side-footer">Atlas Platform · 内网<br>统一科研工作台</div></aside><section class="main"><header class="topbar"><button id="menu" aria-label="打开导航">☰</button><span class="crumb">Atlas　 /　${labels[mod] || "页面不存在"}</span><div class="user-chip"><div class="avatar">${user[0]}</div><strong>${user}</strong><button class="logout" id="logout">退出</button></div></header><main id="view" class="content"><div class="loading">正在加载…</div></main></section></div>`;
  view = $("#view");
  $("#menu").onclick = () => $(".sidebar").classList.toggle("open");
  $("#logout").onclick = async () => {
    clearSensitive();
    try {
      await api("/auth/logout", { method: "POST" });
      reset();
      location.hash = "";
    } catch (err) {
      toast(err.message);
    }
  };
}
async function renderPage() {
  clearSensitive();
  if (!state.user) return;
  let id = ++revision;
  const [where, qs] = location.hash.replace(/^#\/?/, "").split("?");
  path = where || "overview";
  parts = path.split("/");
  query = new URLSearchParams(qs);
  renderShell();
  try {
    if (modules.includes(parts[0]) && !visibleModule(parts[0])) {
      view.innerHTML = panel(
        "暂无访问权限",
        "请在账户设置中查看审批和授权状态。" + link("account", "查看账户"),
      );
      return;
    }
    const fn = {
      overview,
      bench,
      polymer,
      literature,
      keys,
      account,
      transfers,
      center: () => center(),
    }[parts[0]];
    if (typeof fn !== "function") throw Error("页面不存在");
    const data = await fn();
    if (id === revision) {
      view.innerHTML = data;
      window.scrollTo(0, 0);
    }
  } catch (err) {
    if (id === revision)
      view.innerHTML = panel(
        "无法打开此页",
        `<p>${esc(err.message)}</p><button class="secondary" id="retry">重试</button>　${link("overview", "回总览")}`,
      );
  }
}
async function loadApp() {
  try {
    state.user = await api("/auth/me");
    await renderPage();
  } catch (err) {
    reset(err.message);
  }
}
async function overview() {
  if (!state.user.approved)
    return (
      title("科研工作台", "已成功登录") +
      panel(
        "等待管理员批准",
        `<p>你的注册申请已提交。批准前无法查看科研数据或签发 API Key。</p><button class="primary" id="refresh-access">刷新审批状态</button>　${link("account", "查看账户")}`,
      )
    );
  const cards = await Promise.all(
    modules.map(async (m, i) => {
      if (!visibleModule(m)) return "";
      let summary,
        detail = false;
      try {
        summary = await api("/modules/" + m + "/summary");
        let resource = "/" + m + (i === 2 ? "/papers" : "/datasets");
        let first = (await api(resource + "?limit=1")).items[0];
        if (first) {
          await api(resource + "/" + e(first.id));
          detail = true;
        }
      } catch {}
      return `<article class="module-card"><div class="module-head"><h3>${["Bench", "Polymer", "Literature"][i]} Atlas · ${roleNames[state.user.modules[m]]}</h3><span class="pill">${detail ? "详情可用" : summary ? "仅汇总可用" : "不可用"}</span></div><div class="stat-value">${summary ? num(summary.datasets ?? summary.papers ?? 0) : "—"} <small>${["个评测集", "个数据集", "篇论文"][i]}</small></div><p>${["查看评分矩阵、核对模型答案和评审依据", "检索聚合物、预览表格与核对版本", "查找论文、对照阅读原文和解析"][i]}</p>${link(m, "打开" + labels[m] + " →", "module-link")}</article>`;
    }),
  );
  return (
    title(
      "科研工作台",
      "各模块独立授权。详情状态根据首条记录实时检查，文件可用性在打开时核验。",
    ) +
    '<div class="cards">' +
    (cards.join("") || empty("暂无获准访问的科研模块")) +
    "</div>" +
    panel(
      "常用操作",
      tabs(
        [
          ["bench/submissions", "我的评测提交"],
          ["polymer/uploads", "上传批次"],
          ["center", "传输中心"],
          ["transfers", "传输记录"],
          ["keys", "管理 API Key"],
          ["account", "账户与权限"],
        ].filter(
          ([to]) =>
            !modules.includes(to.split("/")[0]) ||
            visibleModule(to.split("/")[0]),
        ),
      ),
    )
  );
}

async function bench() {
  const [, mode, d, tab, qid] = parts;
  const base = "bench/datasets/" + d;
  const menu = tabs([
    ["bench", "评分矩阵"],
    ["bench/datasets", "评测集"],
    ["bench/models", "模型"],
    ["bench/sources", "来源与版本"],
    ["bench/submissions", "我的提交"],
  ]);
  if (mode === "submissions") {
    let r = await api("/" + path + "?" + params());
    if (d)
      return (
        menu +
        title(r.model_id, r.question_id + " · " + date(r.created_at)) +
        panel("提交内容", rich(r.payload.answer)) +
        panel(
          "提交判定",
          fmt(r.payload.verdict) +
            " · " +
            fmt(r.payload.score) +
            rich(r.payload.basis),
        )
      );
    return (
      menu +
      title("我的提交", "个人提交单独保存，未经审核不会改写已发布评分。") +
      filters("模型、题号或提交编号") +
      table(
        ["模型", "题目", "时间", "请求 ID"],
        r.items.map((x) => [
          link("bench/submissions/" + x.submission_id, x.model_id),
          esc(x.question_id),
          date(x.created_at),
          esc(x.request_id),
        ]),
      ) +
      pager(r)
    );
  }
  const { datasets, scores } = await api("/bench/matrix");
  const models = [...new Set(scores.map((s) => s.model_id))],
    find = (ds, m) =>
      scores.find((x) => x.dataset_id === ds && x.model_id === m);
  const list = `<div class="chips">${datasets.map((x) => link("bench/datasets/" + e(x.id), x.name + " · " + x.n, "secondary")).join("")}</div>`;
  if (!d) {
    const head =
      title(
        "评测总览",
        `${datasets.length} 个评测集　 /　 ${models.length} 个模型　 /　 ${num(datasets.reduce((n, x) => n + x.n, 0))} 道题`,
      ) +
      jobLinks("bench") +
      menu;
    if (mode === "datasets") {
      const data = await api("/bench/datasets?" + params());
      return (
        head +
        filters("名称或标识") +
        table(
          ["评测集", "题量", "指标", "说明"],
          data.items.map((x) => [
            link("bench/datasets/" + e(x.id), x.name),
            x.n,
            esc(x.metric),
            esc(x.description),
          ]),
        ) +
        pager(data)
      );
    }
    if (mode === "sources")
      return (
        head +
        filters("评测集或模型") +
        table(
          ["评测集", "模型", "主指标", "补充指标", "来源版本"],
          scores
            .filter((x) =>
              (x.model_id + x.dataset_id)
                .toLowerCase()
                .includes(get("q").toLowerCase()),
            )
            .map((x) => [
              link(
                "bench/datasets/" + e(x.dataset_id) + "?model=" + e(x.model_id),
                x.dataset_id,
              ),
              esc(x.model_id),
              fmt(x.primary_score),
              fmt(x.secondary_score),
              fmt(x.version),
            ]),
        )
      );
    const col = get("sort"),
      dir = get("dir") === "up" ? 1 : -1;
    const chosen = models.filter((m) =>
      m.toLowerCase().includes(get("q").toLowerCase()),
    );
    if (col)
      chosen.sort((a, b) => {
        let x = find(col, a)?.sort_value,
          y = find(col, b)?.sort_value;
        return x == null || y == null
          ? (x == null) - (y == null)
          : (x - y) * dir;
      });
    return (
      head +
      list +
      filters("搜索模型") +
      '<p class="meta">点击列名排序，点击得分查看题目。汇总沿用原站口径，逐题显示最新归档判定。横向滚动查看更多列。</p>' +
      table(
        [
          "模型 × 数据集",
          ...datasets.map((x) =>
            link(
              here({
                sort: x.id,
                dir: col === x.id && dir === -1 ? "up" : "down",
              }),
              x.name + (col === x.id ? (dir === 1 ? " ↑" : " ↓") : " ↕"),
            ),
          ),
        ],
        chosen.map((m) => [
          link(here({ q: m }, "bench/models"), m),
          ...datasets.map((x) => {
            const s = find(x.id, m);
            return s
              ? link(
                  "bench/datasets/" + e(x.id) + "/questions?model=" + e(m),
                  s.primary_score ?? "未提供",
                )
              : "—";
          }),
        ]),
        "matrix",
      )
    );
  }
  function grade(a) {
    if (!a) return "缺答";
    if (d === "polyreal") return "仅定性初评";
    if (a.score == null || a.score === "")
      return a.verdict === "未评分" ? "未评分" : "—";
    if (d === "polyie")
      return '<div class="score-stages">' + esc(a.score) + "</div>";
    if (
      ["polycompqa", "matscibench"].includes(d) &&
      /^[01]$/.test(String(a.score))
    )
      return esc(a.score) + " / 1";
    return esc(a.score);
  }
  const ds = datasets.find((x) => e(x.id) === d);
  if (!ds) throw Error("评测集不存在");
  const available = scores.filter((s) => s.dataset_id === ds.id),
    model = get("model") || available[0]?.model_id || "",
    score = find(ds.id, model);
  const header =
    menu +
    title(ds.name, ds.description) +
    jobLinks("bench", ds.id, ds.version || "") +
    tabs([
      [here({}, base + "/questions"), "题目"],
      [here({ offset: 0 }, base + "/evaluations"), "评测结果"],
    ]);
  const summary = panel(
    ds.metric || "评分指标",
    `<strong>${esc(model)}　${fmt(score?.primary_score)}</strong>　${fmt(score?.secondary_score)}<p class="meta">${fmt(score?.version)}</p>`,
  );
  if (!qid) {
    const evals = tab === "evaluations";
    const filter = { model, limit: 20, offset: offset() };
    const data = await api(
      "/" +
        base +
        (evals ? "/evaluations" : "/questions") +
        "?" +
        params(filter),
    );
    const verdicts = data.verdicts || [
      ...new Set(data.items.map((x) => x.verdict).filter(Boolean)),
    ];
    if (get("verdict") && !verdicts.includes(get("verdict")))
      verdicts.push(get("verdict"));
    const options =
      select("model", "选择模型", models, model) +
      select("verdict", "全部判定", [
        ...verdicts.filter((v) => v !== "missing"),
        ...(!evals ? [["missing", "缺答"]] : []),
      ]);
    return (
      header +
      filters(evals ? "题号或模型" : "题号、题干或分类", options) +
      summary +
      table(
        [
          evals ? "结果详情" : "题目",
          evals ? "模型" : "分类",
          "判定",
          d === "polyreal"
            ? "评分口径"
            : d === "polyie"
              ? "逐阶段 F1"
              : "原始得分",
        ],
        data.items.map((x) => [
          link(
            here(
              { model, from: evals ? "evaluations" : "questions" },
              base + "/questions/" + e(x.question_id),
            ),
            x.question_id,
          ) +
            '<div class="meta">' +
            esc((x.title || x.prompt || x.answer || "").slice(0, 130)) +
            "</div>",
          fmt(x.category ?? x.model_id),
          fmt(x.verdict),
          grade(x),
        ]),
      ) +
      pager(data)
    );
  }
  const r = await api("/" + base + "/questions/" + qid),
    compare = get("compare") === model ? "" : get("compare");
  const nav = `<div class="chips">${link(here({ from: null }, base + "/" + (get("from") === "evaluations" ? "evaluations" : "questions")), "← 返回列表")} ${[
    ["prev", "上一题"],
    ["next", "下一题"],
  ]
    .map(([k, v]) =>
      r[k]
        ? link(here({}, base + "/questions/" + e(r[k])), v, "secondary")
        : "",
    )
    .join("")}</div>`;
  function answer(m) {
    const a = r.evaluations.find((x) => x.model_id === m);
    return panel(
      m,
      `<span class="pill">${a ? fmt(a.verdict) : "缺答"}</span>　${d === "polyreal" ? "Astra 初评" : d === "polyie" ? "逐阶段 F1" : "原始得分"} ${grade(a)}<h3>模型答案</h3>${rich(a?.answer)}<details><summary>思维链</summary>${rich(a?.reasoning || "")}</details><h3>判定依据与评审记录</h3>${rich(a?.basis)}<p class="meta">${fmt(a?.version)}</p>${a?.frozen_version ? `<details><summary>冻结快照</summary>${fmt(a.frozen_verdict)} · ${fmt(a.frozen_score)}<p>${esc(a.frozen_version)}</p></details>` : ""}`,
    );
  }
  const images = (r.assets || [])
    .map((x) => String(x).match(/^\/media\/([a-f0-9]{64})/))
    .filter(Boolean)
    .map((x, i) =>
      action("查看题图 " + (i + 1), "/bench/figures/" + x[1], "", "image"),
    )
    .join("");
  const form = canUpload("bench")
    ? `<form id="evaluation" data-dataset="${esc(d)}" data-question="${esc(qid)}"><input name="model_id" placeholder="模型标识" required><input name="verdict" placeholder="判定"><input name="score" placeholder="得分"><textarea name="answer" placeholder="模型答案" required></textarea><textarea name="basis" placeholder="判定依据"></textarea><input name="idempotency_key" value="${Date.now()}-${Math.random().toString(36).slice(2)}" aria-label="幂等键" required><button class="primary">提交评测结果</button></form>`
    : "提交需贡献者权限及 bench:upload。";
  return (
    menu +
    title(ds.name + " · " + r.question_id, r.category, nav) +
    panel(
      "题目",
      rich(r.prompt || r.title) +
        images +
        (r.source ? "<p>来源 " + esc(r.source) + "</p>" : ""),
    ) +
    panel(
      d === "polyreal" ? "作者参考答案（原生）" : "作者参考材料",
      rich(r.reference) +
        (r.solution
          ? (d === "polyreal"
              ? "<h3>作者参考要点（原生）</h3>"
              : d === "chempaperbench"
                ? "<h3>论文摘录与作者标注</h3>"
                : "<h3>作者解题过程</h3>") + rich(r.solution)
          : "") +
        (r.review_criteria ? rich(r.review_criteria) : ""),
    ) +
    filters(
      "",
      select("model", "主模型", models, model) +
        select(
          "compare",
          "同题对照模型",
          models.filter((m) => m !== model),
        ),
    ) +
    `<div class="${compare ? "split" : ""}">${answer(model)}${compare ? answer(compare) : ""}</div>` +
    panel(
      "提交评测结果",
      "<p>这是个人提交，需另行审核才能发布正式成绩。</p>" + form + note,
    )
  );
}

async function polymer() {
  const [, mode, id, tab] = parts;
  const menu = tabs([
    ["polymer", "数据目录"],
    ["polymer/entities", "聚合物检索"],
    ["polymer/uploads", "上传批次"],
  ]);
  if (mode === "uploads") return menu + (await transfers(true));
  if (mode === "entities") {
    if (!id && !get("q"))
      return (
        menu +
        title(
          "聚合物检索",
          "输入名称前缀、别名或完整结构查找实体与证据记录。",
        ) +
        filters("例如 Poly(CL49-co-TOSUO4)")
      );
    const data = await api("/" + path + "?" + params());
    return (
      menu +
      title(
        id ? data.label : "聚合物检索",
        id ? "关联文件和证据行" : "匹配索引中的名称、别名与结构",
      ) +
      filters(id ? "文件路径" : "名称或结构") +
      (id
        ? table(
            ["数据集", "文件", "行号", "属性", "依据"],
            data.items.map((x) => [
              link("polymer/datasets/" + e(x.slug), x.name),
              link(
                "polymer/datasets/" + e(x.slug) + "/files?q=" + e(x.path),
                x.path,
              ),
              x.row_number,
              fmt(x.property_key),
              fmt(x.basis),
            ]),
          )
        : table(
            ["名称", "文件数"],
            data.items.map((x) => [
              link("polymer/entities/" + e(x.entity_id), x.label),
              x.files,
            ]),
          )) +
      pager(data)
    );
  }
  if (!id) {
    const data = await api("/polymer/datasets?" + params());
    return (
      title(
        "高分子科学数据",
        "按研究领域、标签或数据状态筛选。聚合物检索可追溯到文件和证据行。",
      ) +
      jobLinks("polymer") +
      menu +
      filters(
        "搜索数据集、关键词",
        select("category", "全部领域", data.categories) +
          select("tag", "研究标签", data.tags) +
          select(
            "status",
            "所有状态",
            data.statuses.map((v) => [v, statusName(v)]),
          ) +
          select("sort", "最近更新", [
            ["size", "数据体量"],
            ["name", "名称排序"],
            ["files", "文件数量"],
          ]),
      ) +
      (data.items.length
        ? `<div class="catalog">${data.items.map((x) => `<article class="module-card"><span class="pill">${fmt(x.category)}</span>　${statusName(x.status)}<h3>${link("polymer/datasets/" + e(x.slug) + "?back=" + e(query.toString()), x.name)}</h3><p>${esc((x.description || x.subtitle || "").slice(0, 145))}</p><div class="meta">${(x.tags || []).map((v) => link("polymer?tag=" + e(v), v)).join("　")}</div><strong>${num(x.file_count)} 文件　 ${size(x.total_bytes)}　 v${fmt(x.version)}</strong></article>`).join("")}</div>`
        : empty()) +
      pager(data)
    );
  }
  const root = "polymer/datasets/" + id,
    ds = await api("/" + root),
    vers = await api("/" + root + "/versions?limit=100");
  const version = get("version") || ds.version,
    v = vers.items.find((x) => x.version === version);
  if (!v) throw Error("没有此版本");
  const to = (t) => root + t + "?" + params({ version, back: get("back") }, "");
  const head =
    link("polymer?" + get("back"), "← 返回目录") +
    title(
      ds.name,
      `${ds.category}　·　${statusName(ds.status)}　·　版本 ${version}　·　${num(v.file_count)} 文件　·　${size(v.total_bytes)}`,
      select(
        "version",
        "选择数据版本",
        vers.items.map((x) => [x.version, "版本 " + x.version]),
        version,
      ),
    ) +
    jobLinks("polymer", ds.id, version) +
    tabs([
      [to(""), "Data Card"],
      [to("/studio"), "Data Studio"],
      [to("/files"), "文件"],
      [to("/versions"), "版本记录"],
      [to("/upload"), "上传批次"],
    ]);
  if (tab === "versions")
    return (
      head +
      table(
        ["版本", "时间", "文件", "总大小", "说明", "操作"],
        vers.items.map((x) => [
          link(here({ version: x.version }, root), "版本 " + x.version),
          date(x.created_at),
          num(x.file_count),
          size(x.total_bytes),
          fmt(x.message),
          link(
            here({ version: x.version, offset: 0 }, root + "/diff"),
            "查看差异",
          ),
        ]),
      )
    );
  if (tab === "diff") {
    const data = await api("/polymer/versions/" + v.id + "/diff?" + params());
    return (
      head +
      title(
        data.previous ? "与版本 " + data.previous + " 比较" : "首次归档",
        data.previous
          ? "显示当前版本相对上一版本的文件变化。"
          : "首次归档以空目录为基线。",
      ) +
      filters("搜索变更文件") +
      table(
        ["文件", "变更", "原大小", "新大小"],
        data.items.map((x) => [
          esc(x.path),
          x.change,
          size(x.old_size),
          size(x.new_size),
        ]),
      ) +
      pager(data)
    );
  }
  if (tab === "upload") {
    const batches = await api(
      "/polymer/batches?" + params({ dataset_id: ds.id, limit: 10 }),
    );
    const canStage = canUpload("polymer") && version === ds.version;
    const kinds = {
      auto: "自动识别",
      table: "表格",
      trajectory: "轨迹",
      structure: "计算构型",
      dft: "计算构型",
      attachment: "文本附件",
    };
    return (
      head +
      panel(
        "上传增量批次",
        canStage
          ? `<p>基于版本 ${esc(version)} 追加新路径。文件先暂存，通过校验后由模块管理员确认发布。</p><p class="meta">支持 CSV、TSV、Parquet、JSON、JSONL、XYZ、EXTXYZ、TXT 和 Markdown。每次网页提交最多 100 个文件，单文件上传仍受存储和连接限制。</p>
        <form id="upload" class="batch-form">
        <input type="hidden" name="dataset_id" value="${esc(ds.id)}"><input type="hidden" name="base_version" value="${esc(version)}">
        <div class="chips"><label>选择多个文件<input type="file" multiple name="files"></label>
        <label>选择文件夹<input type="file" name="folder" webkitdirectory multiple></label></div>
        <div class="chips"><label>目标目录（可选）<input name="target" placeholder="runs/001"></label>
        <label>子集<input name="subset" value="default" maxlength="80" required></label>
        <label>文件类型<select name="kind">${opts(
          Object.entries(kinds).filter(([k]) => k !== "dft"),
          "auto",
        )}</select></label></div>
        <button class="primary" disabled>上传并校验</button> <output aria-live="polite"></output></form>${note}`
          : version !== ds.version
            ? link(here({ version: ds.version }), "切换到最新版后上传")
            : "需要上传许可、贡献者或管理员角色及 polymer:upload。",
      ) +
      panel(
        "批次记录",
        link("polymer/uploads", "查看个人传输与暂存文件") +
          (batches.total
            ? table(
                ["时间 / 子集", "基础版本", "校验清单", "发布状态"],
                batches.items.map((x) => [
                  date(x.created_at) +
                    "<br>" +
                    esc(x.subset) +
                    " · " +
                    esc(kinds[x.kind]),
                  esc(x.base_version),
                  `<details><summary>${x.manifest.length} 个文件 · ${size(x.manifest.reduce((n, f) => n + f.size, 0))}</summary>${x.manifest.map((f) => `<p>${esc(f.path)} · ${size(f.size)} · ${esc(kinds[f.kind])} ${f.rows ? num(f.rows) + " 条" : ""}<br><code>${esc(f.sha256)}</code></p>`).join("")}</details>`,
                  x.published_version
                    ? link(
                        here(
                          { version: x.published_version, offset: 0 },
                          root + "/diff",
                        ),
                        "已发布 · " + x.published_version,
                      )
                    : x.base_version !== ds.version
                      ? "基础版本已过期"
                      : state.user.modules.polymer === "admin" && canStage
                        ? `<form class="publish" data-id="${x.id}"><label><input type="checkbox" required>已核对清单，确认发布给所有有权查看数据集的用户</label> <button>发布新版本</button></form>`
                        : "校验通过 · 待发布",
                ]),
              ) + pager(batches)
            : empty("尚无增量批次")),
      )
    );
  }
  if (tab === "files" || tab === "studio") {
    const studio = tab === "studio";
    const data = await api(
      "/" + root + "/files?" + params({ version, studio }),
    );
    return (
      head +
      filters("搜索文件或路径") +
      note +
      (studio
        ? '<p>样本预览支持 CSV、TSV 和 Parquet。每页 20 行，最多展示前 32 列，单行展示摘要，点击单元格或按 Enter 查看和复制原文。</p><div id="preview"></div>'
        : "") +
      (!data.items.length && studio
        ? empty("此版本暂无匹配的可预览表格")
        : table(
            ["文件路径", "大小", "校验值", "操作"],
            data.items.map((x) => [
              esc(x.path),
              size(x.size),
              x.sha256
                ? `<details><summary>${esc(x.sha256.slice(0, 12))}…</summary><code>${esc(x.sha256)}</code></details>`
                : "未提供",
              action(
                studio ? "预览" : "下载",
                "/polymer/files/" +
                  e(x.id) +
                  (studio ? "/preview" : "/download") +
                  "?version=" +
                  e(version),
                x.path.split("/").pop(),
                studio ? "preview" : "save",
              ),
            ]),
          )) +
      pager(data)
    );
  }
  return (
    head +
    panel(
      "数据说明",
      `<div class="chips">${(ds.tags || []).map((v) => link("polymer?tag=" + e(v), v, "pill")).join("")}</div>${rich(ds.overview_markdown || ds.description)}<p>上传人　${fmt(v.uploader)}　·　许可　${fmt(ds.license)}</p>`,
    ) +
    panel(
      "相关数据集",
      ds.related
        .map((x) => link("polymer/datasets/" + e(x.slug), x.name))
        .join("　") || empty("暂无同领域数据集"),
    )
  );
}
function statusName(v) {
  return (
    { available: "文件可用", partial: "部分文件", metadata_only: "仅元信息" }[
      v
    ] || esc(v)
  );
}
const authors = (x) =>
  (x.authors || [])
    .map((a) => (typeof a === "string" ? a : a.name || ""))
    .join("、");
async function literature() {
  const id = parts[2];
  if (!id) {
    const [data, cats, years] = await Promise.all(
      [
        "/literature/papers?" + params(),
        "/literature/categories?limit=100",
        "/literature/years?limit=100",
      ].map((x) => api(x)),
    );
    return (
      title("文献检索", "按论文题目、DOI、作者、期刊或文献编号查询。") +
      jobLinks("literature") +
      filters(
        "关键词、作者或 DOI",
        input("title", "题目") +
          input("doi", "DOI") +
          input("author", "作者") +
          input("source", "期刊或来源") +
          select(
            "category",
            "全部方向",
            cats.items.map((x) => x.name),
          ) +
          select(
            "year",
            "年份",
            years.items
              .map((x) => x.name)
              .sort()
              .reverse(),
          ) +
          select("kind", "全部文件", [
            ["dual", "PDF + Markdown"],
            ["pdf", "仅 PDF"],
          ]) +
          select("sort", "最近更新", [
            ["year", "年份降序"],
            ["old", "年份升序"],
            ["title", "题目排序"],
          ]),
      ) +
      table(
        ["论文 / 作者", "期刊 / 年份", "方向", "文件"],
        data.items.map((x) => [
          link(
            "literature/papers/" + e(x.id) + "?back=" + e(query.toString()),
            x.title || x.id,
          ) +
            '<div class="meta">' +
            fmt(authors(x).slice(0, 180)) +
            "</div><code>" +
            fmt(x.doi) +
            "</code>",
          fmt(x.venue || x.source) + "<br>" + fmt(x.year),
          fmt(x.category),
          x.has_md ? "PDF + MD" : "PDF",
        ]),
      ) +
      pager(data)
    );
  }
  const root = "literature/papers/" + id;
  const [x, files] = await Promise.all([
    api("/" + root),
    api("/" + root + "/files?limit=100"),
  ]);
  const controls = files.items
    .filter((f) => ["application/pdf", "text/markdown"].includes(f.media_type))
    .map((f) =>
      f.available
        ? action(
            f.media_type === "application/pdf" ? "阅读 PDF" : "阅读 Markdown",
            "/" + root + "/download/" + e(f.id),
            f.name,
            "read",
          )
        : "",
    )
    .join("");
  return (
    link("literature?" + get("back"), "← 返回检索结果") +
    title(x.title || x.id, authors(x) || "作者未收录") +
    jobLinks("literature", id) +
    panel(
      "论文信息",
      `<p>${fmt(x.venue)}　·　${fmt(x.year)}　·　${fmt(x.category)}　·　编号 ${esc(x.id)}</p><p>DOI　${fmt(x.doi)}　 来源　${fmt(x.source)}</p><details><summary>摘要</summary>${rich(x.abstract || "原目录没有收录摘要")}</details>`,
    ) +
    panel(
      "原文与 Markdown",
      `<div class="chips">${controls}${files.items.filter((f) => f.available && !f.media_type.startsWith("image/")).length === 2 ? action("双栏对照", "/" + root, "", "dual") : ""}</div>${note}<div id="reader"></div>${
        files.items.length
          ? table(
              ["文件", "大小", "SHA-256", "获取"],
              files.items.map((f) => [
                esc(f.name),
                size(f.size),
                f.sha256 ? `<code>${esc(f.sha256)}</code>` : "首次读取时计算",
                f.available
                  ? action(
                      "下载",
                      "/" + root + "/download/" + e(f.id),
                      id + "-" + f.name,
                    )
                  : "文件缺失",
              ]),
            )
          : empty("没有关联文件")
      }${!x.has_md ? "<p>当前目录仅收录 PDF。</p>" : ""}`,
    )
  );
}
async function readPaper(button, key) {
  const host = $("#reader");
  const buttons =
    button.dataset.kind === "dual"
      ? [...document.querySelectorAll("[data-kind=read]")]
      : [button];
  host.className = buttons.length === 2 ? "split reader" : "reader";
  host.replaceChildren();
  await Promise.all(
    buttons.map(async (b) => {
      const box = document.createElement("article");
      host.append(box);
      box.textContent = "正在读取…";
      try {
        const res = await api(b.dataset.endpoint, {}, key, true);
        if (b.dataset.file.toLowerCase().endsWith(".md")) {
          const source = await res.text();
          box.innerHTML =
            "<h3>Markdown</h3><details><summary>原始文本</summary><pre>" +
            esc(source) +
            "</pre></details>" +
            rich(source);
          await loadPaperImages(box, source, b.dataset.endpoint, key);
        } else {
          const lib = await import("/static/vendor/pdf/pdf.min.mjs");
          lib.GlobalWorkerOptions.workerSrc =
            "/static/vendor/pdf/pdf.worker.min.mjs";
          const pdf = await lib.getDocument({
            data: await res.arrayBuffer(),
            isEvalSupported: false,
          }).promise;
          let page = 1;
          box.innerHTML =
            '<div class="chips"><button>上一页</button><strong></strong><button>下一页</button></div><canvas></canvas>';
          const [prev, next] = box.querySelectorAll("button");
          async function draw(n) {
            prev.disabled = next.disabled = true;
            const doc = await pdf.getPage(n),
              viewport = doc.getViewport({ scale: 1.7 }),
              c = box.querySelector("canvas");
            c.width = viewport.width;
            c.height = viewport.height;
            await doc.render({ canvasContext: c.getContext("2d"), viewport })
              .promise;
            page = n;
            box.querySelector("strong").textContent =
              "PDF　" + n + " / " + pdf.numPages;
            prev.disabled = n === 1;
            next.disabled = n === pdf.numPages;
            box.scrollTop = 0;
          }
          prev.onclick = () =>
            draw(page - 1).catch((err) => toast(err.message));
          next.onclick = () =>
            draw(page + 1).catch((err) => toast(err.message));
          await draw(1);
        }
      } catch (err) {
        box.textContent = "阅读失败 · " + err.message;
      }
    }),
  );
}

function studioTable(data) {
  return table(
    data.columns.map(esc),
    data.rows.map((row, i) =>
      row.map((val, j) => {
        const text =
          val === null ? "NULL" : val === "" ? "空字符串" : String(val);
        return `<button class="studio-cell" data-row="${i}" data-column="${j}" aria-label="第 ${data.offset + i + 1} 行，${esc(data.columns[j])}，第 ${j + 1} 列">${esc(text)}${data.truncated[i][j] ? "…" : ""}</button>`;
      }),
    ),
    "studio-grid",
  );
}
function showCell(cell, data, file, base) {
  studioDialog?.close();
  const i = Number(cell.dataset.row),
    j = Number(cell.dataset.column),
    offset = data.offset + i;
  const dlg = document.createElement("dialog");
  studioDialog = dlg;
  dlg.className = "studio-detail";
  dlg.setAttribute("aria-labelledby", "cell-title");
  dlg.innerHTML = `<h2 id="cell-title">${esc(data.columns[j])} · 第 ${offset + 1} 行</h2><p class="meta">${esc(file)} · 第 ${j + 1} 列</p><pre tabindex="0"></pre><p role="status"></p><div class="chips"><button class="primary" disabled>复制原文</button><button class="secondary" hidden>重试</button><button class="secondary" autofocus>关闭</button></div>`;
  const pre = dlg.querySelector("pre"),
    status = dlg.querySelector("[role=status]"),
    [copy, retry, close] = dlg.querySelectorAll("button");
  document.body.append(dlg);
  close.onclick = () => dlg.close();
  dlg.onclose = () => {
    dlg.remove();
    if (studioDialog === dlg) {
      studioDialog = null;
      if (cell.isConnected) cell.focus({ preventScroll: true });
    }
  };
  dlg.showModal();
  async function load() {
    retry.hidden = true;
    status.textContent = "正在读取原文…";
    try {
      const val = data.truncated[i][j]
        ? (
            await authorized("polymer:download", (key) =>
              api(base + "&offset=" + offset + "&column=" + j, {}, key),
            )
          ).value
        : data.rows[i][j];
      if (!dlg.open || studioDialog !== dlg) return;
      const raw = val === null ? "null" : String(val);
      pre.textContent = raw;
      status.textContent =
        val === null
          ? "空值 · NULL"
          : val === ""
            ? "空字符串"
            : typeof val === "boolean"
              ? "布尔值"
              : Array.from(raw).length + " 个字符";
      copy.disabled = false;
      copy.onclick = async () => {
        try {
          if (navigator.clipboard) await navigator.clipboard.writeText(raw);
          else {
            // HTTP intranet browsers may only support a synchronous copy event.
            const put = (ev) => {
              ev.preventDefault();
              ev.clipboardData.setData("text/plain", raw);
            };
            document.addEventListener("copy", put);
            try {
              if (!document.execCommand("copy")) throw Error();
            } finally {
              document.removeEventListener("copy", put);
            }
          }
          status.textContent = "原文已复制";
        } catch {
          status.textContent = "浏览器禁止复制，请选中原文手动复制";
        }
      };
    } catch (err) {
      status.textContent = "读取失败，请重试。" + err.message;
      retry.hidden = false;
    }
  }
  retry.onclick = load;
  load();
}

let revealRevision = 0,
  studioDialog,
  previewRevision = 0;
const mask = "••••••••••••";
function maskKeys() {
  revealRevision++;
  document
    .querySelectorAll("[data-secret]")
    .forEach((el) => (el.textContent = mask));
  document.querySelectorAll('[data-key-action="hide"]').forEach((el) => {
    el.dataset.keyAction = "view";
    el.textContent = "查看";
  });
}
function clearSensitive() {
  maskKeys();
  studioDialog?.close();
  previewRevision++;
}
window.addEventListener("pagehide", clearSensitive);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) maskKeys();
});

async function keyAction(btn) {
  const { keyAction: op, id } = btn.dataset;
  maskKeys();
  if (op === "hide") return;
  if (op === "renew") {
    const form = $("#keyform"),
      scopes = btn.dataset.scopes.split(",");
    form
      .querySelectorAll("[name=scope]")
      .forEach((x) => (x.checked = scopes.includes(x.value)));
    form.elements.expires_in_days.focus();
    $("#renew-note").hidden = false;
    return;
  }
  const current = revealRevision;
  btn.disabled = true;
  try {
    const result = await api("/auth/api-keys/" + id + "/reveal", {
      method: "POST",
      cache: "no-store",
    });
    if (!btn.isConnected || current !== revealRevision || document.hidden)
      return;
    if (op === "copy") {
      await navigator.clipboard.writeText(result.api_key);
      toast("密钥已复制");
    } else {
      btn.closest("tr").querySelector("[data-secret]").textContent =
        result.api_key;
      btn.textContent = "隐藏";
      btn.dataset.keyAction = "hide";
    }
  } catch (err) {
    toast(
      op === "copy" && err.name === "NotAllowedError"
        ? "复制受限，请查看后手动复制"
        : err.message,
    );
  } finally {
    btn.disabled = false;
  }
}
async function keys() {
  const secure =
    window.isSecureContext &&
    (location.protocol === "https:" || location.hostname === "127.0.0.1");
  const lock = secure ? "" : "disabled";

  const all = await api("/auth/api-keys");
  const scopes = modules
    .filter(visibleModule)
    .map(
      (m) =>
        `<fieldset><legend>${labels[m]}</legend>${["read", "download", ...(canUpload(m) ? ["upload"] : []), ...(state.user.modules[m] === "admin" ? ["admin"] : [])].map((a) => `<label><input type="checkbox" name="scope" value="${m}:${a}">${a}</label>`).join(" ")}</fieldset>`,
    )
    .join("");
  const rows = all.filter((k) =>
    k.scopes.join().toLowerCase().includes(get("q").toLowerCase()),
  );
  return (
    title(
      "API Keys",
      "个人密钥可随时查看或撤销。网页临时密钥自动到期，不在此列出。",
    ) +
    (secure
      ? ""
      : '<p class="notice" role="status">当前为 HTTP 连接。请从可信 HTTPS 入口重新登录后创建、换发、查看或复制个人密钥。网页传输仍可使用。</p>') +
    (scopes
      ? panel(
          "创建密钥",
          `<form id="keyform"><div class="chips">单平台只读 · 7 天 ${modules
            .filter(visibleModule)
            .map(
              (m) =>
                `<button type="button" class="secondary" data-readonly="${m}">${labels[m]}</button>`,
            )
            .join(
              "",
            )}</div>${scopes}<div class="chips"><label>有效天数 <input name="expires_in_days" type="number" min="1" max="3650" value="7" required></label><button class="primary" ${lock}>创建 Key</button></div><p id="renew-note" hidden>核对权限和期限后创建新 Key。请先更新脚本，再自行撤销旧密钥。</p></form>`,
        )
      : empty("获得模块访问权限后可以创建密钥")) +
    filters("按作用域搜索") +
    table(
      [
        "个人密钥",
        "作用域",
        "创建时间",
        "最近使用",
        "到期时间",
        "状态",
        "操作",
      ],
      rows.slice(offset(), offset() + 20).map((k) => {
        const status = k.revoked_at ? "已撤销" : k.expired ? "已过期" : "有效";
        const actionBtn = (op, label) =>
          `<button class="secondary" ${lock} data-key-action="${op}" data-id="${esc(k.id)}" data-scopes="${esc(k.scopes.join())}">${label}</button>`;
        return [
          `<code data-secret>${mask}</code>` +
            (!k.recoverable ? "<br>旧密钥无法回看" : ""),
          esc(k.scopes.join(" · ")),
          date(k.created_at),
          date(k.last_used_at),
          date(k.expires_at),
          status,
          status !== "有效"
            ? "—"
            : `<div class="key-actions">${k.recoverable ? actionBtn("view", "查看") + actionBtn("copy", "复制") : actionBtn("renew", "换发")}<button class="danger" data-revoke="${esc(k.id)}">撤销</button></div>`,
        ];
      }),
      "key-list",
    ) +
    pager({ limit: 20, offset: offset(), total: rows.length })
  );
}
async function account() {
  const u = state.user;
  const info =
    title(
      "账户设置",
      u.username + " · " + u.email,
      '<button class="secondary" id="refresh-access">刷新权限</button>',
    ) +
    panel(
      u.approved ? "已批准访问" : "等待管理员批准",
      table(
        ["模块", "角色", "可用操作"],
        modules.map((m) => [
          labels[m],
          roleNames[u.modules[m]] || "无权限",
          !visibleModule(m)
            ? "—"
            : "浏览、下载" +
              (canUpload(m) ? "、上传" : "") +
              (u.modules[m] === "admin" ? "、管理" : ""),
        ]),
      ),
    );
  if (u.role !== "admin" && !Object.values(u.modules).includes("admin"))
    return info;
  const data = await api("/admin/users?" + params());
  return (
    info +
    panel(
      "用户与注册申请",
      '<p class="meta">批准后按模块角色开放数据。上传还需开启上传权限，并持有相应模块的贡献者或管理员角色。</p>' +
        filters("用户名") +
        table(
          ["用户", "访问审批", "模块授权"],
          data.items.map((x) => [
            esc(x.username),
            (!x.active ? "已停用" : x.approved ? "已批准" : "待批准") +
              (u.role === "admin" && x.editable
                ? `<form class="access" data-url="/admin/users/${x.id}/access">
        <label><input type="checkbox" name="approved" ${x.approved ? "checked" : ""}>批准访问</label>
        <label><input type="checkbox" name="allow_upload" ${x.allow_upload ? "checked" : ""}>允许上传数据</label>
        <button>保存审批</button></form>`
                : ""),
            Object.entries(x.modules)
              .map(([m, r]) =>
                !x.editable
                  ? esc(labels[m] + " · " + roleNames[r])
                  : `<form class="role" data-url="/admin/users/${x.id}/modules/${m}"><label>${labels[m]} <select name="role">${opts(Object.entries(roleNames), r)}</select></label> <button>保存</button></form>`,
              )
              .join("<br>"),
          ]),
        ) +
        pager(data),
    )
  );
}
async function transfers(upload = false) {
  const data = await api(
    (upload ? "/polymer/uploads" : "/transfers") + "?" + params({ limit: 20 }),
  );
  return (
    title(
      upload ? "上传批次" : "传输记录",
      upload
        ? "文件先暂存，管理员确认后才发布新版本。原始归档保持只读。"
        : "查看授权、校验与传输结果。",
    ) +
    filters(
      "模块、资源、状态或请求 ID",
      !upload && state.user.role === "admin"
        ? select("all_users", "我的记录", [["true", "全部用户"]])
        : "",
    ) +
    table(
      ["时间 / 操作", "资源", "大小", "状态", "审计"],
      data.items.map((x) => [
        date(x.started_at) +
          "<br>" +
          fmt(labels[x.module]) +
          " · " +
          ({
            batch: "校验批次",
            publish: "发布版本",
            preview: "预览",
            preview_cell: "单元格全文",
          }[x.resource_type] || (x.operation === "upload" ? "上传" : "下载")),
        fmt(x.name || x.resource_id) +
          (upload && x.name && x.status === "completed"
            ? action("下载", "/files/" + x.file_id, x.name)
            : ""),
        size(x.bytes),
        fmt(
          {
            queued: "排队中",
            failed: "失败",
            started: "传输中",
            completed: "完成",
          }[x.status],
        ) +
          " " +
          esc(x.error),
        `<details><summary>${esc(x.request_id.slice(0, 8))}…</summary>请求 ${esc(x.request_id)}<br>用户 ${fmt(x.user_id)}<br>密钥标识 ${fmt(x.key_prefix)}<br>任务 ${fmt(x.task_id)}<br>类型 ${fmt(x.resource_type)}${x.chunk_file ? "<br>对象 " + fmt(x.chunk_file) + " · 偏移 " + fmt(x.chunk_offset) : ""}<br>文件或提交 ${fmt(x.file_id)}<br>版本 ${fmt(x.version)}<br>SHA-256 ${fmt(x.sha256)}<br>结束 ${date(x.completed_at)}</details>`,
      ]),
    ) +
    pager(data)
  );
}
function navigate(to) {
  if (location.hash === "#/" + to) renderPage();
  else location.hash = "/" + to;
}
function selectedFiles(form) {
  return [...form.elements.files.files, ...form.elements.folder.files];
}
app.addEventListener("change", (ev) => {
  const el = ev.target;
  if (el.type === "file" && el.form?.id === "upload") {
    const count = selectedFiles(el.form).length;
    el.form.querySelector("button").disabled = count === 0;
    el.form.querySelector("output").textContent = `已选择 ${count} 个文件`;
  }
  if (el.name === "version" && el.value)
    navigate(here({ version: el.value, offset: 0 }));
  if (el.tagName === "SELECT" && el.form?.hasAttribute("data-search")) {
    if (el.name === "model" && el.form.elements.verdict)
      el.form.elements.verdict.value = "";
    el.form.requestSubmit();
  }
});
app.addEventListener("submit", async (ev) => {
  const form = ev.target;
  if (form.id === "auth-form" || form.dataset.desk) return;
  ev.preventDefault();
  const fd = new FormData(form),
    data = Object.fromEntries(fd),
    btn = ev.submitter || form.querySelector("button");
  if (form.hasAttribute("data-search")) {
    if (form.elements.compare) {
      if (data.model === data.compare) data.compare = get("model") || "";
      navigate(here(data));
    } else navigate(here({ ...data, offset: 0 }));
    return;
  }
  btn.disabled = true;
  try {
    if (form.id === "keyform") {
      if (!window.isSecureContext) throw Error("请从可信 HTTPS 入口重新登录");
      if (!fd.getAll("scope").length) throw Error("请至少选择一项权限");
      await api(
        "/auth/api-keys",
        json({
          expires_in_days: +data.expires_in_days,
          scopes: fd.getAll("scope"),
        }),
      );
      if (!form.isConnected) return;
      toast("个人密钥已创建");
      navigate("keys");
    }
    if (form.classList.contains("access")) {
      await api(
        form.dataset.url,
        json(
          {
            approved: fd.has("approved"),
            allow_upload: fd.has("allow_upload"),
          },
          "PUT",
        ),
      );
      toast("访问审批已保存");
      await renderPage();
    }
    if (form.classList.contains("role")) {
      await api(form.dataset.url, json(data, "PUT"));
      toast("角色已保存");
      await renderPage();
    }
    if (form.id === "upload") {
      const chosen = selectedFiles(form),
        target = data.target.trim().replace(/\/+$/, "");
      const status = form.querySelector("output");
      if (!chosen.length || chosen.length > 100)
        throw Error("每批请选择 1 到 100 个文件");
      const paths = chosen.map((f) =>
        [target, f.webkitRelativePath || f.name].filter(Boolean).join("/"),
      );
      if (
        new Set(paths).size !== paths.length ||
        paths.some((path) =>
          path.split("/").some((p) => !p || p === "." || p === ".."),
        )
      )
        throw Error("路径重复或目标目录无效");
      if (chosen.some((f) => !f.size)) throw Error("不能上传空文件");
      const files = [];
      btn.textContent = "正在上传…";
      await authorized("polymer:upload", async (key) => {
        for (const [i, f] of chosen.entries()) {
          if (!form.isConnected) throw Error("已停止上传，已传文件留在暂存区");
          status.textContent = `${i + 1} / ${chosen.length} · ${paths[i]}`;
          const item = new FormData();
          item.append("dataset_id", data.dataset_id);
          item.append("file", f, f.name);
          const x = await api(
            "/polymer/uploads",
            { method: "POST", body: item },
            key,
          );
          files.push({ file_id: x.file_id, path: paths[i] });
        }
        if (!form.isConnected) throw Error("已停止校验，文件保留在暂存区");
        status.textContent = "校验文件、路径和版本…";
        await api(
          "/polymer/batches",
          json({
            files,
            dataset_id: data.dataset_id,
            base_version: data.base_version,
            subset: data.subset,
            kind: data.kind,
          }),
          key,
        );
      });
      toast("批次已校验，尚未发布");
      if (form.isConnected) navigate(here({ offset: 0 }));
    }
    if (form.classList.contains("publish")) {
      const result = await authorized("polymer:upload", (key) =>
        api(
          "/polymer/batches/" + form.dataset.id + "/publish",
          { method: "POST" },
          key,
        ),
      );
      toast("已发布版本 " + result.version);
      if (form.isConnected)
        navigate(
          here(
            { version: result.version, offset: 0 },
            path.replace(/upload$/, "diff"),
          ),
        );
    }
    if (form.id === "evaluation") {
      const x = await authorized("bench:upload", (key) =>
        api(
          "/bench/evaluations",
          json({
            ...data,
            schema_version: "1",
            dataset_id: decodeURIComponent(form.dataset.dataset),
            question_id: decodeURIComponent(form.dataset.question),
          }),
          key,
        ),
      );
      navigate("bench/submissions/" + x.submission_id);
    }
  } catch (err) {
    if (form.id === "upload")
      form.querySelector("output").textContent =
        err.message + "。已传文件保留在个人暂存区。";
    toast(err.message);
  } finally {
    btn.disabled = false;
    if (form.id === "upload") btn.textContent = "上传并校验";
  }
});
app.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button");
  if (ev.target.closest(".nav-item")) $(".sidebar")?.classList.remove("open");
  if (!btn) return;
  if (btn.id === "refresh-access") return loadApp();
  if (btn.dataset.readonly) {
    const form = btn.form;
    form
      .querySelectorAll("[name=scope]")
      .forEach(
        (el) => (el.checked = el.value === btn.dataset.readonly + ":read"),
      );
    form.elements.expires_in_days.value = "7";
    form.elements.expires_in_days.focus();
    return;
  }
  if (btn.id === "retry") return renderPage();
  if (btn.dataset.keyAction) return keyAction(btn);
  const { endpoint, file, kind, revoke } = btn.dataset;
  if (!endpoint && !revoke) return;
  const text = btn.textContent;
  btn.disabled = true;
  btn.textContent = "处理中…";
  try {
    if (revoke) {
      maskKeys();
      if (!confirm("确认撤销这把密钥？使用它的脚本将停止工作。")) return;
      await api("/auth/api-keys/" + revoke, { method: "DELETE" });
      return await renderPage();
    }
    const scope = endpoint.startsWith("/files/")
      ? "polymer"
      : endpoint.split("/")[1];
    const seq = kind === "preview" ? ++previewRevision : 0;
    await authorized(scope + ":download", async (key) => {
      if (["read", "dual"].includes(kind)) return readPaper(btn, key);
      if (kind === "preview") {
        const data = await api(endpoint, {}, key);
        const target = $("#preview");
        if (!target || !btn.isConnected || seq !== previewRevision) return;
        const base = endpoint.split("&offset=")[0];
        target.innerHTML = panel(
          file,
          studioTable(data) +
            (data.offset
              ? action(
                  "前 20 行",
                  base + "&offset=" + (data.offset - 20),
                  file,
                  "preview",
                )
              : "") +
            (data.more
              ? action(
                  "后 20 行",
                  base + "&offset=" + (data.offset + 20),
                  file,
                  "preview",
                )
              : ""),
        );
        target.onclick = (ev) => {
          const cell = ev.target.closest("[data-column]");
          if (cell) showCell(cell, data, file, base);
        };
        target.scrollIntoView();
        return;
      }
      const res = await api(endpoint, {}, key, true);
      if (kind !== "image") {
        await saveBlob(res, file);
        toast("文件摘要已核对，已交给浏览器");
        return;
      }
      const blob = await res.blob(),
        url = URL.createObjectURL(blob);
      {
        const img = new Image();
        img.src = url;
        btn.after(img);
      }
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    });
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = text;
  }
});
window.addEventListener("hashchange", renderPage);
if (state.token) loadApp();
else renderLogin();
