"""The batted ball's flight as pure data, and that it is the animation's flight.

`BattedFlight` exists so the swing replay can fly the ball off the bat without
growing a second flight model, so most of this file holds it against the
`HitAnimation` it was read off.
"""

import math
import random
from types import SimpleNamespace

import pytest

from strikefactor.gameplay import ball_flight, bat_contact, batted_flight, park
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
    """Ground point at every instant, against the animation's own
    `_flight_ground_point(_flight_path_fraction(phase))`, and for an airborne
    ball its arc too. Height is asked from the grass (contact height 0),
    which is where the animation launches every ball. A grounder's height is
    its real first bounce rather than the field's drawn hop — see
    `test_a_grounder_is_followed_to_its_first_bounce`."""
    outcome, shape, spray, ev, launch = case
    anim = _anim(outcome, shape, spray, ev, launch)
    flight = anim.replay_flight
    assert flight is not None
    assert flight.path is anim.flight_path
    assert flight.is_grounder == (anim.shape == "GROUNDER")
    for i in range(21):
        phase = i / 20.0
        t = phase * flight.flight_time_s
        s = anim._flight_path_fraction(phase)
        want = ha._to_field_ft(anim._flight_ground_point(s))
        got = flight.ground_ft(t)
        assert got[0] == pytest.approx(want[0], abs=1e-6)
        assert got[1] == pytest.approx(want[1], abs=1e-6)
        if not flight.is_grounder:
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


@pytest.mark.parametrize("ev,launch", [(95.0, 2.0), (95.0, -5.0), (80.0, -12.0), (60.0, -20.0)])
def test_a_grounder_is_followed_to_its_first_bounce(ev, launch):
    """Where `ball_flight` says a ball hit at this angle and speed, from this
    high, first touches the grass — leaving the bat at its launch angle, so a
    ball chopped into the ground goes *down* from the bat rather than up
    over the field's drawn hop, which every grounder takes alike."""
    flight = _anim("IN_PLAY", "GROUNDER", 20.0, ev, launch).replay_flight
    z0 = 2.6
    t = flight.end_s(z0)
    assert 0.0 < t < flight.flight_time_s
    x, y, z = flight.position_ft(t, z0)
    assert z == pytest.approx(0.0, abs=1e-9)
    want = ball_flight.first_bounce_distance_ft(launch, ev, z0)
    assert math.hypot(x, y) == pytest.approx(want, rel=0.02)
    # Off the bat at its launch angle.
    dt = 1e-4
    rise = flight.height_ft(dt, z0) - z0
    run = math.dist(flight.ground_ft(dt), flight.ground_ft(0.0))
    assert math.degrees(math.atan2(rise, run)) == pytest.approx(launch, abs=1.0)
    heights = [flight.height_ft(t * i / 50, z0) for i in range(51)]
    if launch < 0:
        assert heights == sorted(heights, reverse=True), "never rises"
    assert max(heights) < z0 + 3.0, "a ground ball, not a liner"


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c[0]}-{c[1]}-{c[2]:+.0f}")
def test_every_flight_ends_where_the_ball_first_touches_the_ground(case):
    """One rule for every ball: followed to its first touch of the ground,
    and held there. An airborne ball lands at the end of its flight; nothing
    reaches back up after."""
    flight = _anim(*case).replay_flight
    z0 = 2.6
    t = flight.end_s(z0)
    if not flight.is_grounder and flight.stop_s is None:
        assert t == pytest.approx(flight.flight_time_s)
    landed = flight.position_ft(t, z0)
    assert landed[2] == pytest.approx(0.0, abs=1e-6)
    before = [flight.position_ft(t * i / 200, z0)[2] for i in range(200)]
    assert min(before) > 0.0, "it does not touch down early"
    for later in (t + 0.01, t + 1.0, t + 100.0):
        assert flight.position_ft(later, z0) == pytest.approx(landed)


