"""The STATS screen's numbers, and the screen that shows them.

Built on a real pitch database (`PitchDB`, so the schema is the game's own)
holding a handful of hand-written pitches, so every number below can be
worked out by hand.
"""

import itertools
import math
from types import SimpleNamespace

import numpy as np
import pygame
import pytest

from strikefactor.data import arcade_stats as stats
from strikefactor.data.pitch_database import PitchDB
from strikefactor.gameplay.stats_state import YOU, StatsState
from strikefactor.ui import stats_charts as charts

SALE = next(tab for tab in stats.PITCHER_TABS if tab.key == 'sale')
YAMAMOTO = next(tab for tab in stats.PITCHER_TABS if tab.key == 'yamamoto')

_ids = itertools.count()


def _add(db, *, outcome, swing=1, pitcher='chrissale', pitch_type='FF',
         mode='arcade', difficulty='amateur', x=0.0, z=2.5, balls=0, strikes=0,
         speed=95.0, game_id='g1', runs=0):
    n = next(_ids)
    db.conn.execute(
        "INSERT INTO pitches (pitch_id, session_id, game_id, game_mode, "
        "difficulty, created_at, pitcher_name, pitch_type, speed_mph, "
        "plate_x_ft, plate_z_ft, balls_before, strikes_before, batter_hand, "
        "swing_type, outcome, runs_scored_on_pitch) "
        "VALUES (?, 's1', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'R', ?, ?, ?)",
        (f"p{n}", game_id, mode, difficulty, f"2026-12-01T10:{n // 60:02d}:{n % 60:02d}",
         pitcher, pitch_type, speed, x, z, balls, strikes, swing, outcome, runs))
    db.conn.commit()


def _open(tmp_path):
    return PitchDB(str(tmp_path / "strikefactor.db"))


@pytest.fixture
def db_path(tmp_path):
    """Five Arcade plate appearances against Sale at amateur, one against
    Yamamoto at professional, and rows from other modes that must not count.

    Against Sale: SINGLE, K (whiff then K), BB (ball then walk), GROUNDOUT,
    HOME RUN. So PA 5, AB 4, H 2, TB 5: .500 / .600 / 1.250, K% 20%.
    """
    db = _open(tmp_path)
    _add(db, outcome='SINGLE', pitch_type='SL', speed=80.0)
    _add(db, outcome='strike', pitch_type='SL', speed=82.0)
    _add(db, outcome='strikeout', strikes=1)
    _add(db, outcome='ball', swing=0, x=1.6)
    _add(db, outcome='walk', swing=0, x=1.6, balls=1)
    _add(db, outcome='GROUNDOUT', game_id='g2')
    _add(db, outcome='HOME RUN', game_id='g2', runs=1, speed=97.0)
    _add(db, outcome='strikeout', pitcher='Yamamoto', difficulty='professional',
         game_id='g3')
    # Other modes: not Arcade, so never on the screen.
    _add(db, outcome='HOME RUN', mode='gameday', game_id='g4')
    _add(db, outcome='SINGLE', mode='sandbox', game_id='g5')
    db.close()
    return str(tmp_path / "strikefactor.db")


# ── The numbers ──────────────────────────────────────────────────────────

def test_a_known_sequence_gives_the_exact_line(db_path):
    line = stats.batting_line(
        stats.ArcadeStats(stats.load(db_path), 'amateur').pitches)
    assert (line['pa'], line['ab'], line['h'], line['bb'], line['k'],
            line['hr']) == (5, 4, 2, 1, 1, 1)
    assert line['avg'] == pytest.approx(0.500)
    assert line['obp'] == pytest.approx(0.600)
    assert line['slg'] == pytest.approx(1.250)
    assert line['k_pct'] == pytest.approx(0.2)
    assert (line['innings'], line['runs']) == (2, 1)
    assert line['runs_per_inning'] == pytest.approx(0.5)


def test_only_arcade_counts_and_the_chips_slice_by_difficulty(db_path):
    frame = stats.load(db_path)
    everything = stats.ArcadeStats(frame)
    assert set(everything.pitches['game_mode']) == {'arcade'}
    assert stats.batting_line(everything.pitches)['pa'] == 6
    assert stats.batting_line(
        stats.ArcadeStats(frame, 'professional').pitches)['pa'] == 1
    assert stats.ArcadeStats(frame, 'rookie').empty
    assert stats.batting_line(stats.ArcadeStats(frame, 'rookie').pitches) is None


