"""The contact harness, and the batter it says the game produces.

`tools/calibrate_contact.py` is the instrument the quantile anchors in
`tools/sim.py` and `contact_audio.EV_CALIBRATION` are read off. What is guarded
here is that the instrument is one: the same arguments always give the same
swings, however they are run.
"""

import functools

import pytest

from strikefactor.gameplay import spray
from strikefactor.settings_manager import DifficultyLevel
from tools import calibrate_contact as harness
from tools import sim

# Every test here plays out a few hundred balls or swings.
pytestmark = pytest.mark.slow

# One run, many assertions. Deterministic, so handing the same summary to
# several tests is one simulation instead of several.
N = 2600


#
# The cache sits behind a wrapper that passes every argument positionally.
# `lru_cache` keys on the call as written, so `_swings()` and
# `_swings("amateur", "R", N, 17)` used to be two entries for one run, and the
# 2600 swings were simulated twice.
def _swings(level="amateur", hand="R", n=N, seed=17):
    return _cached_swings(level, hand, n, seed)


def _summary(level="amateur", hand="R", n=N, seed=17):
    return _cached_summary(level, hand, n, seed)


@functools.lru_cache(maxsize=None)
def _cached_swings(level, hand, n, seed):
    return tuple(harness.run(n, seed=seed, hand=hand, level=level))


@functools.lru_cache(maxsize=None)
def _cached_summary(level, hand, n, seed):
    return harness.summarise(list(_swings(level, hand, n, seed)))


# ---- The instrument ---------------------------------------------------------

def _key(swing):
    c = swing.contact
    return (swing.verdict, swing.timing_ms, None if c is None else
            (c.swing_t_s, c.ball_ft, c.along, c.exit_direction))


def test_a_swing_is_a_function_of_its_seed_and_its_index():
    """So a longer run is a superset of a shorter one, and nothing about how
    the work is split can change a number."""
    short = harness.run(40, seed=5)
    long = harness.run(90, seed=5)
    assert [_key(s) for s in long[:40]] == [_key(s) for s in short]
    again = harness.run(40, seed=5)
    assert [_key(s) for s in again] == [_key(s) for s in short]
    assert [_key(s) for s in harness.run(40, seed=6)] != [_key(s) for s in short]


def test_worker_processes_do_not_change_a_number():
    one = harness.run(60, seed=9, jobs=1)
    two = harness.run(60, seed=9, jobs=2)
    assert [_key(s) for s in two] == [_key(s) for s in one]


def test_an_override_reaches_the_swings_and_is_refused_if_misspelt(monkeypatch):
    """`--set` is how a constant is tried without editing it.

    An override is set on the module for the rest of the process, which is
    what a command-line run wants and not what a test does: the baseline is
    read first and `monkeypatch` puts the constant back.
    """
    from strikefactor.gameplay import bat_contact
    baseline = _summary()["fair"]
    monkeypatch.setattr(bat_contact, "FOUL_QUALITY_THRESHOLD",
                        bat_contact.FOUL_QUALITY_THRESHOLD)
    strict = harness.summarise(harness.run(
        300, overrides=(("bat_contact.FOUL_QUALITY_THRESHOLD", 0.95),)))
    assert strict["fair"] < 0.5 * baseline
    with pytest.raises(SystemExit):
        harness.apply_overrides((("bat_contact.NO_SUCH_CONSTANT", 1.0),))


# ---- What it reads ----------------------------------------------------------

def test_the_two_hands_are_the_same_batter():
    """A left-handed run mirrors the whole pitch. A sign error anywhere in the
    chain shows up here as two different hitters."""
    assert harness.on_time_table("L") == harness.on_time_table("R")


def test_difficulty_runs_one_way_down_the_ladder():
    """Contact falls and the foul share of contact rises, at every rung.

    The aim assist is what turns swings into balls in play and the timing
    window is what turns whiffs into contact; neither may run backwards.

    Every level is shown the same pitches with the same aim and timing error
    (a swing is a function of its seed and index), so the rungs are compared
    swing for swing and the ordering holds at a sample this size; 1200 a
    rung told it nothing more."""
    rows = [_summary(level=level.value, n=600) for level in DifficultyLevel]
    contact = [s["contact"] for s in rows]
    fouled = [s["foul_of_contact"] for s in rows]
    fair = [s["fair"] for s in rows]
    assert contact == sorted(contact, reverse=True), contact
    assert fouled == sorted(fouled), fouled
    assert fair == sorted(fair, reverse=True), fair
    assert fair[0] > 5.0 * fair[-1], "the hard end is not much harder"


# ---- The acceptance geometry, on the deterministic table ---------------------

@pytest.mark.parametrize("hand", ["R", "L"])
def test_the_on_time_table_meets_the_geometry_the_rework_was_for(hand):
    """A square bat, met about half a foot out front, fair at every zone
    location, with the swing's own kinematics still inside their rails."""
    rows = harness.on_time_table(hand)
    middle = [r for r in rows if r["x"] == 0.0 and r["z"] == 2.5][0]
    assert abs(middle["bearing"]) < 10.0
    assert 0.3 < middle["depth"] < 1.0
    for r in rows:
        assert r["spray"] is not None, r
        assert spray.FOUL_LINE_DEG - abs(r["spray"]) >= 4.0, r
        assert 1.0 < r["hand_orbit"] < 2.0, r
        assert 1.9 < r["ease_k"] < 2.7, r
        assert r["quality"] > 0.96, r
    assert min(r["depth"] for r in rows) < 0.0, "the outside corner is met behind the plate"

    rate, pts = harness.timing_response(hand)
    assert len(pts) >= 12
    assert 1.3 < rate < 1.9, f"{rate:.2f} deg of spray per ms"


# ---- The anchors are this harness's -----------------------------------------

def test_quality_by_shape_keeps_its_order():
    """Line drives are the best-struck ball and pop-ups the worst, with
    grounders and fly balls between. It is the geometry: quality peaks at dead
    centre, a line drive is just under it and a pop-up is an inch and a half
    under."""
    med = {shape: harness.quantile(rows, 0.5)
           for shape, rows in _summary()["quality_by_shape"].items()}
    assert med["LINER"] > med["GROUNDER"] > med["POP_UP"]
    assert med["LINER"] > med["FLY"] > med["POP_UP"]
    anchored = {shape: dict(rows)[0.50]
                for shape, rows in sim.QUALITY_BY_SHAPE.items()}
    assert anchored["LINER"] > anchored["GROUNDER"] > anchored["POP_UP"]
    assert anchored["LINER"] > anchored["FLY"] > anchored["POP_UP"]
