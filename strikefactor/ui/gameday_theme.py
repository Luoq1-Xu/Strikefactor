"""Shared chrome for every menu and results screen — single source of truth.

It began as the GameDay screens' chrome, which is where the name comes from,
and is now the whole game's: a strict black/white/gray retro aesthetic, the
``8bitoperator_jve`` pixel font set, a common top header, drawn buttons and
chips, and an inning-by-inning linescore. Those primitives live here so every
screen renders identically and there's one place to tune them.

All draw helpers are plain functions taking ``screen`` + a ``fonts`` dict from
``load_fonts()`` so they have no dependency on any particular GameState. They
are stateless: what is hovered, focused or selected is the caller's to say
(:mod:`strikefactor.ui.widgets` is the caller that keeps track).
"""

import pygame

from strikefactor.config import get_path

# --- Palette (matches BroadcastHUD) ---
BG = (0, 0, 0)
FG = (240, 240, 240)
DIM = (140, 140, 140)
DIM_SOFT = (90, 90, 90)
DIVIDER = (60, 60, 60)
HIGHLIGHT_BG = (240, 240, 240)
HIGHLIGHT_FG = (10, 10, 10)
HOVER_BG = (20, 20, 20)       # fill under the pointer or the keyboard cursor

# --- Layout ---
SCREEN_W = 1280
SCREEN_H = 720
MARGIN_X = 40

# The nav row along the bottom of a menu screen: BACK on the left margin, the
# screen's actions run in from the right one.
FOOTER_Y = 646
FOOTER_H = 36

# Page header rhythm: a dim subtitle, then the screen's headline.
_SUBTITLE_Y = 64
_HEADLINE_Y = 84

_FONT_PATH = "ui/font/8bitoperator_jve.ttf"
_FONT_SIZES = {
    'micro': 14, 'tiny': 16, 'small': 18, 'med': 22,
    'big': 30, 'title': 48, 'huge': 60, 'mega': 110,
}


_FONT_CACHE: dict = {}


def load_fonts() -> dict:
    """The pixel font set used across GameDay screens.

    Memoised, because every overlay and panel calls this to get the same
    fonts and each call would open the TTF once per size. Sharing is safe
    precisely because nothing in this codebase mutates a font object —
    no `bold`/`italic`/`underline` is ever assigned, so a `Font` here is
    a read-only renderer, unlike the `Sound` objects in `contact_audio`
    whose volume genuinely had to stay per-playback.
    """
    if not _FONT_CACHE:
        base = get_path(_FONT_PATH)
        _FONT_CACHE.update({name: pygame.font.Font(base, size)
                            for name, size in _FONT_SIZES.items()})
    return _FONT_CACHE


def blit_text(screen, text, font, pos, color, align='left'):
    """Render text once and blit it. Returns the blit rect."""
    surf = font.render(text, True, color)
    x, y = pos
    if align == 'right':
        x -= surf.get_width()
    elif align == 'center':
        x -= surf.get_width() // 2
    rect = surf.get_rect(topleft=(x, y))
    screen.blit(surf, rect)
    return rect


def draw_top_chrome(screen, header_text, fonts,
                    screen_w=SCREEN_W, margin_x=MARGIN_X):
    """Shared header: '=== TITLE ===' top-left, brand top-right, thin divider."""
    blit_text(screen, header_text, fonts['micro'], (margin_x, 20), FG)
    blit_text(screen, "StrikeFactor 0.1", fonts['micro'],
              (screen_w - margin_x, 20), DIM, align='right')
    pygame.draw.line(screen, DIVIDER,
                     (margin_x, 44), (screen_w - margin_x, 44), 1)


def draw_page_header(screen, fonts, header, subtitle="", headline=""):
    """The top of a menu screen: chrome, a dim subtitle, the big headline.

    Every screen opens with this block, and each one used to restate it with
    its own y literals. The settings screens keep a tighter variant
    (``settings_panel._RowPanel``) because they have a page of rows to fit.
    """
    draw_top_chrome(screen, header, fonts)
    if subtitle:
        blit_text(screen, subtitle, fonts['micro'],
                  (MARGIN_X, _SUBTITLE_Y), DIM)
    if headline:
        blit_text(screen, headline, fonts['huge'],
                  (MARGIN_X, _HEADLINE_Y), FG)


_ROW_PAD_X = 24


