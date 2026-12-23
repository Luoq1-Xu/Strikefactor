"""Dump one PNG per screen, for looking at the UI without playing to it.

    uv run python -m tools.ui_snapshots OUT_DIR [--only NAME ...]

Builds the real `Game` on SDL's dummy drivers, walks it through every screen
by calling the same methods the buttons and keys call, and saves the frame the
main loop would have drawn (`Game._render_frame`). Two runs into two
directories are a before/after of any UI change.

Player data goes to a scratch directory that is deleted on exit: launching the
game writes settings, sessions and pitch rows, and reaching the GameDay final
and history screens means actually finishing a game.

A scene's function leaves the game *on* the screen to capture. Scenes run in
order and build on each other (the history list needs the game the final
screen saved), so `--only` still runs every scene and only filters what is
written.

The run is seeded, so the simulated opponent half-inning is the same every
time and two runs differ only where the UI does. Saved-at times on the resume
and history screens are the wall clock and will differ by a few pixels.
"""

import argparse
import os
import random
import shutil
import sys
import tempfile
import time

SEED = 20261014


def _settle(game, seconds):
    """Run the update half of the main loop for ``seconds`` of real time.

    Real time rather than a frame count because what animates (a scheduled
    banner, the walk-off celebration) paces itself on `pygame.time.get_ticks`.
    """
    end = time.monotonic() + seconds
    while True:
        game.state_manager.update(1 / 60)
        game.banner.update(1 / 60)
        if time.monotonic() >= end:
            return
        time.sleep(0.002)


def _state(game):
    return game.state_manager.get_current_state()


def _end_half_inning(game):
    game.currentouts = 3
    game.check_inning_end()


# ---- Scenes ----------------------------------------------------------------
# (name, setup, seconds to settle). Order matters; see the module docstring.

def _banner(text, letters):
    def setup(game):
        game.banner.hide_banner()
        game.banner.show_banner(text)
        # One letter per update at most, however long the update: the banner
        # types through a stall rather than jumping to the end of the word.
        for _ in range(min(letters, len(text))):
            game.banner.update(0.11)
    return setup


def _hud(mode):
    def setup(game):
        game.banner.hide_banner()
        while game.settings_manager.get_hud_mode() != mode:
            game.toggle_hud_mode()
    return setup


def _gameday_between_innings(game):
    _state(game)._close_game_log()
    _state(game)._start_player_batting()
    _end_half_inning(game)
    game.continue_to_summary()


def _gameday_resume_list(game):
    game.enter_gameday_resume()


def _gameday_final(game):
    state = _state(game)
    state._on_activate(state.items[0])      # resume the saved game
    game.gameday_manager.game_over = True
    game.state_manager.change_state('gameday_transition')


def _gameday_history_list(game):
    _state(game)._return_to_menu()
    game.enter_gameday_mode()
    game.enter_gameday_history()


def _gameday_history_detail(game):
    state = _state(game)
    state._on_activate(state.items[0])


def _sandbox_fixed_aim(game):
    """FIXED AIM on, the crosshair low and away from a right-handed batter."""
    _hud('legacy')(game)
    state = _state(game)
    state.toggle_aim()
    state.aim_ft = (-0.6, 1.7)


def _sandbox_hidden(game):
    game.toggle_ui_visibility()


def _sandbox_shown_again(game):
    game.toggle_ui_visibility()
    game.return_to_mode_select()
    game.enter_gameday_mode()


# Each pitcher's arsenal as the database stores its name, for the made-up
# Arcade history the STATS scenes draw.
_STATS_ARSENALS = {
    'chrissale': ('FF', 'SL', 'CH', 'SI'),
    'jacobdegrom': ('FF', 'SL', 'CB', 'CH'),
    'Yamamoto': ('FF', 'FS', 'CB', 'FC', 'SI'),
    'rokisasaki': ('FF', 'FS', 'SL'),
    'shanemcclanahan': ('FF', 'CB', 'SL', 'CH'),
}
_SWING_RESULTS = (('strike', 30), ('foul', 25), ('SINGLE', 9), ('DOUBLE', 3),
                  ('HOME RUN', 3), ('GROUNDOUT', 12), ('FLYOUT', 8),
                  ('strikeout', 10))


