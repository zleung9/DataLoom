/* Transfer desk. The host owns navigation, login and temporary key revocation. */
const createNames = {
  bench: "导入评测集",
  polymer: "创建数据集",
  literature: "上传文献",
};
const addNames = {
  bench: "提交正式成绩审核",
  polymer: "上传新版本",
  literature: "补充附件",
};
const jobLabels = {
  uploading: "上传中",
  uploaded: "待校验",
  invalid: "校验失败",
  draft: "草稿",
  hidden: "已下架",
  review: "待审核",
  publishing: "发布中",
  published: "已发布",
  failed: "处理失败",
  cancelled: "已取消",
  rejected: "已驳回",
  queued: "正在打包",
  ready: "可下载",
  expired: "已清理",
};
const literatureDropped = new WeakMap();
const isPDF = (f) => /\.pdf$/i.test(f.name || "");
function literatureUploadFiles(form, m) {
  if (m !== "literature" || get("target")) return selectedFiles(form);
  return [...(literatureDropped.get(form) || []), ...selectedFiles(form)];
}
function droppedList(form) {
  const box = form.querySelector("[data-drop-list]"),
    files = literatureUploadFiles(form, "literature"),
    pdfs = files.filter(isPDF);
  if (!box) return;
  box.textContent = files.length
    ? "待上传 " + pdfs.length + " 篇 PDF · " +
      files.map((f) => f.name).join("、")
    : "尚未选择文件";
}
function savedLabel(j) {
  return j.state === "published" ? "已入库" : "已入库，等待发布审核";
}
function jobLinks(m, id = "", version = "") {
  const args = new URLSearchParams({ target: id, base: version });
  const create =
    canUpload(m) && !(m === "bench" && id && !version)
      ? link(
          "center/" + m + "?" + args,
          id ? addNames[m] : createNames[m],
          "secondary",
        )
      : "";
  return `<div class="chips">${create}${id ? link("center/export/" + m + "?" + args, "打包下载", "secondary") : link("center/export/" + m, "批量导出", "secondary")}${link("center", "传输中心")}</div>`;
}
function jobAction(j, act, label) {
  return `<button class="secondary" data-job="${j.id}" data-module="${j.module}" data-op="${act}">${label}</button>`;
}
function jobCard(j) {
  const { module: m, id, state: s, spec: t, result: r } = j,
    own = j.owner_id === state.user.id;
  const files = t.files || [],
    total = files.reduce((n, f) => n + f.size, 0),
    done = files.reduce((n, f) => n + f.received, 0);
  const info = t.metadata || {},
    name =
      info.title ||
      info.name ||
      t.target ||
      t.resources?.map((x) => x.id).join(", ") ||
      id;
  const actions = [];
  if (j.kind === "upload") {
    if (own && s === "uploading")
      actions.push(
        link("center/" + m + "?resume=" + id, "继续上传", "secondary"),
      );
    if (own && ["invalid", "uploaded"].includes(s))
      actions.push(jobAction(j, "validate", "重新校验"));
    if (own && ["uploading", "invalid", "uploaded"].includes(s))
      actions.push(jobAction(j, "cancel", "取消任务"));
    if (
      ["review", "published", "draft", "rejected", "hidden", "failed"].includes(
        s,
      )
    )
      actions.push(
        link(
          (own ? "mine" : "review") + "?job=" + id + "&state=" + s,
          s === "draft" ? "查看草稿" : "查看资源进度",
          "secondary",
        ),
      );
    if (r.url)
      actions.push(`<a class="primary" href="${esc(r.url)}">查看资源</a>`);
  } else if (s === "ready") actions.push(jobAction(j, "zip", "下载 ZIP"));
  else if (s === "failed") actions.push(jobAction(j, "retry", "重试导出"));
  return [
    `<strong>${labels[m]} · ${j.kind === "export" ? "导出" : t.target ? addNames[m] : createNames[m]}</strong><p>${esc(name)}</p><small>${date(j.created_at)}</small>`,
    `<strong>${jobLabels[s] || esc(s)}</strong>${files.length ? `<progress max="${total}" value="${done}"></progress>${size(done)} / ${size(total)} · ${files.length} 文件` : r.size ? " · " + size(r.size) : ""}<p role="status">${esc(j.error)}</p>`,
    `<details><summary>清单与校验</summary><p>提交人 ${esc(j.owner_id)}</p><pre>${esc(JSON.stringify(t.metadata || t.resources, null, 2))}</pre>${files.map((f) => `<p>${esc(f.path)} · ${size(f.received)} / ${size(f.size)}<br><code>${esc(f.sha256)}</code> ${f.verified ? "已校验" : ""} ${s === "review" && state.user.modules[m] === "admin" ? `<button data-review="${id}" data-object="${f.file_id}" data-mod="${m}" data-name="${esc(f.path.split("/").pop())}">下载核对</button>` : ""}</p>`).join("")}${r.sha256 ? esc(r.sha256) : ""}</details>${link("transfers?q=" + id, "审计记录")}<br><code>${id}</code>`,
    `<div class="chips">${actions.join("")}</div>`,
  ];
}
async function center() {
  const [, mode, sub] = parts;
  if (!mode) {
    const d = await api(
      "/jobs?" + new URLSearchParams({ offset: offset(), job_id: get("job") }),
    );
    return (
      title(
        "传输中心",
        "校验完成后保存为私人草稿，请在我的资源中申请发布。导出包保留 24 小时。",
        link("transfers", "传输记录", "secondary"),
      ) +
      `<div class="cards">${modules
        .filter(visibleModule)
        .map(
          (m) =>
            `<article class="module-card"><h3>${labels[m]}</h3>${jobLinks(m)}${canUpload(m) ? "" : "需要模块读写权限"}</article>`,
        )
        .join("")}</div>` +
      panel(
        get("job") ? "任务详情" : "我的任务与模块审核",
        `<div class="chips">${get("job") ? link("center", "全部任务") : ""}<button id="retry" class="secondary">刷新任务</button>${modules.some(canUpload) ? link("center/batch", "批量导入", "secondary") : ""}${link("keys", "管理 API Key")} <a href="/docs">API 文档</a></div>` +
          (d.items.length
            ? table(
                ["资源", "状态与进度", "任务详情", "操作"],
                d.items.map(jobCard),
              )
            : empty("暂时没有任务")) +
          (offset()
            ? link(here({ offset: Math.max(0, offset() - 20) }), "上一页")
            : "") +
          (d.more ? link(here({ offset: offset() + 20 }), "下一页") : ""),
      )
    );
  }
  if (mode === "batch")
    return (
      link("center", "← 传输中心") +
      title(
        "批量导入",
        "选择 upload.json 以及清单中的文件，或选择包含清单的目录。每项独立校验和审核。",
      ) +
      panel(
        "导入清单",
        `<form class="desk" data-desk="batch"><a href="/static/upload.json" download>下载批量清单模板</a><label>清单与文件<input type="file" name="files" multiple></label><label>或选择文件夹<input type="file" name="folder" webkitdirectory multiple></label><progress hidden></progress><output role="status"></output><div class="chips"><button class="primary">按清单上传</button><button type="button" class="secondary" data-pause hidden>暂停</button></div></form>` +
          note,
      )
    );
  const exporting = mode === "export",
    m = exporting ? sub : mode;
  if (!modules.includes(m) || !visibleModule(m))
    return empty("当前模块无访问权限");
  const back = link("center", "← 传输中心"),
    id = get("edition") ? "" : get("target"),
    v = get("base"),
    resume = get("resume");
  if (exporting)
    return (
      back +
      title(
        labels[m] + " · 打包下载",
        "每行输入一个资源编号，版本用空格分隔。可从详情页直接进入。",
      ) +
      panel(
        "导出范围",
        `<form class="desk" data-desk="export" data-mod="${m}"><label>资源清单<textarea name="resources" required rows="5">${esc((id + " " + v).trim())}</textarea></label>${m === "literature" ? '<label><input type="checkbox" name="pdf" checked> 包含 PDF 原文</label>' : m === "bench" ? '<label><input type="checkbox" name="scores"> 包含已发布的评测结果</label>' : "请逐行指定数据集 ID 和版本"}<button class="primary">创建导出任务</button><output></output></form>` +
          note,
      )
    );
  if (!canUpload(m)) return back + empty("请联系管理员设置模块读写权限");
  const field = (key, label, required = false) =>
    `<label>${label}<input name="${key}" ${required ? "required" : ""}></label>`;
  const currentTags =
    m === "polymer" && id && !resume
      ? (await api("/polymer/datasets/" + e(id))).tags || []
      : [];
  const purposeFields = `<fieldset><legend>训练用途与数据形态（可多选）</legend><div class="chips">${purposes.map((t) => `<label><input type="checkbox" name="purpose" ${currentTags.includes(t) ? "checked" : ""} value="${t}">${t}</label>`).join("")}</div></fieldset>`;
  const prev =
    resume || get("replace")
      ? await api("/uploads/" + (resume || get("replace")))
      : null;
  let literatureTags = [];
  if (m === "literature" && !id && !prev) {
    try {
      literatureTags = (await api("/literature/tags")).items || [];
    } catch {
      literatureTags = [];
    }
  }
  const tagSelect =
    m === "literature" && !id
      ? `<label>归类标签（必选）<select name="tags" required><option value="">请选择归类标签</option>${literatureTags.map((t) => `<option value="${esc(t.name)}">${esc(t.name)}</option>`).join("")}</select></label>${
          literatureTags.length
            ? ""
            : '<p class="meta">暂无可用标签，请联系平台管理员维护归类标签。</p>'
        }`
      : "";
  const literatureFields = `<label class="dropzone" data-drop="literature"><strong>拖入 PDF 文件</strong><span>松手进入待上传列表；也可点击此处选择；一次可拖入多篇，逐篇独立入库。</span><small data-drop-list role="status">尚未选择文件</small><input type="file" name="files" multiple accept=".pdf,.md,.png,.jpg,.jpeg" hidden></label><p class="meta">题录在上传后从 PDF 自动识别（内置信息 → XMP → 字号版式 → DOI → 文件名）。识别失败时用文件名兜底，不阻断上传。</p><details class="literature-manual"><summary>手工覆盖题录（可选）</summary><p class="meta">留空即采用自动识别结果；手工填写的内容优先。</p>${field("title", "论文题目")}${field("doi", "DOI")}${field("authors", "作者，用逗号分隔")}${field("year", "年份")}${field("venue", "期刊")}${field("abstract", "摘要")}</details>${tagSelect}`;
  const fields = {
    literature: literatureFields,
    polymer:
      field("name", "数据集名称", true) +
      field("slug", "目录短名（可选）") +
      field("category", "分类", true) +
      field("tags", "研究标签，用逗号分隔") +
      purposeFields +
      '<label>数据说明<textarea name="description" required></textarea></label>',
    bench:
      field("dataset_id", "评测集标识", true) +
      field("name", "评测集名称", true) +
      field("edition", "版本", true) +
      field("metric", "评分规则", true) +
      field("description", "来源与说明"),
  };
  const help = {
    literature: id
      ? "只追加 Markdown 或图片，不替换已有文件。"
      : "拖入一份或多份 PDF；题录自动识别，归类标签必选。单篇可附带 Markdown 和 PNG、JPEG。",
    polymer:
      "支持 CSV、TSV、JSON、JSONL、Parquet、XYZ、TXT、MD。新版本追加文件，同名路径不会被覆盖。",
    bench: id
      ? "请上传 results.jsonl，审核后向模块用户公开。个人试答请进入具体题目提交。"
      : "请上传 questions.jsonl 和引用的 PNG、JPEG。题库发布后可另行提交成绩。",
  };
  const folder =
    m === "literature" && !id && !prev
      ? '<input type="file" name="folder" webkitdirectory multiple hidden>'
      : '<label>或选择文件夹（保留内部目录）<input type="file" name="folder" webkitdirectory multiple></label>';
  return (
    back +
    title(
      get("replace")
        ? "替换草稿文件"
        : resume
          ? "继续上传"
          : id
            ? addNames[m]
            : createNames[m],
      get("replace")
        ? "请选择整套新文件。校验成功后替换原草稿，沿用原元数据。"
        : prev
          ? "重新选择原文件或目录，按摘要匹配后自动续传。"
          : help[m],
    ) +
    panel(
      id ? esc(id + "  " + v) : "资源与文件",
      `<form class="desk" data-desk="upload" data-mod="${m}">
 ${prev ? prev.spec.files.map((f) => esc(f.path) + " " + size(f.received) + " / " + size(f.size)).join("<br>") : (id ? (m === "polymer" ? purposeFields : "") : fields[m]) + (m === "polymer" ? field("message", "版本说明") : "")}
 ${m === "bench" ? `<a href="/static/${id ? "results" : "questions"}.jsonl" download>下载 JSONL 示例</a>` : ""}
 ${m === "literature" && !id && !prev ? "" : '<label>选择文件（可多选）<input type="file" name="files" multiple></label>'}
 ${folder}
 <progress hidden></progress><output role="status"></output><div class="chips"><button class="primary">上传并校验</button><button type="button" class="secondary" data-pause hidden>暂停</button></div></form>` +
        note,
    )
  );
}
function localName(f) {
  return (
    f.webkitRelativePath
      ? f.webkitRelativePath.split("/").slice(1).join("/")
      : f.name
  ).normalize("NFC");
}
async function submitBatch(form, out) {
  const selected = selectedFiles(form),
    lookup = new Map(selected.map((f) => [localName(f), f]));
  if (lookup.size !== selected.length || !lookup.has("upload.json"))
    throw Error("需要唯一的 upload.json 和相对路径");
  const entries = JSON.parse(await lookup.get("upload.json").text());
  if (!Array.isArray(entries) || !entries.length || entries.length > 50)
    throw Error("批量清单需包含 1 至 50 项");
  const plan = entries.map((entry) => {
    if (!modules.includes(entry.module) || !canUpload(entry.module))
      throw Error("清单模块有误或未获上传权限");
    const files = [];
    for (const p of entry.paths) {
      if (lookup.has(p)) files.push([p.split("/").pop(), lookup.get(p)]);
      else {
        const prefix = p.replace(/\\?\/$/, "") + "/";
        const group = [...lookup].filter(([n]) => n.startsWith(prefix));
        if (!group.length) throw Error("缺少 " + p);
        for (const [name, f] of group)
          files.push([name.slice(prefix.length), f]);
      }
    }
    return { entry, files };
  });
  if (
    !confirm(
      "将以下文件分批保存为草稿，已完成的任务独立保留。\n" +
        plan
          .map((x) => x.entry.module + " · " + x.entry.paths.join(", "))
          .join("\n"),
    )
  )
    return false;
  for (const [index, item] of plan.entries()) {
    try {
      await deskUpload(form, item.entry.module, [], out, item);
    } catch (err) {
      throw Error("第 " + (index + 1) + " 项 · " + err.message);
    }
  }
  return true;
}
async function deskUpload(form, m, fd, out, batch = null) {
  const bar = form.querySelector("progress"),
    pause = form.querySelector("[data-pause]"),
    part = 4 * 1024 ** 2;
  let paused = false;
  pause.hidden = false;
  pause.onclick = () => (paused = true);
  const check = () => {
    if (paused || !form.isConnected) throw Error("已暂停，可在传输中心继续");
  };
  const resume = get("resume"),
    target = get("target"),
    base_version = get("base");
  let task = resume ? await api("/uploads/" + resume) : null;
  const picked = new Map(),
    files = [];
  for (const [path, f] of batch?.files ||
    literatureUploadFiles(form, m).map((f) => [localName(f), f])) {
    if (picked.has(path) || !f.size) throw Error("文件为空或同名 · " + path);
    picked.set(path, f);
    out.textContent = "计算 SHA-256 · " + path;
    const h = sha256.create();
    for (let i = 0; i < f.size; i += part) {
      check();
      h.update(await f.slice(i, i + part).arrayBuffer());
    }
    files.push({ path, size: f.size, sha256: h.hex() });
  }
  if (!files.length) throw Error("请选择文件或目录");
  const metadata = {};
  for (const [k, v] of fd)
    if (typeof v === "string" && v.trim())
      metadata[k === "edition" ? "version" : k] = ["tags", "authors"].includes(
        k,
      )
        ? v
            .split(/[,，]/)
            .map((x) => x.trim())
            .filter(Boolean)
        : v.trim();
  if (m === "polymer" && !batch && !resume) {
    if (target) metadata.purposes = fd.getAll("purpose");
    else
      metadata.tags = [
        ...new Set([...(metadata.tags || []), ...fd.getAll("purpose")]),
      ];
    delete metadata.purpose;
  }
  const scope = m + ":upload";
  if (!task)
    task = await authorized(scope, (k) =>
      api(
        "/uploads",
        json({
          module: m,
          edition: !!get("edition"),
          replaces: get("replace"),
          prior_revision: Number(get("rev")),
          metadata: batch?.entry.metadata || metadata,
          files,
          target: batch?.entry.target || target,
          base_version: batch?.entry.base_version || base_version,
        }),
        k,
      ),
    );
  const base = "/uploads/" + task.id;
  const list = task.spec.files;
  bar.hidden = false;
  bar.max = list.reduce((n, x) => n + x.size, 0);
  bar.value = list.reduce((n, x) => n + x.received, 0);
  await authorized(scope, async (k) => {
    for (const x of list) {
      if (x.received === x.size) continue;
      if (!files.some((f) => f.path === x.path && f.sha256 === x.sha256))
        throw Error("请重新选择原文件 · " + x.path);
      const f = picked.get(x.path);
      while (x.received < x.size) {
        check();
        out.textContent =
          x.path + " · " + size(bar.value) + " / " + size(bar.max);
        const body = await f.slice(x.received, x.received + part).arrayBuffer();
        const send = (key) =>
          api(
            base + "/files/" + x.file_id,
            {
              method: "PATCH",
              headers: {
                "Upload-Offset": String(x.received),
                "X-Chunk-SHA256": sha256(body),
                "Content-Type": "application/octet-stream",
              },
              body,
            },
            key,
          );
        let reply;
        try {
          reply = await send(k);
        } catch {
          check();
          reply = await authorized(scope, send);
        }
        bar.value += reply.received - x.received;
        x.received = reply.received;
      }
    }
  });
  out.textContent = "文件已接收，正在校验…";
  return authorized(scope, (k) =>
    api(base + "/validate", { method: "POST" }, k),
  );
}
function dropZone(ev) {
  return ev.target.closest?.("[data-drop=literature]") || null;
}
app.addEventListener("dragover", (ev) => {
  const zone = dropZone(ev);
  if (!zone) return;
  ev.preventDefault();
  zone.classList.add("drag-over");
});
app.addEventListener("dragleave", (ev) => {
  const zone = dropZone(ev);
  if (zone && !zone.contains(ev.relatedTarget)) zone.classList.remove("drag-over");
});
app.addEventListener("drop", (ev) => {
  const zone = dropZone(ev);
  if (!zone) return;
  ev.preventDefault();
  zone.classList.remove("drag-over");
  const form = zone.closest("form"),
    incoming = [...(ev.dataTransfer?.files || [])];
  if (!incoming.some(isPDF)) {
    toast("请拖入 PDF 文件");
    return;
  }
  literatureDropped.set(form, [...(literatureDropped.get(form) || []), ...incoming]);
  droppedList(form);
  const out = form.querySelector("output");
  if (out)
    out.textContent =
      "已加入待上传列表 · " +
      incoming.filter(isPDF).length +
      " 篇 PDF、" +
      incoming.filter((f) => !isPDF(f)).length +
      " 个附件";
});
app.addEventListener("change", (ev) => {
  const zone = ev.target.closest?.("[data-drop=literature]");
  if (zone && ev.target.type === "file") droppedList(zone.closest("form"));
});
app.addEventListener("submit", async (ev) => {
  const form = ev.target;
  if (!form.dataset.desk) return;
  ev.preventDefault();
  const m = form.dataset.mod,
    fd = new FormData(form),
    out = form.querySelector("output"),
    btn = form.querySelector("button");
  btn.disabled = true;
  try {
    if (form.dataset.desk === "batch") {
      if (!(await submitBatch(form, out))) {
        btn.disabled = false;
        return;
      }
    } else if (form.dataset.desk === "upload") {
      if (
        m === "literature" &&
        !get("target") &&
        !get("resume") &&
        !get("replace")
      ) {
        const chosen = literatureUploadFiles(form, m),
          pdfs = chosen.filter(isPDF);
        if (!pdfs.length) throw Error("请拖入或选择至少一份 PDF");
        if (!fd.get("tags")) throw Error("请选择归类标签");
        const extras = chosen.filter((f) => !isPDF(f));
        if (pdfs.length > 1 && extras.length)
          throw Error(
            "一次上传多篇 PDF 时不附带其他文件；请先上传 PDF，再到“更新文献”补充附件",
          );
        const jobs = pdfs.map((pdf) => ({
          files:
            pdfs.length === 1 && extras.length
              ? chosen.map((f) => [localName(f), f])
              : [[localName(pdf), pdf]],
          entry: {},
        }));
        const results = [];
        for (const [index, item] of jobs.entries()) {
          out.textContent =
            "正在上传第 " +
            (index + 1) +
            " / " +
            jobs.length +
            " 篇 · " +
            pdfs[index].name;
          try {
            results.push({
              name: pdfs[index].name,
              ok: true,
              job: await deskUpload(form, m, fd, out, item),
            });
          } catch (err) {
            results.push({ name: pdfs[index].name, ok: false, error: err.message });
          }
        }
        out.innerHTML =
          "<strong>逐篇结果</strong>" +
          results
            .map(
              (r) =>
                '<p class="' +
                (r.ok ? "" : "danger") +
                '">' +
                esc(r.name) +
                " · " +
                (r.ok
                  ? esc(savedLabel(r.job)) +
                    " · " +
                    link("mine?job=" + r.job.id, "查看")
                  : esc("失败：" + r.error)) +
                "</p>",
            )
            .join("");
        const failed = chosen.filter((f) =>
          results.some((r) => !r.ok && r.name === f.name),
        );
        literatureDropped.set(form, failed);
        if (form.elements.files) form.elements.files.value = "";
        droppedList(form);
        const okCount = results.filter((r) => r.ok).length;
        const pending = results.filter(
          (r) => r.ok && r.job.state !== "published",
        ).length;
        toast(
          okCount === pdfs.length
            ? (pending ? "已入库，等待发布审核 · " : "已入库 · ") +
                okCount +
                " 篇"
            : "已入库 " + okCount + " 篇，失败 " + (pdfs.length - okCount) + " 篇",
        );
        btn.disabled = failed.length > 0;
        if (!failed.length) navigate("mine");
        return;
      }
      const j = await deskUpload(form, m, fd, out);
      toast(
        j.state === "published"
          ? m === "literature"
            ? savedLabel(j)
            : "已发布"
          : m === "literature"
            ? savedLabel(j)
            : "已保存为私人草稿",
      );
      navigate("mine?job=" + j.id);
      return;
    } else {
      const resources = fd
        .get("resources")
        .trim()
        .split(/\n+/)
        .map((line) => {
          const [id, version = ""] = line.trim().split(/\s+/);
          return { id, version };
        });
      await authorized(m + ":download", (k) =>
        api(
          "/exports",
          json({
            module: m,
            resources,
            include_pdf: fd.has("pdf"),
            include_results: fd.has("scores"),
          }),
          k,
        ),
      );
    }
    if (form.isConnected)
      navigate(form.dataset.desk === "batch" ? "mine" : "center");
  } catch (err) {
    out.textContent = err.message + " · 可回传输中心查看任务";
    btn.disabled = false;
  } finally {
    const p = form.querySelector("[data-pause]");
    if (p) p.hidden = true;
  }
});
app.addEventListener("click", async (ev) => {
  const review = ev.target.closest("[data-review]");
  if (review) {
    const { review: id, object, mod, name } = review.dataset;
    review.disabled = true;
    try {
      await authorized(mod + ":download", async (k) => {
        const res = await api(
          "/uploads/" + id + "/files/" + object,
          {},
          k,
          true,
        );
        await saveBlob(res, name);
      });
    } catch (err) {
      toast(err.message);
    } finally {
      review.disabled = false;
    }
    return;
  }
  const btn = ev.target.closest("[data-job]");
  if (!btn) return;
  const { module: m, job: id, op } = btn.dataset;
  btn.disabled = true;
  try {
    if (op === "zip") {
      await authorized(m + ":download", async (k) => {
        const res = await api("/downloads/" + id, {}, k, true);
        await saveBlob(res, m + "-" + id + ".zip");
      });
    } else if (op === "retry") {
      const prev = await api("/exports/" + id);
      await authorized(m + ":download", (k) =>
        api("/exports", json(prev.spec), k),
      );
      await renderPage();
    } else {
      if (op !== "validate" && !confirm(btn.textContent + " · " + id + "？"))
        return;
      const outcome = await authorized(m + ":upload", (k) =>
        api("/uploads/" + id + "/" + op, { method: "POST" }, k),
      );
      if (outcome.state === "published")
        toast(
          (m === "literature" ? "已入库" : "已发布") +
            " · " +
            outcome.result.resource_id,
        );
      await renderPage();
    }
  } catch (err) {
    toast(err.message);
    await renderPage();
  } finally {
    btn.disabled = false;
  }
});

