"""What a series carries from one game to the next: tired arms and set staffs."""

import json
import random

import pytest

from strikefactor.config import ALL_PITCHERS
from strikefactor.gameplay import clubs, park, rest
from strikefactor.gameplay.gameday_manager import (
    PITCHER_ATTRS,
    GameDayManager,
    PitcherStats,
)
from strikefactor.gameplay.hit_outcome_manager import HitOutcomeManager
from strikefactor.helpers import ScoreKeeper

CLUB = clubs.NIGHTCAPS


def _game(number=1, starter="kershaw", carried=None):
    return GameDayManager(starter_name=CLUB.starter(number),
                          club=CLUB.key,
                          player_starter=starter, carried=carried)


# ---- A tired arm -----------------------------------------------------------

def test_a_rested_arm_tires_as_it_always_did():
    stats = PitcherStats("sale")
    for pitches, fatigue in ((0, 0.0), (30, 0.0), (75, 0.5), (120, 1.0), (130, 1.0)):
        stats.pitch_count = pitches
        assert stats.fatigue == pytest.approx(fatigue)
    assert stats.short_rest == 0 and stats.get_timing_ease() == 1.0


def test_what_is_left_over_counts_from_the_first_pitch():
    """The game's own pitches cost nothing for the first thirty. The last
    game's are there at once, for either side."""
    fresh, tired = PitcherStats("sale"), PitcherStats("sale", 30, 100)
    assert tired.pitch_count == 0 and tired.spent == 30
    assert tired.fatigue == pytest.approx(0.3) and fresh.fatigue == 0
    assert tired.get_velocity_modifier() < fresh.get_velocity_modifier()
    assert tired.get_timing_ease() == pytest.approx(1.3)
    assert tired.get_fatigue_label() != fresh.get_fatigue_label()

    rested, short = _game(), _game(carried={"kershaw": 30})
    assert rested._get_pitcher_fatigue_boost() == 0
    assert short._get_pitcher_fatigue_boost() == pytest.approx(0.3)
    hits = ("SINGLE", "DOUBLE", "TRIPLE", "HOME RUN")
    assert sum(short._get_adjusted_probabilities(0.3)[h] for h in hits) > sum(
        rested._get_adjusted_probabilities(0.0)[h] for h in hits)


def test_the_same_pitches_are_more_to_a_closer_than_to_a_starter():
    gm = _game(carried={"kershaw": 11, "chapman": 11})
    assert gm._new_stats("kershaw").short_rest == pytest.approx(0.11)
    assert gm._new_stats("chapman").short_rest == pytest.approx(0.5)


def test_the_player_times_a_tired_pitcher_more_easily():
    """It reaches the swing where difficulty does, so the replay and the foul
    line see the window that was swung in."""
    manager = HitOutcomeManager(ScoreKeeper(), None)
    zone, window = manager.contact_multipliers(1)
    strict = manager._foul_threshold(1)
    manager.timing_ease = PitcherStats("sale", 20, 100).get_timing_ease()
    assert manager.contact_multipliers(1) == (zone, pytest.approx(window * 1.2))
    assert manager.contact_multipliers(2)[1] == pytest.approx(1.2)
    assert manager._foul_threshold(1) < strict


# ---- From one day to the next ----------------------------------------------

def test_a_starter_is_nearly_himself_by_the_fifth_game():
    left, days = 90, []
    for _ in range(5):
        left = rest.next_day(left, is_reliever=False)
        days.append(left)
    assert days == [70, 50, 30, 10, 0]
    assert rest.next_day(22, is_reliever=True) == 12


def test_everyone_on_both_staffs_rests_a_day():
    """The ones who pitched, the ones who did not, and the rotation's other
    starters, who are in neither bullpen and on nobody's line that day."""
    gm = _game(2, "scherzer", {"kershaw": 70, "sale": 50, "woo": 8, "mcclanahan": 25})
    assert gm.current_pitcher_name == "degrom"
    gm.get_active_pitcher_stats().pitch_count = 80
    gm.get_active_player_pitcher_stats().pitch_count = 95
    gm.player_pitcher_stats["chapman"] = gm._new_stats("chapman")
    gm.player_pitcher_stats["chapman"].pitch_count = 15
    gm.opponent_pitcher_stats["mcclanahan"] = gm._new_stats("mcclanahan")
    gm.opponent_pitcher_stats["mcclanahan"].pitch_count = 12
    assert gm.carried_into_next_game() == {
        "kershaw": 50, "scherzer": 75, "chapman": 5,
        "sale": 30, "degrom": 60, "mcclanahan": 27}


