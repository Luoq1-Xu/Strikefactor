"""The SERIES screen: which club, who starts, and where each button leads."""

from types import SimpleNamespace

import pygame
import pytest

from strikefactor import paths
from strikefactor.data import gameday_sessions, series_store
from strikefactor.gameplay import clubs
from strikefactor.gameplay.game_states import GameDayTransitionState
from strikefactor.gameplay.gameday_manager import GameDayManager
from strikefactor.gameplay.series_state import RELIEVERS, STARTERS, SeriesState
from strikefactor.main import Game
from strikefactor.settings_manager import SettingsManager
from strikefactor.ui import gameday_theme as gdt


@pytest.fixture(autouse=True)
def data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.ENV_VAR, str(tmp_path))
    monkeypatch.setattr(GameDayManager, "HISTORY_FILE",
                        str(tmp_path / paths.GAMEDAY_HISTORY_FILE))


class _Game:
    """The series half of `Game`, with playing a game left as a note."""

    start_series = Game.start_series

    def __init__(self):
        self.settings_manager = SettingsManager()
        self.settings_manager.settings_file = paths.data_path("settings.json")
        self.calls = []
        self.screen = SeriesState(self)

    def enter_series(self):
        self.screen.enter()

    def play_series_game(self, starter):
        self.calls.append(('play', starter))

    def enter_gameday_mode(self):
        self.calls.append('gameday')

    # ---- What the player does ----

    def press(self, action):
        rect = {b.action: b.rect for b in self.screen.buttons()}[action]
        self.click(rect.center)

    def click(self, pos):
        self.screen.handle_event(
            pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos))

    def key(self, code):
        self.screen.handle_event(pygame.event.Event(pygame.KEYDOWN, key=code, mod=0))

    def drawn(self, monkeypatch):
        """Every line of text on the screen now."""
        texts, real = [], gdt.blit_text
        with monkeypatch.context() as m:
            m.setattr(gdt, "blit_text", lambda s, text, *a, **k: (
                texts.append(text), real(s, text, *a, **k))[1])
            self.screen.render(pygame.Surface((gdt.SCREEN_W, gdt.SCREEN_H)))
        return texts


@pytest.fixture
def game():
    game = _Game()
    game.enter_series()
    return game


def _finish(won, starter="kershaw", pitches=90):
    series = series_store.latest()
    gm = series.new_game(starter)
    gm.player_score, gm.opponent_score = (4, 2) if won else (2, 4)
    gm.opponent_inning_scores = [0] * 9
    gm.record_player_at_bat("HOME RUN", 0)
    gm.record_player_at_bat("STRIKEOUT")
    gm.get_active_player_pitcher_stats().pitch_count = pitches
    gm.save_game_result()
    series.finish_game(gm)
    series_store.save(series)


def test_the_player_s_staff_is_all_there():
    preset = GameDayManager().player_pitcher_preset
    assert sorted(STARTERS) == sorted(preset["starters"])
    assert sorted(RELIEVERS) == sorted(preset["relievers"])


# ---- Picking a club --------------------------------------------------------

def test_with_no_series_it_asks_for_a_club(game, monkeypatch):
    assert game.screen.picking
    game.settings_manager.set_setting("ballpark", "daikin")
    game.press(("club", "headliners"))
    assert not game.screen.picking
    series = series_store.latest()
    assert (series.club_key, series.home_park, series.difficulty) == (
        "headliners", "daikin", "amateur")
    assert "GAME 1." in game.drawn(monkeypatch)


def test_the_keyboard_picks_a_club_and_a_park(game):
    before = game.settings_manager.get_ballpark()
    game.key(pygame.K_RIGHT)
    assert game.settings_manager.get_ballpark() != before
    game.key(pygame.K_LEFT)
    assert game.settings_manager.get_ballpark() == before
    game.key(pygame.K_RETURN)
    assert game.screen.picking, "nothing is chosen until something is lit"
    for _ in range(2):
        game.key(pygame.K_DOWN)
    game.key(pygame.K_RETURN)
    assert series_store.latest().club_key == list(clubs.CLUBS)[1]


def test_replacing_a_series_says_what_it_costs(game, monkeypatch):
    game.start_series("nightcaps")
    game.press("new")
    assert not any("FORFEITS" in t for t in game.drawn(monkeypatch)), "none played"
    game.key(pygame.K_ESCAPE)
    _finish(True)
    game.enter_series()
    game.press("new")
    assert "FORFEITS THE NIGHTCAPS SERIES, 1-0" in game.drawn(monkeypatch)
    game.press("back")
    assert not game.screen.picking and series_store.latest().wins == 1
    game.press("new")
    game.press(("club", "sourdoughs"))
    assert series_store.latest().club_key == "sourdoughs"
    game.press("new")
    assert "0-1" in game.drawn(monkeypatch), "the Nightcaps' row has the loss"


