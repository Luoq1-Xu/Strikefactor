"""The batted ball's flight as pure data, and that it is the animation's flight.

`BattedFlight` exists so the swing replay can fly the ball off the bat without
growing a second flight model, so most of this file holds it against the
`HitAnimation` it was read off.
"""

import math
import random
from dataclasses import replace
from types import SimpleNamespace

import pytest

from strikefactor.gameplay import batted_flight
from strikefactor.gameplay import hit_animation as ha


def _anim(outcome="IN_PLAY", shape="FLY", spray=10.0, ev=100.0, launch=30.0,
          hand="R", seed=3):
    random.seed(seed)
    game = SimpleNamespace(batter=SimpleNamespace(get_handedness=lambda: hand),
                           currentouts=0, game_mode="arcade")
    return ha.HitAnimation(game, outcome, lambda: None, quality=0.8,
                           batted_ball_type=shape, spray_deg=spray, ev_mph=ev,
                           launch_deg=launch)


# (outcome, shape, spray, ev, launch)
CASES = [
    ("IN_PLAY", "FLY", 10.0, 102.0, 30.0),
    ("IN_PLAY", "LINER", -15.0, 98.0, 16.0),
    ("IN_PLAY", "GROUNDER", 20.0, 95.0, 2.0),
    ("IN_PLAY", "POP_UP", 0.0, 80.0, 62.0),
    ("HOME RUN", "FLY", 5.0, 108.0, 28.0),
    ("FOUL", "LINER", 172.0, 78.0, 15.0),
    ("FOUL", "GROUNDER", 60.0, 85.0, 3.0),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c[0]}-{c[1]}-{c[2]:+.0f}")
def test_the_flight_is_the_one_the_animation_flew(case):
    """Ground point and height at every instant, against the animation's own
    `_flight_ground_point(_flight_path_fraction(phase))` and arc. Height is
    asked from the grass (contact height 0), which is where the animation
    launches every ball."""
    outcome, shape, spray, ev, launch = case
    anim = _anim(outcome, shape, spray, ev, launch)
    flight = anim.replay_flight
    assert flight is not None
    assert flight.path is anim.flight_path
    for i in range(21):
        phase = i / 20.0
        t = phase * flight.flight_time_s
        s = anim._flight_path_fraction(phase)
        want = ha._to_field_ft(anim._flight_ground_point(s))
        got = flight.ground_ft(t)
        assert got[0] == pytest.approx(want[0], abs=1e-6)
        assert got[1] == pytest.approx(want[1], abs=1e-6)
        if anim.shape == "GROUNDER":
            _, y = ha._arc_grounder((0.0, 0.0), (0.0, 0.0), anim._grounder_peaks,
                                    s, phase, ground=(0.0, 0.0))
            want_z = -y / ha.GROUNDER_HOP_PX_PER_FT
        else:
            want_z = max(0.0, anim._flight_height_ft(s))
        assert flight.height_ft(t, 0.0) == pytest.approx(want_z, abs=1e-6)


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c[0]}-{c[1]}-{c[2]:+.0f}")
def test_the_ball_leaves_from_where_it_was_struck(case):
    """The replay starts the flight on the bat, so at contact it is exactly
    the contact point: no offset along the ground, at the contact height."""
    flight = _anim(*case).replay_flight
    assert flight.ground_ft(0.0) == pytest.approx((0.0, 0.0))
    assert flight.height_ft(0.0, 2.7) == pytest.approx(2.7)


@pytest.mark.parametrize("shape,launch", [("FLY", 30.0), ("LINER", 16.0), ("POP_UP", 62.0)])
def test_an_airborne_ball_still_comes_down_on_the_grass(shape, launch):
    """The contact height is bled off over the flight, so the ball lands at
    the carry rather than hovering a couple of feet over it."""
    flight = _anim("IN_PLAY", shape, 0.0, 100.0, launch).replay_flight
    assert flight.height_ft(flight.flight_time_s, 3.0) == pytest.approx(0.0, abs=1e-6)
    mid = flight.height_ft(flight.flight_time_s * 0.5, 3.0)
    assert mid > 3.0, "it goes up first"


