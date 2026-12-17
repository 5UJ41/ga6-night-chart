#!/usr/bin/env python3
"""GA6 Q2 overnight agent.
Polls the GA6 page; when the chart opens it saves a snapshot, harvests tooltips by
hovering, asks a vision LLM (AI Pipe) to produce report.json, pushes it to GitHub at a
commit, pastes the permalink into the question and clicks Check + Save.
Secrets come from environment variables only: AIPIPE_TOKEN, GITHUB_TOKEN (used by git),
optional TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID."""
import base64, json, os, re, shutil, subprocess, time, traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright

URL = os.getenv("GA6_URL", "https://exam.sanand.workers.dev/tds-2026-09-ga6")
REPO = os.getenv("GITHUB_REPO", "5UJ41/ga6-night-chart")
API = os.getenv("AIPIPE_BASE", "https://aipipe.org/openai/v1")
MODEL = os.getenv("MODEL", "gpt-4.1-mini")
POLL = int(os.getenv("POLL_SECONDS", "30"))
DRY = os.getenv("DRY_RUN") == "1"          # DRY_RUN=1: no git push
HEADFUL = os.getenv("HEADFUL") == "1"
DIR = Path(__file__).resolve().parent
STATE = DIR / "storage_state.json"         # saved login session (never commit)
TITLE = "The chart without a CSV"
MAX_TRIES = 3                              # attempts per open window
MONEY = re.compile(r"\b(D\d+)\b[^$]{0,40}?\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.00)?(?![\d.,]*[\dkKmM])")


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    with open(DIR / "agent.log", "a") as f:
        f.write(line + "\n")


def notify(msg):
    t, c = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if t and c:
        try:
            requests.post(f"https://api.telegram.org/bot{t}/sendMessage",
                          data={"chat_id": c, "text": msg[:3500]}, timeout=15)
        except Exception:
            pass


def harvest_tooltips(page, card):
    """Sweep the mouse over the biggest chart and collect tooltip texts."""
    best, area = None, 0
    for e in card.locator("canvas, svg").all():
        b = e.bounding_box()
        if b and b["width"] > 200 and b["height"] > 100 and b["width"] * b["height"] > area:
            best, area = e, b["width"] * b["height"]
    if not best:
        return []
    best.scroll_into_view_if_needed()
    b, seen = best.bounding_box(), []
    js = """() => [...document.querySelectorAll('[role=tooltip],[class*=tooltip],[class*=Tooltip],.tip')]
      .filter(e => e.getClientRects().length).map(e => e.innerText.trim()).filter(Boolean).join(' | ')"""
    before = set(page.inner_text("body").splitlines())
    for fy in (0.3, 0.55, 0.8):
        for i in range(150):
            page.mouse.move(b["x"] + b["width"] * (i + 0.5) / 150, b["y"] + b["height"] * fy)
            page.wait_for_timeout(20)
            new = [l for l in page.inner_text("body").splitlines() if l not in before]
            t = page.evaluate(js) or " ".join(new)
            if t and t not in seen:
                seen.append(t)
    return seen[:400]


def ask_llm(text, html, tips, shot, feedback=""):
    prompt = (
        "You read an interactive revenue chart from a web page. Return ONLY JSON: "
        '{"assignment": "<assignment ID shown with the chart>", "values": {"D01": <integer dollars>, ...}}. '
        "Keys are the date labels exactly as the chart shows them (D01, D02, ...); include every date; "
        "whole-dollar integers. Prefer exact numbers from the tooltip texts or page text over estimating "
        "from pixels. Never invent values.\n"
        f"{feedback}\n--- PAGE TEXT ---\n{text[:6000]}\n--- TOOLTIP TEXTS ---\n"
        f"{json.dumps(tips)[:8000]}\n--- HTML (trimmed) ---\n{html[:30000]}")
    content = [{"type": "text", "text": prompt},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(shot).decode()}}]
    r = requests.post(f"{API}/chat/completions",
                      headers={"Authorization": "Bearer " + os.environ["AIPIPE_TOKEN"]},
                      json={"model": MODEL, "response_format": {"type": "json_object"},
                            "messages": [{"role": "user", "content": content}]}, timeout=180)
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


def normalize(rep):
    v = rep.get("values")
    if isinstance(v, dict):
        rep["values"] = {str(k).strip().upper(): int(round(x)) if isinstance(x, (int, float)) and not isinstance(x, bool) else x
                         for k, x in v.items()}
    return rep


def validate(rep):
    a, v = rep.get("assignment"), rep.get("values")
    if not a or not isinstance(v, dict) or not v:
        return "missing assignment or values"
    for k, x in v.items():
        if not re.fullmatch(r"D\d+", k) or not isinstance(x, int) or isinstance(x, bool) or x < 0:
            return f"bad entry {k}={x!r}"
    n = sorted(int(k[1:]) for k in v)
    if n != list(range(1, n[-1] + 1)):
        return "date keys have gaps"
    return None


