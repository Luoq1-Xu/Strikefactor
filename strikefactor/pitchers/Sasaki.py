import random

import pygame

from .pitcher import Pitcher


class Sasaki(Pitcher):
    """Roki Sasaki.

    Sprites were cut from a home-plate-view video by
    tools/make_pitcher_sprites.py, one for every frame of the clip
    (--frames all --timing video); the timeline and positions below are the
    ones it wrote to sprite_builds/sasaki_full/draw_pitcher.txt, placed where
    the old hand-made set stood.
    """

    # (shown until this many ms after the pitch starts, sprite, xoffset,
    # yoffset); the last sprite, his finish, has None and stays up. One
    # sprite per video frame (~33 ms apart) at the speed of his real
    # delivery, so it moves like the video: the release sprite (55, ball in
    # hand) comes up at the 1760 ms windup as the ball appears at his hand,
    # and the follow-through plays out while the ball is on its way. The
    # windup is that long because his full windup is: 1.75 s from the first
    # move of his hands to release.
    SPRITE_TIMELINE = [
        (1, 1, 0, 0),
        (32, 2, 1, 0),
        (65, 3, 1, 0),
        (98, 4, 1, 0),
        (130, 5, 2, -1),
        (162, 6, 3, -1),
        (193, 7, 1, -2),
        (225, 8, -1, -2),
        (257, 9, -5, -3),
        (292, 10, -12, -3),
        (327, 11, -17, -4),
        (362, 12, -24, -4),
        (397, 13, -31, -4),
        (432, 14, -35, -4),
        (463, 15, -35, -4),
        (495, 16, -35, -4),
        (527, 17, -33, -4),
        (558, 18, -31, -3),
        (590, 19, -29, -3),
        (625, 20, -26, -2),
        (660, 21, -23, -2),
        (695, 22, -20, -1),
        (730, 23, -15, -1),
        (765, 24, -8, -1),
        (800, 25, 0, 0),
        (832, 26, 6, 0),
        (863, 27, 7, 0),
        (895, 28, 7, 0),
        (927, 29, 7, 0),
        (958, 30, 6, 0),
        (993, 31, 6, 1),
        (1028, 32, 5, 1),
        (1063, 33, 1, 2),
        (1098, 34, -4, 2),
        (1132, 35, -8, 3),
        (1167, 36, -9, 5),
        (1198, 37, -10, 7),
        (1230, 38, -14, 8),
        (1262, 39, -18, 11),
        (1293, 40, -22, 13),
        (1323, 41, -24, 15),
        (1357, 42, -25, 17),
        (1392, 43, -22, 19),
        (1427, 44, -21, 20),
        (1462, 45, -11, 22),
        (1497, 46, -17, 23),
        (1530, 47, -13, 24),
        (1562, 48, -8, 24),
        (1593, 49, -2, 24),
        (1625, 50, 17, 24),
        (1657, 51, 17, 24),
        (1690, 52, 17, 21),
        (1725, 53, 10, 22),
        (1760, 54, -5, 13),
        (1795, 55, -6, 10),
        (1830, 56, 12, 27),
        (1865, 57, 8, 24),
        (1898, 58, 6, 23),
        (1933, 59, 0, 22),
        (1965, 60, -6, 22),
        (1997, 61, -10, 22),
        (2030, 62, -16, 21),
        (2063, 63, -21, 21),
        (2095, 64, -25, 20),
        (2130, 65, -31, 19),
        (2165, 66, -32, 18),
        (2198, 67, -32, 16),
        (2232, 68, -32, 15),
        (2265, 69, -30, 15),
        (2298, 70, -27, 13),
        (None, 71, -22, 13),
    ]

    def __init__(self, screen, loadfunc) -> None:
        # Release point = the ball in his hand in sprite 55.
        super().__init__((screen.get_width() / 2) - 30,
                         (screen.get_height() / 3) + 180,
                         pygame.Vector2((screen.get_width() / 2) - 30, (screen.get_height() / 3) + 199),
                         screen,
                         'Roki Sasaki',
                         1760,
                         7.1,
                         command=0.60,
                         throws='R',
                         pitch_command={'FF': 0.72, 'SL': 0.55, 'FS': 0.52})
        self.load_img(loadfunc, 'assets/images/sasaki/', 71)
        self.add_pitch_type(self.FF, "FF")
        self.add_pitch_type(self.FS, "FS")
        self.add_pitch_type(self.SL, "SL")

    def draw_pitcher(self, start_time, current_time):
        elapsed = current_time - start_time
        for until_ms, frame, dx, dy in self.SPRITE_TIMELINE:
            if until_ms is None or elapsed <= until_ms:
                self.draw(self.screen, frame, dx, dy)
                return

    def FF(self, simulation_func):
        speed_mph = random.gauss(97.8, 0.8)
        pfx_x = random.gauss(7.0, 1.0)
        pfx_z = random.gauss(16.1, 1.0)
        target_x, target_y = self.get_pitch_target('FF')
        simulation_func(self.release_point, 'rokisasaki', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FF')

    def FS(self, simulation_func):
        # Single splitter, merged from the old FS/FO pair — they were the same
        # real pitch with near-identical shapes, which split usage two ways and
        # looked identical out of the hand. Sits at the harder end of the pair
        # with slightly tighter break.
        speed_mph = random.gauss(90.2, 1.0)
        pfx_x = random.gauss(8.0, 1.1)
        pfx_z = random.gauss(1.2, 1.0)
        target_x, target_y = self.get_pitch_target('FS')
        simulation_func(self.release_point, 'rokisasaki', speed_mph, pfx_x, pfx_z, target_x, target_y, 'FS')

    def SL(self, simulation_func):
        speed_mph = random.gauss(86.6, 1.0)
        pfx_x = random.gauss(-1.0, 1.0)
        pfx_z = random.gauss(-2.0, 1.0)
        target_x, target_y = self.get_pitch_target('SL')
        simulation_func(self.release_point, 'rokisasaki', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SL')
