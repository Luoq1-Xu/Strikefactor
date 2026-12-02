import random

import pygame

from .pitcher import Pitcher


class Misiorowski(Pitcher):
    """Jacob Misiorowski. Arsenal, velocity and movement from his 2026
    Statcast season (Baseball Savant): four-seamer 63%, cutter 14%, slider
    11%, curveball 11%. His 1% changeup is left out.

    Sprites were cut from video by tools/make_pitcher_sprites.py, one for
    every frame of the clip (--frames all --timing video); the timeline and
    positions below are the ones it wrote to
    sprite_builds/misiorowski_full/draw_pitcher.txt.
    """

    # (shown until this many ms after the pitch starts, sprite, xoffset,
    # yoffset); the last sprite, his finish, has None and stays up. One
    # sprite per video frame (~33 ms apart) at the speed of his real
    # delivery, so it moves like the video: the release sprite (28, ball in
    # hand) comes up at the 1100 ms windup as the ball appears at its hand,
    # and the follow-through plays out while the ball is on its way.
    SPRITE_TIMELINE = [
        (233, 1, 0, 0),
        (267, 2, -1, 0),
        (308, 3, -3, 1),
        (342, 4, -5, 1),
        (375, 5, -7, 1),
        (408, 6, -7, 1),
        (442, 7, -8, 1),
        (475, 8, -7, 1),
        (500, 9, -12, 2),
        (533, 10, -17, 3),
        (567, 11, -21, 5),
        (600, 12, -26, 8),
        (633, 13, -30, 12),
        (667, 14, -33, 16),
        (700, 15, -34, 21),
        (733, 16, -33, 24),
        (767, 17, -38, 28),
        (800, 18, -38, 31),
        (833, 19, -37, 32),
        (867, 20, -35, 32),
        (900, 21, -30, 32),
        (933, 22, -21, 30),
        (967, 23, -9, 30),
        (1000, 24, -2, 28),
        (1033, 25, 4, 24),
        (1067, 26, -2, 32),
        (1100, 27, -14, 36),
        (1133, 28, -32, 41),
        (1167, 29, -2, 47),
        (1200, 30, 7, 53),
        (1233, 31, 7, 58),
        (1267, 32, 7, 58),
        (1300, 33, 6, 60),
        (1333, 34, 6, 58),
        (1367, 35, 4, 49),
        (1400, 36, -2, 40),
        (1433, 37, -11, 33),
        (1467, 38, -18, 28),
        (1500, 39, -26, 26),
        (1533, 40, -33, 27),
        (1567, 41, -40, 30),
        (1600, 42, -46, 34),
        (1633, 43, -50, 38),
        (1667, 44, -52, 40),
        (1700, 45, -53, 41),
        (1733, 46, -50, 41),
        (None, 47, -44, 38),
    ]

    def __init__(self, screen, loadfunc) -> None:
        # Release point = the ball in his hand in sprite 28, so the ball
        # appears from the hand. That puts his release lower than the rest of
        # the roster, which he is: 5.2 ft on Statcast despite standing 6'7".
        super().__init__((screen.get_width() / 2) - 26,
                         (screen.get_height() / 3) + 172,
                         pygame.Vector2((screen.get_width() / 2) - 55, (screen.get_height() / 3) + 217),
                         screen,
                         'Jacob Misiorowski',
                         1100,
                         7.6,
                         command=0.76,
                         throws='R',
                         pitch_command={'FF': 0.80, 'FC': 0.78, 'SL': 0.70, 'CB': 0.70})
        self.load_img(loadfunc, 'assets/images/misiorowski/', 47)
        self.add_pitch_type(self.FF, "FF")
        self.add_pitch_type(self.FC, "FC")
        self.add_pitch_type(self.SL, "SL")
        self.add_pitch_type(self.CB, "CB")

    def draw_pitcher(self, start_time, current_time):
        elapsed = current_time - start_time
        for until_ms, frame, dx, dy in self.SPRITE_TIMELINE:
            if until_ms is None or elapsed <= until_ms:
                self.draw(self.screen, frame, dx, dy)
                return

    def FF(self, simulation_func):
        speed_mph = random.gauss(100.6, 1.0)
        pfx_x = random.gauss(11.2, 1.0)
        pfx_z = random.gauss(15.3, 1.0)
        target_x, target_y = self.get_pitch_target('FF')
        simulation_func(self.release_point, 'jacobmisiorowski', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FF')

    def FC(self, simulation_func):
        speed_mph = random.gauss(95.8, 1.0)
        pfx_x = random.gauss(-1.4, 0.8)
        pfx_z = random.gauss(7.2, 1.0)
        target_x, target_y = self.get_pitch_target('FC')
        simulation_func(self.release_point, 'jacobmisiorowski', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FC')

    def SL(self, simulation_func):
        speed_mph = random.gauss(91.9, 1.0)
        pfx_x = random.gauss(-3.5, 0.8)
        pfx_z = random.gauss(1.8, 1.0)
        target_x, target_y = self.get_pitch_target('SL')
        simulation_func(self.release_point, 'jacobmisiorowski', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SL')

    def CB(self, simulation_func):
        speed_mph = random.gauss(88.0, 1.0)
        pfx_x = random.gauss(-5.6, 1.0)
        pfx_z = random.gauss(-7.8, 1.0)
        target_x, target_y = self.get_pitch_target('CB')
        simulation_func(self.release_point, 'jacobmisiorowski', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CB')
