"""GameDay away from home: the visitors bat first, whoever they are.

"The top of the inning" and "the opponent's half" were one thing until there
were road games. These are the places that have to know which of the two they
mean, with the home game beside the road one wherever both must hold.
"""

import json
import random
from types import SimpleNamespace

import pygame
import pytest

from strikefactor import outcomes
from strikefactor.data import gameday_sessions
from strikefactor.gameplay.game_states import (
    GameDayHistoryState,
    GameDayTransitionState,
)
from strikefactor.gameplay.gameday_manager import GameDayManager, GameEvent
from strikefactor.ui import gameday_theme as gdt
from strikefactor.ui.play_by_play_panel import PlayByPlayPanel

BOTH = pytest.mark.parametrize("home", [True, False], ids=["home", "road"])


def _manager(home, **kwargs):
    return GameDayManager(difficulty="amateur", starter_name="sale",
                          player_is_home=home, **kwargs)


class _Game:
    """As much of `Game` as the between-innings screen asks for."""

    def __init__(self, manager, monkeypatch, runs=lambda: 0):
        self.gameday_manager = manager
        self.banner = SimpleNamespace(hide_banner=lambda: None)
        self.pending_challenge = self._resuming_gameday_phase = None
        self.saved, self.halves = [], []
        self.current_pitcher = SimpleNamespace(
            clear_fatigue_stats=lambda: None, set_fatigue_stats=lambda s: None)
        self.pitcher_manager = SimpleNamespace(
            get_pitcher=lambda name: None)
        self.state_manager = SimpleNamespace(change_state=self._bat)
        self.game_stats = SimpleNamespace(reset_game_stats=lambda: None)
        self.scoreKeeper = SimpleNamespace(reset=lambda: None,
                                           set_pitcher=lambda name: None)
        self.scorebug = SimpleNamespace()
        self.runs = runs
        self.screen = GameDayTransitionState(self)
        monkeypatch.setattr(self.screen, "_save_result_once",
                            lambda: self.saved.append(manager.get_winner()))

    def autosave_gameday_session(self, phase):
        self.autosaved = phase

    def clear_gameday_session(self, session_uuid):
        self.autosaved = None

    def _bat(self, state):
        """The player's half: the runs asked for, then three strikeouts."""
        assert state == "gameplay"
        gm = self.gameday_manager
        assert not gm.opponent_batting
        self.halves.append((gm.current_inning, gm.is_top_inning))
        for _ in range(self.runs()):
            gm.record_player_at_bat("HOME RUN", 1)
            if gm.check_walkoff():
                break
        else:
            for _ in range(3):
                gm.record_player_at_bat("STRIKEOUT")
        self.screen.enter()

    def play(self):
        """Press the primary button until the game is over."""
        self.screen.enter()
        for _ in range(200):
            if self.screen.phase == "FINAL":
                return self
            action = self.screen.buttons()[0].action
            getattr(self.screen, self.screen._BUTTON_ACTIONS[action])()
        raise AssertionError("the game never ended")


def _finished(home, monkeypatch, seed):
    random.seed(seed)
    runs = random.Random(seed)
    return _Game(_manager(home), monkeypatch,
                 lambda: runs.choice((0, 0, 0, 0, 1, 1, 2))).play()


# ---- Who is up -------------------------------------------------------------

@BOTH
def test_the_visitors_bat_in_the_top(home):
    gm = _manager(home)
    assert gm.is_top_inning
    assert gm.opponent_batting is home
    gm.end_half_inning()
    assert not gm.is_top_inning and gm.current_inning == 1
    assert gm.opponent_batting is not home
    gm.end_half_inning()
    assert gm.is_top_inning and gm.current_inning == 2


@BOTH
def test_a_whole_game_adds_up(home, monkeypatch):
    """Innings, runs, hits and plays each belong to the side that made them,
    over enough games to see every kind of ending."""
    endings = set()
    for seed in range(60):
        game = _finished(home, monkeypatch, seed)
        gm = game.gameday_manager
        mine, theirs = gm.player_inning_scores, gm.opponent_inning_scores
        assert sum(mine) == gm.player_score
        assert sum(theirs) == gm.opponent_score
        assert gm.player_score != gm.opponent_score
        assert game.saved == [gm.get_winner()], "saved once"

        visitors, hosts = (theirs, mine) if home else (mine, theirs)
        assert len(visitors) == gm.current_inning >= 9
        hosts_lead = sum(hosts) > sum(visitors)
        # The home half of the last inning is not played with the game won.
        assert len(visitors) - len(hosts) in ((0, 1) if hosts_lead else (0,))
        if gm.is_walkoff:
            assert hosts_lead and len(hosts) == len(visitors)
            assert sum(hosts[:-1]) <= sum(visitors)
        elif hosts_lead:
            assert len(hosts) == len(visitors) - 1

        for event in gm.event_log:
            if event.result.startswith("MOUND VISIT"):
                continue
            assert event.opponent_batting is (event.batter_name != "Player")
            assert event.is_top is (event.opponent_batting is home)
        assert [h[0] for h in game.halves] == list(range(1, len(mine) + 1))
        assert {h[1] for h in game.halves} == {not home}
        endings.add((gm.is_walkoff, hosts_lead, len(visitors) > 9))

    assert {e[:2] for e in endings} == {(True, True), (False, True), (False, False)}
    assert {e[2] for e in endings} == {True, False}, "some went to extras"


