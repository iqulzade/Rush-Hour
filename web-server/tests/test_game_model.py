"""game_model.py against brute force: plain loops over the seconds of each window."""

import random
from fractions import Fraction

import pytest

from game_model import count, q1, q2_expected

NOW = 1_795_440_434   # a real second on the cron server (Mon 23 Nov 2026 17:27:14 Baku)


def a_starts(s):
    return s % 4 == 2   # OnCalendar=*:*:02/4


def b_starts(s):
    return s % 6 == 0   # OnCalendar=*:*:00/6


def brute_q1(S, E):
    """Seconds in which A and B both start, straight from the two timer schedules."""
    return sum(1 for s in range(S, E) if a_starts(s) and b_starts(s))


def brute_q2(S, E):
    """Expected C hits by listing C's possible starts: in every 10-second slot that
    meets [S, E), C starts in each of the slot's 10 seconds with probability 1/10.
    Seconds of a cut slot that fall outside the window count nothing."""
    total = Fraction(0)
    if E <= S:
        return total
    for k in range(S // 10, (E - 1) // 10 + 1):
        for d in range(10):
            s = 10 * k + d
            if S <= s < E and (a_starts(s) or b_starts(s)):
                total += Fraction(1, 10)
    return total


def windows():
    rng = random.Random(301)
    out = []
    for _ in range(1500):                       # anywhere, up to 15 minutes long
        S = rng.randrange(NOW - 86_400, NOW + 86_400)
        out.append((S, S + rng.randrange(0, 900)))
    for _ in range(300):                        # cross a minute boundary
        m = rng.randrange(NOW // 60 - 1000, NOW // 60 + 1000) * 60
        out.append((m - rng.randrange(1, 60), m + rng.randrange(1, 60)))
    for _ in range(300):                        # cut a C slot at both ends
        base = rng.randrange(NOW - 86_400, NOW + 86_400) // 10 * 10
        S = base + rng.randrange(1, 10)
        E = base + 10 * rng.randrange(1, 30) + rng.randrange(1, 10)
        out.append((S, E))
    out += [(NOW, NOW), (0, 0), (0, 60), (6, 7), (7, 18), (59, 61), (-125, 47)]
    return out


@pytest.mark.parametrize("S,E", windows())
def test_q1_and_q2_against_brute_force(S, E):
    assert q1(S, E) == brute_q1(S, E)
    assert q2_expected(S, E) == brute_q2(S, E)


def test_meeting_seconds_are_6_18_30_42_54():
    assert [s for s in range(60) if a_starts(s) and b_starts(s)] == [6, 18, 30, 42, 54]


def test_any_60_seconds_hold_5_meetings_and_2_expected_c_hits():
    rng = random.Random(4)
    for S in [0, 1, 59, NOW] + [rng.randrange(-10**9, 10**9) for _ in range(200)]:
        assert q1(S, S + 60) == 5
        assert q2_expected(S, S + 60) == 2      # 20 seconds of 60, times 1/10


def test_bad_windows_are_refused():
    with pytest.raises(ValueError):
        q1(10, 9)
    with pytest.raises(TypeError):
        q2_expected(1.5, 9)
    with pytest.raises(TypeError):
        count(0, 10, 6, 12.0)
