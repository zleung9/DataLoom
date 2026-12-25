const pubStates = {
  draft: "草稿",
  review: "待审核",
  published: "已发布",
  rejected: "已驳回",
  hidden: "已下架",
  failed: "发布失败",
  publishing: "发布中",
};
const postStates = {
  pending: "待复核",
  approved: "已通过",
  rejected: "未通过",
};
const operations = {
  submit: "申请发布",
  withdraw: "撤回",
  reject: "驳回",
  publish: "通过",
  autopublish: "自动发布",
  postapprove: "复核通过",
  postreject: "复核不通过",
  hide: "下架",
  restore: "恢复",
  edit: "修改草稿",
  cancel: "删除草稿",
  classify: "修改分类和标签",
  grant: "应用变更",
};
let collection,
  chosen = new Map(),
  scopeKey = "",
  excluded = new Set(),
  lastFailure;
const boxes = (x) =>
  '<input type="checkbox" aria-label="选择" data-pick="' +
  x.id +
  '" data-rev="' +
  x.revision +
  '" ' +
  (chosen.has(x.id) ? "checked" : "") +
  ">";
const button = (op, id = "", rev = "") =>
  '<button class="secondary" data-act="' +
  op +
  '" data-id="' +
  id +
  '" data-rev="' +
  rev +
  '">' +
  operations[op] +
  "</button>";
