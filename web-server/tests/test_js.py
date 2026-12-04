"""The pages in a real browser: this server's Chrome (Edge where there is no Chrome; headless
Edge prints nothing on 10.13.2.3), headless, on 127.0.0.1 only, driven through its DevTools
protocol (tests/cdp.py) with a throwaway profile. Skipped without either browser.

1. tests/js/run.html runs the modules' tests.
2. The Live tab, with a day of data and a revealed game, renders under its CSP (ECharts
   included) as a phone sees it, with nothing in the console: the wheel shows the last minute
   of A, B and C and the seconds in which they met during the game.
3. Before a reveal (Lobby, a running game, a discarded one) the wheel is shuttered and shows no
   start of A, B or C, although the server sends them in Lobby.
4. The Game tab on a phone, through a whole game moved by the admin API: the PIN from the QR
   link, a refused and an accepted join, the running clock, no counted second and no time of
   Start or Stop before the reveal, both answers sent with one press and stored, Locked at the
   deadline, the reveal with the counted seconds, a new game and a discarded one. One press
   sends only what is filled in (an empty box scores 0), and Enter in box 1 moves on.
5. A revealed game with four players shows what the server counted and scored: the rank, the
   grid's meetings, everybody's answers, everybody's rank and time; without the cookie, no "you"
   anywhere. After Stop a phone that has not joined sees the countdown, but no answer form.
6. The admin page runs a game: a wrong and the right token, the status every second, the QR
   of the join link, Start and Stop (no seconds on the clock or in the notes while A, B and C
   are secret, the counted seconds shown at Reveal), Discard and New game only after their
   question, the stage view (the QR, the PIN, the address, the players and nothing else).
   After a reveal its board shows everybody on the projector, 16 to a column.
7. The console check is not blind: it reports a CSP violation."""

import contextlib
import datetime
import http.server
import re
import socket
import threading
import time
import urllib.parse
from pathlib import Path

import cdp
import httpx
import pytest
import uvicorn
from conftest import AUTH, TOKEN, US, ready, start_msg

from app import schedule, security
from app.main import ADMIN, STATIC, create_app

pytestmark = pytest.mark.skipif(cdp.BROWSER is None, reason="needs Chrome or Edge")
JS_TESTS = Path(__file__).resolve().parent / "js"
LIVE_READY = ("document.querySelectorAll('#next-list li').length === 5 && !!document.querySelector('#lanes canvas')")
LIVE_STATE = ("JSON.stringify({next: document.querySelectorAll('#next-list li').length, "    # what a timeout saw
              "lanes: !!document.querySelector('#lanes canvas'), conn: document.querySelector('.dot').dataset.conn, "
              "bridges: document.querySelectorAll('#wheel .bridge').length, "
              "stamps: document.querySelectorAll('#wheel .stamp').length})")


class Files(http.server.SimpleHTTPRequestHandler):
    """/static/, /admin/ and /tests/js/ only, with the types browsers need for modules."""
    ROOTS = {"/static/": STATIC, "/admin/": ADMIN, "/tests/js/": JS_TESTS}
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


@pytest.fixture(scope="module", autouse=True)
def browser_warmed_up():
    """A browser's first start on a new machine is slow: on GitHub's new Windows runner the first
    one took over 30 s to start and the next over 15 s to show a page. One start here, with time
    to spare, so that the tests' own limits measure the pages, not the machine."""
    session = cdp.Session(start_timeout=180)
    try:
        assert session.open("data:text/html,<p>Warm up</p><canvas></canvas>", cdp.PHONE,
                            "!!document.querySelector('canvas')", timeout=120)
    finally:
        session.close()


class PastClock:
    """The real clock (the page mixes server times from answers and stream messages), which a
    test may set back for a while to play a game in the past."""

    def __init__(self):
        self.back_us = 0

    def __call__(self):
        return time.time_ns() // 1000 - self.back_us


def press_time(game):
    """The time of a press, as the phone's line and the results show it: the later stamp of the
    game's answers (one player in these tests) after Stop, cut to the millisecond."""
    last = max(t for _, _, _, t in game.db.answers(game.game_id))
    return f"{(last - game.row['stop_us']) // 1000 / 1000:.3f} s"


def time_line(game):
    return f"Your time: {press_time(game)} after Stop. With the same points, the earlier time ranks first."


