"""Panel screenshots of the stand UI for the coursework report (system Microsoft Edge, Playwright).

    python -X utf8 tools/documentation/capture_ui_panels.py                       # 8084 -> docs/coursework/stages/final-report/ui
    python -X utf8 tools/documentation/capture_ui_panels.py --warmup 180          # keep «Імпорт» open 3 min for sparklines

Signs in through the «Отримати токен за паролем» card (OPERATOR_PASSWORD from --env-file); the token is
never printed or written. Viewport figures are 1440x900 @1.5 (2160x1350), panels 1440 wide @1.5.
Start the write and shadow-read load yourself before a long --warmup (see cs_ops.py start, PATCH /read-load).
Exit code 1 when the page logged a console or page error.
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
NO_MOTION = "*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important}"


def env_value(path: Path, key: str, default: str = "") -> str:
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip()
    return default


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8084")
    ap.add_argument("--out", default=str(ROOT / "docs/coursework/stages/final-report/ui"))
    ap.add_argument("--env-file", default=str(ROOT / ".env"))
    ap.add_argument("--warmup", type=int, default=0, help="seconds on «Імпорт та моніторинг» before the sparkline shot")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated file names to save (others are skipped)")
    args = ap.parse_args()
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    password = env_value(Path(args.env_file), "OPERATOR_PASSWORD", "12345")
    errors: list[str] = []
    only = {n.strip() for n in args.only.split(",") if n.strip()}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=not args.headed)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1.5, locale="uk-UA")
        page.on("console", lambda m: m.type == "error" and errors.append(f"console: {m.text}"))
        page.on("pageerror", lambda e: errors.append(f"page: {e}"))

        def go(hash_: str, wait: str | None = None, settle: float = 1.5) -> None:
            page.goto(args.url + "/" + hash_)
            page.add_style_tag(content=NO_MOTION)
            if wait:
                page.wait_for_selector(wait, timeout=30000)
            page.wait_for_function("!document.body.innerText.includes('Завантаження…')", timeout=30000)
            time.sleep(settle)
            page.mouse.move(0, 0)

        def shot(name: str, selector: str | None = None, full: bool = False, at: str | None = None) -> None:
            if only and name not in only:
                return
            path = out / name
            if selector:
                el = page.locator(selector).first
                el.scroll_into_view_if_needed()
                time.sleep(0.3)
                el.screenshot(path=str(path), animations="disabled", caret="hide")
            elif at:  # viewport shot with this element near the top (search hits stay visible)
                page.evaluate("s => { const e = document.querySelector(s); window.scrollTo(0, e.getBoundingClientRect().top + window.scrollY - 24); }", at)
                time.sleep(0.4)
                page.screenshot(path=str(path), animations="disabled", caret="hide")
            else:
                page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path=str(path), full_page=full, animations="disabled", caret="hide")
            print("saved", path.relative_to(ROOT) if path.is_relative_to(ROOT) else path)

        # Every hero block, for the alignment check (not used in the report).
        hero_dir = ROOT / "artifacts/ui-screenshots/hero"; hero_dir.mkdir(parents=True, exist_ok=True)
        for view in ["", "#search", "#statistics", "#players", "#tournaments", "#teams", "#imports", "#distributed", "#operations"]:
            go(view, "section.page-hero", settle=0.8)
            page.locator("section.page-hero").screenshot(path=str(hero_dir / f"hero-{view.strip('#') or 'corpus'}.png"))

        # Corpus: metrics, the list and an opened document card.
        page.set_viewport_size({"width": 1440, "height": 1000})
        go("", "section.metrics")
        page.wait_for_function("!document.querySelector('section.metrics strong').innerText.includes('—')", timeout=30000)
        shot("corpus-metrics.png", "section.metrics")
        shot("corpus.png")
        page.locator("main button.document").first.click()
        page.wait_for_selector("dialog[open]", timeout=15000); time.sleep(1)
        shot("document-card.png")
        page.keyboard.press("Escape")

        # Search: factual hit list, synthetic hits (no hatching), an empty result.
        page.set_viewport_size({"width": 1440, "height": 900})
        go("#search?q=Vitality%20Mirage&corpus_scope=all", "main .hit-links", settle=2)
        shot("search.png", at="section.search-panel")
        go("#search?q=Synthetic%20Tournament%20004%20Mirage&corpus_scope=synthetic-cs", "main .hit-body", settle=2)
        shot("search-synthetic.png", at="section.search-panel")
        go("#search?q=zzqxv%20nonexistent&corpus_scope=all", settle=2)
        shot("search-empty.png")

        # Operator sign-in through the password card.
        go("#operations", "section.cluster .cluster-node", settle=4)
        shot("cluster-status.png", "section.cluster")
        access = page.locator("section.panel:has(.operator-access)").first
        access.locator("input[autocomplete='current-password']").fill(password)
        shot("operator-access.png", "section.panel:has(.operator-access)")
        access.get_by_role("button", name="Отримати токен").click()
        access.get_by_role("button", name="Підставити в поле токена").click()
        access.get_by_role("button", name="Підключитися").click()
        page.wait_for_selector("section[aria-label='Живі логи']", timeout=15000); time.sleep(4)
        shot("live-logs.png", "section[aria-label='Живі логи']")
        shot("recent-searches.png", "section[aria-label='Останні пошукові запити']")

        # Imports: the token lives in React state, so switch views through the sidebar (no reload).
        page.get_by_role("button", name="Імпорт та моніторинг").click()
        page.wait_for_selector("section.live-trends", timeout=15000)
        page.add_style_tag(content=NO_MOTION)
        if args.warmup:
            print(f"warm-up {args.warmup} s on «Імпорт та моніторинг»…")
            time.sleep(args.warmup)
        time.sleep(3); page.mouse.move(0, 0)
        shot("monitoring-top.png")
        shot("monitoring-full.png", full=True)
        shot("sparklines.png", "section.live-trends")
        shot("shadow-read.png", "section[aria-label='Фонове читання']")

        # Distributed queries: map-reduce and the live 1-vs-N comparison.
        page.set_viewport_size({"width": 1440, "height": 1000})
        page.get_by_role("button", name="Розподілені запити").click()
        page.wait_for_selector("section.distributed .shard-grid", timeout=60000); time.sleep(2)
        shot("map-reduce.png", "section.distributed")
        page.locator("section.routing button.primary").click()
        page.wait_for_selector("section.routing .routing-bars", timeout=120000); time.sleep(1)
        shot("routing-comparison.png", "section.routing")

        # Statistics: a tournament and a team card.
        go("#tournaments", "main table.data-table tbody a")
        page.locator("main table.data-table tbody a").first.click()
        page.wait_for_selector("section[aria-label='Статистика турніру']", timeout=30000); time.sleep(2)
        shot("tournament.png", "section[aria-label='Статистика турніру']")
        go("#teams", "main a.team-tile")
        page.locator("main a.team-tile").first.click()
        page.wait_for_selector("section[aria-label='Картка команди']", timeout=30000); time.sleep(2)
        shot("team.png", "section[aria-label='Картка команди']")
        browser.close()

    for e in errors:
        print("error:", e[:300])
    return 1 if errors else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PlaywrightError as exc:
        print("playwright:", exc)
        raise SystemExit(2)
