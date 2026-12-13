"""Manual controls must not reveal a home run before the ball clears the wall."""

import copy
import math
import random
from types import SimpleNamespace

import pytest

from strikefactor import outcomes
from strikefactor.gameplay import hit_animation as ha
from strikefactor.gameplay import runner_motion
from strikefactor.gameplay.base_geometry import BASE_FT
from strikefactor.gameplay.fielding_record import FieldingRecorder


def _animation(outcome=outcomes.HOME_RUN, *, mode="manual", bases=(), outs=0, hand="R"):
    random.seed(21)
    game = SimpleNamespace(batter=SimpleNamespace(get_handedness=lambda: hand), currentouts=outs)
    animation = ha.HitAnimation(game, outcome, lambda: None, quality=0.9,
        batted_ball_type="FLY", ev_mph=110, launch_deg=32, spray_deg=18,
        initial_bases=bases, baserunning_mode=mode, send_key_name="J", retreat_key_name="K")
    animation.update(0)
    return animation


@pytest.mark.parametrize("bases,outs", [((), 0), ((1,), 0), ((1, 2, 3), 0), ((1, 2, 3), 2)])
@pytest.mark.parametrize("hand", ["R", "L"])
def test_home_run_keeps_the_same_early_controls_and_routes_as_a_fly_ball(bases, outs, hand):
    homer = _animation(bases=bases, outs=outs, hand=hand)
    fly = _animation("IN_PLAY", bases=bases, outs=outs, hand=hand)
    for time_ms in (400, 2000):
        homer.update(time_ms)
        fly.update(time_ms)
        assert not homer.banner_ready
        assert homer.presentation_frame().send_control == fly.presentation_frame().send_control
        for rid, route in homer._circuits.items():
            ordinary = fly._circuits[rid]
            assert route.target_base == ordinary.target_base
            assert route.position_at(time_ms / 1000) == pytest.approx(ordinary.position_at(time_ms / 1000))
    if not bases or outs == 2:
        assert homer.presentation_frame().send_control is not None
        assert homer.presentation_frame().send_control[4] == "J"


@pytest.mark.parametrize("step_ms", [16, 250])
@pytest.mark.parametrize("mode", ["auto", "manual"])
@pytest.mark.parametrize("bases,outs", [((), 0), ((1, 2, 3), 0), ((1, 2, 3), 2)])
def test_fence_confirmation_hides_controls_and_sends_every_runner_home(step_ms, mode, bases, outs):
    anim = _animation(mode=mode, bases=bases, outs=outs)
    recorder = FieldingRecorder(anim, "home run running")
    while not anim.banner_ready:
        anim.update(anim._elapsed + step_ms)
        recorder.capture(anim)
        if not anim.banner_ready:
            assert not ha._point_outside_wall(anim._ball_shadow)
            assert anim._hr_confirmed_s is None
    assert not anim.finished
    assert anim._hr_confirmed_s == pytest.approx(anim._hr_fence_ms / (1000 * anim.time_scale))
    assert ha._point_outside_wall(anim._ball_shadow)
    assert anim.baserunning.closed
    assert anim.baserunning.reason == "home run confirmed"
    assert anim.presentation_frame().send_control is None
    assert all(route.target_base == 4 for route in anim._circuits.values())
    assert not anim.send_runner()
    assert not anim.retreat_runner()
    for _ in range(2000):
        anim.update(anim._elapsed + step_ms)
        recorder.capture(anim)
        if anim.finished:
            break
    assert anim.finished
    record = recorder.record
    confirmed = next(e for e in record.events if e.label == "HOME RUN CONFIRMED")
    assert record.sample(confirmed.time_ms).send_control is None
    assert record.outcome == outcomes.HOME_RUN
    for rid, route in anim._circuits.items():
        frame = anim.runner_frame(anim._elapsed) if rid == "B" else anim._circuit_frame(rid, anim._elapsed / 1000)
        assert frame.state == "scored"
        assert frame.pos == pytest.approx(ha.HOME)
        assert [base for base, _ in route.touches()] == list(range(route.start_base + 1, 5))
        assert route.position_at(route.arrival_s) == BASE_FT[4]


def test_confirmation_cancels_a_queued_send_and_preserves_the_played_route():
    anim = _animation()
    anim.update(400)
    assert anim.send_runner()
    assert anim.baserunning.pending_base == 2
    anim.update(anim._hr_fence_ms - 1)
    assert not anim.banner_ready
    assert anim.presentation_frame().send_control is not None
    # Queue another optional base while the second-base leg is underway.
    assert anim.send_runner()
    assert anim.baserunning.pending_base == 3
    route = anim._circuits["B"]
    observed = [(t, route.position_at(t), route.touches(t)) for t in (0.4, 2.0, 3.0)]
    anim.update(anim._hr_fence_ms)
    assert anim.banner_ready
    assert anim.baserunning.pending_base is None
    assert anim.baserunning.commands[-1]["status"] == "cancelled"
    assert anim.baserunning.commands[-1]["reason"] == "home run confirmed"
    assert route.target_base == 4
    for time_s, position, touches in observed:
        assert route.position_at(time_s) == pytest.approx(position)
        assert route.touches(time_s) == touches


