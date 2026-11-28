"""The HTTP API: joining, answering, the admin token, rate limits and restarts
(FastAPI's TestClient, a fake clock, a temporary database, no NATS)."""

import re

import pytest
from conftest import AUTH, TOKEN, US, heartbeat_msg, ready, start_msg
from fastapi.testclient import TestClient

from app import security


@pytest.fixture
def app(make_app):
    app = make_app()
    ready(app.state.game)
    return app


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def pin_of(client):
    return client.get("/api/admin/status", headers=AUTH).json()["pin"]


def join(client, nickname, pin=None):
    return client.post("/api/join", json={"pin": pin or pin_of(client), "nickname": nickname})


def player(app, client, nickname):
    """Another phone: its own client and cookie, joined to the game."""
    phone = TestClient(app)
    assert join(phone, nickname, pin_of(client)).status_code == 200
    return phone


def admin(client, action):
    return client.post(f"/api/admin/{action}", headers=AUTH)


def to_guessing(app, client):
    assert admin(client, "start").status_code == 200
    app.state.game.now_us.advance(60.3)
    assert admin(client, "stop").status_code == 200


def to_revealed(app, client):
    to_guessing(app, client)
    game = app.state.game
    game.now_us.advance(60)
    game.lock_if_due()
    game.set_watermark(game.row["stop_us"] + 2 * US)
    assert admin(client, "reveal").status_code == 200


# ---- joining ----------------------------------------------------------------------------

def test_join_sets_a_signed_cookie(client):
    r = join(client, "Şəhla")                         # letters in any language
    assert r.status_code == 200 and r.json()["nickname"] == "Şəhla"
    cookie = r.cookies[security.COOKIE]
    assert security.verify(cookie, client.app.state.settings.cookie_key)
    assert client.get("/api/me").json()["nickname"] == "Şəhla"


@pytest.mark.parametrize("body, status", [
    ({"pin": "000000", "nickname": "Ayla"}, 403),     # wrong PIN (unless it is the PIN)
    ({"pin": "12345", "nickname": "Ayla"}, 422),      # not 6 digits
    ({"pin": 123456, "nickname": "Ayla"}, 422),       # not a string
    ({"nickname": "Ayla"}, 422),
    ({"pin": "PIN", "nickname": "Ayla", "admin": True}, 422),   # unknown fields refused
])
def test_join_refusals(client, body, status):
    if body.get("pin") == "000000" and pin_of(client) == "000000":
        body["pin"] = "000001"
    if body.get("pin") == "PIN":
        body["pin"] = pin_of(client)
    assert client.post("/api/join", json=body).status_code == status


@pytest.mark.parametrize("nickname", ["", "   ", "x" * 17, "<b>", "Ayla\x00", "a/b", "Ay​la"])
def test_bad_nicknames(client, nickname):
    assert join(client, nickname).status_code == 422


def test_spaces_in_nicknames_are_collapsed(client):
    assert join(client, "  Ay \n\t la ").json()["nickname"] == "Ay la"


def test_nicknames_are_unique_ignoring_case(app, client):
    assert join(client, "Ayla").status_code == 200
    phone = TestClient(app)
    assert join(phone, "  AYLA ", pin_of(client)).status_code == 409


def test_joining_closes_at_stop(app, client):
    assert join(client, "Early").status_code == 200
    assert admin(client, "start").status_code == 200
    assert player(app, client, "During")              # still open while Running
    app.state.game.now_us.advance(30)
    assert admin(client, "stop").status_code == 200
    assert join(TestClient(app), "Late", pin_of(client)).status_code == 409


# ---- answering ----------------------------------------------------------------------------

