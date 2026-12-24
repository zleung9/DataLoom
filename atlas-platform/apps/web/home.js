const paths = {
  home: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  paper: "M6 2h8l5 5v15H5V2h1m8 0v6h5M9 12h6m-6 4h5",
  data: "M3 6c0-5.2 18-5.2 18 0s-18 5.2-18 0v12c0 5.2 18 5.2 18 0V6M3 12c0 5.2 18 5.2 18 0",
  bench: "M4 20h16M6 16V9m6 7V4m6 12v-5",
  feedback: "M4 4h16v12H9l-5 4zM8 8h8m-8 4h5",
  transfers: "M5 5h15l-4-4m4 4-4 4M19 18H4l4-4m-4 4 4 4",
  keys: "M15 3a6 6 0 1 1-3 11L5 21H2v-4l7-7a6 6 0 0 1 6-7m1 5h.1",
  settings:
    "M20 21v-2a5 5 0 0 0-5-5H9a5 5 0 0 0-5 5v2M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  book: "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14",
  plus: "M5 12h14M12 5v14",
  down: "m6 9 6 6 6-6",
  out: "M5 19 19 5M6 5h13v13",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  search: "M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0m-2 6 5 5",
  menu: "M3 6h18M3 12h18M3 18h18",
  x: "M6 6l12 12M6 18 18 6",
};
const icon = (n) =>
  '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="' +
  paths[n] +
  '"/></svg>';
let artwork = "";
for (let g = 0; g < 3; g++)
  for (let i = 0; i < 15; i++) {
    const y = i * 4.4,
      a = [62, 159, 18][g] + y,
      b = [212, 5, 75][g] - y * 0.6,
      c = [-55, 210, 130][g] + y,
      d = [165, 9, 105][g] + y;
    artwork +=
      '<path d="M-10 ' +
      a +
      " C 190 " +
      (a - 65) +
      " 225 " +
      (b + 35) +
      " 354 " +
      b +
      " S 575 " +
      c +
      " 800 " +
      d +
      '" stroke="' +
      ["#45c6ad", "#97e8cc", "#edc681"][g] +
      '" stroke-width="1.05" opacity="' +
      (0.42 + 0.47 * (i / 15)) +
      '" fill="none"/>';
  }
const weave = `<svg class="weave" viewBox="0 0 780 246" preserveAspectRatio="none" aria-hidden="true">${artwork}</svg>`;
const resources = {
  literature: {
    icon: "paper",
    en: "Papers",
    list: "papers",
    catalog: "literature",
  },
  polymer: {
    icon: "data",
    en: "Datasets",
    list: "datasets",
    catalog: "polymer",
  },
  bench: {
    icon: "bench",
    en: "Benchmarks",
    list: "datasets",
    catalog: "bench/datasets",
  },
};
const categories = {
    预训练: "Pre-training",
    后训练: "Post-training",
    结构化: "Structured",
  },
  purposes = Object.keys(categories);
const badge = (m) =>
  `<span class="boxicon ${resources[m].icon}">${icon(resources[m].icon)}</span>`;
