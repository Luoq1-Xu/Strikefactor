"""The STATS screen's charts and tables, drawn with plain pygame.

Stateless like :mod:`strikefactor.ui.gameday_theme`. Each function draws one
chart into the rect it is given, from the values `strikefactor.data.
arcade_stats` computes, and owns no state. The screen says what is selected
or hovered.

Color is for data only. Frames, text and rules use the theme's black, white
and gray. Pitch types use the analysis report's palette (`analysis.theme`),
so a slider is the same blue in the game and in the PNGs. The heatmap is red
where a cell is better than your average and blue where it is worse, on every
tab.
"""

import math

import pygame

from analysis import theme as analysis_theme
from strikefactor.ui import gameday_theme as gdt

# The pixel font has no en dash, arrows or triangles; a hyphen it has.
MISSING = "-"

# ── Colors ───────────────────────────────────────────────────────────────

_PITCH_RGB = {code: tuple(pygame.Color(hex_color))[:3]
              for code, hex_color in analysis_theme.PITCH_COLORS.items()}
_UNKNOWN_PITCH_RGB = tuple(pygame.Color(analysis_theme.UNKNOWN_COLOR))[:3]

# Diverging ramp: the in-game zone heatmap's hues (`FieldRenderer.
# _get_heatmap_color`), centred on the slice's own average instead of fixed
# batting-average thresholds, so it works for any rate.
_COLD = (52, 104, 214)
_NEUTRAL = (205, 205, 205)
_HOT = (214, 58, 46)
# Sequential ramp, for a rate that is neither good nor bad (swing rate):
# dark violet to warm yellow, like the reports' "magma".
_SEQ_LO = (52, 32, 92)
_SEQ_HI = (246, 200, 86)

_NO_DATA_FILL = (22, 22, 22)
_DOT_DIM = (70, 70, 70)


def pitch_color(code):
    """The RGB a pitch type is drawn in."""
    return _PITCH_RGB.get(code, _UNKNOWN_PITCH_RGB)


def _blend(c1, c2, t):
    t = max(0.0, min(1.0, t))
    return tuple(round(a + (b - a) * t) for a, b in zip(c1, c2))


def heat_color(value, mid, spread, good_high):
    """The fill for a heatmap cell holding ``value`` (percent).

    Both ramps are centred on ``mid`` (your average over the slice) and
    reach their ends ``spread`` points either side of it.

    ``good_high`` True or False: diverging. Red is good for the batter, blue
    bad. ``good_high`` None: sequential, dark violet for less and warm yellow
    for more, for a rate that is neither good nor bad.
    """
    if mid is None or math.isnan(mid):
        return _blend(_SEQ_LO, _SEQ_HI, 0.5) if good_high is None else _NEUTRAL
    d = (value - mid) / spread
    if good_high is None:
        return _blend(_SEQ_LO, _SEQ_HI, 0.5 + d / 2)
    if not good_high:
        d = -d
    if d >= 0:
        return _blend(_NEUTRAL, _HOT, d)
    return _blend(_NEUTRAL, _COLD, -d)


def _text_on(fill):
    """Dark text on a light fill, light text on a dark one."""
    r, g, b = fill
    return gdt.HIGHLIGHT_FG if 0.299 * r + 0.587 * g + 0.114 * b > 140 else gdt.FG


# ── Formatting ───────────────────────────────────────────────────────────

def _missing(value):
    return value is None or (isinstance(value, float) and math.isnan(value))


def fmt_avg(rate):
    """A baseball rate without the leading zero: .268, 1.000."""
    if _missing(rate):
        return MISSING
    text = f"{rate:.3f}"
    return text[1:] if 0 <= rate < 1 else text


def fmt_pct(fraction, digits=1):
    """A 0-1 fraction as a percentage: 27.1%."""
    if _missing(fraction):
        return MISSING
    return f"{100 * fraction:.{digits}f}%"


