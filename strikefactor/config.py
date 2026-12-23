import os

# Paths
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# Display
SCREEN_WIDTH = 1280
SCREEN_HEIGHT = 720

# Strike zone heights, in feet above the ground: MLB's ABS zone (2026), from
# 27% to 53.5% of the batter's height, here for Mike Trout (6 ft 2 in). The
# reference video (MLB The Show) puts the zone this low on him; the old
# 1.5-3.5 ft zone reached 0.2 ft higher up his chest.
BATTER_HEIGHT_FT = 74 / 12
ZONE_BOTTOM_FT = round(0.27 * BATTER_HEIGHT_FT, 2)   # 1.67
ZONE_TOP_FT = round(0.535 * BATTER_HEIGHT_FT, 2)     # 3.30

# Height on screen at the plate: the umpire camera is at 2.5 ft, shown at
# y = 485, 75 px to the foot (utils.pitch_physics.DEFAULT_CAMERA).
_ZONE_TOP_PX = round(485 - (ZONE_TOP_FT - 2.5) * 75)        # 425
_ZONE_BOTTOM_PX = round(485 - (ZONE_BOTTOM_FT - 2.5) * 75)  # 547
_ZONE_HEIGHT_PX = _ZONE_BOTTOM_PX - _ZONE_TOP_PX

# ABS (Automated Ball-Strike) challenge system
# (center_x, center_y, width, height) in screen pixels: 2.5 px above the
# gameplay zone's centre, as it has always been.
ABS_ZONE = (630, (_ZONE_TOP_PX + _ZONE_BOTTOM_PX) / 2 - 2.5, 130, _ZONE_HEIGHT_PX)
ABS_BALL_RADIUS = 11
ABS_PINK = (233, 30, 99)
ABS_GREEN = (75, 227, 148)
CHALLENGES_PER_SIDE = 2
CHALLENGE_WINDOW_MS = 1800

# Gameplay strike zone (screen pixels) — single source for the zone geometry
# shared by the pitcher AI and the batter profile. NOTE: ABS_ZONE above uses a
# center_y 2.5 px higher for ABS truth calibration and is intentionally distinct
# from this gameplay zone.
STRIKEZONE_RECT = (565, _ZONE_TOP_PX, 130, _ZONE_HEIGHT_PX)  # (left, top, width, height)
ZONE_LEFT = 565
ZONE_RIGHT = 695
ZONE_TOP = _ZONE_TOP_PX
ZONE_BOTTOM = _ZONE_BOTTOM_PX
ZONE_CENTER_X = 630
ZONE_CENTER_Y = (_ZONE_TOP_PX + _ZONE_BOTTOM_PX) / 2

# Canonical pitcher roster (internal keys). Single source of truth for the
# pitchers available across GameDay / Sandbox / random scenarios.
ALL_PITCHERS = ['sale', 'degrom', 'yamamoto', 'sasaki', 'mcclanahan', 'misiorowski', 'ashby']

def get_path(orig_path):
    """A read-only resource shipped inside the package (assets, seed AIs,
    pitch tables). Anything the game *writes* belongs in the player's data
    directory instead — see `strikefactor.paths`.

    Package-relative, which also resolves inside a PyInstaller bundle: the
    package is unpacked under `sys._MEIPASS` with this file in it.
    """
    return os.path.join(SCRIPT_DIR, orig_path)