def test_each_tab_reads_the_name_its_pitcher_is_stored_under(db_path):
    """The database stores 'Yamamoto' but 'chrissale': each tab has to know."""
    arcade = stats.ArcadeStats(stats.load(db_path))
    assert len(arcade.for_pitcher(SALE)) == 7
    assert len(arcade.for_pitcher(YAMAMOTO)) == 1

    splits = stats.vs_pitchers(arcade)
    assert [tab.key for tab, _ in splits] == [t.key for t in stats.PITCHER_TABS]
    faced = {tab.key: line for tab, line in splits}
    assert faced['sale']['pa'] == 5
    assert faced['yamamoto']['k'] == 1
    assert faced['sasaki'] is None


def test_the_arsenal_is_most_thrown_first_with_its_own_average(db_path):
    df = stats.ArcadeStats(stats.load(db_path)).for_pitcher(SALE)
    rows = stats.arsenal(df)
    assert [row.code for row in rows] == ['FF', 'SL']
    ff, sl = rows
    assert (ff.n, sl.n) == (5, 2)
    assert ff.usage + sl.usage == pytest.approx(1.0)
    assert sl.velo == pytest.approx(81.0)
    assert sl.velo_max == pytest.approx(82.0)
    # Off the slider: a single in one at-bat. Off the fastball: K, BB,
    # groundout, homer, so 1 for 3.
    assert (sl.ab, sl.avg) == (1, pytest.approx(1.0))
    assert (ff.ab, ff.avg) == (3, pytest.approx(1 / 3))

    total = stats.arsenal_total(df)
    assert total.code is None and total.n == 7 and total.usage == 1.0
    assert total.avg == pytest.approx(0.5)
    assert math.isnan(total.velo)


def test_locations_are_mirrored_into_the_screen_view_oldest_first(db_path):
    points = stats.locations(
        stats.ArcadeStats(stats.load(db_path)).for_pitcher(SALE))
    assert len(points) == 7
    # The take was at plate_x +1.6, which the camera draws on the left.
    assert points[3] == (pytest.approx(-1.6), pytest.approx(2.5), 'FF')
    assert points[-1][2] == 'FF'                        # the homer, last
    assert len(stats.locations(
        stats.ArcadeStats(stats.load(db_path)).for_pitcher(SALE), limit=2)) == 2


def test_zone_columns_follow_the_screen_and_need_enough_swings(tmp_path):
    db = _open(tmp_path)
    # Five whiffs at plate_x +0.5, z 2.5: zone_grid's column 3, row 2 —
    # drawn left of centre, so the screen's column 1.
    for _ in range(5):
        _add(db, outcome='strike', x=0.5)
    # Seven pitches at plate_x -0.5, only one swung at: enough pitches for a
    # cell, too few swings for a whiff rate.
    for _ in range(6):
        _add(db, outcome='ball', swing=0, x=-0.5)
    _add(db, outcome='strike', x=-0.5)
    db.close()

    z = stats.zone(stats.ArcadeStats(stats.load(str(tmp_path / "strikefactor.db"))).pitches,
                   'whiff')
    assert z.values[2, 1] == pytest.approx(100.0)
    assert z.counts[2, 1] == 5
    assert z.counts[2, 3] == 1                          # swings, not pitches
    assert np.isnan(z.values[2, 3])
    assert z.overall == pytest.approx(100.0)
    assert z.n == 12


def test_a_missing_database_is_an_empty_history(tmp_path):
    frame = stats.load(str(tmp_path / "never-created.db"))
    arcade = stats.ArcadeStats(frame)
    assert arcade.empty and arcade.since() is None
    assert stats.batting_line(arcade.pitches) is None
    assert all(line is None for _, line in stats.vs_pitchers(arcade))
    assert stats.arsenal(arcade.for_pitcher(SALE)) == []
    assert stats.locations(arcade.pitches) == []
    assert stats.zone(arcade.pitches, 'damage').n == 0