def fmt_num(value, digits=1):
    if _missing(value):
        return MISSING
    return f"{value:.{digits}f}"


# ── Plate geometry ───────────────────────────────────────────────────────

# The strike zone, in feet (matches gameplay; see `analysis.theme`).
_SZ_X = analysis_theme.SZ_X_HALF
_SZ_LO = analysis_theme.SZ_Z_MIN
_SZ_HI = analysis_theme.SZ_Z_MAX
_PLATE_HALF_FT = 17 / 24        # 17 in wide
# The in-game zone is 130 x 150 px; the heatmap keeps that shape.
_ZONE_ASPECT = 150 / 130


def _draw_plate(screen, cx, top, half_w, depth, color=gdt.DIM):
    """Home plate, point toward the viewer (down), as the camera sees it."""
    shoulder = top + depth * 0.45
    points = [(cx - half_w, top), (cx + half_w, top), (cx + half_w, shoulder),
              (cx, top + depth), (cx - half_w, shoulder)]
    pygame.draw.polygon(screen, color, points, 1)


# ── Zone heatmap ─────────────────────────────────────────────────────────

_CAPTION_H = 20
_PLATE_GAP = 6
_PLATE_DEPTH = 12


def draw_zone_heatmap(screen, rect, fonts, zone, caption=None):
    """A 5x5 grid of a rate around the zone (`arcade_stats.Zone`).

    The inner 3x3 is the strike zone, outlined. A cell with too few pitches
    shows a hyphen on a near-black fill. The caption under the plate defaults
    to what the metric measures and your average over the slice, which is
    the white in the middle of the ramp (`draw_heat_legend`).
    """
    metric = zone.metric
    avail_h = rect.height - _CAPTION_H - _PLATE_GAP - _PLATE_DEPTH - 8
    cell_w = int(min(rect.width / 5, avail_h / 5 / _ZONE_ASPECT))
    cell_h = int(cell_w * _ZONE_ASPECT)
    grid = pygame.Rect(0, rect.top, cell_w * 5, cell_h * 5)
    grid.centerx = rect.centerx

    font = fonts['small']
    for row in range(5):
        for col in range(5):
            cell = pygame.Rect(grid.left + col * cell_w, grid.top + row * cell_h,
                               cell_w, cell_h).inflate(-2, -2)
            value = zone.values[row, col]
            if _missing(float(value)):
                pygame.draw.rect(screen, _NO_DATA_FILL, cell)
                text, color = MISSING, gdt.DIM_SOFT
            else:
                fill = heat_color(float(value), zone.overall, metric.spread,
                                  metric.good_high)
                pygame.draw.rect(screen, fill, cell)
                text, color = f"{value:.0f}", _text_on(fill)
            surf = font.render(text, True, color)
            screen.blit(surf, surf.get_rect(center=cell.center))

    strike_zone = pygame.Rect(grid.left + cell_w, grid.top + cell_h,
                              cell_w * 3, cell_h * 3)
    pygame.draw.rect(screen, gdt.FG, strike_zone, 2)

    plate_top = grid.bottom + _PLATE_GAP
    half = round(strike_zone.width / 2 * _PLATE_HALF_FT / _SZ_X)
    _draw_plate(screen, grid.centerx, plate_top, half, _PLATE_DEPTH)

    if caption is None:
        caption = metric.caption
        if not _missing(zone.overall):
            caption += f" · YOUR AVG {zone.overall:.0f}"
    gdt.blit_text(screen, caption, fonts['micro'],
                  (grid.centerx, plate_top + _PLATE_DEPTH + 8), gdt.DIM,
                  align='center')


_LEGEND_BAR_W = 48
_LEGEND_STEPS = 12


