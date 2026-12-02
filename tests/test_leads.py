"""Runners on base take a lead: they start off the bag, and it counts."""

import math
import random
from types import SimpleNamespace

import pytest

from strikefactor.gameplay import hit_animation as ha
from strikefactor.gameplay import tag_up
from strikefactor.gameplay.base_geometry import BASE_FT
from strikefactor.gameplay.runner_motion import (
    DROP_READ_REACTION_S,
    LEAD_FT,
    LEAD_RETURN_REACTION_S,
    CircuitRun,
    lead_point_ft,
)
from tools import sim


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


def test_grounders_send_the_lead_and_balls_in_the_air_leave_it_where_it_is():
    for shape in ("GROUNDER", "FLY"):
        anim = _contact(shape)
        start = {r.runner_id: r.pos for r in anim.presentation_frame().runners}
        for rid, pos in start.items():
            assert pos == pytest.approx(ha._to_screen(*lead_point_ft(int(rid))))
        anim.update(700)
        for r in anim.presentation_frame().runners:
            nxt = ha._to_screen(*BASE_FT[int(r.runner_id) + 1])
            if shape == "GROUNDER":
                assert math.dist(r.pos, nxt) < math.dist(start[r.runner_id], nxt)
            else:
                # Neither way until the ball tells him which.
                assert r.state == "leading" and r.pos == pytest.approx(start[r.runner_id])
    # With two out there is nothing to tag up for.
    anim = _contact("FLY", outs=2)
    assert all(not r.contacts(r.start_base) for rid, r in anim._circuits.items() if rid != "B")


def test_a_foul_still_sends_him_back_to_his_bag():
    anim = _contact("FLY", outcome="FOUL")
    for rid, route in anim._circuits.items():
        if rid != "B":
            assert route.pieces and route.pieces[0].lead_return
            assert route.position_at(route.arrival_s) == BASE_FT[int(rid)]


# ---- Holding the lead on a ball in the air ---------------------------------

def _liner(spray, *, bases=(1,), mode="auto"):
    random.seed(21)
    game = SimpleNamespace(batter=SimpleNamespace(get_handedness=lambda: "R"),
                           currentouts=0, game_mode="arcade")
    return ha.HitAnimation(game, "IN_PLAY", lambda: None, quality=0.85, batted_ball_type="LINER",
                           ev_mph=95, launch_deg=14, spray_deg=spray, initial_bases=bases,
                           baserunning_mode=mode)


def _movement(anim, rid):
    return next(m for m in anim.running_result.movements if m.runner_id == rid)


def test_a_liner_nobody_can_reach_is_run_on_before_it_lands():
    anim = sim.play_out(_liner(0))
    assert not anim._secured_in_flight
    route = anim._circuits["1"]
    # He read it and went from his lead, well before it came down. Waiting
    # for the bounce is what had him forced at second on a single.
    assert anim._drop_read_s is not None
    assert route.pieces[0].start_s == pytest.approx(anim._drop_read_s + DROP_READ_REACTION_S, abs=0.02)
    assert route.pieces[0].start_s < anim.flight_time_s - 1.0
    assert route.pieces[0].origin == pytest.approx(lead_point_ft(1))
    assert not route.contacts(1)
    runner = _movement(anim, "1")
    assert runner.out_s is None and runner.final_base >= 2


def test_a_caught_liner_takes_the_runner_back_off_his_lead_by_himself():
    anim = sim.play_out(_liner(-20))
    assert anim._secured_in_flight and anim._drop_read_s is None
    catch_s = anim._secured_at_ms / (1000 * anim.time_scale)
    back = anim._circuits["1"].pieces[0]
    assert back.lead_return
    assert back.start_s == pytest.approx(catch_s + LEAD_RETURN_REACTION_S)
    result = anim.running_result
    # He owed the retouch, but he never left for second.
    assert not any(e.label == "LEFT EARLY" for e in result.events)
    assert [r.resolution for r in result.retouches] == ["retouched"]
    runner = _movement(anim, "1")
    assert runner.final_base == 1 and runner.out_s is None