def _draw_row_button(screen, fonts, label, detail, rect, enabled, active):
    """A full-width choice: a title, a line about it, and a ``>`` to follow."""
    lit = active and enabled
    if lit:
        pygame.draw.rect(screen, HOVER_BG, rect)
    pygame.draw.rect(screen, FG if lit else DIVIDER, rect, 1)
    title = fonts['big']
    # Title and detail are centred as one block, so a row without a detail
    # line still sits its title on the middle.
    block_h = title.get_height() + (fonts['small'].get_height() + 4 if detail else 0)
    y = rect.centery - block_h // 2
    blit_text(screen, label, title, (rect.left + _ROW_PAD_X, y),
              FG if enabled else DIM_SOFT)
    if detail:
        blit_text(screen, detail, fonts['small'],
                  (rect.left + _ROW_PAD_X, y + title.get_height() + 4), DIM)
    arrow = fonts['med']
    blit_text(screen, ">", arrow,
              (rect.right - _ROW_PAD_X, rect.centery - arrow.get_height() // 2),
              FG if lit else DIM_SOFT, align='right')


def draw_button(screen, fonts, label, rect, *, style='default', enabled=True,
                selected=False, active=False, detail=""):
    """Draw one button. ``active`` is "under the pointer or the cursor".

    Stateless on purpose, like :func:`draw_chips`: the caller says what is
    hovered, focused or selected, so the same call serves a button a state
    hit-tests itself and one a ``widgets.ButtonGroup`` tracks.

    ``selected`` is the inverted block the chips and the linescore use for
    "this is the current one" (the pitcher on the mound, a pitch that is
    switched on). ``style='primary'`` is the screen's main action: a brighter
    border and the next font size up, never a colour. The palette is
    black, white and gray.

    ``style='row'`` is a different shape for the same thing: a wide choice
    with a ``detail`` line under its label, as on the main menu.
    """
    if style == 'row':
        _draw_row_button(screen, fonts, label, detail, rect, enabled, active)
        return
    font = fonts['small' if style == 'primary' else 'micro']
    if selected:
        pygame.draw.rect(screen, HIGHLIGHT_BG, rect)
        text_color = HIGHLIGHT_FG
    else:
        pygame.draw.rect(screen, HOVER_BG if (active and enabled) else BG, rect)
        if not enabled:
            border, text_color = DIVIDER, DIM_SOFT
        elif active or style == 'primary':
            border, text_color = FG, FG
        else:
            border, text_color = DIM, FG
        pygame.draw.rect(screen, border, rect, 1)
    surf = font.render(label, True, text_color)
    screen.blit(surf, surf.get_rect(center=rect.center))


def footer_row_right(widths, gap=10):
    """Right-align a run of footer buttons; returns rects left-to-right.

    Derived from ``SCREEN_W`` every call, which is why a footer cannot drift:
    the grid these replaced was literal rects whose rows centred on 620, 640,
    740 and 800 against a screen centre of 640.
    """
    total = sum(widths) + gap * (len(widths) - 1)
    x = SCREEN_W - MARGIN_X - total
    rects = []
    for width in widths:
        rects.append(pygame.Rect(x, FOOTER_Y, width, FOOTER_H))
        x += width + gap
    return rects


def footer_back_rect(width=150):
    """The BACK slot: on the left margin, on the footer row."""
    return pygame.Rect(MARGIN_X, FOOTER_Y, width, FOOTER_H)


def draw_chips(screen, font, labels, active_index, x, y,
               gap=8, pad_x=8, pad_y=4, anchor='right'):
    """Draw a row of selectable chips (active one inverted).

    ``x`` is the anchored edge: the row's right edge when ``anchor='right'``
    (laid out right-to-left, so the row keeps that edge however long the
    labels are) and its left edge when ``anchor='left'``. Right-anchoring
    suits chips tucked into a panel's top-right corner; the settings screen
    anchors left because its whole column starts at ``MARGIN_X``.

    Returns ``[(rect, index)]`` for click hit-testing — the caller owns the
    selection, this only draws it.
    """
    hits = []
    cursor = x
    order = (range(len(labels) - 1, -1, -1) if anchor == 'right'
             else range(len(labels)))
    for index in order:
        label = labels[index]
        surf = font.render(label, True, FG)
        width = surf.get_width() + 2 * pad_x
        left = cursor - width if anchor == 'right' else cursor
        chip = pygame.Rect(left, y, width, surf.get_height() + 2 * pad_y)
        if index == active_index:
            pygame.draw.rect(screen, HIGHLIGHT_BG, chip)
            screen.blit(font.render(label, True, HIGHLIGHT_FG),
                        (chip.x + pad_x, chip.y + pad_y))
        else:
            pygame.draw.rect(screen, DIVIDER, chip, 1)
            screen.blit(font.render(label, True, DIM),
                        (chip.x + pad_x, chip.y + pad_y))
        hits.append((chip, index))
        cursor = chip.left - gap if anchor == 'right' else chip.right + gap
    return hits


def draw_stat_grid(screen, fonts, title, cells, x, y, width):
    """A titled row of boxed stats. ``cells`` is ``[(label, value text)]``.

    The GameDay final screen's YOUR LINE and Arcade's inning summary are the
    same object with different columns. Returns the y just below the grid.
    """
    blit_text(screen, title, fonts['micro'], (x, y), DIM)

    cell_h = 60
    cell_y = y + 22
    cell_w = width // len(cells)
    pygame.draw.rect(screen, DIVIDER,
                     pygame.Rect(x, cell_y, cell_w * len(cells), cell_h), 1)

    for i, (label, value) in enumerate(cells):
        cx = x + i * cell_w
        if i > 0:
            pygame.draw.line(screen, DIVIDER,
                             (cx, cell_y), (cx, cell_y + cell_h), 1)
        blit_text(screen, label, fonts['tiny'],
                  (cx + cell_w // 2, cell_y + 6), DIM, align='center')
        blit_text(screen, value, fonts['big'],
                  (cx + cell_w // 2, cell_y + 24), FG, align='center')

    return cell_y + cell_h


# --- Linescore ---

_LINESCORE_TEAM_COL_W = 130
_LINESCORE_INNING_COL_W = 60
_LINESCORE_TOTAL_COL_W = 60
_LINESCORE_MIN_INNING_W = 36
_LINESCORE_MIN_TOTAL_W = 50


def linescore_column_widths(n_innings, screen_w=SCREEN_W, margin_x=MARGIN_X):
    """Return (team_w, inn_w, tot_w) sized to fit ``n_innings`` columns within
    the screen margins; shrinks inning then total widths for extra innings."""
    team_w = _LINESCORE_TEAM_COL_W
    inn_w = _LINESCORE_INNING_COL_W
    tot_w = _LINESCORE_TOTAL_COL_W
    max_w = screen_w - 2 * margin_x

    if team_w + n_innings * inn_w + 3 * tot_w > max_w:
        avail = max_w - team_w - 3 * tot_w
        inn_w = max(_LINESCORE_MIN_INNING_W, avail // n_innings)
    if team_w + n_innings * inn_w + 3 * tot_w > max_w:
        avail = max_w - team_w - n_innings * inn_w
        tot_w = max(_LINESCORE_MIN_TOTAL_W, avail // 3)
    return team_w, inn_w, tot_w


def _draw_linescore_row(screen, fonts, team_label, runs_per_inning,
                        r_total, h_total, e_total,
                        x, y, team_w, inn_w, tot_w, table_w, highlight=False):
    """Render a single linescore row (OPPONENT / YOU). ``y`` is the row top-y."""
    row_h = 36

    if highlight:
        block = pygame.Rect(x - 6, y - 4, table_w + 12, row_h - 4)
        pygame.draw.rect(screen, HIGHLIGHT_BG, block)
        text_color = HIGHLIGHT_FG
        dim_color = HIGHLIGHT_FG
    else:
        text_color = FG
        dim_color = DIM_SOFT

    blit_text(screen, team_label, fonts['med'], (x, y), text_color)

    cx = x + team_w
    for runs in runs_per_inning:
        color = text_color if runs > 0 else dim_color
        blit_text(screen, str(runs), fonts['med'],
                  (cx + inn_w // 2, y), color, align='center')
        cx += inn_w

    for value in (r_total, h_total, e_total):
        blit_text(screen, str(value), fonts['med'],
                  (cx + tot_w // 2, y), text_color, align='center')
        cx += tot_w


def draw_linescore_from_arrays(screen, x, y, fonts,
                               opp_runs, plr_runs, opp_total, plr_total,
                               opp_hits=0, plr_hits=0,
                               opp_errors=0, plr_errors=0,
                               opp_label="OPPONENT", plr_label="YOU",
                               current_inning=None, player_first=False,
                               screen_w=SCREEN_W, margin_x=MARGIN_X):
    """Draw an inning-by-inning linescore from explicit run arrays.

    The visitors are the top row: the opponent, or with ``player_first`` the
    player, on the road.

    Works for both the live manager (via get_box_score_lines) and a stored
    history row (its ``*_inning_scores`` arrays). Auto-expands for extras.
    Returns the y just below the table.

    A row's E is the errors that team made in the field, so it is counted in
    the *other* team's half-innings (``GameDayManager.error_totals``).
    """
    n_innings = len(opp_runs)
    team_w, inn_w, tot_w = linescore_column_widths(n_innings, screen_w, margin_x)
    table_w = team_w + n_innings * inn_w + 3 * tot_w
    row_h = 38

    label = "LINESCORE"
    if n_innings > 9:
        label = f"LINESCORE  ·  {n_innings} INN"
    blit_text(screen, label, fonts['micro'], (x, y), DIM)

    header_y = y + 28
    blit_text(screen, "TEAM", fonts['tiny'], (x, header_y), DIM)
    cx = x + team_w
    for i in range(1, n_innings + 1):
        color = FG if i == current_inning else DIM
        blit_text(screen, str(i), fonts['tiny'],
                  (cx + inn_w // 2, header_y), color, align='center')
        cx += inn_w
    for lab in ("R", "H", "E"):
        blit_text(screen, lab, fonts['tiny'],
                  (cx + tot_w // 2, header_y), DIM, align='center')
        cx += tot_w

    sep_y = header_y + 22
    pygame.draw.line(screen, DIVIDER, (x, sep_y), (x + table_w, sep_y), 1)

    top_y = sep_y + 8
    opp_y, plr_y = ((top_y + row_h, top_y) if player_first
                    else (top_y, top_y + row_h))
    _draw_linescore_row(screen, fonts, opp_label, opp_runs, opp_total,
                        opp_hits, opp_errors, x, opp_y, team_w, inn_w, tot_w,
                        table_w, highlight=False)
    _draw_linescore_row(screen, fonts, plr_label, plr_runs, plr_total,
                        plr_hits, plr_errors, x, plr_y, team_w, inn_w, tot_w,
                        table_w, highlight=True)
    return top_y + 2 * row_h
