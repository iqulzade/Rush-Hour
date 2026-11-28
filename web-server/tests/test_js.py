"""The pages in a real browser: this server's Chrome (Edge where there is no Chrome; headless
Edge prints nothing on 10.13.2.3), headless, on 127.0.0.1 only, driven through its DevTools
protocol (tests/cdp.py) with a throwaway profile. Skipped without either browser.

1. tests/js/run.html runs the modules' tests.
2. The Live tab, with a day of data and a revealed game, renders under its CSP (ECharts
   included) as a phone sees it, with nothing in the console: the wheel shows the last minute
   of A, B and C and the seconds in which they met during the game.
3. Before a reveal (Lobby, a running game, a discarded one) the wheel is shuttered and shows no
   start of A, B or C, although the server sends them in Lobby.
4. The console check is not blind: it reports a CSP violation."""

import contextlib
import http.server
import socket
import threading
import time
import urllib.parse
from pathlib import Path

import cdp
import pytest
import uvicorn
from conftest import US, ready, start_msg

from app import schedule
from app.main import STATIC, create_app

pytestmark = pytest.mark.skipif(cdp.BROWSER is None, reason="needs Chrome or Edge")
JS_TESTS = Path(__file__).resolve().parent / "js"
LIVE_READY = ("document.querySelectorAll('#next-list li').length === 5 && !!document.querySelector('#lanes canvas')")


class Files(http.server.SimpleHTTPRequestHandler):
    """/static/ and /tests/js/ only, with the types browsers need for modules."""
    ROOTS = {"/static/": STATIC, "/tests/js/": JS_TESTS}
    extensions_map = {".js": "text/javascript", ".html": "text/html", ".css": "text/css", "": "application/octet-stream"}

    def translate_path(self, path):
        path = urllib.parse.unquote(urllib.parse.urlsplit(path).path)
        for prefix, root in self.ROOTS.items():
            if path.startswith(prefix):
                target = (root / path[len(prefix):]).resolve()
                if target.is_relative_to(root.resolve()) and target.is_file():
                    return str(target)
        return str(JS_TESTS / "no such file")

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def files_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def serving(app):
    """The app on a real uvicorn in a thread, on a free port of 127.0.0.1."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(10)


@contextlib.contextmanager
def browser():
    session = cdp.Session()
    try:
        yield session
    finally:
        session.close()


class PastClock:
    """The real clock (the page mixes server times from answers and stream messages), which a
    test may set back for a while to play a game in the past."""

    def __init__(self):
        self.back_us = 0

    def __call__(self):
        return time.time_ns() // 1000 - self.back_us


def reveal_a_game_played_in_the_past(app):
    """Start 200 s ago, Stop 130 s ago, Locked 60 s ago, revealed now."""
    game = app.state.game
    clock = game.now_us
    for back_s, step in ((200, game.start), (130, game.stop), (60, game.lock_if_due)):
        clock.back_us = back_s * US
        if step == game.start:
            ready(game)
        step()
    game.set_watermark(game.row["stop_us"] + 2 * US)
    clock.back_us = 0
    game.reveal()
    return game


@pytest.fixture
def day_app(settings):
    """An app with today's starts of the 17 jobs and A, B and C of the last 210 s."""
    app = create_app(settings, clock_us=PastClock(), background=False)
    now = time.time_ns() // 1000
    day = schedule.today(now)
    seq = iter(range(1, 10**6))
    rows = [start_msg(j["job"], day["day_start_us"] + m * 60 * US + 1_000_000, kind="project", seq=next(seq))
            for j in day["jobs"] for m in j["today"] if day["day_start_us"] + (m * 60 + 1) * US < now]
    for s in range(now // US - 210, now // US):
        for job, due in (("a", s % 4 == 2), ("b", s % 6 == 0), ("c", s % 10 == 3)):
            if due:
                rows.append(start_msg(job, s * US + 3_000, seq=next(seq)))
    app.state.ingest.handle(rows)
    return app


def test_the_modules_pass_their_tests_in_a_browser():
    with files_server() as base, browser() as page:
        assert page.open(f"{base}/tests/js/run.html", wait_for="document.getElementById('out').textContent.includes('DONE')")
        text = page.evaluate("document.getElementById('out').textContent")
    failures = [line for line in text.splitlines() if line.startswith("FAIL")]
    assert not failures, failures
    passed = int(text.rsplit("passed=", 1)[1].split()[0])
    assert passed >= 30, text[-500:]


def test_the_live_tab_renders_under_its_csp_as_a_phone_sees_it(day_app):
    q1 = reveal_a_game_played_in_the_past(day_app).results()["q1"]
    assert q1["log"] == q1["model"] > 0                          # model count == log count
    with serving(day_app) as url, browser() as page:
        assert page.open(f"{url}/", cdp.PHONE, LIVE_READY + " && document.querySelectorAll('#wheel .bridge').length > 0"), page.problems()
        assert page.evaluate("document.querySelectorAll('#wheel .stamp').length") >= 20      # A, B, C of the last minute
        assert page.evaluate("document.querySelectorAll('#wheel .bridge').length") == 5     # A and B meet at 6, 18, 30, 42, 54
        assert "Red: the seconds" in page.evaluate("document.getElementById('wheel-caption').textContent")
        assert page.evaluate("document.documentElement.scrollWidth") <= 390                  # nothing wider than the phone
        assert page.evaluate("document.querySelector('.dot').dataset.conn") == "live"
        assert not page.problems(), page.problems()


@pytest.mark.parametrize("state", ["lobby", "running", "discarded"])
def test_before_a_reveal_the_wheel_is_shuttered_and_empty(day_app, state):
    game = day_app.state.game
    if state != "lobby":
        ready(game)
        game.start()
    if state == "discarded":
        game.discard()
    assert game.state == state
    with serving(day_app) as url, browser() as page:
        assert page.open(f"{url}/", cdp.PHONE, LIVE_READY + " && document.querySelector('.dot').dataset.conn === 'live'"
                                               " && document.querySelector('#wheel').classList.contains('is-hidden')")
        time.sleep(1)
        assert page.evaluate("document.querySelectorAll('#wheel .stamp, #wheel .bridge').length") == 0
        assert "hidden until a game is revealed" in page.evaluate("document.getElementById('wheel-caption').textContent")
        assert not page.problems(), page.problems()


def test_the_console_check_sees_a_csp_violation():
    with browser() as page:
        page.open("data:text/html,<meta http-equiv='Content-Security-Policy' content=\"script-src 'none'\">"
                  "<script>1</script>", cdp.PHONE)
        time.sleep(0.5)
        assert any("Content Security Policy" in p for p in page.problems()), page.events[-5:]
