"""The fence, and the one question asked of it.

`park.fence_verdict` decides whether a ball left the park from the flight
`ball_flight` computes for it, and these are the properties that make that one
model rather than two that can disagree.
"""

import json
import math
import random
from types import SimpleNamespace

import pytest

from strikefactor.gameplay import ball_flight, park
from strikefactor.gameplay import hit_animation as ha
from strikefactor.gameplay.gameday_manager import GameDayManager
from strikefactor.gameplay.hit_animation import HOME, HitAnimation
from strikefactor.main import Game
from strikefactor.settings_manager import SettingsManager
from tools import sim

# ---- The wall itself -------------------------------------------------------

def test_the_wall_runs_360_down_the_lines_to_400_to_centre():
    """The park's actual dimensions, which are not its two semi-axes.

    `FOUL_LINE_SEMI_FT` is the ellipse's semi-axis at a bearing of 0 degrees,
    out in foul territory. Fair territory starts at 45, where the wall measures
    360 ft — deep by MLB standards (325-335 down the line), which is why a
    sub-360 ft home run is geometrically impossible here.
    """
    assert park.wall_distance_ft(math.radians(45)) == pytest.approx(360.0, abs=0.5)
    assert park.wall_distance_ft(math.radians(135)) == pytest.approx(360.0, abs=0.5)
    assert park.wall_distance_ft(math.radians(90)) == pytest.approx(400.0, abs=0.5)
    # Symmetric, and deepest at centre.
    for deg in (50, 60, 75):
        assert park.wall_distance_ft(math.radians(deg)) == pytest.approx(
            park.wall_distance_ft(math.radians(180 - deg)), abs=1e-6)
        assert (park.wall_distance_ft(math.radians(deg))
                < park.wall_distance_ft(math.radians(90)))


def test_the_drawn_wall_is_the_wall_the_verdict_uses(every_park):
    """One fence, not two.

    The polar radius the animation draws and `wall_distance_ft` agree at every
    bearing. They were two independent pairs of numbers before, and the
    verdict had no access to the ones that got drawn.
    """
    for deg in (45, 60, 90, 120, 135):
        field_rad = math.radians(deg)
        screen_rad = math.atan2(math.sin(field_rad) * ha.FT_TO_PX_Y,
                                math.cos(field_rad) * ha.FT_TO_PX_X)
        drawn_px = ha._wall_r_at(screen_rad)
        drawn_ft = drawn_px * math.hypot(math.cos(screen_rad) / ha.FT_TO_PX_X,
                                         math.sin(screen_rad) / ha.FT_TO_PX_Y)
        assert drawn_ft == pytest.approx(park.wall_distance_ft(field_rad), rel=1e-9)


# ---- The other parks --------------------------------------------------------

# What each park publishes, right-field pole to left, and the height of the
# fence at the poles and in centre. Each distance has to be found somewhere on
# the wall between its neighbours, because a sign's exact bearing is not
# published with it.
PUBLISHED = {
    "fenway": ((302, 380, 420, 390, 379, 310), (5, 17, 37.2)),
    "yankee": ((314, 385, 408, 399, 318), (8, 8, 8.4)),
    "dodger": ((330, 375, 395, 375, 330), (4, 8, 4)),
    "oracle": ((309, 365, 415, 391, 399, 354, 339), (24, 10, 8)),
    "daikin": ((326, 370, 408, 409, 399, 366, 315), (7, 10, 19)),
}


def test_the_settings_list_matches_the_parks():
    """SettingsManager keeps its own list so that settings does not import the
    gameplay layer. This is what holds the two together instead."""
    assert SettingsManager.BALLPARKS == list(park.PARKS)
    assert set(PUBLISHED) == set(park.PARKS) - {"neutral"}


@pytest.mark.parametrize("key", list(PUBLISHED))
def test_a_real_park_has_its_published_wall(key):
    distances, (right, centre, left) = PUBLISHED[key]
    ballpark = park.PARKS[key]
    corners = [ft for _deg, ft in ballpark.wall]
    at = 0
    for feet in distances:
        assert feet in corners[at:], f"{feet} ft is not on the wall in order"
        at = corners.index(feet, at) + 1
    assert corners[0] == distances[0] and corners[-1] == distances[-1]
    assert ballpark.height_ft(park.RIGHT_POLE_RAD) == right
    assert ballpark.height_ft(math.pi / 2) == centre
    assert ballpark.height_ft(park.LEFT_POLE_RAD) == left


