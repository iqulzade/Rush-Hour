"""clock.py's parser of `w32tm /stripchart ... /dataonly` (the Start gate depends on it),
and config.py's errors, which name a variable but never show its value."""

import pytest

from app import clock, config

REAL = """Tracking 10.13.2.4 [10.13.2.4:123].
Collecting 1 samples.
The current time is 11/23/2026 7:23:53 PM.
19:23:53, -00.0001742s
"""


@pytest.mark.parametrize("output, want", [
    (REAL, -0.0001742),                                         # the output seen on 23 Nov
    (REAL.replace("-00.0001742", "+00.0002113"), 0.0002113),
    (REAL + "19:23:54, +00.0000500s\n", 0.00005),              # several samples: the last one
    (REAL.replace("-00.0001742s", "error: 0x800705B4"), None),  # a failed sample
    ("The following error occurred: The RPC server is unavailable.\n", None),
    ("", None),
])
def test_parse(output, want):
    assert clock.parse(output) == (pytest.approx(want) if want is not None else None)


def test_config_errors_name_the_variable_but_not_the_value(monkeypatch):
    monkeypatch.setenv("NATS_APP_PASSWORD", "shortsecret")
    monkeypatch.setenv("RUSH_ADMIN_TOKEN", "t" * 40)
    monkeypatch.setenv("RUSH_COOKIE_KEY", "ab" * 32)
    with pytest.raises(config.ConfigError) as err:
        config.from_env()
    assert "NATS_APP_PASSWORD" in str(err.value) and "shortsecret" not in str(err.value)
    monkeypatch.setenv("NATS_APP_PASSWORD", "p" * 20)
    monkeypatch.setenv("RUSH_COOKIE_KEY", "zz" * 32)
    with pytest.raises(config.ConfigError) as err:
        config.from_env()
    assert str(err.value) == "RUSH_COOKIE_KEY must be hexadecimal"
    monkeypatch.setenv("RUSH_COOKIE_KEY", "ab" * 32)
    settings = config.from_env()
    assert "p" * 20 not in repr(settings) and "t" * 40 not in repr(settings)
