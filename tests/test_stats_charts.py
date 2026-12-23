"""The STATS charts: each draws inside the rect it is given, and its colors
mean the same thing on every tab."""

import numpy as np
import pygame
import pytest

from strikefactor.data import arcade_stats as stats
from strikefactor.gameplay.stats_state import StatsState
from strikefactor.ui import gameday_theme as gdt
from strikefactor.ui import stats_charts as charts

SALE = stats.PITCHER_TABS[0]


@pytest.fixture(scope="module")
def fonts():
    return gdt.load_fonts()


def _drawn_bounds(screen):
    """Bounding rect of every non-black pixel."""
    lit = pygame.surfarray.array3d(screen).sum(axis=2)
    xs, ys = np.nonzero(lit)
    assert xs.size, "the chart drew nothing at all"
    return pygame.Rect(xs.min(), ys.min(),
                       xs.max() - xs.min() + 1, ys.max() - ys.min() + 1)


def _draws_inside(draw, rect):
    screen = pygame.Surface((1280, 720))
    draw(screen)
    bounds = _drawn_bounds(screen)
    assert rect.contains(bounds), (bounds, rect)


def _zone(metric='damage', fill=37.0):
    values = np.full((5, 5), fill)
    values[0, 0] = np.nan                       # a cell with too few pitches
    values[4, 4] = 100.0
    return stats.Zone(stats.ZONE_METRIC[metric], values,
                      np.full((5, 5), 20), overall=40.0, n=500)


@pytest.mark.parametrize('metric', [m.key for m in stats.ZONE_METRICS])
@pytest.mark.parametrize('rect', [pygame.Rect(40, 350, 380, 282),
                                  pygame.Rect(950, 344, 290, 288)])
def test_the_heatmap_stays_inside_its_rect(fonts, metric, rect):
    _draws_inside(lambda s: charts.draw_zone_heatmap(s, rect, fonts, _zone(metric)),
                  rect)


def test_an_empty_heatmap_still_draws_its_frame(fonts):
    rect = pygame.Rect(40, 350, 380, 282)
    empty = stats.zone(stats.ArcadeStats(stats.load("/nonexistent/x.db")).pitches,
                       'whiff')
    _draws_inside(lambda s: charts.draw_zone_heatmap(s, rect, fonts, empty), rect)


def test_the_location_plot_clips_pitches_far_off_the_plate(fonts):
    rect = pygame.Rect(640, 344, 260, 288)
    points = [(0.0, 2.5, 'FF'), (-9.0, 2.5, 'SL'), (9.0, -3.0, 'CH'),
              (1.0, 12.0, 'XX')]
    for selected in (None, 'SL'):
        _draws_inside(lambda s: charts.draw_location_plot(
            s, rect, fonts, points, selected=selected), rect)


def _row(code, name, n, usage):
    return stats.ArsenalRow(code=code, name=name, n=n, usage=usage, velo=95.5,
                            velo_max=99.1, whiff_pct=0.35, csw_pct=0.31,
                            ab=40, avg=0.251)


def test_the_arsenal_table_stays_inside_its_rect(fonts):
    rect = pygame.Rect(40, 344, charts.ARSENAL_MIN_W, 288)
    rows = [_row(None, "All pitches", 100, 1.0)] + [
        _row(code, name, 20, 0.2)
        for code, name in [('FF', 'Four-Seam'), ('SI', 'Sinker'), ('FC', 'Cutter'),
                           ('SL', 'Slider'), ('CB', 'Curveball')]]
    assert len(charts.table_row_rects(rect, len(rows))) == 6
    assert charts.table_row_rects(rect, len(rows))[-1].bottom <= rect.bottom
    _draws_inside(lambda s: charts.draw_arsenal_table(
        s, rect, fonts, rows, selected=2, hovered=4), rect)


def test_the_splits_table_stays_inside_its_rect(fonts):
    rect = StatsState._YOU_SPLITS       # one row per pitcher on the roster
    line = {'innings': 161, 'pa': 1480, 'avg': 0.240, 'obp': 0.252,
            'slg': 1.392, 'k_pct': 0.3, 'ops': 1.644}
    rows = [(tab, line if i % 2 else None)
            for i, tab in enumerate(stats.PITCHER_TABS)]
    _draws_inside(lambda s: charts.draw_splits_table(s, rect, fonts, rows,
                                                     hovered=1), rect)


@pytest.mark.parametrize('metric', stats.ZONE_METRICS)
def test_the_legend_ends_where_it_is_told(fonts, metric):
    screen = pygame.Surface((1280, 720))
    legend = charts.draw_heat_legend(screen, fonts, metric, 420, 316)
    assert legend.right == 420
    assert _drawn_bounds(screen).right <= 420


# ── Colors ───────────────────────────────────────────────────────────────

def test_red_is_better_for_the_batter_whichever_way_the_rate_points():
    hits_up = charts.heat_color(60, 40, 20, good_high=True)
    whiffs_up = charts.heat_color(60, 40, 20, good_high=False)
    assert hits_up == charts._HOT
    assert whiffs_up == charts._COLD
    assert charts.heat_color(40, 40, 20, good_high=True) == charts._NEUTRAL
    assert charts.heat_color(40, float('nan'), 20, good_high=True) == charts._NEUTRAL


def test_a_rate_that_is_neither_good_nor_bad_runs_dark_to_light():
    low = charts.heat_color(40, 70, 30, good_high=None)
    high = charts.heat_color(100, 70, 30, good_high=None)
    assert low == charts._SEQ_LO and high == charts._SEQ_HI


def test_pitch_colors_match_the_analysis_report():
    assert charts.pitch_color('SL') == tuple(pygame.Color("#3498db"))[:3]
    assert charts.pitch_color('??') == charts._UNKNOWN_PITCH_RGB


@pytest.mark.parametrize('value,text', [
    (0.268, ".268"), (1.0, "1.000"), (1.4, "1.400"), (0.0, ".000"),
    (float('nan'), charts.MISSING), (None, charts.MISSING)])
def test_fmt_avg(value, text):
    assert charts.fmt_avg(value) == text


def test_missing_values_use_a_glyph_the_pixel_font_has(fonts):
    """The pixel font has no en dash or arrows: those draw as the font's
    empty box, whose metrics every absent character shares."""
    font = fonts['small']
    box = font.metrics('\u2190')[0]                  # LEFTWARDS ARROW, absent
    assert font.metrics('\u2013')[0] == box          # EN DASH, absent too
    assert all(font.metrics(ch)[0] != box for ch in charts.MISSING)