def test_confirmation_turns_a_retreating_runner_home_without_a_position_jump():
    anim = _animation(bases=(2,), outs=2)
    anim.update(400)
    assert anim.retreat_runner()
    assert anim._circuits["2"].returning
    anim.update(anim._hr_fence_ms - 1)
    now_s = anim._elapsed / 1000
    observed = {rid: route.position_at(now_s) for rid, route in anim._circuits.items()}
    anim.update(anim._hr_fence_ms)
    assert anim.banner_ready
    for rid, route in anim._circuits.items():
        assert not route.returning
        assert route.target_base == 4
        assert route.position_at(now_s) == pytest.approx(observed[rid])
        assert route.position_at(route.arrival_s) == BASE_FT[4]


def _trot_to_the_end(anim, step_ms=16):
    for _ in range(3000):
        anim.update(anim._elapsed + step_ms)
        if anim.finished:
            return
    pytest.fail("home run trot did not finish")


def _assert_nobody_passes(anim, spacing_ft):
    """Each runner stays behind the one in front, along the base path, until he scores.

    To a tenth of a foot: the trot is checked every `TROT_CHECK_S`, and
    this samples ten times as finely.
    """
    order = sorted(anim._circuits.values(), key=lambda route: route.start_base, reverse=True)
    for ahead, behind in zip(order, order[1:]):
        t = anim._hr_confirmed_s
        while t < ahead.arrival_s:
            assert behind.progress_ft(t) <= ahead.progress_ft(t) - spacing_ft + 0.1, t
            t += 0.01
        for base in range(ahead.start_base + 1, 5):
            assert behind.arrival_at(base) > ahead.arrival_at(base)


@pytest.mark.parametrize("bases", [(1,), (1, 2), (1, 2, 3)])
@pytest.mark.parametrize("mode", ["auto", "manual"])
def test_a_faster_batter_trots_behind_the_runner_from_first(mode, bases):
    # The screenshot: a runner held his lead off first on a ball in the air,
    # and a quicker batter ran up his back and passed him (OBR 5.09(b)(9)).
    anim = _animation(mode=mode, bases=bases)
    anim._circuits["B"].sprint_fts = 31.0  # elite; the runners are league average
    _trot_to_the_end(anim)
    _assert_nobody_passes(anim, runner_motion.RUNNER_SPACING_FT)
    assert anim._circuits["B"].sprint_fts == 31.0  # his speed is his own; only the trot eased


def test_a_batter_reaching_first_as_the_runner_leaves_it_waits_for_him():
    # Manual Retreat put the runner back on first as the batter got there.
    anim = _animation(bases=(1,))
    anim.update(400)
    assert anim.retreat_runner()
    _trot_to_the_end(anim)
    batter, runner = anim._circuits["B"], anim._circuits["1"]
    assert all(t > runner.arrival_at(base) for base, t in batter.touches() if base > 1)
    t = anim._hr_confirmed_s
    while t < runner.arrival_s:
        assert batter.progress_ft(t) <= runner.progress_ft(t) + 1e-6
        t += 0.01
    # He waits rather than crawl: the trot ends within a few seconds of the runner's.
    assert batter.arrival_s - runner.arrival_s < 4.0


def test_a_runner_with_room_ahead_runs_his_own_route():
    ahead = runner_motion.CircuitRun(None, 27.0, start_base=3, lead_ft=runner_motion.LEAD_FT[3])
    runner_motion.run_home(ahead, 4.0)
    batter = runner_motion.CircuitRun(runner_motion.BatterRun(4.3), 29.0)
    free = copy.deepcopy(batter)
    runner_motion.run_home(free, 4.0)
    assert runner_motion.run_home(batter, 4.0, ahead=ahead) == (29.0, None)
    assert [p.arrival_s for p in batter.pieces] == [p.arrival_s for p in free.pieces]


def _closest_live_approach(anim, a="B", b="1"):
    """Nearest the two runners come, in feet, while neither is out or has scored."""
    one, two = anim._circuits[a], anim._circuits[b]
    end_s = max(r.arrival_s for r in (one, two) if math.isfinite(r.arrival_s))
    closest, t = math.inf, 0.0
    while t <= end_s:
        if all((r.stopped_at_s is None or t < r.stopped_at_s) and r.base_at(t) < 4 for r in (one, two)):
            closest = min(closest, math.dist(one.position_at(t), two.position_at(t)))
        t += 0.01
    return closest


def _retreat_runner_from_first(outcome, at_ms, **kw):
    anim = _animation(outcome, bases=(1,), **kw)
    anim.update(at_ms(anim) if callable(at_ms) else at_ms)
    assert anim.retreat_runner()
    _trot_to_the_end(anim)
    return anim