@pytest.mark.parametrize("key", list(PUBLISHED))
def test_the_wall_runs_straight_between_its_corners(key):
    ballpark = park.PARKS[key]
    degs = [deg for deg, _ft in ballpark.wall]
    assert degs[0] == 45 and degs[-1] == 135 and degs == sorted(set(degs))
    for (deg0, ft0), (deg1, ft1) in zip(ballpark.wall, ballpark.wall[1:]):
        a, b = math.radians(deg0), math.radians(deg1)
        assert ballpark.distance_ft(a) == pytest.approx(ft0)
        assert ballpark.distance_ft(b) == pytest.approx(ft1)
        ax, ay = ft0 * math.cos(a), ft0 * math.sin(a)
        bx, by = ft1 * math.cos(b), ft1 * math.sin(b)
        for f in (0.25, 0.5, 0.75):
            x, y = ax + f * (bx - ax), ay + f * (by - ay)
            assert ballpark.distance_ft(math.atan2(y, x)) == pytest.approx(
                math.hypot(x, y))
            along = ballpark.along_ft(math.atan2(y, x))
            assert along[0] * (by - ay) == pytest.approx(along[1] * (bx - ax))


def test_outside_the_poles_the_wall_is_carried_on_all_the_way_round():
    fenway = park.PARKS["fenway"]
    for deg in (44.9, 0.0, -60.0):
        assert fenway.distance_ft(math.radians(deg)) == 302
    for deg in (135.1, 180.0, -120.0):
        assert fenway.distance_ft(math.radians(deg)) == 310


def test_the_outline_has_an_upright_where_the_fence_steps():
    """Both heights at the bearing it steps at, in order, or the Monster
    would be drawn sloping down into centre field."""
    outline = park.PARKS["fenway"].outline()
    assert outline == sorted(outline)
    end_of_the_monster = math.radians(99)
    beside = [h for b, h in outline if abs(b - end_of_the_monster) < 1e-9]
    assert beside == [17.0, 37.2]


def test_an_unknown_park_is_the_neutral_one():
    assert park.use("ebbets").key == "neutral" == park.active().key


def test_the_same_ball_is_a_different_thing_in_a_different_park():
    """What the choice is for. A high fly to left that carries 330 ft is out
    over the Crawford Boxes, off the Monster, and a fly out where the line is
    360; a drive that is out almost anywhere is off the Monster."""
    left = math.radians(125.0)

    def verdict(key, launch, carry_ft):
        park.use(key)
        ev = _ev_for_carry(launch, carry_ft)
        return park.fence_verdict(launch, ev, left)

    assert verdict("daikin", 32.0, 350.0) == park.OUT_OF_PARK
    assert verdict("fenway", 32.0, 335.0) == park.OFF_THE_WALL
    assert verdict("neutral", 32.0, 350.0) == park.SHORT_OF_WALL
    assert verdict("dodger", 18.0, 385.0) == park.OUT_OF_PARK
    assert verdict("fenway", 18.0, 345.0) == park.OFF_THE_WALL


def _ev_for_carry(launch_deg, carry_ft):
    lo, hi = 40.0, 140.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if ball_flight.carry_distance_ft(launch_deg, mid) < carry_ft:
            lo = mid
        else:
            hi = mid
    return hi


def test_a_bending_ball_meets_the_fence_it_was_judged_against(every_park):
    """The verdict is taken straight ahead of the bat and the ball then bends.

    In the neutral park that hardly matters. Around the corner in right at
    Fenway the wall drops back 40 ft in two degrees, so a home run bending
    into it came down in front of the fence, and a ball off the wall never
    reached one."""
    rng = random.Random(4)
    checked = 0
    while checked < 120:
        spray_deg = rng.uniform(-45.0, 45.0)
        launch, ev = rng.uniform(16.0, 44.0), rng.uniform(88.0, 110.0)
        field_rad = ha._fair_field_angle(math.radians(90.0 + spray_deg))
        verdict = park.fence_verdict(launch, ev, field_rad)
        if verdict == park.SHORT_OF_WALL:
            continue
        checked += 1
        home_run = verdict == park.OUT_OF_PARK
        anim = HitAnimation(
            sim.StubGame(), outcome="HOME RUN" if home_run else "IN_PLAY",
            on_complete=lambda: None, quality=0.9, batted_ball_type="FLY",
            spray_deg=spray_deg, launch_deg=launch, ev_mph=ev,
            timing_turn_deg=rng.choice((-14.0, 14.0)))
        s = anim._path_fraction_at_wall(1.0)
        assert s is not None, (spray_deg, launch, ev, verdict)
        x, y = anim.flight_path.point_ft(s)
        assert (park.fence_height_ft(math.atan2(y, x))
                == park.fence_height_ft(field_rad))