function setupSelection(url) {
  const parsed = new URL(url, location.origin);
  parsed.searchParams.delete("offset");
  parsed.searchParams.sort();
  const key = state.user.id + parsed.href;
  if (key !== scopeKey) {
    chosen.clear();
    excluded.clear();
    scopeKey = key;
    lastFailure = null;
  }
  collection = url;
}
function toolsRow(actions) {
  return (
    '<div class="chips bulk"><button data-choose="page">仅当前页</button><button data-choose="all">全部筛选结果</button><button data-choose="clear">清空</button><span id="chosen">已选 ' +
    chosen.size +
    " · 排除 " +
    excluded.size +
    "</span>" +
    actions +
    '</div><div id="outcome" role="status"></div>'
  );
}
const modPairs = (ms) => ms.map((m) => [m, labels[m]]);
async function usersPage() {
  const url = "/admin/users?" + params(),
    d = await api(url),
    ms = ["literature", "polymer", "bench"].filter(
      (m) => state.user.modules[m] === "admin",
    ),
    platform = state.user.role === "admin",
    roles = Object.entries(roleNames),
    states = [
      ["true", "启用"],
      ["false", "禁用"],
    ];
  setupSelection(url);
  const bulk =
    select(
      "field",
      "选择变更项",
      [
        ...modPairs(ms),
        ...(platform
          ? [
              ["active", "启用账户"],
              ["disable", "禁用账户"],
              ["reset", "恢复三库读写"],
            ]
          : []),
      ],
      "",
    ) +
    select("value", "选择权限", roles, "") +
    button("grant");
  function field(k, v, options, enabled) {
    return enabled
      ? '<select data-field="' +
          k +
          '" data-old="' +
          v +
          '" aria-label="' +
          (labels[k] || "账户状态") +
          '">' +
          opts(options, String(v)) +
          "</select>"
      : esc(options.find((o) => o[0] === String(v))?.[1] || v);
  }
  const clip = (x) =>
    '<span class="clip" title="' + esc(x) + '">' + esc(x) + "</span>";
  return (
    title("用户管理", "每行独立保存。批量修改只影响选中的账户和指定字段。") +
    filters(
      "用户名或邮箱",
      select("module", "模块", modPairs(ms)) +
        select("role", "全部权限", roles) +
        select("active", "账户状态", states),
    ) +
    toolsRow(bulk) +
    table(
      [
        "选择",
        "用户名",
        "邮箱",
        ...ms.map((m) => labels[m]),
        "账户状态",
        "操作",
      ],
      d.items.map((x) => [
        x.editable ? boxes(x) : "—",
        clip(x.username),
        clip(x.email),
        ...ms.map((m) => field(m, x.modules[m], roles, x.editable)),
        field("active", x.active, states, x.editable && platform),
        x.editable
          ? '<button class="primary" data-save="' +
            x.id +
            '" disabled>保存</button><span role="status"></span>'
          : "受保护",
      ]),
      "accounts",
    ) +
    pager(d)
  );
}
async function publicationPage() {
  const review = parts[0] === "review",
    m = parts[1],
    ms = modules.filter((x) =>
      review ? state.user.modules[x] === "admin" : visibleModule(x),
    ),
    status = get("state");
  if (review && get("tab") === "metadata") return metadataAdminPage();
  const url =
    "/publications?" +
    params({
      review,
      applications: m === "applications",
      module: m && m !== "applications" ? m : get("module"),
      state: status === "all" ? "" : status,
      post_review: review ? get("post_review") : "",
    });
  setupSelection(url);
  const d = await api(url);
  const nav = review
    ? metadataTabs()
    : tabs([
        ["mine", "全部"],
        ...ms.map((x) => [
          "mine/" + x,
          "我的" + (x === "literature" ? "文献" : labels[x]),
        ]),
        ["mine/applications", "我的发布申请"],
      ]);
  const search = filters(
    "搜索资源或编号",
    (!m || m === "applications"
      ? select("module", "全部模块", modPairs(ms))
      : "") +
      select(
        "state",
        "状态筛选",
        [["all", "全部状态"], ...Object.entries(pubStates)],
        status,
      ) +
      (review
        ? input("author", "上传人") +
          select("post_review", "事后审核", Object.entries(postStates)) +
          ["since", "until"]
            .map(
              (k, i) =>
                "<label>" +
                (i ? "至" : "从") +
                ' <input type="date" name="' +
                k +
                '" value="' +
                esc(get(k)) +
                '"></label>',
            )
            .join("")
        : ""),
  );
  const buttons = review
    ? [
        "publish",
        "reject",
        "postapprove",
        "postreject",
        "hide",
        "restore",
        "classify",
      ]
    : [];
  const rows = d.items.map((j) => {
    const s = j.state,
      t = j.spec,
      r = j.result,
      meta = t.metadata || {},
      name = meta.title || meta.name || t.target || j.id,
      literature = j.module === "literature" && !review,
      firstAuthor = Array.isArray(meta.authors)
        ? meta.authors[0] || ""
        : String(meta.authors || "")
            .split(/[,，;；]/)[0]
            .trim(),
      tag = (Array.isArray(meta.tags) ? meta.tags[0] : meta.tags) || meta.category || "",
      summary = [firstAuthor, meta.year, tag].filter(Boolean).join(" · "),
      editable = ["draft", "rejected"].includes(s),
      ops = review
        ? {
            review: ["publish", "reject", "classify"],
            published: [
              ...(t.target ? [] : ["hide"]),
              ...(j.post_review && j.post_review.status === "pending"
                ? ["postapprove", "postreject"]
                : []),
            ],
            hidden: ["restore"],
            failed: ["publish", "reject"],
            publishing: ["publish"],
            draft: ["classify", "edit", "cancel"],
            rejected: ["edit", "cancel"],
          }[s] || []
        : canUpload(j.module)
          ? editable
            ? ["edit", "cancel"]
            : []
          : [];
    const post = j.post_review;
    const postCell = post
      ? '<span class="post ' +
        post.status +
        '">' +
        (postStates[post.status] || esc(post.status)) +
        "</span>" +
        (post.reason ? "<p>" + esc(post.reason) + "</p>" : "")
      : "—";
    const files = t.files
      .map(
        (f) =>
          "<p>" +
          esc(f.path) +
          " · " +
          size(f.size) +
          " · " +
          (f.verified ? "已校验" : "待校验") +
          ' <button data-review="' +
          j.id +
          '" data-mod="' +
          j.module +
          '" data-object="' +
          f.file_id +
          '" data-name="' +
          esc(f.path.split("/").pop()) +
          '">下载核对</button><button data-preview-draft="' +
          j.id +
          '" data-mod="' +
          j.module +
          '" data-object="' +
          f.file_id +
          '" data-name="' +
          esc(f.path) +
          '">预览</button><br><code>' +
          esc(f.sha256) +
          "</code></p>",
      )
      .join("");
    const manifest =
      '<div class="manifest">' +
      (t.target
        ? "基于 " +
          esc(t.target) +
          " " +
          esc(t.base_version) +
          "，新增 " +
          t.files.length +
          " 个文件"
        : "首次提交 · " + t.files.length + " 个文件") +
      "<pre>" +
      esc(JSON.stringify(meta, null, 2)) +
      "</pre>" +
      files +
      (j.diff
        ? "<h4>文件变化</h4><pre>" +
          esc(JSON.stringify(j.diff, null, 2)) +
          "</pre>"
        : "") +
      (j.changes || [])
        .map(
          (x) =>
            "<p>R" +
            x.revision +
            " · " +
            date(x.stamp) +
            " · " +
            esc(operations[x.action] || "校验") +
            " " +
            esc(x.reason) +
            "</p>",
        )
        .join("") +
      "</div>";
    const detail = literature
      ? '<details class="lit-row" ' +
        (get("job") === j.id ? "open" : "") +
        "><summary><span class=\"lit-title\">" +
        esc(name) +
        "</span>" +
        (summary
          ? '<span class="lit-sub">' + esc(summary) + "</span>"
          : "") +
        "</summary>" +
        manifest +
        "</details>"
      : "<details " +
        (get("job") ? "open" : "") +
        '><summary>详情与校验</summary>' +
        manifest +
        "</details>";
    const edition =
      s === "published" && canUpload(j.module) && j.owner_id === state.user.id
        ? j.module === "literature"
          ? link(
              "center/literature?edition=1&target=" +
                e(r.resource_id) +
                "&base=" +
                e(r.version),
              "更新文献",
            )
          : j.module === "bench"
            ? link("center/bench", "新建独立版本")
            : ""
        : "";
    const links =
      s === "published"
        ? '<a href="' +
          esc(r.url) +
          '">正式版本</a> ' +
          (canUpload(j.module)
            ? link(
                "center/" +
                  j.module +
                  "?target=" +
                  e(r.resource_id) +
                  "&base=" +
                  e(r.version),
                addNames[j.module],
              )
            : "")
        : "";
    return [
      boxes(j),
      (literature ? detail : "<b>" + esc(name) + "</b>" + detail) +
        (j.error ? '<p class="danger">' + esc(j.error) + "</p>" : ""),
      labels[j.module],
      esc((r.version || "").slice(0, 12)) + " · R" + j.revision,
      esc(j.username),
      j.submitted_at ? date(j.submitted_at) : "—",
      '<span class="pub ' + s + '">' + pubStates[s] + "</span>",
      postCell,
      ops.map((o) => button(o, j.id, j.revision)).join(" ") +
        links +
        " " +
        edition +
        (editable && !review
          ? link(
              "center/" + j.module + "?replace=" + j.id + "&rev=" + j.revision,
              "替换文件",
            )
          : ""),
    ];
  });
  return (
    title(
      labels[parts[0]],
      review
        ? "默认列出待复核项。复核通过不改变资源；复核不通过会立即下架并打回作者草稿，原因对上传者可见。"
        : "校验通过后直接发布。管理员会在内容审核页做事后复核，不通过时资源下架并回到草稿。",
      link("center", "传输中心", "secondary"),
    ) +
    nav +
    search +
    toolsRow(buttons.map((o) => button(o)).join(" ")) +
    table(
      [
        "选择",
        "资源名称",
        "模块",
        "版本 / 修订",
        "上传人",
        "提交时间",
        "状态",
        "事后审核",
        "操作",
      ],
      rows,
      "publications" + (!review && parts[1] === "literature" ? " literature" : ""),
    ) +
    pager(d)
  );
}