def _seed_arcade_history(game, per_pitcher=160):
    """Write a seeded, made-up Arcade history into the scratch database.

    No scene throws an Arcade pitch, so without this STATS would only ever
    show its empty state. Misiorowski and Ashby are left out, so their
    tabs show the never-faced message. Its own RNG, so the scenes before it
    are unchanged.
    """
    from strikefactor.data.pitch_database import PitchDatabaseService

    rng = random.Random(SEED)
    db = PitchDatabaseService.get_instance().db
    outcomes, weights = zip(*_SWING_RESULTS)
    rows = []
    for name, arsenal in _STATS_ARSENALS.items():
        for i in range(per_pitcher):
            x, z = rng.gauss(0.0, 0.75), rng.gauss(2.4, 0.75)
            in_zone = abs(x) <= 0.83 and 1.5 <= z <= 3.5
            swing = rng.random() < (0.75 if in_zone else 0.35)
            outcome = (rng.choices(outcomes, weights)[0] if swing
                       else ('strike' if in_zone else 'ball'))
            code = rng.choice(arsenal)
            rows.append((f"snap-{name}-{i}", f"snap-{name}-{i // 12}",
                         ('amateur', 'professional')[i % 5 == 0],
                         f"2026-11-{1 + i // 8:02d}T12:00:{i % 60:02d}",
                         name, code, 96.0 if code in ('FF', 'SI') else 84.0,
                         x, z, int(swing), outcome))
    with db.conn:
        db.conn.executemany(
            "INSERT INTO pitches (pitch_id, session_id, game_id, game_mode, "
            "difficulty, created_at, pitcher_name, pitch_type, speed_mph, "
            "plate_x_ft, plate_z_ft, balls_before, strikes_before, batter_hand, "
            "swing_type, outcome) "
            "VALUES (?, 'snapshots', ?, 'arcade', ?, ?, ?, ?, ?, ?, ?, 0, 0, "
            "'R', ?, ?)", rows)


def _stats_you(game):
    _seed_arcade_history(game)
    game.return_to_mode_select()
    game.enter_stats()
    _state(game).wait_until_loaded()


def _scenario_gameplay(game):
    game.enter_arcade_mode()
    game.enter_random_scenario()


def _scenario_summary(won):
    """Both endings, played to by hand: the winning run in, or the third out."""
    def setup(game):
        if game.scenario is None:
            game.enter_random_scenario()
        game.first_pitch_thrown = True
        if won:
            game.scoreKeeper.score = game.scenario.runs_needed
        else:
            game.currentouts = 3
        game.check_inning_end()
        game.continue_to_summary()
    return setup


def _series_pick(game):
    game.return_to_mode_select()
    game.enter_series()


def _series_win(game, won, starter):
    """Finish the next series game by hand, both starters worked hard."""
    game.play_series_game(starter)
    gm = game.gameday_manager
    gm.player_score, gm.opponent_score = (6, 4) if won else (2, 3)
    gm.player_inning_scores = gm.opponent_inning_scores = [0] * 9
    gm.get_active_pitcher_stats().pitch_count = 88
    for stats, pitches in zip(gm.player_pitcher_stats.values(), (94, 31, 22)):
        stats.pitch_count = pitches
    gm.game_over = True
    game.state_manager.change_state('gameday_transition')


def _series_midway(game):
    for won, starter in ((True, 'kershaw'), (False, 'scherzer')):
        _series_win(game, won, starter)
        game.leave_gameday_game()


def _series_in_progress(game):
    game.play_series_game('glasnow')
    game.leave_gameday_game()


def _series_replace(game):
    game.state_manager.current_state.picking = True


def _series_final(game):
    game.return_to_mode_select()
    game.enter_series()
    _series_win(game, True, 'glasnow')


def _series_over(game):
    game.leave_gameday_game()
    _series_win(game, True, 'kershaw')
    game.leave_gameday_game()


def _stats_pitcher(game):
    state = _state(game)
    state.select_tab(1)
    state.pitch_row = 2