def test_answers_only_while_guessing_and_once(app, client):
    phone = player(app, client, "Ayla")
    assert phone.post("/api/answer", json={"question": 1, "value": 5}).status_code == 409   # Lobby
    assert admin(client, "start").status_code == 200
    assert phone.post("/api/answer", json={"question": 1, "value": 5}).status_code == 409   # Running
    app.state.game.now_us.advance(60.3)
    assert admin(client, "stop").status_code == 200
    r = phone.post("/api/answer", json={"question": 1, "value": 5})
    assert r.status_code == 200 and r.json()["received_us"] == app.state.game.now_us()
    assert phone.post("/api/answer", json={"question": 1, "value": 6}).status_code == 409   # once
    assert phone.get("/api/me").json()["answers"] == {"1": 5}                            # unchanged
    app.state.game.now_us.advance(60)                                                    # deadline
    assert phone.post("/api/answer", json={"question": 2, "value": 7}).status_code == 409


@pytest.mark.parametrize("body", [
    {"question": 1, "value": True}, {"question": 1, "value": 5.0}, {"question": 1, "value": "5"},
    {"question": 1, "value": -1}, {"question": 1, "value": 10000}, {"question": 3, "value": 5},
    {"question": True, "value": 5}, {"question": 1}, {"question": 1, "value": 5, "extra": 1},
])
def test_only_whole_numbers_0_to_9999_for_question_1_or_2(app, client, body):
    phone = player(app, client, "Ayla")
    to_guessing(app, client)
    assert phone.post("/api/answer", json=body).status_code == 422


def test_answers_need_a_valid_player_cookie(app, client):
    to_guessing(app, client)
    assert TestClient(app).post("/api/answer", json={"question": 1, "value": 5}).status_code == 401
    forged = TestClient(app, cookies={security.COOKIE: "someone.AAAA"})
    assert forged.post("/api/answer", json={"question": 1, "value": 5}).status_code == 401


def test_the_join_qr_carries_the_pin_in_the_link_fragment(app, client):
    assert client.get("/api/admin/qr").status_code == 401
    r = client.get("/api/admin/qr", headers=AUTH).json()
    pin = app.state.game.row["pin"]
    assert r["link"] == f"http://testserver/#game&pin={pin}"   # a local run links itself
    assert r["size"] == 29                                       # version 3 at error correction M
    squares = re.findall(r"M(\d+),(\d+)h1v1h-1z", r["path"])
    assert "".join(f"M{x},{y}h1v1h-1z" for x, y in squares) == r["path"]   # only unit squares
    dark = {(int(x), int(y)) for x, y in squares}
    n = r["size"]
    for x0, y0 in ((0, 0), (n - 7, 0), (0, n - 7)):             # the three finder patterns
        for y in range(7):
            for x in range(7):
                assert ((x0 + x, y0 + y) in dark) == (max(abs(x - 3), abs(y - 3)) != 2), (x0, y0, x, y)
    to_revealed(app, client)
    admin(client, "new-game")
    assert client.get("/api/admin/qr", headers=AUTH).json()["link"].endswith(f"pin={app.state.game.row['pin']}")


def test_api_me_without_a_cookie_says_not_joined_and_refuses_a_forged_one(app, client):
    """The page asks on every load, so a phone that never joined gets a plain answer, not an
    error; a cookie that does not verify is refused as before."""
    r = TestClient(app).get("/api/me")
    assert r.status_code == 200 and r.json()["type"] == "me" and r.json()["joined"] is False
    assert set(r.json()) == {"type", "joined", "server_time_us"}
    forged = TestClient(app, cookies={security.COOKIE: "someone.AAAA"})
    assert forged.get("/api/me").status_code == 401
    assert player(app, client, "Ayla").get("/api/me").json()["joined"] is True