function metadataTabs() {
  const audit = get("tab") === "metadata";
  return `<nav class="tabs">${link(
    "review",
    "内容审核",
    audit ? "" : "on",
  )}${link("review?tab=metadata", "题录联网识别", audit ? "on" : "")}</nav>`;
}

async function metadataAdminPage() {
  if (state.user.role !== "admin")
    return panel("需要平台管理员", "只有平台管理员可以查看和修改联网识别配置。");
  const [config, audit] = await Promise.all([
    api("/metadata/config"),
    api("/metadata/audit?" + params()),
  ]);
  const levelOptions = config.levels
    .map(
      (item) =>
        `<option value="${item.level}" ${item.level === config.level ? "selected" : ""}>L${item.level} · ${esc(item.name)}（发送：${esc(item.outbound)}）</option>`,
    )
    .join("");
  const source = (v) =>
    ({ doi: "DOI", arxiv: "arXiv", bibliographic: "书目", config: "配置" })[v] ||
    esc(v);
  return (
    title(
      "题录联网识别",
      "默认关闭。开启后由后台 Worker 异步查询 Crossref 或 arXiv，命中时用权威记录覆盖题录；失败不影响文献发布。",
      link("review", "返回内容审核", "secondary"),
    ) +
    metadataTabs() +
    panel(
      "当前配置",
      `<form data-meta-config><div class="meta-grid"><label>隐私级别<select name="level">${levelOptions}</select></label><label>联系邮箱<input name="mailto" maxlength="200" value="${esc(config.mailto)}" placeholder="noreply@dataloom.invalid"></label><label>匹配阈值<input name="threshold" type="number" min="0" max="1" step="0.01" value="${esc(config.threshold)}"></label></div><p class="meta">主机白名单：${config.hosts.map((h) => `<code>${esc(h)}</code>`).join("、")}。等级 L1 只发送 DOI 或 arXiv ID；L2 在无标识符时发送题目、第一作者姓氏和年份。审计只保存主机、查询类型、状态、耗时与 DOI 的 SHA-256，不保存题目与正文。</p><div class="chips"><button class="primary">保存并立即生效</button><span role="status" id="meta-config-status"></span></div></form>`,
    ) +
    panel(
      "最近 24 小时",
      `<p>出站请求 <strong>${num(config.outbound_24h)}</strong> 次。<span class="meta">缓存命中不计入出站，也不重复写审计；正结果缓存 30 天，未命中缓存 1 天。</span></p>`,
    ) +
    panel(
      "审计记录",
      (audit.items.length
        ? table(
            ["时间", "主机", "查询", "状态", "耗时", "DOI 摘要"],
            audit.items.map((row) => [
              date(row.stamp),
              esc(row.host),
              source(row.query_type),
              esc(row.status) +
                (row.detail ? `<div class="meta">${esc(row.detail)}</div>` : ""),
              row.duration_ms == null ? "—" : num(row.duration_ms) + " ms",
              row.query_hash
                ? `<code>${esc(String(row.query_hash).slice(0, 16))}…</code>`
                : "—",
            ]),
          ) + pager(audit)
        : empty("暂无出站记录。")) +
        '<p class="meta">审计不包含文献题目、作者列表或 PDF 内容。</p>',
    )
  );
}

