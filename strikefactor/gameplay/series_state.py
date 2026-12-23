"""The SERIES screen: pick a club, then the five games and who starts the next.

One state with two pages. With no series yet it asks which club; from then on
it shows the one being played, between its games and after the last, until the
player asks for a new one.
"""

import pygame

from strikefactor.data import series_store
from strikefactor.gameplay import clubs, park, rest
from strikefactor.gameplay.game_states import GameDayTransitionState, GameState
from strikefactor.gameplay.gameday_manager import (
    PITCHER_ATTRS,
    GameDayManager,
    GameEvent,
)
from strikefactor.gameplay.series import GAMES
from strikefactor.ui import gameday_theme as gdt
from strikefactor.ui.ballpark_picker import RECT as PARK_RECT
from strikefactor.ui.ballpark_picker import BallparkPicker
from strikefactor.ui.widgets import Button, ButtonGroup

# The player's five starters, the hardest to hit first.
STARTERS = sorted((name for name, a in PITCHER_ATTRS.items()
                   if a['role'] == 'STARTER'),
                  key=lambda name: PITCHER_ATTRS[name]['hit_mult'])
RELIEVERS = [name for name, a in PITCHER_ATTRS.items() if a['role'] != 'STARTER']

# An arm this close to rested is offered before a better one that is not.
_NEARLY_RESTED = 0.15


