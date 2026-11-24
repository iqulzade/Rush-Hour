"""tools/check_stream.py: the lateness report on made-up stamps (no stream, no secrets)."""

import asyncio

import pytest

import check_stream
from check_stream import US, delays, report

T = 1_795_440_000          # = 0 (mod 12): B is due alone here, A alone at T + 2 and T + 10,
                           # and both at T + 6
STARTS = [("b", T * US + 9_000), ("a", (T + 2) * US + 8_000), ("a", (T + 6) * US + 9_000),
          ("b", (T + 6) * US + 532_900), ("a", (T + 10) * US + 152_800),
          ("b", (T + 12) * US + 1_200_000)]       # due at T + 12, stamped in the next second
AGENT_START = {(T + 20) * US}                     # less than 10 s after the last two


def test_delays_are_from_the_due_second_latest_first():
    assert delays(STARTS, AGENT_START) == [
        (1200.0, "B", T + 12, False, True),
        (532.9, "B", T + 6, True, False),
        (152.8, "A", T + 10, False, True),
        (9.0, "B", T, False, False),
        (9.0, "A", T + 6, True, False),
        (8.0, "A", T + 2, False, False)]


def test_the_report_counts_groups_limits_and_shared_seconds():
    out = report(delays(STARTS, AGENT_START))
    rows = {x[:28].strip(): x[28:].split() for x in out if x[:28].strip()}
    assert rows["A, alone in its second"] == ["2", "80.4", "8.0", "152.8", "1", "0", "0"]
    assert rows["B, shared second"] == ["1", "532.9", "532.9", "532.9", "1", "1", "0"]
    assert rows["all"] == ["6", "80.9", "532.9", "1200.0", "3", "2", "1"]
    assert rows["all, no deploy near"] == ["4", "9.0", "9.0", "532.9", "1", "1", "0"]
    assert out[-3:] == [
        "of the 20 latest with no deploy near, 2 of 4 (50 %) are in a shared second",
        "of the 1 over 100 ms with no deploy near, 1 of 1 (100 %) are in a shared second",
        "of all with no deploy near, 2 of 4 (50 %) are in a shared second"]
    assert sum("(deploy)" in x for x in out) == 2


@pytest.mark.parametrize("argv", [["x"], ["x", "starts"], ["x", "starts", "1"], ["x", "lateness", "1", "2"],
                                  ["x", "delete", "1", "2"]])
def test_wrong_arguments_load_no_secrets(monkeypatch, argv):
    monkeypatch.setattr(check_stream, "load_secrets", lambda: pytest.fail("secrets were loaded"))
    with pytest.raises(SystemExit):
        check_stream.main(argv)


def test_a_failed_login_shows_only_the_error_type(monkeypatch, capsys):
    async def connect(*args, **kwargs):
        raise RuntimeError(f"rejected password {kwargs['password']}")
    monkeypatch.setenv("NATS_APP_PASSWORD", "s3cret-value")
    monkeypatch.setattr(check_stream.nats, "connect", connect)
    with pytest.raises(SystemExit) as err:
        asyncio.run(check_stream.lateness(24))
    shown = str(err.value) + "".join(capsys.readouterr())
    assert "RuntimeError" in shown and "s3cret" not in shown
