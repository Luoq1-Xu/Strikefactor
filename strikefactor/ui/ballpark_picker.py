"""The ballpark column beside the pitcher card.

Which park a session is played in is a setting (`SettingsManager.get_ballpark`)
rather than something each session starts by asking, so it stays where it was
left. The column shows the one it is set to: the wall from above, to the same
scale in every park and drawn thicker where it is taller, with the distance to
each pole and to centre.

GameDay's also says whether the player is at home there or away
(``show_side``), which is who bats last. The other modes play one side of one
inning, so they have no use for it.
"""

import math

import pygame

from strikefactor.gameplay import park
from strikefactor.ui import gameday_theme as gdt
from strikefactor.ui.widgets import Button

# Right of the card's own arrow, as tall as the card.
RECT = pygame.Rect(1040, 196, 200, 320)
_STEP_H = 32
_HOME = (RECT.centerx, RECT.top + 226)
_PX_PER_FT = 0.33
# The wall's line is a pixel thick for every this many feet of its height.
_FT_PER_LINE_PX = 8.0
_NAME_Y = RECT.top + 246
# HOME and AWAY go under the name, and the rest moves up to make room.
_SIDE_RAISE = 20
_SIDE_Y = RECT.top + 252
_SIDE_H = 24
_SIDE_GAP = 8


class BallparkPicker:
    """Reads and steps the ballpark setting, and draws the park it names."""

    def __init__(self, settings_manager, *, show_side=False):
        self.settings = settings_manager
        self.show_side = show_side

    def park(self):
        return park.PARKS[self.settings.get_ballpark()]

    def buttons(self):
        out = [
            Button('park_prev', "^",
                   pygame.Rect(RECT.left, RECT.top, RECT.width, _STEP_H)),
            Button('park_next', "v",
                   pygame.Rect(RECT.left, RECT.bottom - _STEP_H,
                               RECT.width, _STEP_H)),
        ]
        if self.show_side:
            width = (RECT.width - _SIDE_GAP) // 2
            side = self.settings.get_gameday_side()
            for i, name in enumerate(('home', 'away')):
                out.append(Button(
                    f'side_{name}', name.upper(),
                    pygame.Rect(RECT.left + i * (width + _SIDE_GAP), _SIDE_Y,
                                width, _SIDE_H),
                    selected=name == side))
        return out

    def handle(self, action):
        """Change the setting ``action`` is about if it is one of the
        column's buttons. Says whether it was."""
        if action in ('side_home', 'side_away'):
            self.settings.set_setting('gameday_side', action[len('side_'):])
            return True
        step = {'park_prev': -1, 'park_next': +1}.get(action)
        if step is None:
            return False
        self.settings.cycle_ballpark(step)
        return True

    def render(self, screen, fonts):
        ballpark = self.park()
        raised = _SIDE_RAISE if self.show_side else 0
        home = (_HOME[0], _HOME[1] - raised)

        def at(bearing, reach_ft):
            return (home[0] + reach_ft * math.cos(bearing) * _PX_PER_FT,
                    home[1] - reach_ft * math.sin(bearing) * _PX_PER_FT)

        wall = [(at(bearing, ballpark.distance_ft(bearing)), height)
                for bearing, height in ballpark.outline()]
        for pole in (wall[0][0], wall[-1][0]):
            pygame.draw.line(screen, gdt.DIVIDER, home, pole, 1)
        for (start, height), (end, _height) in zip(wall, wall[1:]):
            pygame.draw.line(screen, gdt.FG, start, end,
                             max(1, round(height / _FT_PER_LINE_PX)))

        centre = math.pi / 2.0
        for bearing, align, x in (
                (park.LEFT_POLE_RAD, 'left', RECT.left),
                (centre, 'center', RECT.centerx),
                (park.RIGHT_POLE_RAD, 'right', RECT.right)):
            feet = ballpark.distance_ft(bearing)
            _x, y = at(bearing, feet)
            y = y - 24 if bearing == centre else y + 8
            gdt.blit_text(screen, str(round(feet)), fonts['micro'], (x, y),
                          gdt.DIM, align=align)
        gdt.blit_text(screen, ballpark.name.upper(), fonts['small'],
                      (RECT.centerx, _NAME_Y - raised), gdt.FG, align='center')