def test_no_name_is_on_both_staffs():
    """One dict says what everybody carries."""
    assert not set(ALL_PITCHERS) & set(PITCHER_ATTRS)


def test_a_saved_game_remembers_who_was_tired():
    gm = _game(4, "kershaw", {"kershaw": 30, "sale": 25, "woo": 20})
    gm.get_active_pitcher_stats().pitch_count = 12
    saved = json.loads(json.dumps(gm.to_dict()))
    again = GameDayManager.from_dict(saved)
    assert again.carried == gm.carried
    assert again.get_active_pitcher_stats().fatigue == pytest.approx(0.25)
    assert again.get_active_player_pitcher_stats().carried == 30
    assert again._new_stats("woo").carried == 20, "not in the game yet"
    assert again.opponent_pitcher_preset["relievers"] == CLUB.bullpen
    assert again.carried_into_next_game() == gm.carried_into_next_game()

    del saved["carried"]
    for side in ("opponent_pitcher_stats", "player_pitcher_stats"):
        for line in saved[side].values():
            del line["carried"], line["workload"]
    old = GameDayManager.from_dict(saved)
    assert old.carried == {} and old.get_active_pitcher_stats().short_rest == 0


# ---- Who pitches -----------------------------------------------------------

def test_a_series_names_both_starters_and_the_bullpen():
    random.seed(4)
    gm = _game(3, "yesavage")
    assert gm.current_pitcher_name == CLUB.rotation[2]
    assert gm.current_player_pitcher_name == "yesavage"
    came_in = [gm.substitute_relief_pitcher() for _ in CLUB.bullpen]
    assert sorted(came_in) == sorted(CLUB.bullpen)
    assert gm.substitute_relief_pitcher() is None
    assert not set(CLUB.rotation) & set(came_in)


def test_a_one_off_game_still_draws_its_own():
    gm = GameDayManager(starter_name="sale")
    assert set(gm.available_opponent_relievers) == set(ALL_PITCHERS) - {"sale"}
    assert gm.current_player_pitcher_name in gm.player_pitcher_preset["starters"]
    assert gm.carried == {}
    drawn = GameDayManager(player_starter="chapman").current_player_pitcher_name
    assert drawn in gm.player_pitcher_preset["starters"], "a reliever cannot start"


def test_leftover_pitches_shorten_the_outing():
    """They count toward the limit, on either side."""
    gm = _game(carried={"kershaw": 70})
    gm.get_active_player_pitcher_stats().pitch_count = 29
    assert gm._get_pull_score() < 1.0
    gm.get_active_player_pitcher_stats().pitch_count = 30
    assert gm._get_pull_score() == 1.0

    def pulled(left):
        game = _game(carried={"sale": left})
        game.get_active_pitcher_stats().pitch_count = 60
        random.seed(1)
        return sum(game.should_consider_relief_pitcher() for _ in range(200))

    assert pulled(0) == 0
    assert pulled(50) > 150


def test_the_bullpen_uses_its_fresher_arms_first():
    gm = _game()
    assert gm._pick_player_reliever() == "lauer", "the first of the middle arms"
    gm = _game(carried={"lauer": 9, "woo": 4})
    assert gm._pick_player_reliever() == "miller"
    # All three are spent, so the long man comes in ahead of them...
    worn = {"lauer": 20, "woo": 25, "miller": 28}
    assert _game(carried=worn)._pick_player_reliever() == "hoffman"
    # ...and with nobody else to turn to, the least tired of them does.
    gm = _game(carried=worn)
    gm.available_player_relievers = ["miller", "lauer", "woo"]
    assert gm._pick_player_reliever() == "lauer"


def test_the_opponent_rests_its_worn_out_reliever():
    random.seed(2)
    worn, *others = CLUB.bullpen
    first = {_game(carried={worn: 21}).substitute_relief_pitcher() for _ in range(60)}
    assert first == set(others)
    gm = _game(carried=dict.fromkeys(CLUB.bullpen, 30))
    assert gm.substitute_relief_pitcher() in CLUB.bullpen, "somebody has to"


# ---- The clubs -------------------------------------------------------------

@pytest.mark.parametrize("club", clubs.CLUBS.values(), ids=lambda c: c.key)
def test_a_club_has_a_full_staff_and_a_home(club):
    assert len(club.rotation) == 3
    assert sorted((*club.rotation, *club.bullpen)) == sorted(ALL_PITCHERS)
    assert club.ballpark in park.PARKS and club.ballpark != "neutral"
    assert [club.starter(g) for g in range(1, 6)] == [
        *club.rotation, *club.rotation[:2]]
    assert club.name == f"{club.city} {club.nickname}"
