import random

import pygame

from .pitcher import Pitcher


class Ashby(Pitcher):
    """Aaron Ashby. Arsenal, velocity and movement from his 2026 regular
    season: sinker 52%, curveball 22%, slider 13%, changeup 12%. His 2%
    four-seamer is left out.

    Sprites were cut from a bullpen video, shot about 20 deg off the line to
    the plate, by tools/make_pitcher_sprites.py, one for every frame of the
    clip (--frames all --timing video), then repaired by hand on six
    background colours (docs/pitcher-sprite-cleanup.txt). Running the tool
    on the clip again would overwrite those repairs.
    """

    # (shown until this many ms after the pitch starts, sprite, xoffset,
    # yoffset); the last sprite, his finish, has None and stays up. One
    # sprite per video frame (~17 ms apart) at the speed of his real
    # delivery. Sprite 90 comes up at the 1550 ms windup: its hand is empty,
    # so the live ball is the only one on screen, and the follow-through
    # plays out while the ball is on its way. The windup is 1550 ms because
    # his delivery is: about 1.55 s from his first move to release.
    SPRITE_TIMELINE = [
        (20, 1, 0, 0),
        (37, 2, 0, 0),
        (53, 3, 0, 0),
        (70, 4, 0, 0),
        (87, 5, 0, 0),
        (105, 6, 0, 0),
        (123, 7, 0, 0),
        (142, 8, -1, -1),
        (160, 9, -1, 0),
        (178, 10, -1, 0),
        (195, 11, -1, 0),
        (212, 12, -1, 0),
        (228, 13, -2, 0),
        (245, 14, -2, 0),
        (262, 15, -3, 0),
        (280, 16, -3, 0),
        (298, 17, -3, 0),
        (317, 18, -3, 0),
        (335, 19, -3, 0),
        (353, 20, -3, 0),
        (370, 21, -4, 0),
        (387, 22, -4, 0),
        (403, 23, -4, 0),
        (420, 24, -4, 0),
        (437, 25, -4, -1),
        (453, 26, -4, -1),
        (472, 27, -4, -1),
        (490, 28, -4, -1),
        (508, 29, -4, -1),
        (525, 30, -3, -1),
        (543, 31, -3, -1),
        (560, 32, -3, -1),
        (577, 33, -3, -1),
        (593, 34, -3, -1),
        (612, 35, -3, -1),
        (628, 36, -3, -1),
        (645, 37, -3, -1),
        (662, 38, -3, -1),
        (678, 39, -3, -1),
        (693, 40, -3, -1),
        (712, 41, -3, 0),
        (730, 42, -4, 0),
        (748, 43, -4, 0),
        (767, 44, -4, 1),
        (787, 45, -5, 1),
        (803, 46, -5, 2),
        (820, 47, -5, 3),
        (837, 48, -5, 3),
        (853, 49, -5, 4),
        (870, 50, -5, 5),
        (887, 51, -5, 5),
        (905, 52, -5, 6),
        (923, 53, -5, 7),
        (942, 54, -5, 8),
        (960, 55, -5, 9),
        (978, 56, -5, 10),
        (995, 57, -5, 11),
        (1012, 58, -5, 12),
        (1028, 59, -5, 13),
        (1045, 60, -5, 14),
        (1062, 61, -5, 15),
        (1080, 62, -5, 15),
        (1098, 63, -5, 16),
        (1117, 64, -6, 17),
        (1135, 65, -6, 19),
        (1153, 66, -6, 20),
        (1170, 67, -6, 21),
        (1187, 68, -6, 22),
        (1203, 69, -6, 22),
        (1220, 70, -7, 22),
        (1237, 71, -9, 23),
        (1253, 72, -10, 24),
        (1270, 73, -11, 24),
        (1287, 74, -11, 24),
        (1303, 75, -11, 24),
        (1320, 76, -12, 24),
        (1338, 77, -13, 23),
        (1357, 78, -13, 23),
        (1375, 79, -14, 22),
        (1393, 80, -15, 22),
        (1412, 81, -16, 21),
        (1428, 82, -16, 21),
        (1445, 83, -18, 22),
        (1462, 84, -20, 23),
        (1478, 85, -22, 24),
        (1495, 86, -22, 26),
        (1513, 87, -22, 28),
        (1532, 88, -22, 22),
        (1550, 89, -25, 12),
        (1568, 90, -28, 13),
        (1587, 91, -30, 25),
        (1603, 92, -30, 37),
        (1620, 93, -31, 37),
        (1637, 94, -32, 36),
        (1653, 95, -33, 35),
        (1670, 96, -33, 34),
        (1687, 97, -34, 33),
        (1703, 98, -34, 32),
        (1720, 99, -34, 32),
        (1737, 100, -33, 32),
        (1753, 101, -33, 32),
        (1772, 102, -33, 33),
        (1790, 103, -33, 33),
        (1808, 104, -34, 34),
        (1827, 105, -35, 34),
        (1845, 106, -35, 34),
        (1862, 107, -34, 34),
        (1878, 108, -34, 34),
        (1895, 109, -34, 33),
        (1912, 110, -34, 33),
        (1930, 111, -34, 33),
        (1948, 112, -34, 32),
        (1967, 113, -34, 32),
        (1985, 114, -34, 31),
        (2003, 115, -34, 30),
        (2020, 116, -34, 30),
        (2037, 117, -34, 30),
        (2053, 118, -34, 29),
        (2070, 119, -34, 29),
        (2087, 120, -34, 28),
        (2103, 121, -34, 28),
        (2120, 122, -34, 28),
        (2137, 123, -33, 27),
        (2155, 124, -33, 27),
        (2173, 125, -33, 26),
        (2192, 126, -33, 25),
        (2210, 127, -32, 25),
        (2228, 128, -32, 24),
        (2245, 129, -33, 23),
        (2262, 130, -35, 22),
        (2278, 131, -36, 22),
        (2295, 132, -37, 21),
        (2312, 133, -38, 20),
        (2328, 134, -39, 19),
        (2345, 135, -39, 18),
        (2362, 136, -39, 18),
        (2378, 137, -39, 17),
        (2395, 138, -40, 16),
        (2413, 139, -39, 16),
        (2432, 140, -39, 15),
        (2450, 141, -38, 14),
        (2468, 142, -36, 13),
        (2487, 143, -35, 13),
        (2503, 144, -34, 12),
        (None, 145, -33, 12),
    ]

    def __init__(self, screen, loadfunc) -> None:
        # Release point = the fingertips of his throwing hand in sprite 90.
        super().__init__((screen.get_width() / 2) - 27,
                         (screen.get_height() / 3) + 172,
                         pygame.Vector2((screen.get_width() / 2) + 2, (screen.get_height() / 3) + 187),
                         screen,
                         'Aaron Ashby',
                         1550,
                         5.5,
                         # Below average: he walked 10.7% of the batters he
                         # faced, a higher rate than about 80% of the league.
                         command=0.68,
                         throws='L',
                         pitch_command={'SI': 0.70, 'CB': 0.68, 'SL': 0.66, 'CH': 0.64})
        self.load_img(loadfunc, 'assets/images/ashby/', 145)
        self.add_pitch_type(self.SI, "SI")
        self.add_pitch_type(self.CB, "CB")
        self.add_pitch_type(self.SL, "SL")
        self.add_pitch_type(self.CH, "CH")

    def draw_pitcher(self, start_time, current_time):
        elapsed = current_time - start_time
        for until_ms, frame, dx, dy in self.SPRITE_TIMELINE:
            if until_ms is None or elapsed <= until_ms:
                self.draw(self.screen, frame, dx, dy)
                return

    def SI(self, simulation_func):
        speed_mph = random.gauss(97.7, 1.0)
        pfx_x = random.gauss(-13.8, 1.0)
        pfx_z = random.gauss(8.3, 1.0)
        target_x, target_y = self.get_pitch_target('SI')
        simulation_func(self.release_point, 'aaronashby', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SI')

    def CB(self, simulation_func):
        speed_mph = random.gauss(83.7, 1.0)
        pfx_x = random.gauss(7.0, 1.0)
        pfx_z = random.gauss(-17.2, 1.0)
        target_x, target_y = self.get_pitch_target('CB')
        simulation_func(self.release_point, 'aaronashby', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CB')

    def SL(self, simulation_func):
        speed_mph = random.gauss(85.1, 1.0)
        pfx_x = random.gauss(8.9, 1.0)
        pfx_z = random.gauss(-6.5, 1.0)
        target_x, target_y = self.get_pitch_target('SL')
        simulation_func(self.release_point, 'aaronashby', speed_mph, pfx_x, pfx_z, target_x, target_y, 'SL')

    def CH(self, simulation_func):
        speed_mph = random.gauss(91.9, 1.0)
        pfx_x = random.gauss(-13.3, 1.0)
        pfx_z = random.gauss(4.0, 1.0)
        target_x, target_y = self.get_pitch_target('CH')
        simulation_func(self.release_point, 'aaronashby', speed_mph, pfx_x, pfx_z, target_x, target_y, 'CH')
