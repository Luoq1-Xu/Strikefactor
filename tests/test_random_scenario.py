"""Random scenarios: win the game before the third out, and keep the streak.

`Game`'s real methods are bound to a stub, as in test_session_mode.py.
"""

import json
from types import SimpleNamespace

import pygame
import pytest

from strikefactor import paths
from strikefactor.config import ALL_PITCHERS
from strikefactor.data import scenario_record
from strikefactor.gameplay import game_states as gs
from strikefactor.gameplay import random_scenario as rs
from strikefactor.helpers import ScoreKeeper
from strikefactor.main import Game, ScenarioResult


@pytest.fixture(autouse=True)
def record_path(monkeypatch, tmp_path):
    path = tmp_path / paths.SCENARIO_RECORD_FILE
    monkeypatch.setattr(scenario_record, '_path', lambda: str(path))
    return path


def _scenario(runs_needed=2):
    return rs.Scenario('sale', outs=2, runners=(2, 3), runs_needed=runs_needed)


def _game(scenario=None, runs=0, outs=2, pitched=True, difficulty='amateur'):
    keeper = ScoreKeeper()
    keeper.score = runs
    game = SimpleNamespace(
        scenario=scenario, scoreKeeper=keeper, currentouts=outs,
        inning_ended=False, menu_state='Random: Sale', went=[], db_rows=[],
        game_stats=SimpleNamespace(first_pitch_thrown=pitched),
        settings_manager=SimpleNamespace(
            get_difficulty=lambda: SimpleNamespace(value=difficulty)))
    game.state_manager = SimpleNamespace(change_state=game.went.append)
    game._db_end_game_if_open = lambda **row: game.db_rows.append(row)
    for name in ('scenario_won', 'settle_scenario', 'check_inning_end'):
        setattr(game, name, getattr(Game, name).__get__(game))
    return game


# ---- What gets dealt ----------------------------------------------------------

def test_every_situation_can_be_played():
    for outs, runners, runs_needed in rs.SITUATIONS:
        assert 0 <= outs <= 2
        assert set(runners) <= {1, 2, 3} and len(set(runners)) == len(runners)
        # One swing can always win it: nobody is asked for more than a homer.
        assert 1 <= runs_needed <= len(runners) + 1


def test_scenarios_use_the_whole_table_the_whole_roster_and_legal_counts():
    dealt = [rs.random_scenario() for _ in range(3000)]
    assert {(s.outs, s.runners, s.runs_needed) for s in dealt} == set(rs.SITUATIONS)
    assert {s.pitcher for s in dealt} == set(ALL_PITCHERS)
    assert {(s.balls, s.strikes) for s in dealt} == {
        (0, 0), (0, 2), (1, 2), (2, 2), (3, 2)}


# ---- When it ends -------------------------------------------------------------

@pytest.mark.parametrize('runs,outs,ends,won', [
    (1, 2, False, False),       # one short, one out left
    (2, 2, True, True),         # the winning run
    (4, 2, True, True),         # and the rest of a grand slam
    (1, 3, True, False),        # third out
    (2, 3, True, True),         # the run scored on the play that made it
])
def test_the_winning_run_or_the_third_out_ends_it(runs, outs, ends, won):
    game = _game(_scenario(runs_needed=2), runs, outs)
    game.check_inning_end()
    assert game.inning_ended is ends
    assert game.went == (['inning_end'] if ends else [])
    assert game.scenario_won() is won


def test_an_ordinary_inning_does_not_end_on_runs():
    game = _game(None, runs=9)
    game.check_inning_end()
    assert not game.inning_ended


def test_a_run_a_review_takes_back_takes_the_win_back():
    game = _game(_scenario(runs_needed=1))
    before = ScoreKeeper()
    game.scoreKeeper.score = 1
    assert game.scenario_won()
    game.scoreKeeper.restore_from(before)       # Game.restore_for_abs
    assert not game.scenario_won()


# ---- The record ---------------------------------------------------------------

def test_a_streak_grows_with_wins_and_a_loss_ends_it():
    for won in (True, True, False, True):
        record = scenario_record.add('amateur', won)
    assert record == (4, 3, 1, 2)               # played, won, streak, best
    assert scenario_record.get('amateur') == record
    assert scenario_record.get('all_star') == (0, 0, 0, 0)