class SeriesState(GameState):
    """The club choice, and the series in progress or just finished."""

    HEADER = "=== GAMEDAY · SERIES ==="

    # ── Layout (1280 x 720, content column x 40..1240) ──
    _CLUB_W, _CLUB_H, _CLUB_GAP = 960, 100, 10      # as tall as the park column
    _GAME = pygame.Rect(40, 204, 232, 112)
    _GAME_GAP = 10
    _BODY_Y = 344
    _STARTERS = pygame.Rect(40, 368, 600, 36)       # the first row
    _BAR_W = 100
    _BULLPEN_X, _CLUB_X, _LIST_W = 700, 1000, 240
    _LIST_ROW_H = 26

    def __init__(self, game):
        super().__init__(game)
        self.ballpark = BallparkPicker(game.settings_manager)
        self._buttons = ButtonGroup()
        self.series = None
        self.picking = True
        self.starter = STARTERS[0]
        self._row_rects = []        # [(rect, starter)] while there is a choice
        self._records = {}
        self._staff = None          # the next game, for how rested everyone is
        self._line = None           # the player's batting over a finished series

    # ── Lifecycle ──

    def enter(self):
        self._buttons.clear_focus()
        self.series = series_store.latest()
        self._records = {key: series_store.record(key) for key in clubs.CLUBS}
        self.picking = self.series is None
        self._staff = self._line = None
        if self.series is None:
            return
        if self.series.over:
            self._line = self._batting_line()
            return
        self._staff = self.series.new_game(STARTERS[0])
        self.starter = self.series.current_starter or self._suggested()

    def exit(self):
        pass

    def update(self, time_delta: float):
        pass

    def _suggested(self):
        """The best starter who is ready, or else the least tired."""
        ready = [s for s in STARTERS if self._staff.short_rest(s) <= _NEARLY_RESTED]
        return ready[0] if ready else min(STARTERS, key=self._staff.short_rest)

    def _batting_line(self):
        """The player's line over every game of this series."""
        events = [GameEvent.from_dict(play)
                  for game in GameDayManager.get_history_games()
                  if (game.get('series_game') or {}).get('id') == self.series.id
                  for play in game['play_log']]
        line = GameDayTransitionState.batting_line(events)
        line['R'] = sum(g['player_score'] for g in self.series.games)
        return line

    # ── Buttons and events ──

    def buttons(self):
        back = Button('back', "<  BACK", gdt.footer_back_rect())
        if self.picking:
            rows = []
            for i, club in enumerate(clubs.CLUBS.values()):
                arms = ", ".join(club.rotation).upper()
                rows.append(Button(
                    ('club', club.key), club.name.upper(),
                    pygame.Rect(gdt.MARGIN_X,
                                PARK_RECT.top + i * (self._CLUB_H + self._CLUB_GAP),
                                self._CLUB_W, self._CLUB_H),
                    style='row',
                    detail=f"{park.PARKS[club.ballpark].name.upper()}   ·   {arms}"
                           f"   ·   HITS {round((club.hits - 1) * 100):+d}%"))
            return [*rows, *self.ballpark.buttons(), back]
        new_rect, play_rect = gdt.footer_row_right([150, 240])
        if self.series.over:
            return [Button('new', "NEW SERIES  >", play_rect, style='primary'), back]
        label = "RESUME  >" if self.series.current else "STEP IN  >"
        return [Button('play', label, play_rect, style='primary'),
                Button('new', "NEW SERIES", new_rect), back]

    def handle_event(self, event):
        if event.type == pygame.QUIT:
            return False
        buttons = self.buttons()
        self._buttons.default = None if self.picking else buttons[0].action
        self._buttons.set(buttons)
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self._back()
                return True
            step = {pygame.K_UP: -1, pygame.K_DOWN: 1}.get(event.key)
            if step is not None:
                self._step_row(step)
                return True
            turn = {pygame.K_LEFT: 'park_prev', pygame.K_RIGHT: 'park_next'}
            if self.picking and event.key in turn:
                self.ballpark.handle(turn[event.key])
                return True
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, starter in self._row_rects:
                if rect.collidepoint(event.pos):
                    self.starter = starter
                    return True
        action = self._buttons.handle_event(event)
        if action is None or self.ballpark.handle(action):
            return True
        if action == 'back':
            self._back()
        elif action == 'new':
            self.picking = True
            self._row_rects = []
            self._buttons.clear_focus()
        elif action == 'play':
            self.game.play_series_game(self.starter)
        else:
            self.game.start_series(action[1])
        return True

    def _step_row(self, step):
        """UP and DOWN go through the clubs, or the starters."""
        if self.picking:
            count, held = len(clubs.CLUBS), self._buttons.focus
            self._buttons.focus = ((held + step) % count
                                   if held is not None and held < count
                                   else 0 if step > 0 else count - 1)
        elif self._can_choose():
            self.starter = STARTERS[
                (STARTERS.index(self.starter) + step) % len(STARTERS)]

    def _can_choose(self):
        return not (self.series.over or self.series.current)

    def _back(self):
        """From the clubs to the series there is, and from that to GameDay."""
        if self.picking and self.series is not None:
            self.picking = False
            self._buttons.clear_focus()
        else:
            self.game.enter_gameday_mode()

    # ── Drawing ──

    def render(self, screen):
        fonts = gdt.load_fonts()
        screen.fill(gdt.BG)
        self._row_rects = []
        if self.picking:
            self._render_clubs(screen, fonts)
        else:
            self._render_series(screen, fonts)
        self._buttons.set(self.buttons())
        self._buttons.draw(screen, fonts)
        if self.picking:
            self._draw_records(screen, fonts)

    def _render_clubs(self, screen, fonts):
        level = self.game.settings_manager.get_difficulty().value
        gdt.draw_page_header(screen, fonts, self.HEADER,
                             f"BEST OF FIVE · {_level(level)}", "PICK A CLUB.")
        self.ballpark.render(screen, fonts)
        gdt.blit_text(screen, "YOUR PARK", fonts['micro'],
                      (PARK_RECT.centerx, PARK_RECT.top - 20), gdt.DIM,
                      align='center')
        if self.series is not None and self.series.begun and not self.series.over:
            gdt.blit_text(
                screen, f"FORFEITS THE {self.series.club.nickname.upper()} SERIES, "
                        f"{self.series.wins}-{self.series.losses}",
                fonts['small'], (gdt.SCREEN_W // 2, PARK_RECT.bottom + 24),
                gdt.FG, align='center')

    def _draw_records(self, screen, fonts):
        for button in self._buttons.buttons[:len(clubs.CLUBS)]:
            won, lost = self._records[button.action[1]]
            if won or lost:
                gdt.blit_text(screen, f"{won}-{lost}", fonts['big'],
                              (button.rect.right - 60, button.rect.centery - 15),
                              gdt.FG, align='right')

    def _render_series(self, screen, fonts):
        series = self.series
        headline = ("SERIES WON." if series.won else "SERIES LOST."
                    if series.lost else f"GAME {series.game_number}.")
        gdt.draw_page_header(
            screen, fonts, self.HEADER,
            f"{series.club.name.upper()} · {_level(series.difficulty)}", headline)
        gdt.blit_text(screen, f"{series.wins}-{series.losses}", fonts['mega'],
                      (gdt.SCREEN_W - gdt.MARGIN_X, 76), gdt.FG, align='right')
        for game in range(1, (len(series.games) if series.over else GAMES) + 1):
            rect = self._GAME.move(
                (game - 1) * (self._GAME.width + self._GAME_GAP), 0)
            self._draw_game(screen, fonts, game, rect)
        if series.over:
            line = self._line
            cells = [(key, str(line[key]))
                     for key in ('AB', 'R', 'H', 'HR', 'RBI', 'BB', 'SO')]
            cells.append(('AVG', f"{line['AVG']:.3f}".lstrip('0')
                          if line['AB'] else "---"))
            gdt.draw_stat_grid(screen, fonts, "YOUR LINE", cells,
                               gdt.MARGIN_X, self._BODY_Y, 620)
            return
        self._draw_starters(screen, fonts)
        self._draw_arms(screen, fonts, self._BULLPEN_X, "YOUR BULLPEN", RELIEVERS)
        self._draw_arms(screen, fonts, self._CLUB_X, series.club.nickname.upper(),
                        [*series.club.rotation, *series.club.bullpen])

    def _draw_game(self, screen, fonts, game, rect):
        """One game: its score once played, who their starter is until then."""
        series = self.series
        up_next = game == series.game_number and not series.over
        color = gdt.FG if game <= series.game_number else gdt.DIM_SOFT
        pygame.draw.rect(screen, gdt.FG if up_next else gdt.DIVIDER, rect, 1)
        title, starters = f"GAME {game}", ""
        middle = series.club.starter(game).upper()
        if game <= len(series.games):
            result = series.games[game - 1]
            mine, theirs = result['player_score'], result['opponent_score']
            middle = f"{'W' if mine > theirs else 'L'} {mine}-{theirs}"
            if result['innings'] > 9:
                title += f" · {result['innings']} INN"
            starters = (f"{result['player_starter']}  v  "
                        f"{result['opponent_starter']}").upper()
        elif up_next and series.current:
            now = series.current
            middle = f"{now['player_score']}-{now['opponent_score']}"
            title += f" · {now['half'].upper()} {now['inning']}"
        x = rect.left + 14
        gdt.blit_text(screen, title, fonts['micro'], (x, rect.top + 12), gdt.DIM)
        gdt.blit_text(screen, middle, fonts['big'], (x, rect.top + 32), color)
        gdt.blit_text(screen, park.PARKS[series.ballpark(game)].name.upper(),
                      fonts['micro'], (x, rect.top + 70), gdt.DIM)
        gdt.blit_text(screen, starters, fonts['micro'], (x, rect.top + 88), gdt.DIM)

    def _draw_starters(self, screen, fonts):
        """Who can start, how tired each is, and how he pitches."""
        row = self._STARTERS
        columns = (("K", 'k_mult', 420), ("BB", 'bb_mult', 505), ("HITS", 'hit_mult', 586))
        for text, x, align in (("YOUR STARTER", 14, 'left'), ("TIRED", 190, 'left'),
                               *((name, x, 'right') for name, _key, x in columns)):
            gdt.blit_text(screen, text, fonts['micro'],
                          (row.left + x, self._BODY_Y), gdt.DIM, align=align)
        for i, name in enumerate(STARTERS):
            rect = row.move(0, i * (row.height + 4))
            chosen = name == self.starter
            color = (gdt.HIGHLIGHT_FG if chosen
                     else gdt.FG if self._can_choose() else gdt.DIM_SOFT)
            if chosen:
                pygame.draw.rect(screen, gdt.HIGHLIGHT_BG, rect)
            else:
                pygame.draw.rect(screen, gdt.DIVIDER, rect, 1)
            y = rect.centery - fonts['small'].get_height() // 2
            gdt.blit_text(screen, name.upper(), fonts['small'],
                          (rect.left + 14, y), color)
            share = min(1.0, self._staff.short_rest(name))
            bar = pygame.Rect(rect.left + 190, rect.centery - 4, self._BAR_W, 8)
            pygame.draw.rect(screen, color if chosen else gdt.DIVIDER, bar, 1)
            pygame.draw.rect(screen, color, (*bar.topleft, round(bar.width * share),
                                             bar.height))
            gdt.blit_text(screen, f"{share:.0%}", fonts['small'],
                          (bar.right + 52, y), color, align='right')
            for _label, key, x in columns:
                gdt.blit_text(screen, _against_average(PITCHER_ATTRS[name][key]),
                              fonts['small'], (rect.left + x, y), color,
                              align='right')
            if self._can_choose():
                self._row_rects.append((rect, name))

    def _draw_arms(self, screen, fonts, x, title, names):
        """A list of arms and how tired each is. The worn-out ones are dim:
        nobody turns to them while there is anyone else."""
        gdt.blit_text(screen, title, fonts['micro'], (x, self._BODY_Y), gdt.DIM)
        for i, name in enumerate(names):
            y = self._STARTERS.top + 6 + i * self._LIST_ROW_H
            share = self._staff.short_rest(name)
            color = gdt.DIM_SOFT if share > rest.SPENT_SHARE else gdt.FG
            gdt.blit_text(screen, name.upper(), fonts['small'], (x, y), color)
            gdt.blit_text(screen, f"{min(1.0, share):.0%}", fonts['small'],
                          (x + self._LIST_W, y), color, align='right')


def _against_average(mult):
    """1.25 as '+25%', and 1.0 as '0%'."""
    change = round((mult - 1.0) * 100)
    return f"{change:+d}%" if change else "0%"


def _level(difficulty):
    return difficulty.replace('_', ' ').upper()
