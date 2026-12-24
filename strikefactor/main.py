# StrikeFactor : A baseball batting simulator
import os
import pickle
import sys
from typing import NamedTuple

import pygame

from strikefactor import config, outcomes, paths
from strikefactor.ai import compat as ai_compat
from strikefactor.ai.AI_2 import ERAI, build_state
from strikefactor.ai.batter_profile import BatterProfile
from strikefactor.ai.pitch_priors import validate_usage_priors
from strikefactor.config import get_path
from strikefactor.data import scenario_record
from strikefactor.engine.sound_manager import SoundManager
from strikefactor.gameplay import park
from strikefactor.gameplay.batter import Batter
from strikefactor.gameplay.challenge_manager import ChallengeManager
from strikefactor.gameplay.field_renderer import FieldRenderer
from strikefactor.gameplay.game_state_manager import GameStateManager
from strikefactor.gameplay.hit_outcome_manager import HitOutcomeManager
from strikefactor.gameplay.prewarm import prewarm_gameplay
from strikefactor.gameplay.random_scenario import Scenario, random_scenario
from strikefactor.gameplay.review_store import ReviewStore
from strikefactor.helpers import ScoreKeeper
from strikefactor.pitchers.Ashby import Ashby
from strikefactor.pitchers.Degrom import Degrom

# Import pitcher classes
from strikefactor.pitchers.Mcclanahan import Mcclanahan
from strikefactor.pitchers.Misiorowski import Misiorowski
from strikefactor.pitchers.Sale import Sale
from strikefactor.pitchers.Sasaki import Sasaki
from strikefactor.pitchers.Yamamoto import Yamamoto
from strikefactor.settings_manager import SettingsManager
from strikefactor.ui import pointer
from strikefactor.ui.abs_challenge_overlay import ABSChallengeOverlay
from strikefactor.ui.banner import OutcomeBanner
from strikefactor.ui.broadcast_hud import BroadcastHUD

# Import game components
from strikefactor.ui.components import create_pci_cursor
from strikefactor.ui.minimal_hud import MinimalHUD
from strikefactor.ui.review_modal import can_review, run_modal
from strikefactor.ui.review_overlay import ReviewOverlay, view_for_key
from strikefactor.ui.scorebug import Scorebug
from strikefactor.utils.pitch_physics import DEFAULT_CAMERA


class AssetManager:
    """Manages loading and caching of game assets."""
    
    def __init__(self):
        self.ball_list = self._load_ball_sprites()
        
    @staticmethod
    def load_pitcher_sprites(name: str, number: int) -> list:
        """Load pitcher sprite images."""
        name = get_path(name)
        counter = 1
        storage = []
        while counter <= number:
            storage.append(pygame.image.load(f'{name}{counter}.png').convert_alpha())
            counter += 1
        return storage
        
    @staticmethod
    def load_pitcher_sprites_experimental(name: str, number: int) -> list:
        """Load experimental pitcher sprites with scaling."""
        counter = 1
        storage = []
        name = get_path(name)
        while counter <= number:
            image = pygame.image.load(f'{name}{counter}.png').convert_alpha()
            storage.append(pygame.transform.scale_by(image, 118 / image.get_height()))
            counter += 1
        return storage
        
    @staticmethod
    def ball_frame_files(ball_dir) -> list:
        """The spin animation's frames, in playback order.

        Sorted, because `os.listdir` order is arbitrary (on APFS it is a hash
        order) and the ball's spin played its 160 frames scrambled. PNGs only,
        so a stray `.DS_Store` can't reach `pygame.image.load`.
        """
        return sorted(f for f in os.listdir(ball_dir) if f.lower().endswith('.png'))

    # The part of each 64x66 spin frame the ball fills, edge to edge.
    BALL_FRAME_RECT = pygame.Rect(6, 9, 47, 47)
    # Lift the shaded leather from ~118 to ~195 out of 255 so the small
    # release stays visible without losing the highlight or the seams.
    BALL_GAMMA = 0.30
    # The 110–120 px pitcher sprites are smaller than the camera projects.
    # Stretch depth for the diameter alone to match the hand (~5 px, about
    # 4.5% of a standing pitcher) while keeping the plate size unchanged.
    BALL_DEPTH_SCALE = 1.5
    BALL_SUPERSAMPLE = 8

    @classmethod
    def _prepare_ball_frame(cls, image):
        """One spin frame cropped to the ball, lit, and ready to scale.

        Premultiplied, because scaling averages the ball's edge with the empty
        pixels around it and would otherwise ring it with a dark line.
        """
        ball = image.subsurface(cls.BALL_FRAME_RECT).copy()
        rgb = pygame.surfarray.pixels3d(ball)
        rgb[:] = 255 * (rgb / 255) ** cls.BALL_GAMMA
        del rgb     # it locks the surface
        return ball.premul_alpha()

    def _load_ball_sprites(self) -> list:
        """Load ball animation sprites."""
        ball_dir = get_path('assets/images/ball')
        return [self._prepare_ball_frame(
                    pygame.image.load(os.path.join(ball_dir, filename)).convert_alpha())
                for filename in self.ball_frame_files(ball_dir)]

    def create_ball_renderer(self):
        """Draw a spinning pitch at its projected centre, growing from ~5 to ~18 px."""
        counter = 0
        scale = self.BALL_SUPERSAMPLE

        def render_ball(screen, ball_pos):
            nonlocal counter
            x, y, world_y = ball_pos
            diameter = 2 * DEFAULT_CAMERA.project_radius(world_y * self.BALL_DEPTH_SCALE)

            # A whole-pixel step at release changes the area by ~44%. Resolve
            # both size and position on a finer grid, then filter just this patch.
            width = max(1, round(diameter * scale))
            left, dx = divmod(round(x * scale - width / 2), scale)
            top, dy = divmod(round(y * scale - width / 2), scale)
            side = width // scale + 2  # room for a partial pixel at either edge
            patch = pygame.Surface((side * scale, side * scale), pygame.SRCALPHA)
            target = patch.subsurface((dx, dy, width, width))
            pygame.transform.smoothscale(self.ball_list[counter], (width, width), target)
            image = pygame.transform.smoothscale(patch, (side, side))
            screen.blit(image, (left, top), special_flags=pygame.BLEND_PREMULTIPLIED)
            counter = (counter + 1) % len(self.ball_list)

        return render_ball


class PitcherManager:
    """Manages pitcher instances and AI."""
    
    def __init__(self, screen, asset_manager: AssetManager):
        self.screen = screen
        self.asset_manager = asset_manager
        self.pitchers = {}
        self.current_pitcher = None
        self._initialize_pitchers()
        
    def _initialize_pitchers(self):
        """Initialize all pitchers with their AI."""
        # Create pitcher instances
        self.pitchers = {
            'sale': Sale(self.screen, self.asset_manager.load_pitcher_sprites),
            'degrom': Degrom(self.screen, self.asset_manager.load_pitcher_sprites),
            'yamamoto': Yamamoto(self.screen, self.asset_manager.load_pitcher_sprites),
            'sasaki': Sasaki(self.screen, self.asset_manager.load_pitcher_sprites),
            'mcclanahan': Mcclanahan(self.screen, self.asset_manager.load_pitcher_sprites),
            'misiorowski': Misiorowski(self.screen, self.asset_manager.load_pitcher_sprites),
            'ashby': Ashby(self.screen, self.asset_manager.load_pitcher_sprites),
        }
        
        # Pitcher-specific tunnel pairs: {pitch: [good follow-ups]}
        tunnel_pairs = {
            'sale': {
                'FF': ['SL', 'CH'], 'SI': ['CH', 'SL'],
                'SL': ['FF', 'SI'], 'CH': ['FF', 'SI'],
            },
            'degrom': {
                'FF': ['SL', 'CB', 'CH'], 'SL': ['FF', 'CH'],
                'CB': ['FF'], 'CH': ['FF', 'SL'],
            },
            'sasaki': {
                'FF': ['FS', 'SL'], 'FS': ['FF'], 'SL': ['FF'],
            },
            'yamamoto': {
                'FF': ['FS', 'CB', 'FC'], 'FS': ['FF', 'SI'],
                'CB': ['FF', 'FC'], 'FC': ['FS', 'CB'], 'SI': ['FS', 'CB'],
            },
            'mcclanahan': {
                'FF': ['SL', 'CB', 'CH'], 'SL': ['FF', 'CH'],
                'CB': ['FF'], 'CH': ['FF', 'SL'],
            },
            'misiorowski': {
                'FF': ['CB', 'SL', 'FC'], 'FC': ['FF', 'CB'],
                'SL': ['FF', 'CB'], 'CB': ['FF', 'FC'],
            },
            'ashby': {
                'SI': ['CH', 'SL', 'CB'], 'CB': ['SI'],
                'SL': ['SI', 'CH'], 'CH': ['SI', 'SL'],
            },
        }

        # Attach AI to each pitcher with tunnel pairs and a real-world usage
        # prior, which anchors the pitch mix so the Q-table can't collapse
        # onto a single dominant pitch.
        for name, pitcher in self.pitchers.items():
            ai = self._load_ai(name, pitcher)
            if name in tunnel_pairs:
                ai.set_tunnel_pairs(tunnel_pairs[name])
            ai.set_usage_prior(validate_usage_priors(name, pitcher.get_pitch_names()))
            pitcher.attach_ai(ai)

        # Set default pitcher
        self.current_pitcher = self.pitchers['sale']
        
    def get_pitcher(self, name: str):
        """Get a pitcher by name."""
        return self.pitchers.get(name.lower())
        
    def set_current_pitcher(self, name: str):
        """Set the current active pitcher."""
        pitcher = self.get_pitcher(name)
        if pitcher:
            self.current_pitcher = pitcher
            
    def get_current_pitcher(self):
        """Get the current active pitcher."""
        return self.current_pitcher

    @staticmethod
    def _ai_file(name):
        """The AI to load: the player's own, else the seed the package ships.

        Training is saved to the player's data directory (`save_all_ai`), so
        the seed in the package is only read — until the first save, and on a
        fresh install, it is the starting point.
        """
        trained = paths.ai_path(name)
        return trained if os.path.exists(trained) else get_path(f"ai/{name}_ai.pkl")

    def _load_ai(self, name, pitcher):
        """Load a pitcher's AI from disk, or create a fresh one if unavailable.

        Uses ai.compat so pickles written under the pre-package module paths
        ('AI_2', 'ai.AI_2') still load — see strikefactor/ai/compat.py.
        """
        pitcher_pitch_names = set(pitcher.get_pitch_names())
        ai_file = self._ai_file(name)

        if not os.path.exists(ai_file):
            print(f"No saved AI for {name}, creating fresh AI")
            return ERAI(pitcher.get_pitch_names())

        try:
            ai = ai_compat.load_path(ai_file)
        except Exception as e:
            # The file exists but could not be read. Falling back to a fresh
            # AI discards real training, so make that loud rather than
            # folding it in with the ordinary "no file yet" case.
            print(f"WARNING: failed to load AI for {name} from {ai_file}: "
                  f"{e!r}. Falling back to an untrained AI — the saved "
                  f"Q-table will be overwritten on exit.")
            return ERAI(pitcher.get_pitch_names())

        if set(ai.actions) == pitcher_pitch_names:
            print(f"Loaded AI for {name} ({len(ai.q)} Q-values)")
            return ai

        print(f"AI action mismatch for {name} "
              f"(saved {sorted(ai.actions)} vs arsenal "
              f"{sorted(pitcher_pitch_names)}), creating fresh AI")
        return ERAI(pitcher.get_pitch_names())

    def save_all_ai(self):
        """Save all pitcher AIs to the player's data directory.

        Written to a temporary file and swapped in, so a crash mid-save
        leaves the previous training rather than a truncated pickle.
        """
        for name, pitcher in self.pitchers.items():
            ai = pitcher.get_ai()
            if ai is None:
                continue
            ai_file = paths.ai_path(name)
            try:
                os.makedirs(os.path.dirname(ai_file), exist_ok=True)
                tmp_file = ai_file + ".tmp"
                with open(tmp_file, "wb") as f:
                    pickle.dump(ai, f)
                os.replace(tmp_file, ai_file)
                print(f"Saved AI for {name} ({len(ai.q)} Q-values)")
            except Exception as e:
                print(f"Failed to save AI for {name}: {e}")