SENT = "Sent. This answer is final."
LINE_SHOWN = "document.querySelector('form.answers .form-note').textContent.startsWith('Your time')"


def play_in_the_past(app, answers=None):
    """Players join 210 s ago; Start 200 s ago, Stop 130 s ago; they answer 110 s ago; Locked
    60 s ago, revealed now. answers: {nickname: (answer 1, answer 2)}, None for no answer.
    Returns the players' ids."""
    game = app.state.game
    clock = game.now_us
    clock.back_us = 210 * US
    ids = {name: game.join(game.row["pin"], name)[0] for name in answers or {}}
    clock.back_us = 200 * US
    ready(game)
    game.start()
    clock.back_us = 130 * US
    game.stop()
    clock.back_us = 110 * US                          # 20 s after Stop, before the 30 s deadline
    for name, values in (answers or {}).items():
        for question, value in enumerate(values, 1):
            if value is not None:
                game.answer(ids[name], question, value)
    clock.back_us = 60 * US
    game.lock_if_due()
    game.set_watermark(game.row["stop_us"] + 2 * US)
    clock.back_us = 0
    game.reveal()
    return ids


def reveal_a_game_played_in_the_past(app):
    play_in_the_past(app)
    return app.state.game


# ---- driving the page ------------------------------------------------------------------

