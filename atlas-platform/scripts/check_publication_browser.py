from playwright.sync_api import sync_playwright
from pathlib import Path
import secrets, json, os

# Run only against a disposable, seeded QA database through a loopback tunnel.
base = "http://127.0.0.1:39805"
folder = Path(os.environ.get("QA_SCREENSHOTS", "../outputs/qa-browser"))
folder.mkdir(exist_ok=True, parents=True)
pw = os.environ["DATALOOM_QA_PASSPHRASE"]
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome")
    page = b.new_page(viewport={"width": 1600, "height": 1040})
    page.set_default_timeout(6500)
    page.on("pageerror", lambda e: print(str(e)[:100]))
    page.on(
        "dialog",
        lambda d: d.accept("请核对文件版本") if d.type == "prompt" else d.accept(),
    )

    def nav(dest, sel):
        page.goto(base + "/#/" + dest)
        page.wait_for_selector(sel)

    def shot(name):
        page.wait_for_timeout(300)
        page.screenshot(
            path=folder / ("qa-" + name + ".png"),
            mask=[
                page.locator(
                    ".avatar,.accounts .clip,[data-secret],.publications td:nth-child(5)"
                )
            ],
            mask_color="#acbdb9",
        )

    def login(n, where):
        page.goto(base + "/#/" + where)
        page.fill("#auth-username", n)
        page.fill("#auth-passphrase", pw)
        page.click("#auth-form button")
        page.wait_for_selector("#side")

    def logout():
        page.click(".avatar")
        page.click("#logout")
        page.wait_for_selector("#auth-form")

    login("demo0", "users?q=demo")
    page.wait_for_selector("[data-save]")
    shot("users")
    row = page.locator("tbody tr").filter(has_text="demo2")
    writes = []
    page.on(
        "request", lambda r: writes.append(r.method) if r.method == "PATCH" else None
    )
    for x in row.locator("[data-field]").all()[:3]:
        x.select_option("viewer" if x.input_value() == "contributor" else "contributor")
    row.locator("[data-save]").click()
    row.get_by_text("已保存").wait_for()
    assert writes == ["PATCH"]
    print("3 roles one PATCH")
    logout()
    login("demo3", "mine")
    page.wait_for_selector("#chosen")
    nav("keys", "#keyform")
    assert page.input_value("[name=expires_in_days]") == "30"
    page.click("[data-readonly=polymer]")
    page.click("#keyform .primary")
    page.wait_for_selector("[data-key-action=view]")
    shot("keys")
    page.click("[data-key-action=view]")
    page.wait_for_selector("[data-key-action=hide]")
    assert page.locator("[data-secret]").first.inner_text().startswith("ak_")
    page.click("[data-key-action=hide]")
    page.click("[data-key-action=copy]")
    page.wait_for_timeout(350)
    assert (
        "已选中密钥" in page.locator("body").inner_text()
        or "密钥已复制" in page.locator("body").inner_text()
    )
    page.click("[data-key-action=renew]")
    page.fill("[name=expires_in_days]", "2")
    page.click("#keyform .primary")
    page.wait_for_selector("#renew-note", state="hidden")
    page.wait_for_selector("[data-revoke]:not([disabled])")
    page.click("[data-revoke]")
    page.wait_for_selector("[data-revoke]", state="detached")
    print("key lifecycle pass")

    tag = secrets.token_hex(3)
    for m, fields, name, content in [
        (
            "literature",
            dict(title="聚合物薄膜的热稳定性研究 " + tag),
            "paper.pdf",
            page.pdf(),
        ),
        (
            "polymer",
            dict(
                name="聚合物热性能样本 " + tag,
                category="结构化",
                description="实验样本数据",
            ),
            "thermal.csv",
            b"id,value" + bytes([10]) + b"1,35" + bytes([10]),
        ),
        (
            "bench",
            dict(
                name="材料科学基础测评 " + tag,
                dataset_id="test" + tag,
                edition="1",
                metric="mean",
            ),
            "questions.jsonl",
            json.dumps(
                dict(question_id="Q1", prompt="sample", review_criteria="test")
            ).encode(),
        ),
    ]:
        nav("center/" + m, "[data-desk=upload]")
        for k, v in fields.items():
            page.fill("[data-desk=upload] [name=" + k + "]", v)
        page.set_input_files(
            "[name=files]",
            dict(name=name, mimeType="application/octet-stream", buffer=content),
        )
        page.click("[data-desk=upload] .primary")
        page.wait_for_selector(".pub.draft")
        print(m, "draft")
    nav("mine?q=" + tag, ".pub.draft")
    page.reload()
    page.wait_for_selector(".pub.draft")
    assert page.locator(".pub.draft").count() == 3
    shot("mine")
    page.click("[data-choose=all]")
    page.wait_for_function(
        "document.querySelector('#chosen').textContent.includes('已选 3')"
    )
    page.click(".bulk [data-act=submit]")
    page.wait_for_selector(".pub.review")
    assert page.locator(".pub.review").count() == 3
    logout()
    login("demo0", "review?q=" + tag)
    page.wait_for_selector(".pub.review")
    shot("review")
    page.click("[data-choose=page]")
    page.locator("[data-pick]").first.uncheck()
    page.click(".bulk [data-act=reject]")
    page.wait_for_selector("#outcome strong")
    print(page.inner_text("#outcome")[:18])
    assert page.locator(".pub.review").count() == 1
    page.click("tbody [data-act=publish]")
    page.wait_for_selector(".empty")
    print("browser batch approval pass")
    b.close()