class GameStats:
    """Manages game statistics and state."""
    
    def __init__(self):
        self.reset_game_stats()
        # The Q-learning reward (consumed in pitch_simulation as
        # `outcome_value.get(self.outcome, 0)`), scored from the *pitcher's*
        # side: outs are positive, hits negative. An unmapped outcome returns
        # a neutral 0, which teaches nothing, so the keys come from
        # `strikefactor.outcomes` rather than being spelled out — a new
        # outcome then fails a lookup here loudly in the test suite rather
        # than quietly training the AI on a zero.
        self.outcome_value = {
            'strike': 0.5, 'ball': -0.25, 'foul': 0.3,
            outcomes.STRIKEOUT: 2, outcomes.WALK: -1,
            outcomes.SINGLE: -1.5, outcomes.DOUBLE: -2,
            outcomes.TRIPLE: -2.5, outcomes.HOME_RUN: -3,
            outcomes.FLYOUT: 1.5, outcomes.GROUNDOUT: 1.5,
            outcomes.LINEOUT: 1.5, outcomes.POP_UP: 1.5,
            # An error is near the out value because the pitch did its job and
            # the defense lost it — docked slightly because a runner still
            # reached. Scoring it like a single would teach the pitch-selection
            # AI to avoid inducing ground balls.
            outcomes.REACHED_ON_ERROR: 1.0,
            outcomes.FIELDERS_CHOICE: 1.0,
        }
        
    def reset_game_stats(self):
        """Reset all game statistics."""
        self.strikes = 0
        self.balls = 0
        self.current_pitches = 0
        self.pitchnumber = 0
        self.currentballs = 0
        self.currentstrikes = 0
        self.currentouts = 0
        self.currentstrikeouts = 0
        self.currentwalks = 0
        self.homeruns_allowed = 0
        self.hits = 0
        self.last_pitch_type_thrown = None
        self.first_pitch_thrown = False
        self.current_state = build_state(0, 0, 0, 0, 0, None, 'R', 0)
        self.pitch_chosen = None
        self.pitch_history = []

class ScenarioResult(NamedTuple):
    """How a random scenario ended, for its summary."""

    scenario: Scenario
    won: bool
    record: scenario_record.Record      # the player's, this one included


