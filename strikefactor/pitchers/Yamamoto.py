import random

import pygame

from .pitcher import Pitcher


class Yamamoto(Pitcher):
    """Yoshinobu Yamamoto.

    Sprites were cut from a home-plate-view slow-motion video by
    tools/make_pitcher_sprites.py (--frames all --timing video --slowmo 21
    --fps 60); the timeline and positions below are the ones it wrote to
    sprite_builds/yamamoto_full/draw_pitcher.txt, placed where the old
    hand-made set stood.
    """

    # (shown until this many ms after the pitch starts, sprite, xoffset,
    # yoffset); the last sprite, his finish in fielding position, has None
    # and stays up. One sprite per game frame (~17 ms apart) at the speed
    # of his real delivery, so it moves like the video: the release sprite
    # (95, ball at his fingertips) comes up at the 1550 ms windup as the ball
    # appears at his hand, and the follow-through plays out while the ball is
    # on its way. The windup is 1550 ms, the length of his real delivery from the
    # first drift of his hands out of the set to release.
    SPRITE_TIMELINE = [
        (1, 1, 0, 0),
        (16, 2, 0, 0),
        (33, 3, -1, 0),
        (49, 4, -1, 0),
        (66, 5, -1, 0),
        (82, 6, -1, 0),
        (98, 7, -1, 0),
        (114, 8, -2, 0),
        (131, 9, -2, 0),
        (147, 10, -2, 0),
        (164, 11, -2, 0),
        (182, 12, -3, 0),
        (199, 13, -3, 0),
        (216, 14, -2, 0),
        (233, 15, -2, 0),
        (250, 16, -4, 0),
        (267, 17, -4, 1),
        (284, 18, -4, 1),
        (301, 19, -3, 1),
        (317, 20, -4, 1),
        (334, 21, -5, 1),
        (351, 22, -5, 1),
        (368, 23, -5, 1),
        (384, 24, -5, 1),
        (401, 25, -4, 1),
        (417, 26, -5, 2),
        (434, 27, -4, 2),
        (450, 28, -5, 2),
        (467, 29, -5, 1),
        (484, 30, -4, 1),
        (500, 31, -4, 1),
        (517, 32, -4, 0),
        (533, 33, -3, 0),
        (550, 34, -3, 0),
        (566, 35, -2, 0),
        (583, 36, -2, 0),
        (600, 37, -1, 0),
        (617, 38, -1, 0),
        (634, 39, -2, 0),
        (650, 40, -3, 0),
        (667, 41, -4, -1),
        (683, 42, -5, -1),
        (700, 43, -6, -1),
        (716, 44, -7, -1),
        (734, 45, -9, -1),
        (750, 46, -10, -1),
        (766, 47, -12, -2),
        (783, 48, -14, -1),
        (799, 49, -15, -1),
        (816, 50, -16, -1),
        (833, 51, -17, -1),
        (850, 52, -18, -1),
        (866, 53, -18, -1),
        (883, 54, -18, 0),
        (899, 55, -17, 0),
        (915, 56, -17, 0),
        (931, 57, -18, 0),
        (948, 58, -20, 1),
        (965, 59, -23, 1),
        (982, 60, -24, 2),
        (999, 61, -26, 2),
        (1016, 62, -26, 2),
        (1032, 63, -27, 3),
        (1049, 64, -28, 4),
        (1065, 65, -28, 4),
        (1082, 66, -27, 5),
        (1099, 67, -27, 6),
        (1116, 68, -26, 6),
        (1133, 69, -25, 7),
        (1149, 70, -24, 8),
        (1165, 71, -23, 9),
        (1182, 72, -21, 10),
        (1198, 73, -19, 12),
        (1215, 74, -16, 14),
        (1232, 75, -13, 15),
        (1249, 76, -12, 17),
        (1266, 77, -12, 19),
        (1283, 78, -12, 21),
        (1300, 79, -11, 23),
        (1317, 80, -10, 25),
        (1333, 81, -8, 26),
        (1350, 82, -5, 27),
        (1367, 83, -4, 28),
        (1383, 84, -2, 29),
        (1400, 85, 1, 29),
        (1417, 86, 4, 29),
        (1433, 87, 5, 29),
        (1450, 88, 6, 28),
        (1467, 89, 6, 31),
        (1483, 90, 7, 31),
        (1500, 91, 6, 32),
        (1517, 92, -1, 36),
        (1533, 93, -2, 37),
        (1550, 94, -9, 33),
        (1567, 95, -12, 29),
        (1583, 96, 4, 41),
        (1600, 97, 4, 41),
        (1617, 98, 3, 40),
        (1634, 99, 1, 40),
        (1651, 100, 0, 39),
        (1668, 101, -1, 39),
        (1684, 102, -3, 39),
        (1701, 103, -5, 38),
        (1718, 104, -7, 38),
        (1734, 105, -10, 38),
        (1750, 106, -15, 38),
        (1767, 107, -19, 37),
        (1783, 108, -24, 37),
        (1800, 109, -28, 37),
        (1817, 110, -32, 36),
        (1834, 111, -36, 36),
        (1850, 112, -40, 36),
        (1866, 113, -43, 36),
        (1883, 114, -46, 35),
        (1900, 115, -48, 34),
        (1917, 116, -49, 35),
        (1934, 117, -51, 34),
        (1952, 118, -51, 33),
        (1967, 119, -50, 33),
        (1983, 120, -48, 33),
        (1999, 121, -46, 33),
        (2015, 122, -43, 33),
        (2031, 123, -39, 33),
        (2048, 124, -35, 33),
        (2065, 125, -30, 33),
        (2082, 126, -26, 34),
        (2099, 127, -21, 34),
        (2115, 128, -16, 35),
        (2132, 129, -12, 35),
        (2148, 130, -10, 36),
        (2165, 131, -10, 37),
        (2181, 132, -10, 38),
        (None, 133, -10, 38),
    ]

    def __init__(self, screen, loadfunc) -> None:
        # Release point = the ball at his fingertips in sprite 95.
        super().__init__((screen.get_width() / 2) - 30,
                         (screen.get_height() / 3) + 175,
                         pygame.Vector2((screen.get_width() / 2) - 36, (screen.get_height() / 3) + 210),
                         screen,
                         'Yoshinobu Yamamoto',
                         1550,
                         6.5,
                         command=0.75,
                         throws='R',
                         pitch_command={'FF': 0.82, 'SI': 0.78, 'FC': 0.76, 'CB': 0.72, 'FS': 0.64})
        self.load_img(loadfunc, 'assets/images/yamamoto/', 133)
        self.add_pitch_type(self.FB, "FF")
        self.add_pitch_type(self.FS, "FS")
        self.add_pitch_type(self.CB, "CB")
        self.add_pitch_type(self.FC, "FC")
        self.add_pitch_type(self.SI, "SI")

    def draw_pitcher(self, start_time, current_time):
        elapsed = current_time - start_time
        for until_ms, frame, dx, dy in self.SPRITE_TIMELINE:
            if until_ms is None or elapsed <= until_ms:
                self.draw(self.screen, frame, dx, dy)
                return

    def FB(self, simulation_func):
        speed_mph = random.gauss(96.0, 1.0)
        pfx_x = random.gauss(6.0, 1.0)
        pfx_z = random.gauss(14.0, 1.0)
        target_x, target_y = self.get_pitch_target('FF')
        simulation_func(self.release_point, 'Yamamoto', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FF')

    def FC(self, simulation_func):
        speed_mph = random.gauss(92.0, 1.0)
        pfx_x = random.gauss(-2.0, 0.5)
        pfx_z = random.gauss(5.0, 1.0)
        target_x, target_y = self.get_pitch_target('FC')
        simulation_func(self.release_point, 'Yamamoto', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FC')

    def SI(self, simulation_func):
        speed_mph = random.gauss(95.0, 1.0)
        pfx_x = random.gauss(8.0, 0.5)
        pfx_z = random.gauss(4.0, 1.0)
        target_x, target_y = self.get_pitch_target('SI')
        simulation_func(self.release_point, 'Yamamoto', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SI')

    def CB(self, simulation_func):
        speed_mph = random.gauss(77.0, 1.0)
        pfx_x = random.gauss(-5.0, 1.0)
        pfx_z = random.gauss(-12.0, 1.0)
        target_x, target_y = self.get_pitch_target('CB')
        simulation_func(self.release_point, 'Yamamoto', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CB')

    def FS(self, simulation_func):
        speed_mph = random.gauss(89.0, 1.0)
        pfx_x = random.gauss(10.0, 2.0)
        pfx_z = random.gauss(2.0, 1.0)
        target_x, target_y = self.get_pitch_target('FS')
        simulation_func(self.release_point, 'Yamamoto', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FS')
