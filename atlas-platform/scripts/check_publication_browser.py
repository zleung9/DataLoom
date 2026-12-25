"""Desktop/mobile acceptance for v0.6.1 direct publication and post-review.

Requires a disposable, seeded QA database served on loopback (DATALOOM_QA_BASE,
default http://127.0.0.1:39805), four synthetic demo accounts sharing
DATALOOM_QA_PASSPHRASE, and an administrator account named demo0. Never point
this script at production or a seeded live database.
"""

from playwright.sync_api import sync_playwright
from pathlib import Path
import secrets, json, os

base = os.environ.get("DATALOOM_QA_BASE", "http://127.0.0.1:39805")
folder = Path(os.environ.get("QA_SCREENSHOTS", "../outputs/qa-browser"))
folder.mkdir(exist_ok=True, parents=True)
pw = os.environ["DATALOOM_QA_PASSPHRASE"]
BASE_WIDTH = 1600


def synthetic_pdf(page, marker):
    data = page.pdf()
    return data.replace(b"%%EOF", marker.encode() + b"\n%%EOF")


with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome")
    page = b.new_page(viewport={"width": BASE_WIDTH, "height": 1040})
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

    def upload(kind, fields, files):
        nav("center/" + kind, "[data-desk=upload]")
        for k, v in fields.items():
            page.fill("[data-desk=upload] [name=" + k + "]", v)
        page.set_input_files("[name=files]", files)
        page.click("[data-desk=upload] .primary")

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
    nav("mine", "#chosen")
    baseline = page.locator(".pub.published").count()
    # Literature: the category tag is required, metadata is recognised locally
    # and several PDFs are uploaded one by one with independent results.
    nav("center/literature", "[data-desk=upload]")
    assert page.get_attribute("[data-desk=upload] [name=tags]", "required") is not None
    page.select_option("[data-desk=upload] [name=tags]", "高分子")
    page.click("[data-desk=upload] details.literature-manual summary")
    page.fill("[data-desk=upload] [name=title]", "高分子薄膜研究 " + tag)
    validated = []
    page.on(
        "response",
        lambda r: validated.append(r)
        if r.request.method == "POST" and r.url.endswith("/validate")
        else None,
    )
    page.set_input_files(
        "[name=files]",
        [
            dict(
                name="paper-one-" + tag + ".pdf",
                mimeType="application/pdf",
                buffer=synthetic_pdf(page, "% one"),
            ),
            dict(
                name="paper-two-" + tag + ".pdf",
                mimeType="application/pdf",
                buffer=synthetic_pdf(page, "% two"),
            ),
        ],
    )
    page.click("[data-desk=upload] .primary")
    page.wait_for_function("location.hash.startsWith('#/mine')")
    page.wait_for_function(
        "document.querySelectorAll('.pub.published').length >= "
        + str(baseline + 2)
    )
    # Two independent validate calls, each published its own paper.
    assert len(validated) == 2, len(validated)
    assert all(r.ok for r in validated)
    assert [r.json()["state"] for r in validated] == ["published", "published"]
    assert page.locator(".pub.published").count() == baseline + 2
    print("literature tags required, two PDFs published one by one")

    upload(
        "polymer",
        dict(
            name="聚合物热性能样本 " + tag,
            category="结构化",
            description="实验样本数据",
        ),
        [
            dict(
                name="thermal.csv",
                mimeType="text/csv",
                buffer=b"id,value\n1,35\n",
            )
        ],
    )
    page.wait_for_selector(".pub.published")
    assert page.locator(".pub.published").count() == 1
    upload(
        "bench",
        dict(
            name="材料科学基础测评 " + tag,
            dataset_id="test" + tag,
            edition="1",
            metric="mean",
        ),
        [
            dict(
                name="questions.jsonl",
                mimeType="application/octet-stream",
                buffer=json.dumps(
                    dict(question_id="Q1", prompt="sample", review_criteria="test")
                ).encode(),
            )
        ],
    )
    page.wait_for_selector(".pub.published")
    assert page.locator(".pub.published").count() == 1
    print("polymer and bench validate directly to published")

    nav("mine?q=" + tag, ".pub.published")
    page.reload()
    page.wait_for_selector(".pub.published")
    assert page.locator(".pub.published").count() == 4
    shot("mine")
    nav("mine/literature?q=" + tag, ".publications.literature .pub.published")
    rows = page.locator(".publications.literature .lit-row")
    assert rows.count() == 2
    summary = rows.first.locator("summary")
    assert "高分子" in summary.inner_text()
    box = summary.bounding_box()
    assert box and box["height"] <= 40, box
    summary.click()
    assert page.evaluate(
        "document.querySelector('.publications.literature .lit-row').open"
    )
    before_keyboard = page.evaluate(
        "document.querySelector('.publications.literature .lit-row').open"
    )
    summary.focus()
    page.keyboard.press("Enter")
    assert (
        page.evaluate(
            "document.querySelector('.publications.literature .lit-row').open"
        )
        != before_keyboard
    )
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    page.wait_for_selector(".publications.literature")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    shot("mine-mobile")
    page.set_viewport_size({"width": BASE_WIDTH, "height": 1040})
    print("literature single-line preview, keyboard toggle and narrow layout")

    logout()
    login("demo0", "review?q=" + tag)
    page.wait_for_selector(".pub.published")
    shot("review")
    assert page.locator(".pub.published").count() == 4
    page.click("[data-choose=page]")
    page.locator("[data-pick]").first.uncheck()
    page.click(".bulk [data-act=postreject]")
    page.wait_for_selector("#outcome strong")
    text = page.inner_text("#outcome")
    print(text[:24])
    assert "成功 3" in text and "失败 0" in text
    page.click("tbody [data-act=postapprove]")
    page.wait_for_selector(".empty")
    print("admin post-review reject then approve pass")
    logout()
    login("demo3", "mine?q=" + tag)
    page.wait_for_selector(".pub.draft")
    assert page.locator(".pub.draft").count() == 3
    assert "请核对文件版本" in page.locator("body").inner_text()
    assert page.locator(".pub.published").count() == 1
    shot("mine-postreject")
    print("rejected resources return to draft with a visible reason")
    b.close()