def test_a_grounder_touches_the_grass_between_hops():
    flight = _anim("IN_PLAY", "GROUNDER", 20.0, 95.0, 2.0).replay_flight
    assert flight.is_grounder
    n = len(flight.hop_peaks_ft)
    assert n >= 2
    for k in range(1, n):
        t = flight.flight_time_s * k / n
        assert flight.height_ft(t, 2.5) == pytest.approx(0.0, abs=1e-6)
    # And the first hop starts from the bat, not the grass.
    assert flight.height_ft(flight.flight_time_s * 0.02 / n, 2.5) > 2.0


def test_the_flight_ends_at_whichever_comes_first():
    fly = _anim("IN_PLAY", "FLY", 10.0, 102.0, 30.0).replay_flight
    assert fly.flight_time_s > 2.0
    assert fly.shown(2.0) == (2.0, batted_flight.FLIGHT_END)
    caught = replace(fly, end_s=1.4, end_label=batted_flight.CAUGHT)
    assert caught.shown(2.0) == (1.4, batted_flight.CAUGHT)

    liner = _anim("IN_PLAY", "LINER", -15.0, 98.0, 16.0).replay_flight
    cap = liner.flight_time_s + 1.0
    assert liner.shown(cap) == (pytest.approx(liner.flight_time_s), batted_flight.LANDS)
    # Fielded after it landed: the landing came first.
    late = replace(liner, end_s=liner.flight_time_s + 0.5, end_label=batted_flight.FIELDED)
    assert late.shown(cap)[1] == batted_flight.LANDS
    # A catch at the instant of landing is a catch.
    tie = replace(liner, end_s=liner.flight_time_s, end_label=batted_flight.CAUGHT)
    assert tie.shown(cap)[1] == batted_flight.CAUGHT

    grounder = _anim("IN_PLAY", "GROUNDER", 20.0, 60.0, 2.0).replay_flight
    _, label = grounder.shown(10.0)
    assert label == batted_flight.FLIGHT_END, "a grounder's hops ending is not a landing"


def test_the_play_s_secure_time_ends_the_flight():
    anim = _anim("IN_PLAY", "LINER", -15.0, 98.0, 16.0)
    anim._secured_at_ms = 850.0 * anim.time_scale
    anim._secured_in_flight = True
    flight = anim.replay_flight
    assert flight.end_s == pytest.approx(0.85)
    assert flight.end_label == batted_flight.CAUGHT
    anim._secured_in_flight = False
    assert anim.replay_flight.end_label == batted_flight.FIELDED


def test_a_foul_into_the_net_ends_there():
    anim = _anim("FOUL", "LINER", 172.0, 78.0, 15.0)
    assert anim._foul_net_stop is not None, "the fixture must be a ball into the net"
    flight = anim.replay_flight
    assert flight.end_label == batted_flight.NET
    assert flight.end_s == pytest.approx(anim._foul_net_stop[1] / (1000.0 * anim.time_scale))
    assert flight.shown(2.0) == (pytest.approx(flight.end_s), batted_flight.NET)


def test_the_animation_paces_on_the_same_functions():
    """Moved, not copied: one deceleration law for the field and the replay."""
    assert ha._decel_path_fraction is batted_flight.decel_path_fraction
    assert ha._decel_time_fraction is batted_flight.decel_time_fraction


def test_no_flight_path_is_no_flight():
    anim = _anim()
    anim.flight_path = None
    assert anim.replay_flight is None


def test_the_flight_snapshot_is_pure_data():
    """The record it rides in is built at publish and kept for the session;
    nothing in it may reach back into the animation."""
    flight = _anim().replay_flight
    for name in ("launch_deg", "carry_ft", "flight_time_s", "end_speed_ratio"):
        assert isinstance(getattr(flight, name), float), name
    assert math.isfinite(flight.flight_time_s) and flight.flight_time_s > 0