def test_results_and_scores_only_after_reveal(app, client):
    phone = player(app, client, "Ayla")
    assert client.get("/api/results").status_code == 404
    to_guessing(app, client)
    assert phone.post("/api/answer", json={"question": 1, "value": 0}).status_code == 200
    assert "score" not in phone.get("/api/me").json()
    assert client.get("/api/results").status_code == 404
    game = app.state.game
    game.now_us.advance(60)
    game.lock_if_due()
    game.set_watermark(game.row["stop_us"] + 2 * US)
    assert admin(client, "reveal").status_code == 200
    results = client.get("/api/results").json()
    # No A or B start was stored in this test, so the log differs from the model: both are
    # shown, and every scheduled second with no start is listed (never hidden).
    q1, (S, E) = results["q1"], (results["window"]["S"], results["window"]["E"])
    assert results["type"] == "results" and q1["log"] == 0 and q1["model"] > 0 and q1["differs"]
    assert len(results["missing"]) == sum(s % 4 == 2 for s in range(S, E)) + sum(s % 6 == 0 for s in range(S, E))
    assert phone.get("/api/me").json()["score"] == {"rank": 1, "score1": 1000, "score2": 0, "total": 1000}


# ---- admin ------------------------------------------------------------------------------

@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN},
                                     {"Authorization": f"Basic {TOKEN}"},
                                     {"Authorization": "Bearer é".encode("latin-1")}])   # not ASCII
def test_admin_needs_the_token(client, headers):
    assert client.get("/api/admin/status", headers=headers).status_code == 401
    assert client.post("/api/admin/start", headers=headers).status_code == 401


def test_admin_status_shows_no_counts_before_reveal(app, client):
    to_guessing(app, client)
    status = client.get("/api/admin/status", headers=AUTH).json()
    assert not {"q1", "q2", "results", "events_stored", "event_age_ms"} & (status.keys() | status["ingest"].keys())
    assert status["watermark_us"] is None and status["watermark_lag_s"] is None


@pytest.mark.parametrize("state", ["running", "guessing", "locked"])
def test_admin_status_does_not_move_with_a_b_c_starts_during_a_game(app, client, state):
    game, ingest = app.state.game, app.state.ingest
    assert admin(client, "start").status_code == 200
    game.now_us.advance(30)
    if state != "running":
        assert admin(client, "stop").status_code == 200
    if state == "locked":
        game.now_us.advance(60)
        game.lock_if_due()
    assert game.state == state
    first, end = game.row["start_us"] // US, (game.row["stop_us"] or game.now_us()) // US
    starts = sorted([(s * US + 9_000, "a") for s in range(first, end) if s % 4 == 2]
                    + [(s * US + 20_000, "b") for s in range(first, end) if s % 6 == 0]
                    + [(s * US + 400_000, "c") for s in range(first, end) if s % 10 == 7])
    early, later = starts[:5], starts[5:]
    ingest.handle([start_msg(job, ts) for ts, job in early] + [heartbeat_msg(early[-1][0])])
    before = client.get("/api/admin/status", headers=AUTH).json()
    assert before["late_warning"] is None and len(later) >= 9
    for ts, job in later:                             # each with its own heartbeat
        ingest.handle([start_msg(job, ts), heartbeat_msg(ts)])
        assert client.get("/api/admin/status", headers=AUTH).json() == before


def test_start_is_refused_without_a_good_clock(app, client):
    app.state.game.set_offset(0.0015, app.state.game.now_us())
    r = admin(client, "start")
    assert r.status_code == 409 and "+1.500 ms" in r.json()["error"]


def test_the_admin_page_says_why_start_is_refused(app, client):
    status = client.get("/api/admin/status", headers=AUTH).json()
    assert status["start_refused"] is None and status["can"]["start"] and status["watermark_lag_s"] == 0
    app.state.game.now_us.advance(14.2)                # job-agent's reader has stalled
    reason = "Start needs job-agent's watermark at most 10 s old; it is 14.2 s old"
    status = client.get("/api/admin/status", headers=AUTH).json()
    assert status["start_refused"] == reason and not status["can"]["start"]
    assert status["watermark_lag_s"] == 14.2
    r = admin(client, "start")
    assert (r.status_code, r.json()["error"]) == (409, reason)
    assert client.get("/api/state").json()["state"] == "lobby"
    app.state.ingest.handle([heartbeat_msg(app.state.game.now_us())])      # it reads again
    assert admin(client, "start").json()["start_refused"] is None


# ---- hardening from the security review ----------------------------------------------------