async function saveBlob(res, filename) {
  const blob = await res.blob(),
    h = sha256.create();
  for (let i = 0; i < blob.size; i += 4194304)
    h.update(await blob.slice(i, i + 4194304).arrayBuffer());
  if (h.hex() !== res.headers.get("X-Atlas-SHA256"))
    throw Error("文件摘要不匹配，未保存");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}

async function loadPaperImages(box, source, endpoint, key) {
  if (!source.includes("![")) return;
  const root = endpoint.split("/download/")[0];
  const files = (await api(root + "/files?limit=100")).items;
  for (const match of source.matchAll(/!\[([^\]]*)\]\(([^)]+)\)/g)) {
    const item = files.find(
      (f) =>
        f.name === match[2].replace(/^\.\//, "") &&
        ["image/jpeg", "image/png"].includes(f.media_type),
    );
    if (!item) continue;
    const img = new Image();
    img.alt = match[1];
    img.style.maxWidth = "100%";
    const res = await api(root + "/download/" + e(item.id), {}, key, true);
    const url = URL.createObjectURL(await res.blob());
    img.onload = img.onerror = () => URL.revokeObjectURL(url);
    img.src = url;
    const walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
    let placed = false;
    while (walk.nextNode()) {
      const n = walk.currentNode,
        i = n.data.indexOf(match[0]);
      if (i < 0 || n.parentElement.closest("details,code,pre")) continue;
      const tail = n.splitText(i);
      tail.splitText(match[0].length);
      tail.replaceWith(img);
      placed = true;
      break;
    }
    if (!placed) box.append(img);
  }
}