# ---- Between games ---------------------------------------------------------

def test_the_best_rested_starter_is_offered(game):
    game.start_series("nightcaps")
    assert game.screen.starter == "kershaw"
    _finish(True, "kershaw")
    game.enter_series()
    assert game.screen.starter == "scherzer"
    game.press("play")
    assert game.calls == [("play", "scherzer")]


def test_any_starter_can_be_chosen(game):
    game.start_series("nightcaps")
    game.screen.render(pygame.Surface((gdt.SCREEN_W, gdt.SCREEN_H)))
    rects = {name: rect for rect, name in game.screen._row_rects}
    assert list(rects) == STARTERS
    buttons = [b.rect for b in game.screen.buttons()]
    assert not any(r.colliderect(b) for r in rects.values() for b in buttons)
    game.click(rects["yesavage"].center)
    assert game.screen.starter == "yesavage"
    game.key(pygame.K_DOWN)
    assert game.screen.starter == STARTERS[0], "it wraps"
    game.key(pygame.K_UP)
    game.key(pygame.K_RETURN)
    assert game.calls == [("play", "yesavage")]


def test_a_game_in_progress_keeps_its_starter(game, monkeypatch):
    game.start_series("nightcaps")
    series = series_store.latest()
    gm = series.new_game("glasnow")
    gm.current_inning, gm.player_score, gm.opponent_score = 6, 3, 2
    series.current = gameday_sessions.build_record(gm, "SIMULATING")
    series_store.save(series)
    game.enter_series()
    texts = game.drawn(monkeypatch)
    assert "GAME 1 · TOP 6" in texts and "3-2" in texts
    game.key(pygame.K_DOWN)
    assert game.screen._row_rects == [] and game.screen.starter == "glasnow"
    assert game.screen.buttons()[0].label.startswith("RESUME")


def test_everyone_s_tiredness_is_on_the_screen(game, monkeypatch):
    game.start_series("nightcaps")
    _finish(True, "kershaw", pitches=94)
    game.enter_series()
    texts = game.drawn(monkeypatch)
    assert "74%" in texts, "Kershaw: 94 thrown, 20 back, out of 100"
    for name in (*STARTERS, *RELIEVERS, *clubs.NIGHTCAPS.rotation,
                 *clubs.NIGHTCAPS.bullpen):
        assert name.upper() in texts


# ---- After the last one ----------------------------------------------------

@pytest.mark.parametrize("won,headline", [(True, "SERIES WON."), (False, "SERIES LOST.")])
def test_a_finished_series_shows_its_games_and_the_player_s_line(
        game, monkeypatch, won, headline):
    game.start_series("nightcaps")
    for _ in range(3):
        _finish(won)
    game.enter_series()
    texts = game.drawn(monkeypatch)
    assert headline in texts and "GAME 3" in texts and "GAME 4" not in texts
    line = game.screen._line
    assert (line["AB"], line["H"], line["HR"], line["SO"]) == (6, 3, 3, 3)
    assert line["R"] == (12 if won else 6)
    assert [b.action for b in game.screen.buttons()] == ["new", "back"]
    game.key(pygame.K_RETURN)
    assert game.screen.picking and not any(
        "FORFEITS" in t for t in game.drawn(monkeypatch))
    game.press("back")
    game.press("back")
    assert game.calls == ["gameday"]


def test_leaving_a_series_game_comes_back_here():
    seen = []
    game = SimpleNamespace(
        series=object(), _teardown_active_session=lambda: seen.append("teardown"),
        enter_series=lambda: seen.append("series"),
        enter_gameday_mode=lambda: seen.append("setup"))
    Game.leave_gameday_game(game)
    game.series = None
    Game.leave_gameday_game(game)
    assert seen == ["teardown", "series", "teardown", "setup"]


def test_the_final_screen_of_a_series_game_leads_to_the_series():
    gm = GameDayManager(club="nightcaps")
    gm.series_game = {"id": "s", "game": 1}
    state = GameDayTransitionState(SimpleNamespace(gameday_manager=gm))
    state.phase = "FINAL"
    assert state.buttons()[0].label.startswith("SERIES")
    gm.series_game = None
    assert state.buttons()[0].label.startswith("NEXT GAME")