def test_a_catch_does_not_end_the_flight():
    """The replay shows where the ball was coming down, whoever got a glove on
    it first, so the play's secure time is not in the flight at all."""
    anim = _anim("IN_PLAY", "LINER", -15.0, 98.0, 16.0)
    free = anim.replay_flight
    anim._secured_at_ms = 850.0 * anim.time_scale
    anim._secured_in_flight = True
    caught = anim.replay_flight
    assert caught == free
    assert caught.stop_s is None
    assert caught.end_s(2.6) == pytest.approx(caught.flight_time_s)


def test_a_foul_into_the_net_falls_down_it():
    anim = _anim("FOUL", "LINER", 172.0, 78.0, 15.0)
    assert anim._foul_net_stop is not None, "the fixture must be a ball into the net"
    flight = anim.replay_flight
    assert flight.stop_label == batted_flight.NET
    assert flight.stop_s == pytest.approx(anim._foul_net_stop[1] / (1000.0 * anim.time_scale))
    z0 = 2.6
    stop = flight.position_ft(flight.stop_s, z0)
    height = stop[2]
    assert height > 0.0
    land = flight.end_s(z0)
    assert land == pytest.approx(flight.stop_s + math.sqrt(2.0 * height / ball_flight.G_FT_S2))
    falling = [flight.position_ft(flight.stop_s + (land - flight.stop_s) * i / 20, z0)
               for i in range(21)]
    for point in falling:
        assert point[:2] == pytest.approx(stop[:2]), "straight down the net"
    heights = [p[2] for p in falling]
    assert heights == sorted(heights, reverse=True)
    assert heights[-1] == pytest.approx(0.0, abs=1e-9)


def _off_the_ground(flight, t):
    """How far the ball's shadow is from the track's origin, and the fence's
    distance at its bearing — the park laid out from the origin."""
    x, y = flight.ground_ft(t)
    return math.hypot(x, y), park.wall_distance_ft(math.atan2(y, x))


def test_a_ball_off_the_wall_stops_against_its_face():
    """Where the ball, a radius short of the fence, touches it — held there,
    in the air, rather than dropped down the face: the replay ends on the
    impact."""
    anim = _anim("IN_PLAY", "FLY", 30.0, 100.0, 24.0)
    assert anim._is_wall_candidate, "the fixture must be a ball off the wall"
    flight = anim.replay_flight
    assert flight.fence == park.OFF_THE_WALL
    assert flight.stop_label == flight.end_label == batted_flight.WALL
    z0 = 2.6
    hit = flight.end_s(z0)
    assert hit == pytest.approx(flight.stop_s) == pytest.approx(flight.fence_s())
    assert 0.0 < hit < flight.flight_time_s
    reach, wall = _off_the_ground(flight, hit)
    assert reach + bat_contact.BALL_RADIUS_FT == pytest.approx(wall, abs=1e-6)
    fx, fy = flight.fence_point_ft()
    assert math.hypot(fx, fy) == pytest.approx(wall)
    assert math.atan2(fy, fx) == pytest.approx(math.atan2(*flight.ground_ft(hit)[::-1]))
    impact = flight.position_ft(hit, z0)
    assert 0.0 < impact[2] <= park.FENCE_HEIGHT_FT - batted_flight.RIM_CLEARANCE_FT
    for later in (hit + 0.01, hit + 0.5, hit + 100.0):
        assert flight.position_ft(later, z0) == pytest.approx(impact)
    before = [_off_the_ground(flight, hit * i / 50) for i in range(50)]
    assert all(r + bat_contact.BALL_RADIUS_FT < w for r, w in before), "nothing earlier"
    # The field's ball stopped there too, give or take the few feet it is
    # held short of the face (`BALL_WALL_LIMIT_NORM`).
    anim.update(0)
    elapsed = 0
    while not anim._wall_hit and not anim.finished and elapsed < 10_000:
        elapsed += 16
        anim.update(elapsed)
    assert anim._wall_hit_in_flight, "nobody caught it short of the wall"
    assert elapsed / (1000.0 * anim.time_scale) == pytest.approx(hit, abs=0.06)


