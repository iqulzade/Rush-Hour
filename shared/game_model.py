"""The game's model: what to expect in a game window [S, E) of whole seconds.

A starts at s = 2 (mod 4) and B at s = 0 (mod 6) (OnCalendar=*:*:02/4 and *:*:00/6).
Both start in the same second exactly when s = 6 (mod 12): gcd(4, 6) = 2 divides
2 - 0, and the common solution is unique mod lcm(4, 6) = 12.
C runs once in every 10-second slot [10k, 10k + 10), in a uniformly random second of
it (OnCalendar=*:*:00/10, RandomizedDelaySec=10s), so each second s is C's start with
probability 1/10, also in slots the window cuts.

s is counted on the cron server's clock (event time). Unix time works: 60 is a
multiple of 4, 6, 10 and 12, and Baku is a whole number of hours from UTC.

Scoring uses the server's real counts; these numbers are only shown at Reveal.
"""

from fractions import Fraction


def count(lo, hi, r, m):
    """Number of whole seconds s with lo <= s < hi and s = r (mod m)."""
    if not all(isinstance(x, int) for x in (lo, hi, r, m)):
        raise TypeError("lo, hi, r and m must be whole numbers")
    if hi < lo:
        raise ValueError("the window must have S <= E")
    return (hi - 1 - r) // m - (lo - 1 - r) // m


def q1(S, E):
    """Question 1, exact: seconds s in [S, E) with s = 6 (mod 12), the seconds in
    which A and B both start."""
    return count(S, E, 6, 12)


def q2_expected(S, E):
    """Question 2, expected value: (number of s in [S, E) with s = 2 (mod 4) or
    s = 0 (mod 6)) / 10, the expected number of C starts in a second where A or B
    starts. The "or" is counted by inclusion-exclusion: A and B together = 6 (mod 12)."""
    a_or_b = count(S, E, 2, 4) + count(S, E, 0, 6) - count(S, E, 6, 12)
    return Fraction(a_or_b, 10)