class Game:
    """Main game class - refactored for better OOP design."""
    
    def __init__(self):
        self._initialize_pygame()
        self._setup_display()
        self._initialize_components()
        # Screens dispatch their own buttons; what is wired here is the keys.
        self._setup_key_binding_callbacks()
        # The window opens windowed; a saved fullscreen preference is applied
        # once settings exist (F11 saves it back — see `toggle_fullscreen`).
        if self.settings_manager.get_display_mode() == "fullscreen":
            self.toggle_fullscreen()
        # Pull pandas + scikit-learn in on a daemon thread while the player is
        # still in the menus. Left alone these load during the first pitch —
        # sklearn on the frame the ball reaches the plate — and freeze the
        # game for the best part of a second. See gameplay/prewarm.py.
        prewarm_gameplay()
        
    def _initialize_pygame(self):
        """Initialize pygame subsystems."""
        pygame.mixer.pre_init(44100, 16, 2, 4096)
        pygame.init()
        crosshair = create_pci_cursor()
        pygame.mouse.set_cursor(crosshair)
        
    def _setup_display(self):
        """Setup the game display with scaling support."""
        from strikefactor.config import SCREEN_HEIGHT, SCREEN_WIDTH
        self.internal_width = SCREEN_WIDTH
        self.internal_height = SCREEN_HEIGHT
        self.window = pygame.display.set_mode((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.RESIZABLE)
        self.screen = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT))
        self.fullscreen = False
        self._update_scaling()
        # Panels that read the pointer directly (hover, wheel scrolling) get
        # it in the internal frame too — see ui/pointer.py.
        pointer.install(self._window_to_internal)
        self.clock = pygame.time.Clock()
        icon = pygame.image.load(get_path("assets/images/icon.png")).convert_alpha()
        pygame.display.set_icon(icon)
        pygame.display.set_caption('StrikeFactor 0.1')

    def _update_scaling(self):
        """Compute scale factor and letterbox offset for current window size."""
        win_w, win_h = self.window.get_size()
        if (win_w <= 0 or win_h <= 0) and hasattr(self, '_scale'):
            # A minimised window can report 0x0. Keep the last real scale: a
            # zero one made `_window_to_internal` divide by zero.
            return
        win_w, win_h = max(1, win_w), max(1, win_h)
        scale_x = win_w / self.internal_width
        scale_y = win_h / self.internal_height
        self._scale = min(scale_x, scale_y)
        self._scaled_w = int(self.internal_width * self._scale)
        self._scaled_h = int(self.internal_height * self._scale)
        self._offset_x = (win_w - self._scaled_w) // 2
        self._offset_y = (win_h - self._scaled_h) // 2

    def get_mouse_pos(self):
        """Get mouse position translated to internal surface coordinates."""
        return pointer.pos()

    def _window_to_internal(self, wx, wy):
        """Convert window coordinates to internal 1280x720 coordinates."""
        ix = (wx - self._offset_x) / self._scale
        iy = (wy - self._offset_y) / self._scale
        # Clamp to internal bounds
        ix = max(0, min(self.internal_width - 1, ix))
        iy = max(0, min(self.internal_height - 1, iy))
        return (int(ix), int(iy))

    def _translate_mouse_event(self, event):
        """Create a copy of a mouse event with translated coordinates."""
        if not hasattr(event, 'pos'):
            return event
        new_pos = self._window_to_internal(*event.pos)
        if event.type == pygame.MOUSEMOTION:
            return pygame.event.Event(event.type, pos=new_pos, rel=event.rel, buttons=event.buttons, touch=getattr(event, 'touch', False))
        elif event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            return pygame.event.Event(event.type, pos=new_pos, button=event.button, touch=getattr(event, 'touch', False))
        return event

    def flip_display(self):
        """Scale internal surface to window and flip. Use instead of pygame.display.flip()."""
        self.window.fill((0, 0, 0))
        scaled = pygame.transform.smoothscale(self.screen, (self._scaled_w, self._scaled_h))
        self.window.blit(scaled, (self._offset_x, self._offset_y))
        pygame.display.flip()

    def toggle_fullscreen(self):
        """Toggle between fullscreen and windowed mode, and remember it."""
        self.fullscreen = not self.fullscreen
        if self.fullscreen:
            self.window = pygame.display.set_mode((0, 0), pygame.FULLSCREEN | pygame.RESIZABLE)
        else:
            self.window = pygame.display.set_mode((self.internal_width, self.internal_height), pygame.RESIZABLE)
        self._update_scaling()
        self.settings_manager.set_setting(
            "display_mode", "fullscreen" if self.fullscreen else "windowed")
        
    def _initialize_components(self):
        """Initialize all game components."""
        # Core components
        self.asset_manager = AssetManager()
        self.pitcher_manager = PitcherManager(self.screen, self.asset_manager)
        # Set game ref on all pitchers for count-aware location targeting
        for pitcher in self.pitcher_manager.pitchers.values():
            pitcher.set_game_ref(self)
        self.game_stats = GameStats()
        
        # Game systems
        self.batter = Batter(self.screen)
        self.batter.set_handedness("R")
        self.sound_manager = SoundManager(sound_dir="assets/sounds")
        self.field_renderer = FieldRenderer(self.screen)
        self.scoreKeeper = ScoreKeeper()
        self.batter_profile = BatterProfile()

        # Which mode's session is open: 'arcade', 'sandbox' or 'gameday', and
        # None between sessions. Set by `_begin_session` and cleared by
        # `_teardown_active_session`. It is what names the (mode, difficulty)
        # bucket the batter profile and the pitch rows belong to, so it is
        # stated here rather than inferred from `menu_state` — which is
        # 'sandbox_menu' while a Sandbox session is being set up and
        # 'visualise' while the T view is open.
        self.game_mode = None

        # The random scenario being played, None in every other session. Set
        # by `enter_random_scenario`, closed by `settle_scenario`.
        self.scenario = None

        # GameDay mode management
        self.gameday_manager = None
        self.in_gameday_mode = False
        # One-shot hint set by resume_gameday_session() and consumed by
        # GameDayTransitionState.enter() to restore the saved phase without
        # re-simulating an already-played opponent half.
        self._resuming_gameday_phase = None
        # The series the GameDay game being played belongs to, None for a
        # one-off. Its games are saved in it (`data.series_store`).
        self.series = None

        # ABS challenge system
        self.challenge_manager = ChallengeManager()
        self.abs_overlay = ABSChallengeOverlay(self)
        self.pending_challenge = None

        # Review history owns pitch identity. `last_swing` / `last_fielding_play`
        # remain compatibility aliases; V/R/F enter Review, while T is the
        # standalone pitch-flight view (`toggle_track`). Review owns each
        # view's renderer through its adapters in `ui/review_views.py`.
        # A take does not displace the latest eligible swing/fielding entry.
        self.last_swing = None
        self.last_fielding_play = None
        self._fielding_play_number = 0
        self.review_store = ReviewStore()
        self.review_overlay = ReviewOverlay(self)
        self._review_returned = False

        # Settings management (initialize early so other components can use it)
        self.settings_manager = SettingsManager()
        # Playback honours master_volume; SoundManager is built before
        # settings exist, so the reference is attached here.
        self.sound_manager.set_settings_manager(self.settings_manager)
        # The saved batter and strike-zone display. Both components are built
        # before settings exist, so their saved state is applied here.
        self.batter.set_handedness(self.settings_manager.get_batter_handedness())
        self._apply_strikezone_setting()

        # Key binding system
        from strikefactor.key_binding_manager import KeyBindingManager
        self.key_binding_manager = KeyBindingManager(self.settings_manager)
        self.key_rebind_action = None  # Action awaiting a keypress, if any
        self.key_rebind_error = None   # Last collision, drawn by KeyBindingsPanel

        self.hit_outcome_manager = HitOutcomeManager(self.scoreKeeper, self.sound_manager, self.settings_manager)
        self.banner = OutcomeBanner(self.screen)

        # Three HUDs: Legacy (full bottom bar), Broadcast (4 corners), Minimal (corner widget).
        self.scorebug = Scorebug(self)
        self.broadcast_hud = BroadcastHUD(self)
        self.minimal_hud = MinimalHUD(self)
        # Only legacy mode wants the field-rendered base diamond — broadcast
        # and minimal both display bases themselves.
        self.field_renderer.show_bases = (
            self.settings_manager.get_hud_mode() == "legacy"
        )

        # Legacy compatibility and initial state variables (needed before state manager)
        self.ball = [0, 0, 4600]
        self.blitfunc = self.asset_manager.create_ball_renderer()
        self.fourseamballsize = 11

        # Initialize state variables
        self.swing_started = 0
        self.menu_state = 0

        # State management (must come after menu_state is initialized)
        self.state_manager = GameStateManager(self)
        self.state_manager.change_state('mode_select')
        self.current_gamemode = 0
        self.inning_ended = False
        self.pitch_trajectories = []
        self.last_pitch_information = []

    # Properties for backward compatibility
    @property
    def current_pitcher(self):
        return self.pitcher_manager.get_current_pitcher()
        
    @current_pitcher.setter
    def current_pitcher(self, pitcher):
        self.pitcher_manager.current_pitcher = pitcher
        
    @property
    def strikes(self):
        return self.game_stats.strikes
        
    @strikes.setter 
    def strikes(self, value):
        self.game_stats.strikes = value
        
    @property
    def balls(self):
        return self.game_stats.balls
        
    @balls.setter
    def balls(self, value):
        self.game_stats.balls = value
        
    @property
    def current_pitches(self):
        return self.game_stats.current_pitches
        
    @current_pitches.setter
    def current_pitches(self, value):
        self.game_stats.current_pitches = value
        
    @property
    def pitchnumber(self):
        return self.game_stats.pitchnumber
        
    @pitchnumber.setter
    def pitchnumber(self, value):
        self.game_stats.pitchnumber = value
        
    @property
    def currentballs(self):
        return self.game_stats.currentballs
        
    @currentballs.setter
    def currentballs(self, value):
        self.game_stats.currentballs = value
        
    @property
    def currentstrikes(self):
        return self.game_stats.currentstrikes
        
    @currentstrikes.setter
    def currentstrikes(self, value):
        self.game_stats.currentstrikes = value
        
    @property
    def currentouts(self):
        return self.game_stats.currentouts
        
    @currentouts.setter
    def currentouts(self, value):
        self.game_stats.currentouts = value
        
    @property
    def currentstrikeouts(self):
        return self.game_stats.currentstrikeouts
        
    @currentstrikeouts.setter
    def currentstrikeouts(self, value):
        self.game_stats.currentstrikeouts = value
        
    @property
    def currentwalks(self):
        return self.game_stats.currentwalks
        
    @currentwalks.setter
    def currentwalks(self, value):
        self.game_stats.currentwalks = value
        
    @property
    def homeruns_allowed(self):
        return self.game_stats.homeruns_allowed
        
    @homeruns_allowed.setter
    def homeruns_allowed(self, value):
        self.game_stats.homeruns_allowed = value
        
    @property
    def hits(self):
        return self.game_stats.hits
        
    @hits.setter
    def hits(self, value):
        self.game_stats.hits = value
        
    @property
    def last_pitch_type_thrown(self):
        return self.game_stats.last_pitch_type_thrown
        
    @last_pitch_type_thrown.setter
    def last_pitch_type_thrown(self, value):
        self.game_stats.last_pitch_type_thrown = value
        
    @property
    def first_pitch_thrown(self):
        return self.game_stats.first_pitch_thrown
        
    @first_pitch_thrown.setter
    def first_pitch_thrown(self, value):
        self.game_stats.first_pitch_thrown = value
        
    @property
    def current_state(self):
        return self.game_stats.current_state
        
    @current_state.setter
    def current_state(self, value):
        self.game_stats.current_state = value
        
    @property
    def pitch_chosen(self):
        return self.game_stats.pitch_chosen
        
    @pitch_chosen.setter
    def pitch_chosen(self, value):
        self.game_stats.pitch_chosen = value
        
    @property
    def outcome_value(self):
        return self.game_stats.outcome_value

    @property
    def umpsound(self):
        """Whether the umpire calls are voiced — the saved setting itself.

        It used to be a copy taken at startup that the in-game sound button
        flipped on its own, so the button and the Settings row disagreed and
        the button's choice was lost on the next launch.
        """
        return bool(self.settings_manager.get_setting("umpire_sound"))

    @property
    def pitch_history(self):
        return self.game_stats.pitch_history

    @pitch_history.setter
    def pitch_history(self, value):
        self.game_stats.pitch_history = value

    def enter_gamemode(self, gamemode_name: str, pitcher_name: str):
        """Enter a specific game mode with a pitcher."""
        self.menu_state = gamemode_name
        self.pitcher_manager.set_current_pitcher(pitcher_name)
        self.game_stats.reset_game_stats()
        self._reset_review()
        self._begin_session("arcade")
        self.challenge_manager.set_unlimited(False)
        self.challenge_manager.reset_all()
        self.inning_ended = False
        self.pitch_trajectories = []
        self.scorebug.last_pitch_type = ""  # Reset last pitch display
        crosshair = create_pci_cursor()
        pygame.mouse.set_cursor(crosshair)
        # Begin a new game in the pitch DB so all pitches share a game_id.
        self._db_start_game("arcade", pitcher_name=pitcher_name)
        self.state_manager.handle_menu_state_change(gamemode_name)

    def enter_random_scenario(self):
        """Start a random scenario: from the Arcade menu, or straight from
        the summary of the last one."""
        if self.game_mode is not None:
            self._teardown_active_session()
        scenario = random_scenario()

        # Set the pitcher
        pitcher_name = scenario.pitcher
        self.pitcher_manager.set_current_pitcher(pitcher_name)

        # Set up the game state with the scenario
        self.game_stats.reset_game_stats()
        self._reset_review()
        self._begin_session("arcade")
        self.scenario = scenario
        self.challenge_manager.set_unlimited(False)
        self.challenge_manager.reset_all()
        self.pitch_trajectories = []
        self.last_pitch_information = []
        self.game_stats.currentballs = scenario.balls
        self.game_stats.currentstrikes = scenario.strikes
        self.game_stats.currentouts = scenario.outs
        
        # Set up runners on base
        self.scoreKeeper.reset()
        from strikefactor.helpers import Runner
        for base in scenario.runners:
            runner = Runner(base)  # Create a runner starting at this base
            runner.base = base     # Make sure they're on the correct base
            self.scoreKeeper.runners.append(runner)
            self.scoreKeeper.basesfilled[base] = runner
            self.scoreKeeper.bases[base - 1] = 'yellow'
        
        # Set menu state and initialize
        self.menu_state = f"Random: {pitcher_name.title()}"
        self.inning_ended = False
        self.scorebug.last_pitch_type = ""  # Reset last pitch display

        # Reset cursor (like in enter_gamemode)
        crosshair = create_pci_cursor()
        pygame.mouse.set_cursor(crosshair)

        # Random scenarios are part of arcade play — start a new arcade game.
        self._db_start_game("arcade", pitcher_name=pitcher_name)

        # Transition to gameplay state
        self.state_manager.change_state('gameplay')

    def scenario_won(self):
        """Whether the scenario's winning run is in.

        Read off the scorekeeper every time rather than remembered, so an ABS
        review that takes a run back takes the win back with it.
        """
        return (self.scenario is not None
                and self.scoreKeeper.get_score() >= self.scenario.runs_needed)

    def settle_scenario(self):
        """Close the scenario and put it on the player's record, once.

        Returns a `ScenarioResult`, or None with no scenario open. Called when
        its summary opens, and for a scenario walked out on: that one is a
        loss, or leaving with two strikes would keep a streak alive. One left
        before its first pitch counts for nothing and returns None too.
        """
        scenario, won = self.scenario, self.scenario_won()
        self.scenario = None
        if scenario is None or not self.game_stats.first_pitch_thrown:
            return None
        record = scenario_record.add(
            self.settings_manager.get_difficulty().value, won)
        # An ordinary Arcade inning leaves its `result` empty, so this also
        # marks the row as a scenario.
        self._db_end_game_if_open(player_score=self.scoreKeeper.get_score(),
                                  result="WIN" if won else "LOSS")
        return ScenarioResult(scenario, won, record)

    # ---------------- Pitch DB / batter profile helpers ----------------

    def _current_bucket_key(self):
        """Return the (game_mode, difficulty) tuple matching the current
        session, used for both batting_stats.json and the SQLite per-bucket
        batter profile. Outside a session (the settings screen changing the
        difficulty) it names the Arcade bucket, as it always has.
        """
        difficulty = self.settings_manager.get_difficulty().value
        return self.game_mode or "arcade", difficulty

    def _begin_session(self, mode, ballpark=None):
        """Open a session of `mode` and load that mode's batter profile.

        The mode is set *before* the load, which is the whole point of doing
        both here: the bucket the profile comes from and the bucket it is
        saved back to are then the same one by construction.

        It is played in the ballpark the player's setting names, unless the
        session brings its own (`ballpark`: a GameDay game keeps the park it
        was started in).
        """
        park.use(ballpark or self.settings_manager.get_ballpark())
        self.game_mode = mode
        self.scenario = None
        self.scoreKeeper.unlimited_outs = mode == "sandbox"
        # A challenge still open on the last session's final pitch must not
        # restore that session's snapshot onto this one.
        self.pending_challenge = None
        self._load_batter_profile_for_current_bucket()

    def _db_start_game(self, game_mode, pitcher_name=None):
        """Open a games row in the pitch DB so all subsequent pitches share a game_id."""
        try:
            from strikefactor.data.pitch_database import PitchDatabaseService
            difficulty = self.settings_manager.get_difficulty().value
            defense = self.settings_manager.get_defense_level()
            PitchDatabaseService.get_instance().start_game(
                game_mode, difficulty, pitcher_name, defense_strength=defense,
                ballpark=park.active().key)
            # Steer the FieldRenderer to the matching aggregate bucket so
            # heatmap/triple-slash counters update the right partition.
            self.field_renderer.set_active_bucket(game_mode, difficulty)
        except Exception as e:
            print(f"[pitch_db] _db_start_game failed: {e}")

    def _db_resume_game(self, game_id):
        """Reattach the pitch DB to an existing games row, or open a new one.

        Keeps a resumed GameDay logging under a single game_id instead of
        forking into a second, scoreless row.
        """
        try:
            from strikefactor.data.pitch_database import PitchDatabaseService
            if PitchDatabaseService.get_instance().resume_game(game_id):
                mode, difficulty = self._current_bucket_key()
                self.field_renderer.set_active_bucket(mode, difficulty)
                return
        except Exception as e:
            print(f"[pitch_db] _db_resume_game failed: {e}")
        self._db_start_game("gameday", pitcher_name=None)

    def _db_end_game_if_open(self, player_score=None, opponent_score=None, result=None):
        """Close the active games row, if any. Safe to call from any transition."""
        try:
            from strikefactor.data.pitch_database import PitchDatabaseService
            svc = PitchDatabaseService.get_instance()
            if svc.current_game_id is not None:
                svc.end_game(player_score=player_score,
                             opponent_score=opponent_score,
                             result=result)
        except Exception as e:
            print(f"[pitch_db] _db_end_game_if_open failed: {e}")

    def _load_batter_profile_for_current_bucket(self):
        """Load the persisted BatterProfile for the active (mode, difficulty)
        bucket so AI exploitation doesn't carry across difficulties or modes.
        Falls back to a fresh profile if none is stored yet.
        """
        try:
            from strikefactor.data.pitch_database import PitchDatabaseService
            mode, difficulty = self._current_bucket_key()
            data = PitchDatabaseService.get_instance().load_batter_profile(mode, difficulty)
            if data is None:
                self.batter_profile.reset()
            else:
                self.batter_profile.from_dict(data)
        except Exception as e:
            print(f"[pitch_db] load_batter_profile failed: {e}; resetting profile")
            self.batter_profile.reset()

    def _save_batter_profile_for_current_bucket(self):
        """Persist the in-memory BatterProfile back to the pitch DB so it
        survives across launches (segregated by game_mode and difficulty).
        """
        try:
            from strikefactor.data.pitch_database import PitchDatabaseService
            mode, difficulty = self._current_bucket_key()
            PitchDatabaseService.get_instance().save_batter_profile(
                mode, difficulty, self.batter_profile.to_dict()
            )
        except Exception as e:
            print(f"[pitch_db] save_batter_profile failed: {e}")

    def enter_gameday_mode(self):
        """Enter GameDay mode - show the pitcher selection screen.

        The actual GameDayManager is constructed in start_gameday_with_starter
        once the user confirms their starter from the carousel.
        """
        self.in_gameday_mode = True
        self.gameday_manager = None
        self.menu_state = 'gameday'
        self.state_manager.change_state('gameday')

    def start_gameday_with_starter(self, starter_name: str):
        """Start a one-off game against the chosen starter."""
        from strikefactor.gameplay.gameday_manager import GameDayManager

        self._start_gameday(GameDayManager(
            player_name="Player",
            difficulty=self.settings_manager.get_difficulty().value,
            starter_name=starter_name,
            ballpark=self.settings_manager.get_ballpark(),
            player_is_home=self.settings_manager.get_gameday_side() == "home",
        ))

    def enter_series(self):
        """The SERIES screen: the clubs, or the series being played."""
        self.in_gameday_mode = True
        self.gameday_manager = None
        self.menu_state = 'series'
        self.state_manager.change_state('series')

    def start_series(self, club_key: str):
        """A new best-of-five, in the park and at the difficulty set now."""
        from strikefactor.data import series_store
        series_store.begin(club_key, self.settings_manager.get_ballpark(),
                           self.settings_manager.get_difficulty().value)
        self.enter_series()

    def leave_gameday_game(self):
        """Out of a game, finished or not, to the screen it was started from,
        which is where it can be gone on with."""
        in_series = self.series is not None
        self._teardown_active_session()
        if in_series:
            self.enter_series()
        else:
            self.enter_gameday_mode()

    def play_series_game(self, player_starter: str = None):
        """Go on with the series: back into its game in progress, or into the
        next one with ``player_starter`` on the mound for the player."""
        from strikefactor.data import series_store

        series = series_store.latest()
        if series is None or series.over:
            return
        if series.current is not None:
            self._resume_gameday(series.current, series)
            return
        # Every game of a series is played at the difficulty it began at.
        self.settings_manager.set_session_difficulty(series.difficulty)
        self._start_gameday(series.new_game(player_starter), series)

    def finish_series_game(self):
        """Count the game just finished on its series, if it is part of one."""
        if self.series is None:
            return
        self.series.finish_game(self.gameday_manager)
        self._save_series()

    def _save_series(self):
        """Best-effort, like every save during play."""
        from strikefactor.data import series_store
        try:
            series_store.save(self.series)
        except Exception as e:
            print(f"[gameday] saving the series failed: {e}")

    def _start_gameday(self, manager, series=None):
        """Begin play in a newly built game."""
        self.gameday_manager = manager
        self.series = series
        self.in_gameday_mode = True

        # Install the opposing starter as current and attach fatigue tracking.
        self.pitcher_manager.set_current_pitcher(manager.current_pitcher_name)
        self.current_pitcher = self.pitcher_manager.get_current_pitcher()
        self.current_pitcher.set_fatigue_stats(
            self.gameday_manager.get_active_pitcher_stats()
        )

        # Fresh per-game state.
        self.game_stats.reset_game_stats()
        self._reset_review()
        self._begin_session("gameday", self.gameday_manager.ballpark)
        self.scoreKeeper.reset()
        self.challenge_manager.set_unlimited(False)
        self.challenge_manager.reset_all()
        self.inning_ended = False
        # Starting fresh — drop any stale resume hint from a prior resume.
        self._resuming_gameday_phase = None

        # Begin a new GameDay record. pitcher_name is None at the game level
        # because the opponent uses a staff (starter + relievers).
        self._db_start_game("gameday", pitcher_name=None)

        self.menu_state = 'gameday'
        self.state_manager.change_state('gameday_transition')

    def resume_gameday_session(self, session_id: str):
        """Resume a one-off game from the list of saved ones."""
        from strikefactor.data import gameday_sessions

        record = gameday_sessions.get_session(session_id)
        if not record or not record.get('state'):
            print(f"[gameday] resume failed: session {session_id} not found")
            return
        self._resume_gameday(record)

    def _resume_gameday(self, record, series=None):
        """Rebuild and resume a game saved by `autosave_gameday_session`.

        Resumes at the half-inning boundary the session was saved at: the
        GameDayManager is reconstructed from its snapshot and the player is
        dropped back into the transition screen, which recomputes the phase.
        """
        from strikefactor.gameplay.gameday_manager import GameDayManager

        self.gameday_manager = GameDayManager.from_dict(record['state'])
        self.series = series
        self.in_gameday_mode = True

        # Play at the resumed game's difficulty so the batter-profile bucket
        # (load + save) and gameplay match what was saved — for this session
        # only. The player's saved difficulty comes back at teardown.
        self.settings_manager.set_session_difficulty(self.gameday_manager.difficulty)

        # Install the active opponent pitcher and re-link fatigue tracking.
        self.pitcher_manager.set_current_pitcher(
            self.gameday_manager.current_pitcher_name)
        self.current_pitcher = self.pitcher_manager.get_current_pitcher()
        self.current_pitcher.set_fatigue_stats(
            self.gameday_manager.get_active_pitcher_stats()
        )

        # Fresh per-game side state (the manager itself carries score/innings).
        self.game_stats.reset_game_stats()
        self._reset_review()
        self._begin_session("gameday", self.gameday_manager.ballpark)
        self.scoreKeeper.reset()
        self.challenge_manager.set_unlimited(False)
        self.challenge_manager.restore_remaining(
            record.get('challenges_remaining'))
        self.inning_ended = False

        # Continue logging into the same DB game row this session opened, so a
        # resumed game stays one game_id end to end. Sessions saved before
        # db_game_id was recorded fall back to a fresh row.
        self._db_resume_game(record.get('db_game_id'))

        # One-shot resume hint consumed by GameDayTransitionState.enter() so it
        # restores the saved phase and skips re-simulating an already-played half.
        self._resuming_gameday_phase = record.get('phase')

        self.menu_state = 'gameday'
        self.state_manager.change_state('gameday_transition')

    def autosave_gameday_session(self, phase: str):
        """Persist the in-progress GameDay game so it can be resumed later.

        Called at each half-inning boundary (GameDayTransitionState). Best-effort:
        a save failure must never interrupt play.
        """
        if not (self.in_gameday_mode and self.gameday_manager is not None):
            return
        try:
            from strikefactor.data import gameday_sessions
            from strikefactor.data.pitch_database import PitchDatabaseService
            record = gameday_sessions.build_record(
                self.gameday_manager, phase,
                db_game_id=PitchDatabaseService.get_instance().current_game_id,
                challenges_remaining=self.challenge_manager.remaining_by_side())
            if self.series is not None:
                self.series.current = record
                self._save_series()
            else:
                gameday_sessions.upsert_session(record)
        except Exception as e:
            print(f"[gameday] autosave_gameday_session failed: {e}")

    def _persist_gameday_challenges(self):
        """Save challenge usage even when the current half is not resumable."""
        if not (self.in_gameday_mode and self.gameday_manager is not None):
            return
        if self.series is not None:
            if self.series.current is not None:
                self.series.current['challenges_remaining'] = (
                    self.challenge_manager.remaining_by_side())
                self._save_series()
            return
        try:
            from strikefactor.data import gameday_sessions
            gameday_sessions.update_challenges_remaining(
                self.gameday_manager.session_uuid,
                self.challenge_manager.remaining_by_side())
        except Exception as e:
            print(f"[gameday] challenge balance save failed: {e}")

    def clear_gameday_session(self, session_id: str):
        """Remove a saved in-progress session (on completion or abandonment)."""
        if not session_id:
            return
        try:
            from strikefactor.data import gameday_sessions
            gameday_sessions.remove_session(session_id)
        except Exception as e:
            print(f"[gameday] clear_gameday_session failed: {e}")

    def enter_gameday_history(self):
        """Show the paginated list of completed GameDay games."""
        self.state_manager.change_state('gameday_history')

    def enter_gameday_resume(self):
        """Show the list of resumable in-progress GameDay games."""
        self.state_manager.change_state('gameday_resume')

    def enter_arcade_mode(self):
        """Enter Arcade mode (pitcher selection menu)."""
        self._db_end_game_if_open()
        self.in_gameday_mode = False
        self.gameday_manager = None
        self.current_gamemode = 0
        self.menu_state = 0
        self.state_manager.change_state('menu')

    def enter_sandbox_mode(self):
        """Enter Sandbox mode - show pitcher selection menu."""
        self._db_end_game_if_open()
        self.in_gameday_mode = False
        self.gameday_manager = None
        self.menu_state = 'sandbox_menu'
        self.current_gamemode = 0
        self.state_manager.change_state('sandbox_menu')

    def _enter_sandbox_gameplay(self, pitcher_name: str):
        """Enter sandbox gameplay with the selected pitcher."""
        self.pitcher_manager.set_current_pitcher(pitcher_name)

        # Reset game stats for fresh start
        self.game_stats.reset_game_stats()
        self._reset_review()
        self._begin_session("sandbox")
        self.scoreKeeper.reset()
        self.challenge_manager.reset_all()
        # Sandbox is for exploration — challenges are unlimited there.
        self.challenge_manager.set_unlimited(True)

        # Clear pitch data
        self.pitch_trajectories = []

        # Set cursor
        crosshair = create_pci_cursor()
        pygame.mouse.set_cursor(crosshair)

        # Begin a new sandbox session in the pitch DB.
        self._db_start_game("sandbox", pitcher_name=pitcher_name)

        # A new session starts with FIXED AIM off. Not in the state's enter(),
        # which also runs on the way back from the T view.
        self.state_manager.states['sandbox_gameplay'].reset_aim()

        self.menu_state = 'sandbox_gameplay'
        self.current_gamemode = 'sandbox_gameplay'
        self.state_manager.change_state('sandbox_gameplay')

    def _teardown_active_session(self):
        """Persist and clear everything tied to the session being left.

        Shared by every path that backs out of an in-progress game (mode
        select, Arcade menu, Sandbox menu) so no one path forgets to flush
        the AI/profile or close the DB game.
        """
        # Before anything below resets the score or the difficulty it is
        # settled by, or closes its database row.
        if self.scenario is not None:
            self.settle_scenario()
        self.pitcher_manager.save_all_ai()
        if self.game_mode is not None:
            self._save_batter_profile_for_current_bucket()
        self._db_end_game_if_open()
        # After the save, which has to name this session's bucket.
        self.game_mode = None
        self.current_gamemode = 0
        self.inning_ended = False
        self.in_gameday_mode = False
        self.gameday_manager = None
        self.series = None
        self.pending_challenge = None
        # After the save above, which files the profile under the session's
        # difficulty. A resumed GameDay game played at its own.
        self.settings_manager.set_session_difficulty(None)
        # Reset game stats so a fresh game can be started
        self.game_stats.reset_game_stats()
        self._reset_review()
        # Clear fatigue stats if a pitcher has them
        if hasattr(self.current_pitcher, 'clear_fatigue_stats'):
            self.current_pitcher.clear_fatigue_stats()

    def return_to_mode_select(self):
        """Return to main mode selection menu."""
        self._teardown_active_session()
        self.menu_state = 'mode_select'
        self.state_manager.change_state('mode_select')

    def return_to_sandbox_menu(self):
        """Back out of a Sandbox session to the Sandbox pitcher-select menu."""
        self._teardown_active_session()
        self.menu_state = 'sandbox_menu'
        self.state_manager.change_state('sandbox_menu')

    def exit_to_menu(self):
        """MAIN_MENU hotkey: return to the menu belonging to the *current* mode.

        Sandbox and GameDay each have their own pitcher-select screen, so
        escaping out of either must land there rather than in the Arcade menu.
        `current_gamemode` stays `'sandbox_gameplay'` for the whole session,
        including detours through view-pitches/visualization.
        """
        if self.current_gamemode == 'sandbox_gameplay' or \
                self.state_manager.current_state_name in ('sandbox_gameplay', 'sandbox_menu'):
            self.return_to_sandbox_menu()
        elif self.in_gameday_mode:
            self.leave_gameday_game()
        else:
            self.set_menu_state(0)

    def set_menu_state(self, state):
        """Set the current menu state."""
        self.menu_state = state
        if state == 0:  # Returning to main menu
            self._teardown_active_session()
        self.state_manager.handle_menu_state_change(state)

    def toggle_view_pitches(self):
        self.request_review(view='zone')

    def toggle_track(self):
        """T: the quick full-screen pitch-flight view, in and out on one key.

        Deliberately not a Review view. Review (PitchViz) is the analytical
        workspace; this is the one-keypress glance at the inning's
        trajectories, so it is a plain state swap with no modal to close.
        """
        if self.state_manager.current_state_name == 'visualization':
            self._exit_track()
        else:
            self.set_menu_state('visualise')

    def _exit_track(self):
        # Gate on `inning_ended` alone — a walk-off ends the half-inning
        # without reaching 3 outs, and must not fall back into gameplay.
        if self.inning_ended:
            self.menu_state = 'inning_end'
            self.state_manager.change_state('inning_end')
        elif self.current_gamemode == 'sandbox_gameplay':
            self.menu_state = 'sandbox_gameplay'
            self.state_manager.change_state('sandbox_gameplay')
        else:
            # GameplayState.enter copies menu_state back into current_gamemode.
            self.menu_state = self.current_gamemode
            self.state_manager.change_state('gameplay')

    def toggle_batter_handedness(self):
        """Switch the batter's side of the plate and remember it."""
        self.batter.toggle_handedness()
        self.settings_manager.set_setting("batter_handedness",
                                          self.batter.get_handedness())

    def _apply_strikezone_setting(self):
        """Show the strike-zone outline, or hide it, per the saved setting.

        The setting chooses how the zone starts; the Z key still cycles the
        full outline / grid / heatmap sequence within a session.
        """
        shown = bool(self.settings_manager.get_setting("show_strikezone"))
        self.field_renderer.strikezonedrawn = (
            FieldRenderer.ZONE_OUTLINE if shown else FieldRenderer.ZONE_HIDDEN)

    def enter_settings_menu(self):
        """Enter the settings menu."""
        self.menu_state = 'settings'
        self.state_manager.change_state('menu')

    def exit_settings_menu(self):
        """Exit settings menu and return to the mode-select screen."""
        self.menu_state = 'mode_select'
        self.banner.hide_banner()
        self.state_manager.change_state('mode_select')

    def enter_stats(self):
        """Open the STATS screen (your Arcade history) from the main menu."""
        self.menu_state = 'stats'
        self.state_manager.change_state('stats')

    def exit_stats(self):
        """Back from STATS to the main menu.

        Not `return_to_mode_select`: STATS only reads, and there is no
        session to tear down, so nothing needs saving on the way out.
        """
        self.menu_state = 'mode_select'
        self.state_manager.change_state('mode_select')

    def set_difficulty(self, difficulty_level):
        """Set the difficulty level."""
        self.settings_manager.set_difficulty(difficulty_level)
        # Steer aggregates to the new (mode, difficulty) bucket so the
        # heatmap and triple-slash track the right partition immediately.
        mode, difficulty = self._current_bucket_key()
        self.field_renderer.set_active_bucket(mode, difficulty)

    def toggle_umpire_sound_setting(self):
        """Toggle umpire sound setting."""
        current = self.settings_manager.get_setting("umpire_sound")
        self.settings_manager.set_setting("umpire_sound", not current)

    def toggle_strikezone_setting(self):
        """Toggle strikezone display setting, and show the change at once."""
        current = self.settings_manager.get_setting("show_strikezone")
        self.settings_manager.set_setting("show_strikezone", not current)
        self._apply_strikezone_setting()

    def toggle_abs_setting(self):
        """Toggle MLB-style ABS ball/strike challenge system on or off."""
        current = self.settings_manager.get_setting("abs_enabled")
        self.settings_manager.set_setting("abs_enabled", not current)
        # If disabling mid-state, drop any in-flight challenge prompt so the
        # gameplay overlay stops drawing it immediately.
        if not self.settings_manager.get_setting("abs_enabled"):
            self.pending_challenge = None

    def toggle_pitch_location_setting(self):
        """Show or hide the ring where the last pitch crossed the plate.
        Read every frame it would be drawn, so nothing needs refreshing."""
        current = self.settings_manager.get_setting("show_pitch_location")
        self.settings_manager.set_setting("show_pitch_location", not current)

    def toggle_foul_animation_setting(self):
        """Toggle the foul-ball hit animation on or off. Read per-foul at
        trigger time, so no mid-game teardown is needed."""
        current = self.settings_manager.get_setting("foul_animation_enabled")
        self.settings_manager.set_setting("foul_animation_enabled", not current)

    def _draw_active_hud(self, surface):
        """Dispatch to the HUD selected by the current setting. Only renders
        on the gameplay-style states where the legacy scorebug also showed."""
        if self.state_manager.current_state_name not in (
            'gameplay', 'sandbox_gameplay', 'inning_end'
        ):
            return
        mode = self.settings_manager.get_hud_mode()
        if mode == "minimal":
            self.minimal_hud.draw(surface)
        elif mode == "broadcast":
            self.broadcast_hud.draw(surface)
        else:
            self.scorebug.draw(surface)

    def toggle_hud_mode(self):
        """Cycle Legacy → Broadcast → Minimal → Legacy."""
        new_mode = self.settings_manager.cycle_hud_mode()
        # Big field-drawn base diamond is redundant in broadcast/minimal —
        # both draw their own bases.
        self.field_renderer.show_bases = (new_mode == "legacy")

    def reset_settings(self):
        """Reset all settings to defaults."""
        self.settings_manager.reset_to_defaults()
        self.batter.set_handedness(self.settings_manager.get_batter_handedness())
        self._apply_strikezone_setting()
        if self.fullscreen != (self.settings_manager.get_display_mode() == "fullscreen"):
            self.toggle_fullscreen()

    def cycle_defense_strength(self):
        """Cycle sandlot -> minors -> league -> gold glove -> sandlot.

        Nothing live to refresh. The profile is resolved once per batted ball
        in `PitchSimulation._defense_profile`, so a change lands on the next
        ball in play and can never take effect mid-flight.
        """
        self.settings_manager.cycle_defense_level()

    def cycle_baserunning_mode(self):
        self.settings_manager.cycle_baserunning_mode()

    def cycle_display_fps(self):
        """Cycle through display FPS options."""
        self.settings_manager.cycle_display_fps()

    def cycle_engine_fps(self):
        """Cycle through engine FPS options."""
        self.settings_manager.cycle_engine_fps()

    def _setup_key_binding_callbacks(self):
        """Setup key binding system callbacks for various actions."""
        from strikefactor.key_binding_manager import KeyAction

        # Register callbacks for key actions
        self.key_binding_manager.register_callback(KeyAction.TOGGLE_UI, self.toggle_ui_visibility)
        self.key_binding_manager.register_callback(KeyAction.TOGGLE_STRIKEZONE, lambda: self.field_renderer.toggle_strikezone_mode())
        self.key_binding_manager.register_callback(KeyAction.TOGGLE_SOUND, self.toggle_umpire_sound_setting)
        self.key_binding_manager.register_callback(KeyAction.TOGGLE_BATTER, self.toggle_batter_handedness)
        self.key_binding_manager.register_callback(KeyAction.QUICK_PITCH, self.quick_pitch)
        self.key_binding_manager.register_callback(KeyAction.VIEW_PITCHES, self.toggle_view_pitches)
        self.key_binding_manager.register_callback(KeyAction.MAIN_MENU, self.exit_to_menu)
        self.key_binding_manager.register_callback(KeyAction.TOGGLE_TRACK, self.toggle_track)
        self.key_binding_manager.register_callback(KeyAction.CHALLENGE, self.request_abs_challenge)
        self.key_binding_manager.register_callback(KeyAction.TOGGLE_HUD_MODE, self.toggle_hud_mode)
        self.key_binding_manager.register_callback(KeyAction.SWING_REPLAY, self.request_swing_replay)
        self.key_binding_manager.register_callback(KeyAction.FIELDING_REPLAY, self.request_fielding_replay)

    def enter_key_bindings_menu(self):
        """Enter key bindings configuration menu."""
        self.menu_state = 'key_bindings'
        self.state_manager.guard_clicks()
        self.key_rebind_error = None

    def exit_key_bindings_menu(self):
        """Exit key bindings menu back to settings."""
        self.menu_state = 'settings'
        self.state_manager.guard_clicks()
        self.key_rebind_action = None  # Cancel any active rebind
        self.key_rebind_error = None

    def reset_key_bindings(self):
        """Reset all key bindings to defaults."""
        self.key_binding_manager.reset_to_defaults()
        self.key_rebind_error = None

    def start_key_rebind(self, action):
        """Arm the next keypress to rebind ``action``.

        The 'press a key' prompt is drawn by KeyBindingsPanel from this state
        rather than written into a button's label, so there is one place that
        knows what a row looks like.
        """
        self.key_rebind_action = action
        self.key_rebind_error = None

    def toggle_ui_visibility(self):
        """H: hide or show the HUD and Sandbox's sidebar.

        The HUDs carry their own flag; the sidebar reads the key binding
        manager's when it draws. Nothing else is chrome: menus and the
        inning-end CONTINUE are not affected.
        """
        new_visibility = not self.key_binding_manager.is_ui_visible()
        self.key_binding_manager.set_ui_visibility(new_visibility)
        self.scorebug.visible = new_visibility
        self.broadcast_hud.visible = new_visibility
        self.minimal_hud.visible = new_visibility

    def quick_pitch(self):
        """Quick pitch action via key binding (Arcade/GameDay + Sandbox)."""
        if not hasattr(self, 'state_manager'):
            return
        state = self.state_manager.current_state
        if state is None or state.__class__.__name__ not in (
                'GameplayState', 'SandboxGameplayState'):
            return
        if getattr(state, 'pitch_simulation', None) is None:
            state._initiate_pitch()

    def complete_key_rebind(self, new_key):
        """Complete the key rebinding process."""
        if getattr(self, 'key_rebind_action', None) is None:
            return

        if self.key_binding_manager.is_key_available(
                new_key, exclude_action=self.key_rebind_action):
            self.key_binding_manager.bind_key(self.key_rebind_action, new_key)
            self.key_rebind_error = None
        else:
            # Collisions report on the key-bindings screen itself. They used
            # to go through show_banner, i.e. the shared 80px label — the same
            # hierarchy inversion the difficulty description had.
            from strikefactor.key_binding_manager import KeyAction
            key_name = self.key_binding_manager.get_key_name(new_key)
            for action in KeyAction:
                if self.key_binding_manager.get_key_for_action(action) == new_key:
                    used_by = self.key_binding_manager.get_action_name(action)
                    break
            else:
                used_by = {pygame.K_w: "Contact Swing", pygame.K_e: "Power Swing",
                           pygame.K_F11: "Fullscreen"}.get(new_key, "another action")
            self.key_rebind_error = f"{key_name} is already bound to {used_by}"

        self.key_rebind_action = None

    def _display_pitch_results(self, outcome: str, pitchtype: str, speed_mph: float):
        """Display pitch results on the scorebug."""
        self.scorebug.set_last_pitch(pitchtype, speed_mph, outcome)

    # ------------------------------------------------------------------
    # ABS challenge system
    # ------------------------------------------------------------------

    def snapshot_for_abs(self):
        """Capture mutable state needed to roll back an umpire's call."""
        import copy
        snap = {
            'game_stats': copy.deepcopy(self.game_stats),
            'scoreKeeper': copy.deepcopy(self.scoreKeeper),
            'inning_ended': self.inning_ended,
            'menu_state': self.menu_state,
            'state_name': self.state_manager.current_state_name,
        }
        if self.gameday_manager is not None:
            snap['gameday'] = {
                'player_score': self.gameday_manager.player_score,
                'opponent_score': self.gameday_manager.opponent_score,
                '_current_half_runs': self.gameday_manager._current_half_runs,
                'current_outs': self.gameday_manager.current_outs,
                '_consecutive_hits': self.gameday_manager._consecutive_hits,
                'player_consecutive_hits': self.gameday_manager.player_consecutive_hits,
                'event_log_len': len(self.gameday_manager.event_log),
                'is_walkoff': self.gameday_manager.is_walkoff,
                'game_over': self.gameday_manager.game_over,
                'opponent_pitcher_stats': copy.deepcopy(self.gameday_manager.opponent_pitcher_stats),
                'player_pitcher_stats': copy.deepcopy(self.gameday_manager.player_pitcher_stats),
                'player_inning_scores': list(self.gameday_manager.player_inning_scores),
                'opponent_inning_scores': list(self.gameday_manager.opponent_inning_scores),
            }
        snap['field_renderer'] = {
            'total_at_bats': getattr(self.field_renderer, 'total_at_bats', 0),
            'total_walks': getattr(self.field_renderer, 'total_walks', 0),
            'hit_records_len': len(getattr(self.field_renderer, 'hit_records', [])),
        }
        return snap

    def restore_for_abs(self, snap):
        """Roll the game back to the snapshot and cancel any scheduled side effects.

        Only what the *call* decided is rolled back. The snapshot is taken at
        the call, but a challenge can only be made after the pitch has
        finished — so `PitchSimulation.cleanup` has already run, and what it
        recorded about the pitch itself (that it was thrown, what type it was,
        the history the AI sequences from) is true whichever way the call
        goes. `last_pitch_type_thrown`, `pitch_history`, `current_pitches`,
        `current_state` and the heatmap's `total_pitches` used to be restored
        here too, which erased the pitch from the history and the pitch count
        and put the AI's state back to before it was thrown. `current_state`
        does depend on the count; `_reverse_last_call` recomputes it once the
        corrected call is applied.

        The pitch's trail (`last_pitch_information`) is not restored either.
        `cleanup` appends that same list to `pitch_trajectories`, which is
        what the T view draws. Restoring it used to swap in the snapshot's
        copy, so the recolour landed on the copy and T kept the umpire's
        colour. `_recolor_trail_for_call` now recolours the list in place.
        """
        import copy
        src = snap['game_stats']
        for attr in ('strikes', 'balls', 'currentballs', 'currentstrikes',
                     'currentouts', 'currentstrikeouts', 'currentwalks',
                     'homeruns_allowed', 'hits', 'pitchnumber',
                     'first_pitch_thrown', 'pitch_chosen'):
            if hasattr(src, attr):
                setattr(self.game_stats, attr, getattr(src, attr))

        # The whole ScoreKeeper, cloned as a single object so the same
        # Runner stays the same instance everywhere it is held. That includes
        # the scorer's reconstruction: a walk the review takes away must take
        # its earned runs with it.
        self.scoreKeeper.restore_from(snap['scoreKeeper'])

        self.inning_ended = snap['inning_ended']

        # If the call moved us to a different state (e.g. inning_end after a
        # strike-3 walkoff), walk back to where we were when the pitch ended.
        if snap.get('state_name') and self.state_manager.current_state_name != snap['state_name']:
            self.menu_state = snap.get('menu_state', self.menu_state)
            self.state_manager.change_state(snap['state_name'])

        if 'gameday' in snap and self.gameday_manager is not None:
            gd = snap['gameday']
            self.gameday_manager.player_score = gd['player_score']
            self.gameday_manager.opponent_score = gd['opponent_score']
            self.gameday_manager._current_half_runs = gd['_current_half_runs']
            self.gameday_manager.current_outs = gd['current_outs']
            self.gameday_manager._consecutive_hits = gd['_consecutive_hits']
            self.gameday_manager.player_consecutive_hits = gd['player_consecutive_hits']
            self.gameday_manager.event_log = self.gameday_manager.event_log[:gd['event_log_len']]
            self.gameday_manager.is_walkoff = gd['is_walkoff']
            self.gameday_manager.game_over = gd['game_over']
            # In place: the pitcher on the mound holds his own `PitcherStats`
            # for fatigue (`Pitcher.set_fatigue_stats`), and swapping in
            # copies left him reading one the manager no longer updates.
            for live, saved in ((self.gameday_manager.opponent_pitcher_stats,
                                 gd['opponent_pitcher_stats']),
                                (self.gameday_manager.player_pitcher_stats,
                                 gd['player_pitcher_stats'])):
                for name, stats in saved.items():
                    if name in live:
                        live[name].__dict__.update(copy.deepcopy(stats.__dict__))
                    else:
                        live[name] = copy.deepcopy(stats)
                for name in set(live) - set(saved):
                    del live[name]
            self.gameday_manager.player_inning_scores = list(gd['player_inning_scores'])
            self.gameday_manager.opponent_inning_scores = list(gd['opponent_inning_scores'])

        fr = snap['field_renderer']
        if hasattr(self.field_renderer, 'total_at_bats'):
            self.field_renderer.total_at_bats = fr['total_at_bats']
        if hasattr(self.field_renderer, 'total_walks'):
            self.field_renderer.total_walks = fr['total_walks']
        if hasattr(self.field_renderer, 'hit_records'):
            self.field_renderer.hit_records = self.field_renderer.hit_records[:fr['hit_records_len']]

        # Cancel scheduled side effects from the original (now-undone) call.
        self.banner._pending_banner = None
        self.banner.hide_banner()
        if hasattr(self.sound_manager, 'pending_sounds'):
            self.sound_manager.pending_sounds = []

    def dispatch_ball_call(self, pitchtype, speed_mph, ball_y, *, with_sound=True):
        """Apply a ball call against the current game state. Mirrors
        PitchSimulation._handle_ball_call but without sim-local fields, so
        the ABS reversal can use it."""
        self.balls += 1
        if with_sound and self.umpsound:
            if ball_y > config.ZONE_BOTTOM:
                self.sound_manager.schedule_sound('ball_low', delay=450)
            else:
                self.sound_manager.schedule_sound('ball', delay=450)
        self.currentballs += 1
        self.pitchnumber += 1

        if self.currentballs == 4:
            self.currentwalks += 1
            self.field_renderer.record_walk()
            score_before = self.scoreKeeper.get_score() if self.in_gameday_mode else 0
            self.scoreKeeper.update_walk_event(outs=self.currentouts)
            runs_scored = self.scoreKeeper.get_score() - score_before
            self._display_pitch_results("WALK", pitchtype, speed_mph)
            self.banner.schedule_banner("WALK", delay=450)
            if self.in_gameday_mode and self.gameday_manager is not None:
                self.gameday_manager.record_player_at_bat(
                    'WALK', runs_scored=runs_scored,
                    play=self.scoreKeeper.last_play,
                    charges=self.scoreKeeper.take_charges(),
                )
                self._abs_check_walkoff()
            self.currentstrikes = 0
            self.currentballs = 0
            self.pitchnumber = 0
        else:
            self._display_pitch_results("BALL", pitchtype, speed_mph)

    def dispatch_strike_call(self, pitchtype, speed_mph, *, with_sound=True,
                              was_swung=False):
        """Apply a strike call. Mirrors PitchSimulation._handle_strike_call."""
        self.strikes += 1
        self.pitchnumber += 1
        self.currentstrikes += 1

        if with_sound and not was_swung and self.umpsound:
            if self.currentstrikes == 3:
                self.sound_manager.schedule_sound('strike3', delay=450)
            else:
                self.sound_manager.schedule_sound('strike', delay=450)

        label = "SWINGING STRIKE" if was_swung else "CALLED STRIKE"

        if self.currentstrikes == 3:
            self.currentstrikeouts += 1
            self.currentouts += 1
            self.field_renderer.record_at_bat()
            self._display_pitch_results(label, pitchtype, speed_mph)
            self.banner.schedule_banner("STRIKEOUT", delay=450)
            if self.in_gameday_mode and self.gameday_manager is not None:
                self.gameday_manager.record_player_at_bat(
                    'STRIKEOUT', runs_scored=0
                )
            self.pitchnumber = 0
            self.currentstrikes = 0
            self.currentballs = 0
        else:
            self._display_pitch_results(label, pitchtype, speed_mph)

    def _abs_check_walkoff(self):
        """Trigger walkoff handling after an ABS-applied walk in gameday."""
        if (self.in_gameday_mode and self.gameday_manager is not None
                and self.gameday_manager.check_walkoff()):
            # check_walkoff() already commits the walk-off half-inning's runs to
            # player_inning_scores; don't append them a second time.
            self.banner.show_banner("WALK-OFF WIN!", typing_speed=0.05)
            self.inning_ended = True
            self.menu_state = 'inning_end'
            self.state_manager.change_state('inning_end')

    def open_abs_challenge_window(self, *, ball_xy, original_call, truth_strike,
                                   trajectory, pitchtype, speed_mph, snapshot):
        """Called by PitchSimulation right after the call commits. Stores the
        pre-commit snapshot so the call can be fully reversed within the
        challenge window (including terminal walks / strikeouts)."""
        # Respect the user setting — if ABS is off, never open a window.
        if not self.settings_manager.get_setting("abs_enabled"):
            self.pending_challenge = None
            return

        if self.in_gameday_mode and self.gameday_manager is not None:
            side = "away" if self.gameday_manager.is_top_inning else "home"
        else:
            side = "home"

        # No window if the side has no challenges left.
        if not self.challenge_manager.can_challenge(side):
            self.pending_challenge = None
            return

        self.pending_challenge = {
            'opened_at': pygame.time.get_ticks(),
            'ball_xy': ball_xy,
            'original_call': original_call,
            'truth_strike': bool(truth_strike),
            'trajectory': trajectory,
            'pitchtype': pitchtype,
            'speed_mph': speed_mph,
            'side': side,
            'snapshot': snapshot,
        }

    def _challenge_window_active(self):
        from strikefactor.config import CHALLENGE_WINDOW_MS
        if not self.pending_challenge:
            return False
        elapsed = pygame.time.get_ticks() - self.pending_challenge['opened_at']
        return elapsed <= CHALLENGE_WINDOW_MS

    def challenge_seconds_remaining(self):
        from strikefactor.config import CHALLENGE_WINDOW_MS
        if not self.pending_challenge:
            return 0.0
        elapsed = pygame.time.get_ticks() - self.pending_challenge['opened_at']
        return max(0.0, (CHALLENGE_WINDOW_MS - elapsed) / 1000.0)

    def clear_pending_challenge(self):
        """Called when the next pitch starts (window closes)."""
        self.pending_challenge = None

    def request_abs_challenge(self):
        """Triggered by the CHALLENGE key. Runs the overlay synchronously."""
        if not self._challenge_window_active():
            return
        pc = self.pending_challenge
        side = pc['side']
        if not self.challenge_manager.can_challenge(side):
            self.pending_challenge = None
            return

        # Project the post-call count for the banner.
        snap_stats = pc['snapshot']['game_stats']
        pre_b = snap_stats.currentballs
        pre_s = snap_stats.currentstrikes
        truth_call = "strike" if pc['truth_strike'] else "ball"
        overturned = (truth_call != pc['original_call'])
        # Whichever way the review goes, the call that stands is the true one,
        # applied to the count the pitch was thrown on. An upheld call used to
        # read the live count instead — which an upheld strike three or ball
        # four had already reset, so CALL CONFIRMED showed "0-0".
        post_count = self._count_after_call_label(truth_call, pre_b, pre_s)

        self.abs_overlay.trigger(
            ball_xy=pc['ball_xy'],
            original_call=pc['original_call'],
            truth_strike=pc['truth_strike'],
            trajectory=pc['trajectory'],
            pre_balls=pre_b,
            pre_strikes=pre_s,
            pitch_label=f"{pc['pitchtype']}  {pc['speed_mph']:.0f} MPH",
            post_count_label=post_count,
        )
        self._run_abs_overlay_loop()

        # Consume challenge (retain on success).
        self.challenge_manager.consume(side, successful=overturned)
        if not overturned and getattr(self, 'in_gameday_mode', False):
            self._persist_gameday_challenges()

        final_outcome = self._reverse_last_call() if overturned else None
        self._record_abs_challenge(pc, overturned, final_outcome)

        self.pending_challenge = None

    def _record_abs_challenge(self, pc, overturned, final_outcome):
        """Put the verdict on the challenged pitch's records: its Review
        entry and its DB row.

        Review gets the verdict either way, so the replay shows the call as
        "BALL (OVERTURNED)" or "STRIKE (UPHELD)". The outcome itself has
        already been revised by `_reverse_last_call` on an overturn.

        The row was written before the challenge could be made (see
        `PitchSimulation.cleanup`), which handed its id to `pc`. On an
        overturn the row takes the call as it now stands, and the runs that
        call scored or unscored — a bases-loaded walk given or taken away —
        with the earned runs beside them.
        """
        store = getattr(self, 'review_store', None)
        if store is not None:
            store.mark_abs_verdict(pc.get('review_id'),
                                   "OVERTURNED" if overturned else "UPHELD")

        pitch_id = pc.get('pitch_id')
        if pitch_id is None:
            return
        runs = earned = None
        if overturned and final_outcome is not None:
            before = pc['snapshot']['scoreKeeper']
            runs = max(0, self.scoreKeeper.get_score() - before.get_score())
            earned = max(0, self.scoreKeeper.get_earned_runs()
                         - before.get_earned_runs())
        from strikefactor.data.pitch_database import PitchDatabaseService
        PitchDatabaseService.get_instance().amend_abs_challenge(
            pitch_id,
            overturned=overturned,
            outcome=final_outcome,
            is_strike=bool(pc['truth_strike']),
            runs_scored_on_pitch=runs,
            earned_runs_on_pitch=earned,
        )

    def _run_abs_overlay_loop(self):
        """Synchronous render loop for the overlay. Mirrors PitchSimulation.run.
        Drains input during the animation; once the overlay enters its
        wait-for-dismiss state, SPACE/ENTER (or mouse click) closes it."""
        clock = self.clock
        screen = self.screen
        while self.abs_overlay.is_active():
            time_delta = clock.tick_busy_loop(60) / 1000.0
            screen.fill("black")
            if self.state_manager.current_state is not None:
                self.state_manager.current_state.render(screen)
            self._draw_active_hud(screen)
            self.abs_overlay.update(int(time_delta * 1000))
            self.abs_overlay.render(screen)
            self.banner.draw()
            self.flip_display()

            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    # Close the overlay AND re-post the quit so the main loop
                    # actually exits — otherwise the window can't be closed
                    # while a challenge overlay is on screen.
                    self.abs_overlay.dismiss()
                    pygame.event.post(event)
                elif event.type in (pygame.VIDEORESIZE, pygame.WINDOWRESIZED):
                    self._update_scaling()
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_F11:
                    self.toggle_fullscreen()
                elif (event.type == pygame.KEYDOWN
                      and self.abs_overlay.is_waiting_for_dismiss()
                      and event.key in (pygame.K_SPACE, pygame.K_RETURN,
                                        pygame.K_KP_ENTER, pygame.K_ESCAPE)):
                    self.abs_overlay.dismiss()
                elif (event.type == pygame.MOUSEBUTTONDOWN
                      and self.abs_overlay.is_waiting_for_dismiss()):
                    self.abs_overlay.dismiss()

    # ------------------------------------------------------------------
    # Review (V/R/F)
    # ------------------------------------------------------------------

    def _reset_review(self):
        self.review_store.clear()
        self.review_overlay.dismiss()
        self.last_swing = None
        self.last_fielding_play = None
        self._fielding_play_number = 0

    def request_review(self, *, view='zone', record_id=None, simulation=None):
        """V/R/F enter the same isolated, read-only workspace (T does not)."""
        if not can_review(self, simulation):
            return
        self.review_overlay.trigger(view=view, record_id=record_id)
        run_modal(self, self.review_overlay, simulation=simulation)

    def request_swing_replay(self):
        self.request_review(view='swing')

    def request_fielding_replay(self, *, simulation=None):
        self.request_review(view='fielding', simulation=simulation)

    def build_ai_state(self):
        """The pitch-selection AI's view of the game as it stands now.

        One definition, because two things build it: `PitchSimulation.cleanup`
        from the count a pitch left behind, and an ABS overturn from the count
        the corrected call leaves.
        """
        from strikefactor.ai.AI_2 import build_state
        return build_state(
            outs=self.currentouts,
            strikes=self.currentstrikes,
            balls=self.currentballs,
            runners=self.scoreKeeper.get_runners_on_base(),
            pitch_number_in_ab=self.pitchnumber,
            prev_pitch=self.last_pitch_type_thrown,
            handedness=self.batter.get_handedness(),
            score_diff=self.scoreKeeper.get_score(),
        )

    @staticmethod
    def _outcome_after_call(call, balls_before, strikes_before):
        """What a 'ball' or 'strike' call makes of this count, in the pitch
        record's vocabulary: 'walk' / 'ball' / 'strikeout' / 'strike'."""
        if call == "ball":
            return outcomes.WALK if balls_before >= 3 else "ball"
        return outcomes.STRIKEOUT if strikes_before >= 2 else "strike"

    @classmethod
    def _count_after_call_label(cls, call, balls_before, strikes_before):
        """The ABS banner's count after `call`: 'K', 'BB' or 'B-S'.

        Off `_outcome_after_call`, so the banner and the pitch's recorded
        outcome come from one rule.
        """
        result = cls._outcome_after_call(call, balls_before, strikes_before)
        if result == outcomes.STRIKEOUT:
            return "K"
        if result == outcomes.WALK:
            return "BB"
        if call == "ball":
            return f"{balls_before + 1}-{strikes_before}"
        return f"{balls_before}-{strikes_before + 1}"

    def _reverse_last_call(self):
        """Reverse the umpire's call after a successful challenge.
        Restores the pre-commit snapshot, then re-dispatches the opposite call
        silently (no umpire SFX, per ABS UX).

        Returns the pitch's outcome as the corrected call leaves it, or None
        if there was nothing to reverse. That one value is what the review
        store and the pitch's DB row are both revised to."""
        pc = self.pending_challenge
        if not pc or 'snapshot' not in pc:
            return None

        new_call = "strike" if pc['truth_strike'] else "ball"
        if new_call == pc['original_call']:
            return None

        # The count the call was made on — the snapshot is taken just before
        # the umpire's call commits, so this is exactly the count restored
        # and then re-called below.
        stats = pc['snapshot']['game_stats']
        final_outcome = self._outcome_after_call(
            new_call, stats.currentballs, stats.currentstrikes)

        # Roll the world back to just before the umpire's call.
        self.restore_for_abs(pc['snapshot'])

        # Apply the geometric truth as the new call. Silent — the user wants
        # no umpire voice line to play on overturn.
        if new_call == "ball":
            self.dispatch_ball_call(
                pc['pitchtype'], pc['speed_mph'], pc['ball_xy'][1], with_sound=False
            )
        else:
            self.dispatch_strike_call(
                pc['pitchtype'], pc['speed_mph'], with_sound=False, was_swung=False
            )

        # The pitch finished (and built the AI's next state) on the umpire's
        # count; the next pitch has to be chosen from the corrected one.
        self.current_state = self.build_ai_state()
        self._relearn_overturned_pitch(pc, final_outcome)

        # Review keeps the pitch identity through an ABS metadata revision.
        store = getattr(self, 'review_store', None)
        record = store.get(pc.get('review_id')) if store is not None else None
        if record is not None:
            store.revise_outcome(record.review_id, final_outcome.upper())

        self._recolor_trail_for_call(new_call)

        return final_outcome

    def _recolor_trail_for_call(self, call):
        """Paint the challenged pitch's plate markers in the colour of `call`.

        The same rule `PitchSimulation.cleanup` uses: every trail entry at the
        plate endpoint takes the call's colour. The labelled entries also take
        the call's name. This list is the one `cleanup` appended to
        `pitch_trajectories`, so the T view follows the corrected call.
        """
        trail = self.last_pitch_information
        if not trail:
            return
        color = outcomes.COLORS[call.upper()]
        last = trail[-1]
        for entry in trail:
            if entry[0] == last[0] and entry[1] == last[1]:
                entry[3] = color
                if entry[4]:
                    entry[4] = call

    def _relearn_overturned_pitch(self, pc, final_outcome):
        """Teach the pitch-selection AI this pitch again, from the call that stands.

        `cleanup` runs the Q-update before a challenge can be made, so it
        learned the umpire's call: that call's reward and the count it left.
        It kept what the update overwrote in `pc['ai_update']`. Put that back
        and learn the pitch again from the corrected outcome and count.
        """
        undo = pc.get('ai_update')
        if undo is None:
            return
        ai, state, action, entry = undo
        ai.restore_entry(state, action, entry)
        ai.update(state, action, self.current_state,
                  self.outcome_value.get(final_outcome, 0))

    def check_inning_end(self):
        """End the inning on the third out, or on a scenario's winning run."""
        if not self.inning_ended and (self.currentouts == 3 or self.scenario_won()):
            self.inning_ended = True

            # In gameday mode, player_score and _current_half_runs are kept in
            # sync incrementally by record_player_at_bat. The transition state
            # is responsible for calling end_half_inning().

            # Show inning end screen with continue button (both modes)
            self.menu_state = 'inning_end'
            self.state_manager.change_state('inning_end')
            
    def continue_to_summary(self):
        """Continue from inning end to summary or gameday transition."""
        if self.in_gameday_mode:
            self.menu_state = 'gameday_transition'
            self.state_manager.change_state('gameday_transition')
        else:
            self.menu_state = 100
            self.state_manager.change_state('summary')
            
    def run(self):
        """Main game loop."""
        running = True
        while running:
            display_fps = self.settings_manager.get_display_fps()
            time_delta = self.clock.tick(display_fps) / 1000.0
            
            # Process events
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                    break

                # Handle window resize
                if event.type in (pygame.VIDEORESIZE, pygame.WINDOWRESIZED):
                    self._update_scaling()
                    continue

                # F11 fullscreen toggle
                if event.type == pygame.KEYDOWN and event.key == pygame.K_F11:
                    self.toggle_fullscreen()
                    continue

                # Translate mouse events to internal coordinates
                if hasattr(event, 'pos'):
                    event = self._translate_mouse_event(event)

                # Results screens expose review without enabling gameplay's
                # quick-pitch/batter hotkeys there.
                if (event.type == pygame.KEYDOWN
                        and self.state_manager.current_state_name in ('summary', 'gameday_transition')):
                    review_view = view_for_key(self.key_binding_manager, event.key)
                    if review_view is not None:
                        self.request_review(view=review_view)
                        self._review_returned = False
                        break

                # Handle key binding events (only in gameplay-related states)
                _hotkey_states = {'gameplay', 'sandbox_gameplay',
                                  'visualization', 'inning_end'}
                if event.type == pygame.KEYDOWN:
                    # Check if we're waiting for a key rebind
                    if hasattr(self, 'key_rebind_action') and self.key_rebind_action is not None:
                        self.complete_key_rebind(event.key)
                        continue
                    elif self.state_manager.current_state_name in _hotkey_states:
                        # If a bound hotkey consumed the key (it may also have
                        # changed state), don't also forward the same keypress
                        # to the now-current state's handle_event.
                        if self.key_binding_manager.handle_key_down(event.key):
                            if self._review_returned:
                                self._review_returned = False
                                break  # discard the pre-modal event batch
                            continue
                elif event.type == pygame.KEYUP:
                    if self.state_manager.current_state_name in _hotkey_states:
                        self.key_binding_manager.handle_key_up(event.key)

                # Let state manager handle events
                if not self.state_manager.handle_event(event):
                    running = False
                    break
                if self._review_returned:
                    self._review_returned = False
                    break

            # Check for inning end only when in gameplay state (not sandbox mode - sandbox has unlimited outs)
            if self.state_manager.is_current_state('gameplay'):
                self.check_inning_end()
            
            # Update current state
            self.state_manager.update(time_delta)
            self.banner.update(time_delta)
            
            self._render_frame()

            # Scale and flip
            self.flip_display()

        # Cleanup
        self.cleanup()

    def _render_frame(self):
        """Draw one frame of the current state to the internal surface.

        The main loop's frame, stated once so `tools/ui_snapshots.py` dumps
        exactly what the player sees rather than its own idea of the layers.
        """
        self.screen.fill("black")
        self.state_manager.render(self.screen)
        # Draw whichever HUD the user has selected.
        self._draw_active_hud(self.screen)
        self.state_manager.render_overlay(self.screen)
        self.banner.draw()

    def cleanup(self):
        """Clean up resources."""
        print("Game shutting down...")

        # Save pitcher AI learning progress
        if hasattr(self, 'pitcher_manager'):
            print("Saving pitcher AI models...")
            self.pitcher_manager.save_all_ai()

        # Save final batting statistics before exit
        if hasattr(self, 'field_renderer'):
            print("Saving final batting statistics...")
            self.field_renderer.save_data()

        if getattr(self, 'scenario', None) is not None:
            self.settle_scenario()

        # What leaving a session through the menus does, done for closing the
        # window mid-session too: without it the profile lost everything since
        # its last 10-pitch save and the `games` row was never closed. A GameDay
        # game closed here can still be resumed — `resume_game` reopens the row.
        if getattr(self, 'game_mode', None) is not None:
            self._save_batter_profile_for_current_bucket()
        self._db_end_game_if_open()

def main():
    """Main entry point."""
    # Carry player data over from the old in-package layout the first time the
    # game starts with a data directory. Before Game(), which loads it.
    from strikefactor.data import legacy_layout
    copied = legacy_layout.migrate()
    if copied:
        print(f"Copied {len(copied)} item(s) of saved data from the old "
              f"in-package location into {paths.data_dir()} "
              f"(the originals are left in place).")
    print(f"Player data: {paths.data_dir()}")
    game = Game()
    game.run()
    pygame.quit()
    sys.exit()

if __name__ == "__main__":
    main()
