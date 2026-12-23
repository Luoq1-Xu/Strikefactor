"""A best-of-five: its schedule, its score, and coming back to it later."""

import json
import random
from types import SimpleNamespace

import pytest

from strikefactor import paths
from strikefactor.data import gameday_sessions, series_store
from strikefactor.data.pitch_database import PitchDatabaseService
from strikefactor.gameplay import clubs
from strikefactor.gameplay.challenge_manager import ChallengeManager
from strikefactor.gameplay.game_states import GameDayTransitionState
from strikefactor.gameplay.gameday_manager import GameDayManager
from strikefactor.gameplay.series import Series
from strikefactor.main import Game
from strikefactor.ui.broadcast_hud import BroadcastHUD


@pytest.fixture(autouse=True)
def data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.ENV_VAR, str(tmp_path))
    monkeypatch.setattr(gameday_sessions, "SESSIONS_FILE",
                        str(tmp_path / paths.GAMEDAY_SESSIONS_FILE))
    monkeypatch.setattr(PitchDatabaseService, "get_instance",
                        lambda: SimpleNamespace(current_game_id="db-game"))
    return tmp_path


def _series(**kwargs):
    return Series(**{"id": "s1", "club_key": "nightcaps", "home_park": "fenway",
                     "difficulty": "amateur", "started_at": "", **kwargs})


def _finish(series, won, starter="kershaw", pitches=90):
    """Play the next game to the score asked for."""
    gm = series.new_game(starter)
    gm.player_score, gm.opponent_score = (4, 2) if won else (2, 4)
    gm.get_active_player_pitcher_stats().pitch_count = pitches
    gm.get_active_pitcher_stats().pitch_count = pitches
    series.finish_game(gm)
    return gm


# ---- The schedule ----------------------------------------------------------

def test_five_games_two_parks_and_the_rotation():
    series = _series()
    games = [_finish(series, won) for won in (True, False, True, False, True)]
    assert [g.ballpark for g in games] == [
        "fenway", "fenway", "yankee", "yankee", "fenway"]
    assert [g.player_is_home for g in games] == [True, True, False, False, True]
    assert [g.current_pitcher_name for g in games] == [
        "sale", "degrom", "misiorowski", "sale", "degrom"]
    assert all(g.difficulty == "amateur" for g in games)
    assert [g.series_game["game"] for g in games] == [1, 2, 3, 4, 5]
    assert series.won and series.over and not series.lost


def test_both_staffs_carry_what_they_threw():
    series = _series()
    _finish(series, True)
    assert series.carried == {"kershaw": 70, "sale": 70}
    second = _finish(series, False, "scherzer")
    assert second.carried == {"kershaw": 70, "sale": 70}
    assert series.carried == {"kershaw": 50, "sale": 50,
                              "scherzer": 70, "degrom": 70}
    _finish(series, True, "glasnow")
    fourth = series.new_game("kershaw")
    assert fourth.get_active_player_pitcher_stats().carried == 30
    assert fourth.get_active_pitcher_stats().carried == 30, "Sale's second start"


def test_three_wins_end_it_for_either_side():
    series = _series()
    for _ in range(3):
        assert not series.over
        _finish(series, False)
    assert series.lost and series.over and not series.won
    assert (series.wins, series.losses) == (0, 3)


def test_the_result_says_who_started_and_how_it_ended():
    series = _series()
    gm = series.new_game("snell")
    gm.player_score, gm.opponent_score, gm.is_walkoff = 5, 4, True
    gm.opponent_inning_scores = [0] * 10
    gm.substitute_player_relief_pitcher()
    series.finish_game(gm)
    assert series.games == [{
        "player_score": 5, "opponent_score": 4, "innings": 10, "walkoff": True,
        "player_starter": "snell", "opponent_starter": "sale"}]


