import random

import pygame

from .pitcher import Pitcher


class Degrom(Pitcher):
    """Jacob deGrom.

    Sprites were cut from a home-plate-view video by
    tools/make_pitcher_sprites.py, one for every frame of the clip
    (--frames all --timing video); the timeline and positions below are the
    ones it wrote to sprite_builds/degrom_full/draw_pitcher.txt, placed where
    the old hand-made set stood.
    """

    # (shown until this many ms after the pitch starts, sprite, xoffset,
    # yoffset); the last sprite, his finish, has None and stays up. One
    # sprite per video frame (~18 ms apart) at the speed of his real
    # delivery, so it moves like the video: the release sprite (68) comes up
    # at the 1180 ms windup as the ball appears at his hand, and the
    # follow-through plays out while the ball is on its way. The windup is
    # 1180 ms rather than the usual 1100 because his delivery, from the first
    # stir of his hands to release, takes that long.
    SPRITE_TIMELINE = [
        (10, 1, 0, 0),
        (23, 2, -4, 0),
        (39, 3, -4, 0),
        (55, 4, -5, 0),
        (72, 5, -6, 0),
        (92, 6, -7, 1),
        (110, 7, -8, 1),
        (128, 8, -9, 1),
        (147, 9, -11, 1),
        (169, 10, -12, 1),
        (186, 11, -13, 2),
        (205, 12, -13, 2),
        (225, 13, -13, 2),
        (245, 14, -13, 2),
        (266, 15, -14, 7),
        (289, 16, -14, 3),
        (313, 17, -15, 7),
        (335, 18, -15, 3),
        (358, 19, -15, 3),
        (378, 20, -15, 3),
        (398, 21, -16, 3),
        (417, 22, -16, 4),
        (436, 23, -17, 4),
        (453, 24, -17, 4),
        (470, 25, -17, 4),
        (488, 26, -18, 5),
        (506, 27, -18, 9),
        (522, 28, -18, 5),
        (538, 29, -18, 6),
        (554, 30, -18, 11),
        (572, 31, -19, 7),
        (588, 32, -21, 7),
        (605, 33, -23, 8),
        (623, 34, -25, 8),
        (641, 35, -27, 9),
        (655, 36, -29, 10),
        (673, 37, -30, 10),
        (689, 38, -31, 11),
        (708, 39, -32, 12),
        (723, 40, -32, 13),
        (741, 41, -32, 14),
        (757, 42, -32, 15),
        (774, 43, -32, 16),
        (790, 44, -31, 17),
        (808, 45, -33, 18),
        (825, 46, -35, 20),
        (842, 47, -38, 21),
        (859, 48, -39, 22),
        (876, 49, -41, 24),
        (891, 50, -40, 25),
        (909, 51, -36, 26),
        (926, 52, -32, 27),
        (942, 53, -27, 28),
        (958, 54, -21, 29),
        (977, 55, -16, 29),
        (994, 56, -8, 30),
        (1011, 57, 0, 30),
        (1027, 58, 3, 30),
        (1045, 59, 4, 31),
        (1059, 60, 6, 29),
        (1074, 61, 5, 28),
        (1089, 62, 5, 29),
        (1107, 63, 4, 36),
        (1124, 64, 0, 37),
        (1142, 65, -5, 39),
        (1160, 66, -5, 40),
        (1180, 67, -18, 30),
        (1195, 68, -18, 31),
        (1212, 69, -6, 45),
        (1230, 70, 0, 46),
        (1248, 71, -1, 46),
        (1263, 72, -2, 45),
        (1280, 73, -2, 44),
        (1298, 74, -3, 43),
        (1315, 75, -4, 43),
        (1330, 76, -6, 42),
        (1346, 77, -7, 42),
        (1365, 78, -8, 41),
        (1381, 79, -9, 41),
        (1399, 80, -14, 40),
        (1418, 81, -17, 39),
        (1438, 82, -21, 39),
        (1455, 83, -29, 37),
        (1475, 84, -31, 36),
        (1496, 85, -33, 35),
        (1517, 86, -34, 34),
        (1537, 87, -35, 33),
        (1560, 88, -36, 32),
        (1584, 89, -39, 30),
        (1604, 90, -40, 29),
        (1624, 91, -41, 29),
        (1643, 92, -43, 27),
        (1660, 93, -43, 26),
        (None, 94, -42, 26),
    ]

    def __init__(self, screen, loadfunc) -> None:
        # Release point = the tip of his throwing hand in sprite 68.
        super().__init__((screen.get_width() / 2) - 29,
                         (screen.get_height() / 3) + 176,
                         pygame.Vector2((screen.get_width() / 2) - 43, (screen.get_height() / 3) + 211),
                         screen,
                         'Jacob deGrom',
                         1180,
                         6.7,
                         command=0.82,
                         throws='R',
                         pitch_command={'FF': 0.90, 'SL': 0.84, 'CH': 0.72, 'CB': 0.70})
        self.load_img(loadfunc, 'assets/images/degrom/', 94)
        self.add_pitch_type(self.CB, "CB")
        self.add_pitch_type(self.FF, "FF")
        self.add_pitch_type(self.SL, "SL")
        self.add_pitch_type(self.CH, "CH")

    def draw_pitcher(self, start_time, current_time):
        elapsed = current_time - start_time
        for until_ms, frame, dx, dy in self.SPRITE_TIMELINE:
            if until_ms is None or elapsed <= until_ms:
                self.draw(self.screen, frame, dx, dy)
                return

    def CB(self, simulation_func):
        speed_mph = random.gauss(81.0, 1.0)
        pfx_x = random.gauss(-6.0, 1.0)
        pfx_z = random.gauss(-10.0, 1.0)
        target_x, target_y = self.get_pitch_target('CB')
        simulation_func(self.release_point, 'jacobdegrom', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CB')

    def FF(self, simulation_func):
        speed_mph = random.gauss(100.0, 1.0)
        pfx_x = random.gauss(8.0, 1.0)
        pfx_z = random.gauss(16.0, 1.0)
        target_x, target_y = self.get_pitch_target('FF')
        simulation_func(self.release_point, 'jacobdegrom', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FF')

    def SL(self, simulation_func):
        speed_mph = random.gauss(91.0, 1.0)
        pfx_x = random.gauss(-2.0, 0.5)
        pfx_z = random.gauss(1.0, 0.5)
        target_x, target_y = self.get_pitch_target('SL')
        simulation_func(self.release_point, 'jacobdegrom', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SL')

    def CH(self, simulation_func):
        speed_mph = random.gauss(89.0, 1.5)
        pfx_x = random.gauss(13.0, 1.0)
        pfx_z = random.gauss(8.0, 1.0)
        target_x, target_y = self.get_pitch_target('CH')
        simulation_func(self.release_point, 'jacobdegrom', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CH')
