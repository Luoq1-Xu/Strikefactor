import random

import pygame

from .pitcher import Pitcher


class Mcclanahan(Pitcher):
    """Shane McClanahan.

    Sprites were cut from a home-plate-view video by
    tools/make_pitcher_sprites.py, one for every frame of the clip
    (--frames all --timing video); the timeline and positions below are the
    ones it wrote to sprite_builds/mcclanahan_full/draw_pitcher.txt, placed
    where the old set stood.
    """

    # (shown until this many ms after the pitch starts, sprite, xoffset,
    # yoffset); the last sprite, his finish, has None and stays up. One
    # sprite per video frame (~33 ms apart) at the speed of his real
    # delivery, so it moves like the video: the release sprite (49, ball at
    # his fingertips) comes up at the 1600 ms windup as the ball appears at
    # his hand, and the follow-through plays out while the ball is on its way.
    # The windup is 1600 ms because his delivery is: about 1.6 s from the
    # first step of his windup, through the leg lift he holds at the top, to
    # release.
    SPRITE_TIMELINE = [
        (37, 1, 0, 0),
        (68, 2, -2, 1),
        (100, 3, 0, 0),
        (132, 4, 3, 0),
        (166, 5, 5, 0),
        (200, 6, 5, 0),
        (234, 7, 5, 0),
        (267, 8, 5, 0),
        (300, 9, 5, 0),
        (334, 10, 5, 0),
        (369, 11, 5, 0),
        (401, 12, 5, 0),
        (434, 13, 5, 0),
        (467, 14, 5, 0),
        (499, 15, 4, 0),
        (532, 16, 4, 0),
        (566, 17, 4, 0),
        (600, 18, 4, 0),
        (636, 19, 4, 1),
        (669, 20, 4, 1),
        (701, 21, 4, 1),
        (735, 22, 4, 1),
        (767, 23, 4, 1),
        (799, 24, 4, 1),
        (833, 25, 5, 1),
        (865, 26, 5, 1),
        (898, 27, 6, 1),
        (933, 28, 6, 1),
        (968, 29, 7, 2),
        (1000, 30, 7, 3),
        (1034, 31, 7, 4),
        (1067, 32, 7, 6),
        (1101, 33, 7, 8),
        (1134, 34, 7, 11),
        (1167, 35, 6, 14),
        (1200, 36, 6, 17),
        (1234, 37, 6, 20),
        (1265, 38, 6, 20),
        (1298, 39, 6, 17),
        (1332, 40, 7, 17),
        (1366, 41, 4, 19),
        (1399, 42, 2, 22),
        (1432, 43, -1, 21),
        (1466, 44, -4, 20),
        (1499, 45, -3, 21),
        (1532, 46, -5, 21),
        (1567, 47, -11, 18),
        (1600, 48, -12, 25),
        (1633, 49, -10, 21),
        (1668, 50, -9, 30),
        (1703, 51, -10, 32),
        (1735, 52, -17, 31),
        (1772, 53, -23, 31),
        (1805, 54, -15, 31),
        (1838, 55, -17, 30),
        (1869, 56, -17, 29),
        (1900, 57, -18, 28),
        (1931, 58, -19, 26),
        (1965, 59, -19, 24),
        (1999, 60, -19, 22),
        (None, 61, -19, 21),
    ]

    def __init__(self, screen, loadfunc) -> None:
        # Release point = the tip of his throwing hand in sprite 49.
        super().__init__((screen.get_width() / 2) - 28,
                         (screen.get_height() / 3) + 175,
                         pygame.Vector2((screen.get_width() / 2) + 15, (screen.get_height() / 3) + 201),
                         screen,
                         'Shane Mcclanahan',
                         1600,
                         7.0,
                         command=0.72,
                         throws='L',
                         pitch_command={'FF': 0.78, 'CH': 0.72, 'SL': 0.68, 'CB': 0.62})
        self.load_img(loadfunc, 'assets/images/mcclanahan/', 61)
        self.add_pitch_type(self.CB, "CB")
        self.add_pitch_type(self.SL, "SL")
        self.add_pitch_type(self.CH, "CH")
        self.add_pitch_type(self.FF, "FF")

    def draw_pitcher(self, start_time, current_time):
        elapsed = current_time - start_time
        for until_ms, frame, dx, dy in self.SPRITE_TIMELINE:
            if until_ms is None or elapsed <= until_ms:
                self.draw(self.screen, frame, dx, dy)
                return

    def FF(self, simulation_func):
        speed_mph = random.gauss(97.0, 0.5)
        pfx_x = random.gauss(-12.0, 1.0)
        pfx_z = random.gauss(16.0, 1.0)
        target_x, target_y = self.get_pitch_target('FF')
        simulation_func(self.release_point, 'shanemcclanahan', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FF')

    def SL(self, simulation_func):
        speed_mph = random.gauss(89.0, 1.0)
        pfx_x = random.gauss(3.0, 0.5)
        pfx_z = random.gauss(0.0, 0.5)
        target_x, target_y = self.get_pitch_target('SL')
        simulation_func(self.release_point, 'shanemcclanahan', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SL')

    def CB(self, simulation_func):
        speed_mph = random.gauss(84.0, 1.0)
        pfx_x = random.gauss(6.0, 1.0)
        pfx_z = random.gauss(-12.0, 1.0)
        target_x, target_y = self.get_pitch_target('CB')
        simulation_func(self.release_point, 'shanemcclanahan', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CB')

    def CH(self, simulation_func):
        speed_mph = random.gauss(87.0, 0.5)
        pfx_x = random.gauss(-16.0, 1.0)
        pfx_z = random.gauss(8.0, 1.0)
        target_x, target_y = self.get_pitch_target('CH')
        simulation_func(self.release_point, 'shanemcclanahan', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CH')
