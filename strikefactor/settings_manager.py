import json
import os
from enum import Enum

from strikefactor import paths
from strikefactor.utils.io import atomic_write_json


class DifficultyLevel(Enum):
    ROOKIE = "rookie"
    AMATEUR = "amateur"
    PROFESSIONAL = "professional"
    ALL_STAR = "all_star"
    HALL_OF_FAME = "hall_of_fame"

# Define difficulty multipliers that affect game mechanics.
#
# `aim_assist` is the fraction of the player's aim error that the
# in-swing adjustment removes before the bat is built — a hitter reads
# the ball late and adjusts the barrel's plane on the way to it, so the
# bat does not end up exactly where they set out to put it. Converted in
# `bat_contact.aim_at_pitch`, which caps the correction at
# `MAX_ASSIST_FT` so a genuinely bad guess still misses. Unlike the
# window and zone multipliers it moves the *bat* rather than widening
# its tolerance, so it lifts contact quality as well as hit-or-miss.
#
# **It is the only dial on this table that produces balls in play**, and that
# is worth stating because the table reads as though `contact_zone_size` were
# the headline. Swept alone at AMATEUR over a player model fitted to recorded
# play (aim scatter 0.75 ft/axis, timing N(+19, 48) ms):
#
#   contact_zone_size 0.7 -> 2.5   fair 24.4% -> 25.0%   (whiff 34% -> 17%,
#                                                         foul 42% -> 58%)
#   aim_assist        0.20 -> 0.95 fair  8.3% -> 39.0%
#
# A 3.6x change in the bat's tolerance moves balls in play by 0.6 points and
# converts whiffs into fouls one for one — a marginal contact admitted by a
# wider tolerance has a large `vertical_offset_ft` by construction, so it lands
# under the foul threshold. Only moving the bat can raise quality.
#
# The easy end was raised off that measurement: AMATEUR 0.65 -> 0.80 lands the
# default at whiff 27% / foul 34% / fair 38% against MLB's 24/38/38, and drops
# fouls by 11 points while barely moving whiffs. The response saturates around
# 0.85-0.90, which is why ROOKIE only goes to 0.90 and why it already played
# well on pitches in the zone. PROFESSIONAL and up are untouched, so the notch
# from AMATEUR to PROFESSIONAL is now the steepest on the ladder (fair 38% ->
# 15%); closing that is a separate decision about the hard end.
#
# **AMATEUR went 0.80 -> 0.88 with the square bat**, and the reason is the
# ball, not the difficulty. The launch angle comes off a real bat-ball
# collision now, which turns an inch of bat position into about 30 degrees of
# launch where the fitted model gave 18. At 0.80 the swings that stayed fair
# were spread across the bat widely enough to read as 59% grounders and 16%
# line drives. Squarer contact is the only thing that fixes that, and this is
# the dial that makes contact squarer; `bat_contact.FOUL_QUALITY_THRESHOLD`
# rose with it so the fair rate holds. Measured the same way before and
# after (`tools/calibrate_contact.py`): whiff / foul / fair 30.0 / 32.1 / 37.9
# against 30.4 / 30.6 / 39.1.
#
# The rest of the ladder was left alone and got harder with the threshold:
# fair 57.8 / 12.4 / 7.1 / 4.2% at ROOKIE / PROFESSIONAL / ALL_STAR /
# HALL_OF_FAME became 54.0 / 8.5 / 5.1 / 3.2%. ROOKIE cannot be bought back
# here — its response to this dial is saturated — and the hard end is the
# same separate decision it was, with a steeper notch (39% -> 8.5%).
DIFFICULTY_MULTIPLIERS = {
    DifficultyLevel.ROOKIE: {
        "aim_assist": 0.90,                # Reads the ball best
        "contact_timing_window": 1.5,      # 50% larger timing window
        "power_timing_window": 1.3,        # 30% larger timing window
        "contact_zone_size": 1.4,          # 40% larger contact zone
        "out_probability_modifier": 0.7,   # 30% fewer outs
        "strike_zone_tolerance": 1.2,      # More forgiving strike zone
        "foul_ball_chance": 1.3            # More foul balls (second chances)
    },
    DifficultyLevel.AMATEUR: {
        "aim_assist": 0.88,                # Balanced in-swing adjustment
        "contact_timing_window": 1.0,      # Normal timing window
        "power_timing_window": 1.0,        # Normal timing window
        "contact_zone_size": 1.0,          # Normal contact zone
        "out_probability_modifier": 1.0,   # Normal out rates
        "strike_zone_tolerance": 1.0,      # Normal strike zone
        "foul_ball_chance": 1.0            # Normal foul ball rate
    },
    DifficultyLevel.PROFESSIONAL: {
        "aim_assist": 0.50,                # Half the aim error survives
        "contact_timing_window": 0.8,      # 20% smaller timing window
        "power_timing_window": 0.7,        # 30% smaller timing window
        "contact_zone_size": 0.9,          # 10% smaller contact zone
        "out_probability_modifier": 1.2,   # 20% more outs
        "strike_zone_tolerance": 0.9,      # Tighter strike zone
        "foul_ball_chance": 0.8            # Fewer foul balls
    },
    DifficultyLevel.ALL_STAR: {
        "aim_assist": 0.35,                # Little help reading the ball
        "contact_timing_window": 0.6,      # 40% smaller timing window
        "power_timing_window": 0.5,        # 50% smaller timing window
        "contact_zone_size": 0.8,          # 20% smaller contact zone
        "out_probability_modifier": 1.4,   # 40% more outs
        "strike_zone_tolerance": 0.8,      # Much tighter strike zone
        "foul_ball_chance": 0.7            # Fewer foul balls
    },
    DifficultyLevel.HALL_OF_FAME: {
        "aim_assist": 0.20,                # Almost no adjustment
        "contact_timing_window": 0.4,      # 60% smaller timing window
        "power_timing_window": 0.3,        # 70% smaller timing window
        "contact_zone_size": 0.7,          # 30% smaller contact zone
        "out_probability_modifier": 1.6,   # 60% more outs
        "strike_zone_tolerance": 0.7,      # Very tight strike zone
        "foul_ball_chance": 0.6            # Much fewer foul balls
    }
}


