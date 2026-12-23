import random
from typing import TYPE_CHECKING

import pandas as pd
import pygame
import pygame.gfxdraw

from strikefactor import config, outcomes
from strikefactor.engine import contact_audio
from strikefactor.gameplay import bat_contact, bat_path, defense, spray
from strikefactor.pitchers.pitcher import count_state as pitch_count_state
from strikefactor.utils.physics import collision
from strikefactor.utils.pitch_physics import DEFAULT_CAMERA, PitchTrajectory, UmpireCamera

if TYPE_CHECKING:
    from strikefactor.main import Game

import pickle
import threading

from strikefactor.config import ABS_BALL_RADIUS, ABS_ZONE, CHALLENGE_WINDOW_MS, get_path

# The ball/strike model is loaded lazily and cached. Loading it at import time
# made importing this module (and so anything that touches gameplay) require
# the pickle on disk plus scikit-learn, which is what kept the gameplay layer
# out of reach of tests.
#
# The pickle itself is ~6 KB and unpickles in well under a millisecond, but it
# holds an SVC, so unpickling triggers the first `import sklearn.svm` of the
# process — ~680 ms of import chain. The only caller is _make_ball_strike_call,
# reached the first frame past plate arrival, so left to fire on its own that
# cost lands as a visible freeze on the first taken or swung-through pitch of a
# session (mid-swing-animation, for a whiff). prewarm() moves it off the
# critical path; the lock keeps a prewarm in flight from racing a real call
# into loading it twice.
_umpire_model = None
_umpire_model_lock = threading.Lock()
SWING_CUTOFF_MS = 100  # before plate arrival


def get_umpire_model():
    """Return the trained ball/strike SVC, loading it on first use."""
    global _umpire_model
    # Fast path: assignment is atomic, so a non-None read is always a fully
    # constructed model and needs no lock. Per-pitch calls never contend.
    if _umpire_model is not None:
        return _umpire_model
    with _umpire_model_lock:
        if _umpire_model is None:
            with open(get_path("ai/ai_umpire.pkl"), "rb") as f:
                _umpire_model = pickle.load(f)
    return _umpire_model


def _handle_window_event(game, event):
    """Honour the events every blocking pitch loop owes the window.

    Returns None when `event` is not one of them, "quit" for a QUIT — already
    re-posted so the outer loop exits; the caller must stop the pitch and
    return — and "handled" for a resize or F11, which are dealt with here.

    One function because two loops drain the queue during a pitch and only
    one of them used to do this. The ball-flight phase handled KEYDOWN and
    threw everything else away, so closing or resizing the window while a
    pitch was in the air was silently swallowed.
    """
    if event.type == pygame.QUIT:
        pygame.event.post(event)
        return "quit"
    if event.type in (pygame.VIDEORESIZE, pygame.WINDOWRESIZED):
        game._update_scaling()
        return "handled"
    if event.type == pygame.KEYDOWN and event.key == pygame.K_F11:
        game.toggle_fullscreen()
        return "handled"
    return None


