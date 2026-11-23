"""check_starts.py: the C slot rule and the A/B stamp delay, on real stamps from 23 Nov.

The slot rule exists only in check_starts.py, to check the timers. The game counts every
start in the second its journal stamp falls in.
"""

import pytest

from check_starts import LATE_US, US, c_runs_per_slot, stamp_delay_us

# C stamps (us) from  job_agent.py --scan  on 23 Nov around the three slots whose run was
# stamped just after the slot ended, from 3 slots before the empty slot to 4 after it.
# The empty slot's run is the first stamp of the slot after it.
CROSSINGS = {
    1795429680: [1795429658187653, 1795429661838257, 1795429677948862,      # 14:28:00
                 1795429690005802, 1795429699402931,
                 1795429704610156, 1795429711022160, 1795429723119817],
    1795430120: [1795430096290841, 1795430109286918, 1795430113868092,      # 14:35:20
                 1795430130005902, 1795430137005027,
                 1795430147701800, 1795430154789833, 1795430165829098],
    1795438610: [1795438582495831, 1795438590204660, 1795438607080319,      # 16:56:50
                 1795438620003522, 1795438629322917,
                 1795438639593939, 1795438647014504, 1795438653163997],
}
LATE = {1795429680: (1795429690005802, 5.802),
        1795430120: (1795430130005902, 5.902),
        1795438610: (1795438620003522, 3.522)}
STAMPS = CROSSINGS[1795429680]
RUN = 1795429690005802            # the 14:28:00 slot's run, stamped 5.8 ms after 14:28:10


@pytest.mark.parametrize("empty", sorted(CROSSINGS))
def test_run_stamped_just_after_its_slot_counts_for_its_slot(empty):
    # 6 slots from 20 s before the empty slot; 16:56:30's run, stamped 204.7 ms into its
    # own slot, is an ordinary early run and stays where it is.
    slots, bad, late = c_runs_per_slot(CROSSINGS[empty], empty - 20, empty + 40)
    t, ms = LATE[empty]
    assert (slots, bad) == (6, [])
    assert late == [(t, pytest.approx(ms))]


def test_crossing_at_the_window_start():
    # The window starts at 14:28:10: the empty slot lies just before it.
    assert c_runs_per_slot(STAMPS, 1795429690, 1795429720) == (3, [], [(RUN, pytest.approx(5.802))])


def test_crossing_at_the_window_end():
    # The window ends at 14:28:10: the late stamp lies just after it.
    assert c_runs_per_slot(STAMPS, 1795429660, 1795429690) == (3, [], [(RUN, pytest.approx(5.802))])


def test_skipped_run_fails():
    # Without 14:28:10's own run, one of the two slots really had no run.
    stamps = [t for t in STAMPS if t != 1795429699402931]
    assert c_runs_per_slot(stamps, 1795429660, 1795429720) == (6, [1795429680], [])


def test_two_runs_in_one_slot_fail():
    stamps = STAMPS + [1795429712500000]               # a second run in the 14:28:30 slot
    slots, bad, late = c_runs_per_slot(stamps, 1795429660, 1795429720)
    assert (slots, bad, len(late)) == (6, [1795429710], 1)


@pytest.mark.parametrize("after_us, counted", [(999_999, True), (LATE_US, False), (1_200_000, False)])
def test_a_stamp_one_second_or_more_late_fails(after_us, counted):
    stamps = [1795429690 * US + after_us if t == RUN else t for t in STAMPS]
    slots, bad, late = c_runs_per_slot(stamps, 1795429660, 1795429720)
    if counted:
        assert (bad, len(late)) == ([], 1)
    else:
        assert (bad, late) == ([1795429680, 1795429690], [])


@pytest.mark.parametrize("job, ts_us, delay_us", [
    ("a", 1795429682009056, 9_056),        # A at 14:28:02, stamped 9.1 ms later (real)
    ("b", 1795434930502411, 502_411),      # B at 15:55:30, the slowest stamp on 23 Nov (real)
    ("a", 1795429683200000, 1_200_000),    # A due at 14:28:02, stamped in the next second
    ("b", 1795429681500000, 1_500_000),    # B due at 14:28:00, stamped in the next second
])
def test_stamp_delay(job, ts_us, delay_us):
    assert stamp_delay_us(job, ts_us) == delay_us
