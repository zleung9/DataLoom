"""Run with Playwright, Chrome and a dedicated local PostgreSQL instance.

From atlas-platform, pass --port <test PostgreSQL port> --out <new evidence dir>.
Creates fresh docs_* databases and synthetic storage. Never uses remote GitHub.
"""

import argparse
import hashlib
import json
import os
import secrets
import socket
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psycopg
import uvicorn
from playwright.sync_api import sync_playwright

REPO = "https://github.com/zleung9/DataLoom"
TITLE = "示例薄膜"
PAPER = b"# Synthetic article\n"


def setup(port, out):
    if not 1024 <= port <= 65535 or port == 5432:
        raise ValueError("A dedicated test PostgreSQL port is required")
    for key in list(os.environ):
        if key.startswith(("PG", "ATLAS_", "POLYMER_", "GITHUB_", "FEEDBACK_")):
            del os.environ[key]
    out.mkdir(parents=True)
    name = "docs_" + secrets.token_hex(6)
    server = f"postgres@127.0.0.1:{port}"
    with psycopg.connect(f"postgresql://{server}/postgres", autocommit=True) as db:
        db.execute("create database " + name)
        db.execute("create database " + name + "_polymer")
    root = out.resolve() / "storage"
    url = f"postgresql+psycopg://{server}/{name}"
    os.environ.update(
        DATABASE_URL=url,
        POLYMER_DATABASE_URL=url + "_polymer",
        ATLAS_STORAGE_ROOT=str(root),
        FEEDBACK_GITHUB="0",
    )
    sys.path.insert(0, str(Path.cwd()))
    import apps.api.main as api

    migrations = Path("migrations")
    with psycopg.connect(f"postgresql://{server}/{name}", autocommit=True) as db:
        for n in [1, 2, 4, 5, 6, 8, 10, 11]:
            db.execute(next(migrations.glob(f"{n:03}_*.sql")).read_text())
        obj = "incoming/" + uuid.uuid4().hex
        (root / "incoming").mkdir(exist_ok=True)
        (root / obj).write_bytes(PAPER)
        db.execute(
            "insert into atlas_literature.papers(id,title) values('p1',%s)", (TITLE,)
        )
        db.execute(
            "insert into atlas_literature.files(id,paper_id,object_key,media_type,size) values('f1','p1',%s,'text/markdown',%s)",
            (obj, len(PAPER)),
        )
    with psycopg.connect(
        f"postgresql://{server}/{name}_polymer", autocommit=True
    ) as db:
        # First-version validation only needs the uniqueness columns of the legacy catalog.
        db.execute("create table datasets(id text primary key, slug text unique)")
        db.execute("create table files(id text, dataset_id text)")
        db.execute("create table versions(dataset_id text)")
        db.execute("create table entity_terms(file_id text)")
        db.execute((migrations / "007_polymer_batches.sql").read_text())
        db.execute((migrations / "012_polymer_visibility.sql").read_text())
    return api.app