def test_a_ball_rolling_into_a_wall_comes_off_it_square(every_park):
    """The carom is about the drawn wall's own direction, wherever on it."""
    # Off the whole degrees, where the corners are: a corner has two sides.
    for deg in (47.4 + 3.0 * i for i in range(29)):
        point = ha._polar_point_ft(math.radians(deg),
                                   park.wall_distance_ft(math.radians(deg)))
        nx, ny = ha._wall_normal_px(point)
        assert math.hypot(nx, ny) == pytest.approx(1.0)
        # Outward, and square to a short step along the wall.
        assert nx * (point[0] - HOME[0]) + ny * (point[1] - HOME[1]) > 0.0
        eps = 1e-5
        a, b = (ha._polar_point_ft(math.radians(deg) + d, park.wall_distance_ft(
            math.radians(deg) + d)) for d in (eps, 2 * eps))
        step = math.dist(a, b)
        assert abs(nx * (b[0] - a[0]) + ny * (b[1] - a[1])) / step < 1e-3


# ---- Where a session is played ---------------------------------------------

def test_a_gameday_game_keeps_its_park_through_a_save():
    manager = GameDayManager(ballpark="oracle")
    saved = json.loads(json.dumps(manager.to_dict()))
    assert GameDayManager.from_dict(saved).ballpark == "oracle"
    del saved["ballpark"]
    assert GameDayManager.from_dict(saved).ballpark == "neutral", (
        "a game saved before there was a choice")


@pytest.mark.parametrize("key", park.PARKS)
def test_the_opponent_bats_in_the_same_park(key):
    """Its half-innings are drawn from a table with no wall in it, so what the
    walls do to a hit is a factor on the table: more or fewer hits out of the
    fly outs, and never a different number of strikeouts or walks."""
    base = GameDayManager.BASE_OPPONENT_OUTCOMES
    probs = GameDayManager(ballpark=key)._park_outcomes()
    assert set(probs) == set(base)
    assert sum(probs.values()) == pytest.approx(sum(base.values()))
    assert min(probs.values()) > 0
    for same in ("STRIKEOUT", "WALK", "GROUNDOUT"):
        assert probs[same] == base[same]
    if key == "neutral":
        assert probs == base
    else:
        assert probs["HOME RUN"] > base["HOME RUN"] * 1.3
        assert probs["TRIPLE"] < base["TRIPLE"]


def test_a_session_is_played_where_the_setting_or_the_game_says():
    game = SimpleNamespace(
        settings_manager=SimpleNamespace(get_ballpark=lambda: "fenway"),
        scoreKeeper=SimpleNamespace(),
        _load_batter_profile_for_current_bucket=lambda: None)
    Game._begin_session(game, "arcade")
    assert park.active().key == "fenway"
    Game._begin_session(game, "gameday", "oracle")
    assert park.active().key == "oracle"


# ---- The verdict -----------------------------------------------------------

def test_a_ground_ball_never_leaves_the_park_without_a_special_case():
    """`height_at_distance_ft` goes negative past the carry, so nothing struck
    into the dirt is above a fence 360 ft away — no shape check needed."""
    for ev in (60.0, 90.0, 115.0):
        for launch in (-10.0, 0.0, 5.0, 9.0):
            assert park.fence_verdict(
                launch, ev, math.radians(90)) == park.SHORT_OF_WALL


