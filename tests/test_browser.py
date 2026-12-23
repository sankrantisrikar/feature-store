"""Drive the live page and, once recorded, the static replay."""
import functools
import http.server
import threading
import time
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
REPLAY = Path(__file__).resolve().parent.parent / "docs" / "demo"
READY = "body[data-state=ready]"
STEPS = 8


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        for options in ({}, {"channel": "chrome"}):
            try:
                browser = p.chromium.launch(**options)
                break
            except playwright.Error:
                continue
        else:
            pytest.skip("no browser installed")
        yield browser
        browser.close()


@pytest.fixture(scope="module")
def replay_link():
    if not (REPLAY / "replay.json").exists():
        pytest.skip("not recorded yet: make record")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=REPLAY.parent))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/demo/"
    server.shutdown()
    server.server_close()


@pytest.fixture(params=[(1366, 850), (390, 844)], ids=["desktop", "phone"])
def page(browser, request):
    width, height = request.param
    page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
    page.set_default_timeout(60_000)
    page.problems = []
    page.on("pageerror", lambda error: page.problems.append(str(error)))
    yield page
    page.close()
    assert not page.problems


def open_ready(page, link):
    page.goto(link)
    page.wait_for_selector(READY)


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_opens_at_the_top_and_fits(page, link):
    open_ready(page, link)
    assert page.evaluate("scrollY") == 0 and no_sideways_scroll(page)
    assert page.locator("#replay-notice").is_hidden()
    page.add_style_tag(content=":root { --font: Verdana, 'DejaVu Sans', sans-serif !important; }")
    assert no_sideways_scroll(page)  # Linux and Android fall back to a wider font


def test_coloured_dots_add_up_to_the_stores_numbers(page, link):
    """The page decides which dots to colour; the store computed the value. They must agree for every row and answer."""
    open_ready(page, link)
    wrong = page.evaluate("""async () => {
        const wrong = [];
        for (const courier of state.couriers) {
            await showCourier(courier);
            for (const i of day.orders.keys())
                for (const kind of Object.keys(ANSWERS)) {
                    index = i;
                    const n = tally(kind), value = order().answers[kind].values[SHARE];
                    const same = value === null ? n.all === 0 : n.all > 0 && Math.abs(n.late / n.all - value) < 1e-12;
                    if (!same) wrong.push([courier, order().id, kind, n, value]);
                }
        }
        return wrong;
    }""")
    assert wrong == []


def test_keyboard_moves_the_moment_and_the_answer(page, link):
    open_ready(page, link)
    before = page.locator("#row").inner_text()
    page.locator("#order").press("ArrowRight")
    assert page.locator("#row").inner_text() != before
    page.locator(".answer[data-kind=known]").press("ArrowUp")
    chosen = page.locator(".answer[aria-checked=true]")
    assert chosen.get_attribute("data-kind") == "same_day"
    assert page.evaluate("document.activeElement.dataset.kind") == "same_day"
    assert page.locator(".region.unsafe").count() == 1


def test_four_actions_and_start_over(page, link):
    open_ready(page, link)
    for number in range(4):
        page.locator(f"#actions button[data-at='{number}']:enabled").click()
        page.locator("#actions p").nth(number).wait_for()
        page.wait_for_selector(READY)
    assert "Refused" in page.locator("#actions p").nth(2).inner_text()
    page.locator("#again").click()
    page.locator("#actions button[data-at='0']:enabled").wait_for()
    assert page.locator("#actions p").count() == 0


def walk_the_guide(page, live):
    page.locator("#guide-start:enabled").click()
    for number in range(1, STEPS + 1):
        page.get_by_text(f"Step {number} of {STEPS}").wait_for()
        page.wait_for_function("document.getElementById('guide-text').textContent !== 'Working…'")
        page.locator("#guide-next:enabled").wait_for()
        text = page.locator("#guide-text").inner_text()
        assert "could not load" not in text and "undefined" not in text and "NaN" not in text
        assert no_sideways_scroll(page)
        if not live:
            assert "Recorded replay" in page.locator("#guide-count").inner_text() and "just" not in text
            assert page.locator("#replay-notice").bounding_box()["y"] == pytest.approx(0, abs=1)
        if number == 7:
            assert "Refused" in page.locator("#actions p").nth(2).inner_text()
        page.locator("#guide-next").click()
    assert page.locator("#guide").is_hidden()


def test_guided_demo_live_twice(page, link):
    open_ready(page, link)
    walk_the_guide(page, live=True)
    walk_the_guide(page, live=True)  # it starts over by itself


def test_guided_demo_on_a_slow_connection(browser, link):
    page = browser.new_page()
    page.set_default_timeout(60_000)

    def delay(route):
        time.sleep(0.7)
        route.continue_()

    page.route("**/api/**", delay)
    page.goto(link)
    walk_the_guide(page, live=True)
    page.close()


def test_guided_demo_replay(page, replay_link):
    page.goto(replay_link)
    assert page.locator("#replay-notice").is_visible()
    page.wait_for_selector(READY)
    assert page.evaluate("scrollY") == 0
    assert "Recorded replay" in page.locator("#replay-notice").inner_text()
    walk_the_guide(page, live=False)
    walk_the_guide(page, live=False)


def test_every_courier_in_the_replay_opens(page, replay_link):
    open_ready(page, replay_link)
    for late in range(2):
        for name in page.locator("#courier option").all_inner_texts():
            page.locator("#courier").select_option(name)
            page.wait_for_selector(READY)
            assert page.locator("#problem").is_hidden()
        if not late:
            page.locator("#actions button[data-at='0']:enabled").click()
            page.locator("#actions p").first.wait_for()


def test_a_server_problem_is_explained_and_recoverable(browser, link):
    page = browser.new_page()
    page.set_default_timeout(60_000)
    open_ready(page, link)
    page.route("**/api/day*", lambda route: route.fulfill(status=500, json={"error": "Something broke."}))
    page.locator("#courier").select_option("courier-01")
    page.wait_for_selector("body[data-state=error]")
    assert "Something broke. Try again" in page.locator("#problem").inner_text()
    page.unroute("**/api/day*")
    page.locator("#courier").select_option("courier-03")
    page.wait_for_selector(READY)
    assert page.locator("#problem").is_hidden()
    page.close()