def guides(client, page, login):
    def req(method, path, auth=None, expected=200, **kw):
        headers = kw.pop("headers", {})
        if auth:
            headers["Authorization"] = "Bearer " + auth
        result = client.request(method, "/api/v1/" + path, headers=headers, **kw)
        assert result.status_code == expected, (method, path, result.status_code)
        return result

    def key(scope):
        return req(
            "POST",
            "auth/api-keys",
            token,
            201,
            json={"temporary": True, "scopes": [scope]},
        ).json()["api_key"]

    req(
        "POST",
        "auth/register",
        expected=201,
        json=dict(login, email=login["username"] + "@example.invalid"),
    )
    token = req("POST", "auth/login", json=login).json()["access_token"]
    row = req("GET", "literature/papers", token, params={"q": TITLE}).json()["items"][0]
    path = "literature/papers/" + row["id"]
    file = req("GET", path + "/files", token).json()["items"][0]
    assert file["available"] and file["size"] == len(PAPER)
    assert (
        req("GET", path + "/download/" + file["id"], key("literature:download")).content
        == PAPER
    )
    print("literature: search, file listing and byte comparison passed")
    upload = key("polymer:upload")
    content = b"id,value\n1,23\n"
    template = page.inner_text("#upload pre")
    manifest = json.loads(
        template.replace("$BYTES", str(len(content))).replace(
            "$SHA256", hashlib.sha256(content).hexdigest()
        )
    )
    job = req(
        "POST",
        "uploads",
        upload,
        expected=201,
        json=manifest,
        headers={"Idempotency-Key": uuid.uuid4().hex},
    ).json()
    url = "uploads/" + job["id"]
    fid = job["spec"]["files"][0]["file_id"]
    for end in (5, len(content)):
        offset = req("GET", url, upload).json()["spec"]["files"][0]["received"]
        chunk = req(
            "PATCH",
            url + "/files/" + fid,
            upload,
            headers={
                "Upload-Offset": str(offset),
                "Content-Type": "application/octet-stream",
            },
            content=content[offset:end],
        ).json()
        assert chunk["received"] == end
    draft = req("POST", url + "/validate", upload).json()
    assert draft["state"] == "draft"
    assert (
        req(
            "POST", url + "/submit", upload, params={"revision": draft["revision"]}
        ).json()["state"]
        == "review"
    )
    print("upload: sample manifest, two chunks, draft and review passed")
    body = json.loads(
        page.inner_text("#feedback pre").replace("$NONCE", str(uuid.uuid4()))
    )
    fid = req("POST", "feedback", token, json=body).json()["id"]
    assert req("POST", "feedback", token, json=body).json()["id"] == fid
    detail = req("GET", f"feedback/{fid}", token).json()
    assert (
        detail["status"]
        and detail["events"]
        and detail["sync"] == "未提交"
        and not detail["url"]
    )
    print(
        "feedback: sample, nonce retry and private timeline passed; outbound disabled"
    )
    return token, key("literature:download")


def external(link, url):
    assert link.get_attribute("href") == url
    assert link.get_attribute("target") == "_blank"
    assert set(link.get_attribute("rel").split()) >= {"noopener", "noreferrer"}
    assert link.get_attribute("referrerpolicy") == "no-referrer"
    assert link.inner_text().strip()


