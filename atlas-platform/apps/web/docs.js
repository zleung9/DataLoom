"use strict";

const $ = (selector) => document.querySelector(selector);
const search = $(".find input"), category = $("#category"), dialog = $("#debug");

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// A new Swagger instance per operation keeps authorization local to this dialog.
function debug(spec, { path, method, operation }) {
  $("#debug-title").textContent = operation.summary;
  dialog.showModal();
  dialog.scrollTop = 0;
  if (!window.SwaggerUIBundle) {
    $("#swagger").textContent = "无法加载调试组件，请刷新页面重试。";
    return;
  }
  const schemes = Object.fromEntries((operation.security || []).flatMap((item) =>
    Object.keys(item).map((name) => [name, spec.components.securitySchemes[name]])
  ));
  const { parameters } = spec.paths[path];
  SwaggerUIBundle({
    dom_id: "#swagger",
    spec: {
      ...spec,
      servers: [{ url: "/" }],
      tags: spec.tags.filter((tag) => operation.tags.includes(tag.name)),
      paths: { [path]: { ...(parameters && { parameters }), [method]: operation } },
      components: { ...spec.components, securitySchemes: schemes },
    },
    validatorUrl: null,
    queryConfigEnabled: false,
    persistAuthorization: false,
    // Swagger's generated curl command would copy the raw Authorization header
    // and login/registration payloads. Only show it for anonymous reads.
    plugins: method === "get" && !Object.keys(schemes).length
      ? []
      : [() => ({ components: { curl: () => null } })],
    docExpansion: "full",
    defaultModelsExpandDepth: 1,
    requestInterceptor(request) {
      const url = new URL(request.url, location.origin);
      if (url.origin !== location.origin || url.username || url.password) {
        throw new Error("调试请求仅限当前站点");
      }
      request.credentials = "omit";
      request.redirect = "error";
      request.cache = "no-store";
      return request;
    },
  });
}

// Never reuse the previous debug pane (including responses and authorization).
$(".debug-bar button").onclick = () => dialog.close();
dialog.onclose = () => {
  const next = element("div");
  next.id = "swagger";
  $("#swagger").replaceWith(next);
};

function operationRow(spec, entry) {
  const { method, path, operation, params } = entry;
  const details = element("details");
  const summary = element("summary");
  const badge = element("span", method.toUpperCase(), "method " + method);
  summary.append(badge, element("strong", operation.summary), element("code", path));
  const content = element("div", null, "detail");
  const access = element("p");
  access.append(element("b", "访问要求"), operation["x-access"]);
  const description = operation.description.split("\n\n**访问要求**")[0];
  content.append(access, element("p", description, "description"));
  if (params.length) {
    const names = element("p");
    names.append(element("b", "请求参数"), element("code", params.join(" · ")));
    content.append(names);
  }
  const actions = element("div", null, "actions");
  const button = element("button", "查看模型与调试");
  button.setAttribute("aria-haspopup", "dialog");
  button.onclick = () => debug(spec, entry);
  const link = element("a", "接口链接");
  link.href = entry.hash;
  actions.append(button, link);
  content.append(actions);
  details.append(summary, content);
  return details;
}

