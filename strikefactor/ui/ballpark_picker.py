"""The ballpark column beside the pitcher card.

Which park a session is played in is a setting (`SettingsManager.get_ballpark`)
rather than something each session starts by asking, so it stays where it was
left. The column shows the one it is set to: the wall from above, to the same
scale in every park and drawn thicker where it is taller, with the distance to
each pole and to centre.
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


class BallparkPicker:
    """Reads and steps the ballpark setting, and draws the park it names."""

    def __init__(self, settings_manager):
        self.settings = settings_manager

    def park(self):
        return park.PARKS[self.settings.get_ballpark()]

    def buttons(self):
        return [
            Button('park_prev', "^",
                   pygame.Rect(RECT.left, RECT.top, RECT.width, _STEP_H)),
            Button('park_next', "v",
                   pygame.Rect(RECT.left, RECT.bottom - _STEP_H,
                               RECT.width, _STEP_H)),
        ]

    def handle(self, action):
        """Step the setting if ``action`` is one of the column's buttons.
        Says whether it was."""
        step = {'park_prev': -1, 'park_next': +1}.get(action)
        if step is None:
            return False
        self.settings.cycle_ballpark(step)
        return True

    def render(self, screen, fonts):
        ballpark = self.park()

        def at(bearing, reach_ft):
            return (_HOME[0] + reach_ft * math.cos(bearing) * _PX_PER_FT,
                    _HOME[1] - reach_ft * math.sin(bearing) * _PX_PER_FT)

        wall = [(at(bearing, ballpark.distance_ft(bearing)), height)
                for bearing, height in ballpark.outline()]
        for pole in (wall[0][0], wall[-1][0]):
            pygame.draw.line(screen, gdt.DIVIDER, _HOME, pole, 1)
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
                      (RECT.centerx, _NAME_Y), gdt.FG, align='center')