def test_every_load_reads_the_database_again(tmp_path):
    """The analysis loader caches per process; the screen must not show an
    inning played since it last opened as missing."""
    db = _open(tmp_path)
    _add(db, outcome='SINGLE')
    path = str(tmp_path / "strikefactor.db")
    assert stats.batting_line(stats.ArcadeStats(stats.load(path)).pitches)['pa'] == 1
    _add(db, outcome='GROUNDOUT')
    db.close()
    assert stats.batting_line(stats.ArcadeStats(stats.load(path)).pitches)['pa'] == 2


# ── The screen ───────────────────────────────────────────────────────────

def _state(frame=None):
    game = SimpleNamespace(banner=SimpleNamespace(hide_banner=lambda: None),
                           exits=0)

    def exit_stats():
        game.exits += 1

    game.exit_stats = exit_stats
    state = StatsState(game)
    if frame is not None:
        state.show_frame(frame)
    return state


def _key(code):
    return pygame.event.Event(pygame.KEYDOWN, key=code, mod=0)


def _click(state, pos):
    state.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                          pos=pos))


def _lit(screen):
    return int(pygame.surfarray.array3d(screen).sum())


def test_entering_loads_on_a_worker_and_shows_the_result(db_path, monkeypatch):
    real_load = stats.load
    monkeypatch.setattr(stats, 'load', lambda: real_load(db_path))
    state = _state()
    state.enter()
    state.wait_until_loaded()
    assert state.loaded and state._error is None
    assert state._you()['line']['pa'] == 6


def test_a_database_that_cannot_be_read_is_a_message_not_a_crash(monkeypatch):
    def broken():
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(stats, 'load', broken)
    state = _state()
    state.enter()
    state.wait_until_loaded()
    assert state.loaded and "disk on fire" in state._error
    screen = pygame.Surface((1280, 720))
    state.render(screen)


@pytest.mark.parametrize('tab', range(len(StatsState.TAB_LABELS)))
def test_every_tab_renders_with_data(db_path, tab):
    state = _state(stats.load(db_path))
    state.tab = tab
    screen = pygame.Surface((1280, 720))
    state.render(screen)
    assert _lit(screen)


@pytest.mark.parametrize('frame_kind', ['loading', 'empty'])
def test_the_screen_renders_before_and_without_data(tmp_path, frame_kind):
    state = _state()
    if frame_kind == 'empty':
        state.show_frame(stats.load(str(tmp_path / "none.db")))
    for tab in (YOU, 1):
        state.tab = tab
        state.render(pygame.Surface((1280, 720)))
    assert state._subtitle() == "ARCADE"


def test_up_and_down_pick_the_pitch_and_the_zone_stat(db_path):
    state = _state(stats.load(db_path))
    state.handle_event(_key(pygame.K_DOWN))
    assert state.zone_metric == stats.ZONE_METRICS[1].key
    state.handle_event(_key(pygame.K_UP))
    state.handle_event(_key(pygame.K_UP))
    assert state.zone_metric == stats.ZONE_METRICS[-1].key

    state.select_tab(1)                                 # Sale: ALL, FF, SL
    state.handle_event(_key(pygame.K_DOWN))
    assert state.pitch_row == 1
    assert state._selected_code(state._pitcher()) == 'FF'
    state.handle_event(_key(pygame.K_UP))
    state.handle_event(_key(pygame.K_UP))
    assert state.pitch_row == 2                         # wrapped to SL
    state.select_tab(2)
    assert state.pitch_row == 0                         # a new tab starts at ALL


def test_clicking_a_row_opens_that_pitcher_or_picks_that_pitch(db_path):
    state = _state(stats.load(db_path))
    yamamoto_row = charts.table_row_rects(StatsState._YOU_SPLITS,
                                          len(stats.PITCHER_TABS))[2]
    _click(state, yamamoto_row.center)
    assert stats.PITCHER_TABS[state.tab - 1].key == 'yamamoto'

    state.select_tab(1)
    sl_row = charts.table_row_rects(StatsState._ARSENAL, 3)[2]
    _click(state, sl_row.center)
    assert state.pitch_row == 2
    assert state.game.exits == 0


def test_a_pitcher_not_faced_at_a_difficulty_says_so(db_path):
    state = _state(stats.load(db_path))
    state.difficulty = 'professional'
    state.select_tab(1)                                 # Sale: amateur only
    assert state._pitcher()['line'] is None
    state.render(pygame.Surface((1280, 720)))
    state.handle_event(_key(pygame.K_DOWN))             # no rows; nothing moves
    assert state.pitch_row == 0