def test_a_home_run_clears_the_fence_and_lands_beyond_it():
    flight = _anim("HOME RUN", "FLY", 5.0, 108.0, 28.0).replay_flight
    assert flight.fence == park.OUT_OF_PARK
    assert flight.stop_label is None and flight.end_label == batted_flight.LANDS
    z0 = 2.6
    over = flight.fence_s()
    assert 0.0 < over < flight.end_s(z0) == pytest.approx(flight.flight_time_s)
    assert flight.height_ft(over, z0) >= park.FENCE_HEIGHT_FT + batted_flight.RIM_CLEARANCE_FT
    reach, wall = _off_the_ground(flight, flight.end_s(z0))
    assert reach > wall


def _fence_cases():
    """A sweep of fair fly balls the fence has a verdict on: every one that
    reaches it, out or off it, at a spread of bearings."""
    cases = []
    for ev in (96.0, 100.0, 104.0, 108.0, 112.0):
        for launch in (18.0, 22.0, 26.0, 30.0, 34.0):
            for spray in (-40.0, 0.0, 25.0):
                anim = _anim("IN_PLAY", "FLY", spray, ev, launch)
                verdict = park.fence_verdict(
                    launch, ev, ha._fair_field_angle(anim.spray_field_rad))
                if verdict == park.OUT_OF_PARK:
                    anim = _anim("HOME RUN", "FLY", spray, ev, launch)
                if verdict != park.SHORT_OF_WALL:
                    cases.append((verdict, anim.replay_flight))
    return cases


def test_every_ball_meets_the_fence_on_the_side_of_the_rim_it_was_called():
    """`park.fence_verdict` decided it; the replay's ball has to be seen to
    agree, with room for the size it is drawn at (`RIM_CLEARANCE_FT`). The
    arc is only ever scaled, never reshaped, so a ball nowhere near the rim
    is the animation's arc untouched."""
    cases = _fence_cases()
    verdicts = {verdict for verdict, _ in cases}
    assert verdicts == {park.OUT_OF_PARK, park.OFF_THE_WALL}, verdicts
    clear = park.FENCE_HEIGHT_FT + batted_flight.RIM_CLEARANCE_FT
    under = park.FENCE_HEIGHT_FT - batted_flight.RIM_CLEARANCE_FT
    for z0 in (1.5, 4.0):
        for verdict, flight in cases:
            at = flight.fence_s()
            assert at is not None, "every one of them reaches it"
            height = flight.height_ft(at, z0)
            if verdict == park.OUT_OF_PARK:
                assert height >= clear - 1e-6
                assert flight.end_label == batted_flight.LANDS
            else:
                assert 0.0 <= height <= under + 1e-6
                assert flight.end_label == batted_flight.WALL
            s = flight.path_fraction(at)
            flown = (ball_flight.height_at_distance_ft(
                flight.launch_deg, flight.carry_ft, s * flight.carry_ft)
                + z0 * (1.0 - s))
            if flown >= clear if verdict == park.OUT_OF_PARK else flown <= under:
                assert height == pytest.approx(flown), "clear of the rim: left alone"


def test_a_ball_short_of_the_fence_never_meets_it():
    flight = _anim("IN_PLAY", "FLY", 10.0, 92.0, 28.0).replay_flight
    assert flight.fence is None
    assert flight.fence_s() is None and flight.fence_point_ft() is None
    assert flight.end_label == batted_flight.LANDS


def test_a_ball_nothing_stops_has_no_stop():
    flight = _anim("HOME RUN", "FLY", 5.0, 108.0, 28.0).replay_flight
    assert flight.stop_s is None and flight.stop_label is None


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
    for name in ("launch_deg", "carry_ft", "flight_time_s", "end_speed_ratio",
                 "exit_velocity_mph"):
        assert isinstance(getattr(flight, name), float), name
    assert math.isfinite(flight.flight_time_s) and flight.flight_time_s > 0
