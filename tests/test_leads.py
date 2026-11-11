"""Runners on base take a lead: they start off the bag, and it counts."""

import math
import random
from types import SimpleNamespace

import pytest

from strikefactor.gameplay import hit_animation as ha
from strikefactor.gameplay import tag_up
from strikefactor.gameplay.base_geometry import BASE_FT
from strikefactor.gameplay.runner_motion import LEAD_FT, CircuitRun, lead_point_ft


def _lead(base):
    return CircuitRun(None, 27, start_base=base, lead_ft=LEAD_FT[base])


def _contact(shape, *, outs=0, bases=(1, 2, 3), outcome="IN_PLAY"):
    random.seed(21)
    game = SimpleNamespace(batter=SimpleNamespace(get_handedness=lambda: "R"),
                           currentouts=outs, game_mode="arcade")
    ev, angle = {"GROUNDER": (90, 5), "FLY": (90, 32)}[shape]
    anim = ha.HitAnimation(game, outcome, lambda: None, quality=0.85, batted_ball_type=shape,
                           ev_mph=ev, launch_deg=angle, spray_deg=18, initial_bases=bases)
    anim.update(0)
    return anim


@pytest.mark.parametrize("base", [1, 2, 3])
def test_the_lead_is_off_the_bag_toward_the_next_one(base):
    point = lead_point_ft(base)
    assert math.dist(point, BASE_FT[base]) == pytest.approx(LEAD_FT[base], abs=0.5)
    assert math.dist(point, BASE_FT[base + 1]) < 90 - LEAD_FT[base] + 1
    assert _lead(base).position_at(0) == point
    # Off third the lead is in foul ground.
    assert (point[0] + point[1] < 0) == (base == 3)


@pytest.mark.parametrize("base", [1, 2, 3])
def test_a_runner_breaks_from_his_lead_and_gets_there_sooner(base):
    route, standing = _lead(base), CircuitRun(None, 27, start_base=base)
    route.commit_next(0.2)
    standing.commit_next(0.2)
    assert route.position_at(0.2) == lead_point_ft(base)
    assert route.position_at(route.arrival_s) == BASE_FT[base + 1]
    assert 0.4 < standing.arrival_s - route.arrival_s < 0.9
    # He never touched the bag he led off.
    assert not route.contacts(base)
    assert [b for b, _ in route.touches()] == [base + 1]


def test_a_runner_who_is_not_going_returns_and_is_then_on_his_bag():
    route = _lead(1)
    route.return_from_lead()
    back = route.arrival_s
    assert 0.8 < back < 1.5
    assert route.on_lead(back - 0.01) and not route.on_lead(back)
    assert route.position_at(back) == BASE_FT[1]
    assert route.contacts(1) == ((back, math.inf),)
    assert route.base_at(back + 1) == 1 and not route.touches()
    # Caught before he is back: he owes the retouch, and his return pays it.
    assert tag_up.duty("1", route, back - 0.3) is not None
    assert tag_up.retouch_s(route, back - 0.3) == back
    # Caught after: he was on the bag, and tags up normally.
    assert tag_up.duty("1", route, back + 0.3) is None


def test_after_a_catch_he_goes_by_way_of_his_own_bag():
    route = _lead(2)
    route.return_from_lead()
    route.commit_next(0.5, retouch=True)
    assert [b for b, _ in route.touches()] == [2, 3]
    assert route.contacts(2) and route.contacts(2)[0][0] < route.arrival_at(3)
    # Uncaught, the same runner just turns and goes.
    free = _lead(2)
    free.return_from_lead()
    free.commit_next(0.5)
    assert not free.contacts(2) and free.arrival_at(3) < route.arrival_at(3)


def test_grounders_send_the_lead_and_balls_in_the_air_send_it_back():
    for shape, going in (("GROUNDER", True), ("FLY", False)):
        anim = _contact(shape)
        start = {r.runner_id: r.pos for r in anim.presentation_frame().runners}
        for rid, pos in start.items():
            assert pos == pytest.approx(ha._to_screen(*lead_point_ft(int(rid))))
        anim.update(700)
        for r in anim.presentation_frame().runners:
            bag, nxt = (ha._to_screen(*BASE_FT[int(r.runner_id) + i]) for i in (0, 1))
            closer_to_next = math.dist(r.pos, nxt) < math.dist(start[r.runner_id], nxt)
            closer_to_bag = math.dist(r.pos, bag) < math.dist(start[r.runner_id], bag)
            assert (closer_to_next, closer_to_bag) == (going, not going)
    # With two out there is nothing to tag up for.
    anim = _contact("FLY", outs=2)
    assert all(not r.contacts(r.start_base) for rid, r in anim._circuits.items() if rid != "B")