def sh(*a):
    return subprocess.run(a, cwd=DIR, check=True, capture_output=True, text=True).stdout.strip()


def publish(rep):
    (DIR / "report.json").write_text(json.dumps(rep, indent=1) + "\n")
    shutil.copy(DIR / "agent.py", DIR / "extract.txt")
    if not DRY:
        sh("git", "add", "report.json", "extract.txt", "agent.py", "README.md", ".gitignore")
        sh("git", "commit", "--allow-empty", "-m", f"report {rep['assignment']} {datetime.now():%H:%M:%S}")
        sh("git", "pull", "--rebase", "--autostash", "origin", "main")
        sh("git", "push", "origin", "main")
    return f"https://github.com/{REPO}/blob/{sh('git', 'rev-parse', 'HEAD')}/report.json"


def submit(page, card, link):
    card.locator("input[type=url], input[type=text], input:not([type]), textarea").first.fill(link)
    button = card.get_by_role("button", name="Submit and grade")
    if not button.count():
        button = card.get_by_role("button", name="Check", exact=True)
    button.first.click()
    page.wait_for_timeout(4000)
    page.get_by_role("button", name="Save", exact=True).first.click()
    page.wait_for_timeout(5000)
    m = re.search(r"Best score:\s*([\d.]+)", card.inner_text())
    return float(m.group(1)) if m else None


def poll(page, st, n):
    page.goto(URL, wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(1500)
    card = page.locator(".card", has_text=TITLE).first
    if not card.count():
        log(f"question card not found - signed out? title={page.title()!r}")
        if n % 40 == 1:
            notify("GA6 agent: question card not found (session expired?)")
        return False
    page.context.storage_state(path=str(STATE))  # keep session fresh
    text = card.inner_text()
    link_el = card.locator("a[href*='questionData']")
    if not link_el.count() and ("No chart currently available" in text or not card.locator("canvas, svg:visible").count()):
        st["tries"] = 0
        if n % 10 == 1:
            log(f"poll {n}: chart closed")
        return False
    if st["tries"] >= MAX_TRIES:
        return False
    st["tries"] += 1
    log("CHART OPEN - extracting")
    notify("GA6 agent: chart is open, extracting")
    run = DIR / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    run.mkdir(parents=True)
    chart_page, root = None, card
    try:
        if link_el.count():
            chart_page = page.context.new_page()
            chart_page.goto(urljoin(page.url, link_el.first.get_attribute("href")),
                            wait_until="networkidle", timeout=60000)
            chart_page.wait_for_timeout(2000)
            root = chart_page.locator("body")
        view = chart_page or page
        root.locator("canvas, svg").first.wait_for(timeout=15000)
        text = card.inner_text() + "\n" + root.inner_text()
        html = re.sub(r"<(script|style)\b.*?</\1>", "", root.inner_html(), flags=re.S)
        tips = harvest_tooltips(view, root)
        shot = root.screenshot()
    finally:
        if chart_page:
            chart_page.close()
    (run / "card.png").write_bytes(shot)
    (run / "card.html").write_text(html)
    (run / "tips.json").write_text(json.dumps(tips))
    rep, err = {}, "not tried"
    for attempt in range(2):
        fb = "" if attempt == 0 else f"Your previous answer was invalid ({err}); fix it."
        rep = normalize(ask_llm(text, html, tips, shot, fb))
        if isinstance(rep.get("values"), dict):
            rep["values"].update({k: int(v.replace(",", "")) for k, v in MONEY.findall(" | ".join(tips))})
        err = validate(rep)
        if not err:
            break
    (run / "report.json").write_text(json.dumps(rep, indent=1))
    if err:
        log(f"extraction invalid: {err}")
        notify(f"GA6 agent: extraction failed ({err})")
        return False
    link = publish(rep)
    log(f"published {link}")
    score = submit(page, card, link)
    page.screenshot(path=str(run / "after_submit.png"), full_page=True)
    log(f"best score after submit: {score}")
    notify(f"GA6 agent: submitted {link} -> best score {score}")
    return score is not None and score >= 1


def main():
    gi = DIR / ".gitignore"
    have = gi.read_text() if gi.exists() else ""
    gi.write_text(have + "".join(f"{x}\n" for x in ("runs/", "agent.log", "storage_state.json", ".env", ".venv/") if x not in have))
    st, n = {"tries": 0}, 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not HEADFUL)
        ctx = browser.new_context(viewport={"width": 1400, "height": 1000},
                                  storage_state=str(STATE) if STATE.exists() else None)
        page = ctx.new_page()
        log(f"agent started; url={URL}; dry_run={DRY}; session={'yes' if STATE.exists() else 'no'}")
        while True:
            n += 1
            try:
                if poll(page, st, n):
                    log("full score reached - stopping")
                    return
            except Exception:
                log("ERROR " + traceback.format_exc()[-600:])
            time.sleep(POLL)


if __name__ == "__main__":
    main()