def test_a_runner_who_holds_on_a_hit_goes_back_once_it_is_fielded():
    anim = _liner(18, bases=(2,))
    anim.start_time = 0
    anim._elapsed = anim._secured_at_ms = anim._anim_ms(2.9)
    anim._run_decisions.add(("2", 2))  # he has elected not to try for third
    anim._secured = True
    anim._primary_role = "RF"
    anim.fielders["RF"].pos[:] = ha._to_screen(40, 220)
    anim._ball = anim._ball_shadow = tuple(anim.fielders["RF"].pos)
    anim._begin_return_play()
    route = anim._circuits["2"]
    # Not left standing off the bag with nowhere to arrive.
    assert route.pieces[0].lead_return
    assert route.pieces[0].start_s == pytest.approx(2.9 + LEAD_RETURN_REACTION_S)
    assert route.arrival_s < math.inf
    sim.play_out(anim)
    assert anim.finished
    assert _movement(anim, "2").final_base == 2


def test_in_manual_the_player_can_take_him_back_while_the_ball_is_up():
    anim = _liner(-20, mode="manual")
    anim.start_time = 0
    anim._elapsed = anim._anim_ms(0.4)
    runner = next(r for r in anim.presentation_frame().runners if r.runner_id == "1")
    assert runner.state == "leading"
    assert anim.retreat_runner()
    route = anim._circuits["1"]
    assert route.returning and route.target_base == 1
    assert route.position_at(route.arrival_s) == BASE_FT[1]
    sim.play_out(anim)
    result = anim.running_result
    assert anim._secured_in_flight
    assert not any(e.label == "LEFT EARLY" for e in result.events)
    assert _movement(anim, "1").out_s is None


def test_a_runner_the_read_sent_is_brought_back_if_the_ball_is_caught_after_all():
    anim = _liner(-20)
    anim._drop_read_s = 0.0  # a misread, forced: the real read never makes this one
    sim.play_out(anim)
    assert anim._secured_in_flight
    assert anim._read_sent == {"1"}
    catch_s = anim._secured_at_ms / (1000 * anim.time_scale)
    back = next(e for e in anim.running_result.events if e.label == "RETURN" and e.runner_id == "1")
    assert back.time_s == pytest.approx(catch_s + LEAD_RETURN_REACTION_S)
    assert back.base == 1
    assert any(e.label == "LEFT EARLY" and e.runner_id == "1" for e in anim.running_result.events)


@pytest.mark.slow
def test_a_runner_on_first_is_rarely_forced_at_second_on_a_ball_that_falls_in():
    """Over realistic balls in the air with a runner on first and none out.

    Before leads were held, every runner went back to his bag at contact, and
    53 of the first 100 of these that fell in had him forced at second.
    """
    dropped = forced = caught = doubled_off = misread = 0
    for i in range(300):
        rng = random.Random(1000 + i)
        while True:
            quality, launch, shape = sim.realistic_contact(rng)
            if shape != "GROUNDER":
                break
        spray = sim.realistic_spray(rng)
        random.seed(1000 + i)
        game = SimpleNamespace(batter=sim.StubBatter("R"), currentouts=0, game_mode="arcade")
        anim = sim.play_out(ha.HitAnimation(game, "IN_PLAY", lambda: None, quality=quality,
                                            batted_ball_type=shape, spray_deg=spray,
                                            launch_deg=launch, initial_bases=(1,)))
        assert anim.finished
        runner = _movement(anim, "1")
        if anim._secured_in_flight and not anim.is_error:
            caught += 1
            doubled_off += runner.out_s is not None
            misread += bool(anim._read_sent)
        else:
            dropped += 1
            forced += runner.out_s is not None
    assert dropped > 50 and caught > 150
    assert forced / dropped < 0.15
    assert doubled_off / caught < 0.03
    assert misread == 0
