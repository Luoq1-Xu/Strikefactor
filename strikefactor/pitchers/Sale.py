import random

import pygame

from .pitcher import Pitcher


class Sale(Pitcher):
    """Chris Sale.

    Sprites were cut from a bullpen video, shot from the stands about
    20 deg off the line to the plate, by tools/make_pitcher_sprites.py,
    one for every frame of the clip (--frames all --timing video); the
    timeline and positions below are the ones it wrote to
    sprite_builds/sale_full/draw_pitcher.txt, placed where the old set stood.
    """

    # (shown until this many ms after the pitch starts, sprite, xoffset,
    # yoffset); the last sprite, his finish, has None and stays up. One
    # sprite per video frame (~17 ms apart) at the speed of his real
    # delivery, so it moves like the video: the release sprite (72, ball at
    # his fingertips) comes up at the 1250 ms windup as the ball appears at
    # his hand, and the follow-through plays out while the ball is on its way.
    # The windup is 1250 ms because his delivery is: about 1.25 s from his
    # first move out of the set to release. He finishes upright, facing the
    # plate.
    SPRITE_TIMELINE = [
        (25, 1, 0, 0),
        (42, 2, 1, 1),
        (58, 3, 1, 1),
        (75, 4, 1, 1),
        (92, 5, 1, 1),
        (108, 6, 2, 1),
        (127, 7, 2, 1),
        (145, 8, 2, 1),
        (163, 9, 2, 1),
        (182, 10, 2, 1),
        (200, 11, 1, 1),
        (217, 12, 1, 2),
        (233, 13, 1, 1),
        (250, 14, 1, 2),
        (267, 15, 1, 2),
        (283, 16, 2, 2),
        (300, 17, 1, 2),
        (318, 18, 1, 2),
        (337, 19, 0, 2),
        (355, 20, 0, 3),
        (373, 21, 0, 3),
        (392, 22, 1, 3),
        (408, 23, 1, 3),
        (427, 24, 1, 3),
        (445, 25, 0, 3),
        (463, 26, 0, 3),
        (482, 27, 0, 4),
        (500, 28, 0, 4),
        (517, 29, 0, 4),
        (533, 30, 0, 4),
        (550, 31, 0, 5),
        (567, 32, 0, 6),
        (583, 33, 1, 7),
        (600, 34, 0, 8),
        (617, 35, 0, 8),
        (633, 36, 0, 9),
        (650, 37, 1, 10),
        (667, 38, 1, 11),
        (683, 39, 1, 12),
        (702, 40, 1, 13),
        (720, 41, 1, 14),
        (738, 42, 1, 15),
        (757, 43, 1, 17),
        (777, 44, 1, 18),
        (795, 45, 1, 19),
        (813, 46, 1, 20),
        (832, 47, 1, 21),
        (850, 48, 1, 21),
        (867, 49, 0, 23),
        (883, 50, -5, 24),
        (900, 51, -9, 26),
        (917, 52, -12, 26),
        (933, 53, -14, 26),
        (950, 54, -14, 27),
        (967, 55, -15, 28),
        (985, 56, -15, 29),
        (1003, 57, -13, 30),
        (1022, 58, -11, 31),
        (1040, 59, -3, 31),
        (1058, 60, -2, 31),
        (1075, 61, -3, 31),
        (1092, 62, -3, 31),
        (1108, 63, -4, 31),
        (1125, 64, -4, 30),
        (1142, 65, -5, 29),
        (1160, 66, -7, 27),
        (1178, 67, -11, 28),
        (1197, 68, -12, 30),
        (1215, 69, -12, 30),
        (1233, 70, -11, 30),
        (1250, 71, -10, 30),
        (1267, 72, -10, 31),
        (1283, 73, -8, 31),
        (1300, 74, -9, 32),
        (1317, 75, -9, 32),
        (1333, 76, -10, 32),
        (1350, 77, -10, 32),
        (1367, 78, -11, 32),
        (1385, 79, -12, 32),
        (1403, 80, -19, 32),
        (1422, 81, -25, 32),
        (1440, 82, -30, 32),
        (1458, 83, -31, 32),
        (1475, 84, -30, 32),
        (1492, 85, -29, 33),
        (1510, 86, -27, 32),
        (1528, 87, -25, 31),
        (1547, 88, -23, 31),
        (1565, 89, -21, 30),
        (1583, 90, -18, 30),
        (1600, 91, -18, 30),
        (1617, 92, -17, 30),
        (1633, 93, -17, 29),
        (1650, 94, -18, 28),
        (1667, 95, -18, 28),
        (1683, 96, -17, 27),
        (1700, 97, -17, 26),
        (1717, 98, -13, 26),
        (1733, 99, -17, 26),
        (1752, 100, -16, 25),
        (1770, 101, -15, 24),
        (1788, 102, -14, 24),
        (1807, 103, -13, 22),
        (1825, 104, -13, 21),
        (1842, 105, -14, 21),
        (1858, 106, -14, 20),
        (1875, 107, -15, 20),
        (1892, 108, -15, 19),
        (1908, 109, -14, 19),
        (1925, 110, -15, 18),
        (1942, 111, -15, 18),
        (1960, 112, -16, 17),
        (1978, 113, -17, 17),
        (1997, 114, -18, 16),
        (2015, 115, -19, 16),
        (2033, 116, -19, 15),
        (2050, 117, -20, 15),
        (2067, 118, -20, 14),
        (2085, 119, -20, 14),
        (2103, 120, -20, 13),
        (2122, 121, -19, 13),
        (2140, 122, -19, 12),
        (2158, 123, -19, 11),
        (2175, 124, -18, 11),
        (2192, 125, -18, 10),
        (2208, 126, -17, 10),
        (2225, 127, -16, 10),
        (2242, 128, -16, 9),
        (2258, 129, -14, 9),
        (2275, 130, -13, 8),
        (2292, 131, -12, 8),
        (2310, 132, -11, 8),
        (2328, 133, -9, 8),
        (2347, 134, -7, 8),
        (2365, 135, -8, 7),
        (2383, 136, -7, 7),
        (2400, 137, -8, 7),
        (2417, 138, -7, 7),
        (2433, 139, -8, 7),
        (2450, 140, -7, 7),
        (2467, 141, -7, 7),
        (2483, 142, -8, 7),
        (2500, 143, -8, 6),
        (2518, 144, -8, 6),
        (2538, 145, -8, 6),
        (2558, 146, -8, 6),
        (None, 147, -9, 6),
    ]

    def __init__(self, screen, loadfunc) -> None:
        # Release point = the tip of his throwing hand in sprite 72.
        super().__init__((screen.get_width() / 2) - 40,
                         (screen.get_height() / 3) + 182,
                         pygame.Vector2((screen.get_width() / 2) + 34, (screen.get_height() / 3) + 224),
                         screen,
                         'Chris Sale',
                         1250,
                         6.7,
                         command=0.80,
                         throws='L',
                         pitch_command={'FF': 0.84, 'SI': 0.82, 'SL': 0.78, 'CH': 0.70})
        self.load_img(loadfunc, 'assets/images/sale/', 147)
        self.add_pitch_type(self.FF, 'FF')
        self.add_pitch_type(self.SL, 'SL')
        self.add_pitch_type(self.CH, 'CH')
        self.add_pitch_type(self.SI, 'SI')

    def draw_pitcher(self, start_time, current_time):
        elapsed = current_time - start_time
        for until_ms, frame, dx, dy in self.SPRITE_TIMELINE:
            if until_ms is None or elapsed <= until_ms:
                self.draw(self.screen, frame, dx, dy)
                return

    def SL(self, simulation_func):
        speed_mph = random.gauss(79.4, 1.0)
        pfx_x = random.gauss(15.0, 1.0)
        pfx_z = random.gauss(0.0, 0.5)
        target_x, target_y = self.get_pitch_target('SL')
        simulation_func(self.release_point, 'chrissale', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SL')

    def FF(self, simulation_func):
        speed_mph = random.gauss(96.0, 0.25)
        pfx_x = random.gauss(-9.0, 1.0)
        pfx_z = random.gauss(15.0, 1.0)
        target_x, target_y = self.get_pitch_target('FF')
        simulation_func(self.release_point, 'chrissale', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FF')

    def SI(self, simulation_func):
        speed_mph = random.gauss(95.4, 0.25)
        pfx_x = random.gauss(-8.0, 1.0)
        pfx_z = random.gauss(5.0, 1.0)
        target_x, target_y = self.get_pitch_target('SI')
        simulation_func(self.release_point, 'chrissale', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SI')

    def CH(self, simulation_func):
        speed_mph = random.gauss(88.2, 0.50)
        pfx_x = random.gauss(-18.0, 1.0)
        pfx_z = random.gauss(8.0, 1.0)
        target_x, target_y = self.get_pitch_target('CH')
        simulation_func(self.release_point, 'chrissale', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CH')