@pytest.mark.parametrize('contents', [
    '{not json', '[]', '{"version": 1}',
    '{"version": 1, "buckets": {"amateur": {"streak": "lots"}}}',
])
def test_an_unreadable_record_is_kept_rather_than_overwritten(record_path, contents):
    record_path.write_text(contents)
    assert scenario_record.add('amateur', True) == (1, 1, 1, 1)
    kept = [p for p in record_path.parent.iterdir() if '.corrupt-' in p.name]
    assert [p.read_text() for p in kept] == [contents]
    assert json.loads(record_path.read_text())['buckets']['amateur']['won'] == 1


def test_a_scenario_is_settled_once_under_its_difficulty():
    game = _game(_scenario(runs_needed=2), runs=2, difficulty='professional')
    result = game.settle_scenario()
    assert result.won and result.record == (1, 1, 1, 1)
    assert game.db_rows == [{'player_score': 2, 'result': 'WIN'}]
    # Its summary settled it; leaving that summary must not count it again.
    assert game.settle_scenario() is None
    assert scenario_record.get('professional').played == 1


def test_walking_out_after_a_pitch_is_a_loss_and_before_one_is_nothing():
    scenario_record.add('amateur', True)
    assert _game(_scenario(), pitched=False).settle_scenario() is None
    assert scenario_record.get('amateur') == (1, 1, 1, 1)
    assert not _game(_scenario(), pitched=True).settle_scenario().won
    assert scenario_record.get('amateur') == (2, 1, 0, 1)


# ---- What the player sees -----------------------------------------------------

def _texts(monkeypatch):
    shown = []
    real = gs.gdt.blit_text

    def spy(screen, text, *args, **kwargs):
        shown.append(text)
        return real(screen, text, *args, **kwargs)
    monkeypatch.setattr(gs.gdt, 'blit_text', spy)
    return shown


@pytest.mark.parametrize('scenario,ui,shown', [
    (_scenario(runs_needed=2), True, ["BOTTOM 9  ·  NEED 1 TO WIN"]),
    (_scenario(runs_needed=2), False, []),      # H hides it with the HUD
    (None, True, []),
])
def test_the_goal_counts_down_as_runs_score(monkeypatch, scenario, ui, shown):
    texts = _texts(monkeypatch)
    game = _game(scenario, runs=1)
    game.key_binding_manager = SimpleNamespace(is_ui_visible=lambda: ui)
    gs.GameplayState(game)._draw_scenario_goal(pygame.Surface((1280, 720)))
    assert texts == shown


@pytest.mark.parametrize('key,went', [
    (pygame.K_RETURN, ['next']), (pygame.K_ESCAPE, ['menu'])])
def test_the_summary_goes_straight_to_the_next_scenario(key, went):
    calls = []
    game = SimpleNamespace(enter_random_scenario=lambda: calls.append('next'),
                           return_to_mode_select=lambda: calls.append('menu'))
    state = gs.SummaryState(game)
    state.scenario = ScenarioResult(_scenario(), True, scenario_record.Record(1, 1, 1, 1))
    state.handle_event(pygame.event.Event(pygame.KEYDOWN, key=key))
    assert calls == went


def test_a_scenario_win_is_celebrated_once_and_not_typed_over_by_a_walk(monkeypatch):
    now = [1000]
    monkeypatch.setattr(pygame.time, 'get_ticks', lambda: now[0])
    banners = []
    game = _game(_scenario(runs_needed=1), runs=1)
    game.gameday_manager = None
    game.screen = pygame.Surface((1280, 720))
    game.banner = SimpleNamespace(
        _pending_banner={'text': "WALK"}, hide_banner=lambda: None,
        show_banner=lambda text, **kw: banners.append(text))
    state = gs.InningEndState(game)
    state.enter()
    assert state.buttons() == []                # CONTINUE waits for the banner
    now[0] += state._CELEBRATION_END
    state.update(0.016)
    assert banners == ["WALK-OFF WIN!"]
    assert game.banner._pending_banner is None
    assert state.buttons()

    state.exit()
    state.enter()                               # back from the T view
    assert state.buttons()