def draw_heat_legend(screen, fonts, metric, right, y):
    """``WORSE [ramp] BETTER`` (or ``LESS .. MORE``), its right edge at ``right``.

    Returns the legend's rect.
    """
    font = fonts['micro']
    low, high = ("LESS", "MORE") if metric.good_high is None else ("WORSE", "BETTER")
    high_rect = gdt.blit_text(screen, high, font, (right, y), gdt.DIM,
                              align='right')
    bar = pygame.Rect(0, 0, _LEGEND_BAR_W, 8)
    bar.midright = (high_rect.left - 6, high_rect.centery)
    step_w = bar.width / _LEGEND_STEPS
    for i in range(_LEGEND_STEPS):
        # -1 at the left end, +1 at the right. A metric where less is better
        # walks its values the other way, so the left end is still "worse".
        offset = 2 * (i + 0.5) / _LEGEND_STEPS - 1
        if metric.good_high is False:
            offset = -offset
        color = heat_color(offset, 0.0, 1.0, metric.good_high)
        cell = pygame.Rect(round(bar.left + i * step_w), bar.top,
                           math.ceil(step_w), bar.height)
        pygame.draw.rect(screen, color, cell)
    low_rect = gdt.blit_text(screen, low, font, (bar.left - 6, y), gdt.DIM,
                             align='right')
    return low_rect.union(high_rect)


# ── Location plot ────────────────────────────────────────────────────────

_PLOT_X = (-2.25, 2.25)     # ft, screen view
_PLOT_Z = (0.0, 4.5)        # ft


def draw_location_plot(screen, rect, fonts, points, selected=None, caption=None):
    """Where pitches crossed the plate: one dot each, in its pitch's color.

    ``points`` is `arcade_stats.locations` output. With ``selected`` (a pitch
    code), the other types fade to gray behind it.
    """
    side = min(rect.width, rect.height - _CAPTION_H - 8)
    plot = pygame.Rect(0, rect.top, side, side)
    plot.centerx = rect.centerx
    span_x = _PLOT_X[1] - _PLOT_X[0]
    span_z = _PLOT_Z[1] - _PLOT_Z[0]

    def to_px(x_ft, z_ft):
        return (plot.left + (x_ft - _PLOT_X[0]) / span_x * plot.width,
                plot.top + (_PLOT_Z[1] - z_ft) / span_z * plot.height)

    pygame.draw.rect(screen, gdt.DIVIDER, plot, 1)

    left, top = to_px(-_SZ_X, _SZ_HI)
    right, bottom = to_px(_SZ_X, _SZ_LO)
    zone_rect = pygame.Rect(round(left), round(top),
                            round(right - left), round(bottom - top))
    for i in (1, 2):
        x = zone_rect.left + zone_rect.width * i // 3
        y = zone_rect.top + zone_rect.height * i // 3
        pygame.draw.line(screen, gdt.DIVIDER, (x, zone_rect.top),
                         (x, zone_rect.bottom - 1))
        pygame.draw.line(screen, gdt.DIVIDER, (zone_rect.left, y),
                         (zone_rect.right - 1, y))

    plate_x, plate_top = to_px(0.0, 0.32)
    _draw_plate(screen, round(plate_x),
                round(plate_top), round(_PLATE_HALF_FT / span_x * plot.width),
                round(0.28 / span_z * plot.height))

    previous_clip = screen.get_clip()
    screen.set_clip(plot.inflate(-2, -2))
    if selected is None:
        for x_ft, z_ft, code in points:
            pygame.draw.circle(screen, pitch_color(code), to_px(x_ft, z_ft), 3)
    else:
        for x_ft, z_ft, code in points:
            if code != selected:
                pygame.draw.circle(screen, _DOT_DIM, to_px(x_ft, z_ft), 2)
        for x_ft, z_ft, code in points:
            if code == selected:
                pygame.draw.circle(screen, pitch_color(code), to_px(x_ft, z_ft), 3)
    screen.set_clip(previous_clip)

    # The zone on top of the dots, so it stays readable in a dense cloud.
    pygame.draw.rect(screen, gdt.FG, zone_rect, 2)

    if caption is None:
        caption = f"SCREEN VIEW · LAST {len(points):,} PITCHES"
    gdt.blit_text(screen, caption, fonts['micro'],
                  (plot.centerx, plot.bottom + 8), gdt.DIM, align='center')