# ---- The end of a game -----------------------------------------------------

@BOTH
@pytest.mark.parametrize("player_up", [True, False])
def test_only_the_home_team_can_walk_it_off(home, player_up):
    gm = _manager(home)
    gm.current_inning, gm.is_top_inning = 9, False
    gm.player_score, gm.opponent_score = (4, 3) if player_up else (3, 4)
    gm._current_half_runs = 1
    assert gm.check_walkoff() is (player_up is home)
    if gm.is_walkoff:
        assert gm.get_winner() == ("Player" if home else "Opponent")
        assert (gm.player_inning_scores if home
                else gm.opponent_inning_scores) == [1]
        assert not gm.check_walkoff(), "once"


def test_the_opponent_s_winning_run_ends_the_half_where_it_scores(monkeypatch):
    gm = _manager(False)
    gm.current_inning, gm.is_top_inning = 9, False
    gm.player_score = gm.opponent_score = 2
    gm.player_inning_scores = [2] + [0] * 8
    gm.opponent_inning_scores = [2] + [0] * 7
    gm.event_log.append(GameEvent(9, True, "Player", "sale", "STRIKEOUT",
                                  opponent_batting=False))
    monkeypatch.setattr(gm, "_get_adjusted_probabilities",
                        lambda **k: {"HOME RUN": 1.0})
    game = _Game(gm, monkeypatch)
    game.screen.enter()
    assert game.screen.phase == "FINAL" and game.saved == ["Opponent"]
    assert (gm.player_score, gm.opponent_score) == (2, 3), "one, not three outs' worth"
    assert gm.opponent_inning_scores[-1] == 1
    assert game.autosaved is None
    assert game.screen._result_text()[1] == "WALKED OFF."


def test_the_visitors_never_get_to_skip_their_half(monkeypatch):
    """Leading into the ninth ends it early only for the team that bats last."""
    gm = _manager(False)
    gm.current_inning, gm.is_top_inning = 9, True
    gm.player_score = 5
    gm.event_log.append(GameEvent(8, False, "x", "y", "FLYOUT",
                                  opponent_batting=True))
    game = _Game(gm, monkeypatch)
    game.screen.enter()
    assert game.screen.phase == "SHOW_SCORE" and not gm.game_over


# ---- The first screen of a road game ---------------------------------------

def test_a_road_game_opens_on_the_player_s_half_and_resumes_there(monkeypatch):
    gm = _manager(False, ballpark="oracle")
    game = _Game(gm, monkeypatch)
    game.screen.enter()
    assert game.screen.phase == game.autosaved == "LEADOFF"
    assert not gm.event_log
    assert [b.label for b in game.screen.buttons()][0].startswith("STEP IN")

    record = json.loads(json.dumps(gameday_sessions.build_record(gm, "LEADOFF")))
    again = GameDayManager.from_dict(record["state"])
    assert not again.player_is_home and not again.opponent_batting
    resumed = _Game(again, monkeypatch)
    resumed._resuming_gameday_phase = record["phase"]
    resumed.screen.enter()
    assert resumed.screen.phase == "LEADOFF"

    resumed.screen._start_player_batting()
    assert resumed.halves == [(1, True)]
    assert resumed.screen.phase == "SHOW_SCORE"
    assert resumed.screen.buttons()[0].label.startswith("NEXT HALF")
    resumed.screen._handle_next_inning()
    assert resumed.screen.phase == "SIMULATING"
    assert len(again.opponent_inning_scores) == 1 and again.current_inning == 2


def test_a_home_game_still_opens_on_the_opponent_s_half(monkeypatch):
    game = _Game(_manager(True), monkeypatch)
    game.screen.enter()
    assert game.screen.phase == "SIMULATING"
    game.screen._start_player_batting()
    assert game.halves == [(1, False)]
    assert game.screen.buttons()[0].label.startswith("NEXT INNING")