SCENES = [
    ('mode_select', lambda g: None, 0),
    ('settings', lambda g: g.enter_settings_menu(), 0),
    ('key_bindings', lambda g: g.enter_key_bindings_menu(), 0),
    ('arcade_menu',
     lambda g: (g.exit_key_bindings_menu(), g.exit_settings_menu(),
                g.enter_arcade_mode()), 0),
    ('arcade_menu_ballpark',
     lambda g: g.settings_manager.cycle_ballpark(), 0),
    ('arcade_gameplay_legacy',
     lambda g: (g.settings_manager.set_setting('ballpark', 'neutral'),
                g.enter_gamemode('Sale', 'sale'), _hud('legacy')(g)), 0),
    ('banner_partial', _banner("STRIKEOUT", 3), 0),
    ('banner_full', _banner("STRIKEOUT", 99), 0),
    ('banner_long',
     _banner("DOUBLE · TO HOME ON THROW · OUT ADVANCING", 99), 0),
    ('arcade_gameplay_broadcast', _hud('broadcast'), 0),
    ('arcade_gameplay_minimal', _hud('minimal'), 0),
    ('track_view', lambda g: (_hud('legacy')(g), g.toggle_track()), 0),
    ('inning_end', lambda g: (g.toggle_track(), _end_half_inning(g)), 0),
    ('summary', lambda g: g.continue_to_summary(), 0),
    ('sandbox_menu',
     lambda g: (g.set_menu_state(0), g.return_to_mode_select(),
                g.enter_sandbox_mode()), 0),
    ('sandbox_gameplay_legacy', lambda g: g._enter_sandbox_gameplay('sale'), 0),
    ('sandbox_gameplay_broadcast', _hud('broadcast'), 0),
    ('sandbox_gameplay_minimal', _hud('minimal'), 0),
    ('sandbox_fixed_aim', _sandbox_fixed_aim, 0),
    ('sandbox_ui_hidden', lambda g: (_hud('legacy')(g), _sandbox_hidden(g)), 0),
    ('gameday_setup', _sandbox_shown_again, 0),
    ('gameday_opponent_half',
     lambda g: g.start_gameday_with_starter('yamamoto'), 0),
    ('gameday_log_plays', lambda g: _state(g)._show_game_log(), 0),
    ('gameday_log_pitching', lambda g: _state(g)._set_log_tab(1), 0),
    ('gameday_between_innings', _gameday_between_innings, 0),
    ('gameday_setup_with_resume',
     lambda g: (g.set_menu_state(0), g.enter_gameday_mode()), 0),
    ('gameday_resume_list', _gameday_resume_list, 0),
    ('gameday_final', _gameday_final, 0),
    ('gameday_history_list', _gameday_history_list, 0),
    ('gameday_history_detail', _gameday_history_detail, 0),
    ('stats_you', _stats_you, 0),
    ('stats_pitcher', _stats_pitcher, 0),
    ('scenario_gameplay', _scenario_gameplay, 0),
    ('scenario_won', _scenario_summary(True), 0),
    ('scenario_lost', _scenario_summary(False), 0),
    ('series_pick', _series_pick, 0),
    ('series_new', lambda g: g.start_series('nightcaps'), 0),
    ('series_midway', _series_midway, 0),
    ('series_in_progress', _series_in_progress, 0),
    ('series_replace', _series_replace, 0),
    ('series_game_final', _series_final, 0),
    ('series_over', _series_over, 0),
    ('series_record', _series_replace, 0),
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('out_dir')
    parser.add_argument('--only', nargs='*', default=None,
                        help="write only these scenes (all still run)")
    args = parser.parse_args(argv)

    known = [name for name, _setup, _settle_s in SCENES]
    unknown = sorted(set(args.only or []) - set(known))
    if unknown:
        parser.error(f"unknown scene(s) {unknown}; choose from {known}")

    # Before anything imports pygame or the game: the driver choice is cached
    # on first init, and the stores resolve their paths from the data dir.
    os.environ["SDL_VIDEODRIVER"] = "dummy"
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    data_dir = tempfile.mkdtemp(prefix="strikefactor-snapshots-")
    os.environ["STRIKEFACTOR_DATA_DIR"] = data_dir

    import numpy
    import pygame

    from strikefactor.main import Game

    os.makedirs(args.out_dir, exist_ok=True)
    try:
        game = Game()
        random.seed(SEED)
        numpy.random.seed(SEED)
        for name, setup, settle_s in SCENES:
            setup(game)
            _settle(game, settle_s)
            if args.only is None or name in args.only:
                game._render_frame()
                pygame.image.save(game.screen,
                                  os.path.join(args.out_dir, f"{name}.png"))
                print(name)
    finally:
        pygame.quit()
        shutil.rmtree(data_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