const brand = `<a class="wordmark" href="#/overview"><img src="/static/logo.svg" width="33" alt="">DataLoom</a>`;
let shellController;
function closeShell() {
  shellController?.abort();
  document.body.classList.remove("drawer");
}
function mountShell() {
  shellController = new AbortController();
  const { signal } = shellController;
  const active = parts[0] === "transfers" ? "center" : parts[0],
    allowed = modules.filter(visibleModule);
  const nav = (id, i, en) =>
    `<a href="#/${id}" class="nav ${active === id ? "active" : ""}">${icon(i)}${labels[id]}<small>${en}</small></a>`;
  const sub = `<div class="sub">${purposes.map((t) => `<a class="${["polymer", "overview"].includes(active) && get("purpose") === t ? "pick" : ""}" href="#/polymer?purpose=${e(t)}">${t}<small>${categories[t]}</small></a>`).join("")}</div>`;
  const uploads = allowed
    .filter(canUpload)
    .map(
      (m) =>
        `<a href="#/center/${m}">${icon(resources[m].icon)}${createNames[m]}</a>`,
    )
    .join("");
  const user = esc(state.user.username);
  app.innerHTML = `<div class="loom"><div id="veil"></div><aside id="side">${brand}<div class="label">工作空间</div>${nav("overview", "home", "Overview")}
 ${allowed.map((m) => nav(m, resources[m].icon, resources[m].en) + (m === "polymer" ? sub : "")).join("")}
 <div class="label">管理</div>${nav("mine","paper","My resources") + (Object.values(state.user.modules).includes("admin") ? nav("review","book","Review") + nav("users","settings","Users") : "") + nav("center", "transfers", "Transfers") + nav("keys", "keys", "API Keys")}${nav("feedback", "feedback", "Feedback")}${nav("account", "settings", "Settings")}
 <div class="bottom">
 <a class="nav" href="https://github.com/zleung9/DataLoom" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" aria-label="在 GitHub 打开 DataLoom 仓库"><img src="/static/vendor/octicons/mark-github-16.svg" width="18" height="18" alt="">GitHub ${icon("out")}</a>
 <a class="nav" href="/docs">${icon("book")}API 文档 ${icon("out")}</a></div></aside></div>
 <div class="workspace"><div class="loom"><header class="top"><div class="flex crumb"><button class="mobile" aria-label="展开导航" aria-controls="side" aria-expanded="false">${icon("menu")}</button><span>工作空间　/</span>${labels[parts[0]] || "页面不存在"}</div>
 <div class="flex"><a class="fbnew" href="#/feedback/new?${feedbackContext()}">提反馈</a><a id="fbcount" hidden></a><div class="uploader"><button class="flex action" aria-controls="uploads" aria-expanded="false">${icon("plus")}上传${icon("down")}</button><div class="menu" id="uploads" hidden>${uploads || '<a href="#/account">暂无上传权限，查看账户授权</a>'}</div></div>
 <div class="uploader"><button class="avatar" aria-label="账户菜单" title="${user}" aria-controls="profile" aria-expanded="false">${esc(state.user.username[0].toUpperCase())}</button><div class="menu" id="profile" hidden><strong>${user}</strong>${link("account", "账户设置")}<button id="logout">退出登录</button></div></div></div></header></div>
 <main id="view" class="${active === "overview" ? "loom wrap" : "content"}"><div class="loading">正在加载…</div></main></div>`;
  view = $("#view");
  feedbackCount();
  const mobile = $(".mobile");
  function dismiss() {
    document.body.classList.remove("drawer");
    mobile.setAttribute("aria-expanded", "false");
    document
      .querySelectorAll(".uploader button[aria-controls]")
      .forEach((b) => {
        b.setAttribute("aria-expanded", "false");
        b.nextElementSibling.hidden = true;
      });
  }
  document.addEventListener(
    "click",
    (ev) => {
      const b = ev.target.closest(".top button[aria-controls]"),
        open = b?.getAttribute("aria-expanded") === "true";
      dismiss();
      if (!b || open) return;
      b.setAttribute("aria-expanded", "true");
      if (b === mobile) {
        document.body.classList.add("drawer");
        $(".wordmark").focus();
      } else b.nextElementSibling.hidden = false;
    },
    { signal },
  );
  document.addEventListener(
    "keydown",
    (ev) => {
      if (ev.key === "Escape") {
        const open = $(".top [aria-expanded=true]");
        dismiss();
        open?.focus();
      }
      if (
        ev.key === "/" &&
        $("#q") &&
        !ev.target.closest("input,textarea,select,[contenteditable]") &&
        !ev.metaKey &&
        !ev.ctrlKey
      ) {
        ev.preventDefault();
        dismiss();
        $("#q").focus();
      }
    },
    { signal },
  );
}
function dashboard() {
  const visible = modules.filter(visibleModule),
    recent = visible.includes("polymer") ? "polymer" : visible[0];
  if (!recent)
    return empty("暂无获准访问的模块") + link("account", "查看账户权限");
  const purpose = get("purpose"),
    q = get("q");
  return `<section class="intro">${weave}<div class="eyebrow">AI Training Data Platform</div><h1>DataLoom</h1><p>From Raw Data to Model Intelligence.</p>
 <form class="finder" id="finder">${icon("search")}<input type="search" id="q" aria-label="搜索论文、数据集或评测集" placeholder="搜索论文、数据集或评测集" autocomplete="off" value="${esc(q)}"><kbd>/</kbd><button class="action">搜索</button></form></section>
 ${q ? `<section class="panel results"><div class="titlebar"><h2>搜索结果</h2>${link(here({ q: null }), "清除搜索", "all")}</div>${visible.map((m) => `<div id="hits-${m}" aria-live="polite"></div>`).join("")}</section>` : ""}
 <div class="stats panel" style="grid-template-columns:repeat(${visible.length},minmax(0,1fr))">${visible.map((m) => `<div id="stat-${m}"></div>`).join("")}</div>
 <div class="detail"><section class="panel browse"><div class="titlebar"><h2>${recent === "polymer" ? "最近更新的数据集" : labels[recent]}</h2>${link(resources[recent].catalog + (recent === "polymer" && purpose ? "?purpose=" + e(purpose) : ""), "全部" + labels[recent] + " →", "all")}</div>
 ${recent === "polymer" ? `<div class="categories">${["", ...purposes].map((t) => link(here({ purpose: t }), t || "全部", purpose === t ? "sel" : "")).join("")}</div>` : ""}<div id="rows" data-module="${recent}" aria-live="polite"></div></section>
 <section class="panel"><div class="titlebar"><h2>我的传输</h2>${link("center", "传输中心 →", "all")}</div><div id="tasks"></div><div class="tasknote">${link("transfers", "传输记录 →", "all")}${link("keys", "管理 API Keys →", "all")}</div></section></div>`;
}
function resourceRow(m, x) {
  const name = x.title || x.name || x.doi || x.id;
  const meta =
    m === "polymer"
      ? [
          "v" + x.version,
          num(x.file_count) + " 个文件",
          ...(x.formats || []).slice(0, 3),
        ].join(" · ")
      : m === "bench"
        ? x.id + " · " + num(x.n) + " 道题"
        : [x.doi, x.venue, x.year].filter(Boolean).join(" · ");
  const tags =
    m === "polymer" ? purposes.filter((t) => x.tags?.includes(t)) : [];
  const to =
    m +
    "/" +
    resources[m].list +
    "/" +
    e(x.id) +
    (m === "polymer" ? "?version=" + e(x.version) : "");
  return `<a class="row" href="#/${to}" title="${esc([name, meta, ...tags, date(x.updated_at)].join(" · "))}">${badge(m)}<span class="info"><strong>${esc(name)}</strong><small>${esc(meta)}</small></span>${tags.length ? `<span class="tag data">${tags.join(" · ")}</span>` : ""}${x.updated_at ? `<time class="time">${esc(x.updated_at.slice(0, 10))}</time>` : ""}</a>`;
}
function taskRow(j) {
  const t = j.spec,
    m = j.module,
    files = t.files || [],
    total = files.reduce((n, f) => n + f.size, 0),
    done = files.reduce((n, f) => n + f.received, 0);
  const pct =
    j.state === "uploading" && total > 0 && done >= 0 && done <= total
      ? Math.floor((done * 100) / total)
      : null;
  const name =
    t.metadata?.title ||
    t.metadata?.name ||
    t.target ||
    t.resources?.map((x) => x.id).join(", ") ||
    j.id;
  const op =
    j.kind === "export" ? "批量导出" : t.target ? addNames[m] : createNames[m];
  return `<a class="task" href="#/center?job=${e(j.id)}" title="${esc(name)}">${badge(m)}<span class="info"><strong>${esc(name)}</strong><small>${op}${pct === null ? "" : " · " + pct + "%"}</small>${pct === null ? "" : `<span class="track"><i style="width:${pct}%"></i></span>`}</span><span class="tag ${j.state === "review" ? "extra" : ["published", "ready"].includes(j.state) ? "data" : "paper"}">${jobLabels[j.state] || esc(j.state)}</span></a>`;
}
function loadDashboard() {
  if (!$("#finder")) return;
  const { signal } = shellController,
    q = get("q");
  const restore = history.state?.overviewScroll || 0;
  view.addEventListener(
    "click",
    (ev) => {
      if (ev.target.closest("a.row,a.task,.results a.all"))
        history.replaceState({ overviewScroll: window.scrollY }, "");
    },
    { signal },
  );
  $("#finder").onsubmit = (ev) => {
    ev.preventDefault();
    navigate(here({ q: $("#q").value.trim() }));
  };
  function block(selector, url, render, label) {
    const node = $(selector);
    async function load() {
      node.innerHTML = `<div class="pending">${label}加载中…</div>`;
      try {
        const data = await api(url, { signal });
        if (!signal.aborted) {
          node.innerHTML = render(data);
          if (restore && !view.querySelector(".pending:not(button)"))
            window.scrollTo(0, restore);
        }
      } catch {
        if (signal.aborted) return;
        node.innerHTML = `<button class="pending">${label}暂不可用 · 重试</button>`;
        node.firstChild.onclick = load;
      }
    }
    load();
  }
  const rows = (m, d) =>
    d.items.map((x) => resourceRow(m, x)).join("") || empty();
  for (const m of modules.filter(visibleModule)) {
    const r = resources[m],
      url = "/" + m + "/" + r.list;
    block(
      "#stat-" + m,
      "/modules/" + m + "/summary",
      (d) => {
        if (!Number.isInteger(d[r.list])) throw Error();
        return `<a class="entry" href="#/${m}">${badge(m)}<span class="kind">${labels[m]}<span>${r.en}</span><b>${num(d[r.list])}</b></span><span class="arrow">${icon("out")}</span></a>`;
      },
      labels[m],
    );
    if (q)
      block(
        "#hits-" + m,
        url + "?limit=3&q=" + e(q),
        (d) =>
          `<div class="titlebar"><strong>${labels[m]} · ${num(d.total)}</strong>${link(r.catalog + "?q=" + e(q), "查看全部 →", "all")}</div>${rows(m, d)}`,
        labels[m],
      );
    if ($("#rows").dataset.module === m)
      block(
        "#rows",
        url +
          "?limit=5" +
          (m === "polymer" ? "&formats=true&purpose=" + e(get("purpose")) : ""),
        (d) => rows(m, d),
        labels[m],
      );
  }
  block(
    "#tasks",
    "/jobs?mine=true&limit=3",
    (d) =>
      d.items
        .filter((j) => j.owner_id === state.user.id)
        .slice(0, 3)
        .map(taskRow)
        .join("") || empty("暂无传输任务"),
    "个人任务",
  );
}
