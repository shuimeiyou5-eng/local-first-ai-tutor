"""Browser E2E tests (Playwright + Chromium).

Run with:  python tests_e2e/run_e2e.py
Requires:  pip install playwright && python -m playwright install chromium

This file is intentionally NOT under tests/, so unit-test discovery
(`python -m unittest discover -s tests`) never collects it. CI runs it
in the separate e2e workflow and uploads the screenshots as artifacts.

Flows covered: page load, quest, hint reveal in study mode, problem
switch resetting answer/consent/self-evaluation/support/hints,
correct/incorrect/undecided grading, language toggle (en/ja), and a
mobile-viewport screenshot with a horizontal-overflow check.
"""

from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tutor_agent import LearningStore, load_problems  # noqa: E402
from tutor_agent.web import TutorApp, make_server  # noqa: E402

ARTIFACTS = Path(__file__).resolve().parent.parent / "artifacts"


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "Playwright is not installed. Run:\n"
            "  pip install playwright\n"
            "  python -m playwright install chromium",
            file=sys.stderr,
        )
        return 2

    ARTIFACTS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        store = LearningStore(Path(tmp) / "records.json")
        app = TutorApp(load_problems(), store)
        server = make_server(app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}/"
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                # The app serves a strict CSP (no unsafe-eval), which
                # blocks Playwright string evaluation; bypass it in
                # the test context only, never in the app itself.
                context = browser.new_context(
                    bypass_csp=True,
                    viewport={"width": 1280, "height": 900},
                )
                page = context.new_page()
                page.goto(base)
                # Options inside a closed <select> are never "visible",
                # so wait for attachment rather than visibility.
                page.wait_for_selector(
                    "#problem-select option", state="attached"
                )

                # Quest renders.
                page.click("#quest-btn")
                page.wait_for_selector("#quest-list li")

                # Study mode + hint reveal.
                page.select_option("#mode-select", "study")
                page.click("#hint-btn")
                page.wait_for_selector("#hint-list li")

                # Fill every per-problem field, then switch problems:
                # answer, AI-sharing consent, self-evaluation, support
                # checkbox and hints must all reset.
                page.fill("#answer", "(x-3)(x-2)")
                page.check("#include-answer")
                page.check("#support-used")
                page.select_option("#self-eval", "3")
                options = page.eval_on_selector_all(
                    "#problem-select option", "els => els.map(e => e.value)"
                )
                assert len(options) >= 2
                page.select_option("#problem-select", options[1])
                assert page.input_value("#answer") == "", "answer not reset"
                assert not page.is_checked("#include-answer"), "consent not reset"
                assert not page.is_checked("#support-used"), "support not reset"
                assert page.input_value("#self-eval") == "", "self-eval not reset"
                assert page.eval_on_selector_all(
                    "#hint-list li", "els => els.length"
                ) == 0, "hints not reset"

                # Back to the factoring problem: correct factored answer.
                page.select_option("#problem-select", options[0])
                page.fill("#answer", "(x-3)(x-2)")
                page.click("#grade-btn")
                page.wait_for_function(
                    "document.getElementById('grade-result')"
                    ".textContent.includes('Correct')"
                )
                # Expanded form: equivalent but wrong form -> Incorrect.
                page.fill("#answer", "x^2-5x+6")
                page.click("#grade-btn")
                page.wait_for_function(
                    "document.getElementById('grade-result')"
                    ".textContent.includes('Incorrect')"
                )
                # Unparseable: Undecided, never Incorrect.
                page.fill("#answer", "I don't know")
                page.click("#grade-btn")
                page.wait_for_function(
                    "document.getElementById('grade-result')"
                    ".textContent.includes('Undecided')"
                )

                # Language toggle to Japanese and back.
                page.select_option("#lang-select", "ja")
                page.wait_for_function(
                    "document.querySelector('[data-i18n=quest_title]')"
                    ".textContent.includes('クエスト')"
                )
                page.screenshot(path=str(ARTIFACTS / "desktop-ja.png"),
                                full_page=True)
                page.select_option("#lang-select", "en")

                # Mobile viewport: screenshot + no horizontal overflow.
                mobile_context = browser.new_context(
                    bypass_csp=True,
                    viewport={"width": 390, "height": 844},
                    is_mobile=True, has_touch=True,
                )
                mobile = mobile_context.new_page()
                mobile.goto(base)
                mobile.wait_for_selector(
                    "#problem-select option", state="attached"
                )
                overflow = mobile.evaluate(
                    "document.documentElement.scrollWidth"
                    " - document.documentElement.clientWidth"
                )
                assert overflow <= 1, f"horizontal overflow: {overflow}px"
                mobile.screenshot(path=str(ARTIFACTS / "mobile.png"),
                                  full_page=True)
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
    print(f"E2E OK; screenshots in {ARTIFACTS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