def test_the_three_verdicts_are_ordered_in_exit_velocity():
    """Hit the same ball harder and it goes further: short, then off the wall,
    then out. The middle state is what makes a wall ball a consequence of the
    physics rather than a separate roll."""
    field_rad = math.radians(90)
    seen = []
    for ev in [60.0 + 0.25 * i for i in range(240)]:
        v = park.fence_verdict(30.0, ev, field_rad)
        if not seen or seen[-1] != v:
            seen.append(v)
    assert seen == [park.SHORT_OF_WALL, park.OFF_THE_WALL, park.OUT_OF_PARK], seen


def test_the_same_flight_clears_down_the_line_and_not_to_centre():
    """40 ft of park is worth a home run, and it is why the bearing is an
    argument. The old scalar `WALL_REACH_FT = 380` could not express this."""
    for launch, ev in ((30.0, 101.0), (28.0, 103.0)):
        down_the_line = park.fence_verdict(launch, ev, math.radians(46))
        to_centre = park.fence_verdict(launch, ev, math.radians(90))
        if down_the_line == park.OUT_OF_PARK:
            assert to_centre != park.OUT_OF_PARK, (
                f"{launch} deg / {ev} mph cleared everywhere; not a discriminating case")
            break
    else:
        pytest.fail("no flight distinguished the line from centre field")


def test_a_ball_that_only_just_clears_is_barely_over_the_fence():
    """The verdict is a *height* test, not a distance test.

    A ball whose carry equals the wall distance lands at the foot of it, which
    is off the wall and not out; it has to be `FENCE_HEIGHT_FT` up to be gone.
    """
    field_rad = math.radians(75)
    wall = park.wall_distance_ft(field_rad)
    launch = 30.0
    # The exit velocity whose carry is exactly the wall distance.
    lo, hi = 60.0, 160.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if ball_flight.carry_distance_ft(launch, mid) < wall:
            lo = mid
        else:
            hi = mid
    assert park.fence_verdict(launch, hi, field_rad) == park.OFF_THE_WALL
    assert ball_flight.height_at_distance_ft(
        launch, ball_flight.carry_distance_ft(launch, hi), wall) < park.FENCE_HEIGHT_FT


# ---- The verdict and the picture ------------------------------------------

def test_the_animation_lands_a_home_run_past_the_fence_the_verdict_cleared(
        every_park):
    """The property the whole change is for: the banner and the picture are one
    event.

    `hit_outcome_manager` calls `fence_verdict` at contact and `hit_animation`
    places the ball from the same three inputs, so a ball ruled gone lands past
    the fence *at its own bearing*. It could not before: the landing was
    `wall_r` plus a random 0-61 ft that had never seen the exit velocity, and
    the bearing was scattered 7 degrees away from the one the verdict used.
    """
    for spray_deg in (-40.0, -20.0, 0.0, 20.0, 40.0):
        field_rad = ha._fair_field_angle(math.radians(90.0 + spray_deg))
        for launch, ev in ((28.0, 110.0), (32.0, 108.0), (35.0, 112.0)):
            if park.fence_verdict(launch, ev, field_rad) != park.OUT_OF_PARK:
                continue
            anim = HitAnimation(sim.StubGame(), outcome="HOME RUN",
                                on_complete=lambda: None, quality=0.95,
                                spray_deg=spray_deg, launch_deg=launch,
                                ev_mph=ev)
            assert ha._point_outside_wall(anim._hit_end), (
                f"spray {spray_deg}, {launch} deg / {ev} mph was ruled gone but "
                f"landed inside the fence")


def test_a_wall_ball_is_aimed_past_the_fence_and_stopped_by_it():
    """The candidate branch aims at the real carry, which is past the fence by
    construction for anything the verdict calls a wall ball — and the in-flight
    detector is what ends the flight at the face. It used to aim at a random
    5-35 ft past the fence, discarding the carry it had just computed."""
    field_rad = math.radians(90)
    lo, hi = 60.0, 160.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if park.fence_verdict(30.0, mid, field_rad) == park.SHORT_OF_WALL:
            lo = mid
        else:
            hi = mid
    anim = HitAnimation(sim.StubGame(), outcome="IN_PLAY", on_complete=lambda: None,
                        quality=0.9, batted_ball_type="FLY", spray_deg=0.0,
                        launch_deg=30.0, ev_mph=hi + 0.5)
    assert anim._is_wall_candidate
    assert anim._hit_end is not None