def test_the_innings_count_the_ninth_the_home_club_did_not_need():
    series = _series()
    gm = series.new_game("snell")
    gm.player_score, gm.opponent_score = 2, 5
    gm.player_inning_scores, gm.opponent_inning_scores = [0] * 9, [0] * 8
    series.finish_game(gm)
    assert series.games[0]["innings"] == 9


# ---- The club on the other side --------------------------------------------

def test_the_first_club_hits_like_any_opponent_and_each_one_after_hits_more():
    def hits(club):
        probs = GameDayManager(club=club, player_starter="kershaw")
        probs = probs._get_adjusted_probabilities()
        return sum(probs[h] for h in ("SINGLE", "DOUBLE", "TRIPLE", "HOME RUN"))

    ladder = [hits(club) for club in clubs.CLUBS]
    assert ladder == sorted(ladder) and len(set(ladder)) == len(ladder)
    assert ladder[0] == pytest.approx(hits(None))


def test_a_scoreboard_shows_the_club_s_own_letters():
    """The broadcast HUD cut the opponent's name to three letters."""
    hud = object.__new__(BroadcastHUD)
    assert hud._opponent_abbrev(GameDayManager()) == "OPP"
    assert [hud._opponent_abbrev(GameDayManager(club=c)) for c in clubs.CLUBS] == [
        "SF", "NY", "LA"]


@pytest.mark.parametrize("mine,theirs,headline", [
    (3, 2, "YOU TOOK IT."), (2, 3, "TOUGH ONE.")])
def test_the_final_screen_knows_a_named_opponent_lost_or_won(mine, theirs, headline):
    gm = _series().new_game("kershaw")
    gm.player_score, gm.opponent_score = mine, theirs
    state = GameDayTransitionState(SimpleNamespace(gameday_manager=gm))
    assert state._result_text()[1] == headline


# ---- On disk ---------------------------------------------------------------

def test_a_series_comes_back_as_it_was(data_dir):
    assert series_store.latest() is None
    series = series_store.begin("headliners", "daikin", "rookie")
    _finish(series, True)
    gm = series.new_game("scherzer")
    series.current = gameday_sessions.build_record(gm, "SIMULATING")
    series_store.save(series)

    again = series_store.latest()
    assert again.to_dict() == json.loads(json.dumps(series.to_dict()))
    assert again.club is clubs.HEADLINERS and again.game_number == 2
    resumed = GameDayManager.from_dict(again.current["state"])
    assert resumed.club is clubs.HEADLINERS and resumed.opponent_name == "Headliners"
    assert resumed.series_game == {"id": series.id, "game": 2}
    assert resumed.carried == gm.carried and resumed.ballpark == "daikin"


def test_starting_over_forfeits_only_what_was_begun():
    untouched = series_store.begin("nightcaps", "neutral", "amateur")
    series = series_store.begin("nightcaps", "neutral", "amateur")
    assert series.id != untouched.id
    assert series_store.record("nightcaps") == (0, 0), "nothing was played"

    series.current = gameday_sessions.build_record(series.new_game("snell"), "LEADOFF")
    series_store.save(series)
    series_store.begin("sourdoughs", "neutral", "amateur")
    assert series_store.record("nightcaps") == (0, 1), "a game was under way"
    assert series_store.record("sourdoughs") == (0, 0)


def test_a_finished_series_is_counted_once_and_not_forfeited():
    series = series_store.begin("nightcaps", "neutral", "amateur")
    for _ in range(3):
        _finish(series, True)
        series_store.save(series)
    assert series_store.record("nightcaps") == (1, 0)
    assert series_store.latest().over, "still there to look at"
    series_store.begin("nightcaps", "neutral", "amateur")
    assert series_store.record("nightcaps") == (1, 0)


@pytest.mark.parametrize("contents", [
    "{not json", "[]", '{"series": [{"id": "x"}]}',
    '{"series": [{"id": "x", "club_key": "gone", "home_park": "neutral", '
    '"difficulty": "amateur", "started_at": ""}]}',
])
def test_an_unreadable_file_is_moved_aside(data_dir, contents):
    path = data_dir / paths.GAMEDAY_SERIES_FILE
    path.write_text(contents)
    assert series_store.latest() is None
    kept = [p for p in data_dir.iterdir() if ".corrupt-" in p.name]
    assert [p.read_text() for p in kept] == [contents]