class PitchSimulation:
    # What the banner *calls* an outcome, where that differs from what the
    # game *records* it as. The recorded vocabulary is load-bearing free
    # text — "REACHED ON ERROR" is matched by exact string in about a dozen
    # places that fail silently on an unknown value (see
    # tests/test_outcome_names.py), so it is renamed here, at the one seam
    # where an outcome becomes words on screen, and nowhere else. On screen
    # the play has already shown itself: the fielder wears a "!" at the
    # moment of the misplay (hit_animation._charge_error), so the banner
    # only has to name it.
    @staticmethod
    def _format_display_outcome(outcome):
        if not isinstance(outcome, str):
            return outcome
        return outcomes.DISPLAY_NAMES.get(outcome, outcome.replace("_", " "))

    def __init__(self, game, release_point, pitchername, speed_mph, pfx_x, pfx_z,
                 target_x, target_y, pitchtype):
        self.game: "Game" = game
        self.release_point = release_point
        self.pitchername = pitchername
        self.speed_mph = speed_mph
        self.pfx_x = pfx_x
        self.pfx_z = pfx_z
        self.pitchtype = pitchtype
        # 'L' / 'R', for the DB's pitcher_hand. Off the pitcher that threw it
        # rather than looked up by `pitchername`, which is not a roster key.
        self.pitcher_hand = getattr(self.game.current_pitcher, 'throws', None)

        # Camera for 3D -> 2D projection
        self.camera: UmpireCamera = DEFAULT_CAMERA

        # Convert screen-pixel targets to real-world feet at the plate
        self.target_x_ft, self.target_z_ft = self.camera.screen_to_world_at_plate(
            target_x, target_y
        )

        # Apply fatigue modifiers (GameDay mode)
        vel_mult, move_mult, mistake_chance = self.game.current_pitcher.get_fatigue_modifiers()
        self.game.hit_outcome_manager.timing_ease = (
            self.game.current_pitcher.get_timing_ease())
        effective_speed = speed_mph * vel_mult
        effective_pfx_x = pfx_x * move_mult
        effective_pfx_z = pfx_z * move_mult

        # Command outcome for this pitch (see Pitcher.get_pitch_target). A
        # hung pitch loses break as well as location — that combination is
        # what makes it punishable rather than just mislocated.
        self.pitch_intent = getattr(self.game.current_pitcher, 'last_intent', None)
        if self.pitch_intent is not None:
            if self.pitch_intent.break_mult != 1.0:
                effective_pfx_x *= self.pitch_intent.break_mult
                effective_pfx_z *= self.pitch_intent.break_mult
            self.intent_x_ft, self.intent_z_ft = self.camera.screen_to_world_at_plate(
                self.pitch_intent.intent_x, self.pitch_intent.intent_y
            )
        else:
            self.intent_x_ft = self.intent_z_ft = None

        # Mistake pitch: drift target toward center zone. Never on a pitch the
        # player aimed (Sandbox's FIXED AIM), which lands exactly on its spot.
        self.mistake_pitch = False
        if (not self._player_aimed() and mistake_chance > 0
                and random.random() < mistake_chance):
            # Center zone in feet: roughly x=0, z=2.8 (mid-zone height)
            self.target_x_ft = self.target_x_ft * 0.3  # Pull 70% toward center
            self.target_z_ft = self.target_z_ft * 0.3 + 2.8 * 0.7
            effective_pfx_x *= 0.5  # Reduced break on mistake pitches
            effective_pfx_z *= 0.5
            self.mistake_pitch = True

        # Store effective speed for display
        self.speed_mph = effective_speed

        # Get 3D release position from the current pitcher
        release_pos_3d = self.game.current_pitcher.release_pos_3d

        # Create 3D trajectory
        self.trajectory = PitchTrajectory.from_pitch_params(
            release_pos=release_pos_3d,
            speed_mph=effective_speed,
            pfx_x_inches=effective_pfx_x,
            pfx_z_inches=effective_pfx_z,
            target_x_ft=self.target_x_ft,
            target_z_ft=self.target_z_ft,
        )

        # Travel time from 3D physics (milliseconds)
        self.traveltime = self.trajectory.travel_time_ms

        # Initialize state from the original main_simulation method
        self.running = True
        self.game.first_pitch_thrown = True
        self.game.swing_started = 0
        self.game.batter.end_swing()
        # New pitch started → previous-pitch challenge window closes.
        if hasattr(self.game, 'clear_pending_challenge'):
            self.game.clear_pending_challenge()

        self._count_gameday_pitch()

        # Initialize ball at projected release position
        proj = self.camera.project(*release_pos_3d)
        if proj:
            self.game.ball = [proj[0], proj[1], self.trajectory.y0]
        else:
            self.game.ball = [self.release_point[0], self.release_point[1], self.trajectory.y0]

        self.soundplayed = 0
        self.sizz = False
        self.on_time = 0
        self.made_contact = "no_swing"
        self.contact_time = 0
        self.swing_type = 0
        self.pitch_results_done = False
        self.is_strike = False
        self.is_hit = False
        self.previous_state = self.game.current_state
        self.recording_state = 0

        # Pitch-data fields populated through the pitch lifecycle and
        # consumed by PitchDatabaseService.record_pitch in cleanup().
        self.swing_timing_diff_ms = None  # set in _handle_swing_input
        # Signed form of the same number: negative is early, positive is late.
        # The abs() above is what the DB has always stored, so it stays as it
        # is — widening it would change what every existing aggregate means.
        self.swing_timing_signed_ms = None
        # Swing reconstruction, consumed by SwingRecord in cleanup(). The bat
        # is the mouse cursor, and until these existed it was polled live
        # inside the contact frame and thrown away, so nothing after the fact
        # could say where the bat had been. swing_starttime is seeded here for
        # the same reason: it used to spring into existence only when a swing
        # happened, so every read of it needed a getattr.
        self.swing_starttime = None
        # The swing itself, and the sweep of it against this pitch. Both are
        # decided once, at commit, and everything after reads them.
        self.bat_swing = None
        self.contact = None
        # The cursor resolved against this pitch — see `bat_contact.aim_at_pitch`.
        self.swing_aim_ft = None
        # How much of the aim error the in-swing adjustment removed, recorded
        # at commit rather than read back later: difficulty can change between
        # the swing and the replay, and the replay must show the bat that was
        # swung.
        self.aim_assist = 0.0
        self.zone_size_mult = 1.0
        self.timing_window_mult = 1.0
        self.aim_screen_at_swing = None    # cursor when the swing was committed
        self.aim_screen_at_contact = None  # cursor when the bat arrived
        self.ball_screen_at_contact = None
        self.contact_quality = None       # mirrored from HitOutcomeManager.last_quality
        self.vertical_offset_in = None    # mirrored from HitOutcomeManager.last_vertical_offset
        # This batted ball's exit velocity, drawn **once** and shared by
        # everything that needs one: the flight physics (carry, hang time,
        # wall candidacy, the infield verdict), the contact sound, the DB and
        # the swing replay's readout. It used to be drawn twice — once inside
        # `HitAnimation` for the physics and again inside the sound, which is
        # the draw that reached the DB and the player. The two differed by
        # 3.5 mph sd on a contact swing, and on a power swing the animation's
        # call took the default `swing_type="contact"`, so the E key's
        # `EV_POWER_BONUS_MPH` reached the crack and the readout and never
        # once reached the ball.
        #
        # **"Once" means once, with no exception.** A home run kept one until
        # the carry model became deterministic: the sound was handed the
        # landing distance, read an EV back out of it and this attribute was
        # reassigned to the result. That was a defensible measurement while
        # `hit_animation` rolled its own distance bias, and a lossy round trip
        # the moment it stopped — it is assigned exactly once now, in
        # `_evaluate_contact`, and never again.
        self.exit_velocity_mph = None
        # This batted ball's launch angle, in degrees above horizontal. Read
        # **once**, here, off the contact (`Contact.launch_deg`, the vertical
        # half of the exit direction the collision stamped) and handed to
        # everything that flies or records the ball.
        #
        # It used to be drawn inside `_classify_batted_ball_type` and discarded
        # the instant the Statcast band was read off it — and then the carry
        # and the hang time looked the band's *centre* up in a table, so every
        # airborne ball in the game flew at exactly 14, 32 or 68 degrees. At
        # 100 mph that put a cliff at each band edge worth 116 ft of carry and
        # 2.25 s of hang time, crossed by a fifth of an inch of bat position.
        # Now the angle is the quantity and the band is just its name.
        self.launch_angle_deg = None
        # Batted-ball record, mirrored off the animation once it resolves (see
        # _finalize_batted_ball). Type is classified at contact, upstream of
        # any fielding decision, which is what makes it usable as an
        # independent slice; role and margin describe the play that decided
        # the outcome and stay None when no race was run.
        self.batted_ball_type = None
        self.fielder_role = None
        self.play_margin_s = None           # the infield throw-to-first race
        self.extra_base_margin_s = None     # the base race, on a ball that got through
        self.baserunning_outs = self.batter_final_base = self.tag_margin_s = None
        self.running_play_json = None
        self.baserunning_mode = None
        self._send_key_held = False
        self._retreat_key_held = False
        self._select_key_held = False
        # Which way the ball left the bat, pull-positive degrees. Set on every
        # bat-on-ball event including fouls — a foul has a direction and it is
        # often *why* it was a foul — and left None on a whiff, where there is
        # no ball to have a direction. Same shape as `exit_velocity_mph`.
        self.spray_angle_deg = None
        # Which way the ball **actually left**, pull-positive degrees, and not
        # the same question as `spray_angle_deg` above. On fair contact they
        # are the same number. On a foul they are not: a glancing blow
        # deflects the ball, so the bat's bearing is where it was *pointed*
        # and this is where it *went* (`spray.foul_departure_deg`).
        #
        # Resolved here, once, for the reason `_defense_profile` gives — the
        # animation gets a value, not a model to run — and because it has to
        # reach two consumers that must agree: `HitAnimation` flies it and the
        # swing replay draws it. It stays off the DB deliberately;
        # `spray_angle_deg` is a column about the *swing* and
        # `analysis.metrics.spray_vs_timing` reads it as one.
        self.departure_deg = None
        # Foul contact metrics, computed in _handle_foul_ball. Fouls never
        # run the hit pipeline, so last_quality is stale for them — these
        # are the foul's own numbers, shared by the sound and the animation.
        self._foul_quality = None
        self._foul_vertical_offset = None
        # And the foul's trajectory shape, classified once here from the same
        # launch angle a ball in play uses — the shape decides whether the
        # ball is popped up behind the plate or sprayed past a pole, so the
        # animation and the replay have to be told the same one. Kept off
        # `batted_ball_type` (and so off the DB),
        # which is only ever set on a ball in play; widening it would silently
        # change what every existing aggregate over that column means.
        self._foul_shape = None
        # What became of the foul (`outcomes.FOUL_RESULTS`): into the net or
        # the seats, on the ground, or — the one kind that is still live —
        # down where a fielder could reach it, in which case it was caught,
        # dropped, or fell in. None on anything that was not fouled off.
        self.foul_result = None
        self._foul_play = None            # the foul's HitAnimation, shown or not
        self.ai_umpire_strike = None      # set in _make_ball_strike_call (taken pitches only)
        self.truth_strike = None          # set in _make_ball_strike_call (taken pitches only)
        # Always False when the row is written: the challenge window is still
        # open then, so a verdict reaches the row afterwards, through
        # `Game._record_abs_challenge` -> `PitchDatabaseService.amend_abs_challenge`.
        self.abs_challenged = False
        self.abs_overturned = False
        self.runs_scored_on_pitch = 0     # filled in cleanup() from scoreKeeper delta
        self._score_before_pitch = self.game.scoreKeeper.get_score()
        # Earned runs the scorer credited on this pitch — its own delta, not
        # a share of the one above: a run can be ruled earned on a later
        # pitch than it scored on (`ScoreKeeper._settle`).
        self.earned_runs_on_pitch = 0
        self._earned_before_pitch = self.game.scoreKeeper.get_earned_runs()

        # Set when a hit is registered; the animation runs in place of
        # follow-through and defers the outcome banner until it finishes.
        # Player presses any key to advance once the banner is up.
        self.hit_animation = None
        self._fielding_recorder = None

        self.new_entry = {
            'Pitcher': self.pitchername, 'PitchType': self.pitchtype, 'FirstX': 0, 'FirstY': 0,
            'SecondX': 0, 'SecondY': 0, 'FinalX': 0, 'FinalY': 0, 'isHit': "false",
            'called_strike': False, 'foul': False, 'swinging_strike': False, 'ball': False, 'in_zone': False
        }

        self.new_data_entry = {
            'Pitcher': self.pitchername, 'PrevPitch': self.game.last_pitch_type_thrown,
            'Strikes': self.game.currentstrikes, 'Balls': self.game.currentballs, 'Outs': self.game.currentouts,
            'Handedness': self.game.batter.get_handedness(), 'RunnerFirst': self.game.scoreKeeper.isRunnerOnBase(1),
            'RunnerSecond': self.game.scoreKeeper.isRunnerOnBase(2), 'RunnerThird': self.game.scoreKeeper.isRunnerOnBase(3),
            'PitchResult': self.pitchtype,
        }

        self.game.last_pitch_information = []
        self.starttime = pygame.time.get_ticks()
        self.last_time = self.starttime
        self.windup = self.game.current_pitcher.get_windup()
        self.arrival_time = self.starttime + self.windup + self.traveltime

        # Stable identity exists before any result/record is published. Review
        # capture is separate from cleanup's AI, statistics and database writes.
        from strikefactor.gameplay.review_record import scope_for
        store = getattr(game, 'review_store', None)
        self.review_id = store.allocate_id() if store is not None else None
        self._review_scope = scope_for(game)
        self._review_handedness = self.new_data_entry['Handedness']
        self._review_count = (self.new_data_entry['Balls'], self.new_data_entry['Strikes'],
                              self.new_data_entry['Outs'])
        self._review_bases = tuple(game.scoreKeeper.get_bases())
        self._review_sample_times = []
        self._ball_sample_ms = 0.0

        # Get engine FPS setting for physics calculations
        self.engine_fps = self.game.settings_manager.get_engine_fps()

    def _count_gameday_pitch(self):
        """Count this pitch against GameDay's opposing pitcher, as it is thrown.

        Its speed and movement were already set from his fatigue before this
        one, so the next pitch is the first to feel it. The row records the
        count and fatigue entering this pitch. The count used to grow only
        when an at-bat ended, so fatigue and the recorded count stood still
        through every at-bat.
        """
        self.pitcher_pitch_count = self.pitcher_fatigue = None
        manager = getattr(self.game, 'gameday_manager', None)
        if getattr(self.game, 'in_gameday_mode', False) and manager is not None:
            stats = manager.get_active_pitcher_stats()
            self.pitcher_pitch_count, self.pitcher_fatigue = stats.pitch_count, stats.fatigue
            stats.record_pitch()

    def _player_aimed(self):
        """True for a pitch thrown at the player's spot (Pitcher.aimed_at)."""
        intent = getattr(self, 'pitch_intent', None)
        return intent is not None and intent.aimed_by == 'player'

    def run(self):
        self.game.banner.hide_banner()

        try:
            while self.running:
                self.update()
        finally:
            # The hit animation hides the cursor; every way out of the pitch
            # (Continue, a quit mid-play) hands it back to the batter here.
            pygame.mouse.set_visible(True)

    def update(self):
        """Main simulation update loop."""
        self.game.sound_manager.update()
        self.game.screen.fill("black")
        time_delta = self.game.clock.tick_busy_loop(self.engine_fps)/1000.0

        current_time = pygame.time.get_ticks()

        # Hit animation owns the frame once active — bypasses pitcher draw,
        # trajectory tracking, and the normal phase dispatch below.
        if self.hit_animation is not None:
            self._handle_hit_animation_phase(current_time, time_delta)
            return

        self.game.banner.draw()
        self.game.banner.update(time_delta)

        self.game.current_pitcher.draw_pitcher(self.starttime, current_time)

        if self.starttime + self.windup < current_time < self.arrival_time:
            pass  # loops tracking if needed

        # Update pitch trajectory
        self._update_pitch_trajectory(current_time)
        self._capture_bat_arrival(current_time)

        # Handle different phases of the pitch
        if current_time <= self.starttime + self.windup:
            self._handle_windup_phase(current_time)
        elif self._is_ball_in_flight(current_time):
            self._handle_ball_flight_phase(current_time)
        elif self._is_contact_time(current_time):
            self._handle_contact_phase(current_time)
        elif self._is_follow_through_time(current_time):
            self._handle_follow_through_phase(current_time)
        elif current_time > self.arrival_time + 700:
            self._finish_pitch()

    def _update_pitch_trajectory(self, current_time):
        """Update pitch trajectory tracking."""
        elapsed_time = current_time - self.last_time

        if elapsed_time >= 10 and current_time - self.starttime > self.windup or (current_time - self.starttime > self.windup and not self.pitch_results_done):
            self.last_time = current_time
            if current_time > self.starttime + self.traveltime + self.windup and hasattr(self, 'outcome') and self.outcome in ['FLYOUT', 'GROUNDOUT', 'LINEOUT', 'POP UP']:
                entry = [self.game.ball[0], self.game.ball[1], self.game.fourseamballsize, (198, 169, 251), "out"]  # Purple for outs
            elif current_time > self.starttime + self.traveltime + self.windup and self.is_hit:
                entry = [self.game.ball[0], self.game.ball[1], self.game.fourseamballsize, (71, 204, 252), "hit"]
            elif current_time > self.starttime + self.traveltime + self.windup and self.pitch_results_done and self.is_strike:
                entry = [self.game.ball[0], self.game.ball[1], self.game.fourseamballsize, (227, 75, 80), "strike"]
            elif current_time > self.starttime + self.traveltime + self.windup and self.pitch_results_done and not self.is_strike:
                entry = [self.game.ball[0], self.game.ball[1], self.game.fourseamballsize, (75, 227, 148), "ball"]
            else:
                # Use projected ball radius for trail size
                ball_y_world = self._get_world_y(current_time)
                proj_radius = self.camera.project_radius(ball_y_world)
                trail_size = max(4, min(11, int(proj_radius * 1.2)))
                entry = [self.game.ball[0], self.game.ball[1], trail_size, (255,255,255), ""]
            self._append_pitch_trace(entry)

        # Record trajectory points
        if self.recording_state == 0 and self.windup < (current_time - self.starttime) < self.windup + 200:
            self.recording_state += 1
            self.new_entry['FirstX'] = self.game.ball[0]
            self.new_entry['FirstY'] = self.game.ball[1]
        # 400 ms after release (was a fixed 1500 ms, which assumed every
        # pitcher's windup was 1100 ms).
        if self.recording_state == 1 and (current_time - self.starttime) > self.windup + 400:
            self.recording_state += 1
            self.new_entry['SecondX'] = self.game.ball[0]
            self.new_entry['SecondY'] = self.game.ball[1]

    def _append_pitch_trace(self, entry):
        self.game.last_pitch_information.append(entry)
        if hasattr(self, '_review_sample_times'):
            self._review_sample_times.append(self._ball_sample_ms)

    def _publish_review(self):
        """Publish once when values settle, without committing a pitch again."""
        store = getattr(self.game, 'review_store', None)
        if store is None or getattr(self, 'review_id', None) is None:
            return
        if store.get(self.review_id) is None:
            from strikefactor.gameplay.review_record import from_simulation
            record = from_simulation(self)
            store.publish(record)
            if record.swing is not None:
                self.game.last_swing = record.swing  # compatibility, never used to join views

    def _get_world_y(self, current_time):
        """Get the ball's real-world y coordinate (distance from plate) at current time."""
        time_since_release = (current_time - self.starttime - self.windup) / 1000.0
        if time_since_release < 0:
            return self.trajectory.y0
        _, y, _ = self.trajectory.position_at(time_since_release)
        return max(0, y)

    def _handle_windup_phase(self, current_time):
        """Handle pitcher windup phase."""
        self.game.batter.leg_kick(current_time, self.starttime + self.windup)
        self.game.field_renderer.draw_strikezone()
        self.game.field_renderer.draw_field(self.game.scoreKeeper.get_bases())
        self.game.flip_display()

    def _is_ball_in_flight(self, current_time):
        """Check if ball is in flight and available for hitting."""
        return ((current_time > self.starttime + self.windup
                and current_time < self.arrival_time
                and (self.on_time == 0 or (self.on_time > 0 and self.made_contact == "swung_and_miss")))
                or (self.on_time > 0 and current_time <= self.contact_time and self.made_contact == "no_swing"))

    def _handle_ball_flight_phase(self, current_time):
        """Handle ball flight phase with input detection."""
        if not self.sizz:
            self.sizz = True
            self.game.sound_manager.play('sizzle')

        for event in pygame.event.get():
            window = _handle_window_event(self.game, event)
            if window == "quit":
                self.running = False
                return
            if window:
                continue
            from strikefactor.key_binding_manager import KeyAction
            bindings = getattr(self.game, 'key_binding_manager', None)
            command_keys = {
                bindings.get_key_for_action(KeyAction.SEND_RUNNER) if bindings else pygame.K_g: '_send_key_held',
                bindings.get_key_for_action(KeyAction.RETREAT_RUNNER) if bindings else pygame.K_d: '_retreat_key_held',
                bindings.get_key_for_action(KeyAction.SELECT_RUNNER) if bindings else pygame.K_TAB: '_select_key_held',
            }
            if event.type in (pygame.KEYDOWN, pygame.KEYUP) and event.key in command_keys:
                setattr(self, command_keys[event.key], event.type == pygame.KEYDOWN)
                continue
            if event.type == pygame.KEYDOWN:
                if current_time < self.arrival_time - SWING_CUTOFF_MS:
                    self._handle_swing_input(event, current_time)

        self._draw_batter(current_time)
        self._update_ball_position(current_time)
        self.game.field_renderer.draw_strikezone()
        self.game.field_renderer.draw_field(self.game.scoreKeeper.get_bases())
        self.game.flip_display()

        # Ball reaching glove sound
        if ((current_time > (self.arrival_time - 30) and self.soundplayed == 0 and self.on_time == 0) or
            (current_time > self.contact_time and self.soundplayed == 0 and
             (self.on_time > 0 and self.made_contact == "swung_and_miss"))):
            self.game.sound_manager.glovepop()
            self.soundplayed += 1

    def _handle_swing_input(self, event, current_time):
        """Handle swing input from player."""
        if event.key == pygame.K_s and self.game.game_mode == 'sandbox':
            self.game.batter.preview_check(self.arrival_time)
            return
        # Only the first contact/power keypress of a pitch registers a swing.
        # Later keypresses (the flight phase keeps draining events until
        # contact) must be ignored, otherwise they re-stamp swing_starttime /
        # contact_time and shift the contact window of an already-committed
        # swing, corrupting its recorded timing and quality.
        if self.game.swing_started != 0 or event.key not in (pygame.K_w, pygame.K_e):
            return

        mousepos = self.game.get_mouse_pos()
        self.swing_starttime = pygame.time.get_ticks()
        self.aim_screen_at_swing = mousepos
        self.swing_type = 1 if event.key == pygame.K_w else 2

        # The whole swing is decided here, at the moment it is committed.
        #
        # It used to be decided in two places at two times: a timing grade
        # taken now, and a rectangle-versus-ball test taken 150 ms later
        # against the cursor *as it was then* — which let a player re-aim
        # during the swing. A real swing path cannot change once it has
        # started, and now neither can this one: the bat is built from the
        # cursor at commit and swept against the pitch's own trajectory.
        #
        # The cursor is resolved against the pitch before the bat is built.
        # A cursor is a ray: `bat_path` puts the barrel on it at the depth the
        # barrel reaches, which is in front of the plate (or just behind its
        # front edge on a pitch away), but the player is pointing at a ball
        # drawn all the way *to* the plate. The ball is not at that height
        # where the bat will be, and a bat and a ball have only 2.75 in of
        # tolerance between them — when the barrel met everything two feet
        # out, a perfectly aimed, perfectly timed swing fouled everything and
        # missed a curveball outright. `bat_contact.aim_at_pitch` translates
        # the cursor onto the barrel's depth, and `bat_path` still never sees
        # the pitch.
        #
        # `resolve_aim` does one further thing, and it is a different kind of
        # thing: it pulls the aim a difficulty-scaled fraction of the way toward
        # the ball — the adjustment a hitter makes once they have read the pitch,
        # capped at `bat_contact.MAX_ASSIST_FT` so a genuinely bad guess still
        # misses. The depth correction above is a bias the player could not have
        # seen; the assist shrinks an error they genuinely made. Don't let the
        # two be read as one thing: the first is a bug fix and the second is
        # game feel, and only the second belongs on a difficulty ladder.
        self.aim_assist = self.game.hit_outcome_manager.aim_assist()
        # Stamped at commit and carried on the record, so the replay can
        # re-sweep this swing to measure the timing it actually had. Re-reading
        # difficulty at replay time would show a window nobody swung in.
        self.zone_size_mult, self.timing_window_mult = (
            self.game.hit_outcome_manager.contact_multipliers(self.swing_type))
        self.swing_aim_ft = self.game.hit_outcome_manager.resolve_aim(
            DEFAULT_CAMERA.screen_to_world_at_plate(*mousepos),
            self.trajectory,
            self.game.batter.get_handedness(),
        )
        self.bat_swing = bat_path.swing(
            aim_ft=self.swing_aim_ft,
            handedness=self.game.batter.get_handedness(),
        )
        swing_start_s = (self.swing_starttime - self.starttime - self.windup) / 1000.0
        self.contact = self.game.hit_outcome_manager.resolve_swing(
            self.bat_swing, self.trajectory, swing_start_s, self.swing_type)
        self.on_time = self.game.hit_outcome_manager.swing_verdict(
            self.contact, self.swing_type)

        # When the barrel and the ball actually met, or when the barrel
        # reached its contact pose if they never did.
        #
        # Read off the *pitch* clock rather than by adding the swing's phase to
        # the keypress. The engine may have slid the swing to bring it to the
        # ball (`bat_contact.Contact.shift_s`) and the two clocks then differ
        # by exactly that much; `pitch_t_s` is when the ball was where the
        # contact says it was, which is the instant everything drawn has to
        # agree with. Identical to the old arithmetic whenever the shift is 0.
        if self.contact is not None:
            self.contact_time = int(self.starttime + self.windup
                                    + self.contact.pitch_t_s * 1000.0)
        else:
            self.contact_time = self.swing_starttime + bat_path.SWING_DURATION_MS

        # Capture timing diff for analytics regardless of contact result.
        # Swing-and-miss pitches still need a timing-diff signal to study
        # player skill — without this the field is null on every miss.
        self.swing_timing_signed_ms = self._signed_timing_ms()
        self.swing_timing_diff_ms = abs(self.swing_timing_signed_ms)

        # The batter swings at where the barrel is going, not at the cursor:
        # `batter.py` picks the cut swing whose barrel meets the ball nearest
        # there, and lands its contact sprite on `contact_time`.
        self.game.batter.start_swing(self._barrel_screen_at_contact(), self.contact_time,
                                     hit=self.contact is not None)
        self.game.swing_started = 1

    def _barrel_screen_at_contact(self):
        """Where on screen the barrel meets the ball: the ball itself when
        they meet, otherwise the sweet spot of the swing's contact pose."""
        point = self.contact.ball_ft if self.contact is not None else self.bat_swing.contact_ft
        x, y, _ = DEFAULT_CAMERA.project(*point)
        return x, y

    def _signed_timing_ms(self):
        """How far off the swing was, in ms. Negative early, positive late.

        Measured against the ball reaching **the barrel's own contact depth**,
        not the plate. The bat meets the ball out in front (over a foot on a
        pitch inside, where the bat is further round) or, on a pitch away, a
        little behind the plate's front edge, and grading a swing against the
        plate would report one that met the ball perfectly as early or late
        by the difference. The datum is the thing the player is actually
        racing.

        The one place this is computed. It used to be written out twice —
        abs()'d at swing input for the DB, and recomputed with its sign in
        `_compute_foul_contact_metrics` under a comment explaining why — so
        the sign existed but only fouls ever saw it.
        """
        if self.swing_starttime is None or self.bat_swing is None:
            return None
        swing_start_s = (self.swing_starttime - self.starttime - self.windup) / 1000.0
        return 1000.0 * bat_contact.timing_error_s(
            self.bat_swing, self.trajectory, swing_start_s)

    @property
    def barrel_depth_ft(self):
        """Feet in front of the plate where this swing's barrel arrives."""
        if self.bat_swing is None:
            return 0.0
        return self.bat_swing.contact_depth_ft

    def _capture_bat_arrival(self, current_time):
        """Record where the bat and ball were when the barrel got there.

        Runs for *every* swing, which is the point. A mistimed swing
        (`on_time == 0`) never reaches `_evaluate_contact` at all — the whiff
        is decided by timing alone, with no geometry test — so the swings a
        player most needs explained were the ones leaving no trace.
        """
        if self.swing_starttime is None or self.aim_screen_at_contact is not None:
            return
        if current_time < self.contact_time:
            return
        self.aim_screen_at_contact = self.game.get_mouse_pos()
        self.ball_screen_at_contact = (self.game.ball[0], self.game.ball[1])

    def _is_contact_time(self, current_time):
        """Check if it's contact evaluation time."""
        return (self.on_time > 0
                and current_time > self.contact_time
                and current_time <= self.arrival_time + 700
                and self.made_contact != "swung_and_miss")

    def _handle_contact_phase(self, current_time):
        """Handle contact evaluation phase."""
        # A slow display frame can skip the entire contact pose before
        # the cut to fielding. Show it on the first resolved frame, with
        # the marker at impact rather than the previous flight sample.
        self._draw_batter(current_time if self.pitch_results_done else self.contact_time)
        self.game.field_renderer.draw_strikezone()
        self.game.field_renderer.draw_field(self.game.scoreKeeper.get_bases())
        x, y = self._barrel_screen_at_contact() if self.contact else self.game.ball[:2]
        pygame.gfxdraw.aacircle(self.game.screen, round(x), round(y),
                               self.game.fourseamballsize, (255,255,255))
        self.game.flip_display()

        if not self.pitch_results_done:
            self._evaluate_contact()

        # Play contact sounds. Fouls and fair contact go through the same
        # exit-velocity model — the sample is chosen by how hard the ball
        # was struck, not by which branch we are in, so a scorched foul
        # cracks and a checked-swing tapper on the screws does not.
        if (current_time > self.contact_time and self.soundplayed == 0 and self.pitch_results_done):
            swing_type = "power" if self.swing_type == 2 else "contact"
            if self.on_time == 1:
                self.game.sound_manager.play_contact(
                    self._foul_quality, swing_type,
                    ev_mph=self.exit_velocity_mph)
                self.soundplayed += 1
            elif self.on_time == 2:
                # A home run reaches the sound as a *rung floor* and nothing
                # else. This used to hand over the animation's carry distance
                # instead, take an exit velocity back out of it, and write
                # that over `self.exit_velocity_mph` — the last place in the
                # game where a batted ball got a second EV. See the note above
                # `contact_audio.HOMERUN_MIN_SAMPLE`.
                self.game.hit_outcome_manager.play_hit_sound(
                    swing_type, ev_mph=self.exit_velocity_mph,
                    is_home_run=True)
                self.soundplayed += 1

    def _evaluate_contact(self):
        """Play out the contact resolved at swing commit.

        Nothing is decided here any more — `resolve_swing` swept the bat
        against the ball the moment the player committed, and this is the
        frame where that result becomes visible.
        """
        if self.contact is not None:
            # The bat's own bearing, for the DB. Where the ball actually went
            # is `self.departure_deg`, set on each of the two contact paths
            # below — the same number on fair contact, and the deflected one
            # on a foul.
            self.spray_angle_deg = self.contact.spray_deg
            # The GameDay hot streak, before the draw rather than after the
            # outcome. It used to multiply a home-run probability; it is an
            # exit-velocity bonus now, so a hitter who is seeing it well
            # squares the ball up better and that reaches the carry, the hang
            # time, the crack and the recorded EV through one channel instead
            # of a second model of the outcome. Set here because the draw
            # below is downstream of it — `_handle_successful_hit` used to set
            # it, which is after.
            self.game.hit_outcome_manager.momentum_bonus = (
                self.game.gameday_manager.get_player_momentum_bonus()
                if self.game.in_gameday_mode and self.game.gameday_manager
                else 0.0)
            # One draw, with the swing type that was actually used, before
            # anything is built from it. See `self.exit_velocity_mph`.
            self.exit_velocity_mph = (
                contact_audio.exit_velocity_mph(
                    self.game.hit_outcome_manager.contact_metrics(self.contact)[0],
                    "power" if self.swing_type == 2 else "contact")
                + self.game.hit_outcome_manager.hot_streak_ev_bonus_mph())
            # And the vertical direction, read once beside it. Both are
            # inputs to the same flight, so they are settled in the same place.
            self.launch_angle_deg = (
                self.game.hit_outcome_manager.launch_angle_deg(self.contact))

        if self.contact is None:
            self.made_contact = "swung_and_miss"
        elif self.on_time == 1:
            self._handle_foul_ball()
        elif self.on_time == 2:
            self._handle_successful_hit()

    def _compute_foul_contact_metrics(self):
        """Measure the foul's contact quality, offset and signed timing.

        Runs on every foul, not just animated ones: the contact sound is
        picked from `quality`, so gating this behind foul_animation_enabled
        would leave players with that setting off hearing one flat sample
        for every foul — the exact behaviour this refactor removes.
        Results are cached on self for _start_foul_animation to reuse.

        The foul's *direction* is no longer computed here. It used to be a
        `_foul_timing_norm` in [-1, 1] — the sign of the swing's timing error
        against a `_foul_spray_window` of hand-tuned milliseconds, which the
        animation turned into "pull side" or "opposite field". Both are gone:
        the ball has a real bearing now (`Contact.spray_deg`), the same one a
        fair ball gets, and a foul is simply one whose bearing fell outside the
        lines or whose contact was too glancing to matter. That comment's
        standing offer — *if it ever stops being cosmetic, measure it* — is
        what this is.
        """
        quality, vertical_offset = self.game.hit_outcome_manager.contact_metrics(
            self.contact)

        self._foul_quality = quality
        self._foul_vertical_offset = vertical_offset
        # The shape, and then the deflection — in that order, because a ball
        # popped almost straight up comes down behind the plate rather than
        # out past a pole. Both settled once, here, so the animation and the
        # swing replay are shown one foul rather than two.
        #
        # Through the classifier a ball in play uses, off the same launch
        # angle, not a second copy of either.
        self._foul_shape = self.game.hit_outcome_manager._classify_batted_ball_type(
            self.launch_angle_deg)
        self.departure_deg = spray.foul_departure_deg(
            self.contact.spray_deg, quality, self._foul_shape)

    def _handle_foul_ball(self):
        """A foul ball: a strike, unless somebody catches it.

        Most fouls are dead the moment they are hit — on the ground, into the
        net, into the seats — and their strike is charged now, as it always
        was. One that comes down where a fielder can reach it is live
        (`HitAnimation.live_foul`): the count waits for it, and caught it is a
        fly ball out, runners tagging and all.

        The animation is the one thing that decides which, off the ball's own
        flight, so it is built for every foul. With the foul animation
        switched off a live foul is still played, just out of sight and to
        the end, and only its result is shown.
        """
        self._compute_foul_contact_metrics()
        self.outcome = 'foul'
        self.game.strikes += 1
        self.made_contact = "fouled"
        self.pitch_results_done = True
        self.game.pitchnumber += 1
        animate = self.game.settings_manager.get_setting("foul_animation_enabled")
        anim = self._build_foul_animation(watched=animate)
        self._foul_play = anim
        self.foul_result = anim.foul_result
        if anim.live_foul:
            self._pending_hit_score_before = (
                self.game.scoreKeeper.get_score() if self.game.in_gameday_mode else 0)
        else:
            self._charge_foul_strike()
        if animate:
            self._start_foul_animation(anim)
        elif anim.live_foul:
            self._resolve_foul_out_of_sight(anim)
        else:
            self.game._display_pitch_results("FOUL", self.pitchtype, self.speed_mph)

    def _charge_foul_strike(self):
        """The foul's strike: one, unless the batter already has two."""
        self.outcome = 'foul'
        self.is_strike = True
        self.new_entry['foul'] = True
        if self.game.currentstrikes < 2:
            self.game.currentstrikes += 1

    def _resolve_foul_out_of_sight(self, anim, step_ms=16.0, limit_ms=60000.0):
        """Play a live foul to the end without drawing it.

        The foul animation is off, but whether a foul fly is caught is decided
        by the defense getting to it, and nowhere else — so the play is run,
        frame by frame on the same clock, and only its result is shown. Nobody
        can press Send in a play they cannot see, so it is built with the
        runners on Auto (`_build_foul_animation`).
        """
        t = 0.0
        anim.update(t)
        while not anim.finished and t < limit_ms:
            t += step_ms
            anim.update(t)
        self._finalize_foul(anim, banner=anim.classified_outcome != "FOUL")

    def _handle_successful_hit(self):
        """Handle successful hit outcome."""
        self.game.strikes += 1
        self.made_contact = "hit"
        self.pitch_results_done = True
        self.game.pitchnumber += 1

        # Track score BEFORE hit for gameday mode (MUST be before calling hit_outcome_manager)
        score_before = self.game.scoreKeeper.get_score() if self.game.in_gameday_mode else 0

        # The momentum bonus was applied to this ball's exit velocity back in
        # `_evaluate_contact`, which is where the draw happens.
        #
        # One call for both swing types. They used to be two methods differing
        # only in a `swing_type` that fed the home-run roll's power bonus; with
        # the fence deciding home runs, the E key reaches it the way it has
        # always claimed to — through `EV_POWER_BONUS_MPH` on the exit velocity
        # drawn above, with the real swing type.
        hit_string = self.game.hit_outcome_manager.hit_outcome(
            self.contact,
            launch_deg=self.launch_angle_deg,
            ev_mph=self.exit_velocity_mph,
            handedness=self.game.batter.get_handedness(),
            outs=self.game.currentouts,
        )

        # Snapshot contact metrics for the DB record and the hit animation.
        contact_quality = self.game.hit_outcome_manager.last_quality
        contact_vertical_offset = self.game.hit_outcome_manager.last_vertical_offset

        # Mirror onto sim for the DB record. vertical_offset is in screen px;
        # the column name keeps "_in" for parity with future units cleanup.
        self.contact_quality = contact_quality
        self.vertical_offset_in = contact_vertical_offset
        # Classified at contact from (quality, offset), so it is set for home
        # runs too — those never reach _finalize_batted_ball, and a GB/FB
        # split that silently omitted every HR would be worse than none.
        self.batted_ball_type = self.game.hit_outcome_manager.last_batted_ball_type
        # A fair ball goes where the bat pointed it — there is no deflection
        # to apply, so the two bearings coincide. Set explicitly rather than
        # left to a default so both contact paths name it.
        self.departure_deg = self.contact.spray_deg

        # Unified contact result. HOME RUN is decided at contact (the ball
        # is aimed past the wall); everything else is deferred to the
        # animation, which resolves FLYOUT / GROUNDOUT / SINGLE / DOUBLE /
        # TRIPLE from fielder routing + interception.
        self._handle_contact_result(hit_string, score_before, contact_quality)

    def _handle_contact_result(self, hit_string, score_before=0, quality=0.0):
        """Unified ball-in-play path.

        For HOME RUN, the outcome is fully known at contact (the ball
        carries past the wall by definition) and the inline path advances
        runners, records stats, and fires the banner as the ball clears
        the yard. Watching the rest of the base tour is optional.

        For IN_PLAY — the generic ball-in-play outcome — the final result
        is whatever the animation resolves to: FLYOUT or GROUNDOUT if a
        fielder intercepts; SINGLE/DOUBLE/TRIPLE if the ball gets past
        them. We reset counts here (that fires regardless of resolution) and
        stash the inputs needed at finalize time; the rest is applied by
        _finalize_batted_ball once HitAnimation.classified_outcome is set.

        The at-bat waits for the resolution too. It used to be charged here
        on every contact, which charged one for a sacrifice fly (Rule
        9.02(a)(1) does not) — and whether a fly ball is a sacrifice is not
        known until it is caught and the runner has scored.
        """
        if hit_string == "HOME RUN":
            self.game.field_renderer.record_at_bat()
            self.is_hit = True
            self.game.hits += 1
            homerun_text = self.game.hit_outcome_manager.get_homerun_text()
            self.game.field_renderer.record_hit(
                self.game.ball[0], self.game.ball[1], hit_type=hit_string
            )
            if homerun_text != '':
                self.game.homeruns_allowed += 1
            banner_text = homerun_text if homerun_text != '' else hit_string
            self._start_hit_animation(hit_string, banner_text, quality)
            self.game._display_pitch_results(
                f"HIT - {self._format_display_outcome(hit_string)}",
                self.pitchtype,
                self.speed_mph,
            )
            self.new_entry['isHit'] = hit_string
            self.outcome = hit_string

            if self.game.in_gameday_mode:
                runs_scored = self.game.scoreKeeper.get_score() - score_before
                self.game.gameday_manager.record_player_at_bat(
                    hit_string, runs_scored=runs_scored,
                    play=self.game.scoreKeeper.last_play,
                    charges=self.game.scoreKeeper.take_charges(),
                )
                self._check_walkoff()
        else:
            # IN_PLAY — defer everything that depends on the final outcome.
            # is_hit / hits / currentouts are NOT touched here;
            # _finalize_batted_ball sets them based on the animation's
            # resolution.
            self._pending_hit_score_before = score_before
            # Placeholder; replaced with the classified outcome at finalize.
            self.outcome = hit_string
            self.new_entry['isHit'] = hit_string
            self._start_hit_animation(hit_string, banner_text=None,
                                      quality=quality)
            self.game._display_pitch_results("IN PLAY", self.pitchtype, self.speed_mph)

        # Reset pitch counts after contact (same as strikeout / walk).
        self.game.pitchnumber = 0
        self.game.currentstrikes = 0
        self.game.currentballs = 0

    def _finalize_batted_ball(self, anim=None):
        """Apply deferred state once the animation has classified the
        contact into its final outcome — FLYOUT, GROUNDOUT, SINGLE,
        DOUBLE, or TRIPLE. Wired as the on_complete callback for the
        unified IN_PLAY animation.

        `anim` is the play being finalized, which is `hit_animation` except
        for a caught foul played out of sight (`_resolve_foul_out_of_sight`),
        which never becomes the pitch's on-screen animation.
        """
        anim = anim if anim is not None else self.hit_animation
        # Safety fallback in case classification didn't run (animation
        # ended without resolving — shouldn't happen, but treat as SINGLE).
        classified = getattr(anim, 'classified_outcome', None) or "SINGLE"
        score_before = getattr(self, '_pending_hit_score_before', 0)

        # Mirror the animation's fielding record for the DB (schema v7). The
        # margin stays None unless a race actually decided the play, which is
        # the distinction that makes the column falsifiable: a ball nobody
        # fielded has no margin, and recording a 0.0 for it would put a spike
        # at dead-even in a distribution whose whole purpose is its shape.
        self.fielder_role = getattr(anim, 'fielder_role', None)
        timing = getattr(anim, 'play_timing', None)
        self.play_margin_s = timing.margin_s if timing is not None else None
        # The other race, for the ball that got past the infield. Its own
        # column, for the reason `play_margin_s` is only ever the throw to
        # first: the two are different races and share only their sign.
        self.extra_base_margin_s = getattr(anim,
                                           'extra_base_margin_s', None)

        # Three states, not two. Reaching on an error is neither an out nor a
        # hit, and the old binary put it in the `else` — crediting the batter
        # a hit, incrementing `game.hits`, and feeding it to the batting
        # heatmap as though they had earned it.
        running_result = getattr(anim, "running_result", None)
        control = getattr(anim, "baserunning", None)
        self.baserunning_mode = control.mode if control is not None else None
        if running_result is not None:
            import json
            from dataclasses import asdict
            payload = asdict(running_result)
            payload["schema_version"] = 5
            payload["control"] = asdict(control) if control is not None else None
            self.running_play_json = json.dumps(payload, separators=(",", ":"))
        running_outs = running_result.running_outs if running_result is not None else 0
        self.baserunning_outs = running_outs if running_result is not None else None
        self.batter_final_base = running_result.batter.final_base if running_result is not None else None
        race = getattr(anim, "_return_race", None)
        self.tag_margin_s = race.tag_margin_s if race is not None and race.kind == "tag" else None
        outs_before = self.game.currentouts
        is_out = classified in outcomes.BATTED_OUT_OUTCOMES
        is_error = classified in outcomes.ERROR_OUTCOMES
        is_hit = classified in outcomes.HIT_OUTCOMES
        if is_out:
            self.is_hit = False
            self.game.currentouts += 1
        elif is_error:
            self.is_hit = False
        elif is_hit:
            self.is_hit = True
            self.game.hits += 1
        else:
            self.is_hit = False

        self.game.currentouts += running_outs

        # Recolor the trail dot now that we know whether contact resolved
        # as a hit or an out. _start_hit_animation appended a placeholder
        # blue marker because resolution is deferred until the ball is
        # fielded; track-mode keys off pitch[-1][3], so update it here.
        # _finish_pitch later propagates this color to any in-flight entries
        # sharing the same plate coordinates.
        # All three off the shared palette rather than as literal copies —
        # the trail dot and the banner are the same fact drawn twice and have
        # to be the same colour.
        new_trail_color = (outcomes.OUT_COLOR if is_out
                           else outcomes.ERROR_COLOR if is_error
                           else outcomes.HIT_COLOR if is_hit else outcomes.OUT_COLOR)
        if self.game.last_pitch_information:
            last_entry = self.game.last_pitch_information[-1]
            if len(last_entry) >= 5 and last_entry[4] == "hit":
                last_entry[3] = new_trail_color

        # Advance runners + score. The scorer wants the outs before the play
        # (`currentouts` already counts this one), and for an error the out it
        # should have been — the reconstructed inning is built from it.
        if running_result is not None:
            play = self.game.hit_outcome_manager.apply_running_result(running_result, outs=outs_before)
        else:
            play = self.game.hit_outcome_manager.apply_classified_outcome(
                classified,
                outs=self.game.currentouts - (1 if is_out else 0),
                bases=getattr(anim, 'error_bases', 1),
                clean_outcome=getattr(anim, 'error_out', None),
            )
        # A sacrifice fly is a plate appearance and not an at-bat.
        if play.sacrifice_fly:
            self.game.field_renderer.record_sacrifice_fly()
        else:
            self.game.field_renderer.record_at_bat()

        # Hit-location stats only record actual hits — outs don't contribute
        # to the batting-zone heatmap.
        # `record_hit` increments `total_hits` unconditionally, so an error
        # must not reach it — the batting heatmap is a record of hits earned.
        if is_hit:
            self.game.field_renderer.record_hit(
                self.game.ball[0], self.game.ball[1], hit_type=classified
            )

        if self.game.in_gameday_mode:
            runs_scored = self.game.scoreKeeper.get_score() - score_before
            self.game.gameday_manager.record_player_at_bat(
                classified, runs_scored=runs_scored,
                play=play, charges=self.game.scoreKeeper.take_charges(),
            )
            # Any play that scores can win it — a sacrifice fly or an RBI
            # groundout included — whether its runners were played live
            # (`running_result`) or moved by the classified outcome.
            if not is_out or play.runs > 0:
                self._check_walkoff()

        # No sound here — the contact sound already played at impact via
        # play_hit_sound(), with selection driven by contact quality.
        # Playing again at the banner reveal would double-trigger the SFX.

        self.new_entry['isHit'] = classified
        self.outcome = classified

        display = running_result.display_name if running_result is not None else self._format_display_outcome(classified)
        if getattr(anim, "live_foul", False) and not (
                running_result is not None and running_result.double_play):
            # Recorded as the out it was; called what it was.
            display = outcomes.FOUL_OUT_DISPLAY
        if running_result is not None and running_result.batter_on_throw_base is not None:
            base = running_result.batter_on_throw_base
            where = "HOME" if base == 4 else f"{base}B"
            display += f" · TO {where} ON THROW"
        if running_outs and classified != outcomes.FIELDERS_CHOICE and not running_result.double_play:
            display += " · OUT ADVANCING"
        self.game.banner.show_banner(display)

    def _check_walkoff(self):
        """Check for walk-off win and flag a deferred game-end transition.

        We do NOT stop the simulation here — letting the contact/follow-through
        phases run out so the swing animation completes, the glove sound plays,
        and `_finish_pitch` -> `cleanup()` records the winning pitch for
        pitchviz. The state change is performed in `_finish_pitch` once the
        pitch has fully resolved.

        The "WALK-OFF WIN!" banner is owned by the celebration sequence in
        InningEndState — letting the hit/walk banner stay visible through
        the follow-through gives the celebration a natural first beat.
        """
        if (self.game.in_gameday_mode
                and self.game.gameday_manager.check_walkoff()):
            # check_walkoff() already committed the walk-off half-inning's runs
            # to player_inning_scores and cleared _current_half_runs — appending
            # here as well would add a phantom 0-run inning to the linescore and
            # to the saved history record.

            # Mark inning as ended so check_inning_end() doesn't double-process
            # and so view-pitches navigation routes back to inning_end, not
            # gameplay.
            self.game.inning_ended = True

            self._pending_walkoff = True

    def _is_follow_through_time(self, current_time):
        """Check if it's follow through time."""
        return (current_time > self.arrival_time
                and current_time <= self.arrival_time + 700
                and (self.on_time == 0 or (self.on_time > 0 and self.made_contact == "swung_and_miss")))

    def _handle_follow_through_phase(self, current_time):
        """Handle follow through phase and ball/strike calls."""
        if (current_time > self.contact_time and self.soundplayed == 0 and
            (self.on_time > 0 and self.made_contact == "swung_and_miss")):
            self.game.sound_manager.glovepop()
            self.soundplayed += 1

        self._draw_batter(current_time)
        self.game.field_renderer.draw_strikezone()
        self.game.field_renderer.draw_field(self.game.scoreKeeper.get_bases())
        # With PITCH LOCATION off the ball is gone the moment it arrives, as
        # it is between pitches (game_states.draw_pitch_location).
        if self.game.settings_manager.get_setting("show_pitch_location"):
            pygame.gfxdraw.aacircle(self.game.screen, int(self.game.ball[0]), int(self.game.ball[1]),
                                   self.game.fourseamballsize, (255,255,255))
        self.game.flip_display()

        if not self.pitch_results_done:
            self._make_ball_strike_call()

    def _make_ball_strike_call(self):
        """Make the umpire's ball/strike call and open the ABS challenge window."""
        self.pitch_results_done = True

        is_taken = (self.game.swing_started == 0)

        # Determine umpire's call AND geometric truth at the same point.
        umpire_says_ball = (
            not get_umpire_model().predict(
                pd.DataFrame([[self.game.ball[0], self.game.ball[1]]],
                             columns=['finalx', 'finaly']))
            and is_taken
        )
        truth_strike = collision(
            self.game.ball[0], self.game.ball[1], ABS_BALL_RADIUS, *ABS_ZONE
        )
        original_call = "ball" if umpire_says_ball else "strike"

        # Snapshot for the DB row — these stay None for pitches that were
        # swung at, since the umpire never made a call on those.
        if is_taken:
            self.ai_umpire_strike = not umpire_says_ball
            self.truth_strike = bool(truth_strike)

        # Snapshot the full game state BEFORE commit so the ABS challenge can
        # fully reverse it later — including terminal walks and strikeouts.
        snapshot = None
        if is_taken and hasattr(self.game, 'snapshot_for_abs'):
            snapshot = self.game.snapshot_for_abs()

        if umpire_says_ball:
            self._handle_ball_call()
        else:
            self._handle_strike_call()

        # Only taken pitches are challengeable per MLB rule.
        if not is_taken or snapshot is None:
            return

        if hasattr(self.game, 'open_abs_challenge_window'):
            self.game.open_abs_challenge_window(
                ball_xy=(self.game.ball[0], self.game.ball[1]),
                original_call=original_call,
                truth_strike=bool(truth_strike),
                trajectory=list(self.game.last_pitch_information),
                pitchtype=self.pitchtype,
                speed_mph=self.speed_mph,
                snapshot=snapshot,
            )
            if getattr(self.game, 'pending_challenge', None) is not None:
                self.game.pending_challenge['review_id'] = getattr(self, 'review_id', None)

    def _handle_ball_call(self):
        """Handle ball call."""
        self.game.balls += 1
        self.new_entry['ball'] = True
        if self.game.umpsound:
            if self.game.ball[1] > config.ZONE_BOTTOM:  # Below strike zone
                self.game.sound_manager.schedule_sound('ball_low', delay=450)
            else:
                self.game.sound_manager.schedule_sound('ball', delay=450)
        self.game.currentballs += 1
        self.game.pitchnumber += 1

        if self.game.currentballs == 4:
            self.outcome = 'walk'
            self.game.currentwalks += 1

            # Record walk to persistent stats
            self.game.field_renderer.record_walk()

            # Track score before walk for gameday mode
            score_before = self.game.scoreKeeper.get_score() if self.game.in_gameday_mode else 0
            self.game.scoreKeeper.update_walk_event(outs=self.game.currentouts)
            runs_scored = self.game.scoreKeeper.get_score() - score_before

            self.game._display_pitch_results("WALK", self.pitchtype, self.speed_mph)
            # Defer until the ABS challenge window closes so the banner can't
            # type itself in halfway underneath the challenge overlay. With
            # ABS turned off there's no window, so keep the original sync.
            abs_enabled = self.game.settings_manager.get_setting("abs_enabled")
            walk_delay = CHALLENGE_WINDOW_MS + 50 if abs_enabled else 450
            self.game.banner.schedule_banner("WALK", delay=walk_delay)

            # Record in gameday mode
            if self.game.in_gameday_mode:
                self.game.gameday_manager.record_player_at_bat(
                    'WALK', runs_scored=runs_scored,
                    play=self.game.scoreKeeper.last_play,
                    charges=self.game.scoreKeeper.take_charges(),
                )
                self._check_walkoff()

            self.game.currentstrikes = 0
            self.game.currentballs = 0
            self.game.pitchnumber = 0
        else:
            self.outcome = 'ball'
            self.game._display_pitch_results("BALL", self.pitchtype, self.speed_mph)

    def _handle_strike_call(self):
        """Handle strike call."""
        self.game.strikes += 1
        self.is_strike = True
        if collision(self.game.ball[0], self.game.ball[1], ABS_BALL_RADIUS, *ABS_ZONE):
            self.new_entry['in_zone'] = True
        self.game.pitchnumber += 1
        self.game.currentstrikes += 1

        # Play sounds
        if self.game.swing_started == 0 and self.game.currentstrikes == 3 and self.game.umpsound:
            self.game.sound_manager.schedule_sound('strike3', delay=450)
        elif self.game.swing_started == 0 and self.game.currentstrikes != 3 and self.game.umpsound:
            self.game.sound_manager.schedule_sound('strike', delay=450)

        if self.game.currentstrikes == 3:
            self.outcome = 'strikeout'
            self.game.currentstrikeouts += 1
            self.game.currentouts += 1

            # Record at-bat (strikeouts count as at-bats in baseball)
            self.game.field_renderer.record_at_bat()

            if self.game.swing_started == 0:
                self.new_entry['called_strike'] = True
                self.game._display_pitch_results("CALLED STRIKE", self.pitchtype, self.speed_mph)
            else:
                self.new_entry['swinging_strike'] = True
                self.game._display_pitch_results("SWINGING STRIKE", self.pitchtype, self.speed_mph)

            # Taken third strikes are challengeable — wait for the window to
            # close before showing the banner so it can't appear under the
            # ABS overlay. Swinging strikeouts aren't challengeable, and if
            # ABS is disabled in settings there's no window at all, so both
            # cases keep the original sync-with-umpire-call delay.
            is_taken = (self.game.swing_started == 0)
            abs_enabled = self.game.settings_manager.get_setting("abs_enabled")
            defer = is_taken and abs_enabled
            banner_delay = CHALLENGE_WINDOW_MS + 50 if defer else 450
            self.game.banner.schedule_banner("STRIKEOUT", delay=banner_delay)

            # Record in gameday mode
            if self.game.in_gameday_mode:
                self.game.gameday_manager.record_player_at_bat('STRIKEOUT', runs_scored=0)

            self.game.pitchnumber = 0
            self.game.currentstrikes = 0
            self.game.currentballs = 0
        else:
            self.outcome = 'strike'
            if self.game.swing_started == 0:
                self.new_entry['called_strike'] = True
                self.game._display_pitch_results("CALLED STRIKE", self.pitchtype, self.speed_mph)
            else:
                self.new_entry['swinging_strike'] = True
                self.game._display_pitch_results("SWINGING STRIKE", self.pitchtype, self.speed_mph)

    def _draw_batter(self, current_time):
        """Draw the batter: the take, or his swing once he has committed."""
        release = self.starttime + self.windup
        if self.game.swing_started:
            self.game.batter.draw_swing(current_time, release)
        else:
            self.game.batter.leg_kick(current_time, release,
                                      decision_ms=self.arrival_time - SWING_CUTOFF_MS)

    def _update_ball_position(self, current_time=None):
        """Update ball position using 3D Statcast trajectory + perspective projection."""
        if current_time is None:
            current_time = pygame.time.get_ticks()

        # Time since ball was released (seconds)
        time_since_release = (current_time - self.starttime - self.windup) / 1000.0
        if time_since_release < 0:
            return

        # Clamp to travel time so ball doesn't fly past the plate
        t = min(time_since_release, self.trajectory.travel_time)

        # Get 3D world position from trajectory
        x, y, z = self.trajectory.position_at(t)

        # Project to screen
        proj = self.camera.project(x, y, z)
        if proj:
            screen_x, screen_y, depth = proj

            self._ball_sample_ms = t * 1000.0
            self.game.ball[0] = screen_x
            self.game.ball[1] = screen_y
            self.game.ball[2] = max(0, y)  # world-y in feet for ball renderer

        # Render the ball
        if self.game.ball[2] > 0.1:
            self.game.blitfunc(self.game.screen, self.game.ball)

    def _finish_pitch(self):
        """Finish the pitch and clean up."""
        self.running = False
        from strikefactor.ui.components import create_pci_cursor
        pygame.mouse.set_cursor(create_pci_cursor())
        self.cleanup()

        # Walk-off transition was deferred from _check_walkoff so the swing
        # animation and pitch recording could complete first.
        if getattr(self, '_pending_walkoff', False):
            self.game.menu_state = 'inning_end'
            self.game.state_manager.change_state('inning_end')

    def _start_hit_animation(self, outcome, banner_text, quality=0.0):
        """Begin fielding; show the banner when the outcome is resolved.

        For IN_PLAY (the unified ball-in-play outcome), the resolved
        classification isn't known until the animation fields the ball,
        so on_complete routes through _finalize_batted_ball which reads
        HitAnimation.classified_outcome and applies all deferred effects.
        HOME RUN is fully known up front so its callback just shows the
        banner.
        """
        from strikefactor.gameplay.hit_animation import HitAnimation
        if outcome == "IN_PLAY":
            on_complete = self._finalize_batted_ball
        else:
            def on_complete():
                self.game.banner.show_banner(
                    self._format_display_outcome(banner_text)
                )

        # Append a labeled trail entry now — once hit_animation owns the frame,
        # _update_pitch_trajectory stops running, so the contact-point marker
        # the track-mode visualizer keys off (entry[4]) would otherwise never
        # be written and the ball would render grey. We don't know yet
        # whether this contact will resolve as a hit or out, so the marker
        # uses the generic "in-play" hit color; the visualizer treats both
        # the same.
        trail_color, trail_label = (71, 204, 252), "hit"
        self._append_pitch_trace([
            self.game.ball[0], self.game.ball[1],
            self.game.fourseamballsize, trail_color, trail_label,
        ])

        self.baserunning_mode = self._baserunning_mode()
        self.hit_animation = HitAnimation(
            self.game,
            outcome=outcome,
            on_complete=on_complete,
            quality=quality,
            baserunning_mode=self.baserunning_mode,
            send_key_name=self._send_key_name(),
            retreat_key_name=self._retreat_key_name(),
            select_key_name=self._select_key_name(),
            batted_ball_type=self.game.hit_outcome_manager.last_batted_ball_type,
            # Where the ball actually left, resolved once in
            # `_evaluate_contact`. On fair contact this is the bat's own
            # bearing; the foul path is where the two come apart.
            spray_deg=self.departure_deg,
            defense=self._defense_profile(),
            timing_turn_deg=(self.contact.attack_deg
                             - self.contact.pose_attack_deg),
            ev_mph=self.exit_velocity_mph,
            launch_deg=self.launch_angle_deg,
            initial_bases=tuple(b for b, key in ((1, "RunnerFirst"), (2, "RunnerSecond"), (3, "RunnerThird"))
                                if getattr(self, "new_data_entry", {}).get(key, False)),
        )

    def _baserunning_mode(self):
        try:
            return self.game.settings_manager.get_baserunning_mode()
        except AttributeError:
            return "auto"

    def _send_key_name(self):
        from strikefactor.key_binding_manager import KeyAction
        try:
            bindings = self.game.key_binding_manager
            return bindings.get_key_name(bindings.get_key_for_action(KeyAction.SEND_RUNNER))
        except AttributeError:
            return "G"

    def _select_key_name(self):
        from strikefactor.key_binding_manager import KeyAction
        try:
            bindings = self.game.key_binding_manager
            return bindings.get_key_name(bindings.get_key_for_action(KeyAction.SELECT_RUNNER))
        except (AttributeError, TypeError):
            return "Tab"

    def _retreat_key_name(self):
        from strikefactor.key_binding_manager import KeyAction
        try:
            bindings = self.game.key_binding_manager
            return bindings.get_key_name(bindings.get_key_for_action(KeyAction.RETREAT_RUNNER))
        except AttributeError:
            return "D"

    def _defense_profile(self):
        """The nine gloves behind this pitcher, resolved once per batted ball.

        This is the settings->physics seam for the defense setting, and it
        lives here rather than inside `HitAnimation` for the same reason
        `spray_deg` and `batted_ball_type` are passed in: the animation gets a
        resolved value, not a settings handle. `defense.profile_for` is total,
        so a hand-edited settings.json cannot raise on the path that decides a
        batted ball; the try/except covers a `game` with no settings manager
        at all, which is what every fielding test builds.

        Resolved per ball rather than cached, so changing the setting takes
        effect on the next ball in play and never mid-flight.
        """
        try:
            return defense.profile_for(
                self.game.settings_manager.get_defense_level())
        except Exception:
            return defense.NEUTRAL

    def _build_foul_animation(self, watched=True):
        """The foul's play, built from the numbers resolved at contact.

        Deliberately not through `_start_hit_animation`: that path reads a
        stale last_batted_ball_type from the previous hit (fouls never run the
        hit outcome pipeline) and writes a blue "hit" trail marker where track
        mode expects the foul's red strike entry.
        """
        from strikefactor.gameplay.hit_animation import HitAnimation

        entry = getattr(self, "new_data_entry", None)
        bases = None if entry is None else tuple(
            b for b, key in ((1, "RunnerFirst"), (2, "RunnerSecond"), (3, "RunnerThird"))
            if entry.get(key, False))
        return HitAnimation(
            self.game,
            outcome="FOUL",
            on_complete=self._finalize_foul,
            quality=self._foul_quality,
            # Both resolved in `_compute_foul_contact_metrics`, which runs on
            # every foul rather than only the animated ones. `departure_deg`
            # is where the ball went as opposed to where the collision sent
            # it before the deflection — see `spray`.
            batted_ball_type=self._foul_shape,
            spray_deg=self.departure_deg,
            defense=self._defense_profile(),
            timing_turn_deg=(self.contact.attack_deg
                             - self.contact.pose_attack_deg),
            ev_mph=self.exit_velocity_mph,
            launch_deg=self.launch_angle_deg,
            initial_bases=bases,
            baserunning_mode=self._baserunning_mode() if watched else "auto",
            send_key_name=self._send_key_name(),
            retreat_key_name=self._retreat_key_name(),
            select_key_name=self._select_key_name(),
        )

    def _start_foul_animation(self, anim):
        """Show the foul's play; the FOUL result waits for it to end."""
        # Replicate the trail entry the non-animated foul path writes via
        # _update_pitch_trajectory (pitch_results_done + is_strike -> red
        # "strike" marker) — the trajectory tracker stops running once the
        # animation owns the frame, so track mode would otherwise lose the
        # foul's contact-point marker. A caught foul recolours it.
        self._append_pitch_trace([
            self.game.ball[0], self.game.ball[1],
            self.game.fourseamballsize, (227, 75, 80), "strike",
        ])
        self.hit_animation = anim

    def _finalize_foul(self, anim=None, banner=True):
        """What the foul came to, once its play is over.

        A dead foul's strike was charged at contact. A live one is charged
        now if it fell — untouched or off a glove — and if it was caught, it
        is a fly ball out and goes the way of every other one.
        """
        anim = anim if anim is not None else self.hit_animation
        self.foul_result = anim.foul_result
        if anim.live_foul and anim.classified_outcome in outcomes.BATTED_OUT_OUTCOMES:
            self._finalize_foul_out(anim)
            return
        if anim.live_foul:
            self._charge_foul_strike()
        self.game._display_pitch_results("FOUL", self.pitchtype, self.speed_mph)
        if banner:
            self.game.banner.show_banner(
                "DROPPED FOUL" if anim.foul_result == outcomes.FOUL_MUFFED else "FOUL BALL")

    def _finalize_foul_out(self, anim):
        """A foul fly was caught: the batter is out on a ball in play.

        The pitch is a ball in play now, not a strike, and the at-bat is over
        — so the count resets the way `_handle_contact_result` resets it for a
        ball in play, and the out, the runners and the scoring all go through
        `_finalize_batted_ball`, exactly as a fly ball out in fair ground
        does. That includes the sacrifice fly: a runner who tags and scores on
        a caught foul fly is one.
        """
        self.is_strike = False
        # The shape is recorded on a ball in play, and a caught foul is one —
        # the out was made on it. A foul that fell is not, and keeps it None.
        self.batted_ball_type = self._foul_shape
        self.game.pitchnumber = 0
        self.game.currentstrikes = 0
        self.game.currentballs = 0
        if self.game.last_pitch_information:
            last = self.game.last_pitch_information[-1]
            if len(last) >= 5 and last[4] == "strike":
                last[3], last[4] = outcomes.OUT_COLOR, "out"
        self.game._display_pitch_results(outcomes.FOUL_OUT_DISPLAY,
                                         self.pitchtype, self.speed_mph)
        self._finalize_batted_ball(anim)

    def _handle_hit_animation_phase(self, current_time, time_delta):
        """Render the hit animation; fire deferred banner; wait for player input.

        Events are drained every frame — pre-banner presses (e.g. a stale
        swing key from before contact resolved) are silently dropped. Once
        the banner has fired, or a clear first-base out has actually been
        made, the next key or click advances the play.
        """
        from strikefactor.gameplay.fielding_record import FieldingRecorder

        if self._fielding_recorder is None:
            # The crosshair is the batter's aiming reticle; over the field it
            # only covers the play. `run()` shows it again when the pitch ends.
            pygame.mouse.set_visible(False)
            self.game._fielding_play_number += 1
            label = f"PLAY {self.game._fielding_play_number} / {self.pitchtype} {self.speed_mph:.0f} MPH"
            self._fielding_recorder = FieldingRecorder(self.hit_animation, label, self.game.screen.get_size())
        from strikefactor.key_binding_manager import KeyAction
        from strikefactor.ui.review_overlay import view_for_key
        deferred = []
        if self.hit_animation.start_time is None:
            self.hit_animation.start_time = current_time
        for event in pygame.event.get():
            window = _handle_window_event(self.game, event)
            if window == "quit":
                self.running = False
                return
            if window:
                continue
            commands = {
                self.game.key_binding_manager.get_key_for_action(KeyAction.SEND_RUNNER):
                    ('_send_key_held', self.hit_animation.send_runner),
                self.game.key_binding_manager.get_key_for_action(KeyAction.RETREAT_RUNNER):
                    ('_retreat_key_held', self.hit_animation.retreat_runner),
                self.game.key_binding_manager.get_key_for_action(KeyAction.SELECT_RUNNER):
                    ('_select_key_held', self.hit_animation.select_runner),
            }
            if event.type in (pygame.KEYDOWN, pygame.KEYUP) and event.key in commands:
                latch, command = commands[event.key]
                if event.type == pygame.KEYUP:
                    setattr(self, latch, False)
                    continue
                if not getattr(self, latch, False) and not getattr(event, 'repeat', False):
                    event_time = getattr(event, 'timestamp', current_time)
                    played_time = self.hit_animation.start_time + self.hit_animation._elapsed
                    self.hit_animation.update(max(played_time, min(current_time, event_time)))
                    command()
                    self._fielding_recorder.capture(self.hit_animation)
                setattr(self, latch, True)
                continue
            deferred.append(event)
        self.hit_animation.update(current_time)
        self._fielding_recorder.capture(self.hit_animation)
        self._play_animation_sounds()
        self.hit_animation.draw(self.game.screen)

        self._complete_hit_animation()

        self.game.banner.update(time_delta)
        self.game.banner.draw()
        self.game.flip_display()

        for event in deferred:
            review_view = (view_for_key(self.game.key_binding_manager, event.key)
                           if event.type == pygame.KEYDOWN else None)
            if not self.hit_animation.banner_fired:
                if (not review_view and event.type in (pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN)
                        and self.hit_animation.skip_remaining()):
                    # Record the actual terminal pose; do not fast-forward
                    # or invent a runner arrival after the player skipped.
                    self._fielding_recorder.capture(self.hit_animation)
                    self._complete_hit_animation()
                    self._finish_pitch()
                    return
                continue
            if review_view:
                if self.hit_animation.skip_remaining():
                    self._fielding_recorder.capture(self.hit_animation)
                    self._complete_hit_animation()
                if hasattr(self.game, 'request_review'):
                    self.game.request_review(view=review_view,
                                             record_id=self.review_id, simulation=self)
                    self.game._review_returned = False  # this loop owns the consumed batch
                elif event.key == self.game.key_binding_manager.get_key_for_action(
                        KeyAction.FIELDING_REPLAY):
                    self.game.request_fielding_replay(simulation=self)
                # Drop remaining events from this batch; they belong to the
                # original continue screen, not a new request to advance.
                return
            if event.type in (pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN):
                if self.hit_animation.skip_remaining():
                    self._fielding_recorder.capture(self.hit_animation)
                    self._complete_hit_animation()
                self._finish_pitch()
                return

    def _play_animation_sounds(self):
        """Play what the play on screen made a sound for this frame — a
        foul caught, a foul into the net. Only here: a play run out of sight
        or replayed from frames is silent."""
        sounds = getattr(self.game, "sound_manager", None)
        for cue, gain in self.hit_animation.take_sound_cues():
            if sounds is not None:
                sounds.play_cue(cue, gain)

    def _complete_hit_animation(self):
        """Finalize statistics and publish the clip once, including early exits."""
        if self.hit_animation.banner_ready and not self.hit_animation.banner_fired:
            self.hit_animation.on_complete()
            self.hit_animation.banner_fired = True
        if self.hit_animation.finished and not self.hit_animation.completion_published:
            self.hit_animation.completion_published = True
            # None deliberately clears a stale clip if this recording overflowed.
            self.game.last_fielding_play = self._fielding_recorder.record
            self._publish_review()

    def _get_outcome_display(self) -> str:
        """Get display-friendly outcome string from internal outcome."""
        outcome = getattr(self, 'outcome', None)
        if outcome:
            outcome_map = {
                'strike': 'STRIKE',
                'ball': 'BALL',
                'foul': 'FOUL',
                'strikeout': 'STRIKEOUT',
                'walk': 'WALK',
                'SINGLE': 'SINGLE',
                'DOUBLE': 'DOUBLE',
                'TRIPLE': 'TRIPLE',
                'HOME RUN': 'HOME RUN',
                'FLYOUT': 'FLYOUT',
                'GROUNDOUT': 'GROUNDOUT',
                'LINEOUT': 'LINEOUT',
                'REACHED ON ERROR': 'REACHED ON ERROR',
            }
            return outcome_map.get(outcome, outcome.upper() if isinstance(outcome, str) else 'UNKNOWN')
        return 'UNKNOWN'

    def cleanup(self):
        """Clean up after pitch completion."""
        self.new_entry['FinalX'] = self.game.ball[0]
        self.new_entry['FinalY'] = self.game.ball[1]

        # Record that a pitch was thrown for statistics
        self.game.field_renderer.record_pitch()

        # Record heatmap data using final ball position
        final_x = self.game.ball[0]
        final_y = self.game.ball[1]

        # Record attempt if player swung
        if self.game.swing_started > 0:
            self.game.field_renderer.record_attempt(final_x, final_y)

        # Save data periodically (every 10 pitches) to prevent too frequent saves
        if self.game.field_renderer.total_pitches % 10 == 0:
            self.game.field_renderer.save_data()
            # Mirror BatterProfile to the pitch DB at the same cadence so
            # tendencies survive a hard quit (no menu transition).
            if hasattr(self.game, '_save_batter_profile_for_current_bucket'):
                self.game._save_batter_profile_for_current_bucket()

        # Update pitch trajectory colors
        if self.game.last_pitch_information:
            last_ball = self.game.last_pitch_information[-1]
            for pitch in self.game.last_pitch_information:
                if pitch[0] == last_ball[0] and pitch[1] == last_ball[1]:
                    pitch[3] = last_ball[3]

        # Update data and AI
        self.game.last_pitch_type_thrown = self.pitchtype

        # Record batter tendency data
        did_swing = self.game.swing_started > 0
        is_first_pitch = (self.game.pitchnumber <= 1 and
                          self.previous_state[1] == 0 and self.previous_state[2] == 0)
        # The count the pitch was thrown in. The live count has already moved
        # on (or reset, when the pitch ended the at-bat), so reading it here
        # filed a strikeout at 1-2 under 'first_pitch'.
        count_state = pitch_count_state(self.new_data_entry['Balls'],
                                        self.new_data_entry['Strikes'])
        self.game.batter_profile.record_pitch(
            ball_x=self.game.ball[0],
            ball_y=self.game.ball[1],
            pitch_type=self.pitchtype,
            did_swing=did_swing,
            count_state=count_state,
            is_first_pitch=is_first_pitch,
            handedness=self.game.batter.get_handedness(),
        )

        # Track pitch history for sequencing
        self.game.pitch_history.append(self.pitchtype)
        # Keep only last 5 pitches
        if len(self.game.pitch_history) > 5:
            self.game.pitch_history = self.game.pitch_history[-5:]

        # Build new state with richer representation
        new_state = self.game.build_ai_state()
        # A pitch the player aimed teaches the AI nothing about its own
        # choices: the reward belongs to a location the pitcher didn't pick,
        # and the Q-table is the one Arcade and GameDay pitch from.
        if not self._player_aimed():
            ai = self.game.current_pitcher.get_ai()
            # The challenge window is still open, so this learns the umpire's
            # call. Keep what the update overwrites on the open challenge: an
            # overturn re-learns the pitch from the call that stands
            # (`Game._relearn_overturned_pitch`).
            pending = getattr(self.game, 'pending_challenge', None)
            if pending is not None:
                pending['ai_update'] = (
                    ai, self.previous_state, self.game.pitch_chosen,
                    ai.entry(self.previous_state, self.game.pitch_chosen))
            ai.update(
                self.previous_state, self.game.pitch_chosen,
                new_state, self.game.outcome_value.get(self.outcome, 0))
        self.game.current_state = new_state
        self.game.pitch_trajectories.append(self.game.last_pitch_information)
        self.game.current_pitches += 1

        # Compute runs scored on THIS pitch from the inning scoreKeeper delta.
        # SummaryState.enter() resets scoreKeeper at inning end, but cleanup()
        # runs before that, so the delta is meaningful here.
        self.runs_scored_on_pitch = max(
            0, self.game.scoreKeeper.get_score() - self._score_before_pitch
        )
        self.earned_runs_on_pitch = max(
            0, self.game.scoreKeeper.get_earned_runs() - self._earned_before_pitch
        )

        # Non-animated results publish here. Animated plays already published
        # before Continue; this is idempotent and never builds a second swing.
        self._publish_review()

        self._record_to_database()

    def _record_to_database(self):
        """Write this pitch's DB row, and hand its id to any open challenge.

        **The row is written with the ABS window still open**, and no
        challenge can be made until it is: the window runs 1.8 s from the call,
        this pitch ends 0.7 s after it, and the challenge key is only read once
        `run()` has returned. So the verdict cannot be read here — it used to
        be, off flags nothing could have set yet, and every row recorded "not
        challenged". The row's id goes to the challenge instead, and the
        verdict amends the row when it comes (`Game._record_abs_challenge`).
        Any open challenge is this pitch's: the next pitch clears it.
        """
        from strikefactor.data.pitch_database import PitchDatabaseService
        pitch_id = PitchDatabaseService.get_instance().record_pitch(self)
        pending = getattr(self.game, 'pending_challenge', None)
        if pending is not None:
            pending['pitch_id'] = pitch_id
        return pitch_id