app.addEventListener("submit", async (ev) => {
  const form = ev.target.closest("[data-meta-config]");
  if (!form) return;
  ev.preventDefault();
  const button = form.querySelector("button.primary"),
    status = form.querySelector("[role=status]"),
    body = {
      level: +form.elements.level.value,
      mailto: form.elements.mailto.value.trim(),
      threshold: +form.elements.threshold.value,
    };
  button.disabled = true;
  status.textContent = "正在保存…";
  try {
    const saved = await api("/metadata/config", json(body, "PATCH"));
    status.textContent =
      "已保存，当前 L" + saved.level + "，下一次识别立即按新配置执行。";
    toast("联网识别配置已更新");
  } catch (err) {
    status.textContent = "";
    toast(err.message);
  } finally {
    button.disabled = false;
  }
});
function countChosen() {
  const n = $("#chosen");
  if (n) n.textContent = "已选 " + chosen.size + " · 排除 " + excluded.size;
  document
    .querySelectorAll("[data-pick]")
    .forEach((x) => (x.checked = chosen.has(x.dataset.pick)));
}
app.addEventListener("change", (ev) => {
  const el = ev.target;
  if (el.dataset.pick) {
    const id = el.dataset.pick;
    if (el.checked) {
      chosen.set(id, +el.dataset.rev);
      excluded.delete(id);
    } else {
      chosen.delete(id);
      excluded.add(id);
    }
    countChosen();
  }
  if (el.dataset.field) {
    const tr = el.closest("tr");
    tr.querySelector("[data-save]").disabled = ![
      ...tr.querySelectorAll("select"),
    ].some((x) => x.value !== x.dataset.old);
    tr.querySelector("[role=status]").textContent = "";
  }
});
async function saveAccount(btn) {
  const tr = btn.closest("tr"),
    box = tr.querySelector("[data-pick]"),
    out = tr.querySelector("[role=status]"),
    fields = [...tr.querySelectorAll("select")],
    body = { revision: +box.dataset.rev, modules: {} };
  for (const el of fields) {
    el.disabled = true;
    if (el.value === el.dataset.old) continue;
    if (el.dataset.field === "active") body.active = el.value === "true";
    else body.modules[el.dataset.field] = el.value;
  }
  btn.disabled = true;
  out.textContent = "保存中";
  try {
    const r = await api(
      "/admin/users/" + btn.dataset.save,
      json(body, "PATCH"),
    );
    box.dataset.rev = r.revision;
    fields.forEach((el) => (el.dataset.old = el.value));
    if (box.checked) chosen.set(box.dataset.pick, r.revision);
    out.textContent = "已保存";
  } catch (err) {
    btn.disabled = false;
    out.textContent =
      err.message +
      " · 上次读取 " +
      fields
        .map(
          (el) =>
            roleNames[el.dataset.old] ||
            (el.dataset.old === "true" ? "启用" : "禁用"),
        )
        .join(" / ");
  } finally {
    fields.forEach((x) => (x.disabled = false));
  }
}
async function executeCommand(cmd) {
  const out = $("#outcome");
  out.textContent = "处理中…";
  let r = await api("/actions", json(cmd));
  while (!r.done) {
    out.textContent =
      "批次 " + r.id + " · 已处理 " + r.results.length + "/" + cmd.items.length;
    await new Promise((ok) => setTimeout(ok, 1500));
    r = await api("/actions/" + r.id);
  }
  const bad = r.results.filter((x) => x.status === "failed"),
    skip = r.results.filter((x) => x.status === "skipped"),
    ok = r.results.length - bad.length - skip.length;
  chosen.clear();
  excluded.clear();
  if (!out.isConnected) return;
  await renderPage();
  const box = $("#outcome");
  if (!box) return;
  lastFailure = bad.length
    ? { ...cmd, items: bad.map(({ id, revision }) => ({ id, revision })) }
    : null;
  box.innerHTML =
    "<strong>成功 " +
    ok +
    " · 跳过 " +
    skip.length +
    " · 失败 " +
    bad.length +
    "</strong>　批次 " +
    r.id +
    (bad.length ? " <button data-retry-items>仅重试失败项</button>" : "") +
    [...bad, ...skip]
      .map((x) => "<p>" + esc(x.id) + " · " + esc(x.reason) + "</p>")
      .join("");
  if (ok && cmd.action === "postreject") toast("已下架并打回作者草稿");
}
app.addEventListener("click", async (ev) => {
  const b = ev.target.closest(
    "[data-act],[data-save],[data-choose],[data-retry-items],[data-preview-draft]",
  );
  if (!b || b.disabled) return;
  if (b.dataset.save) return saveAccount(b);
  b.disabled = true;
  try {
    const {
      act: action,
      id,
      rev,
      choose,
      previewDraft,
      mod,
      object,
      name,
    } = b.dataset;
    if (previewDraft) {
      await authorized(mod + ":download", async (k) => {
        const res = await api(
          "/uploads/" + previewDraft + "/files/" + object,
          {},
          k,
          true,
        );
        const dlg = document.createElement("dialog");
        dlg.innerHTML = "<button>关闭</button><pre></pre>";
        document.body.append(dlg);
        dlg.querySelector("button").onclick = () => dlg.close();
        const blob = await res.blob(),
          ext = name.split(".").pop().toLowerCase(),
          type = {
            pdf: "application/pdf",
            png: "image/png",
            jpg: "image/jpeg",
            jpeg: "image/jpeg",
          }[ext];
        let url;
        if (type) {
          const frame = document.createElement("iframe");
          url = URL.createObjectURL(blob.slice(0, blob.size, type));
          frame.src = url;
          frame.style = "width:75vw;height:70vh";
          dlg.append(frame);
        } else
          dlg.querySelector("pre").textContent = await blob
            .slice(0, 64000)
            .text();
        dlg.onclose = () => {
          if (url) URL.revokeObjectURL(url);
          dlg.remove();
        };
        dlg.showModal();
      });
      return;
    }
    if (choose) {
      chosen.clear();
      excluded.clear();
      if (choose === "all")
        for (const x of await api(collection + "&targets=true"))
          chosen.set(x.id, x.revision);
      if (choose === "page")
        document
          .querySelectorAll("[data-pick]")
          .forEach((x) => chosen.set(x.dataset.pick, +x.dataset.rev));
      countChosen();
      return;
    }
    if (b.hasAttribute("data-retry-items"))
      return await executeCommand(lastFailure);
    const items = id
        ? [{ id, revision: +rev }]
        : [...chosen].map(([id, revision]) => ({ id, revision })),
      cmd = { action, items };
    if (!items.length) throw Error("请先选择目标");
    let label = operations[action];
    if (action === "grant") {
      const field = $("[name=field]").value,
        v = $("[name=value]").value;
      if (!field || (modules.includes(field) && !v))
        throw Error("请选择变更项和权限");
      if (field === "reset")
        cmd.modules = Object.fromEntries(
          modules.map((m) => [m, "contributor"]),
        );
      else if (modules.includes(field)) cmd.modules = { [field]: v };
      else cmd.active = field === "active";
      label = labels[field]
        ? labels[field] + "改为" + roleNames[v]
        : $("[name=field]").selectedOptions[0].textContent;
    }
    if (["reject", "hide", "postreject"].includes(action)) {
      cmd.reason = prompt("请填写具体原因（作者可见）");
      if (!cmd.reason) return;
    }
    if (action === "edit" || action === "classify") {
      cmd.metadata = await editPublication(
        id ? JSON.parse(b.closest("tr").querySelector("pre").textContent) : {},
        action === "classify",
      );
      if (!cmd.metadata) return;
    }
    if (
      confirm(
        "确认" +
          label +
          " " +
          items.length +
          " 项？" +
          (id ? "" : " 已排除 " + excluded.size + " 项"),
      )
    )
      await executeCommand(cmd);
  } catch (err) {
    toast(err.message);
  } finally {
    b.disabled = false;
  }
});
function editPublication(meta, classification) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog"),
      titles = {
        title: "文献题名",
        authors: "作者",
        name: "资源名称",
        abstract: "摘要",
        category: "分类",
        tags: "标签",
        year: "年份",
        venue: "期刊",
        description: "说明",
        message: "版本说明",
        purposes: "训练用途",
        dataset_id: "题库标识",
        version: "题库版本",
        metric: "评分规则",
        source: "来源",
        doi: "DOI",
        slug: "目录短名",
      };
    const data = classification
      ? { category: meta.category || "", tags: meta.tags || [] }
      : { ...meta };
    if (!classification && data.title)
      for (const k of [
        "authors",
        "doi",
        "year",
        "venue",
        "category",
        "abstract",
      ])
        data[k] ??= k === "authors" ? [] : "";
    if (!classification && data.name && data.category) data.tags ??= [];
    if (!Object.keys(data).length) {
      toast("此追加项沿用原资源信息，请替换文件");
      resolve(null);
      return;
    }
    const keys = Object.keys(data).filter((k) => Object.hasOwn(titles, k));
    dlg.innerHTML =
      '<form method="dialog" class="desk"><h2>' +
      (classification ? "修改分类和标签" : "修改草稿") +
      "</h2>" +
      keys
        .map(
          (k, i) =>
            "<label>" +
            titles[k] +
            (Array.isArray(data[k]) ? "（以逗号分隔）" : "") +
            '<textarea rows="' +
            (["abstract", "description"].includes(k) ? 5 : 1) +
            '" name="f' +
            i +
            '">' +
            esc(data[k]) +
            "</textarea></label>",
        )
        .join("") +
      '<div class="chips"><button value="cancel">取消</button><button class="primary" value="save">确认修改</button></div></form>';
    document.body.append(dlg);
    dlg.onclose = () => {
      const values = new FormData(dlg.querySelector("form"));
      dlg.remove();
      if (dlg.returnValue !== "save") return resolve(null);
      const out = classification ? {} : { ...meta };
      keys.forEach((k, i) => {
        const v = values.get("f" + i).trim();
        if (!classification || v !== String(data[k]))
          out[k] = Array.isArray(data[k])
            ? v
                .split(/[,，]/)
                .map((x) => x.trim())
                .filter(Boolean)
            : v;
      });
      resolve(out);
    };
    dlg.showModal();
  });
}