def until(page, expression, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if page.evaluate(f"!!({expression})"):
            return True
        time.sleep(0.1)
    return False


def text(page, selector):
    return " ".join((page.evaluate(f"document.querySelector({selector!r}).textContent") or "").split())


def shown(page, selector):
    return page.evaluate(f"!!document.querySelector({selector!r}).offsetParent")


def fill(page, selector, value):
    page.evaluate(f"document.querySelector({selector!r}).value = {value!r}")


def click(page, selector, gesture=False):
    page.evaluate(f"document.querySelector({selector!r}).click()", gesture)


VIEW = "[...document.querySelectorAll('#game [data-view]')].find((n) => !n.hidden)?.dataset.view"


def view_is(name):
    return f"{VIEW} === {name!r}"


def slot_text_is(slot, pattern):
    """JS: the text of [data-slot=slot] matches the regular expression pattern."""
    return f"new RegExp({pattern!r}).test(document.querySelector('[data-slot={slot}]').textContent)"


def baku(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone(datetime.timedelta(hours=4))).strftime("%H:%M:%S")


def ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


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
        # The bridges come with the results, the stamps with a second load of the starts: wait for
        # both. The stamps fade out one minute after the fixture's last start.
        drawn = ("document.querySelectorAll('#wheel .bridge').length > 0"
                 " && document.querySelectorAll('#wheel .stamp').length >= 20")
        assert page.open(f"{url}/", cdp.PHONE, f"{LIVE_READY} && {drawn}"), (page.problems(), page.evaluate(LIVE_STATE))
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


def test_a_player_joins_answers_and_sees_the_reveal(settings):
    """One phone through a whole game; the admin's moves go through the admin API, as on the day."""
    app = create_app(settings, background=False, guess_us=4 * US)
    game = app.state.game
    ready(game)
    pin = game.row["pin"]
    assert pin == "169241"                                                  # the PIN in the slides
    results_shown = view_is("revealed") + " && !document.querySelector('[data-slot=results]').hidden"
    with serving(app) as url, browser() as page, httpx.Client(base_url=url, headers=AUTH) as admin:
        assert page.open(f"{url}/#game&pin={pin}", cdp.PHONE, f"document.querySelector('#join-pin').value === '{pin}'")
        assert page.evaluate("location.hash") == "#game"                   # the PIN left the address bar
        assert until(page, view_is("join"))
        assert shown(page, "#rules")                                        # the rules, before joining too
        rules = text(page, "#rules")
        for words in ("How the game works", "A every 4 s", "B every 6 s", "C once in every 10 s",
                      "up to 1000", "minus 200", "Send answers", "30 s"):
            assert words in rules, (words, rules)
        fill(page, "#join-pin", "000000" if pin != "000000" else "111111")
        fill(page, "#join-nickname", "  Ayla  ")
        click(page, ".join button[type=submit]")
        assert until(page, "!document.querySelector('#join-pin-error').hidden")
        assert "does not match" in text(page, "#join-pin-error")
        wrong_pin = page.problems()                                         # the browser logs the refusal
        assert len(wrong_pin) == 1 and "status of 403" in wrong_pin[0], wrong_pin
        assert page.evaluate("document.querySelector('#join-pin').getAttribute('aria-invalid')") == "true"
        fill(page, "#join-pin", pin)
        click(page, ".join button[type=submit]")
        assert until(page, view_is("lobby")), page.problems()
        assert shown(page, "#rules")                                        # in Lobby ...
        assert page.evaluate("document.querySelectorAll('#game .questions').length") == 1   # the questions once
        assert text(page, "[data-view=lobby] [data-slot=nickname]") == "Ayla"
        assert until(page, slot_text_is("players", "^1$"))
        assert [name for _, name, _ in game.db.players(game.game_id)] == ["Ayla"]

        ready(game)                                                         # a fresh watermark for Start
        assert admin.post("/api/admin/start").status_code == 200
        assert until(page, view_is("running"))
        assert shown(page, "#rules")                                        # ... and while Running
        assert re.fullmatch(r"\d\d:\d\d", text(page, "#clock")), text(page, "#clock")   # at once: no second of Start
        assert until(page, slot_text_is("since", r"^\d+:\d\d$"))
        start_s = game.row["start_us"] // US
        assert "Started at" not in text(page, "[data-view=running]")      # nor in the running view
        assert baku(start_s) not in text(page, "[data-view=running]")
        assert re.fullmatch(r"\d\d:\d\d", text(page, "#clock")), text(page, "#clock")
        time.sleep(2.2)                                                     # a counted second or two
        click(page, ".tab[href='#live']")                                   # watching the Live tab at Stop ...
        assert until(page, "!document.querySelector('#live').hidden")
        assert admin.post("/api/admin/stop").status_code == 200
        assert until(page, view_is("guessing") + " && !document.querySelector('#game').hidden")   # ... back to the answers
        assert page.evaluate("location.hash") == "#game"
        assert text(page, "#game-said").startswith("Stop was pressed. Answer now")              # and a screen reader hears it
        assert shown(page, "#bar-left")                                     # the time left stays in the bar
        window = game.public_state()["window"]
        assert not shown(page, "#rules")                                    # the answer boxes, not the rules
        ran = (game.row["stop_us"] - game.row["start_us"]) // US           # "Running for" as it stood at Stop
        assert text(page, "[data-view=guessing] [data-slot=ran]") == f"{ran // 60}:{ran % 60:02d}"
        guessing = text(page, "[data-view=guessing]")                      # question 1 not to be read off:
        assert "hidden until the reveal" in guessing
        for second in (window["S"], window["E"] - 1, start_s, game.row["stop_us"] // US):
            assert baku(second) not in guessing, (baku(second), guessing)  # no counted second, no Start, no Stop
        assert re.fullmatch(r"0:0[0-4]", text(page, "[data-slot=left]")), text(page, "[data-slot=left]")
        send = "form.answers button[type=submit]"
        click(page, send)                                                   # both boxes empty
        assert text(page, "form.answers .form-note") == "Type at least one answer."
        fill(page, "#answer-1", "5")
        fill(page, "#answer-2", "two")
        click(page, send)
        assert "0 to 9999" in text(page, "#answer-2-note")                # refused before anything is sent
        assert game.db.answers(game.game_id) == []
        fill(page, "#answer-2", "2")
        click(page, send)                                                   # one press, both answers
        assert until(page, LINE_SHOWN)
        assert text(page, "#answer-1-note") == SENT and text(page, "#answer-2-note") == SENT   # no clock times
        assert sorted((q, v) for _, q, v, _ in game.db.answers(game.game_id)) == [(1, 5), (2, 2)]
        assert text(page, "form.answers .form-note") == time_line(game)    # one time: the later stamp, to the ms
        mine = press_time(game)
        assert not shown(page, send)                                        # once only
        assert until(page, view_is("locked"), timeout=8)
        assert text(page, "[data-slot=mine-1]") == "5" and text(page, "[data-slot=mine-2]") == "2"

        game.set_watermark(game.row["stop_us"] + 2 * US)                    # counts final
        assert admin.post("/api/admin/reveal").status_code == 200
        assert until(page, results_shown)
        assert text(page, "[data-slot=rank]") == "1st"
        assert "Ayla (you)" in text(page, "table.top")
        assert text(page, "table.top tbody tr td:last-child") == mine      # the same time as after her press
        assert text(page, "[data-slot=q1-you]") == "5"
        assert until(page, "/^\\d\\d:\\d\\d:\\d\\d$/.test(document.querySelector('#clock').textContent)")   # seconds again
        revealed = "[data-view=revealed] "                                  # the counted seconds, now shown
        assert text(page, revealed + "[data-slot=from]") == baku(window["S"])
        assert text(page, revealed + "[data-slot=to]") == baku(window["E"] - 1)
        assert text(page, revealed + "[data-slot=seconds]") == str(window["seconds"])
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        assert page.problems() == wrong_pin, page.problems()               # nothing else

        assert admin.post("/api/admin/new-game").status_code == 200
        assert until(page, view_is("join"))
        assert shown(page, "[data-view=join] [data-slot=again]")
        assert "the PIN stays the same" in text(page, "[data-view=join] [data-slot=again]")
        assert page.evaluate("document.querySelector('#join-nickname').value") == "Ayla"
        assert admin.get("/api/admin/status").json()["pin"] == pin          # the same PIN: just press Join
        assert page.evaluate("document.querySelector('#join-pin').value") == pin
        # The QR scanned again while this page is still open: only the part after "#" changes, so
        # nothing reloads (the rehearsal of 28 Nov). Its PIN must reach the form, also an emptied one.
        fill(page, "#join-pin", "")
        page.evaluate(f"location.hash = '#game&pin={pin}'")
        assert until(page, f"document.querySelector('#join-pin').value === '{pin}'"), \
            page.evaluate("document.querySelector('#join-pin').value")
        assert page.evaluate("location.hash") == "#game"                   # and it left the address bar
        assert admin.post("/api/admin/discard").status_code == 200
        assert until(page, view_is("discarded"))
        assert page.problems() == wrong_pin, page.problems()


def test_one_press_sends_only_what_is_filled_in_and_enter_in_box_1_moves_on(day_app, settings):
    game = day_app.state.game
    ready(game)
    pid, _ = game.join(game.row["pin"], "Kamal")
    game.start()
    time.sleep(1.1)
    game.stop()                                       # no event loop here: no deadline timer, Guessing stays
    with serving(day_app) as url, browser() as page:
        page.send("Network.setCookie", name=security.COOKIE, value=security.sign(pid, settings.cookie_key),
                  url=url, httpOnly=True)
        assert page.open(f"{url}/#game", cdp.PHONE, view_is("guessing") + " && !!document.querySelector('form.answers').offsetParent")
        page.evaluate("document.querySelector('#answer-1').focus()")
        page.evaluate("document.querySelector('#answer-1').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}))")
        assert page.evaluate("document.activeElement.id") == "answer-2"   # Enter goes on, it does not send
        assert game.db.answers(game.game_id) == []
        fill(page, "#answer-1", "4")
        click(page, "form.answers button[type=submit]")                    # box 2 left empty
        assert until(page, LINE_SHOWN)
        assert text(page, "#answer-1-note") == SENT
        assert text(page, "form.answers .form-note") == time_line(game)    # the one answer's stamp
        assert text(page, "#answer-2-note") == "No answer: 0 points."
        assert page.evaluate("document.querySelector('#answer-2').disabled")
        assert not shown(page, "form.answers button[type=submit]")         # final
        assert [(q, v) for _, q, v, _ in game.db.answers(game.game_id)] == [(1, 4)]
        assert not page.problems(), page.problems()

        page.open("about:blank", cdp.PHONE)                                 # opened again: still final
        assert page.open(f"{url}/#game", cdp.PHONE, view_is("guessing") + " && !!document.querySelector('form.answers').offsetParent")
        assert until(page, "document.querySelector('#answer-1').readOnly && document.querySelector('#answer-1').value === '4'")
        assert text(page, "#answer-2-note") == "No answer: 0 points."
        assert text(page, "form.answers .form-note") == ""                 # the stamp is not known here: no line
        assert not shown(page, "form.answers button[type=submit]")
        assert not page.problems(), page.problems()


def test_an_answer_that_did_not_get_through_goes_with_the_next_press(day_app, settings):
    game = day_app.state.game
    ready(game)
    pid, _ = game.join(game.row["pin"], "Leyla")
    game.start()
    time.sleep(1.1)
    game.stop()
    with serving(day_app) as url, browser() as page:
        page.send("Network.setCookie", name=security.COOKIE, value=security.sign(pid, settings.cookie_key),
                  url=url, httpOnly=True)
        assert page.open(f"{url}/#game", cdp.PHONE, view_is("guessing") + " && !!document.querySelector('form.answers').offsetParent")
        page.evaluate("""(() => {                       // the network loses question 2's request once
          const real = window.fetch;
          let lost = false;
          window.fetch = (url, options) => {
            if (!lost && String(url).endsWith('/api/answer') && String(options?.body).includes('"question":2')) {
              lost = true;
              return Promise.reject(new TypeError('Failed to fetch'));
            }
            return real(url, options);
          };
        })()""")
        fill(page, "#answer-1", "5")
        fill(page, "#answer-2", "7")
        send = "form.answers button[type=submit]"
        click(page, send)
        assert until(page, f"document.querySelector('#answer-1-note').textContent === {SENT!r}")
        assert until(page, "document.querySelector('#answer-2-note').textContent.includes('No connection')")
        assert text(page, "form.answers .form-note") == "Not everything was sent: press again."   # no time yet
        assert shown(page, send) and not page.evaluate(f"document.querySelector({send!r}).disabled")
        assert [(q, v) for _, q, v, _ in game.db.answers(game.game_id)] == [(1, 5)]
        click(page, send)                                                   # only what is left goes
        assert until(page, LINE_SHOWN)
        assert text(page, "#answer-2-note") == SENT
        assert not shown(page, send)                                        # now final
        assert sorted((q, v) for _, q, v, _ in game.db.answers(game.game_id)) == [(1, 5), (2, 7)]
        stamps = {q: t for _, q, _, t in game.db.answers(game.game_id)}
        assert stamps[2] > stamps[1]                                        # question 2 went later ...
        assert text(page, "form.answers .form-note") == time_line(game)    # ... and its stamp is the time
        assert not page.problems(), page.problems()


def test_the_reveal_shows_what_the_server_counted_and_scored(day_app, settings):
    ids = play_in_the_past(day_app, {"Ayla": (6, 2), "Kamal": (5, 1), "Leyla": (12, None), "Nigar": (None, None)})
    results = day_app.state.game.results()
    rank = next(row["rank"] for row in results["leaderboard"] if row["nickname"] == "Ayla")
    results_shown = view_is("revealed") + " && !document.querySelector('[data-slot=results]').hidden"
    with serving(day_app) as url, browser() as page:
        page.send("Network.setCookie", name=security.COOKIE, value=security.sign(ids["Ayla"], settings.cookie_key),
                  url=url, httpOnly=True)
        assert page.open(f"{url}/#game", cdp.PHONE, results_shown), page.problems()
        assert text(page, "[data-slot=rank]") == ordinal(rank)
        assert text(page, "[data-slot=of]") == "4"
        assert text(page, "[data-slot=q1-log]") == str(results["q1"]["log"])
        assert text(page, "[data-slot=q1-model]") == str(results["q1"]["model"])
        assert page.evaluate("document.querySelectorAll('#grid .g-meet').length") == len(results["meetings"]) > 0
        assert page.evaluate("document.querySelectorAll('#guesses-1 .d-dot').length") == 3
        assert page.evaluate("document.querySelectorAll('#guesses-2 .d-dot').length") == 2
        assert page.evaluate("document.querySelectorAll('table.top tbody tr').length") == 4
        assert "Ayla (you)" in text(page, "table.top")
        times = page.evaluate("[...document.querySelectorAll('table.top tbody tr td:last-child')].map((c) => c.textContent)")
        assert times == ["–" if r["answered_s"] is None else f"{r['answered_s']:.3f} s" for r in results["leaderboard"]]
        assert all(re.fullmatch(r"\d+\.\d{3} s", t) for t in times if t != "–"), times   # to the millisecond
        assert "–" in times and any(t.endswith(" s") for t in times)       # Nigar never answered
        assert text(page, "[data-view=revealed] [data-slot=from]") == baku(results["window"]["S"])
        assert page.evaluate("document.querySelectorAll('#guesses-1 .d-you-label').length") == 1
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        assert not page.problems(), page.problems()

        page.send("Network.clearBrowserCookies")                          # a phone that did not play
        page.open("about:blank", cdp.PHONE)                                 # the same address again would not reload
        assert page.open(f"{url}/#game", cdp.PHONE, results_shown)
        assert shown(page, "[data-view=revealed] .if-not-joined") and not shown(page, ".you")
        assert "(you)" not in text(page, "table.top")
        assert page.evaluate("document.querySelectorAll('#guesses-1 .d-you-label').length") == 0
        assert not page.problems(), page.problems()


def test_after_stop_a_phone_that_did_not_join_sees_the_countdown_but_no_form(day_app):
    game = day_app.state.game
    ready(game)
    game.start()
    time.sleep(1.1)
    game.stop()                                       # no event loop here: no deadline timer, Guessing stays
    with serving(day_app) as url, browser() as page:
        assert page.open(f"{url}/#game", cdp.PHONE, view_is("guessing"))
        assert shown(page, "[data-view=guessing] .say.if-not-joined")
        assert not shown(page, "form.answer")
        assert until(page, slot_text_is("left", r"^[01]:\d\d$"))
        assert not page.problems(), page.problems()


def test_the_admin_page_runs_a_game_and_shows_the_join_screen(settings):
    app = create_app(settings, background=False)
    game = app.state.game
    ready(game)
    state_is = lambda name: f"document.querySelector('[data-f=state]').textContent === {name!r}"  # noqa: E731
    with serving(app) as url, browser() as page:
        assert page.open(f"{url}/admin/", cdp.PROJECTOR, "!document.querySelector('#signin').hidden")
        fill(page, "#token", "not-the-token")
        click(page, "#signin button[type=submit]")
        assert until(page, "!document.querySelector('#token-error').hidden")
        assert "not the admin token" in text(page, "#token-error")
        refused = page.problems()                                           # the browser logs the 401
        assert len(refused) == 1 and "status of 401" in refused[0], refused
        fill(page, "#token", TOKEN)
        click(page, "#signin button[type=submit]")
        assert until(page, "!document.querySelector('#console').hidden && " + state_is("Lobby"))
        assert page.evaluate("sessionStorage.getItem('rush.admin')") == TOKEN   # in this tab only ...
        assert page.evaluate("location.href") == f"{url}/admin/"               # ... never in the address
        assert page.evaluate("document.querySelector('#token').value") == ""
        pin = game.row["pin"]
        assert text(page, "[data-f=pin]") == f"{pin[:3]} {pin[3:]}"
        assert until(page, "document.querySelector('[data-f=qr-small] path') !== null")
        assert page.evaluate("document.querySelector('[data-f=link]').href") == f"{url}/#game&pin={pin}"
        assert page.evaluate("document.querySelector('[data-act=start]').classList.contains('primary')")
        assert not shown(page, "[data-f=timer]")                            # no timer in Lobby

        assert until(page, "/^\\d\\d:\\d\\d:\\d\\d$/.test(document.querySelector('#clock').textContent)")
        ready(game)
        click(page, "[data-act=start]")
        assert until(page, state_is("Running"))
        assert page.evaluate("document.querySelector('[data-act=start]').disabled")
        # Projected, the page must not show the second of Start or Stop: no seconds while secret.
        assert until(page, "/^\\d\\d:\\d\\d$/.test(document.querySelector('#clock').textContent)")
        assert re.fullmatch(r"Start: done at \d\d:\d\d\.", text(page, "[data-f=action]")), text(page, "[data-f=action]")
        assert until(page, "document.querySelector('[data-f=timer-value]').textContent === '0:01'")   # counting up
        assert text(page, "[data-f=timer-label]") == "Running for"
        time.sleep(1.2)                                                     # at least one whole counted second
        click(page, "[data-act=stop]")
        assert until(page, state_is("Guessing"))
        assert until(page, "document.querySelector('[data-f=timer-label]').textContent === 'Answers close in'")
        assert re.fullmatch(r"0:[0-3]\d", text(page, "[data-f=timer-value]")), text(page, "[data-f=timer-value]")
        ran = (game.row["stop_us"] - game.row["start_us"]) // US
        assert text(page, "[data-f=timer-note]") == f"The game ran for 0:{ran:02d}."
        assert text(page, "[data-f=window]") == "shown at Reveal"
        assert re.fullmatch(r"Stop: done at \d\d:\d\d\.", text(page, "[data-f=action]")), text(page, "[data-f=action]")
        assert page.evaluate("document.querySelector('[data-f=show-results]').disabled")

        click(page, "[data-act=discard]")                                   # asks first ...
        assert until(page, "document.querySelector('#confirm').open")
        assert text(page, "#confirm-text").startswith(f"Discard game {game.game_id}?")
        click(page, "[data-f=confirm-no]")                                  # ... and "Keep it" keeps it
        assert until(page, "!document.querySelector('#confirm').open")
        assert game.state == "guessing"
        click(page, "[data-act=discard]")
        assert until(page, "document.querySelector('#confirm').open")
        click(page, "[data-f=confirm-yes]")
        assert until(page, state_is("Discarded"))
        assert game.state == "discarded"
        assert until(page, "/^\\d\\d:\\d\\d:\\d\\d$/.test(document.querySelector('#clock').textContent)")   # seconds again
        click(page, "[data-act=new-game]")
        assert until(page, "document.querySelector('#confirm').open")
        click(page, "[data-f=confirm-yes]")
        assert until(page, state_is("Lobby"))
        new_pin = game.row["pin"]
        assert until(page, f"document.querySelector('[data-f=link]').href.endsWith('pin={new_pin}')")

        click(page, "[data-f=show-stage]", gesture=True)    # as a presenter's click (headless refuses full screen)
        assert until(page, "!document.querySelector('#stage').hidden")
        assert text(page, "[data-f=stage-pin]") == f"{new_pin[:3]} {new_pin[3:]}"
        assert page.evaluate("document.querySelector('[data-f=qr-big] path').getAttribute('d').length") > 1000
        seen = " ".join(page.evaluate("document.querySelector('#stage').innerText").split())     # what shows
        assert seen == f"127.0.0.1:{url.rsplit(':', 1)[1]} PIN {new_pin[:3]} {new_pin[3:]} 0 players have joined Close"
        page.evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
        assert until(page, "document.querySelector('#stage').hidden")
        assert until(page, "document.activeElement.dataset.f === 'show-stage'")     # focus back on its button,
        # once full screen is left (Chromium on Linux grants it here; headless Chrome on Windows does not)
        assert page.problems() == refused, page.problems()


def test_after_reveal_the_admin_page_shows_everybody_on_the_projector(day_app):
    play_in_the_past(day_app, {f"P{i:02d}": (5 + i % 3, None if i % 4 == 3 else 2) for i in range(18)})
    results = day_app.state.game.results()
    state_is = lambda name: f"document.querySelector('[data-f=state]').textContent === {name!r}"  # noqa: E731
    with serving(day_app) as url, browser() as page:
        assert page.open(f"{url}/admin/", cdp.PROJECTOR, "!document.querySelector('#signin').hidden")
        fill(page, "#token", TOKEN)
        click(page, "#signin button[type=submit]")
        assert until(page, state_is("Revealed"))
        assert until(page, "!document.querySelector('[data-f=show-results]').disabled")
        click(page, "[data-f=show-results]", gesture=True)
        assert until(page, "!document.querySelector('#board').hidden")
        assert page.evaluate("document.querySelectorAll('#board table').length") == 2      # 16 to a column
        assert page.evaluate("document.querySelectorAll('#board tbody tr').length") == 18   # everybody
        first = page.evaluate("[...document.querySelector('#board tbody tr').children].map((c) => c.textContent)")
        row = results["leaderboard"][0]
        want = [str(row["rank"]), row["nickname"], str(row["answer1"]), "–" if row["answer2"] is None else str(row["answer2"]),
                f"{row['total']:,}", f"{row['answered_s']:.3f} s"]
        assert first == want, (first, want)
        q1 = results["q1"]
        assert f"Question 1: {q1['log']} (model {q1['model']})" in text(page, "[data-f=board-answers]")
        assert page.evaluate("getComputedStyle(document.querySelector('#board .right')).color") == "rgb(192, 0, 0)"   # signal red
        page.evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
        assert until(page, "document.querySelector('#board').hidden")
        assert until(page, "document.activeElement.dataset.f === 'show-results'")   # focus back on its button
        assert not page.problems(), page.problems()


def test_the_console_check_sees_a_csp_violation():
    with browser() as page:
        page.open("data:text/html,<meta http-equiv='Content-Security-Policy' content=\"script-src 'none'\">"
                  "<script>1</script>", cdp.PHONE)
        time.sleep(0.5)
        assert any("Content Security Policy" in p for p in page.problems()), page.events[-5:]
