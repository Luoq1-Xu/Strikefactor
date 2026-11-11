"""Fielding a ground ball is no longer the same thing as recording an out.

Reaching the ball used to *be* the verdict — a fielder's body within 12 px
of it and the batter was out, with the throw to first played afterwards as
decoration that could not change the call. So there was no runner, no throw
distance, no bang-bang play, and the softest contact was converted most
reliably of all: dawdling to the fielder gave them more time to get there.

These guard the race that replaced it. `infield_timing` is unit-tested on
its own; what is checked here is that the animation actually consults it
and that the resulting distribution looks like baseball.
"""

import collections
import functools
import random

import pytest

from strikefactor.gameplay import hit_animation as ha
from tools import sim

# Every test here plays out a few hundred balls or swings.
pytestmark = pytest.mark.slow


class _StubBatter:
    def __init__(self, hand="R"):
        self._hand = hand

    def get_handedness(self):
        return self._hand


class _StubSettings:
    def __init__(self, modifier=1.0):
        self._m = modifier

    def get_difficulty_multipliers(self):
        return {"out_probability_modifier": self._m}


class _StubGame:
    def __init__(self, hand="R", modifier=1.0):
        self.batter = _StubBatter(hand)
        self.settings_manager = _StubSettings(modifier)


def _play(seed, quality, hand="R", modifier=1.0, spray_deg=0.0):
    """Run one grounder to completion; returns the finished animation."""
    random.seed(seed)
    anim = ha.HitAnimation(_StubGame(hand, modifier), outcome="IN_PLAY",
                           on_complete=lambda: None, quality=quality,
                           batted_ball_type="GROUNDER", spray_deg=spray_deg)
    t = 0
    while not anim.finished and t < 12000:
        t += 16
        anim.update(t)
    return anim


# Quality and spray are drawn from the batter the game actually produces
# (`tools.sim`), never swept uniformly. A `HitAnimation` built without a
# `spray_deg` sends every ball to dead centre, the one place the middle
# infielders cannot reach, and a uniform quality sweep describes a batter who
# does not exist.
_N = 200


@functools.lru_cache(maxsize=None)
def _sample(hand="R", modifier=1.0):
    """The grounders, out of 200, that an infielder came up with.

    Cached and shared between tests: read the animations, never write to them.
    """
    rng = random.Random(6_335_201 + int(modifier * 100))
    # `_play` reseeds the global RNG; put it back so a test draws the same
    # stream whether the sample was simulated here or already cached.
    caller_state = random.getstate()
    try:
        raw = [_play(i, sim.realistic_quality(rng), hand, modifier,
                     spray_deg=sim.realistic_spray(rng))
               for i in range(_N)]
    finally:
        random.setstate(caller_state)
    return tuple(a for a in raw if a.play_timing is not None)


# The batter reaching first, however they got there. An error is reaching:
# these tests are about whether the runner beat the play, not about how the
# scorer wrote it up.
_REACHED = ("SINGLE", "REACHED ON ERROR")


# ---- The animation consults the model -------------------------------------

def test_a_fielded_grounder_records_both_clocks():
    fielded = _sample()
    assert fielded, "no grounder was fielded by an infielder"
    t = fielded[0].play_timing
    assert t.defense_s == pytest.approx(
        t.ball_to_glove_s + t.release_s + t.throw_flight_s)
    assert t.runner_s > 0
    assert 0.0 <= t.p_out <= 1.0


def test_reaching_the_ball_is_no_longer_automatically_an_out():
    """The headline change. Some balls the infield fields are still hits."""
    outcomes = collections.Counter(a.classified_outcome for a in _sample())
    assert outcomes["GROUNDOUT"] > 0
    assert sum(outcomes[o] for o in _REACHED) > 0, \
        "every fielded grounder was still an out"


def test_the_verdict_is_computed_in_real_feet_not_pixels():
    """The model reasons in feet; the animation draws in an anisotropically
    projected pixel space. Feeding it pixels would bake the projection into
    the physics."""
    fielded = _sample()
    # A throw to first is ~35-160 ft; in pixels the same span reads 60-300.
    for anim in fielded:
        assert anim.play_timing.throw_flight_s < 2.0


# ---- The inputs that should matter, do ------------------------------------
#
# Asserted on the clocks each play recorded rather than on how many runners
# happened to be safe. Seven or so infield hits turn up in a sample this size,
# so a comparison of counts is a comparison of noise; the clocks are what the
# inputs actually move.

def _mean(values):
    values = list(values)
    return sum(values) / len(values)


def test_soft_contact_takes_longer_to_reach_the_glove_than_scorched_contact():
    """The clock rather than the geometry is deciding. The old model converted
    the softest contact most reliably, because a slow ball gave the fielder
    longer to get to it; now that same time is the runner's head start."""
    fielded = _sample()
    soft = [a.play_timing.ball_to_glove_s for a in fielded
            if a.exit_velocity_mph < 75]
    hard = [a.play_timing.ball_to_glove_s for a in fielded
            if a.exit_velocity_mph >= 95]
    assert len(soft) >= 10 and len(hard) >= 10
    assert _mean(soft) > _mean(hard) + 0.3


def test_left_handed_batters_get_down_the_line_sooner():
    """Their half-step toward first is worth about a tenth of a second."""
    right = _mean(a.play_timing.runner_s for a in _sample(hand="R"))
    left = _mean(a.play_timing.runner_s for a in _sample(hand="L"))
    assert 0.05 < right - left < 0.15


def test_difficulty_moves_the_runners_clock():
    """Harder difficulty means more outs, expressed as a slower batter rather
    than as a thumb on the verdict."""
    rookie = _sample(modifier=0.7)
    hall_of_fame = _sample(modifier=1.6)
    assert (_mean(a.play_timing.runner_s for a in rookie) + 0.2
            < _mean(a.play_timing.runner_s for a in hall_of_fame))
    assert (_mean(a.play_timing.p_out for a in rookie)
            < _mean(a.play_timing.p_out for a in hall_of_fame))