@BOTH
def test_a_half_the_opponent_has_played_is_not_played_again(home, monkeypatch):
    """The save was from before it, so leaving after a bad one and resuming
    gave the opponent another go."""
    random.seed(5)
    gm = _manager(home)
    game = _Game(gm, monkeypatch)
    game.screen.enter()
    while len(gm.opponent_inning_scores) < 3:
        action = game.screen.buttons()[0].action
        getattr(game.screen, game.screen._BUTTON_ACTIONS[action])()
    assert game.screen.phase == game.autosaved == "SIMULATING"

    again = GameDayManager.from_dict(json.loads(json.dumps(gm.to_dict())))
    resumed = _Game(again, monkeypatch)
    resumed._resuming_gameday_phase = game.autosaved
    resumed.screen.simulation_complete = True       # of the game before
    resumed.screen.enter()
    assert again.opponent_inning_scores == gm.opponent_inning_scores
    assert not resumed.screen.simulation_complete
    resumed.screen._start_player_batting()
    assert len(again.opponent_inning_scores) == 3


# ---- Whose line it goes on -------------------------------------------------

@BOTH
def test_the_linescore_puts_the_visitors_on_top(home, monkeypatch):
    gm = _manager(home)
    if home:
        gm.end_half_inning()
    gm.record_player_at_bat("REACHED ON ERROR")
    gm.record_player_at_bat("SINGLE")
    rows = {}
    monkeypatch.setattr(
        gdt, "_draw_linescore_row",
        lambda screen, fonts, label, runs, r, h, e, x, y, *a, **k:
            rows.update({label: (y, h, e)}))
    state = GameDayTransitionState(SimpleNamespace(gameday_manager=gm))
    state._draw_linescore(pygame.Surface((gdt.SCREEN_W, gdt.SCREEN_H)), 0, 0)
    assert rows["YOU"][1:] == (1, 0) and rows["OPPONENT"][1:] == (0, 1)
    assert (rows["OPPONENT"][0] < rows["YOU"][0]) is home
    assert state._player_batting_stats()["AB"] == 2
    assert state._player_batting_stats()["H"] == 1


@BOTH
def test_the_play_log_credits_the_side_that_batted(home):
    gm = _manager(home)
    for _ in range(2):
        if gm.opponent_batting:
            gm.simulate_opponent_at_bat()
        else:
            gm.record_player_at_bat("HOME RUN", 1)
        gm.current_outs = 0
        gm.end_half_inning()
    panel = PlayByPlayPanel(gdt.load_fonts())
    panel.set_plays([e.to_dict() for e in gm.event_log])
    assert [p["opponent"] for p in panel._plays] == [home, not home]
    assert [p["is_top"] for p in panel._plays] == [True, False]
    assert [p["batter"] == "YOU" for p in panel._plays] == [not home, home]


# ---- Games from before -----------------------------------------------------

def test_a_game_saved_before_road_games_was_at_home():
    gm = _manager(True)
    gm.simulate_opponent_at_bat()
    saved = json.loads(json.dumps(gm.to_dict()))
    del saved["player_is_home"]
    for event in saved["event_log"]:
        del event["opponent_batting"]
    again = GameDayManager.from_dict(saved)
    assert again.player_is_home and again.opponent_batting
    assert again.event_log[0].opponent_batting is True
    assert outcomes.opponent_batted({"is_top": True})
    assert not outcomes.opponent_batted({"is_top": False})
    assert not outcomes.opponent_batted({"is_top": True, "opponent_batting": False})


@pytest.mark.parametrize("extra,expected", [
    ({}, None),
    ({"ballpark": "oracle", "player_is_home": False}, "AWAY, ORACLE PARK"),
    ({"ballpark": "fenway", "player_is_home": True}, "HOME, FENWAY PARK"),
])
def test_a_past_game_says_where_it_was_played(extra, expected, monkeypatch):
    drawn = []
    real = gdt.blit_text
    monkeypatch.setattr(gdt, "blit_text", lambda screen, text, *a, **k: (
        drawn.append(text), real(screen, text, *a, **k))[1])
    state = object.__new__(GameDayHistoryState)
    state.game, state._fonts, state._pbp = SimpleNamespace(), None, None
    state._detail_plays, state._detail_hits = [], (0, 0)
    state._render_detail(pygame.Surface((gdt.SCREEN_W, gdt.SCREEN_H)), {
        "date": "2026-12-23T12:00:00", "result": "WIN", "player_score": 3,
        "opponent_score": 2, "difficulty": "amateur", "opponent_starter": "sale",
        "player_inning_scores": [3], "opponent_inning_scores": [2], **extra})
    line = next(text for text in drawn if "OPPONENT STARTER" in text)
    assert line.endswith(expected or "SALE")
