"""The STATS screen: your Arcade batting, and every pitcher you've faced.

One screen with tabs. YOU shows your line, a zone heatmap and your line
against each pitcher. Each pitcher's tab shows your line against them, their
arsenal, where their pitches crossed the plate and your whiff rate by zone.
Difficulty chips narrow everything to one difficulty.

The history is read from the pitch database every time the screen opens
(`arcade_stats.load`), on a worker thread: about half a second on a large
database, which would otherwise freeze the menu. Everything after that is
computed on the main thread, per slice, and kept until the screen closes.
"""

import threading

import pygame

from strikefactor.data import arcade_stats as stats
from strikefactor.gameplay.game_states import GameState
from strikefactor.ui import gameday_theme as gdt
from strikefactor.ui import pointer
from strikefactor.ui import stats_charts as charts
from strikefactor.ui.widgets import Button, ButtonGroup

YOU = 0     # tab index; 1.. are stats.PITCHER_TABS in order


class StatsState(GameState):
    """Arcade stats, with a tab for you and one per pitcher."""

    TAB_LABELS = ("YOU",) + tuple(tab.short for tab in stats.PITCHER_TABS)

    # ── Layout (1280 x 720, content column x 40..1240) ──
    _DIFF_W = {None: 52, 'rookie': 76, 'amateur': 84, 'professional': 52,
               'all_star': 90, 'hall_of_fame': 52}
    _DIFF_Y = 98
    _DIFF_H = 28
    _DIFF_GAP = 6
    _TAB_Y = 160
    _TAB_H = 34
    _TAB_GAP = 8
    # The tabs fill the content column, edge to edge.
    _TAB_W = ((gdt.SCREEN_W - 2 * gdt.MARGIN_X - (len(TAB_LABELS) - 1) * _TAB_GAP)
              // len(TAB_LABELS))
    _GRID_Y = 210
    _PANEL_Y = 316          # panel titles and the zone-metric chips
    _BODY_Y = 344
    _BODY_BOTTOM = 632
    _CHIP_W = 72
    _CHIP_H = 24

    # YOU tab
    _YOU_ZONE = pygame.Rect(40, 350, 380, _BODY_BOTTOM - 350)
    _YOU_SPLITS = pygame.Rect(460, _BODY_Y, charts.SPLITS_MIN_W, _BODY_BOTTOM - _BODY_Y)
    # A pitcher's tab
    _ARSENAL = pygame.Rect(40, _BODY_Y, charts.ARSENAL_MIN_W, _BODY_BOTTOM - _BODY_Y)
    _LOCATIONS = pygame.Rect(640, _BODY_Y, 260, _BODY_BOTTOM - _BODY_Y)
    _WHIFF_MAP = pygame.Rect(950, _BODY_Y, 290, _BODY_BOTTOM - _BODY_Y)

    _HINT_Y = gdt.SCREEN_H - 64

    def __init__(self, game):
        super().__init__(game)
        self._buttons = ButtonGroup()
        self.tab = YOU
        self.difficulty = None
        self.zone_metric = stats.ZONE_METRICS[0].key
        self.pitch_row = 0          # on a pitcher's tab: 0 is ALL PITCHES
        self._frame = None          # every pitch in the DB, once loaded
        self._error = None
        self._memo = {}
        self._thread = None
        self._result = None         # (generation, frame, error) from the worker
        self._generation = 0

    # ── Lifecycle ──

    def enter(self):
        banner = getattr(self.game, 'banner', None)
        if banner is not None:
            banner.hide_banner()
        self._buttons.clear_focus()
        self.pitch_row = 0
        self._start_load()

    def exit(self):
        # The next visit reads the database again, so let this copy go.
        self._frame = None
        self._memo.clear()

    def update(self, time_delta: float):
        self._collect()

    def _start_load(self):
        """Read the database on a worker; `_collect` picks the result up."""
        self._generation += 1
        generation = self._generation
        self._frame = None
        self._error = None
        self._memo.clear()

        def work():
            try:
                frame, error = stats.load(), None
            except Exception as exc:    # a corrupt or locked DB, say
                frame, error = None, f"{type(exc).__name__}: {exc}"
                print(f"STATS: could not read the pitch database ({error})")
            # One assignment, which the main thread reads whole.
            self._result = (generation, frame, error)

        self._thread = threading.Thread(target=work, name="strikefactor-stats",
                                        daemon=True)
        self._thread.start()

    def _collect(self):
        result = self._result
        if result is None:
            return
        self._result = None
        generation, frame, error = result
        if generation != self._generation:
            return          # a load from an earlier visit
        self.show_frame(frame, error)

    def wait_until_loaded(self, timeout=10.0):
        """Block until the worker is done (tests and UI snapshots)."""
        if self._thread is not None:
            self._thread.join(timeout)
        self._collect()

    def show_frame(self, frame, error=None):
        """Show ``frame`` (all pitches, as `arcade_stats.load` returns)."""
        self._frame = frame
        self._error = error
        self._memo.clear()

    @property
    def loaded(self):
        return self._frame is not None or self._error is not None

    # ── Data, per slice ──

    def _memoized(self, key, compute):
        if key not in self._memo:
            self._memo[key] = compute()
        return self._memo[key]

    def _stats(self):
        return self._memoized(('stats', self.difficulty),
                              lambda: stats.ArcadeStats(self._frame, self.difficulty))

    def _you(self):
        def compute():
            arcade = self._stats()
            return {'line': stats.batting_line(arcade.pitches),
                    'splits': stats.vs_pitchers(arcade)}
        return self._memoized(('you', self.difficulty), compute)

    def _you_zone(self):
        return self._memoized(
            ('you_zone', self.difficulty, self.zone_metric),
            lambda: stats.zone(self._stats().pitches, self.zone_metric))

    def _pitcher_tab(self):
        return stats.PITCHER_TABS[self.tab - 1]

    def _pitcher(self):
        tab = self._pitcher_tab()

        def compute():
            df = self._stats().for_pitcher(tab)
            line = stats.batting_line(df)
            rows = [stats.arsenal_total(df)] + stats.arsenal(df) if line else []
            return {'df': df, 'line': line, 'rows': rows,
                    'points': stats.locations(df)}
        return self._memoized(('pitcher', self.difficulty, tab.key), compute)

    def _selected_code(self, view):
        rows = view['rows']
        return rows[self.pitch_row].code if self.pitch_row < len(rows) else None

    def _pitcher_zone(self, view):
        code = self._selected_code(view)

        def compute():
            df = view['df']
            if code is not None:
                df = df[df['pitch_type'] == code]
            return stats.zone(df, 'whiff')
        return self._memoized(
            ('pitcher_zone', self.difficulty, self._pitcher_tab().key, code),
            compute)

    # ── Buttons ──

    def _tab_rect(self, index):
        return pygame.Rect(gdt.MARGIN_X + index * (self._TAB_W + self._TAB_GAP),
                           self._TAB_Y, self._TAB_W, self._TAB_H)

    def _difficulty_rects(self):
        widths = [self._DIFF_W[d] for d in stats.DIFFICULTIES]
        x = gdt.SCREEN_W - gdt.MARGIN_X - sum(widths) - self._DIFF_GAP * (len(widths) - 1)
        rects = []
        for width in widths:
            rects.append(pygame.Rect(x, self._DIFF_Y, width, self._DIFF_H))
            x += width + self._DIFF_GAP
        return rects

    def buttons(self):
        out = [Button(('tab', index), label, self._tab_rect(index),
                      selected=index == self.tab)
               for index, label in enumerate(self.TAB_LABELS)]
        out += [Button(('difficulty', d), stats.DIFFICULTY_LABELS[d], rect,
                       selected=d == self.difficulty)
                for d, rect in zip(stats.DIFFICULTIES, self._difficulty_rects())]
        if self.tab == YOU:
            out += [Button(('zone', metric.key), metric.label,
                           pygame.Rect(gdt.MARGIN_X + i * (self._CHIP_W + 6),
                                       self._PANEL_Y - 4, self._CHIP_W, self._CHIP_H),
                           selected=metric.key == self.zone_metric)
                    for i, metric in enumerate(stats.ZONE_METRICS)]
        out.append(Button('back', "<  BACK", gdt.footer_back_rect()))
        return out

    # ── Input ──

    def handle_event(self, event):
        if event.type == pygame.QUIT:
            return False
        self._buttons.set(self.buttons())
        action = self._buttons.handle_event(event)
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                action = 'back'
            elif event.key == pygame.K_LEFT:
                self.select_tab(self.tab - 1)
            elif event.key == pygame.K_RIGHT:
                self.select_tab(self.tab + 1)
            elif event.key == pygame.K_UP:
                self._step_row(-1)
            elif event.key == pygame.K_DOWN:
                self._step_row(1)
        elif (action is None and event.type == pygame.MOUSEBUTTONDOWN
              and event.button == 1):
            self._click_row(event.pos)

        if action == 'back':
            self.game.exit_stats()
        elif isinstance(action, tuple):
            kind, value = action
            if kind == 'tab':
                self.select_tab(value)
            elif kind == 'difficulty':
                self.difficulty = value
                self.pitch_row = 0
            elif kind == 'zone':
                self.zone_metric = value
        return True

    def select_tab(self, index):
        """Show tab ``index``, wrapping at either end."""
        index %= len(self.TAB_LABELS)
        if index != self.tab:
            self.tab = index
            self.pitch_row = 0

    def _step_row(self, step):
        """UP / DOWN: the zone metric on YOU, the pitch row on a pitcher."""
        if self.tab == YOU:
            keys = [m.key for m in stats.ZONE_METRICS]
            self.zone_metric = keys[(keys.index(self.zone_metric) + step) % len(keys)]
            return
        rows = self._pitcher()['rows'] if self._has_data() else []
        if rows:
            self.pitch_row = (self.pitch_row + step) % len(rows)

    def _has_data(self):
        return self._frame is not None and not self._stats().empty

    def _row_rects(self):
        """The clickable table rows on the current tab."""
        if not self._has_data():
            return []
        if self.tab == YOU:
            return charts.table_row_rects(self._YOU_SPLITS, len(stats.PITCHER_TABS))
        return charts.table_row_rects(self._ARSENAL, len(self._pitcher()['rows']))

    def _click_row(self, pos):
        for index, rect in enumerate(self._row_rects()):
            if rect.collidepoint(pos):
                if self.tab == YOU:
                    self.select_tab(index + 1)      # that pitcher's tab
                else:
                    self.pitch_row = index
                return

    def _hovered_row(self):
        pos = pointer.pos()
        return next((i for i, rect in enumerate(self._row_rects())
                     if rect.collidepoint(pos)), None)

    # ── Drawing ──

    def _subtitle(self):
        """The slice in one line: plate appearances, pitches, first day."""
        line = self._you()['line'] if self._has_data() else None
        if line is None:
            return "ARCADE"
        arcade = self._stats()
        parts = ["ARCADE", f"{line['pa']:,} PA", f"{len(arcade.pitches):,} PITCHES"]
        since = arcade.since()
        if since is not None:
            parts.append(f"SINCE {since.strftime('%b %d %Y').upper()}")
        return " · ".join(parts)

    def render(self, screen):
        fonts = gdt.load_fonts()
        screen.fill(gdt.BG)
        gdt.draw_page_header(screen, fonts, "=== STATS · ARCADE ===",
                             self._subtitle(), "STATS.")
        gdt.blit_text(screen, "DIFFICULTY", fonts['micro'],
                      (gdt.SCREEN_W - gdt.MARGIN_X, self._DIFF_Y - 22), gdt.DIM,
                      align='right')

        if self._error is not None:
            self._message(screen, fonts, "COULDN'T READ YOUR STATS.",
                          "THE PITCH DATABASE COULD NOT BE OPENED.")
        elif self._frame is None:
            self._message(screen, fonts, "LOADING ARCADE HISTORY...")
        elif self._you()['line'] is None:
            self._message(screen, fonts, *self._empty_message())
        elif self.tab == YOU:
            self._render_you(screen, fonts)
        else:
            self._render_pitcher(screen, fonts)

        gdt.blit_text(screen, self._hint(), fonts['micro'],
                      (gdt.SCREEN_W // 2, self._HINT_Y), gdt.DIM_SOFT,
                      align='center')
        self._buttons.set(self.buttons())
        self._buttons.draw(screen, fonts)

    def _empty_message(self):
        """(headline, detail) for a slice with no plate appearance in it."""
        if self.difficulty is None:
            return ("NO ARCADE AT-BATS YET.",
                    "PLAY AN INNING AND IT WILL SHOW UP HERE.")
        return (f"NO ARCADE AT-BATS AT {self._difficulty_name()}.",
                "PICK ALL TO SEE EVERY DIFFICULTY.")

    def _hint(self):
        rows = "ZONE STAT" if self.tab == YOU else "PITCH TYPE"
        return f"LEFT / RIGHT  TAB      UP / DOWN  {rows}      ESC  BACK"

    def _message(self, screen, fonts, headline, detail=""):
        y = 380
        gdt.blit_text(screen, headline, fonts['big'], (gdt.SCREEN_W // 2, y),
                      gdt.FG, align='center')
        if detail:
            gdt.blit_text(screen, detail, fonts['small'],
                          (gdt.SCREEN_W // 2, y + 44), gdt.DIM, align='center')

    def _difficulty_name(self):
        return stats.DIFFICULTY_NAMES[self.difficulty]

    def _panel_title(self, screen, fonts, text, x, align='left'):
        gdt.blit_text(screen, text, fonts['micro'], (x, self._PANEL_Y), gdt.DIM,
                      align=align)

    def _render_you(self, screen, fonts):
        view = self._you()
        line = view['line']
        gdt.draw_stat_grid(screen, fonts, f"YOUR BATTING · {self._difficulty_name()}", [
            ("PA", f"{line['pa']:,}"),
            ("AVG", charts.fmt_avg(line['avg'])),
            ("OBP", charts.fmt_avg(line['obp'])),
            ("SLG", charts.fmt_avg(line['slg'])),
            ("OPS", charts.fmt_avg(line['ops'])),
            ("HR", str(line['hr'])),
            ("K%", charts.fmt_pct(line['k_pct'])),
            ("WHIFF%", charts.fmt_pct(line['whiff_pct'])),
            ("CHASE%", charts.fmt_pct(line['chase_pct'])),
        ], gdt.MARGIN_X, self._GRID_Y, gdt.SCREEN_W - 2 * gdt.MARGIN_X)

        zone = self._you_zone()
        charts.draw_heat_legend(screen, fonts, zone.metric, self._YOU_ZONE.right,
                                self._PANEL_Y)
        charts.draw_zone_heatmap(screen, self._YOU_ZONE, fonts, zone)

        self._panel_title(screen, fonts, "VS EACH PITCHER · CLICK A ROW TO OPEN IT",
                          self._YOU_SPLITS.left)
        charts.draw_splits_table(screen, self._YOU_SPLITS, fonts, view['splits'],
                                 hovered=self._hovered_row())

    def _render_pitcher(self, screen, fonts):
        tab = self._pitcher_tab()
        view = self._pitcher()
        line = view['line']
        title = f"YOU VS {tab.name.upper()} · {tab.hand} · {self._difficulty_name()}"
        if line is None:
            gdt.draw_stat_grid(screen, fonts, title,
                               [(label, charts.MISSING) for label in
                                ("INN", "PA", "AVG", "OPS", "HR", "K%",
                                 "WHIFF%", "CHASE%", "R/INN")],
                               gdt.MARGIN_X, self._GRID_Y,
                               gdt.SCREEN_W - 2 * gdt.MARGIN_X)
            where = ("YET" if self.difficulty is None
                     else f"AT {self._difficulty_name()}")
            self._message(screen, fonts,
                          f"YOU HAVEN'T FACED {tab.short} {where}.")
            return

        gdt.draw_stat_grid(screen, fonts, title, [
            ("INN", str(line['innings'])),
            ("PA", f"{line['pa']:,}"),
            ("AVG", charts.fmt_avg(line['avg'])),
            ("OPS", charts.fmt_avg(line['ops'])),
            ("HR", str(line['hr'])),
            ("K%", charts.fmt_pct(line['k_pct'])),
            ("WHIFF%", charts.fmt_pct(line['whiff_pct'])),
            ("CHASE%", charts.fmt_pct(line['chase_pct'])),
            ("R/INN", charts.fmt_num(line['runs_per_inning'], 2)),
        ], gdt.MARGIN_X, self._GRID_Y, gdt.SCREEN_W - 2 * gdt.MARGIN_X)

        rows = view['rows']
        self.pitch_row = min(self.pitch_row, len(rows) - 1)
        code = self._selected_code(view)
        picked = rows[self.pitch_row].name.upper()

        self._panel_title(screen, fonts, "ARSENAL · CLICK A ROW OR UP / DOWN",
                          self._ARSENAL.left)
        charts.draw_arsenal_table(screen, self._ARSENAL, fonts, rows,
                                  selected=self.pitch_row,
                                  hovered=self._hovered_row())

        self._panel_title(screen, fonts, f"LOCATIONS · {picked}",
                          self._LOCATIONS.centerx, align='center')
        points = view['points']
        caption = f"SCREEN VIEW · LAST {len(points):,} PITCHES"
        charts.draw_location_plot(screen, self._LOCATIONS, fonts, points,
                                  selected=code, caption=caption)

        zone = self._pitcher_zone(view)
        self._panel_title(screen, fonts, f"WHIFF% · {picked}",
                          self._WHIFF_MAP.left)
        charts.draw_heat_legend(screen, fonts, zone.metric, self._WHIFF_MAP.right,
                                self._PANEL_Y)
        charts.draw_zone_heatmap(screen, self._WHIFF_MAP, fonts, zone)
