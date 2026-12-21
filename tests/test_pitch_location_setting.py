"""PITCH LOCATION off: the ball leaves no ring behind once it reaches the plate.

The ring is drawn in two places, so both are pinned: the follow-through
frames right after the pitch arrives (`PitchSimulation`), and every frame
between pitches (`game_states.draw_pitch_location`), which is when the ABS
challenge window is open.
"""

from types import SimpleNamespace

import pygame
import pytest

from strikefactor.gameplay.game_states import draw_pitch_location
from strikefactor.gameplay.pitch_simulation import PitchSimulation
from strikefactor.main import Game
from strikefactor.settings_manager import SettingsManager
from strikefactor.ui.settings_panel import SettingsPanel

BALL = (660, 420)
RADIUS = 11


@pytest.fixture
def settings(tmp_path):
    manager = SettingsManager()
    manager.settings_file = str(tmp_path / "settings.json")
    manager.current_settings = dict(manager.default_settings)
    return manager


def _game(settings, screen):
    game = SimpleNamespace(settings_manager=settings, screen=screen,
                           first_pitch_thrown=True, ball=list(BALL),
                           fourseamballsize=RADIUS)
    game.toggle_pitch_location_setting = (
        Game.toggle_pitch_location_setting.__get__(game))
    return game


def _ring_drawn(surface):
    """Any lit pixel on the ring's right edge."""
    x, y = BALL
    return any(surface.get_at((x + RADIUS + dx, y))[:3] != (0, 0, 0)
               for dx in (-1, 0, 1))


def _follow_through(game):
    """Draw one follow-through frame of a taken pitch, its call already made."""
    game.field_renderer = SimpleNamespace(draw_strikezone=lambda: None,
                                          draw_field=lambda bases: None)
    game.scoreKeeper = SimpleNamespace(get_bases=lambda: [])
    game.flip_display = lambda: None
    sim = object.__new__(PitchSimulation)
    sim.game = game
    sim.contact_time = 0
    sim.soundplayed = 1
    sim.on_time = 0
    sim.made_contact = "no_swing"
    sim.pitch_results_done = True
    sim._draw_batter = lambda now: None
    sim._handle_follow_through_phase(1000)


def test_it_is_on_until_the_player_turns_it_off(settings):
    assert settings.get_setting("show_pitch_location") is True
    game = _game(settings, pygame.Surface((1280, 720)))
    game.toggle_pitch_location_setting()
    assert settings.get_setting("show_pitch_location") is False
    game.toggle_pitch_location_setting()
    assert settings.get_setting("show_pitch_location") is True


def test_the_settings_row_flips_that_setting(settings):
    panel = SettingsPanel()
    assert panel.activate('pitch_location', settings) == (
        'toggle_pitch_location', None)
    assert panel.value_for('pitch_location', settings) == ("ON", False)


@pytest.mark.parametrize("draw", [
    lambda game: draw_pitch_location(game, game.screen),
    _follow_through,
], ids=["between pitches", "as the pitch arrives"])
def test_the_ring_shows_only_while_the_setting_is_on(settings, draw):
    screen = pygame.Surface((1280, 720))
    game = _game(settings, screen)

    draw(game)
    assert _ring_drawn(screen), "the ring is missing with the setting on"

    game.toggle_pitch_location_setting()
    screen.fill((0, 0, 0))
    draw(game)
    assert not _ring_drawn(screen), "the ring still shows with the setting off"