function init(spec) {
  $("#version").textContent = `v${spec.info.version}`;
  const entries = [];
  for (const [path, methods] of Object.entries(spec.paths)) {
    for (const [method, operation] of Object.entries(methods)) {
      if (!operation.operationId) continue;
      const tag = operation.tags[0];
      const params = [...(methods.parameters || []), ...(operation.parameters || [])].map((p) => p.name);
      const key = method.toUpperCase() + " " + path;
      const index = [key, tag, operation.summary, operation.description, operation["x-access"], ...params].join(" ").toLowerCase();
      const hash = `#/${encodeURIComponent(tag)}/${encodeURIComponent(operation.operationId)}`;
      const item = { path, method, operation, params, tag, key, index, hash };
      item.row = operationRow(spec, item);
      entries.push(item);
    }
  }
  const groups = spec.tags.map(({ name, description }) => {
    const rows = entries.filter((e) => e.tag === name);
    const section = element("section", null, "group");
    const title = element("h2", name), count = element("small");
    title.append(count);
    const box = element("div", null, "box");
    box.append(...rows.map((e) => e.row));
    section.append(title, element("p", description), box);
    $("#results").append(section);
    return { name, section, count, rows };
  });
  for (const { name, rows } of [{ name: "", rows: entries }, ...groups]) {
    const label = name || "全部接口";
    category.add(new Option(`${label} · ${rows.length}`, name));
    const button = element("button", label);
    button.value = name;
    button.append(element("small", String(rows.length)));
    button.onclick = () => {
      filter(name, "");
      window.scrollTo(0, 0);
    };
    $("nav").append(button);
  }
  for (const link of document.querySelectorAll("[data-api]")) {
    const item = entries.find((e) => e.key === link.dataset.api);
    if (item) link.href = item.hash;
  }
  function filter(active, text, fromLink = false) {
    if (!fromLink && location.hash) history.replaceState(null, "", location.pathname);
    category.value = active;
    if (search.value !== text) search.value = text;
    const terms = text.toLowerCase().trim().split(/\s+/);
    $("#clear").hidden = !text && !active;
    $(".guides").hidden = !!(text || active);
    for (const button of $("nav").children) {
      button.setAttribute("aria-pressed", button.value === active);
    }
    const visible = [];
    for (const { name, rows, section, count } of groups) {
      let hits = 0;
      for (const item of rows) {
        item.row.hidden = !!(active && active !== name) || !terms.every((term) => item.index.includes(term));
        if (!item.row.hidden) {
          hits++;
          visible.push(item.row);
        }
      }
      section.hidden = !hits;
      count.textContent = `${hits} 个操作`;
    }
    $("#hits").textContent = visible.length
      ? (text ? `找到 ${visible.length} 个操作` : "")
      : "没有找到匹配的接口。请缩短关键词，或清空筛选条件。";
    if (visible.length === 1) visible[0].open = true;
  }
  category.onchange = () => filter(category.value, "");
  search.oninput = () => filter(category.value, search.value);
  $("#clear").onclick = () => {
    filter("", "");
    search.focus();
  };
  for (const button of document.querySelectorAll(".shortcuts button")) {
    button.onclick = () => {
      filter("", button.textContent);
      search.focus();
    };
  }
  document.addEventListener("keydown", (event) => {
    if (dialog.open || event.isComposing || event.altKey || event.metaKey || event.ctrlKey) return;
    if (event.key === "/" && event.target !== search) {
      event.preventDefault();
      search.focus();
    } else if (event.key === "Escape" && event.target === search) {
      event.preventDefault();
      filter("", "");
    }
  });
  function follow() {
    if (!location.hash) return;
    // Older Swagger bookmarks used the default tag. Operation ids are stable.
    const [, tag, op] = location.hash.split("/");
    const item = entries.find((e) => e.hash === location.hash ||
      (tag === "default" && encodeURIComponent(e.operation.operationId) === op));
    if (!item) return;
    filter("", "", true);
    item.row.open = true;
    item.row.firstElementChild.focus({ preventScroll: true });
    item.row.scrollIntoView({ block: "start" });
  }
  window.addEventListener("hashchange", follow);
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a");
    if (link?.hash && link.hash === location.hash) follow();
  });
  filter("", "", true);
  entries[0].row.open = true;
  follow();
}

fetch("/openapi.json", { credentials: "omit", redirect: "error" })
  .then((response) => {
    if (!response.ok) throw new Error();
    return response.json();
  })
  .then(init)
  .catch(() => {
    $("#hits").textContent = "无法读取接口定义，请检查网络后刷新页面。";
  });