def test_browser(browser, base, out, client, width):
    mobile = width == 390
    context = browser.new_context(
        viewport={"width": width, "height": 844 if mobile else 1000},
        service_workers="block",
    )
    page = context.new_page()
    page.set_default_timeout(6000)
    calls, errors, blocked = [], [], []

    def restrict(route):
        r = route.request
        if not r.url.startswith(base + "/"):
            blocked.append(r.resource_type)
            route.abort()
            return
        calls.append((r.method, urlsplit(r.url).path))
        route.continue_()

    context.route("**/*", restrict)
    page.on("pageerror", lambda e: errors.append(str(e)[:100]))

    def shot(name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=out / f"{name}-{width}.png")

    doc = page.goto(
        base
        + "/docs?url=https://example.invalid/s.json&configUrl=https://example.invalid/b.json"
    )
    assert doc.headers["referrer-policy"] == "no-referrer"
    assert "connect-src 'self'" in doc.headers["content-security-policy"]
    page.wait_for_selector(".box summary")
    spec = client.get("/openapi.json").json()
    count = sum(
        "operationId" in op for path in spec["paths"].values() for op in path.values()
    )
    assert page.locator(".box details").count() == count
    assert page.inner_text("#version") == "v" + spec["info"]["version"]
    assert "v=" + spec["info"]["version"] in page.locator(
        'script[src^="/static/docs.js"]'
    ).get_attribute("src")
    assert "v=" + spec["info"]["version"] in page.locator(
        'link[href^="/static/docs.css"]'
    ).get_attribute("href")
    external(page.locator(".github"), REPO)
    external(page.locator('.bar a[href$="/releases"]'), REPO + "/releases")
    assert page.locator(".github img").evaluate("img=>img.naturalWidth>0")
    assert (
        page.locator("[data-api]").count() == page.locator("[data-api][href]").count()
    )
    shot("docs")
    for guide in ("literature", "upload", "feedback"):
        page.locator(f"#{guide} summary").click()
        page.locator(f"#{guide}").scroll_into_view_if_needed()
        shot(guide)
        page.locator(f"#{guide} summary").click()
    page.evaluate("window.scrollTo(0,0)")
    page.keyboard.press("/")
    assert page.evaluate("document.activeElement.type") == "search"
    search = page.locator("input[type=search]")
    for term in (
        "下载文献",
        "doi",
        "PATCH /api/v1/uploads",
        "upload-offset",
        "批准公开稿",
    ):
        search.fill(term)
        assert page.locator(".box details:visible").count() > 0, term
    search.fill("zzz-no-results")
    assert "没有找到" in page.inner_text("#hits")
    page.keyboard.press("Escape")
    assert not search.input_value()
    if mobile:
        page.select_option("#category", "文件传输与任务")
    else:
        page.locator("nav button").filter(has_text="文件传输与任务").click()
    assert page.locator(".group:visible").count() == 1
    search.fill("断点续传")
    shot("search")
    link = page.locator(".box details:visible .actions a").first
    link.click()
    page.reload()
    page.wait_for_selector("summary:focus")
    assert "PATCH" in page.inner_text("summary:focus")
    page.keyboard.press("Enter")
    assert not page.evaluate("document.activeElement.parentElement.open")
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    page.wait_for_selector("#swagger .try-out__btn")
    page.wait_for_selector("#swagger .models", state="attached")
    assert page.locator("#swagger .opblock").count() == 1
    assert page.evaluate(
        'document.querySelector("dialog").scrollWidth<=document.querySelector("dialog").clientWidth'
    )
    shot("debug")
    page.keyboard.press("Escape")
    page.wait_for_selector("dialog", state="hidden")
    search.fill("/healthz")
    page.locator(".box details:visible .actions button").first.click()
    page.click(".try-out__btn")
    assert all(
        method == "GET" and not path.startswith("/api/") for method, path in calls
    )
    with page.expect_response(base + "/healthz") as response:
        page.click("button.execute")
    assert response.value.ok
    page.wait_for_selector(".live-responses-table")
    page.click(".debug-bar button")
    assert not errors and not blocked, (errors, blocked)
    login = {"username": "guide" + str(width), "passphrase": secrets.token_urlsafe(24)}
    token, download = guides(client, page, login)
    for term, credential, url in [
        ("/api/v1/auth/me", token, "/api/v1/auth/me"),
        ("下载文献附件", download, "/api/v1/literature/papers/p1/download/f1"),
    ]:
        search.fill(term)
        page.locator(".box details:visible .actions button").first.click()
        page.click(".auth-wrapper button.authorize")
        page.fill(".auth-container input", credential)
        page.click(".auth-btn-wrapper button.authorize")
        page.click(".auth-btn-wrapper button.btn-done")
        page.click(".try-out__btn")
        if credential == download:
            page.fill('[data-param-name="paper_id"] input', "p1")
            page.fill('[data-param-name="file_id"] input', "f1")
        with page.expect_response(base + url) as r:
            page.click("button.execute")
        assert r.value.ok
        if credential == download:
            assert r.value.body() == PAPER
        page.wait_for_selector(".live-responses-table")
        assert credential not in page.inner_text("#swagger")
        assert page.evaluate(
            "!localStorage.length && !sessionStorage.length && !document.cookie"
        )
        assert credential not in page.url
        page.click(".debug-bar button")
    assert all(method == "GET" for method, _ in calls)
    (out / f"docs-network-{width}.json").write_text(json.dumps(calls, indent=2))
    page.reload()
    assert page.evaluate("!localStorage.length && !sessionStorage.length")
    page.goto(base + "/#/center")
    page.fill("#auth-username", login["username"])
    page.fill("#auth-passphrase", login["passphrase"])
    page.click("#auth-form button")
    page.wait_for_selector("#side", state="attached")
    if mobile:
        page.click(".mobile")
    github = page.locator("#side .bottom a").first
    external(github, REPO)
    assert page.locator("#side .bottom a").last.get_attribute("href") == "/docs"
    page.wait_for_selector('#view a[href="/docs"]', state="attached")
    page.locator("#side .bottom").scroll_into_view_if_needed()
    page.screenshot(path=out / f"sidebar-{width}.png", mask=[page.locator(".avatar")])
    assert not errors and not blocked, (errors, blocked)
    context.close()
    (out / f"network-{width}.json").write_text(
        json.dumps(calls, ensure_ascii=False, indent=2)
    )
    print(
        width,
        count,
        "operations, links, filter, keyboard, reload, anonymous + authorized Swagger, sidebar passed. Third-party requests:",
        len(blocked),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    app = setup(args.port, args.out)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", access_log=False)
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.03)
            assert server.started
            with (
                sync_playwright() as pw,
                httpx.Client(base_url=base, trust_env=False) as client,
            ):
                browser = pw.chromium.launch(channel="chrome")
                for width in [1440, 390]:
                    test_browser(browser, base, args.out, client, width)
                browser.close()
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    main()
