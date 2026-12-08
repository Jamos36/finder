"""End-to-end UI walk-through with headless Chromium (Playwright). Not a pytest file.
Usage: .venv/bin/python tests/web/e2e_browser.py http://localhost:8023 /tmp/shots
Resets the database via the UI first, so point it at a throwaway DATA_DIR."""
import json
import sys
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

BASE = sys.argv[1].rstrip("/")
OUT = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
problems = []


def api(method, path, body=None, analyst="analyst1"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + "/api" + path, data=data, method=method,
                                 headers={"X-Analyst": analyst, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def shot(pg, name, full=False):
    pg.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("shot", name)


def check(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        problems.append(msg)


def refresh_lists():
    global queue, general_new, restricted
    status, queue_ = api("GET", "/queue?status=open")
    queue = queue_
    general_new = [c for c in queue if c["status"] == "new" and c["access_scope"] == "general" and "action_record" not in c["trigger_paths"]]
    general_new.sort(key=lambda c: not has_ev(c["case_id"]))
    restricted = [c for c in queue if c.get("thread_restricted") or c["access_scope"] != "general"]

print("demo load:", api("POST", "/demo/load")[0])
status, queue = api("GET", "/queue?status=open")
general_new = [c for c in queue if c["status"] == "new" and c["access_scope"] == "general" and "action_record" not in c["trigger_paths"]]
restricted = [c for c in queue if c.get("thread_restricted") or c["access_scope"] != "general"]
def has_ev(cid):
    d = api("GET", f"/cases/{cid}")[1]
    return bool((d.get("card") or {}).get("evidence"))
general_new.sort(key=lambda c: not has_ev(c["case_id"]))
print("open cases:", len(queue), "general new:", len(general_new), "restricted:", len(restricted))

with sync_playwright() as p:
    browser = p.chromium.launch(executable_path="/usr/bin/chromium", args=["--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    pg = ctx.new_page()
    errs = []
    pg.on("console", lambda m: errs.append(f"{m.type}: {m.text}") if m.type == "error" else None)
    pg.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))

    # ---------------------------------------------------------- reset via UI, first run, load sample data
    pg.goto(BASE + "/#/data")
    pg.get_by_role("button", name="Delete everything").click()
    dlg = pg.locator("dialog[open]")
    check(pg.evaluate("document.activeElement.textContent") == "Cancel", "reset confirm: Cancel has default focus")
    shot(pg, "d00a-reset-confirm")
    dlg.get_by_role("button", name="Delete everything").click()
    pg.wait_for_selector(".toast")
    expect(pg.locator("#sources-body")).to_contain_text("No sources yet")
    pg.goto(BASE + "/#/review")
    pg.wait_for_selector(".first-run")
    shot(pg, "d00b-first-run")
    pg.get_by_role("button", name="Load sample data").click()
    pg.wait_for_selector("#case-title.case-title", timeout=60000)
    expect(pg.locator(".toast").first).to_contain_text("Sample data loaded.")
    shot(pg, "d00c-after-sample-load")

    # ---------------------------------------------------------- home + open case
    refresh_lists()
    pg.evaluate("localStorage.clear()")
    pg.goto(BASE + "/#/review")
    pg.reload()
    pg.wait_for_selector(".q-item")
    pg.wait_for_timeout(600)
    shot(pg, "d01-home")
    check(pg.locator("#ai-state").is_visible(), "AI status visible in header")
    check(pg.get_by_text("Choose a case from the list to start.").is_visible(), "placeholder shown with no case selected")

    c1 = general_new[0]["case_id"]
    pg.locator(f'.q-item[data-case="{c1}"]').click()
    pg.wait_for_selector("#case-title")
    expect(pg.locator(".action-bar .btn--primary")).to_have_text("Start reviewA")
    check(pg.evaluate("document.activeElement.id") == "case-title", "focus moves to case headline")
    check(pg.url.endswith(f"#/review/{c1}"), "hash updated to case")
    shot(pg, "d02-case-new")

    # ---------------------------------------------------------- assign
    pg.locator(".action-bar .btn--primary").click()
    expect(pg.locator(".case-head .status")).to_have_text("In review · you")
    expect(pg.locator(".toast").last).to_contain_text(f"You are now reviewing {c1}.")
    shot(pg, "d03-assigned")

    # ---------------------------------------------------------- full conversation (T)
    pg.locator("body").press("t") if False else pg.keyboard.press("t")
    pg.wait_for_selector("#full-area .transcript, #full-area .blocked, #full-area .banner")
    pg.wait_for_timeout(300)
    check(pg.locator("#full-btn").get_attribute("aria-expanded") == "true", "T opens full conversation")
    pg.locator("#full-area").scroll_into_view_if_needed()
    shot(pg, "d04-full-thread")

    # ---------------------------------------------------------- disagree with reading
    rb = pg.get_by_role("button", name="I read this differently")
    if rb.count():
        rb.first.click()
        dlg = pg.locator("dialog[open]")
        dlg.get_by_label("How do you read it? (required)").fill("A is asking about a shared folder, not a private inbox.")
        shot(pg, "d05-reject-dialog")
        dlg.get_by_role("button", name="Save my reading").click()
        pg.wait_for_selector(".ev--rejected")
        pg.locator(".ev--rejected").first.scroll_into_view_if_needed()
        shot(pg, "d06-rejected-reading")
        check(pg.locator(".ev--rejected .rej-tag").first.inner_text() == "You disagreed with this reading", "rejected tag shown")
    else:
        check(False, "no 'I read this differently' button on assigned case")

    # ---------------------------------------------------------- record decision with 409 inside dialog
    pg.keyboard.press("d")
    dlg = pg.locator("dialog[open]")
    expect(dlg.locator(".dlg__title")).to_have_text("Record your decision")
    pg.keyboard.press("2")
    check(dlg.locator("input[value=no_issue]").is_checked(), "number key 2 selects No issue")
    dlg.get_by_label("Why? (required)").fill("short")
    dlg.get_by_role("button", name="Save decision").click()
    expect(dlg.locator(".field__error").filter(has_text="Add a short reason")).to_be_visible()
    shot(pg, "d07-decision-validation")
    dlg.get_by_label("Why? (required)").fill("B refused and nothing shows the roster was sent (message 2).")
    # Someone else changes the case meanwhile.
    cur = api("GET", f"/cases/{c1}")[1]
    st, _ = api("POST", f"/cases/{c1}/label", {"version": cur["version"], "routing_target": "routine",
                                                "supporting_message_ids": [], "contrary_message_ids": []}, analyst="analyst2")
    print("external label bump:", st)
    dlg.get_by_role("button", name="Save decision").click()
    expect(dlg.locator(".banner--danger")).to_contain_text("Someone else updated this case while you were working.")
    check(dlg.get_by_role("button", name="Save decision").is_disabled(), "submit disabled during conflict")
    check("B refused" in dlg.get_by_label("Why? (required)").input_value(), "user text kept after 409")
    shot(pg, "d08-conflict-in-dialog")
    dlg.get_by_role("button", name="Reload case").click()
    expect(dlg.locator(".banner--info")).to_contain_text("Case reloaded")
    shot(pg, "d09-conflict-reloaded")
    dlg.get_by_role("button", name="Save decision").click()
    expect(pg.locator(".case-head .status")).to_have_text("Closed")
    expect(pg.locator(".toast").last).to_contain_text(f"Decision saved. {c1} is closed.")
    pg.locator("#case-pane").evaluate("el => el.scrollTop = 0")
    shot(pg, "d10-closed")
    check(pg.locator(".action-bar .btn--primary").inner_text().startswith("Reopen case"), "closed case primary is Reopen")

    # History
    pg.locator("#h-hist").click()
    pg.locator("#h-hist").scroll_into_view_if_needed()
    shot(pg, "d11-history")

    # ---------------------------------------------------------- 409 outside dialog (Start review)
    c2 = general_new[1]["case_id"]
    pg.goto(BASE + f"/#/review/{c2}")
    expect(pg.locator(".case-head .mono").first).to_have_text(c2)
    cur = api("GET", f"/cases/{c2}")[1]
    api("POST", f"/cases/{c2}/label", {"version": cur["version"], "routing_target": "routine",
                                       "supporting_message_ids": [], "contrary_message_ids": []}, analyst="analyst2")
    pg.locator(".action-bar .btn--primary").click()
    expect(pg.locator("#case-banners .banner--danger")).to_contain_text("Someone else updated this case.")
    shot(pg, "d12-conflict-outside-dialog")
    pg.locator("#case-banners .banner--danger").get_by_role("button", name="Reload").click()
    expect(pg.locator("#case-banners .banner--danger")).to_have_count(0)
    pg.locator(".action-bar .btn--primary").click()
    expect(pg.locator(".case-head .status")).to_have_text("In review · you")

    # Ask for context + escalate quickly
    pg.keyboard.press("c")
    dlg = pg.locator("dialog[open]")
    dlg.get_by_role("button", name="Ask").click()
    expect(pg.locator(".case-head .status")).to_have_text("Waiting for context")
    shot(pg, "d13-waiting-context")

    # ---------------------------------------------------------- restricted thread
    if restricted:
        c3 = restricted[0]["case_id"]
        pg.goto(BASE + f"/#/review/{c3}")
        expect(pg.locator(".case-head .mono").first).to_have_text(c3)
        check("restricted" in pg.locator("#full-btn").inner_text(), "full conversation button shows restricted")
        pg.locator("#full-btn").click()
        expect(pg.locator(".blocked h3")).to_have_text("You do not have access to this conversation")
        pg.locator(".blocked").scroll_into_view_if_needed()
        shot(pg, "d14-blocked-thread")
        pg.locator("#case-pane").evaluate("el => el.scrollTop = 0")
        shot(pg, "d15-restricted-case-top")
        # Restricted case: decision/label/wrong-speaker are hidden (backend would 403);
        # the main action is "Send to senior reviewer", with "Ask for context" alongside.
        bar = pg.locator(".action-bar")
        expect(bar.locator(".btn--primary")).to_contain_text("Send to senior reviewer")
        check(bar.locator("[data-action=decide]").count() == 0, "restricted case: no Record decision button")
        check(bar.locator("[data-action=label]").count() == 0, "restricted case: no training label action")
        check(bar.locator("[data-action=context]").count() == 1, "restricted case: Ask for context offered")
        pg.locator("body").click(position={"x": 700, "y": 400})
        pg.keyboard.press("d")
        pg.wait_for_timeout(400)
        check(pg.locator("dialog[open]").count() == 0, "restricted case: D shortcut opens no decision dialog")
        if pg.locator("dialog[open]").count():
            pg.keyboard.press("Escape")
        bar.locator(".btn--primary").click()
        dlg = pg.locator("dialog[open]")
        expect(dlg.locator(".dlg__title")).to_have_text("Send to a senior reviewer")
        dlg.get_by_label("What should they look at?").fill("Cannot open the HR thread; please review the forwarding request.")
        shot(pg, "d16-restricted-escalate-dialog")
        dlg.get_by_role("button", name="Send").click()
        expect(pg.locator(".case-head .status")).to_contain_text("With senior reviewer")
        expect(pg.locator(".toast").last).to_contain_text("Case sent to a senior reviewer.")
        check(bar.locator("[data-action=decide]").count() == 0, "escalated restricted case: still no decision button")
        st, d3 = api("GET", f"/cases/{c3}")
        check(d3["status"] == "pending_adjudication", f"restricted case escalated via API state (got {d3['status']})")
        check(d3["history"][-1]["action"] == "escalate" and d3["history"][-1]["actor"] == "analyst1",
              "escalation recorded in case history")
        shot(pg, "d16-restricted-escalated")
    else:
        check(False, "no restricted case found in demo")

    # ---------------------------------------------------------- search + empty filter
    pg.goto(BASE + "/#/review")
    pg.keyboard.press("/")
    pg.keyboard.type("zzzz-nothing")
    expect(pg.locator(".queue__msg")).to_contain_text("No cases match")
    shot(pg, "d17-search-empty")
    pg.get_by_role("button", name="Clear search").last.click()
    pg.locator("#tab-mine").click()
    pg.wait_for_timeout(500)
    shot(pg, "d18-mine-tab")
    pg.locator("#tab-open").click()

    # ---------------------------------------------------------- shortcuts dialog
    pg.locator("body").click(position={"x": 700, "y": 400})
    pg.keyboard.press("?")
    expect(pg.locator("dialog[open] .dlg__title")).to_have_text("Keyboard shortcuts")
    shot(pg, "d19-shortcuts")
    pg.keyboard.press("Escape")

    # ---------------------------------------------------------- identity picker
    pg.locator("#who-btn").click()
    shot(pg, "d20-who-picker")
    pg.locator("#who-pop").get_by_label("analyst2").check()
    expect(pg.locator("#who-btn")).to_contain_text("analyst2")
    check(pg.evaluate("localStorage.getItem('cr.analyst')") == "analyst2", "analyst persisted in localStorage")
    pg.reload()
    expect(pg.locator("#who-btn")).to_contain_text("analyst2")
    pg.locator("#who-btn").click()
    pg.locator("#who-pop").get_by_label("analyst1").check()

    # ---------------------------------------------------------- data page: upload
    pg.goto(BASE + "/#/data")
    expect(pg.locator("#page-title")).to_have_text("Data")
    upload = OUT / "upload-sample.txt"
    upload.write_text("# thread: UP-001\n# source: fe-upload\n"
                      "[2026-12-01T10:00:00Z] X: can you send the client list to my private inbox tonight\n"
                      "[2026-12-01T10:02:00Z] Y: no, use the approved portal please\n")
    pg.locator("#page-data input[type=file]").set_input_files(str(upload))
    pg.locator("#page-data .field input.input").fill("fe-upload")
    shot(pg, "d21-data-selected")
    pg.get_by_role("button", name="Add 1 file").click()
    pg.wait_for_selector(".result-panel, #page-data .banner--danger")
    pg.wait_for_timeout(800)
    shot(pg, "d22-data-uploaded", full=True)

    # ---------------------------------------------------------- rules page
    pg.goto(BASE + "/#/rules")
    pg.wait_for_selector("#page-rules .tiles")
    pg.wait_for_timeout(500)
    shot(pg, "d23-rules", full=True)

    print("console errors (desktop):", errs or "none")
    errs.clear()

    # ========================================================== phone
    m = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    mp = m.new_page()
    mp.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    mp.on("console", lambda msg: errs.append(f"{msg.type}: {msg.text}") if msg.type == "error" else None)
    mp.goto(BASE + "/#/review")
    mp.wait_for_selector(".q-item")
    mp.wait_for_timeout(400)
    shot(mp, "m01-queue")
    check(not mp.locator("#case-pane").is_visible(), "phone: case pane hidden on #/review")
    mc = general_new[2]["case_id"] if len(general_new) > 2 else queue[-1]["case_id"]
    mp.locator(f'.q-item[data-case="{mc}"]').click()
    mp.wait_for_selector("#case-title")
    mp.wait_for_timeout(300)
    shot(mp, "m02-case")
    check(mp.locator(".back-btn").first.is_visible(), "phone: back button visible")
    check(not mp.locator(".queue").is_visible(), "phone: queue hidden while case shown")
    shot(mp, "m03-case-full", full=True)
    mp.locator(".action-bar .btn--primary").click()
    mp.wait_for_timeout(800)
    if mp.locator("dialog[open]").count():
        mp.keyboard.press("Escape")
    shot(mp, "m03b-assigned")
    more = mp.locator(".action-bar .menu-wrap > button")
    if more.count() and more.is_visible():
        more.click()
        shot(mp, "m04-more-menu")
        mp.keyboard.press("Escape")
    mp.locator(".action-bar .btn--primary").click()
    mp.wait_for_selector("dialog[open]")
    shot(mp, "m05-decision-dialog")
    mp.keyboard.press("Escape")
    mp.locator("#nav-menu-btn").click()
    shot(mp, "m06-nav-menu")
    mp.get_by_role("link", name="Data").click()
    mp.wait_for_selector("#sources-body .tbl, #sources-body .empty-note")
    shot(mp, "m07-data", full=True)
    mp.goto(BASE + "/#/rules")
    mp.wait_for_selector("#page-rules .tiles")
    shot(mp, "m08-rules", full=True)
    print("console errors (phone):", errs or "none")

    # Horizontal overflow check on phone
    for route in ["#/review", f"#/review/{c1}", "#/data", "#/rules"]:
        mp.goto(BASE + "/" + route)
        mp.wait_for_timeout(900)
        sw = mp.evaluate("document.documentElement.scrollWidth")
        check(sw <= 392, f"phone: no horizontal overflow on {route} (scrollWidth {sw})")
    browser.close()

print("\nPROBLEMS:", problems or "none")