# ── Tables ───────────────────────────────────────────────────────────────

TABLE_HEADER_H = 24
TABLE_ROW_H = 38


def table_row_rects(rect, n_rows):
    """The rects of a table's body rows, for drawing and hit-testing alike."""
    return [pygame.Rect(rect.left, rect.top + TABLE_HEADER_H + i * TABLE_ROW_H,
                        rect.width, TABLE_ROW_H - 4)
            for i in range(n_rows)]


def _row_colors(selected, hovered):
    """(fill or None, text, dim text, bar track, bar fill) for one row."""
    if selected:
        return (gdt.HIGHLIGHT_BG, gdt.HIGHLIGHT_FG, gdt.HIGHLIGHT_FG,
                (170, 170, 170), gdt.HIGHLIGHT_FG)
    fill = gdt.HOVER_BG if hovered else None
    return fill, gdt.FG, gdt.DIM, gdt.DIVIDER, gdt.FG


def _draw_header(screen, fonts, rect, columns):
    """``columns``: [(label, x, align)] with x relative to the rect."""
    font = fonts['micro']
    for label, x, align in columns:
        gdt.blit_text(screen, label, font, (rect.left + x, rect.top), gdt.DIM,
                      align=align)
    line_y = rect.top + TABLE_HEADER_H - 6
    pygame.draw.line(screen, gdt.DIVIDER, (rect.left, line_y),
                     (rect.right - 1, line_y))


def _bar(screen, track_rect, share, track_color, fill_color):
    pygame.draw.rect(screen, track_color, track_rect)
    fill = track_rect.copy()
    fill.width = round(track_rect.width * max(0.0, min(1.0, share)))
    if fill.width:
        pygame.draw.rect(screen, fill_color, fill)


# Arsenal columns, as x offsets from the table's left edge. The numeric
# columns are right-aligned on their x.
_ARS_SWATCH = 12
_ARS_NAME_X = 22
_ARS_BAR = (142, 214)
_ARS_USAGE_R = 268
_ARS_VELO_R = 332
_ARS_MAX_R = 392
_ARS_WHIFF_R = 456
_ARS_CSW_R = 512
_ARS_AVG_R = 560

ARSENAL_MIN_W = _ARS_AVG_R


def draw_arsenal_table(screen, rect, fonts, rows, selected=0, hovered=None):
    """One row per pitch type, the first one being the pitcher's total.

    ``rows`` are `arcade_stats.ArsenalRow`, the total first with ``code``
    None. ``selected`` is the inverted row; ``hovered`` the row under the
    pointer.
    """
    _draw_header(screen, fonts, rect, [
        ("PITCH", _ARS_NAME_X, 'left'), ("USAGE", _ARS_BAR[0], 'left'),
        ("VELO", _ARS_VELO_R, 'right'), ("MAX", _ARS_MAX_R, 'right'),
        ("WHIFF", _ARS_WHIFF_R, 'right'), ("CSW", _ARS_CSW_R, 'right'),
        ("AVG", _ARS_AVG_R, 'right'),
    ])
    font = fonts['small']
    for index, (row, box) in enumerate(zip(rows, table_row_rects(rect, len(rows)))):
        fill, text, dim, track, bar_fill = _row_colors(index == selected,
                                                        index == hovered)
        if fill is not None:
            pygame.draw.rect(screen, fill, box)
        ty = box.centery - font.get_height() // 2 + 1
        if row.code is not None:
            swatch = pygame.Rect(0, 0, _ARS_SWATCH, _ARS_SWATCH)
            swatch.midleft = (box.left + 4, box.centery)
            pygame.draw.rect(screen, pitch_color(row.code), swatch)
        gdt.blit_text(screen, row.name.upper(), font,
                      (box.left + _ARS_NAME_X, ty), text)

        track_rect = pygame.Rect(box.left + _ARS_BAR[0], 0,
                                 _ARS_BAR[1] - _ARS_BAR[0], 6)
        track_rect.centery = box.centery
        _bar(screen, track_rect, row.usage, track, bar_fill)
        cells = [
            (f"{100 * row.usage:.0f}%", _ARS_USAGE_R, text),
            (fmt_num(row.velo), _ARS_VELO_R, text),
            (fmt_num(row.velo_max), _ARS_MAX_R, dim),
            (fmt_pct(row.whiff_pct, 0), _ARS_WHIFF_R, text),
            (fmt_pct(row.csw_pct, 0), _ARS_CSW_R, text),
            (fmt_avg(row.avg) if row.ab else MISSING, _ARS_AVG_R, text),
        ]
        for value, x, color in cells:
            gdt.blit_text(screen, value, font, (box.left + x, ty), color,
                          align='right')


