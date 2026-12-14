"""UI smoke check through the system Microsoft Edge (Playwright, channel="msedge").

Opens the stand UI, clicks every sidebar tab, then walks the views that are not sidebar tabs
(tournaments, a tournament, teams, a team card, a search hit link to a team, the live
"1 shard vs N shards" comparison). Fails on JS console errors or uncaught page errors, and
saves PNG screenshots for the report. `--tabs-only` skips the extra views.

    python -X utf8 tools/ops/ui_smoke_check.py                      # http://localhost:8084
    python -X utf8 tools/ops/ui_smoke_check.py --url http://localhost:8080 --headed
    python -X utf8 tools/ops/ui_smoke_check.py --out artifacts/ui-screenshots/8084 --full-page

Install once (no browser download, Edge is already on the machine):
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 python -m pip install playwright

Exit code: 0 when every tab loaded without console/page errors, 1 otherwise, 2 when the
UI is unreachable.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - operator tool
    sys.exit("playwright is not installed: PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 python -m pip install playwright")

NAV = 'nav[aria-label="Основна навігація"] button'


def _open(hash_):
    return lambda page: page.evaluate("h => { location.hash = h; }", hash_)


def _click(selector, timeout=15000):
    def action(page):
        page.locator(selector).first.wait_for(state="visible", timeout=timeout)
        page.locator(selector).first.click()
    return action


def _steps(*actions):
    def action(page):
        for step in actions:
            step(page)
            page.wait_for_timeout(300)
    return action


def _wait_for(selector, timeout=60000):
    return lambda page: page.locator(selector).first.wait_for(state="visible", timeout=timeout)


# (label, action): views reached by links and buttons rather than by the sidebar.
EXTRA_VIEWS = [
    ("Турніри", _open("#tournaments")),
    ("Турнір", _steps(_open("#tournaments"), _click('main table.data-table tbody a'))),
    ("Команди", _open("#teams")),
    ("Картка команди", _steps(_open("#teams"), _click("main a.team-tile"))),
    ("Пошук → команда", _steps(_open("#search?q=Vitality%20Mirage&corpus_scope=kaggle-cs"),
                               _click("main .hit-links a.chip.team"))),
    ("1 шард проти N", _steps(_open("#distributed"), _click("section.routing button.primary"),
                              _wait_for("section.routing .routing-bars"))),
]
LOADING = re.compile(r"Завантаження|Loading", re.IGNORECASE)


@dataclass
class TabResult:
    index: int
    label: str
    screenshot: str = ""
    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    failed_requests: list[str] = field(default_factory=list)
    load_ms: int = 0

    @property
    def ok(self) -> bool:
        return not self.console_errors and not self.page_errors


def slug(text: str, index: int) -> str:
    words = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip().lower()
    return f"{index:02d}-" + (re.sub(r"\s+", "-", words) or "tab")


def settle(page, settle_ms: int) -> None:
    """Polling pages never reach networkidle, so wait for DOM, short idle and no loading text."""
    page.wait_for_load_state("domcontentloaded")
    try:
        page.wait_for_load_state("networkidle", timeout=3000)
    except PlaywrightError:
        pass
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        busy = page.locator("main").get_by_text(LOADING).count()
        if not busy:
            break
        page.wait_for_timeout(200)
    page.wait_for_timeout(settle_ms)


def run(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results: list[TabResult] = []
    current: dict[str, TabResult | None] = {"tab": None}
    start_errors: list[str] = []

    def sink() -> list[str]:
        tab = current["tab"]
        return tab.console_errors if tab else start_errors

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge", headless=not args.headed, args=["--lang=uk-UA"])
        except PlaywrightError as exc:
            print(f"Cannot start system Edge (channel=msedge): {exc}", file=sys.stderr)
            return 2
        context = browser.new_context(
            viewport={"width": args.width, "height": args.height},
            device_scale_factor=args.scale,
            locale="uk-UA",
            color_scheme="light",
        )
        page = context.new_page()
        page.on("console", lambda m: sink().append(f"{m.text} @ {m.location.get('url', '')}") if m.type == "error" else None)
        page.on("pageerror", lambda e: (current["tab"].page_errors if current["tab"] else start_errors).append(str(e)))
        page.on("requestfailed", lambda r: current["tab"] and current["tab"].failed_requests.append(f"{r.method} {r.url} {r.failure}"))
        page.on("response", lambda r: current["tab"] and r.status >= 500 and current["tab"].failed_requests.append(f"{r.status} {r.url}"))

        try:
            page.goto(args.url, wait_until="domcontentloaded", timeout=15000)
        except PlaywrightError as exc:
            print(f"UI unreachable at {args.url}: {exc}", file=sys.stderr)
            browser.close()
            return 2
        settle(page, args.settle_ms)

        buttons = page.locator(NAV)
        labels = [re.sub(r"^\W+\s*", "", t).strip() for t in buttons.all_inner_texts()]
        if not labels:
            print("No sidebar tabs found (selector %s)" % NAV, file=sys.stderr)
            browser.close()
            return 1

        for i, label in enumerate(labels, start=1):
            tab = TabResult(index=i, label=label)
            current["tab"] = tab
            began = time.monotonic()
            buttons.nth(i - 1).click()
            settle(page, args.settle_ms)
            tab.load_ms = int((time.monotonic() - began) * 1000)
            page.mouse.move(0, 0)  # no hover artefacts on the screenshot
            path = out / f"{slug(label, i)}.png"
            page.screenshot(path=str(path), full_page=args.full_page, animations="disabled", caret="hide")
            tab.screenshot = str(path)
            results.append(tab)
            mark = "OK  " if tab.ok else "FAIL"
            print(f"{mark} {i:02d} {label:<28} {tab.load_ms:>5} ms  {path}")
            for e in tab.console_errors + tab.page_errors:
                print(f"       error: {e[:300]}")
            for r in tab.failed_requests[:5]:
                print(f"       request: {r[:300]}")
        for j, (label, action) in enumerate([] if args.tabs_only else EXTRA_VIEWS, start=len(labels) + 1):
            tab = TabResult(index=j, label=label)
            current["tab"] = tab
            began = time.monotonic()
            try:
                action(page)
            except PlaywrightError as exc:
                tab.page_errors.append(f"step failed: {exc}")
            settle(page, args.settle_ms)
            tab.load_ms = int((time.monotonic() - began) * 1000)
            page.mouse.move(0, 0)
            path = out / f"{slug(label, j)}.png"
            page.screenshot(path=str(path), full_page=args.full_page, animations="disabled", caret="hide")
            tab.screenshot = str(path)
            results.append(tab)
            print(f"{'OK  ' if tab.ok else 'FAIL'} {j:02d} {label:<28} {tab.load_ms:>5} ms  {path}  {page.url.split('#', 1)[-1][:60]}")
            for e in tab.console_errors + tab.page_errors:
                print(f"       error: {e[:300]}")
            for r in tab.failed_requests[:5]:
                print(f"       request: {r[:300]}")
        browser.close()

    report = {
        "url": args.url,
        "browser": "msedge",
        "startup_errors": start_errors,
        "tabs": [{**t.__dict__, "ok": t.ok} for t in results],
        "passed": not start_errors and all(t.ok for t in results),
    }
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{sum(t.ok for t in results)}/{len(results)} tabs clean; startup errors: {len(start_errors)}; report: {out / 'report.json'}")
    return 0 if report["passed"] else 1


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://localhost:8084")
    p.add_argument("--out", default="artifacts/ui-screenshots")
    p.add_argument("--width", type=int, default=1440)
    p.add_argument("--height", type=int, default=900)
    p.add_argument("--scale", type=float, default=2, help="device scale factor (2 = sharp images for DOCX)")
    p.add_argument("--settle-ms", type=int, default=1500, help="extra wait after load so polled data renders")
    p.add_argument("--full-page", action="store_true")
    p.add_argument("--headed", action="store_true")
    p.add_argument("--tabs-only", action="store_true", help="only the sidebar tabs, not the linked views")
    sys.exit(run(p.parse_args()))


if __name__ == "__main__":
    main()