class SettingsManager:
    # FPS option constants
    DISPLAY_FPS_OPTIONS = [60, 120]
    ENGINE_FPS_OPTIONS = [60, 120]  # 60 is baseline for original physics

    HUD_MODES = ["legacy", "broadcast", "minimal"]
    BASERUNNING_MODES = ["auto", "manual"]

    # How good the nine gloves behind the pitcher are. Deliberately a separate
    # axis from `difficulty`: difficulty is about the bat (aim assist, timing
    # windows, the foul threshold), this is about the glove. Kept as plain
    # strings here rather than importing `gameplay.defense`, for the same
    # reason HUD_MODES is a list of strings — settings must not depend on the
    # gameplay layer, which already depends on settings. The two lists are
    # pinned to each other by tests/test_defense.py.
    DEFENSE_LEVELS = ["sandlot", "minors", "league", "gold_glove"]

    # Where the next session is played, in the order the picker steps through
    # them. Strings for the same reason as DEFENSE_LEVELS, and pinned to
    # `park.PARKS` by tests/test_park.py.
    BALLPARKS = ["neutral", "fenway", "yankee", "dodger", "oracle", "daikin"]

    def __init__(self):
        self.settings_file = paths.data_path(paths.SETTINGS_FILE)
        self.default_settings = {
            "difficulty": DifficultyLevel.AMATEUR.value,
            "umpire_sound": True,
            "master_volume": 1.0,
            "show_strikezone": True,
            "batter_handedness": "R",
            "display_mode": "windowed",  # "windowed" or "fullscreen"
            "display_fps": 60,           # Options: 60, 120
            "engine_fps": 60,            # Options: 60, 120 (60 = original physics)
            "abs_enabled": True,         # MLB-style ball/strike challenge system
            # The ring left where a pitch crossed the plate. Off, the ball
            # leaves no trace once it arrives: only an ABS review shows it.
            "show_pitch_location": True,
            "foul_animation_enabled": True,  # Play the hit animation for foul balls
            "hud_mode": "legacy",        # "legacy" | "broadcast" | "minimal"
            "defense_strength": "league", # How good the defense behind the pitcher is
            "ballpark": "neutral",       # Which outfield wall is out there
            "gameday_side": "home",      # "home" | "away": who bats last in GameDay
            "baserunning_mode": "auto",
        }
        self.current_settings = self.load_settings()
        # A difficulty one session plays at without it becoming the player's
        # setting: a resumed GameDay game keeps the difficulty it was started
        # at. None outside such a session. See `set_session_difficulty`.
        self._session_difficulty = None

    def load_settings(self):
        """Load settings from file, create with defaults if doesn't exist."""
        try:
            if os.path.exists(self.settings_file):
                with open(self.settings_file, 'r') as f:
                    settings = json.load(f)
                if not isinstance(settings, dict):
                    # Valid JSON that is not an object (`[]`, `null`) would
                    # crash startup below; read it as no settings at all.
                    print(f"Warning: settings file {self.settings_file} does not "
                          f"hold an object; falling back to defaults.")
                    return self.default_settings.copy()
                # Migrate legacy boolean minimal_hud → hud_mode string.
                if "hud_mode" not in settings:
                    settings["hud_mode"] = "minimal" if settings.get("minimal_hud") else "legacy"
                settings.pop("minimal_hud", None)
                # Ensure all default keys exist
                for key, value in self.default_settings.items():
                    if key not in settings:
                        settings[key] = value
                return settings
            else:
                return self.default_settings.copy()
        except (json.JSONDecodeError, FileNotFoundError) as e:
            if isinstance(e, json.JSONDecodeError):
                print(f"Warning: settings file {self.settings_file} is corrupt "
                      f"({e}); falling back to defaults.")
            return self.default_settings.copy()

    def save_settings(self):
        """Save current settings to file (atomically, so a mid-write crash
        can't truncate the file and silently reset all preferences)."""
        atomic_write_json(self.settings_file, self.current_settings)

    def get_setting(self, key):
        """Get a specific setting value."""
        return self.current_settings.get(key, self.default_settings.get(key))

    def set_setting(self, key, value):
        """Set a specific setting value."""
        if key in self.default_settings:
            self.current_settings[key] = value
            self.save_settings()

    def get_difficulty(self):
        """Get current difficulty as enum."""
        difficulty_str = self._session_difficulty or self.get_setting("difficulty")
        try:
            return DifficultyLevel(difficulty_str)
        except ValueError:
            return DifficultyLevel.AMATEUR

    def set_session_difficulty(self, difficulty_level):
        """Play the current session at `difficulty_level` without saving it.

        `get_difficulty` reports it until it is cleared with None, and the
        player's own setting on disk is untouched. Resuming a GameDay game
        used to `set_difficulty` instead, which silently rewrote the player's
        chosen difficulty for every mode from then on.
        """
        if difficulty_level is None:
            self._session_difficulty = None
            return
        value = getattr(difficulty_level, 'value', difficulty_level)
        try:
            self._session_difficulty = DifficultyLevel(value).value
        except ValueError:
            print(f"Invalid difficulty level: {difficulty_level}")

    def set_difficulty(self, difficulty_level):
        """Set difficulty level. The player's own choice ends any session
        difficulty (`set_session_difficulty`)."""
        self._session_difficulty = None
        if isinstance(difficulty_level, DifficultyLevel):
            self.set_setting("difficulty", difficulty_level.value)
        elif isinstance(difficulty_level, str):
            try:
                diff = DifficultyLevel(difficulty_level)
                self.set_setting("difficulty", diff.value)
            except ValueError:
                print(f"Invalid difficulty level: {difficulty_level}")

    def get_difficulty_multipliers(self):
        """Get difficulty-specific game multipliers.

        Reads `DIFFICULTY_MULTIPLIERS` rather than rebuilding it, so the table
        has exactly one definition. A second hand-written copy of the AMATEUR
        row lived in `HitOutcomeManager._get_difficulty_multipliers` as its
        no-settings fallback, and it silently went stale the moment
        `aim_assist` was added here — `resolve_aim` raised `KeyError` for any
        caller constructed without a `SettingsManager`. Returns a fresh dict:
        callers used to get one per call, and handing out the shared table
        would let one of them mutate every later reader's copy.
        """
        return dict(DIFFICULTY_MULTIPLIERS.get(
            self.get_difficulty(), DIFFICULTY_MULTIPLIERS[DifficultyLevel.AMATEUR]))

    def get_difficulty_description(self, difficulty_level=None):
        """Get human-readable description of difficulty level."""
        if difficulty_level is None:
            difficulty_level = self.get_difficulty()

        descriptions = {
            DifficultyLevel.ROOKIE: "Rookie: Larger timing windows",
            DifficultyLevel.AMATEUR: "Amateur: Balanced gameplay",
            DifficultyLevel.PROFESSIONAL: "Professional: Tighter timing",
            DifficultyLevel.ALL_STAR: "All-Star: Challenging timing",
            DifficultyLevel.HALL_OF_FAME: "Hall of Fame: Precise timing"
        }

        return descriptions.get(difficulty_level, descriptions[DifficultyLevel.AMATEUR])

    def get_display_fps(self):
        """Get display/render FPS setting."""
        fps = self.get_setting("display_fps")
        return fps if fps in self.DISPLAY_FPS_OPTIONS else 60

    def get_engine_fps(self):
        """Get engine/physics FPS setting."""
        fps = self.get_setting("engine_fps")
        return fps if fps in self.ENGINE_FPS_OPTIONS else 60

    def cycle_display_fps(self):
        """Cycle to next display FPS option."""
        current = self.get_display_fps()
        idx = self.DISPLAY_FPS_OPTIONS.index(current)
        next_fps = self.DISPLAY_FPS_OPTIONS[(idx + 1) % len(self.DISPLAY_FPS_OPTIONS)]
        self.set_setting("display_fps", next_fps)
        return next_fps

    def cycle_engine_fps(self):
        """Cycle to next engine FPS option."""
        current = self.get_engine_fps()
        idx = self.ENGINE_FPS_OPTIONS.index(current)
        next_fps = self.ENGINE_FPS_OPTIONS[(idx + 1) % len(self.ENGINE_FPS_OPTIONS)]
        self.set_setting("engine_fps", next_fps)
        return next_fps

    def get_batter_handedness(self) -> str:
        """The saved batter side, 'R' or 'L', defaulting to 'R' if invalid."""
        hand = self.get_setting("batter_handedness")
        return hand if hand in ("R", "L") else "R"

    def get_display_mode(self) -> str:
        """'windowed' or 'fullscreen', defaulting to windowed if invalid."""
        mode = self.get_setting("display_mode")
        return mode if mode in ("windowed", "fullscreen") else "windowed"

    def get_defense_level(self) -> str:
        """Return the current defense level, defaulting to league if invalid."""
        level = self.get_setting("defense_strength")
        return level if level in self.DEFENSE_LEVELS else "league"

    def get_baserunning_mode(self) -> str:
        mode = self.get_setting("baserunning_mode")
        return mode if mode in self.BASERUNNING_MODES else "auto"

    def cycle_baserunning_mode(self) -> str:
        mode = "manual" if self.get_baserunning_mode() == "auto" else "auto"
        self.set_setting("baserunning_mode", mode)
        return mode

    def cycle_defense_level(self) -> str:
        """Advance sandlot -> minors -> league -> gold glove -> sandlot."""
        current = self.get_defense_level()
        idx = self.DEFENSE_LEVELS.index(current)
        next_level = self.DEFENSE_LEVELS[(idx + 1) % len(self.DEFENSE_LEVELS)]
        self.set_setting("defense_strength", next_level)
        return next_level

    def get_ballpark(self) -> str:
        """The park the next session is played in, neutral if invalid."""
        key = self.get_setting("ballpark")
        return key if key in self.BALLPARKS else "neutral"

    def cycle_ballpark(self, step: int = 1) -> str:
        """Move `step` parks along the list, wrapping either way."""
        idx = self.BALLPARKS.index(self.get_ballpark())
        key = self.BALLPARKS[(idx + step) % len(self.BALLPARKS)]
        self.set_setting("ballpark", key)
        return key

    def get_gameday_side(self) -> str:
        """'home' or 'away' for the next GameDay game, home if invalid."""
        side = self.get_setting("gameday_side")
        return side if side in ("home", "away") else "home"

    def get_hud_mode(self) -> str:
        """Return the current HUD mode, defaulting to legacy if invalid."""
        mode = self.get_setting("hud_mode")
        return mode if mode in self.HUD_MODES else "legacy"

    def cycle_hud_mode(self) -> str:
        """Advance to the next HUD mode in legacy → broadcast → minimal → legacy."""
        current = self.get_hud_mode()
        idx = self.HUD_MODES.index(current)
        next_mode = self.HUD_MODES[(idx + 1) % len(self.HUD_MODES)]
        self.set_setting("hud_mode", next_mode)
        return next_mode

    def reset_to_defaults(self):
        """Reset all settings to default values."""
        self.current_settings = self.default_settings.copy()
        self.save_settings()