@pytest.mark.parametrize("hand", ["R", "L"])
def test_the_batter_pulls_up_short_of_first_while_the_runner_is_back_on_it(hand):
    # Manual Retreat sent the runner from first back to tag up, and the
    # batter used to stand on the same bag with him until the homer was
    # confirmed. The bag is the runner's: the batter stops short of it.
    anim = _retreat_runner_from_first(outcomes.HOME_RUN, 400, hand=hand)
    batter, runner = anim._circuits["B"], anim._circuits["1"]
    give_way = next(e for e in anim._running_events if e.label == "GIVE WAY")
    assert give_way.time_s < batter.first.arrival_s  # on his way, not on the bag
    assert math.dist(batter.position_at(anim._hr_confirmed_s), BASE_FT[1]) == pytest.approx(
        runner_motion.RUNNER_SPACING_FT)
    assert _closest_live_approach(anim) >= 8.0
    # He takes first only after the runner has left it, then trots behind him.
    left_s = max(leave for _, leave in runner.contacts(1))
    assert [base for base, _ in batter.touches()] == [1, 2, 3, 4]
    assert batter.arrival_at(1) > left_s
    _assert_nobody_passes(anim, runner_motion.RUNNER_SPACING_FT)


@pytest.mark.parametrize("hand", ["R", "L"])
def test_a_batter_already_on_first_steps_off_it_for_the_runner_going_back(hand):
    anim = _retreat_runner_from_first(outcomes.HOME_RUN,
        lambda anim: anim._anim_ms(anim._circuits["B"].first.arrival_s) + 50, hand=hand)
    batter = anim._circuits["B"]
    give_way = next(e for e in anim._running_events if e.label == "GIVE WAY")
    assert give_way.time_s > batter.first.arrival_s
    # The touch he made stands; he touches the bag again on his way round.
    assert [base for base, _ in batter.touches()] == [1, 1, 2, 3, 4]
    assert batter.touches()[0][1] == batter.first.arrival_s
    assert _closest_live_approach(anim) >= 8.0
    _assert_nobody_passes(anim, runner_motion.RUNNER_SPACING_FT)


def test_a_batter_giving_way_is_out_where_he_stands_on_a_catch():
    anim = _retreat_runner_from_first("IN_PLAY", 400)
    batter = anim._circuits["B"]
    assert anim.classified_outcome == outcomes.FLYOUT
    assert batter.giving_way and batter.stopped_at_s is not None
    assert batter.touches() == ()  # he never reached first
    assert _closest_live_approach(anim) >= 8.0


def test_a_batter_giving_way_takes_first_once_a_drop_forces_the_runner_off_it():
    random.seed(21)
    game = SimpleNamespace(batter=SimpleNamespace(get_handedness=lambda: "R"), currentouts=0)
    anim = ha.HitAnimation(game, "IN_PLAY", lambda: None, quality=0.9, batted_ball_type="FLY",
        ev_mph=98, launch_deg=32, spray_deg=24, initial_bases=(1,), baserunning_mode="manual",
        send_key_name="J", retreat_key_name="K")
    anim.update(0)
    anim.update(400)
    assert anim.retreat_runner()
    _trot_to_the_end(anim)
    batter, runner = anim._circuits["B"], anim._circuits["1"]
    assert anim.classified_outcome == outcomes.SINGLE
    assert any(e.label == "FORCED ADVANCE" and e.runner_id == "1" for e in anim._running_events)
    assert batter.stopped_at_s is None and batter.base_at(math.inf) == 1
    assert batter.arrival_at(1) > max(leave for _, leave in runner.contacts(1))
    assert _closest_live_approach(anim) >= 8.0


def test_giving_way_stops_short_without_touching_and_keeps_earlier_touches():
    line = runner_motion.BatterRun(4.2)
    spot_s = line.time_short_of_first(12.0)
    spot = line.position_at(spot_s)
    assert math.dist(spot, BASE_FT[1]) == pytest.approx(12.0)
    short = runner_motion.CircuitRun(line, 27.0)
    short.give_way(spot, spot_s)
    assert short.giving_way and short.touches() == () and short.arrival_at(1) == math.inf
    assert short.position_at(9.0) == pytest.approx(spot)
    assert short.base_at(9.0) == 0 and not short.commit_next(9.0)
    # On the bag already: he steps back off it, and the touch he made stands.
    on_bag = runner_motion.CircuitRun(line, 27.0)
    on_bag.give_way(spot, 5.0)
    assert on_bag.touches() == ((1, line.arrival_s),)
    assert on_bag.contacts(1) == ((line.arrival_s, 5.0),)
    assert on_bag.position_at(5.0) == pytest.approx(BASE_FT[1])
    assert on_bag.position_at(9.0) == pytest.approx(spot)
    # Going on takes him back to the bag, for a second touch.
    on_bag.resume_to(1, 9.0)
    assert not on_bag.giving_way and [b for b, _ in on_bag.touches()] == [1, 1]