def test_bodies_over_4_kb_are_refused_before_they_are_read(client):
    r = client.post("/api/join", content=b'{"pin": "' + b"1" * 5000 + b'"}',
                    headers={"content-type": "application/json"})
    assert r.status_code == 413


def test_a_422_names_the_field_but_never_echoes_the_input(client):
    r = client.post("/api/join", json={"pin": pin_of(client), "nickname": "x" * 64 + "SECRET"})
    assert r.status_code == 422 and "SECRET" not in r.text and "input" not in r.text
    assert r.json()["fields"][0]["field"] == "nickname"


@pytest.mark.parametrize("path", ["/api/state", "/api/admin/status"])
def test_security_headers_on_every_api_response(client, path):
    r = client.get(path)                              # admin without a token: a 401, still headed
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert r.headers.get_list("cache-control") == ["no-store"]


def test_one_ip_may_read_the_state_more_than_300_times_a_minute(client):
    assert {client.get("/api/state").status_code for _ in range(301)} == {200}


def test_api_me_is_limited_per_player_not_per_ip(app, client):
    ayla, kamal = player(app, client, "Ayla"), player(app, client, "Kamal")
    codes = [ayla.get("/api/me").status_code for _ in range(301)]
    assert codes[:300] == [200] * 300 and codes[300] == 429
    assert kamal.get("/api/me").status_code == 200    # same IP, its own budget


def test_wrong_admin_tokens_are_limited_but_the_right_one_always_works(client):
    wrong = {"Authorization": "Bearer wrong"}
    codes = [client.get("/api/admin/status", headers=wrong).status_code for _ in range(12)]
    assert codes == [401] * 10 + [429] * 2
    assert client.get("/api/admin/status", headers=AUTH).status_code == 200


def test_security_events_are_logged_without_secrets(app, client, caplog):
    caplog.set_level("INFO")
    client.get("/api/admin/status", headers={"Authorization": "Bearer guess-1234"})
    client.post("/api/join", json={"pin": "000001" if pin_of(client) == "000000" else "000000",
                                   "nickname": "Ayla"})
    text = caplog.text
    assert "wrong admin token from testclient on /api/admin/status" in text
    assert "refused POST /api/join from testclient: wrong PIN" in text
    assert "guess-1234" not in text and TOKEN not in text and pin_of(client) not in text


def test_look_alike_nicknames_are_folded(app, client):
    assert join(client, "Ayla").status_code == 200
    phone = TestClient(app)
    r = join(phone, "Ａｙｌａ", pin_of(client))      # fullwidth "Ayla"
    assert r.status_code == 409
    assert join(TestClient(app), "Ｋａｍａｌ", pin_of(client)).json()["nickname"] == "Kamal"


def test_discard_over_the_api(app, client):
    assert admin(client, "start").status_code == 200
    r = admin(client, "discard")
    assert r.status_code == 200 and r.json()["state"] == "discarded" and r.json()["can"]["new_game"]
    assert client.get("/api/results").json()["error"] == "no results: the game was discarded"
    assert admin(client, "discard").status_code == 409
    assert admin(client, "new-game").json()["state"] == "lobby"


# ---- rate limits and restarts --------------------------------------------------------------

def test_join_is_limited_to_120_a_minute_per_client(client):
    wrong = "000001" if pin_of(client) == "000000" else "000000"
    codes = [client.post("/api/join", json={"pin": wrong, "nickname": f"n{i}"}).status_code
             for i in range(121)]
    assert codes[:120] == [403] * 120 and codes[120] == 429


def test_a_restart_keeps_the_game(make_app, clock):
    first = make_app()
    ready(first.state.game)
    with TestClient(first) as c:
        assert join(c, "Ayla").status_code == 200
        to_guessing(first, c)
        game_id = first.state.game.game_id
    clock.advance(61)                                 # down past the deadline
    second = make_app()
    with TestClient(second) as c:
        status = c.get("/api/admin/status", headers=AUTH).json()
        assert (status["game_id"], status["state"], status["players"]) == (game_id, "locked", 1)