# Splits columns, the same way.
_SPL_HAND_X = 214
_SPL_INN_R = 314
_SPL_PA_R = 374
_SPL_AVG_R = 444
_SPL_OBP_R = 514
_SPL_SLG_R = 584
_SPL_K_R = 654
_SPL_OPS_BAR = (676, 726)
_OPS_BAR_MAX = 1.5

SPLITS_MIN_W = 780


def draw_splits_table(screen, rect, fonts, rows, hovered=None):
    """Your line against each pitcher: ``[(PitcherTab, line or None)]``.

    OPS sits on the table's right edge, after a bar that compares it.
    """
    ops_r = rect.width
    _draw_header(screen, fonts, rect, [
        ("PITCHER", 0, 'left'), ("INN", _SPL_INN_R, 'right'),
        ("PA", _SPL_PA_R, 'right'), ("AVG", _SPL_AVG_R, 'right'),
        ("OBP", _SPL_OBP_R, 'right'), ("SLG", _SPL_SLG_R, 'right'),
        ("K%", _SPL_K_R, 'right'), ("OPS", ops_r, 'right'),
    ])
    font = fonts['small']
    for index, ((tab, line), box) in enumerate(
            zip(rows, table_row_rects(rect, len(rows)))):
        fill, text, dim, track, bar_fill = _row_colors(False, index == hovered)
        if fill is not None:
            pygame.draw.rect(screen, fill, box)
        ty = box.centery - font.get_height() // 2 + 1
        gdt.blit_text(screen, tab.name.upper(), font, (box.left, ty),
                      text if line else dim)
        gdt.blit_text(screen, tab.hand, fonts['micro'],
                      (box.left + _SPL_HAND_X, ty + 2), gdt.DIM)
        if line is None:
            gdt.blit_text(screen, "NOT FACED", font, (box.left + ops_r, ty),
                          gdt.DIM_SOFT, align='right')
            continue
        cells = [
            (str(line['innings']), _SPL_INN_R),
            (str(line['pa']), _SPL_PA_R),
            (fmt_avg(line['avg']), _SPL_AVG_R),
            (fmt_avg(line['obp']), _SPL_OBP_R),
            (fmt_avg(line['slg']), _SPL_SLG_R),
            (fmt_pct(line['k_pct'], 0), _SPL_K_R),
            (fmt_avg(line['ops']), ops_r),
        ]
        for value, x in cells:
            gdt.blit_text(screen, value, font, (box.left + x, ty), text,
                          align='right')
        track_rect = pygame.Rect(box.left + _SPL_OPS_BAR[0], 0,
                                 _SPL_OPS_BAR[1] - _SPL_OPS_BAR[0], 6)
        track_rect.centery = box.centery
        _bar(screen, track_rect, line['ops'] / _OPS_BAR_MAX, track, bar_fill)