# ---- Playing it ------------------------------------------------------------

class _Playing:
    """`Game`'s own series methods over the little they touch."""

    def __init__(self):
        self.in_gameday_mode, self.gameday_manager, self.series = False, None, None
        self.challenge_manager = ChallengeManager()
        self.difficulty = "hall_of_fame"
        self.settings_manager = SimpleNamespace(
            set_session_difficulty=lambda value: setattr(self, "difficulty", value))
        pitcher = SimpleNamespace(set_fatigue_stats=lambda stats: None)
        self.pitcher_manager = SimpleNamespace(
            set_current_pitcher=lambda name: setattr(self, "facing", name),
            get_current_pitcher=lambda: pitcher)
        self.game_stats = SimpleNamespace(reset_game_stats=lambda: None)
        self.scoreKeeper = SimpleNamespace(reset=lambda: None)
        self.state_manager = SimpleNamespace(change_state=lambda name: None)
        self.parks = []

    def _reset_review(self):
        pass

    def _begin_session(self, mode, ballpark=None):
        self.parks.append(ballpark)

    def _db_start_game(self, mode, pitcher_name=None):
        pass

    def _db_resume_game(self, game_id):
        self.reopened = game_id


for _name in ("play_series_game", "finish_series_game", "_save_series",
              "_start_gameday", "_resume_gameday", "autosave_gameday_session",
              "_persist_gameday_challenges"):
    setattr(_Playing, _name, getattr(Game, _name))


def test_a_series_game_is_kept_in_its_series():
    """Not in the list of one-off games, which drops the oldest of ten."""
    series_store.begin("sourdoughs", "fenway", "professional")
    game = _Playing()
    game.play_series_game("glasnow")
    assert (game.facing, game.parks, game.difficulty) == (
        "mcclanahan", ["fenway"], "professional")
    assert game.gameday_manager.current_player_pitcher_name == "glasnow"

    game.gameday_manager.current_inning = 4
    game.autosave_gameday_session("SHOW_SCORE")
    game.challenge_manager.consume("home", successful=False)
    game._persist_gameday_challenges()
    assert gameday_sessions.load_sessions() == []

    later = _Playing()
    later.play_series_game("kershaw")      # too late to change the starter
    assert later.gameday_manager.current_inning == 4
    assert later.gameday_manager.current_player_pitcher_name == "glasnow"
    assert later._resuming_gameday_phase == "SHOW_SCORE"
    assert later.challenge_manager.remaining("home") == later.challenge_manager.per_side - 1
    assert (later.parks, later.reopened, later.difficulty) == (
        ["fenway"], "db-game", "professional")


def test_the_series_moves_on_when_a_game_is_finished():
    random.seed(3)
    series_store.begin("sourdoughs", "neutral", "amateur")
    game = _Playing()
    for number in range(1, 4):
        game.play_series_game("kershaw")
        gm = game.gameday_manager
        assert gm.series_game["game"] == number
        game.autosave_gameday_session("SIMULATING")
        gm.player_score = 1
        game.finish_series_game()
        assert series_store.latest().current is None
    assert series_store.record("sourdoughs") == (1, 0)
    before = game.gameday_manager
    game.play_series_game("kershaw")
    assert game.gameday_manager is before, "it is over"


def test_a_one_off_game_leaves_the_series_alone():
    series_store.begin("sourdoughs", "neutral", "amateur")
    game = _Playing()
    game._start_gameday(GameDayManager(starter_name="sale"))
    game.autosave_gameday_session("LEADOFF")
    game.finish_series_game()
    assert len(gameday_sessions.load_sessions()) == 1
    assert not series_store.latest().begun
