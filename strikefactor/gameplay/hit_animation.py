"""Top-down ball-flight animation shown after the batter makes contact.

Renders for the brief window between a hit being resolved (in
PitchSimulation._handle_successful_hit) and the outcome banner appearing,
giving the player visual payoff before the SINGLE / FLYOUT / etc. reveal.

Geometric primitives only — no sprite assets. Three layers of motion sell
the read:

  * Trajectory shape — GROUNDER / LINER / FLY / POP_UP, the Statcast band
    the ball's launch angle falls in. The caller classifies it at contact
    and hands it over; a SINGLE that's a screaming liner reads differently
    from a SINGLE that's a slow roller.
  * Nine-fielder roster — every defender visible. Per-outcome target
    assignment moves the primary fielder toward the ball, a backup
    fielder shifts to coverage (e.g. 2B at second on a SS grounder),
    and everyone else leans a step toward the play. Idle sin-sway
    keeps fielders alive at rest.
  * HR distance — measured from the actual landing point, overlaid once
    the ball clears the wall. Home runs only: a foul that carries past
    the pole gets the same flight but no number, since the distance says
    nothing about a ball that still counts as a strike.

Field geometry is anchored to a 45° foul-line cone. Bases sit on the foul
lines (1B / 3B) and at the apex (2B). All in-play destinations satisfy
|dx| < dy so the ball stays in fair territory.
"""

import math
import random
from dataclasses import dataclass, replace

import pygame

from strikefactor import outcomes
from strikefactor.engine import contact_audio
from strikefactor.gameplay import (
    ball_flight,
    batted_ball_path,
    extra_bases,
    force_play,
    ground_roll,
    infield_play,
    infield_timing,
    park,
    return_play,
    rundown,
    runner_motion,
    spray,
    tag_up,
)

# Aliased because `defense` is also the name of this class's constructor
# argument, which would shadow the module inside __init__.
from strikefactor.gameplay import defense as defense_model
from strikefactor.gameplay.base_geometry import BASE_FT
from strikefactor.gameplay.baserunning_control import BaserunningControl
from strikefactor.gameplay.running_play import (
    TAG_SWEEP_S,
    TAG_UP_REACTION_S,
    BaseRace,
    RetouchRecord,
    RunnerMovement,
    RunnerRetirement,
    RunningEvent,
    RunningResult,
    ThrowLeg,
    schedule_tag_s,
)

HOME = (640, 670)
# The field is drawn onto a 1280 x 720 surface, home plate 50 px above its
# bottom edge. A dead foul that has gone out of this view has nothing left to
# show — see `_update_foul`.
VIEW_SIZE_PX = (1280.0, 720.0)

# How many animated seconds one real second is shown over. This is the
# *only* place presentation pacing is allowed to diverge from physics:
# everything physical in this file is specified in real feet and seconds
# and passes through `_travel_ms` / `self.time_scale` exactly once, at the
# boundary where it becomes screen motion.
#
# Before this there were two clocks and no constant relating them. Ball
# flight was `HIT_BASE_DURATION_MS * (1.2 - 0.4 * quality)` — around 3.3 s
# to cover 140 ft, an implied 29 mph for a ball struck at 90 — while
# fielders moved at a correct MLB sprint speed against that stretched
# window, so they covered two to three times the ground they ever could.
# `INFIELD_LOW_BALL_RANGE_PX`, `INFIELD_CHASE_RANGE_PX` and
# `FIRST_BASE_GROUNDER_RANGE_PX` all existed to claw that back by hand,
# and all three are gone: a real sprint spent against a real flight time
# reproduces their ~30 ft of infield range on its own.
#
# Live fielding uses real time: the fitted 4.3 s runner must take 4.3 s on
# screen. The former 1.25 slow motion stretched that run to 5.4 s and made
# it look like a jog. Replay supplies slow motion when requested; all live
# ball, runner and defender motion still crosses this same boundary.
PRESENTATION_TIME_SCALE = 1.0

# Collision checks and pursuit must still run during a stuttering host frame.
MAX_UPDATE_STEP_MS = 16.0

# Anisotropic feet→pixels projection. The MLB Gameday "live view" the field is
# styled after is wide and y-foreshortened: home plate near the bottom edge,
# foul lines spreading almost to the bottom corners, wall arc flat across the
# top. We achieve the same look by giving the horizontal axis more pixels per
# foot than the vertical. A real MLB layout in feet (90 ft bases, 330/400 ft
# wall) flows through these scales and ends up rendered wide and shallow.
FT_TO_PX_X = 1.85
FT_TO_PX_Y = 1.10


def _to_screen(x_ft, y_ft):
    """Project a real-field point (feet, math convention +y toward CF) to
    pygame screen coordinates. Single source of truth for the perspective.
    """
    return (HOME[0] + x_ft * FT_TO_PX_X, HOME[1] - y_ft * FT_TO_PX_Y)


def _to_field_ft(screen_pos):
    """Inverse of `_to_screen`: screen pixels back to real field feet.

    The timing model in `infield_timing` reasons entirely in feet and
    seconds, so anything handed to it has to come back through here
    first. Going the other way — doing the physics in pixels — is what
    makes the anisotropic projection leak into the numbers — the same
    mistake `_ft_dist` and `_landing_px_per_ft` exist to prevent.
    """
    return ((screen_pos[0] - HOME[0]) / FT_TO_PX_X,
            (HOME[1] - screen_pos[1]) / FT_TO_PX_Y)


def _ft_dist(dx_px, dy_px):
    """Length of a screen-space displacement, in real feet.

    The projection is anisotropic, so a pixel is not a fixed number of
    feet — it is 1/1.85 ft across and 1/1.10 ft deep. Any speed expressed
    as a scalar in px/ms therefore means two different real speeds
    depending on which way the fielder is running: 40 px/s was 21.6 ft/s
    laterally and 36.4 ft/s straight back, so outfielders going back on a
    ball ran faster than any human has, and infielders moving laterally
    ran slower than a jog. Converting the displacement to feet first is
    what makes one honest ft/s speed mean one honest speed in every
    direction. Same reasoning as `_landing_px_per_ft` for the roll.
    """
    return math.hypot(dx_px / FT_TO_PX_X, dy_px / FT_TO_PX_Y)


# Bases — 90 ft path. 1B/3B sit at ±90/√2 ft on both axes (the 45° real-field
# foul-line direction); the anisotropic projection then puts them on the
# wider-than-tall *rendered* foul lines.
_BASE_AXIS_FT = 90.0 / math.sqrt(2)   # ≈ 63.64 ft on each axis

BASES = {
    "1B": _to_screen(+_BASE_AXIS_FT, _BASE_AXIS_FT),
    "2B": _to_screen(*BASE_FT[2]),
    "3B": _to_screen(-_BASE_AXIS_FT, _BASE_AXIS_FT),
}
PITCHERS_MOUND = _to_screen(0.0, 60.5)


def _corner_infielder(side_sign, behind_ft, inside_ft):
    """Corner-IF standing spot, stated the way the position is coached:
    so many feet *behind* the bag (further from home, along the foul
    line) and so many feet *inside* it (toward the middle of the
    diamond, square to that line). `side_sign` is +1 for the 1B, -1 for
    the 3B — the two are mirror images, so only x flips.

    Neither corner plays on their base. Standing on the bag is holding a
    runner, which is a situational alignment, not the default one; with
    nobody on, both play behind the base path and a step or two toward
    the middle. Writing the homes as raw (x, y) feet hid how close to
    the bags they had drifted — the old pair sat ~8 ft off, which under
    this projection is 9 px, so the 8 px fielder body covered the 10 px
    base square and both corners looked glued to their bases.
    """
    along_ft = 90.0 + behind_ft         # distance from home along the foul line
    return _to_screen(side_sign * (along_ft - inside_ft) / math.sqrt(2),
                      (along_ft + inside_ft) / math.sqrt(2))


# Default standing positions for all 9 defenders, in real feet. Distances are
# typical MLB positioning: corner IFs ~100–110 ft, middle IFs ~145 ft, corner
# OFs ~302 ft, CF ~320 ft. The anisotropic projection then stretches the
# layout horizontally on screen — fielders end up "wider apart" than they
# would be under a square top-down camera.
#
# The outfield was at 290/310, about 12 ft shallower than Statcast's average
# alignment. That is small in isolation and not small in effect: 12 ft is
# most of a second of an outfielder's route, spent exactly on the deep balls
# that are the difference between a caught fly and a double. Fly-ball BABIP
# ran .271 against an MLB .120 with the outfield there.
FIELDER_HOMES = {
    "P":  PITCHERS_MOUND,
    "C":  _to_screen(0.0,   -20.0),     # behind plate (slight foul-territory offset)
    "1B": _corner_infielder(+1, 10.0, 18.0),   # ~102 ft, behind the bag toward 2B
    "2B": _to_screen(+50.0, 136.0),     # ~145 ft, between 1B and 2B
    "SS": _to_screen(-50.0, 136.0),     # ~145 ft, between 2B and 3B
    "3B": _corner_infielder(-1, 16.0, 20.0),   # ~108 ft, behind the bag toward SS
    "LF": _to_screen(-103.0, 284.0),    # ~302 ft
    "CF": _to_screen(0.0,    320.0),    # ~320 ft (deepest)
    "RF": _to_screen(+103.0, 284.0),    # ~302 ft
}
ROLES = list(FIELDER_HOMES.keys())
INFIELD_ROLES = ["1B", "2B", "SS", "3B"]
OUTFIELD_ROLES = ["LF", "CF", "RF"]

# Outfield wall — elliptical in real feet (330 ft along foul lines, 400 ft to
# CF), then projected anisotropically. The render semi-axes inherit the same
# x-stretch / y-foreshortening as everything else, so the wall ends up ~1220
# px wide × 440 px tall — a flat arc spanning most of the screen width, sitting
# just inside the 1280 px frame. The polar render radius at screen-angle θ
# (from +x axis) is r(θ) = a·b / √((b·cosθ)² + (a·sinθ)²), evaluated against
# the rendered semi-axes below.
# The two semi-axes live in `park` now, in real feet, because the fence had to
# stop being a rendering detail: `park.fence_verdict` decides home runs off it,
# so the wall the verdict is computed against and the wall that gets drawn have
# to be one wall. Scaling an ellipse along its own axes leaves it that ellipse,
# so the polar radius below and `park.wall_distance_ft` agree at every bearing
# by construction.
WALL_FT_X = park.FOUL_LINE_SEMI_FT
WALL_FT_Y = park.CENTRE_FIELD_FT
WALL_SEMI_X = WALL_FT_X * FT_TO_PX_X   # ≈ 611 px
WALL_SEMI_Y = WALL_FT_Y * FT_TO_PX_Y   # ≈ 440 px

# How high the fence is, and so how tall its face is drawn. **It is the
# verdict's fence**, `park.FENCE_HEIGHT_FT`, raised by the same vertical scale
# a ball's lift is drawn with (`_ball_behind_wall`, GLOVE_REACH_FT). It used to
# be a separate 10 ft here and a hand-tuned 11 px face, against the 8 ft
# `park.fence_verdict` decides home runs by — so a ball clearing the real fence
# by a foot could be drawn passing *through* the drawn one.
WALL_HEIGHT_FT = park.FENCE_HEIGHT_FT
# The fence face is the band between where it meets the grass — **the
# ellipse**, `park.wall_distance_ft` — and its top, this many pixels up the
# screen. See `_wall_geometry` for why it stands on the ellipse rather than
# hanging in front of it.
WALL_FACE_HEIGHT_PX = WALL_HEIGHT_FT * FT_TO_PX_Y

# Foul pole vertical pixel height above the wall corner. Bright accent
# against the dark field — reads unambiguously as "foul pole."
FOUL_POLE_HEIGHT_PX = 28

# Hold on the catch before the outcome banner, in ms. Paced for the eye to
# register the play rather than for realism.
FLYOUT_CATCH_HOLD      =  500

# `HIT_BASE_DURATION_MS` and `HR_DURATION_MS` are **gone**. The first was the
# quality-scaled duration `ball_flight` replaced; the second was the home run's
# exemption from it — a scripted 5 s hang time that also, because
# `flight_time_s` was then set to `HR_DURATION_MS / 1000`, put an *animated*
# duration into a field whose contract is real seconds. Every flight in this
# class is `ball_flight.flight_time_s` on the one presentation clock now.

# HR distance readout, measured from the landing (`duration_ms`). The
# number is the payoff of the play, and showing it mid-flight answers
# the one question the flight is asking — so it is held until the ball
# is down, with a beat after that before it fades up. The ball has
# already dropped out of sight behind the fence a frame or two earlier
# (see `_ball_behind_wall`), so the reveal lands into an empty outfield
# instead of competing with the ball for the eye.
#
# Pacing, not physics, so both are stated directly in ms — the same
# footing as FLYOUT_CATCH_HOLD, and the units `_elapsed` is already in.
# The delay is kept short on purpose: the outcome banner fires at
# landing and the continue prompt with it, so a player who hits a key
# the instant the banner appears can still outrun the reveal.
HR_DISTANCE_REVEAL_DELAY_MS = 350
HR_DISTANCE_FADE_MS         = 220

# **How high an airborne ball goes is not a constant here any more.**
# `HR_PEAK_H = 200`, `FLY_HIT_PEAK_RANGE = (60, 130)` lerped on quality, and
# `random.uniform` over `LINER_PEAK_RANGE = (25, 40)` / `POPUP_PEAK_RANGE =
# (270, 320)` were a per-shape arc peak in *pixels*, tied to neither the
# launch angle nor the carry, drawn as `peak * sin(pi * phase)`. See
# `HitAnimation._flight_height_ft`, which is the one model now.

# Per-shape landing-distance ranges (ft) for the unified IN_PLAY outcome,
# parameterized by quality. Quality maps the random sample inside the
# range — q=0 lands near the min, q=1 near the max — and a small uniform
# spread keeps each contact looking distinct. The lateral angle is picked
# uniformly across fair territory; whether the contact resolves as an out
# or a hit depends on whether a fielder can route to the landing point
# in time. Ranges intentionally span the realistic depth of each shape:
# GROUNDER goes from weak rollers (~45 ft) out through the IF and into
# shallow OF (~215 ft); LINER from short flares to wall liners; FLY from
# shallow OF blooper through to warning-track shots; POP_UP stays shallow
# regardless of quality.
# **Only the ground ball still has one.** The airborne entries — LINER
# (130, 295), FLY (165, 365) and POP_UP (80, 160) — are gone: an airborne ball
# lands at `ball_flight.carry_distance_ft`, so a range here would be a second
# model of its depth, and the FLY cap in particular was truncating balls at
# 365 ft that physically reached a 400 ft fence. A grounder is not a projectile
# — where it stops is friction and whether anybody cut it off — so it keeps a
# range, indexed on exit velocity by `ball_flight.ground_depth_fraction`.
IN_PLAY_LANDING_FT = {
    "GROUNDER": (45, 215),
}
# `IN_PLAY_ANGLE_MIN` / `IN_PLAY_ANGLE_MAX` are **gone**. They were a 50°–130°
# cone that a ball in play was drawn *uniformly* across, and its own comment
# admitted the problem: the pull/oppo inequities "belong to the swing model,
# not the landing pick" — and then it drew `random.uniform`. The swing model
# supplies the angle now (`spray`), so there is no distribution left here to
# bound.
#
# The cone was also a conservative subset of fair territory, 5° inside each
# real foul line, which is exactly where a ball down the line lands and where
# doubles come from. Fair balls are bounded by `spray.FOUL_LINE_DEG` already,
# so all that is needed is a hair of inset to keep a ball landing at exactly
# 45.0° from being drawn on the line itself.
FAIR_DRAW_MARGIN_RAD = math.radians(0.5)

# Foul-ball animation (cosmetic — the outcome is already a settled foul).
# Direction is the ball's own bearing (`spray`), the same one a fair ball gets.
#
# CRITICAL: these are the *actual* foul lines, per coordinate space — NOT
# the 50°/130° IN_PLAY fair cone, which is a conservative fair subset. In
# real-field feet (the _polar_point_ft space) the foul lines sit at 45°/135°.
# In screen space (what `_to_screen` produces) the anisotropic projection
# flattens them to atan2(FT_TO_PX_Y, ±FT_TO_PX_X) ≈ 30.7°/149.3°. Aiming
# "just past 130°" in either space lands well inside rendered fair
# territory — a ball that looks like a fair home run but reads FOUL.
FOUL_LINE_FIELD_LEFT_RAD   = math.radians(135)   # 3B/LF line, real-field feet
FOUL_LINE_FIELD_RIGHT_RAD  = math.radians(45)    # 1B/RF line, real-field feet
FOUL_LINE_SCREEN_RIGHT_RAD = math.atan2(FT_TO_PX_Y, FT_TO_PX_X)   # ≈ 30.7°
FOUL_LINE_SCREEN_LEFT_RAD  = math.pi - FOUL_LINE_SCREEN_RIGHT_RAD  # ≈ 149.3°
# `FOUL_OFF_MIN_RAD` is gone: it was the floor of a severity ramp that started
# at "barely mistimed", and a ball hooked a degree past the pole has to be able
# to draw a degree past the pole. `FOUL_OFF_MAX_RAD` and `FOUL_HR_OFF_RAD` are
# gone too, with the whole off-the-line ramp: which way a foul left is
# `spray.foul_departure_deg` now, resolved before this file is reached, so
# there is no angle here to bound. `spray.FOUL_OFF_MAX_DEG` is the survivor,
# and `_setup_foul` reads severity back off the bearing rather than restating
# the ramp.
# A foul is flown like any other batted ball now: its carry and hang time are
# `ball_flight`'s, off the launch angle and exit velocity the contact produced,
# along the bearing `spray.foul_departure_deg` gave it. What used to be here was
# a scripted flight — a random 15-50 ft for every pop-up, a fixed 2.7 s for
# it, a fixed 700 ms hold, and a clamp (`_pull_onto_screen`) that dragged every
# ball fouled back onto the 40 px of apron below the plate — so a liner into
# the screen, a pop-up and a topped chopper all finished in the same spot by
# the catcher. Where a foul goes is `park.foul_ground_verdict` of its flight:
# into the net, into the stands, or down in foul ground a fielder can reach,
# which is the one kind that is still live.
#
# A ground ball is not a projectile, so a foul grounder keeps a depth range
# the way a fair one does (`IN_PLAY_LANDING_FT["GROUNDER"]`), indexed on exit
# velocity rather than drawn — the same contact always rolls as far.
FOUL_GROUNDER_FT = (25.0, 110.0)
# The beat after a foul is dead before the play ends. Shorter than the 700 ms
# the scripted flight held for: the umpire's arms go up the moment the ball is
# foul, and a ball that has left the screen has nothing left to show.
FOUL_DEAD_BALL_HOLD_S = 0.55
# Long enough for the "!" over a fielder who dropped a foul fly to read.
FOUL_MUFF_HOLD_S = 1.1
# How high the backstop net reaches. A ball arriving lower is stopped by it
# and drops down its face; one arriving higher carries on over it, into the
# seats behind the plate. Both leave through the bottom of the screen.
BACKSTOP_NET_HEIGHT_FT = 30.0
GRAVITY_FTS2 = 32.17
# A foul grounder that passes this close to the catcher comes off his gear
# rather than going by him.
CATCHER_GEAR_REACH_FT = 3.0
# Who can go after a foul fly. Not the pitcher: on a pop-up he points.
FOUL_CATCH_ROLES = ("C", "1B", "3B", "2B", "SS", "LF", "RF", "CF")
# Who calls whom off, lowest first: outfielders, then infielders, then the
# catcher, whose pop-up drifts back toward the field and away from him.
FOUL_CALL_PRIORITY = {"LF": 0, "CF": 0, "RF": 0,
                      "1B": 1, "2B": 1, "SS": 1, "3B": 1, "C": 2}
# On a pop-up the catcher stands up, takes the mask off and goes: he is not
# the crouched catcher `ROLE_MAX_INTERCEPT_DIST_FT` describes, and a foul pop
# hangs 4.3-5.0 s (p10-p90 of the model player's), time enough to cover most
# of the ground behind the plate. Range is bounded by his sprint like anyone
# else's; this cap is only the edge of the area he owns.
CATCHER_FOUL_RANGE_FT = 110.0
# Out of the crouch and the mask off, on top of `ROLE_REACTION_BIAS_S["C"]`.
CATCHER_MASK_OFF_S = 0.35
# What a play sounds like, as cues for whoever is listening
# (`HitAnimation.take_sound_cues`). The animation has no speaker: it says what
# happened and how loud, and `SoundManager.play_cue` turns that into a sample.
CUE_CATCH = "catch"     # a foul fly into a glove
CUE_NET = "net"         # a foul into the backstop net
# A catch is heard from the plate, where the broadcast microphones are: full
# at the catcher, fading with distance, never silent.
CATCH_SOUND_FALLOFF_FT = 250.0
CATCH_SOUND_MIN_GAIN = 0.3
# How hard the net is hit, as exit velocity: soft at the bottom, full at the
# top. The ball's own exit velocity, so it is drawn nowhere new.
NET_SOUND_EV_MPH = (55.0, 95.0)
NET_SOUND_GAIN = (0.45, 1.0)
# A second fielder converging on a foul fly stops this far short of it and
# lets the first one take it.
FOUL_BACKUP_SHORT_FT = 12.0
# How close to the rail or the net a fielder can get. More than the 1.6 px
# idle sway (`SWAY_AMPLITUDE`), so a fielder standing at the rail never sways
# through it.
FOUL_RAIL_MARGIN_FT = 2.0
# "Foul home run" gate: well-barreled (quality) and only barely mistimed
# (severity) fly/liner contact carries past the foul pole, with the HR
# distance overlay reused for the tease.
FOUL_HR_QUALITY_MIN   = 0.75
FOUL_HR_MAX_SEVERITY  = 0.5

# Legacy alias retained for the fallback branch in _pick_hit_landing —
# callers that don't pass IN_PLAY (or HOME RUN) drop through here.
HIT_LANDING_FT = {
    "LINER": (130, 295),
    "FLY":   (165, 365),
}

# SINGLE / DOUBLE / TRIPLE used to be four retrieve-time thresholds here —
# `RETRIEVE_TIME_SINGLE_MAX_MS = 2800`, `..._DOUBLE_MAX_MS = 4200` and two
# wall variants — measured in animated ms from landing to the fielder
# securing the ball. They are gone; see `_resolve_extra_bases` and
# gameplay/extra_bases.py, which race the runner against the throw.
#
# Two things were wrong with them and both are worth remembering. They
# could see how *long* a fielder took but not where they ended up, so a
# bloop run down in the shallow outfield and a ball retrieved 320 ft away
# scored identically. And they were stated on the presentation clock, which
# made them silently dependent on pacing: unifying that clock moved every
# flight time and took triples from 8% of hits to 23% with the constants
# untouched. A threshold on an animated duration is not a baseball fact.
#
# Everything about what the ball does after it lands — how fast it is
# going when it gets there, how it bounces, how far it rolls — now lives in
# `gameplay/ground_roll.py`, in real feet and seconds. This file converts
# it to screen motion once, in `_init_ball_on_ground`.
#
# Six constants died to make that possible and are worth naming, because
# every one of them was a physical quantity wearing a render unit:
#
#   SHAPE_LAND_FACTOR           landing speed as a fraction of the flight
#                               average — 0.35 on a fly, which dropped the
#                               ball from 78 ft/s to 27 ft/s in one frame.
#                               A real fly ball lands at 52 ft/s, and it is
#                               the same 52 ft/s whether it was struck at
#                               75 mph or 108, because it is at terminal
#                               velocity by then.
#   ROLLING_DECEL_FT_S2 = 16.0  twice the high end of real grass. It had to
#                               be, to stop a ball that arrived at a third
#                               of its true speed.
#   BOUNCE_INITIAL_DURATION_MS  a hop's air time as a fixed 620 *animated*
#                               ms, independent of how hard the ball hit
#                               the ground. A hop's duration is 2u/g.
#   BOUNCE_COR / _HEIGHT_FRAC / a bounce schedule in pixels with rolling
#   _HEIGHT_MAX_PX              friction running underneath it, so the ball
#                               was braked by the grass while airborne.
#   BOUNCE_HORIZONTAL_RETENTION one flat 4% per bounce, which cannot tell a
#                               line drive skipping off the grass from a fly
#                               ball being gripped by it. Nearly all the
#                               horizontal loss is at the *first* contact
#                               and its size is set by the descent angle.
#
# Together they produced the reported bug: a ball landed in the outfield,
# lost half its speed instantly, took three cosmetic hops while friction
# ate the rest, and stopped 14 ft (median, over 500 fly balls) from where
# it touched down. `tests/test_ground_roll.py` fails if one comes back.
#
# Glove reach above the ground, in feet. A ball higher than this is over
# the fielder, not in their glove — which never came up when the first hop
# was a 3 px cosmetic bump, and matters now that a fly ball's first bounce
# clears 7 ft.
GLOVE_REACH_FT = 8.0

# Resolution and horizon of the ball's forward forecast (`_forecast_ball`),
# on the animated clock. 80 ms is finer than the ~30 ft a sprinting fielder
# and a rolling ball close on each other in one sample, and 90 steps covers
# 7.2 animated seconds — past the longest roll `ground_roll` produces, so
# the search never runs out of path before it runs out of fielder.
FORECAST_STEP_MS  = 80.0
FORECAST_MAX_STEPS = 90

# Wall containment. Landings clamp inside the wall arc so a deep gapper
# doesn't visually start past it. Rolling balls clamp closer to the wall
# and reflect their radial-outward velocity component on contact, with
# restitution < 1 so the carom loses energy.
LANDING_WALL_MARGIN_PX  = 25
# How far in front of the fence a live ball's centre is held: the drawn
# ball's radius (BALL_RADIUS_PX), so the ball is drawn *touching* the face.
# It was 8 px when the fence's base was drawn 11 px in front of the
# ellipse, which put the holding line on the drawn face; with the fence
# standing on the ellipse, 8 px would carom the ball off empty grass a few
# feet short of the wall.
BALL_WALL_MARGIN_PX     = 3
# The ball's margin in normalized-ellipse units — √((dx/a)² + (dy/b)²),
# which is 1 on the wall — since that is the form the containment step
# works in. This is the line a live ball is *held* at, and every place
# that puts a ball against the fence has to use this one expression of
# it: written as a radial `wall_r - BALL_WALL_MARGIN_PX` instead it is a
# different line at every angle but dead centre, because the ellipse's
# radius runs 440–611 px while the normalization is against the smaller
# semi-axis. `_maybe_trigger_in_flight_wall_impact` did exactly that, and
# so parked the ball a shade *outside* the boundary on every carom that
# was not to straightaway centre.
#
# It is deliberately *not* the boundary of the park — see
# `_point_outside_wall`, which tests the fence itself.
BALL_WALL_LIMIT_NORM    = 1.0 - BALL_WALL_MARGIN_PX / min(WALL_SEMI_X,
                                                          WALL_SEMI_Y)
# Fielder containment lives with the fielder constants
# (FIELDER_WALL_MARGIN_PX, below BODY_RADIUS_PX). The fence's height is
# WALL_HEIGHT_FT, beside the wall's semi-axes.
# Coefficient of restitution for wall contact during the rolling phase.
# Real ball-on-padded-wall COR is ~0.45–0.55; we run a bit under that
# (0.45) so a screamer still loses meaningful energy on impact but
# rebounds with enough momentum to visibly roll back into play instead
# of dying at the foot of the wall. The "fielder in shallow OF picks it
# up instantly" concern that justified the old 0.20 is now handled
# by self._wall_hit forcing a minimum-XBH classification regardless of
# how quickly the carom returns to a defender, so the restitution can
# be tuned for visual realism.
WALL_BOUNCE_RESTITUTION = 0.45

# In-flight wall hits — a subset of high-quality FLY/LINER contacts are
# routed past the wall so they strike the wall face on the fly rather
# than landing in the OF and rolling. Real MLB has lots of these (gappers
# off the wall, line drives that clang the corner) and they're a major
# source of doubles and triples — without this branch, the only way a
# ball reaches the wall is by rolling there post-landing, which dampens
# the variance and produces too many "long-route singles".
#
# Quality-gated: ramps from 0 probability at q=0.5 up to WALL_HIT_PROB_MAX
# at q=1.0. GROUNDER never reaches the wall in the air; POP_UP is shallow
# by definition — both shapes are excluded.
# Carry a ball has to have to reach the fence at all. The park is deepest
# to centre at 400 ft and this sits just under it, so a ball qualifies as
# a wall candidate only if it was struck hard enough to reach the fence
# somewhere. Whether it actually does depends on the angle picked next —
# down the line the wall is nearer, so a ball with less than this never
# reaches it anywhere and a ball with more may still land in front of a
# deep centre field.
#
# `WALL_HIT_QUALITY_THRESHOLD = 0.50` / `WALL_HIT_PROB_MAX = 0.22` used to
# decide this by a roll on contact quality. See _setup_hit for why that
# was over-firing.
# `WALL_REACH_FT = 380.0` is **gone**, and so are `WALL_HIT_CARRY_FT_MIN` /
# `_MAX` / `_BIAS_EXP`. The first was a single distance tested against a wall
# that runs 360 ft down the lines to 400 to centre, so a fly carrying 365 ft
# toward the corner — which clears that fence — was not even a wall candidate
# and got clamped into `IN_PLAY_LANDING_FT`'s 365 ft cap. The other three drew
# a random carry *past* the fence, discarding the carry the exit velocity had
# just been asked for.
#
# Both questions are `park.fence_verdict` now, at the ball's own bearing: it
# clears the fence, strikes the face, or lands in front. The wall-candidate
# arc is aimed at the ball's real carry, which is past the fence by
# construction for anything the verdict calls a wall ball, and in-flight
# detection (`_maybe_trigger_in_flight_wall_impact`) still ends the flight
# where the shadow crosses the line a live ball is held at.
# How far up the fence face a ball off the wall strikes it is **not solved
# for any more** — it is `_flight_height_ft` at the fence, which is the number
# `park.fence_verdict` already compared with the fence to call it a wall ball.
# What survives is the drawn ball's own radius: WALL_IMPACT_MAX_LIFT_PX and its
# home-run mirror HR_FENCE_MIN_LIFT_PX, defined beside BALL_RADIUS_PX because
# they are stated in terms of the sprite rather than the flight.
#
# Three generations reached that: `WALL_HIT_FLY_PEAK_SCALE = 0.60`, a scale on
# the FLY peak
# meant to do this same job, which could not: how high the ball is when it
# reaches the fence is a consequence of where the arc was *aimed* and how
# the flight is *paced*, and a scale on the peak can see neither. Measured
# over 162 wall balls, **54% were drawn above the top of the fence at the
# instant they struck it** — median 12 px against an 11 px fence, out to
# 27.8 px, two and a half fence-heights up — and were then planted on the
# grass in one frame. That is the reported "ball goes over the wall, then
# clips back into play". It was always possible (the same measurement on a
# linear flight gives median 7.8 px, max 18.2) but the decelerating flight
# ease made it the common case: the last 2% of the path is covered over
# the last 10% of the flight *time*, and the arc's height is keyed to the
# time, not the path.
#
# **That fix measured against the wrong fence, and the artifact survived
# it.** It bounded the lift at the moment the shadow reached the ellipse,
# but the ellipse was drawn as the fence's *top* edge, with the face hanging
# 11 px in front of it — so any lift at all put the ball above the drawn
# rim. Measured against the drawing, 98% of wall balls were still drawn a
# median 9 px over the top of the fence at impact, and jumped 9 px in one
# frame to the containment line. The fence now stands on the ellipse (see
# `_wall_geometry`), and `tests/test_wall_containment.py` measures the ball
# against `_wall_geometry()` itself rather than against a restatement of it.
#
# The cap is written shape-independent. `_is_wall_candidate` admits FLY
# and LINER, but `ball_flight` caps a liner's carry at ~320 ft against
# WALL_REACH_FT's 380, so only FLY has ever reached it — which is why
# nobody noticed that the old scale was applied to FLY alone.
# Restitution on the post-impact rolling velocity for in-flight wall
# contact. Real outfield walls have COR ~0.45–0.55; matching that lets a
# screaming liner visibly carom off the wall and roll back into play, the
# way it does in real video. The velocity is also flipped inward so the
# ball rebounds toward the fielder rather than continuing outward (and
# clipping further into the on-ground wall-containment logic). Previously
# 0.15 — at that value the ball lost nearly all momentum on impact and
# friction killed it before it could clear the wall, producing the
# "bounces in place at the wall then dies" look. The _wall_hit XBH
# override prevents a fast carom from getting misclassified as a single,
# so the restitution can be tuned for visual realism.
WALL_HIT_FLIGHT_RESTITUTION = 0.50

# Quality thresholds for grounder bounce profile (see _grounder_peaks).
SQUIBBLER_QUALITY_THRESHOLD = 0.32
SHARP_QUALITY_THRESHOLD     = 0.55

# Grounder bounce profile — first-hop peak (px above ground at apex) and
# per-bounce spacing (px of travel covered by one hop) keyed by quality
# band. Sharp contact short-hops to roughly chest height (~12 px ≈ 4 ft at
# the field render scale where a 16-px-tall fielder represents ~6 ft) and
# travels ~40 px between impacts; squibblers barely lift the ball and take
# short, frequent hops. Per-bounce height decay is GROUNDER_BOUNCE_COR_SQ
# (~real grass COR² of 0.35–0.45), so each hop retains ~40% of the previous
# peak; a 2-px floor keeps the last hops visible as hops instead of
# flattening into a roll prematurely. Bounce count is derived from travel
# distance ÷ spacing so the ball touches grass between every hop regardless
# of how far it goes — without distance scaling, a long sharp grounder
# rendered as a single 32-px arc spanning the full flight and read as a
# low fly ball clearing the infielders.
GROUNDER_BOUNCE_PROFILE = {
    "squibbler": {"first_peak_px": 5.0,  "spacing_px": 24.0},
    "medium":    {"first_peak_px": 8.0,  "spacing_px": 32.0},
    "sharp":     {"first_peak_px": 11.0, "spacing_px": 40.0},
}
GROUNDER_BOUNCE_COR_SQ      = 0.40
GROUNDER_BOUNCE_MIN_PEAK_PX = 2.0
GROUNDER_BOUNCE_MIN_COUNT   = 3
GROUNDER_BOUNCE_MAX_COUNT   = 8

THROW_PEAK_H = 30     # low arc on infield throw

# Hit shape weights — drives the "every SINGLE looks different" feel.
SHAPE_WEIGHTS = {
    "SINGLE":   [("LINER", 0.50), ("GROUNDER", 0.30), ("FLY", 0.15), ("POP_UP", 0.05)],
    "DOUBLE":   [("LINER", 0.60), ("FLY", 0.40)],
    "TRIPLE":   [("FLY", 1.00)],
    "HOME RUN": [("FLY", 1.00)],
}

# HR carry past the wall, in REAL FEET (projected per-angle by
# `_polar_point_ft`). The displayed distance is computed from the actual landing
# position rather than from a mapping, so the number on screen always matches
# where the ball lands.
#
# **How far a home run carries is not decided here any more.**
# `HR_CARRY_MIN_FT` / `_BASE_RANGE_FT` / `_QUALITY_BONUS_FT` /
# `_BIAS_EXPONENT` were a biased roll on contact quality, placing the ball a
# random 0-61 ft past whatever the fence happened to be at that bearing — so
# the home run's distance had nothing to do with the exit velocity the same
# ball had already been given, and a wall-scraper and a 460 ft blast differed
# only in a `random.random() ** 3.5`. Carry is `ball_flight.carry_distance_ft`
# now, off this ball's own launch angle and exit velocity, which is the same
# call `park.fence_verdict` made upstream when it decided this was a home run
# at all.
#
# What is left of the old calibration is a floor, and only for callers that
# assert a home run without supplying a flight — see `HR_MIN_CLEARANCE_FT`.
#
# The distribution the roll was fitted to (mean ~400 ft, p50 ~399, p75 ~417,
# p90 ~433, ~5% beyond 440) is now something the physics either reproduces or
# does not; `tests/test_hr_distance.py` measures it rather than pinning the
# roll that produced it.

# How far past the fence a home run is drawn when the caller asserted the
# outcome but the flight does not support it — a legacy caller, or a test that
# builds `HitAnimation(outcome="HOME RUN")` directly with no launch angle or
# exit velocity. In the game this never binds: the outcome is *derived* from
# `park.fence_verdict`, so a home run's carry is past the fence by
# construction. It exists so the picture can never contradict the banner.
HR_MIN_CLEARANCE_FT = 6.0

# Fielder motion. Constant-velocity with acceleration/deceleration phases —
# exponential easing produced a "snap to position then freeze" look that
# read as unnatural. Real fielders ramp up, cruise, and decelerate.
#
# Stated in real feet per second, and it is the only place fielder speed is
# stated at all. It used to be `FIELDER_MAX_SPEED_PX_MS = 0.040` — px per
# *animated* ms — which folded three separate things into one number: the
# real sprint speed, the anisotropy of the projection, and the animation's
# time dilation. `_travel_ms` now unfolds them at the point of use.
#
# MLB average Sprint Speed. Note this one is legitimately a top speed: it
# is spent against `FIELDER_ACCEL_TIME_S`, so a fielder covering 30 ft
# averages well under it. (Contrast the batter-runner, where using Sprint
# Speed as an average is the trap `infield_timing` documents.)
FIELDER_SPRINT_FT_S = 27.0
# Spread of batter-runner top speed, ft/s. MLB is roughly 23 (slow) to 30
# (elite) around a 27 mean, so ~1.8 puts almost everyone in that band.
RUNNER_SPRINT_SIGMA_FTS = 1.8
# Difficulty, converted from `out_probability_modifier` into seconds on the
# runner's clock. At 0.5 the spread across ROOKIE (0.7) to HALL_OF_FAME
# (1.6) is -0.15 s to +0.30 s of runner time — enough to move close plays
# without letting difficulty overrule the physics on routine ones.
DIFFICULTY_SECONDS_PER_MODIFIER = 0.5
# Real seconds to ramp from a standing start to full sprint.
FIELDER_ACCEL_TIME_S    = 0.22
FIELDER_DECEL_RADIUS_PX = 28.0          # start slowing within this radius of target
FIELDER_DECEL_FLOOR     = 0.20          # never below 20% speed in decel zone
# See-react-step, in real seconds: a real fielder needs 200–400 ms before
# the first stride. Jittered per fielder so they don't all start in sync.
REACTION_DELAY_MIN_S    = 0.200
REACTION_DELAY_MAX_S    = 0.380
# Per-role reaction-delay bonus on top of the base. The pitcher just
# released the ball — in their follow-through they're off-balance,
# falling toward the first-base side with their glove nowhere near
# ready, and need extra time to recover before reacting to contact.
# The catcher starts in a deep crouch behind the plate and similarly
# needs more time. Both end up routinely beaten to grounders by IFs,
# which keeps the realistic "comebackers only" balance for the pitcher
# and stops the catcher claiming popups they'd never actually take.
#
# The pitcher's bias is deliberately larger than a pure see-react
# figure: at 0.90 s on top of the 0.20–0.38 s base they're frozen at the
# mound for ~1.1–1.3 s, which is about how long recovery from the
# follow-through actually takes. A ball hit hard up the middle covers
# the 60 ft to the mound well inside that window, so it goes past a
# pitcher who hasn't squared up yet — the real reason comebackers are
# hits far more often than outs.
#
# These are now the real seconds that comment always claimed. Charged
# against the old dilated clock the same numbers bought roughly 0.4 s of
# real recovery, so the pitcher was reacting more than twice as fast as
# documented — the honest clock is what makes the figure mean what it says.
ROLE_REACTION_BIAS_S = {
    "P": 0.90,
    "C": 0.32,
}

# Chance the pitcher cleanly handles a ball hit back through the box,
# as (soft contact, hard contact) — interpolated by contact quality and
# rolled once per batted ball.
#
# Geometry alone can't express this. A ball hit straight up the middle
# *always* passes within the pitcher's intercept reach, so a purely
# positional model converts every one of them into a comebacker out.
# Real pitchers are compromised fielders: they field the weak roller
# and the soft one-hopper routinely, and they almost never turn a
# scorched grounder or a liner up the middle into an out — those go
# through the box for a base hit. When the roll fails, the pitcher is
# dropped from the intercept pool for the whole play (see
# _eligible_intercept_pool), so the ball passes through them and the
# middle infielders get their normal chance to range over and cut it
# off. Shapes absent from this table (FLY, POP_UP) are already handled
# by the lift/eligibility gates and never roll.
PITCHER_CLEAN_FIELD_PROB = {
    "GROUNDER": (0.95, 0.15),
    "LINER":    (0.35, 0.04),
}

# Per-role maximum intercept range, in real feet from home position.
# Pitchers and catchers have very limited mobility off the bat — pitchers
# because they're in follow-through, catchers because they're crouched
# behind the plate with gear. They only field balls that come close to
# them; anything beyond this radius gets called off / handed to an
# infielder. Without this constraint the pitcher sat at the geographic
# center of the diamond and intercepted half the grounders, since their
# perpendicular foot on most trajectories is only a step or two away.
#
# Stated in feet rather than the old 28/32 px because a pixel radius is
# not a circle on the field: under the anisotropic projection the same
# 28 px bought 15 ft of lateral range but 25 ft straight back, so the
# pitcher's zone was an ellipse pointing at centre field.
ROLE_MAX_INTERCEPT_DIST_FT = {
    "P": 15.0,
    "C": 17.0,
}

# The middle infield. Their zone is the one the ball crosses on its way to
# centre field, so they are the pair whose ranging reads wrong first.
MIDDLE_INFIELD_ROLES = ["2B", "SS"]

# `INFIELD_LOW_BALL_RANGE_PX = 55` and `INFIELD_CHASE_RANGE_PX = 130` used
# to live here, capping how far an infielder could reach and run at a
# GROUNDER or LINER. Both are gone, and neither was physics — they were
# corrections for the clock. A fielder spending a real 27 ft/s sprint
# against a real ~1.5 s grounder now covers about 30 ft on his own, which
# is what the 55 px cap was hand-setting, so the cap has nothing left to
# do. See PRESENTATION_TIME_SCALE.
#
# What remains capped is genuinely positional, not temporal:
# ROLE_MAX_INTERCEPT_DIST_PX (a pitcher in his follow-through and a
# crouched catcher really do have tiny fielding zones) and
# PITCHER_CLEAN_FIELD_PROB (a pitcher really is a compromised fielder on
# a ball hit at him). Those model the players; the deleted pair modelled
# the renderer.

# Decel radius applied once the ball is past a chasing infielder. Wide, so
# they coast down over ~90 px instead of braking on the spot — the whole
# point of the chase is that it ends by being beaten, not by stopping.
CHASE_PULL_UP_DECEL_PX = 90

# How close a range-capped fielder has to get to their pull-up spot before
# they stop breaking at it and start drifting with the ball instead (see
# `_pursuit_point`). Small on purpose: this is "arrived", not "nearly
# there" — leaving the break early would cut the sprint that sells the
# attempt short.
PULL_UP_ARRIVED_PX = 6

# Speed a pulled-up fielder drifts at, as a fraction of their sprint. They
# have already been beaten by the ball; what's left is shading toward its
# line and trailing it, which is a jog. Left at full speed the drift reads
# as a second sprint — and since the ball is usually still short of them
# when they pull up, that sprint is briefly *backwards*, toward the plate.
PULL_UP_DRIFT_SPEED_FRAC = 0.45

# Per-role post-landing chase radius. Pitchers and catchers have small
# fielding zones — a pitcher in real baseball fields comebackers and
# slow rollers right at the mound, but never chases a ball that's
# already in the IFs' coverage. Catchers similarly only range out for
# bunts and short tappers. Other roles inherit POST_LAND_CHASE_RADIUS_FT,
# which keeps the IF/OF cooperative chase wide enough to cover the diamond.
ROLE_POST_LAND_CHASE_RADIUS_FT = {
    "P": 25.0,
    "C": 20.0,
}

# Per-role override for `_ball_past_fielder` — the radial distance past
# the fielder's home (measured from HOME plate) at which they bail out
# of the chase and defer to a deeper defender. Pitchers and catchers
# use 0: the moment the ball is radially past their home, they hand
# off to the infielders. Other infielders keep the default 30 px so
# they don't bail out mid-range. Outfielders are exempt (see
# `_ball_past_fielder` — past an OF is the wall, not another defender).
ROLE_BAIL_OUT_BEHIND_PX = {
    "P": 0,
    "C": 0,
}
SWAY_AMPLITUDE          = 1.6
SWAY_FREQUENCY          = 0.0018        # rad/ms
LEAN_BASE_PX            = 5.0           # initial lean magnitude
LEAN_GROWTH_PX          = 18.0          # additional lean magnitude as play progresses

BODY_RADIUS_PX          = 8
BODY_COLOR              = (220, 220, 220)
GLOVE_COLOR             = (255, 200, 100)

# The "!" that pops over a fielder the instant they are charged with an
# error. Until now the only thing that said an error had happened was the
# banner, several seconds later and after the runner had already been put
# on base — so a muff read on screen as "the ball bounced oddly" and a
# ball through the shortstop read as an ordinary base hit. This is the one
# thing on screen that reports `is_error` before the banner does, and it
# is drawn over the fielder who actually made it (`_error_role`), which is
# not always the primary: a ball through the SS is retrieved by the LF,
# and the LF did nothing wrong.
#
# Stated in real seconds and brought onto the animated clock by `_anim_ms`
# like every other duration in this file, so it lasts the same wall-clock
# time whatever time scale the play is running at.
ERROR_MARK_HOLD_S       = 1.10          # full brightness before the fade
ERROR_MARK_FADE_S       = 0.45
ERROR_MARK_POP_S        = 0.16          # rise from the head, on appearance
ERROR_MARK_RISE_PX      = 6.0
ERROR_MARK_OFFSET_PX    = 17            # above the body's centre
# The amber "reached, but not earned". Taken from the shared palette rather
# than restated: it is also the pitchviz trail dot
# (pitch_simulation._finalize_batted_ball) and the ScoreKeeper colour, and
# this comment used to *list* those copies, which is how you can tell there
# were four of them.
ERROR_MARK_COLOR        = outcomes.ERROR_COLOR

# How close to the fence a fielder may get, and the *only* thing that
# stops them leaving the park: every target a defender is given is the
# answer to a physical question — where the ball is, where it will land,
# where it will come to rest — and a wall-candidate or HOME RUN
# `_hit_end` is beyond the fence by construction. Nothing downstream of
# that has any notion of a boundary, so an outfielder chasing one ran
# straight through the wall into the black.
#
# Containment is applied at the mover (`_step_fielder`) and once more
# over every fielder at the end of `update`, rather than at each of the
# half-dozen places a target is set. The targets are allowed to be off
# the field — a fielder running at a ball that leaves the park is what
# a fielder does — it is only the body that isn't.
#
# The ellipse is where the fence meets the grass (see `_wall_geometry`), so
# the body radius alone puts a fielder's marker against the base of the
# fence. It used to add WALL_FACE_HEIGHT_PX on top, back when the ellipse
# was drawn as the fence's *top* and its base sat that far in front of it.
FIELDER_WALL_MARGIN_PX  = BODY_RADIUS_PX

# Ball sprite. Deliberately *not* to scale: a real baseball is ~0.24 ft
# across against a fielder's ~2 ft of shoulder, which at this projection
# would be a 2 px dot — invisible while moving, and the ball is the one
# thing on screen the eye has to track. So it stays oversized; the only
# question is by how much. At radius 5 it read as 0.63x the fielder's
# width, which made the ball look like a thrown melon. Radius 4 keeps it
# comfortably trackable at 0.5x — still far larger than life, but the
# fielders now clearly dwarf it, which is the relationship that sells the
# scale of the field.
#
# Purely cosmetic. The catch and secure distances (INTERCEPT_REACH_PX,
# SECURE_RADIUS_PX) are gameplay tuning measured between body and ball
# *centres*, and the only other readers are the two arc bounds below, which
# shape how a flight is drawn — so resizing the sprite cannot change any
# outcome.
BALL_RADIUS_PX          = 3
BALL_SHADOW_W_PX        = 8             # ellipse, flattened by the camera tilt
BALL_SHADOW_H_PX        = 3

# At the fence, the whole drawn ball is on one side of its rim: below it for
# a ball off the wall, above it for a home run. Stated against the drawn
# ball rather than its centre because the ball is 3 px of radius on a face
# 13.2 px tall — a centre a hair under the rim still draws half the ball over
# the top, and that is the artifact these exist to prevent. A home run that
# clears by half a foot draws its centre at 13.75 px against a 13.2 px rim.
#
# `park.fence_verdict` has already decided which side each ball is on, off
# its physical height at the fence; these only make the picture say so. The
# drawn arc is a sine in screen pixels, not the physical trajectory, so
# without them a wall-scraping home run — whose carry ends a few feet past
# the fence, where a sine has almost no height left — is drawn going
# *through* the face, and a wall ball can be drawn over it.
WALL_IMPACT_MAX_LIFT_PX = WALL_FACE_HEIGHT_PX - BALL_RADIUS_PX
HR_FENCE_MIN_LIFT_PX    = WALL_FACE_HEIGHT_PX + BALL_RADIUS_PX
# How far *past* the fence a home run's rim clearance is solved for, in real
# feet of path. The animation samples the flight once a frame, so the frame on
# which the ball is seen to cross the fence is up to one frame's travel beyond
# it — and on the real descent (`ball_flight.DRAG_APEX_ANCHORS`) a ball at the
# fence is falling at a foot or more per foot of path, which is 1.3-2.1 px a
# frame at 60 fps and double that at 30. Solved at the crossing itself, a
# wall-scraper drew its bottom edge a pixel into the face on the very frame
# the viewer is watching for it. Two and a half feet is one frame's travel at
# 30 fps with a little over.
HR_RIM_CLEARANCE_FT     = 2.5

# Hit chase phase. After the ball lands on a SINGLE/DOUBLE/TRIPLE, the
# primary fielder keeps running until they reach the ball, then the
# animation pauses. SECURE_RADIUS is the body+ball overlap distance
# (roughly the body radius) at which the ball is "secured." No timeout —
# friction guarantees the ball stops eventually, and the fielder converges
# afterwards; we let the play run to a natural close rather than truncating.
SECURE_RADIUS_PX        = 14
# How far in front of their home position a fielder has to have come before
# the play counts as a charge rather than a set throw. See _play_geometry.
CHARGING_MARGIN_FT      = 2.0

# In-flight interception tuning. INTERCEPT_REACH_PX is the screen-space
# distance from a fielder's body to the ball at which an in-flight catch
# fires; tuned slightly above SECURE_RADIUS_PX so a fielder positioned
# in the ball's path will catch even if their step is half a beat off,
# but a fielder a clean half-stride away cleanly misses. INTERCEPT_GRACE_S
# is the timing slack used by fielder routing to decide whether a fielder
# can plausibly make a play on the path (so they actually run a route,
# instead of standing at home watching).
INTERCEPT_REACH_PX      = 12
# How high a fielder can catch, and it is `GLOVE_REACH_FT` because there is
# only one answer to that question: the same glove takes the ball out of the
# air here and picks it off a hop in `_update_hit`. Converted at this seam,
# like every other real quantity in this file.
#
# **It was a bare 25 px whose comment said "px ≈ ft × 2.5 at the render
# scale", and the render scale is `FT_TO_PX_Y` = 1.10** — so what read as a
# 10 ft ceiling was a 23 ft one, and fielders were catching balls two storeys
# over their heads. The units drifted out from under it (CLAUDE.md records
# the same trap for `EV_CALIBRATION` and the batted-ball offset anchors); the
# tell was that nothing in the file could state it in feet.
#
# Worth 8 points of line-drive BABIP on its own (.406 -> .492 measured at
# LEAGUE over 2,000 balls in play), because the ball a fielder is not tall
# enough to reach is exactly the line drive over the infield that ought to
# fall in. Fly balls are untouched at .039: a fly comes *down* through this
# ceiling into a waiting glove, so where the ceiling sits never decided one.
INTERCEPT_MAX_LIFT_PX   = GLOVE_REACH_FT * FT_TO_PX_Y
# Real seconds — it is a fielder's margin for error, so it belongs on the
# same clock as their sprint and their reaction, not on the render's.
INTERCEPT_GRACE_S       = 0.22

# Throw-to-1B sub-animation, in real seconds.
#
# The hold and the throw are no longer fixed: `_trigger_in_flight_intercept`
# takes them from the `PlayTiming` that decided the play, so the ball leaves
# the fielder's hand after the modelled release time and is in the air for
# the modelled flight time. That is what stops the picture and the verdict
# from being two different plays — a throw from deep in the hole now
# visibly takes longer than a throw from right on top of the bag, and it is
# longer by exactly the amount that lost the runner.
#
# GO_THROW_S is only the nominal flight allowed by the pre-fielding cover
# budget. Live throws always use their physical flight time. The catch
# hold is presentation after both arrivals and never changes the race.
GO_THROW_S              = 0.76
GO_CATCH_HOLD_S         = 0.42

# The scheduled event that names each kind of running out.
_OUT_LABELS = {"tag": "TAG OUT", "force": "FORCE OUT",
               "batter_before_first": "FORCE OUT", "appeal": "APPEAL OUT"}

# ---- First-base coverage --------------------------------------------------
# The contact anchor is the actual bag. Cosmetic sprite offsets must not
# shorten a carry or let a defender retire a runner before touching first.
FIRST_BASE_BAG_POS = BASES["1B"]

# Who covers first base, in strict preference order — a priority list,
# not a race. The bag belongs to the 1B; when the 1B is the one fielding
# the ball, the pitcher breaks over to take the throw (the canonical 3-1).
# The 2B covering first is a busted play in real baseball — it happens,
# but only when nobody ahead of them can get there — so they sit at the
# end of the list instead of competing on ETA.
#
# This was an ETA race with preference bonuses, and it lost to its own
# tuning: the pitcher's 0.90 s follow-through bias (ROLE_REACTION_BIAS_S)
# went into their ETA, which pushed them past COVER_IN_TIME_BUDGET_S on
# about a third of right-side grounders and handed the bag to the 2B —
# who then abandoned balls hit into their own zone to go stand on it.
# See `Fielder.break_delay_s` for the other half of that fix.
COVER_ROLE_PRIORITY = ["1B", "P", "2B"]

# Nominal waiting allowance for selecting coverage before fielding, in
# real seconds. After fielding, the release uses the selected receiver's
# actual approach; no cosmetic wait may be added after the verdict.
GO_COVER_WAIT_MAX_S = 1.40

# A cover man is "in time" if they can reach the bag before a maximally
# delayed throw would land on it. This is the veto on COVER_ROLE_PRIORITY:
# the point of the whole mechanism is that the bag is occupied when the
# ball arrives, and a stylistic preference must never outrank that.
#
# It is measured from the moment the ball is *fielded*, not from contact,
# and _route_first_base_cover adds the time still left before that moment.
# Compared naively against an ETA from contact it vetoes everybody: the
# 60 ft from the mound to the bag is ~2.2 s of fielder motion, well past
# this budget on its own, so the pitcher failed every 3-1 and the bag fell
# through to the 2B. A cover man has the whole flight of the ball to get
# there, and that is most of the time they get.
COVER_IN_TIME_BUDGET_S = GO_COVER_WAIT_MAX_S + GO_THROW_S

# Extra budget the fielder already running to the bag gets, so the job
# doesn't change hands over a few ms of jitter. Without it two candidates
# either side of the in-time line can trade the assignment frame to frame
# and both end up jogging in place.
COVER_INCUMBENT_BONUS_S = 0.25

# How far the 1B may range from their home position to play a GROUNDER,
# in real feet. Their home already sits ~13 ft behind and inside the bag,
# so this is "how much further off it will they go" — deliberately tight,
# because every foot the 1B ranges is a foot they have to sprint back
# before a throw arrives, and they start that sprint from off the bag.
# Balls outside it belong to the 2B/pitcher and the 1B stays home to take
# the throw. Grounder-only: there's no throw to beat on a pop-up or liner,
# so the 1B is free to range on those.
#
# This is the one range cap that survived the clock unification, and it is
# kept because it is not a clock correction: it encodes a *responsibility*
# (the 1B owes the bag) that stays true at any pacing. It was 55 px, which
# under the anisotropic projection meant 30 ft of lateral ground but 50 ft
# straight in — the same cap buying wildly different range depending on
# which way the ball went. Stated in feet it is one distance.
FIRST_BASE_GROUNDER_RANGE_FT = 30.0

# How far from home a ground ball can be fielded and still be an infield
# play — roughly the outfield grass line, a step behind the deepest
# middle-infield alignment (~145 ft). Past it there is no throw to first
# worth making: the runner is nearly there, and the defense's job is to
# hold them to a single. A grounder fielded beyond this goes to the
# base-advance race instead, whoever picked it up.
INFIELD_PLAY_MAX_FT = 160.0

# Post-landing chase radius. Wider than the in-flight chase commitment
# because once the ball is on the ground, every nearby defender pitches
# in (the closest one secures it). 120 ft covers the IF/OF boundary
# so an OF in shallow position will pick up a grounder that rolled
# past the IFs. The old 220 px radius covered 119 ft laterally but 200 ft
# toward the plate under this field projection, changing who could secure
# the same play according to its direction.
POST_LAND_CHASE_RADIUS_FT = 120.0

# How far past an infielder (measured radially from home plate) the live
# ball must be before the infielder bails out and lets the OF take over.
# ~12 ft at the render scale — enough that the ball is unambiguously
# behind them, not just at the edge of their range. Pitchers and catchers
# share this gate; outfielders are exempt (they're the last line of
# defense, so anything past them is wall-bound, not OF-handoff). Without
# this gate, an SS visibly chased a sharp grounder ~150 ft into shallow
# LF while the LF stood watching.
BAIL_OUT_BEHIND_PX = 30


def _lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


# ---- Flight deceleration ---------------------------------------------------
#
# A batted ball is slower when it reaches the grass than it was when it
# left the bat, and `ground_roll` already says by how much. The flight did
# not: horizontal motion was linear in time, so the ball crossed its whole
# path at its *average* speed and then changed speed in a single frame at
# the landing transition — down to 53% of it on a 90 mph grounder and to
# 8% on a 45 mph roller, which is the ball visibly hitting a wall of
# molasses the moment it reaches the outfield grass. Every shape had it
# (0.61-0.95 across the airborne ones); the grounder is worst because its
# whole path is the part where a ball is decelerating hardest.
#
# The fix is not a new model — it is the model that was already written
# down. `ground_roll.grounder_landing_fraction` derives the end-of-path
# speed by assuming a roughly uniform deceleration from v0 to v_end whose
# time-average is the retention curve's `r * v0`; all that was missing was
# for the animation to fly that profile instead of the average of it.
# Velocity linear in time makes position quadratic, and parameterising on
# `f` = landing speed / average speed gives the whole family at once:
#
#     p(u) = (2 - f) u - (1 - f) u²
#
# f = 1 is the old linear motion, f = 0 is a ball that dies exactly as it
# arrives. It covers the same path in the same time as the linear one, so
# `flight_time_s`, `duration_ms` and every whole-flight schedule built on
# them are untouched; what changes is that the ball arrives travelling at
# precisely the speed `_init_ball_on_ground` then hands to `ground_roll`.
#
# The implied contact speed, `(2 - f) * v_avg`, is the check that this is
# physics and not an easing curve: on a grounder it comes out at the exit
# velocity itself (v_avg = r·EV and v_end = (2r-1)·EV, so v0 = EV), and on
# a 100 mph line drive at 145 ft/s against a horizontal component of 143.


def _decel_path_fraction(u, end_speed_ratio):
    """Fraction of the path covered at time fraction `u`.

    `end_speed_ratio` is the ball's speed at landing over its average
    speed across the flight. Clamped into [0, 1]: above 1 would mean a
    ball that speeds up on its way down, and below 0 one that goes
    backwards.
    """
    u = max(0.0, min(1.0, u))
    f = max(0.0, min(1.0, end_speed_ratio))
    return (2.0 - f) * u - (1.0 - f) * u * u


def _decel_time_fraction(s, end_speed_ratio):
    """Inverse of `_decel_path_fraction` — when the ball reaches `s`.

    The positive root of `(1-f)u² - (2-f)u + s = 0`. Needed wherever the
    defense asks "when does the ball get *here*" about a point partway
    down the path, which is `_path_intercept` on the two low shapes.
    """
    s = max(0.0, min(1.0, s))
    f = max(0.0, min(1.0, end_speed_ratio))
    a = 1.0 - f
    if a < 1e-9:
        return s
    b = 2.0 - f
    disc = max(0.0, b * b - 4.0 * a * s)
    return max(0.0, min(1.0, (b - math.sqrt(disc)) / (2.0 * a)))


def _arc_sine(a, b, peak, t, phase=None, ground=None):
    """Standard sin-shaped arc — every airborne ball and every throw.

    `t` places the ball along the path and `phase` drives the vertical
    arc. They are the same number only when the flight is unretarded: the
    apex is halfway through the *flight time*, which under a decelerating
    horizontal is past the halfway point of the path.

    A line drive used to have its own copy of this with an ease-out
    (1−(1−t)²) for a 'shot' feel, but that pulls horizontal velocity to
    zero at landing — the ball appeared to pause before its roll picked
    up. Pacing is not a feel choice any more: `_decel_path_fraction`
    hands this the ball's real position and it arrives at the speed
    `ground_roll` is about to take it at.

    **No batted ball comes through here any more** — an airborne ball's
    height is `_flight_height_ft`, a real flight arc. What is left is the
    infield throw (`THROW_PEAK_H`), which is genuinely cosmetic: nothing
    decides anything off how high a throw arcs.
    """
    t = max(0.0, min(1.0, t))
    phase = t if phase is None else max(0.0, min(1.0, phase))
    x, y = ground if ground is not None else _lerp(a, b, t)
    lift = peak * math.sin(math.pi * phase)
    return (x, y - lift)


def _arc_grounder(a, b, peaks, t, phase=None, ground=None):
    """Variable-bounce arc; one parabolic hop per entry in `peaks`, with the
    ball touching ground at every segment boundary.

    The hops are split evenly over `phase`, the flight *time*, not over
    `t`, the path — so a decelerating grounder takes hops of equal
    duration that cover progressively less ground, which is what a ball
    losing speed does. Keying them to the path instead spends the same
    hop count over a shrinking distance per unit time, and the last hop
    of a dying roller becomes one long float through 58% of the flight.
    """
    t = max(0.0, min(1.0, t))
    phase = t if phase is None else max(0.0, min(1.0, phase))
    x, y = ground if ground is not None else _lerp(a, b, t)
    n = len(peaks)
    bounce_idx = min(n - 1, int(phase * n))
    bounce_t = (phase * n) % 1.0
    lift = peaks[bounce_idx] * math.sin(math.pi * bounce_t)
    return (x, y - lift)


def _grounder_peaks(quality, distance_px=None):
    """Pick bounce profile from contact quality and travel distance.

    Real grounders take many short hops as they travel — each bounce loses
    ~60% of its height (COR² ≈ 0.4). The ball touches grass between every
    hop, so a sharp grounder that travels into the OF visibly rolls through
    the IF rather than arcing over it. Without distance-scaled bounce count,
    a long sharp-grounder hit used a single 32-px arc spanning the full
    flight, which read as a low fly clearing the infielders — defeating the
    point of classifying the contact as a grounder.

    `_arc_grounder` plays one hop per peak entry, so scaling the count with
    distance keeps each hop ~spacing_px wide regardless of how far the ball
    goes. Peaks are clamped to GROUNDER_BOUNCE_MIN_PEAK_PX so the final
    hops still render as hops instead of flattening into a roll.
    """
    if quality < SQUIBBLER_QUALITY_THRESHOLD:
        profile = GROUNDER_BOUNCE_PROFILE["squibbler"]
    elif quality < SHARP_QUALITY_THRESHOLD:
        profile = GROUNDER_BOUNCE_PROFILE["medium"]
    else:
        profile = GROUNDER_BOUNCE_PROFILE["sharp"]

    if distance_px is None:
        n_bounces = GROUNDER_BOUNCE_MIN_COUNT
    else:
        n_bounces = max(GROUNDER_BOUNCE_MIN_COUNT,
                        min(GROUNDER_BOUNCE_MAX_COUNT,
                            int(round(distance_px / profile["spacing_px"]))))

    peaks = []
    h = profile["first_peak_px"]
    for _ in range(n_bounces):
        peaks.append(max(GROUNDER_BOUNCE_MIN_PEAK_PX, h))
        h *= GROUNDER_BOUNCE_COR_SQ
    return tuple(peaks)


def _wall_r_at(angle):
    """Polar wall radius (px) at angle `angle` (radians, from +x axis CCW),
    for the elliptical outfield wall. Used both for landing clamps and for
    placing fielders / HR landings relative to the wall.
    """
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    return WALL_SEMI_X * WALL_SEMI_Y / math.hypot(WALL_SEMI_Y * cos_a,
                                                  WALL_SEMI_X * sin_a)


def _clamp_inside_wall(point, margin):
    """Clamp a point to inside the elliptical outfield wall, with a margin in
    pixels measured along the polar radius at that angle.
    """
    dx = point[0] - HOME[0]
    dy_math = HOME[1] - point[1]   # +y outward (math convention)
    dist = math.hypot(dx, dy_math)
    if dist == 0:
        return point
    angle = math.atan2(dy_math, dx)
    limit = _wall_r_at(angle) - margin
    if dist <= limit:
        return point
    s = limit / dist
    return (HOME[0] + dx * s, HOME[1] - dy_math * s)


def _point_outside_wall(point):
    """True when a point on the *ground* lies beyond the outfield wall.

    The boundary is the fence. A ball that reached it and is rattling
    around at its foot reads False no matter how hard it caromed, because
    `_step_ball_on_ground` holds a live ball at BALL_WALL_LIMIT_NORM,
    comfortably inside. Anything that reads True got there by being
    *aimed* past the wall: a home run, or the overshoot point of a
    wall-candidate flight.

    It used to test BALL_WALL_LIMIT_NORM itself, which is that holding
    line — 8 px inside the fence at centre field and 11 down the line. So
    a band in front of the fence read "out of the park", and a ball still
    in flight goes straight through it: a fly ball approaching the wall
    low was hidden by `_ball_behind_wall` for the last several frames
    before it got there and then reappeared at the fence. That is half of
    the reported "the ball clips and abruptly appears back in play"; the
    other half was the impact point itself landing outside this line.

    Home runs clear the fence by as little as a pixel of screen radius
    (the carry distribution is dominated by wall-scrapers), so a test
    with any slack in it would call half of them still in the park.
    """
    dx = point[0] - HOME[0]
    dy_math = HOME[1] - point[1]
    ellipse_d = math.hypot(dx / WALL_SEMI_X, dy_math / WALL_SEMI_Y)
    # On the line counts as past it. A wall-scraping home run clears by a
    # hair, so a strict `>` leaves those drawn as a white dot in the black
    # beyond the fence, which is the artifact
    # `test_a_home_run_ball_is_gone_once_it_lands` was written for.
    return ellipse_d >= 1.0


def _polar_point_ft(angle, dist_ft):
    """(x, y) in pygame coords for a polar landing in the *real* field — angle
    is the real-field bearing (90° = straight to CF), distance is in real
    feet. The anisotropic projection then renders the same physical landing
    point wide-and-shallow on screen.
    """
    return _to_screen(dist_ft * math.cos(angle), dist_ft * math.sin(angle))


def _screen_angle_of(field_rad):
    """A real-field bearing as the equivalent *screen-polar* angle.

    The two spaces are the standing trap in this module: the real foul lines
    are at 45°/135° in field feet and at ~30.7°/149.3° on screen, because the
    projection is anisotropic. Anything that reaches the wall — home runs, wall
    caroms, foul home runs — is written in screen polar, because the wall is;
    everything else is written in feet. `spray` speaks feet, so this is the one
    place a spray angle crosses over.
    """
    return math.atan2(math.sin(field_rad) * FT_TO_PX_Y,
                      math.cos(field_rad) * FT_TO_PX_X)


# HR direction. Pulled home runs are the dominant pattern in real MLB (~55-60%
# pulled, ~10% opposite field, the rest straightaway), and that now *emerges*:
# a ball has to be met out in front to be driven, being met out in front means
# the bat is further round, and `spray` reads the bat.
#
# `HR_INSIDE_NORM_PX`, `HR_PULL_SHIFT_RAD` and `HR_BASE_PULL_RAD` are **gone**
# with the model that needed them — a pull bias derived from the *pitch's*
# inside/outside location, which was this file's own second answer to the
# question `spray` now answers once.
#
# The sigma came down from 20° with them. It was noise around a mean that
# carried very little information (the location bias could shift it 29° at
# most, against 20° of scatter); the mean is a real measurement now, so the
# scatter around it can be what it is — the several degrees of variation two
# identically-struck balls really do show.
# `HR_ANGLE_SIGMA_RAD`, `HR_FOUL_MARGIN_RAD` and `HR_ANGLE_MAX_TRIES` are
# **gone** with `_sample_hr_angle`. They scattered the home run's bearing 7
# degrees around the swing's own — the last place in this file that re-drew a
# direction the bat had already given, and the fair-ball path next door had
# never done it.
#
# It had to go once the fence decided home runs rather than a roll:
# `hit_outcome_manager` asks `park.fence_verdict` at the *bat's* bearing, and
# the park is 40 ft deeper to centre than down the line, so a ball that cleared
# at 47 degrees and was then jittered toward centre would have been drawn
# landing short of a fence it had officially left. A home run takes
# `_fair_field_angle` now, exactly like every other fair ball.

# Sigma was 9° with a hard clamp to 50°–130° of screen angle. That clamp
# sits well inside the foul lines (which are at ~30.7°/149.3° on screen),
# so home runs could never reach the corners — where the wall is nearest
# and short home runs come from. Every HR landed in the 382–400 ft band of
# wall, which is why distances ran 392–476 ft with a mean of 423.


_FAIR_DRAW_MIN_RAD = FOUL_LINE_FIELD_RIGHT_RAD + FAIR_DRAW_MARGIN_RAD
_FAIR_DRAW_MAX_RAD = FOUL_LINE_FIELD_LEFT_RAD - FAIR_DRAW_MARGIN_RAD


def _fair_field_angle(spray_field_rad, allow_foul=False):
    """A spray bearing as a real-field angle fit to draw.

    `spray` bounds a fair ball inside the real foul lines already, so this is
    an inset of half a degree and not a clamp — the only ball it moves is one
    landing at exactly 45.0°, which would otherwise draw *on* the line. A real
    clamp here would pile every out-of-range ball onto the two boundary angles,
    which is the defect `_sample_hr_angle` exists to avoid.

    `allow_foul` is for the home run, whose angle is then rejection-sampled
    against the poles anyway, and for the foul, which is outside the lines by
    definition. `None` means a caller that has no swing behind it (a legacy
    outcome string); dead centre is the honest answer there.
    """
    if spray_field_rad is None:
        return math.radians(90.0)
    if allow_foul:
        return spray_field_rad
    return max(_FAIR_DRAW_MIN_RAD, min(_FAIR_DRAW_MAX_RAD, spray_field_rad))


def _is_fair_field_angle(field_rad):
    """Is this real-field bearing inside the drawable fair wedge?

    The complement of `_fair_field_angle`'s inset, stated once so the
    sidespin guard's notion of "still fair" and the landing picker's
    cannot drift apart by the size of `FAIR_DRAW_MARGIN_RAD` itself.
    """
    return _FAIR_DRAW_MIN_RAD <= field_rad <= _FAIR_DRAW_MAX_RAD


def _pick_hit_landing(outcome, shape, quality=1.0, spray_field_rad=None,
                      ev_mph=None, launch_deg=None):
    """Pick a landing point for the contact.

    **The direction is an input now**, not a draw. `spray_field_rad` is the
    ball's real-field bearing, read off the bat's own face at the moment it met
    the ball (`spray`), and it is the same number for a ball in play, a home
    run and a foul. What is still sampled here is *depth* — how far the ball
    carried — which comes from the exit velocity through the same projectile
    identity that gives it its hang time.

    Before this the lateral angle was `random.uniform(50°, 130°)` for a ball in
    play, a pitch-location bias for a home run, and a `random.choice((-1, 1))`
    for a ball that reached the wall: three answers, none of them the swing.
    Hit vs. out still emerges from whether a fielder reaches the ball, and the
    landing is still unbiased *with respect to the fielders* — nothing here
    steers toward a gap or a glove.
    """
    if outcome == "IN_PLAY":
        # Passed in, not re-drawn: both jitter, so drawing either here would
        # give this ball a different flight from the one its hang time, its
        # wall candidacy and the home-run verdict were computed against. The
        # fallback for the angle is the shape's band centre, which is exactly
        # what this function used before the angle was carried, so a legacy
        # caller sees no change.
        ev = ev_mph if ev_mph is not None else contact_audio.exit_velocity_mph(quality)
        launch = (launch_deg if launch_deg is not None
                  else ball_flight.launch_angle_for_shape(shape))
        angle = _fair_field_angle(spray_field_rad)

        if shape == "GROUNDER":
            # A ground ball is not a projectile: where it stops is friction and
            # whether anybody cut it off, so it keeps a depth range, indexed on
            # exit velocity. The quality map this replaced put nearly every
            # grounder at the deep end, because quality's real median is 0.88.
            dist_min, dist_max = IN_PLAY_LANDING_FT["GROUNDER"]
            mid = dist_min + (dist_max - dist_min) * ball_flight.ground_depth_fraction(ev)
            spread = (dist_max - dist_min) * 0.18
            # `mid` is clamped into the range *before* the window is built, and
            # that ordering is the whole point. Written as
            # `uniform(max(dist_min, mid - spread), min(dist_max, mid + spread))`
            # the bounds cross over as soon as `mid` sits more than `spread`
            # outside the range — and `random.uniform(a, b)` does not care which
            # way round its arguments are, it samples `[b, a]`. So the clamp
            # inverted into its own opposite exactly where it was needed.
            mid = min(max(mid, dist_min), dist_max)
            dist_ft = random.uniform(max(dist_min, mid - spread),
                                     min(dist_max, mid + spread))
        else:
            # **An airborne ball lands where it carries, and that is all.**
            #
            # There were three answers here and they are now one. The depth was
            # a per-shape range with a uniform spread inside it, so a fly ball
            # was capped at 365 ft however hard it was hit — 30 ft short of a
            # fence it could physically reach — while a ball off the wall got a
            # *random* 5-35 ft past the fence and a home run a *random* 0-61 ft
            # past it, neither of which had looked at the exit velocity. All
            # three are `carry_distance_ft` now, at this ball's own launch angle
            # and exit velocity: the same number `park.fence_verdict` used to
            # decide which of the three this was.
            #
            # No spread, deliberately. The old one existed because `mid` came
            # from a deterministic map on quality, so identical contacts landed
            # identically. The exit velocity is jittered once upstream now
            # (`EV_CONTACT_JITTER_MPH`) and the launch angle varies with the
            # contact itself, so a draw here would be another model of the
            # same variation — and it could land a ball the fence verdict
            # called short past the fence.
            dist_ft = ball_flight.carry_distance_ft(launch, ev)
        # The bat's bearing, unchanged. Still no artificial pull toward gaps
        # or lines — the spray pattern is the input to the fielder simulation,
        # not a hint about the desired outcome. It simply comes from the swing
        # now instead of from `random.uniform`.
        #
        # The wall clamp is a safety net rather than a model: a ball the fence
        # verdict called `SHORT_OF_WALL` is inside the fence by construction.
        return _clamp_inside_wall(_polar_point_ft(angle, dist_ft),
                                  LANDING_WALL_MARGIN_PX)

    if outcome == "HOME RUN":
        # The bat's bearing, insetted from the poles exactly as a fair ball in
        # play is — no jitter, no rejection sampling. It replaced a pull bias
        # read off the *pitch's* inside/outside location (`HR_INSIDE_NORM_PX`,
        # `HR_PULL_SHIFT_RAD`, `HR_BASE_PULL_RAD`, all gone), and then a 7
        # degree gaussian scatter around that bearing (`_sample_hr_angle`),
        # which was the last place in this file that re-drew a direction the
        # swing had already decided.
        #
        # Removing the scatter is what lets the fence verdict and the drawn
        # landing be the same event: `park.fence_verdict` cleared this ball at
        # *this* bearing, and the park is 40 ft deeper to centre than down the
        # line, so a jittered bearing could have put a certified home run in
        # front of the fence.
        field_rad = _fair_field_angle(spray_field_rad)
        ev = ev_mph if ev_mph is not None else contact_audio.exit_velocity_mph(quality)
        launch = (launch_deg if launch_deg is not None
                  else ball_flight.launch_angle_for_shape(shape))
        # How far this ball actually carries — the same call the fence verdict
        # made. The floor is for a caller who asserted HOME RUN without giving
        # a flight that supports one; in the game it never binds.
        carry_ft = max(
            ball_flight.carry_distance_ft(launch, ev),
            park.wall_distance_ft(field_rad) + HR_MIN_CLEARANCE_FT)
        # `_polar_point_ft`: the carry is in real feet and the bearing is a
        # real-field one, so the anisotropic projection is applied once, here.
        # Specifying the carry in *pixels* — which the HR branch did before
        # feet reached it — buys 17% more ground at centre field than down
        # the line for the same number.
        return _polar_point_ft(field_rad, carry_ft)

    # Fallback — treat any unknown outcome as a generic HIT (which the
    # caller above already handles for the standard case). Reaches here
    # only if a stale legacy outcome string is passed in.
    q = max(0.0, min(1.0, quality))
    dist_min, dist_max = HIT_LANDING_FT.get(shape, HIT_LANDING_FT["LINER"])
    dist_ft = random.uniform(dist_min, dist_min + (dist_max - dist_min) * (0.4 + 0.4 * q))
    return _clamp_inside_wall(
        _polar_point_ft(_fair_field_angle(spray_field_rad), dist_ft),
        LANDING_WALL_MARGIN_PX)


# The shape a caller who states neither a type nor a launch angle is taken to
# mean: a line drive. Tests and legacy callers only; the game always states
# both.
DEFAULT_SHAPE = "LINER"


def _pick_shape(outcome, batted_ball_type=None, launch_deg=None):
    """The trajectory shape for this animation.

    When `batted_ball_type` is supplied (by `hit_outcome_manager` — the
    canonical source), it is used directly so the visual matches the resolved
    type. HOME RUN always animates as FLY regardless of underlying type (a
    line-drive HR clearing the wall would read poorly with a low arc).

    A caller with a launch angle and no type gets the band that angle falls
    in, through the same classifier. A caller with neither gets
    `DEFAULT_SHAPE`.

    **There is no geometry in here any more.** This used to fall back to the
    contact's vertical offset and run the launch-angle fit a second time,
    inside the animation, with its own draw of the jitter — so a foul's shape
    could not be reproduced afterwards. The launch angle is one reading of one
    collision now (`bat_contact.Contact.launch_deg`), and only the caller has
    the contact.
    """
    if outcome == "HOME RUN":
        return "FLY"
    if batted_ball_type in ("LINER", "FLY", "GROUNDER", "POP_UP"):
        return batted_ball_type
    if outcome == "GROUNDOUT":
        return "GROUNDER"
    if launch_deg is not None and outcome in ("IN_PLAY", "FOUL", "FLYOUT"):
        shape = ball_flight.shape_for_launch_angle(launch_deg)
        if outcome == "FLYOUT" and shape not in ("FLY", "POP_UP"):
            # Airborne by name, so the bands may only choose *which* airborne
            # shape it was — never demote it to one that never left the dirt.
            return "FLY"
        return shape
    if outcome == "FLYOUT":
        return "FLY"
    if outcome in ("IN_PLAY", "FOUL"):
        return DEFAULT_SHAPE
    weights = SHAPE_WEIGHTS.get(outcome, [("FLY", 1.0)])
    r = random.random()
    cum = 0.0
    for shape, w in weights:
        cum += w
        if r <= cum:
            return shape
    return weights[-1][0]


_FOUL_RAIL_GEOMETRY = None


def _foul_rail_geometry():
    """The edge of playable foul ground, one screen polyline per side.

    Static like the wall, so it is projected once. The source is
    `park.foul_rail_ft`, the same boundary `park.foul_ground_verdict` judges
    a ball against, so the drawn rail and the one a foul fly is caught or lost
    at are one rail.
    """
    global _FOUL_RAIL_GEOMETRY
    if _FOUL_RAIL_GEOMETRY is None:
        _FOUL_RAIL_GEOMETRY = tuple(
            [_to_screen(x, y) for x, y in park.foul_rail_ft(side)
             if not _point_outside_wall(_to_screen(x, y))]
            for side in (+1, -1))
    return _FOUL_RAIL_GEOMETRY


_WALL_GEOMETRY = None


def _wall_geometry():
    """Compute and cache the static outfield-wall geometry.

    Every point here is anchored to module constants (HOME and the WALL_*
    semi-axes), so it never changes frame-to-frame. Recomputing the ~97
    sin/cos samples and the point lists every frame was pure waste; build
    them once and reuse the same lists (pygame.draw does not mutate them).

    **The fence stands on the ellipse**: `bot` (where it meets the grass)
    is the ellipse, and `top` is WALL_FACE_HEIGHT_PX up the screen from it,
    the same direction and scale a ball's lift is drawn in. The ellipse is
    `park.wall_distance_ft` — where the fence verdict, the in-flight impact,
    the containment step and `_point_outside_wall` all put the fence — so
    this is the only arrangement in which the drawn face is that fence.

    It used to be the other way up, with the ellipse as the *top* and the
    face hanging 11 px in front of it. Every model put the fence ~10 ft
    behind the one on screen, so a ball struck the fence with its ground
    point on the drawn rim and was drawn over the top of it by exactly its
    lift, then snapped back to the containment line — the "clears the wall,
    then clips back into play" artifact, surviving a fix that had bounded
    the lift correctly against the wrong edge.
    """
    global _WALL_GEOMETRY
    if _WALL_GEOMETRY is not None:
        return _WALL_GEOMETRY
    hx, hy = HOME
    foul_t = math.atan2(WALL_FT_X, WALL_FT_Y)
    samples = 96
    wall_top_pts = []
    wall_bot_pts = []
    for i in range(samples + 1):
        t = foul_t + (math.pi - 2 * foul_t) * i / samples
        x = hx + WALL_SEMI_X * math.cos(t)
        y_base = hy - WALL_SEMI_Y * math.sin(t)
        wall_top_pts.append((x, y_base - WALL_FACE_HEIGHT_PX))
        wall_bot_pts.append((x, y_base))
    _WALL_GEOMETRY = {
        'top': wall_top_pts,
        'bot': wall_bot_pts,
        'face_poly': wall_top_pts + list(reversed(wall_bot_pts)),
    }
    return _WALL_GEOMETRY


@dataclass
class Fielder:
    """One defender. `pos` is mutated each frame.

    Motion model: after `reaction_delay_s`, accelerate over `accel_time_s`
    to `max_speed`, cruise at constant velocity toward `target`, then
    decelerate inside `decel_radius_px`. All four are jittered per fielder
    so the team doesn't speed up, cruise, or settle in lockstep.

    Speeds and delays are in **real** seconds and feet per second; the
    conversion to screen motion happens once, in
    `HitAnimation._travel_ms`. Nothing here may be compared against
    `HitAnimation._elapsed`, which is an animated clock — use
    `HitAnimation._anim_ms` to bring a real duration onto it.

    `current_speed_frac` is stateful — it ramps toward a desired fraction
    at most `dt / accel_time_s` per frame. Without this, the legacy
    elapsed-time `accel_factor` locked to 1.0 after ~220 ms; any later
    target switch (lean → chase, intercept point → live ball) multiplied
    that against a freshly-rising `decel_factor` and produced a one-frame
    jump from ~20% to 100% speed — the "sudden sprint" tell. It is a
    *fraction* rather than a speed so the ramp is unaffected by the
    direction-dependent px/ft conversion applied downstream.
    """
    role: str
    home_pos: tuple
    pos: list           # [x, y], mutable
    target: tuple
    sway_phase: float
    # Real feet per second. Turned into screen motion only by
    # `HitAnimation._travel_ms`, which is the single place the projection
    # and the presentation scale are applied.
    max_speed: float = FIELDER_SPRINT_FT_S
    reaction_delay_s: float = 0.20
    accel_time_s: float = FIELDER_ACCEL_TIME_S
    decel_radius_px: float = FIELDER_DECEL_RADIUS_PX
    # Fraction of max_speed, so the ramp is unit-free and survives the
    # px/ft conversion happening downstream of it.
    current_speed_frac: float = 0.0
    # Immutable copy of the jittered sprint speed this fielder was born
    # with. `max_speed` gets temporarily *paced down* while a fielder is
    # routed to an in-flight intercept (so they arrive with the ball
    # instead of standing under it), and every code path that later
    # re-tasks them — most importantly "get back and cover the bag" —
    # has to restore the real speed. Reading it back off `max_speed`
    # would read the paced value; this field is the source of truth.
    base_max_speed: float = None
    # Reaction clock for *breaking to a base* rather than fielding the
    # batted ball: `reaction_delay_s` minus this role's fielding bias.
    # ROLE_REACTION_BIAS_S models glove-readiness — the pitcher's
    # 0.90 s is recovery from the follow-through, which is what stands
    # between them and a comebacker, not between them and first base.
    # They are already falling toward the first-base side as the ball is
    # struck; the break is the one thing that delay should not gate.
    # Charging it anyway pushed the pitcher's ETA past
    # COVER_IN_TIME_BUDGET_S on a third of right-side grounders, and
    # the 2B inherited the bag — see _route_first_base_cover.
    break_delay_s: float = None
    # Latched once this fielder has run out their range cap and been beaten
    # by the ball — see `_pursuit_point`. A latch rather than a per-frame
    # distance test because drifting with the ball moves them *off* the
    # pull-up spot, so re-testing flips the target back and forth between
    # the two and the fielder shuffles in place.
    pulled_up: bool = False
    # The two reaction clocks projected onto the animated clock, so the
    # per-frame gates can compare them against `_elapsed` directly.
    # Derived — `HitAnimation._setup_hit` rewrites both once the play's
    # time scale is known. Never set these by hand; set the `_s` fields.
    reaction_delay_ms: float = 0.0
    break_delay_ms: float = 0.0

    def __post_init__(self):
        if self.base_max_speed is None:
            self.base_max_speed = self.max_speed
        if self.break_delay_s is None:
            self.break_delay_s = (self.reaction_delay_s
                                  - ROLE_REACTION_BIAS_S.get(self.role, 0.0))
        # Provisional projection at the module default scale. Correct for
        # the foul path (which has no fielding and never calls _setup_hit)
        # and overwritten for every live ball.
        scale = PRESENTATION_TIME_SCALE * 1000.0
        self.reaction_delay_ms = self.reaction_delay_s * scale
        self.break_delay_ms = self.break_delay_s * scale


class HitAnimation:
    """Plays top-down fielding and exposes when its result can be announced.

    Lifecycle:
        1. update(now) repeatedly to advance ball + fielder positions.
        2. draw(screen) to render onto the (already-cleared) screen.
        3. At `banner_ready`, the caller fires `on_complete` once. Home runs
           reach this at the fence while the optional base tour continues.
        4. At `finished`, the caller publishes the terminal recording once.

    All 9 defenders are drawn every frame. The primary fielder for the play
    is positioned by phase logic; the rest ease toward `target` (set by
    `_assign_targets`-style logic in the per-outcome setup) with a small
    idle sway when at rest.
    """

    def __init__(self, game, outcome, on_complete, quality=0.0,
                 batted_ball_type=None, spray_deg=0.0, defense=None,
                 timing_turn_deg=0.0, ev_mph=None, launch_deg=None, initial_bases=None,
                 baserunning_mode="auto", send_key_name="G", retreat_key_name="D", select_key_name="Tab"):
        self.game = game
        self.outcome = outcome
        self.on_complete = on_complete
        self.quality = quality
        self.baserunning = BaserunningControl(
            baserunning_mode if baserunning_mode in ("auto", "manual") else "auto")
        self.send_key_name = send_key_name
        self.retreat_key_name = retreat_key_name
        self.select_key_name = select_key_name
        self.batted_ball_type = batted_ball_type
        # The nine gloves behind the pitcher, as real feet and seconds
        # (`gameplay/defense.py`). Handed in rather than read off
        # `game.settings_manager` here: `defense` is a pure module and must
        # not learn about a settings manager, and every fielding test builds
        # this class with a stub game that has none. The default is the
        # neutral profile, which restates the module constants exactly — so
        # a caller that passes nothing gets precisely the old behaviour.
        self.defense = defense_model.profile_for(defense)
        # Which way the ball left the bat: degrees from centre field,
        # pull-positive for either batter (`spray`). One number, used by every
        # direction decision in this class — the ball in play, the home run,
        # the ball that reaches the wall and the foul. It replaced
        # `horizontal_inside` (a pitch-location bias the home run read) and
        # `foul_timing_norm` (a signed timing severity the foul read), which
        # were two different answers to this question and left the ordinary
        # ball in play with none.
        self.spray_deg = spray_deg
        # This is a coordinate-frame mirror, not physical ball spin.  It was
        # previously named ``spin``, which became actively misleading once
        # batted-ball sidespin was introduced.
        self.handedness_sign = spray.spin_for(self._batter_handedness())
        # Resolved once, here, rather than at each of the four sites: the
        # handedness flip has exactly one home.
        self.spray_field_rad = spray.field_angle_rad(
            spray_deg, self.handedness_sign)
        # The actual bat's turn relative to its nominal contact pose.  This is
        # the contact geometry's sidespin signal; it is resolved upstream and
        # carried as data so HitAnimation never reaches back into the swing.
        self.timing_turn_deg = timing_turn_deg
        self.curve_ft = 0.0
        # The ground track this ball actually flew, in real field feet
        # (`batted_ball_path.BattedBallPath`). Public because it is the one
        # honest answer to "where did the ball go", and the swing replay draws
        # it: a straight ray at the departure bearing is the *tangent* of this,
        # which on a bent flight is not the same picture.
        self.flight_path = None
        self._current_flight_progress = 0.0

        self.start_time = None
        self.banner_fired = False
        self.completion_published = False
        self.finished = False
        self._elapsed = 0
        self._last_elapsed = 0
        self._hr_fence_ms = None
        self._hr_confirmed_s = None

        # Animated ms per real ms for this play. Set in _setup_hit once the
        # ball's physical flight time is known; every real duration reaches
        # the animated clock through `_anim_ms` or `_travel_ms`, and nothing
        # physical is allowed to bypass it. See PRESENTATION_TIME_SCALE.
        self.time_scale = PRESENTATION_TIME_SCALE
        # The ball's modelled flight, in real seconds — the window the
        # defense actually has. duration_ms is just this on the animated
        # clock.
        self.flight_time_s = 0.0

        # For HIT (the unified in-play outcome) the animation determines
        # the resolved outcome — FLYOUT/GROUNDOUT/SINGLE/DOUBLE/TRIPLE —
        # from whether a fielder intercepts the ball in flight or only
        # picks it up after landing. Animation pauses when secured (or
        # caught in-flight) instead of timing out at duration_ms.
        self._needs_secure = outcome == "IN_PLAY"
        self._secured = False
        self._secured_at_ms = None  # elapsed time when ball was secured
        self._secured_ball_lift_px = 0.0

        # Final outcome after classification. HOME RUN is known up front;
        # HIT stays None until interception/secure resolves the outcome.
        self.classified_outcome = None if outcome == "IN_PLAY" else outcome
        # Both clocks for a ball thrown to first from the infield.
        # Kept on the animation so the verdict is inspectable — for the
        # SAFE/OUT call, for tests, and for the play_margin_s column.
        self.play_timing = None
        # The equivalent for a ball that got through: the race that settled
        # how far the runner got (`extra_bases.final_base`), signed like
        # `play_timing.margin_s`. Only one of the two is ever set, since a
        # ball is either fielded in the infield or it isn't — and they are
        # recorded in separate columns, because they are different races.
        self.extra_base_margin_s = None

        # In-flight interception state. Set by _check_in_flight_intercept
        # when a fielder reaches the ball before it lands. Drives the
        # post-intercept sub-animation rendered by
        # _render_post_fielding (catch hold for airborne outs; throw-to-1B
        # for grounders intercepted in flight).
        self._secured_in_flight = False
        # A fielder has the ball and a sub-animation owns the ball's position
        # and the finish clock: the catch hold on an airborne out, or the
        # throw to first on a fielded infield ball. **Deliberately not the same thing as
        # `_secured_in_flight`**, which is how the ball got there. Gating the
        # throw on that one is what let a grounder picked up off the ground
        # skip straight from the pickup to the outcome banner.
        self._post_fielding = False
        self._inflight_caught_at_ms = None
        self._inflight_catch_pos = None
        # Throw-to-1B schedule (used for grounders and landed infield liners). The
        # flight duration is taken from the PlayTiming that decided the
        # play, not from a constant — see _trigger_in_flight_intercept.
        self._go_throw_start_ms = None
        self._go_throw_arrive_ms = None
        self._go_throw_ms = 0.0
        self._go_done_ms = None
        self._go_first_base_pos = None
        self._go_throw_origin = None
        self._base_approaches = {}
        self._first_base_call_s = None
        self._presentation_boundaries = []
        self._runner_stop_s = None
        self._circuits = {}
        self._live_running = False
        self._run_decisions = set()
        self._run_recheck_s = {}
        self._on_throw_bases = {}
        self._hit_defense_s = {}
        self._running_events = []
        self._return_legs = ()
        self._return_race = None
        self._return_runner = None
        self._return_base = None
        self._return_done_s = None
        self._tagged_runner = None
        self._running_tags = {}
        self._last_base_call = None
        self._return_checked_s = 0.0
        self._return_react_s = None
        self._rundown = None
        self._first_base_retired = False
        self._force_turn = False
        self._force_cover_role = None
        self._retirements = {}
        # A fielder's first touch of a fly ball, and the retouch each runner
        # who was off his base at that instant owes if it is caught
        # (`tag_up`). A runner still on his lead is off his base.
        self._first_touch_s = None
        self._duties = {}
        # When a fair ball still in the air could no longer be caught
        # (`_read_the_drop`), and the runners that read sent on their way.
        self._drop_read_s = None
        self._read_sent = set()
        self._appeal_cover_role = None
        self._appeal_play = False  # physical appeal continuing after the apparent third out
        self._direct_first_timing = None
        self._early_return_goal = None
        self._early_return_roles = set()
        self.running_result = None
        self._inning_end_s = None
        self._outs_before = getattr(game, "currentouts", 0)
        # Sandbox's outs are cumulative stats, never an inning situation.
        # Snapshot the session mode so opening another view cannot change
        # contact decisions, tag-ups or the finish of this running play.
        self._unlimited_outs = getattr(game, "game_mode", None) == "sandbox"
        self._two_outs = not self._unlimited_outs and self._outs_before >= 2
        # Who is currently assigned to cover first base. Maintained every
        # frame on grounders (see _route_first_base_cover) rather than
        # decided once at intercept time — the fielder chasing the ball
        # can't also be standing on the bag, so the assignment has to
        # follow the play as it develops.
        self._cover_role = None
        # Estimated elapsed-ms at which the ball gets fielded — the start
        # of the cover man's deadline (see COVER_IN_TIME_BUDGET_MS). Set
        # from the primary's intercept timing at setup, then replaced with
        # the real catch time once one happens.
        self._fielded_at_ms = 0.0

        # Stateful ball-on-ground physics (SDT). Lazy-initialized at the
        # landing transition by _init_ball_on_ground, which is also where
        # `ground_roll`'s feet and seconds become screen motion.
        self._ball_pos = None
        self._ball_v = None
        self._ground_path = None
        self._landing_path_cache = None
        # Landing speed over average flight speed — the `f` of
        # `_decel_path_fraction`. 1.0 is undecelerated motion, which is
        # what the scripted flights (HOME RUN, fouls) keep.
        self._flight_end_speed_ratio = 1.0
        # The drawn ball has a radius and the fence's rim is a line; this
        # is the correction that keeps the picture on the side of the rim
        # the verdict put the ball on. 1.0 unless the ball arrives within a
        # ball's radius of it. See `_fence_lift_correction`.
        self._fence_lift_scale = 1.0
        self._ball_px_per_ft = FT_TO_PX_X
        self._bounces = []
        self._bounces_end_ms = 0.0
        # A ball that struck the fence above the grass, falling down the
        # face: (height_px, duration_ms), starting at `_wall_drop_start_ms`
        # on the since-landing clock. See `_begin_wall_drop`.
        self._wall_drop = None
        self._wall_drop_start_ms = 0.0
        self._bounces_completed = 0
        # Per-frame cache for _forecast_ball.
        self._forecast = None
        self._forecast_at_ms = None
        # Set only when nobody can catch the ball — see _pick_retrieval_role.
        self._retrieval_point = None

        # Only live in-play balls can be routed into the off-the-wall flow.
        # Keep the flag on every animation, though: foul playback uses the
        # same draw path and therefore asks `_ball_behind_wall()` about it.
        self._is_wall_candidate = False

        # Set true the first time the rolling ball reflects off the elliptical
        # outfield wall (see _step_ball_on_ground). Drives an XBH override in
        # the HIT classifier — a ball that reaches the wall is, by physical
        # definition, past every OF, so it should never resolve as a single
        # regardless of how quickly the ricochet brings it back to a fielder.
        self._wall_hit = False
        # Struck the wall in the air, as opposed to rolling into it. Only
        # this one forces an extra base — see `_resolve_extra_bases`.
        self._wall_hit_in_flight = False

        # Build the 9-fielder roster. Random sway phases + reaction delays so
        # fielders don't move in lockstep — the team reads the ball with
        # slightly different latency, which sells "alive" reactions.
        # Per-fielder motion jitter so the team doesn't move in lockstep:
        # speeds vary ±25%, acceleration ramps vary ±35%, deceleration radii
        # vary ±40%. Combined with jittered reaction delays, fielders ramp up,
        # cruise, and settle on visibly different schedules.
        self.fielders = {role: Fielder(
            role=role,
            home_pos=FIELDER_HOMES[role],
            pos=list(FIELDER_HOMES[role]),
            target=FIELDER_HOMES[role],
            sway_phase=random.uniform(0, math.tau),
            # The profile moves the *base draw*; ROLE_REACTION_BIAS_S is not
            # scaled. That bias is recovery from a follow-through and a
            # catcher's crouch — a fact about the position, not about skill —
            # and scaling through it drives `break_delay_s` (which
            # __post_init__ derives by subtracting it) toward zero, i.e. a
            # pitcher breaking for first before contact.
            reaction_delay_s=random.uniform(self.defense.reaction_min_s,
                                            self.defense.reaction_max_s)
                + ROLE_REACTION_BIAS_S.get(role, 0.0),
            # The profile moves the centre of the speed distribution; the
            # jitter keeps its shape. Widening the jitter to express the
            # setting is what COVER_ROLE_PRIORITY exists to prevent — it is a
            # strict list precisely because speed jitter was flipping an ETA
            # race.
            max_speed=self.defense.sprint_fts * random.uniform(0.78, 1.22),
            accel_time_s=FIELDER_ACCEL_TIME_S * random.uniform(0.7, 1.35),
            decel_radius_px=FIELDER_DECEL_RADIUS_PX * random.uniform(0.65, 1.4),
        ) for role in ROLES}

        # Roles whose targets are explicitly set per outcome (primary, backup,
        # cutoff, 1B-on-grounder). All other roles get continuous lean targets
        # tracking the live ball position via _update_lean_targets.
        self._lean_excluded: set = set()

        # Trajectory shape (decoupled from outcome resolution). When
        # batted_ball_type is provided by hit_outcome_manager, it's the
        # canonical source; a caller with only a launch angle gets its band.
        self.shape = _pick_shape(outcome, batted_ball_type, launch_deg)

        # This batted ball's exit velocity. Drawn once because
        # `contact_audio.exit_velocity_mph` carries jitter — identical
        # swings must not sound mechanically identical — so calling it per
        # use gives one ball several different speeds. Carry, hang time,
        # whether it reaches the wall and the infield verdict were being
        # computed from four independent draws, which is the same "two
        # models of one thing" mistake as the two clocks, at a smaller
        # scale: a ball could be given a 380 ft carry and the hang time of
        # a 340 ft one.
        #
        # **Taken from the caller when there is one**, because "once" has to
        # mean once across the whole pitch and not merely once inside this
        # object. The contact *sound* drew its own, and that draw is what the
        # DB records and the swing replay's EXIT VELO reports — so the number
        # the player was shown was not the number the ball was flown at, by
        # 3.5 mph sd on a contact swing. Worse on a power swing: this call
        # took the default `swing_type="contact"`, so `EV_POWER_BONUS_MPH`
        # reached the crack and the readout and never once reached the
        # physics. `PitchSimulation` now draws it with the real swing type and
        # hands the same number to both. Same shape as `_pick_hit_landing`'s
        # `ev_mph`, one level up.
        self.exit_velocity_mph = (
            ev_mph if ev_mph is not None
            else contact_audio.exit_velocity_mph(quality))

        # This ball's launch angle, in degrees above horizontal — the other
        # half of its flight, and taken from the caller for exactly the same
        # reason the exit velocity is: it is a reading of the one collision
        # the contact was resolved from, and only the caller has the contact.
        #
        # **Everything airborne in this class is now a function of these two
        # numbers and the bearing.** Carry, hang time, whether the ball clears
        # the fence and where a home run lands used to be four separate models,
        # none of which could see the others; the first two read a *band centre*
        # off the shape (so every fly ball flew at 32 degrees), and the last two
        # were rolls on contact quality.
        #
        # The fallback is that band centre, which is what this class used
        # before the angle was carried — so a caller with only a
        # `batted_ball_type` (the harness, older tests) sees exactly the flight
        # it saw before. It cannot tell a 26 degree fly from a 49 degree one,
        # which is the whole defect the continuous model removes.
        self.launch_deg = (
            launch_deg if launch_deg is not None
            else ball_flight.launch_angle_for_shape(self.shape))

        # How far this ball carries, cached because every height query needs
        # it — and it is the *same call* `park.fence_verdict` made upstream to
        # decide whether this was a home run, so the fence the ball was judged
        # against and the arc that gets drawn are one flight.
        self._carry_ft = max(1e-6, ball_flight.carry_distance_ft(
            self.launch_deg, self.exit_velocity_mph))

        # Whether the pitcher can handle a ball hit back at them on this
        # play. Rolled once, up front, rather than per-frame: a coin
        # flipped every frame would let a pitcher who "missed" the ball
        # at the mound snare it two frames later. See
        # PITCHER_CLEAN_FIELD_PROB.
        self._pitcher_fields_clean = self._roll_pitcher_clean_field()

        # Misplay state. Rolled once per batted ball, at the moment a fielder
        # first reaches the ball, and latched — a coin flipped every frame
        # would let a fielder who muffed it snare it two frames later, which
        # is the same reasoning `_roll_pitcher_clean_field` gives.
        #
        # It cannot be rolled here in __init__ like the pitcher's is, because
        # the probability depends on how far the fielder had to range, which
        # does not exist until somebody gets there.
        self._misplay_rolled = False
        self._misplay_p = None             # the probability that roll was against
        self._misplay_kind = None          # None | "BOBBLE" | "THROUGH" | "MUFF"
        self._misplay_s = 0.0              # a bobble's cost, seconds on release
        self._misplay_role = None
        # Fielders who have already had their chance at this ball. A beaten
        # fielder is filtered out of the intercept pool for the rest of the
        # play, exactly as the pitcher is when they lose their clean-fielding
        # roll — otherwise they re-intercept on the very next frame.
        self._beaten_roles = set()
        # Ball on the grass after a muff: the earliest the fielder can pick it
        # back up. Those seconds flow into `_secured_at_ms` and are spent by
        # `extra_bases`, so a drop costs what it should.
        self._misplay_recovered_at_ms = 0.0
        self.is_error = False
        self.error_bases = 1
        # The out the misplayed ball would have been, which is what the
        # official scorer rebuilds the inning from (Rule 9.16): the batter is
        # out, and the runners stand where that out leaves them. Set with
        # `is_error`, by `_charge_error`.
        self.error_out = None
        # The batter-runner's sprint speed, drawn on first use and then fixed
        # for the play — see `_runner_sprint_fts`.
        self._runner_fts = None
        # The presentation of the above: who wears the "!" and when it
        # popped. Latched by `_charge_error`, the one place `is_error` is
        # set, so the mark and the banner cannot disagree about whether
        # there was an error or about whose it was.
        self._error_role = None
        self._error_marked_at_ms = None

        # Per-frame ball state.
        self._ball = HOME
        self._ball_shadow = HOME

        # HR distance (set after _setup_hit, from the actual landing point).
        # Home runs only — a foul's distance is not a real accomplishment, so
        # the overlay would just be noise on a ball that counts as a strike.
        self.hr_distance_ft = None

        # What a foul does, settled by `_setup_foul`. `foul_destination` is
        # where its flight ends (`park.PLAYABLE` / `BACKSTOP` / `STANDS`, or
        # `outcomes.FOUL_GROUND` for a ground ball) and `foul_result` what
        # became of it (`outcomes.FOUL_RESULTS`) — known at setup for a dead
        # foul, and only once it is caught, dropped or lands for a live one.
        self.live_foul = False
        self.foul_destination = None
        self.foul_result = None
        self._foul_flight_ms = 0.0
        self._foul_net_stop = None        # (path fraction, ms, height ft, drop ms)
        self._foul_off_catcher = False
        self._foul_backup_role = None
        self._foul_dead_at_ms = None      # a live foul landed or was dropped
        self._foul_caught = False
        self._foul_out_of_view = False
        self._foul_grounder_reaches_net = False
        self._foul_net_heard = False
        # Sounds made since they were last collected — see `take_sound_cues`.
        self._sound_cues = []

        # True when the foul path took the "foul home run" branch: barreled
        # contact hooking just past the pole. Purely a flight-shape marker now
        # (HR carry model + HR peak), with no distance readout.
        self.is_foul_hr = False

        # Outcome-specific setup. The unified BATTED_BALL flow handles
        # "IN_PLAY" (in-play, resolution emerges from fielder routing) and
        # "HOME RUN" (scripted past-the-wall flight). Legacy outcomes
        # are no longer fed in by pitch_simulation — anything unknown
        # falls back to the unified HIT path.
        if outcome == "HOME RUN":
            self._setup_hit(outcome)
        elif outcome == "FOUL":
            # A foul finishes on its own clock, like HOME RUN: _needs_secure
            # stays False. A dead one keeps classified_outcome "FOUL"; a live
            # one (`live_foul`) leaves it None until it is caught, dropped or
            # lands. Critically, this must NOT fall into the else-branch
            # below, which would rewrite the foul into a ball in play that
            # never finishes until a fielder secures it off the ground.
            self._setup_foul()
        else:
            self.outcome = "IN_PLAY"
            self.classified_outcome = None
            self._needs_secure = True
            self._setup_hit("IN_PLAY")

        # Resolve the batter's clock at contact, before any runner is drawn.
        # Every subsequent race reads these same inputs, including settings
        # that could otherwise change between contact and the pickup.
        self._runner_handedness = self._batter_handedness()
        self._runner_difficulty_offset_s = self._difficulty_time_offset_s()
        self.runner = None if outcome == "FOUL" else runner_motion.BatterRun(
            infield_timing.home_to_first_s(self._runner_handedness,
                                          self._runner_sprint_fts(),
                                          self._runner_difficulty_offset_s),
            runner_motion.batters_box_ft(self._runner_handedness))
        if self.runner is not None:
            self._circuits["B"] = runner_motion.CircuitRun(self.runner, self._runner_sprint_fts(),
                                                          run_through_first=self.shape == "GROUNDER")
        elif self.live_foul:
            # The batter stays in the box on a foul fly — a catch retires him
            # where he stands, and a drop puts him back in the count. He still
            # needs a route, because the catch and the tag-up play that may
            # follow it are written against one; this one never leaves home.
            # League speed rather than `_runner_sprint_fts`, which draws one.
            self._circuits["B"] = runner_motion.CircuitRun(
                None, infield_timing.SPRINT_SPEED_LEAGUE_FTS, target_base=0,
                box_ft=runner_motion.batters_box_ft(self._runner_handedness))
        # Occupied bases remain visible on fouls too. Only live fair balls
        # send these runners; a foul leaves them holding their starting bags.
        if initial_bases is None:
            keeper = getattr(game, "scoreKeeper", None)
            initial_bases = tuple(r.base for r in getattr(keeper, "runners", ()) if 1 <= r.base <= 3)
        fair_ball = outcome in ("IN_PLAY", outcomes.HOME_RUN)
        if fair_ball and self._two_outs and self.shape != "GROUNDER":
            self._live_running = True  # capture exact contacts before a possible third-out catch
        for base in initial_bases:
            self._circuits[str(base)] = runner_motion.CircuitRun(
                None, infield_timing.SPRINT_SPEED_LEAGUE_FTS, start_base=base,
                lead_ft=runner_motion.LEAD_FT[base])
            if fair_ball and (self.shape == "GROUNDER" or self._two_outs):
                # With two outs, a catch ends the inning: run on contact
                # instead of waiting to tag. Ground balls also send runners.
                # Their physical contacts are later scored from the same
                # routes; a catch or force third out cancels resulting runs.
                self._circuits[str(base)].commit_next(0.20)
            elif not fair_ball:
                # A foul: back to the bag, because the ball is dead or, if it
                # is caught, to tag up.
                self._circuits[str(base)].return_from_lead()
            # A fair ball in the air with fewer than two out: he holds his
            # lead. He goes from it once he reads that the ball will fall in
            # (`_read_the_drop`) or it does, and heads back once a fielder
            # has it (`_return_idle_leads`). Manual's Retreat takes him back
            # sooner, and until he is back a catch can double him off.
        if outcome == "HOME RUN":
            self._live_running = True
            crossing = self._path_fraction_at_wall(1.0)
            self._hr_fence_ms = self.duration_ms * self._flight_time_fraction(crossing)

        # Compute HR distance from where the ball actually lands so the
        # number on screen always matches the visual. Without this, the old
        # quality-driven mapping could show 480 ft on a HR that visibly
        # landed just past the wall (or vice versa).
        if outcome == "HOME RUN":
            # Invert the anisotropic projection so the displayed distance is
            # the real-field distance, not a stretched screen-space distance.
            dx_ft = (self._hit_end[0] - HOME[0]) / FT_TO_PX_X
            dy_ft = (HOME[1] - self._hit_end[1]) / FT_TO_PX_Y
            self.hr_distance_ft = round(math.hypot(dx_ft, dy_ft))

        # Lazy-init fonts on first draw that needs them.
        self._prompt_font = None

    # ---- The real-time boundary -----------------------------------------
    #
    # Everything physical in this class is specified in real feet and real
    # seconds; `_elapsed`, `duration_ms` and every `*_ms` schedule are on
    # the animated clock. These two methods are the only legitimate way
    # across, and keeping it to two is what makes the unit discipline
    # checkable — before, fielder speed carried the projection and the
    # dilation folded into a single px/ms constant, so there was no line to
    # audit.

    def _anim_ms(self, real_s):
        """A real duration, in animated milliseconds."""
        return real_s * 1000.0 * self.time_scale

    def _travel_ms(self, fielder, from_pos, to_pos, speed_fts=None):
        """Animated ms for `fielder` to cover a screen displacement at a
        real sprint speed, honouring the anisotropic projection.

        The projection is why this cannot be a division by a scalar px/ms
        speed: the same pixel distance is 1.68x more feet across the screen
        than up it, so a single px/ms number silently means two different
        real speeds. Converting the displacement to feet first is what makes
        one ft/s speed mean one speed in every direction.
        """
        ft = _ft_dist(to_pos[0] - from_pos[0], to_pos[1] - from_pos[1])
        speed = max(0.1, speed_fts if speed_fts is not None else fielder.max_speed)
        return self._anim_ms(ft / speed)

    def _configure_flight_path(self):
        """Build this ball's shared curved ground track.

        The existing landing picker supplies the initial bearing and nominal
        carry.  Sidespin moves the eventual landing laterally, but is reduced
        near a foul line or wall when necessary so an animation-layer detail
        cannot reverse a fair/foul or in-park classification already settled
        at contact.
        """
        nominal_x, nominal_y = _to_field_ft(self._hit_end)
        carry_ft = math.hypot(nominal_x, nominal_y)
        bearing = (math.atan2(nominal_y, nominal_x)
                   if carry_ft > 1e-9 else self.spray_field_rad)
        requested = batted_ball_path.curve_distance_ft(
            self.shape, self.timing_turn_deg, self.handedness_sign)
        nominal_outside_wall = _point_outside_wall(self._hit_end)

        # Preserve whichever side of the foul line the nominal landing is on.
        # Backstop pop-ups (negative field y) have no meaningful pole boundary.
        def keeps_classification(path):
            end_x, end_y = path.endpoint_ft
            end = _to_screen(end_x, end_y)
            if nominal_y > 0.0:
                nominal_angle = math.atan2(nominal_y, nominal_x)
                end_angle = math.atan2(end_y, end_x)
                if nominal_angle < FOUL_LINE_FIELD_RIGHT_RAD:
                    if end_angle >= FOUL_LINE_FIELD_RIGHT_RAD:
                        return False
                elif nominal_angle > FOUL_LINE_FIELD_LEFT_RAD:
                    if end_angle <= FOUL_LINE_FIELD_LEFT_RAD:
                        return False
                elif not _is_fair_field_angle(end_angle):
                    return False
            if not nominal_outside_wall and _point_outside_wall(end):
                return False
            return True

        curve = requested
        path = batted_ball_path.BattedBallPath(bearing, carry_ft, curve)
        # A handful of reductions is sufficient even for a ball initially on
        # the drawing margin; zero is an exact safe fallback.
        for _ in range(16):
            if keeps_classification(path):
                break
            curve *= 0.65
            path = path.with_curve(curve)
        else:
            curve = 0.0
            path = path.with_curve(0.0)

        self.curve_ft = curve
        self.flight_path = path
        end_x, end_y = path.endpoint_ft
        self._hit_end = _to_screen(end_x, end_y)

    def _flight_ground_point(self, progress):
        """Screen position on the one path shared by ball and defense."""
        if self.flight_path is None:
            return _lerp(HOME, self._hit_end, progress)
        return _to_screen(*self.flight_path.point_ft(progress))

    @property
    def distance_ft(self):
        """How far this ball was hit, in real feet from home plate, or None.

        Statcast's convention. An airborne ball answers with the end of
        `flight_path`: where it comes down, or where a ball off the wall or
        over it *would* have. A home run answers with `hr_distance_ft`, which
        is that same point, so the review's number and the one drawn on the
        field cannot differ. A grounder answers with its first bounce
        (`ball_flight.first_bounce_distance_ft`), not with how far it rolled —
        the end of its path is where it stops, which is a different question.
        """
        if self.hr_distance_ft is not None:
            return self.hr_distance_ft
        if self.flight_path is None:
            return None
        if self.shape == "GROUNDER":
            return round(ball_flight.first_bounce_distance_ft(
                self.launch_deg, self.exit_velocity_mph))
        return round(math.hypot(*self.flight_path.endpoint_ft))

    # ---- Setup ----------------------------------------------------------

    def _setup_hit(self, outcome):
        # Wall-candidate selection: does this ball actually carry to the
        # wall? A FLY or LINER whose modelled carry reaches the fence and
        # which the HR gate upstream did not turn into a home run is, by
        # definition, a ball off the wall.
        #
        # This was a quality-gated coin flip — `WALL_HIT_PROB_MAX = 0.22`
        # ramped from q=0.5 — and it is the third place the uniform-quality
        # assumption did damage. Real quality sits at a 0.88 median, so the
        # ramp fired at ~17% rather than the ~11% it was tuned for, and
        # since every wall ball is at minimum a double it alone produced
        # 15% of line drives landing past 360 ft. Asking the carry model
        # is both correct and self-calibrating: it cannot disagree with
        # the distance the same ball would have been given anyway.
        # Does this ball reach the fence, and does it clear it? One question,
        # asked of the flight at the ball's own bearing — the same call
        # `hit_outcome_manager` made upstream when it decided whether this was
        # a home run, off the same launch angle, exit velocity and bearing.
        #
        # It replaced a `carry_ft >= WALL_REACH_FT = 380` test taken "toward
        # centre field", against a fence that runs 360 ft down the lines. A
        # fly carrying 365 ft into the corner clears that fence and was not
        # even a candidate; it got clamped into `IN_PLAY_LANDING_FT`'s 365 ft
        # cap instead. And before *that* it was a quality-gated coin flip
        # (`WALL_HIT_PROB_MAX = 0.22` ramped from q = 0.5), the third place the
        # uniform-quality assumption did damage.
        if outcome == "IN_PLAY":
            field_rad = _fair_field_angle(self.spray_field_rad)
            self._is_wall_candidate = (
                park.fence_verdict(self.launch_deg, self.exit_velocity_mph,
                                   field_rad) == park.OFF_THE_WALL)

        if self._is_wall_candidate:
            # Aimed at where the ball would actually have come down, which is
            # past the fence by construction for anything the verdict calls a
            # wall ball. `_maybe_trigger_in_flight_wall_impact` then ends the
            # flight where the shadow crosses the ellipse.
            #
            # This branch used to run its own line-versus-gap lottery and then
            # pick the *side* with `random.choice((-1, 1))` — so which way a
            # ball off the wall went, which is the difference between a double
            # down the line and one in the gap, was a coin flip taken after the
            # swing was over. Then it drew a random 5-35 ft of carry past the
            # fence in *pixels*, discarding the carry the exit velocity had
            # just been asked for two lines above.
            carry_ft = ball_flight.carry_distance_ft(
                self.launch_deg, self.exit_velocity_mph)
            self._hit_end = _polar_point_ft(
                _fair_field_angle(self.spray_field_rad), carry_ft)
        else:
            self._hit_end = _pick_hit_landing(
                outcome, self.shape, self.quality,
                spray_field_rad=self.spray_field_rad,
                ev_mph=self.exit_velocity_mph,
                launch_deg=self.launch_deg,
            )

        self._configure_flight_path()

        # **Nothing sets an arc peak here.** An airborne ball's height is
        # `_flight_height_ft`, off the launch angle and the carry this ball
        # already has. The correction that keeps the drawn ball on the right
        # side of the fence's rim is one scale, solved below.
        self._fence_lift_scale = self._fence_lift_correction()

        if self.shape == "GROUNDER":  # peaks vary with contact quality. Distance to
            # the landing point scales the bounce count (one hop per
            # spacing_px of travel) so the ball touches grass between every
            # hop instead of arcing once over the entire infield.
            grounder_dist_px = math.hypot(self._hit_end[0] - HOME[0],
                                          self._hit_end[1] - HOME[1])
            self._grounder_peaks = _grounder_peaks(self.quality, grounder_dist_px)

        # Duration. HOME RUN keeps its scripted hang time — it is a
        # cutscene, nobody is racing it. Everything else takes the flight
        # time the ball physically has, from `ball_flight`, shown through
        # the one presentation scale.
        #
        # This replaced `HIT_BASE_DURATION_MS * (1.2 - 0.4 * quality)`,
        # which was backwards for airborne balls: quality drives distance,
        # so the harder a ball was hit the *less* time it spent in the air.
        # Fly balls landing past 400 ft were given 2.67 s of hang against a
        # real 4.7 s, and were caught 0% of the time; bloops at 200 ft got
        # 3.4 s against a real 3.3 s and were caught always. Fly-ball BABIP
        # came out .425 against an MLB .120, and those extra fly-ball hits
        # were most of the doubles surplus.
        #
        # **The home run is on this clock too now.** It used to keep a scripted
        # `HR_DURATION_MS = 5000` and then set `flight_time_s = 5.0` from it —
        # so for that one outcome `duration_ms` was `flight_time_s * 1000` with
        # no `PRESENTATION_TIME_SCALE` in between, and `flight_time_s`, whose
        # whole contract is "real seconds", was carrying an animated duration.
        # A ball that carries 400 ft hangs about 4.7 s; there was never a
        # reason for it to be a cutscene, and one clock means one clock.
        landing_ft = _ft_dist(self._hit_end[0] - HOME[0],
                              self._hit_end[1] - HOME[1])
        self.flight_time_s = ball_flight.flight_time_s(
            self.launch_deg, self.exit_velocity_mph, landing_ft)
        self.duration_ms = int(self._anim_ms(self.flight_time_s))

        # Fielder reaction delays are stored in real seconds (they are
        # human latencies, not pacing), so bring them onto this play's
        # animated clock now that the scale is known. Done once, here,
        # rather than at every comparison site — `_elapsed` is compared
        # against these in five places and a missed conversion would show
        # up as a fielder who reads the ball before it is hit.
        for f in self.fielders.values():
            f.reaction_delay_ms = self._anim_ms(f.reaction_delay_s)
            f.break_delay_ms = self._anim_ms(f.break_delay_s)

        if outcome == "HOME RUN":
            # Closest OF runs back toward the wall along the ball's bearing,
            # stopping ~30 px in front of the wall. Use the polar wall
            # radius at that angle so the stop point sits on the elliptical
            # warning track regardless of where the HR is going (lines vs.
            # CF have different wall depths).
            primary = self._closest_role_in(OUTFIELD_ROLES, self._hit_end)
            self._primary_role = primary
            angle = math.atan2(HOME[1] - self._hit_end[1],
                               self._hit_end[0] - HOME[0])
            target_r = _wall_r_at(angle) - 30
            wall_x = HOME[0] + target_r * math.cos(angle)
            wall_y = HOME[1] - target_r * math.sin(angle)
            self._primary_start = self.fielders[primary].home_pos
            self._primary_stop = (wall_x, wall_y)
            self.fielders[primary].target = self._primary_stop
            self._lean_excluded = {primary}
            return

        # How much slower the ball is at the end of its flight than the
        # average it is about to be flown at. Fixed here, before anything
        # asks where the ball is or when it gets there — `_path_intercept`
        # runs inside `_assign_in_play_targets` below and has to be timing
        # the same flight the viewer sees.
        self._flight_end_speed_ratio = self._landing_speed_ratio()

        # A wall candidate needed a second pass here, after the pacing was
        # known, to bring its vertical arc down onto the fence face: the
        # height at the fence was a leftover of a sine, so it depended on
        # *when* the ball got there. An arc in the path does not — the
        # height at the fence is the number the verdict was computed from,
        # whatever the flight's pacing — so `_fence_lift_correction` is
        # settled up at the landing and nothing is left to solve here.

        # Route every plausible defender to their best intercept point on
        # the ball's path. The fielder whose intercept timing best matches
        # the ball's arrival becomes the nominal primary (used by the
        # post-landing chase logic); secondary fielders within a margin
        # back up the play. Hits vs. outs emerge from whether any
        # routed fielder actually reaches the ball — there is no
        # pre-decided primary "going to the landing spot" any more.
        self._assign_in_play_targets()

    def _setup_foul(self):
        """A foul ball, flown where it went and ended where its flight ends.

        **Direction is the bearing it was handed** (`spray.foul_departure_deg`,
        resolved once at the `PitchSimulation` handoff), and the flight is
        `ball_flight`'s, off the launch angle and exit velocity the contact
        produced — the same three numbers a fair ball is flown from. There is
        no direction model and no depth model left in this method; what it
        decides is how the play *ends*, which is a question about the park:

          * a ground ball is dead where it stops — against the net, at the
            rail, off the catcher's gear, or rolling out in foul ground;
          * a fly that comes down past the net or the rail
            (`park.foul_ground_verdict`) goes into the net and out through the
            bottom of the screen, or into the stands;
          * a fly that comes down in foul ground a fielder can reach is
            **live** (`live_foul`): caught, the batter is out and the runners
            tag; dropped, it is a strike.

        Scripted no longer means invented. This used to place a pop-up a
        random 15-50 ft behind the plate over a fixed 2.7 s and clamp
        everything fouled back onto the 40 px of apron the camera shows, so
        every ball fouled back finished in the same spot by a catcher who was
        sent to stop short of it on purpose.
        """
        # Which side of the field: +1 is the third-base / left-field side.
        # `spray_deg` is pull-positive for *either* batter, so it has to be put
        # through the handedness mirror first — read raw, a left-hander's
        # pulled foul down the right-field line sent the third baseman after
        # it. `>= 0` rather than `> 90 deg` on the field angle, which is false
        # at exactly 90 and sent every dead-centre foul to the first-base side.
        foul_side = 1.0 if self.handedness_sign * self.spray_deg >= 0.0 else -1.0
        q = max(0.0, min(1.0, self.quality))
        # How far past the line this ball left, read back off the bearing
        # rather than recomputed from quality — `spray.foul_departure_deg` put
        # it there and this is the same number, so the gate below and the
        # flight cannot come from two different severities.
        severity = min(1.0, max(0.0, abs(self.spray_deg) - spray.FOUL_LINE_DEG)
                       / spray.FOUL_OFF_MAX_DEG)

        # Human latencies are real seconds; bring them onto this play's clock
        # the way `_setup_hit` does for a ball in play. On anything in the air
        # the catcher also has to stand up and get his mask off.
        for f in self.fielders.values():
            if f.role == "C" and self.shape != "GROUNDER":
                f.reaction_delay_s += CATCHER_MASK_OFF_S
            f.reaction_delay_ms = self._anim_ms(f.reaction_delay_s)
            f.break_delay_ms = self._anim_ms(f.break_delay_s)

        if self.shape == "GROUNDER":
            self._setup_foul_grounder(q)
            return

        if (q >= FOUL_HR_QUALITY_MIN and severity <= FOUL_HR_MAX_SEVERITY
                and self.shape in ("FLY", "LINER")):
            # "Foul home run": barreled but barely mistimed — a deep fly
            # hooking just past the pole. The same physical carry a fair ball
            # gets, floored at the fence the way a home run's is; it shows no
            # distance, because it is still a strike.
            self.shape = "FLY"
            self.is_foul_hr = True
            carry_ft = max(
                ball_flight.carry_distance_ft(self.launch_deg,
                                              self.exit_velocity_mph),
                park.wall_distance_ft(self.spray_field_rad)
                + HR_MIN_CLEARANCE_FT)
        else:
            carry_ft = ball_flight.carry_distance_ft(self.launch_deg,
                                                     self.exit_velocity_mph)
        self._setup_foul_flight(carry_ft, foul_side)

    def _setup_foul_flight(self, carry_ft, foul_side):
        """Fly an airborne foul its real carry, and settle how it ends."""
        self._carry_ft = max(1e-6, carry_ft)
        self._hit_end = _polar_point_ft(self.spray_field_rad, self._carry_ft)
        self._configure_flight_path()
        end_ft = self.flight_path.endpoint_ft
        self.flight_time_s = ball_flight.flight_time_s(
            self.launch_deg, self.exit_velocity_mph, math.hypot(*end_ft))
        flight_ms = self._anim_ms(self.flight_time_s)

        verdict = park.foul_ground_verdict(*end_ft)
        if verdict == park.FAIR:
            # A foul that comes down between the lines. The game never builds
            # one — `spray.foul_departure_deg` is foul by construction and
            # `_configure_flight_path` keeps the curve on its side of the line
            # — but a caller that hands this class a fair bearing gets a ball
            # that falls dead, never a catch made in fair ground.
            self.foul_destination = park.FAIR
            self.foul_result = outcomes.FOUL_LANDED
            self._foul_flight_ms = flight_ms
            self.duration_ms = int(flight_ms + self._anim_ms(FOUL_DEAD_BALL_HOLD_S))
            self._send_foul_chaser(self._fastest_foul_chaser(self._hit_end),
                                   self._hit_end)
            return
        if verdict == park.PLAYABLE:
            # Comes down where somebody can get to it. Live until it is
            # caught, dropped, or lands.
            self.foul_destination = park.PLAYABLE
            self.live_foul = True
            self.classified_outcome = None
            self._foul_flight_ms = flight_ms
            self.duration_ms = int(flight_ms + self._anim_ms(FOUL_DEAD_BALL_HOLD_S))
            self._assign_live_foul_targets()
            return

        exit_s = self._foul_exit_progress()
        ex, ey = self.flight_path.point_ft(exit_s)
        behind = abs(ex) + ey <= 1e-6
        self.foul_destination = park.BACKSTOP if behind else park.STANDS
        self.foul_result = outcomes.FOUL_BACKSTOP if behind else outcomes.FOUL_STANDS
        end_ms = flight_ms
        height_ft = max(0.0, self._flight_height_ft(exit_s))
        if behind and height_ft <= BACKSTOP_NET_HEIGHT_FT:
            # Into the net, which stops it dead: it falls down the face from
            # where it hit. The net is the bottom edge of the screen, so this
            # is the ball reaching the edge and dropping out of the picture.
            stop_ms = flight_ms * self._flight_time_fraction(exit_s)
            drop_ms = self._anim_ms(math.sqrt(2.0 * height_ft / GRAVITY_FTS2))
            self._foul_net_stop = (exit_s, stop_ms, height_ft, drop_ms)
            end_ms = stop_ms + drop_ms
        self._foul_flight_ms = end_ms
        self.duration_ms = int(end_ms + self._anim_ms(FOUL_DEAD_BALL_HOLD_S))
        # Somebody goes after it anyway, and pulls up at the rail or the net.
        exit_px = _to_screen(ex, ey)
        if self.is_foul_hr:
            pool = ("LF", "3B") if foul_side > 0 else ("RF", "1B")
            role = self._closest_role_in(pool, exit_px)
        else:
            role = self._fastest_foul_chaser(exit_px)
        self._send_foul_chaser(role, exit_px)

    def _setup_foul_grounder(self, q):
        """A ground ball in foul territory: dead the moment it is foul, so all
        that is left is where it stops — at the net, at the rail, off the
        catcher, or out in foul ground."""
        lo, hi = FOUL_GROUNDER_FT
        roll_ft = lo + (hi - lo) * ball_flight.ground_depth_fraction(
            self.exit_velocity_mph)
        ux, uy = math.cos(self.spray_field_rad), math.sin(self.spray_field_rad)
        self.flight_path = batted_ball_path.BattedBallPath(
            self.spray_field_rad, roll_ft, 0.0)
        exit_s = self._foul_exit_progress()
        end_ft = min(roll_ft, roll_ft * exit_s)
        ex, ey = self.flight_path.point_ft(exit_s)
        self._foul_grounder_reaches_net = exit_s < 1.0 and abs(ex) + ey <= 1e-6
        # A ball fouled straight back finds the catcher before the net.
        cx, cy = _to_field_ft(self.fielders["C"].home_pos)
        along = cx * ux + cy * uy
        if 0.0 < along < end_ft and abs(cx * uy - cy * ux) <= CATCHER_GEAR_REACH_FT:
            end_ft = along
            self._foul_off_catcher = True
            self._foul_grounder_reaches_net = False
        self.flight_path = batted_ball_path.BattedBallPath(
            self.spray_field_rad, end_ft, 0.0)
        self._hit_end = _to_screen(ux * end_ft, uy * end_ft)
        dist_px = math.hypot(self._hit_end[0] - HOME[0], self._hit_end[1] - HOME[1])
        self._grounder_peaks = _grounder_peaks(q, dist_px)
        self.flight_time_s = ball_flight.ground_time_s(self.exit_velocity_mph, end_ft)
        self._foul_flight_ms = self._anim_ms(self.flight_time_s)
        self.duration_ms = int(self._foul_flight_ms + self._anim_ms(FOUL_DEAD_BALL_HOLD_S))
        self.foul_destination = self.foul_result = outcomes.FOUL_GROUND
        self._send_foul_chaser(self._fastest_foul_chaser(self._hit_end), self._hit_end)

    def _foul_exit_progress(self):
        """Path fraction at which this foul's ground track leaves playable
        foul ground, or 1.0 if it never does. Bisected on the path, like the
        fence crossing: once out, a ray from the plate stays out."""
        def out(s):
            return park.foul_ground_verdict(*self.flight_path.point_ft(s)) in (
                park.BACKSTOP, park.STANDS)

        if not out(1.0):
            return 1.0
        lo, hi = 0.0, 1.0
        for _ in range(40):
            mid = 0.5 * (lo + hi)
            if out(mid):
                hi = mid
            else:
                lo = mid
        return lo

    def _foul_point_in_play(self, point, margin_ft=FOUL_RAIL_MARGIN_FT):
        """`point` (screen) brought back inside the rail and the net."""
        return _to_screen(*park.clamp_to_foul_ground_ft(
            *_to_field_ft(point), margin_ft))

    def _fastest_foul_chaser(self, point):
        """Whoever gets to `point` first — the fielder who would make the
        play on a ball there, live or not."""
        return min(FOUL_CATCH_ROLES, key=lambda role: (
            self.fielders[role].reaction_delay_ms
            + self._travel_ms(self.fielders[role], self.fielders[role].home_pos,
                              self._foul_point_in_play(point))))

    def _send_foul_chaser(self, role, point):
        """Send `role` after a dead foul. He runs to the ball, or to the rail
        or the net if that is where it went, and pulls up there."""
        f = self.fielders[role]
        f.target = self._foul_point_in_play(point)
        self._primary_role = role
        self._lean_excluded = {role}

    def _assign_live_foul_targets(self):
        """Route the defense to a foul fly that can be caught.

        The fielder who gets under it first takes it, as on a ball in play;
        a second within reach of it converges and stops short. Whether
        anybody gets there is then the ordinary in-flight catch — the same
        reach, glove height and misplay roll a fair fly is caught by.
        """
        landing = self._hit_end
        def eta(role):
            f = self.fielders[role]
            if self._range_ft(f, landing) > self._max_intercept_dist(f):
                return math.inf
            return f.reaction_delay_ms + self._travel_ms(f, f.home_pos, landing)

        def rank(role):
            # Among those who get there in time, the ball belongs to the
            # outfielder over the infielder and the infielder over the
            # catcher — the order a defense calls a fly ball off in, because
            # the one coming in on it has the easier catch. Nobody in time:
            # the nearest goes, and watches it fall.
            in_time = eta(role) <= self._foul_flight_ms + self._anim_ms(INTERCEPT_GRACE_S)
            return (not in_time, FOUL_CALL_PRIORITY[role] if in_time else 0, eta(role))

        ranked = sorted(FOUL_CATCH_ROLES, key=rank)
        primary = ranked[0]
        self._primary_role = primary
        self.fielders[primary].target = self._range_limited_point(
            self.fielders[primary], landing)
        self.fielders[primary].decel_radius_px = SECURE_RADIUS_PX
        self._lean_excluded = {primary}
        backup = ranked[1]
        if eta(backup) < math.inf and eta(backup) <= self._foul_flight_ms:
            f = self.fielders[backup]
            dx = landing[0] - f.home_pos[0]
            dy = landing[1] - f.home_pos[1]
            d_ft = _ft_dist(dx, dy) or 1.0
            keep = max(0.0, d_ft - FOUL_BACKUP_SHORT_FT) / d_ft
            f.target = (f.home_pos[0] + dx * keep, f.home_pos[1] + dy * keep)
            self._lean_excluded.add(backup)
            self._foul_backup_role = backup

    # ---- Helpers --------------------------------------------------------

    def _closest_role_in(self, roles, target):
        return min(roles, key=lambda r: math.hypot(
            self.fielders[r].home_pos[0] - target[0],
            self.fielders[r].home_pos[1] - target[1]))

    def _max_intercept_dist(self, fielder):
        """How far this fielder may range from home to play the ball in
        flight, **in real feet**. Single source of truth for every
        in-flight routing decision — eligibility (`can_make`), the fallback
        primary pick, and the mid-flight retarget to the landing point
        all read it, so a capped fielder can never be handed a target
        outside their range by one path after another path rejected it.

        What is left here is positional, not temporal. The infielder range
        caps that used to sit alongside these were corrections for the
        animation clock and are gone — a real sprint against a real flight
        time reproduces them. A pitcher in his follow-through and a
        crouched catcher genuinely do have tiny fielding zones at any
        pacing, and the 1B genuinely does owe the bag, so those stay.
        """
        if self.live_foul and fielder.role == "C":
            return CATCHER_FOUL_RANGE_FT
        max_dist = ROLE_MAX_INTERCEPT_DIST_FT.get(fielder.role, float('inf'))
        # The 1B's cap on grounders isn't mobility, it's responsibility:
        # every step away from the bag is a step back before the throw
        # lands. See FIRST_BASE_GROUNDER_RANGE_FT.
        if fielder.role == "1B" and self.shape == "GROUNDER":
            max_dist = min(max_dist, FIRST_BASE_GROUNDER_RANGE_FT)
        return max_dist

    def _range_ft(self, fielder, point):
        """How far `point` is from this fielder's home position, in feet."""
        return _ft_dist(point[0] - fielder.home_pos[0],
                        point[1] - fielder.home_pos[1])

    def _play_geometry(self, fielder):
        """Where the fielder took the ball, and how hard a play that made it.

        One definition of "how hard was this play", for the same reason
        `defense.RANGING_FULL_FT` imports `infield_timing.RELEASE_STRETCH_FT`
        rather than restating it: the release clock, the misplay roll and the
        clean-play counterfactual all grade the same play, and three copies
        of the inputs are three chances for them to grade it differently.

        Returns `(catch_ft, ball_distance_ft, ranging_ft, is_charging)`.
        """
        catch_ft = _to_field_ft(fielder.pos)
        home_ft = _to_field_ft(fielder.home_pos)

        # Charging = the fielder came up through the ball, toward the
        # plate. That is the barehand play on a slow roller, and it is
        # faster to release than a set throw, not slower.
        is_charging = (math.hypot(*catch_ft)
                       < math.hypot(*home_ft) - CHARGING_MARGIN_FT)

        return (catch_ft, math.hypot(*catch_ft),
                self._range_ft(fielder, fielder.pos), is_charging)

    def _range_limited_point(self, fielder, point):
        """`point` clamped to the fielder's in-flight ranging radius.

        A fielder handed a target beyond their range runs at it until
        they hit the edge of their zone and pulls up there — which is
        what the ball beating a diving infielder looks like — instead of
        tracking it down from 60 ft away.

        The clamp is computed in feet and applied along the *screen*
        direction, so the zone it carves out is the ellipse the projection
        makes of a real circle — a fielder's range is round on the field,
        not on the screen.
        """
        cap_ft = self._max_intercept_dist(fielder)
        if cap_ft == float('inf'):
            return point
        hx, hy = fielder.home_pos
        dx, dy = point[0] - hx, point[1] - hy
        d_ft = _ft_dist(dx, dy)
        if d_ft <= cap_ft:
            return point
        scale = cap_ft / d_ft
        return (hx + scale * dx, hy + scale * dy)

    def _pursuit_point(self, fielder, landing):
        """Where the primary fielder runs during the flight.

        Inside their range, that's the landing spot — a straight line to
        where the ball will be beats trailing it through a pursuit curve,
        and the pacing that produces the hit/out split is tuned against
        exactly that route.

        Outside it, the range-limited landing spot is a *fixed* point on
        the edge of their zone, and a fielder who reaches a fixed point
        has nothing left to do. On a ball up the middle the 2B got there
        with a third of the flight still to run and stood perfectly still
        while it rolled past — then, the instant it landed and the
        post-landing chase engaged, went straight into a sprint. So once
        they've made it to the pull-up spot, aim at the range-limited
        *live* ball instead: the target slides along the edge of their
        zone as the ball goes by, and they keep drifting after it under
        their own momentum. They still never reach it — the cap is
        untouched, and being beaten by the ball is the whole point of it.
        """
        if self._range_ft(fielder, landing) <= self._max_intercept_dist(fielder):
            return landing
        pull_up = self._range_limited_point(fielder, landing)
        if not fielder.pulled_up:
            if math.dist(fielder.pos, pull_up) > PULL_UP_ARRIVED_PX:
                return pull_up
            fielder.pulled_up = True
            fielder.max_speed = fielder.base_max_speed * PULL_UP_DRIFT_SPEED_FRAC
        return self._range_limited_point(fielder, self._ball)

    def _roll_pitcher_clean_field(self):
        """Decide, once per batted ball, whether the pitcher can field a
        ball hit back through the box. Hard contact goes through them;
        weak contact is the comebacker they actually convert. See
        PITCHER_CLEAN_FIELD_PROB.
        """
        band = PITCHER_CLEAN_FIELD_PROB.get(self.shape)
        if band is None:
            return True
        soft, hard = band
        q = max(0.0, min(1.0, self.quality))
        return random.random() < soft + (hard - soft) * q

    def _eligible_intercept_pool(self):
        """Which fielders can plausibly field this ball in flight.

        Grounders are played in flight only by IFs and the pitcher — if
        the ball gets past them it has to roll into the OF for retrieval,
        not be magically caught on a single bounce by the LF. Everything
        airborne can be caught by anyone in the ball's path.

        The pitcher drops out entirely when they lost the clean-fielding
        roll for this play (_pitcher_fields_clean) — that's what lets a
        ball smoked up the middle pass through the box instead of being
        converted by the one defender the trajectory is guaranteed to
        run through.
        """
        if self.live_foul:
            # Foul ground: the catcher and the corners, the middle infield
            # drifting over, the corner outfielders on a fly down the line.
            pool = list(FOUL_CATCH_ROLES)
        elif self.shape == "GROUNDER":
            pool = ["P", "1B", "2B", "SS", "3B"]
        elif self.shape == "POP_UP":
            # Real baseball: infielders always call off the pitcher and
            # catcher on pop-ups in fair territory. Including P/C in the
            # pool sent the pitcher chasing every centered pop-up, which
            # they almost never field in reality.
            #
            # **The outfield belongs here, and leaving it out was a leftover
            # from when a pop-up meant a ball over the diamond.** A POP_UP is
            # a launch angle over 50 degrees and nothing else now, and at
            # these exit velocities that carries: pop-ups land a median of
            # 178 ft out and reach 380. So the outfielder the ball was hit to
            # got there, camped under it for whole seconds, and *could not
            # catch it* — measured over 2,500 balls in play, 11 pop-ups fell
            # with a fielder a pixel and a half away (5 of them doubles,
            # because a ball that hangs six seconds has the batter at second
            # by the time it lands). The other half of the same defect is
            # what did convert: all 167 caught pop-ups were caught by
            # infielders, the SS and 2B taking balls landing a median of
            # 212 ft away and sprinting up to 157 ft to do it.
            pool = [r for r in ROLES if r not in ("P", "C")]
        else:
            pool = list(ROLES)
        if not self._pitcher_fields_clean and "P" in pool:
            pool.remove("P")
        # A fielder the ball has already gone through has had their chance.
        # Without this they re-intercept on the next frame and the
        # through-ball never happens. Same mechanism as the pitcher's roll
        # above, applied at the moment of the reach rather than at setup.
        if self._beaten_roles:
            pool = [r for r in pool if r not in self._beaten_roles]
        return pool

    def _path_intercept(self, fielder):
        """Best intercept point on the ball's flight path for `fielder`.

        Returns a dict with the closest path point to the fielder, the
        ball's time-of-arrival at that point, the fielder's time-of-arrival
        (reaction delay + sprint), and a `can_make` flag — True when the
        fielder arrives no later than the ball plus INTERCEPT_GRACE_S.

        Shape-aware target selection:
            FLY / POP_UP — the ball is far above the path until it
                descends to landing, so an "on-path" intercept at a mid-
                path point is meaningless (ball is overhead). Target the
                landing point instead — that's where the ball comes down
                to glove height.
            GROUNDER / LINER — low-arc shapes catchable anywhere along
                the path; the perpendicular foot is the optimal point.

        Fielders *behind* the contact point (t_proj < 0 — the ball is
        going the other way) are marked can_make=False so they don't win
        the primary-selection race by virtue of being near home plate.
        Without this guard the catcher reliably "intercepts" every deep
        ball at the contact point, because the clamped intercept lands
        right next to them.

        Fielders past the far end (t_proj > 1) are *not* excluded: the
        ball is coming toward them and stops short, which is a fielder
        charging, the most ordinary play there is. Excluding them (the
        guard used to reject both ends) meant a shallow fly could not be
        caught by the outfielder it was hit to — only by whoever was
        standing in front of it — so infielders drifted back on 34% of
        all fly balls and outfielders never charged. On grounders it
        handed a ball dying at the 2B's feet to the 1B. Range caps and
        the timing gate below are what keep the far end honest; the
        segment test was never the right tool for it.
        """
        home = fielder.home_pos
        px = self._hit_end[0] - HOME[0]
        py = self._hit_end[1] - HOME[1]
        path_len_sq = px * px + py * py
        if path_len_sq < 1.0:
            return {
                "point": home,
                "ball_arrives_ms": 0.0,
                "fielder_arrives_ms": float('inf'),
                "fielder_dist_ft": float('inf'),
                "can_make": False,
            }
        hx = home[0] - HOME[0]
        hy = home[1] - HOME[1]
        t_proj_raw = (hx * px + hy * py) / path_len_sq
        ahead_of_contact = t_proj_raw >= 0.0
        t_proj = max(0.0, min(1.0, t_proj_raw))

        # FLY/POP_UP route to landing; GROUNDER/LINER to the perp foot.
        if self.shape in ("FLY", "POP_UP"):
            intercept = self._hit_end
            ball_arrives = self.duration_ms
        elif abs(self.curve_ft) > 1e-6:
            # A straight path has an analytic perpendicular foot.  A curved
            # quadratic would require a cubic closest-point solve; a compact
            # fixed sample is easier to audit and more than fine-grained
            # enough for a glove-sized interception.  Rendering calls the
            # same path function, so the fielder never routes to an invisible
            # straight chord while the ball bends elsewhere.
            samples = 64
            candidates = []
            for i in range(samples + 1):
                progress = i / samples
                point = self._flight_ground_point(progress)
                dist_sq = ((point[0] - home[0]) ** 2
                           + (point[1] - home[1]) ** 2)
                candidates.append((dist_sq, progress, point))
            _, t_proj, intercept = min(candidates, key=lambda item: item[0])
            ball_arrives = self._flight_time_fraction(t_proj) * self.duration_ms
        else:
            intercept = (HOME[0] + t_proj * px, HOME[1] + t_proj * py)
            # Not `t_proj * duration_ms`: the ball decelerates, so it is
            # ahead of the linear schedule everywhere in between and only
            # meets it at the two ends. Timing an infielder against the
            # linear one would have them break on a ball that is already
            # past them.
            ball_arrives = self._flight_time_fraction(t_proj) * self.duration_ms

        f_dist_ft = _ft_dist(intercept[0] - home[0], intercept[1] - home[1])
        f_travel = self._travel_ms(fielder, home, intercept)
        f_arrives = fielder.reaction_delay_ms + f_travel

        max_dist = self._max_intercept_dist(fielder)

        # Fielders behind the plate relative to the ball's bearing can't
        # make the play in flight — the ball is travelling away from
        # them. The catcher, and the corner OF when the ball is hit to
        # the opposite side of the diamond, both fall in this bucket and
        # should lean, not lead.
        can_make = (ahead_of_contact
                    and f_dist_ft <= max_dist
                    and f_arrives <= ball_arrives + self._anim_ms(INTERCEPT_GRACE_S))
        return {
            "point": intercept,
            "ball_arrives_ms": ball_arrives,
            "fielder_arrives_ms": f_arrives,
            "fielder_dist_ft": f_dist_ft,
            "can_make": can_make,
        }

    def _assign_in_play_targets(self):
        """Route every eligible fielder to their optimal intercept point.

        Replaces the legacy "pick one primary by home-distance to landing"
        routing — under that model, fielders not picked as primary stood
        flat-footed leaning toward the ball while a grounder visibly
        rolled past them. The new model routes every defender who has a
        plausible play to *their* intercept point on the path; out vs.
        hit then emerges from whether any of them reaches the ball.
        """
        pool = self._eligible_intercept_pool()
        intercepts = {role: self._path_intercept(self.fielders[role]) for role in pool}

        # Score: the play happens at max(ball_arrives, fielder_arrives) —
        # whichever party gets there last is the moment of intercept.
        # Smaller is better. Used to rank *backup* commitment, not to pick
        # the fielder (see below).
        def score(role):
            d = intercepts[role]
            return max(d["ball_arrives_ms"], d["fielder_arrives_ms"])

        # Primary selection respects `can_make` — a fielder who physically
        # can't reach the intercept point shouldn't be picked as primary
        # just because the path geometry puts the perp foot near their
        # home. Most acute on grounders, where the pitcher's perp foot is
        # often <30 px from the mound and they win the race despite the
        # actual intercept being a slap shot past the mound. Without this
        # filter the pitcher was primary on ~70% of grounders and visibly
        # ran around the mound on the third of those where the routed
        # point wandered off it.
        #
        # Among fielders who can make the play, the ball belongs to
        # whoever has to move least to get to it — the real rule, and the
        # one thing `score` cannot express. Scoring on the *moment* of
        # intercept systematically hands the ball to whoever stands
        # nearest home plate, because the ball reaches their stretch of
        # the path first: a grounder hit dead at the 2B was fielded by
        # the 1B 100% of the time (the path passes ~30 ft to their side
        # earlier in its flight), and one hit at the SS by the 3B. The
        # fielder actually standing on the ball then got treated as a
        # spare part and, worse, was free to be sent to cover first.
        #
        # Ranking by distance also fixes FLY/POP_UP, where every eligible
        # fielder routes to the same landing point and therefore has an
        # identical score — the winner was decided by `sorted`'s stability
        # over pool order, which is how the 1B came to catch 45% of all
        # pop-ups and infielders 36% of all fly balls.
        #
        # If no fielder can make the play in flight (the ball gets past
        # everyone — a base hit), the post-land chase takes over anyway;
        # we just pick whoever's home is closest to the landing so the
        # initial scramble has a sensible lead.
        pool_sorted = sorted(pool, key=score)
        makeable = [r for r in pool_sorted if intercepts[r]["can_make"]]
        retrieval_point = None
        if makeable:
            self._primary_role = min(
                makeable,
                key=lambda r: (intercepts[r]["fielder_dist_ft"], score(r)),
            )
        else:
            self._primary_role, retrieval_point = self._pick_retrieval_role(pool)
        # Where the primary is actually going, when it isn't the landing
        # spot. Read back by the in-flight motion block, which would
        # otherwise overwrite the target with the landing point on every
        # frame and undo the pick above.
        self._retrieval_point = retrieval_point
        primary = self.fielders[self._primary_role]
        pri_int = intercepts[self._primary_role]

        # When the ball gets fielded, as best we can tell before it's
        # thrown: the later of the two arrivals at the intercept point.
        # This is what the cover man's deadline is measured from.
        self._fielded_at_ms = score(self._primary_role)

        # Clamped, because the no-makeable-fielder fallback above can pick
        # a fielder whose own range cap disqualifies the point they were
        # picked for.
        primary.target = self._range_limited_point(
            primary, retrieval_point or pri_int["point"])
        primary.decel_radius_px = SECURE_RADIUS_PX
        self._primary_start = primary.home_pos
        self._primary_full_speed = primary.max_speed

        # Pace the primary so they ARRIVE at the intercept point when the
        # ball does — earlier and they stand under the ball waiting (the
        # original visual bug, in reverse); later and they miss. If they
        # can't make it at full sprint, leave them at full speed — the
        # ball will get past them and the post-landing chase takes over.
        if pri_int["fielder_arrives_ms"] < pri_int["ball_arrives_ms"]:
            # Pace in ft/s, the unit max_speed is now in. Computing it as
            # px-over-animated-ms and assigning that to max_speed would put
            # a px/ms number in a ft/s field — the fielder would jog or
            # teleport depending on which way the ball went.
            budget_s = max(
                0.01,
                (pri_int["ball_arrives_ms"] - primary.reaction_delay_ms)
                / (1000.0 * self.time_scale),
            )
            f_dist_ft = _ft_dist(pri_int["point"][0] - primary.home_pos[0],
                                 pri_int["point"][1] - primary.home_pos[1])
            primary.max_speed = min(self._primary_full_speed,
                                    f_dist_ft / budget_s)

        excluded = {self._primary_role}

        # The outfielder whose part of the field it is runs the ball down
        # from the first frame, whether or not anyone in front of them has
        # a play on it. That is what an outfielder does, and leaving it out
        # was the largest remaining hole in the defense once the ball
        # stopped dying where it landed.
        #
        # What it looked like: a line drive down the right-field line, the
        # 1B picked as primary because they genuinely can reach the path,
        # tracking it to within 10 ft at 100 ft out — and missing. By then
        # the ball had 130 ft of roll left and the right fielder, who had
        # moved 15 ft in two and a half seconds, was 92 ft behind it and
        # never got there. The ball reached the wall on 23% of line drives
        # and doubles ran at 46% of hits against a real 25%.
        #
        # `_pick_retrieval_role` is the same path search the primary
        # fallback uses, restricted to the three outfielders, so the answer
        # is "where do I meet this ball", not "where does it land".
        backup_role, backup_point = self._pick_retrieval_role(OUTFIELD_ROLES)
        if backup_role is not None and backup_role != self._primary_role:
            backup = self.fielders[backup_role]
            backup.target = backup_point
            backup.decel_radius_px = SECURE_RADIUS_PX
            excluded.add(backup_role)

        # Grounders: somebody covers the bag from the first frame — the 1B
        # normally, the pitcher/2B when the 1B is the one fielding it.
        # This has to run BEFORE the secondaries loop, or a cover man
        # whose timing put them in the secondary window would get routed
        # on a 25% chase instead and leave the bag empty when the actual
        # fielder threw across the diamond. Pre-excluding them here keeps
        # the secondaries loop from overwriting the bag target.
        if self.shape == "GROUNDER":
            cover_role, _ = self._route_first_base_cover(self._primary_role)
            if cover_role is not None:
                excluded.add(cover_role)

        # Secondary fielders within a timing margin lean toward their
        # own intercept points — modeling the backup defender shifting
        # to cover. Kept at a partial route (25%) so they aren't
        # *also* in catch range — only the primary gets a real shot at
        # an in-flight catch. Without this restraint, the secondary
        # ended up at the same intercept point as the primary and
        # turned medium-aimed liners into outs at unrealistic rates.
        primary_score = score(self._primary_role)
        for role in pool_sorted:
            if role in excluded:
                # The primary, and anyone locked into a cover assignment,
                # already have targets — skip past, because later roles in
                # the sorted list may still qualify as secondaries.
                continue
            # Absolute gap, and no early `break`: now that the primary is
            # picked on distance rather than timing, they no longer hold
            # the minimum score, so roles on *either* side of them in this
            # list can be backing up the same play. A fielder whose
            # intercept resolves well before or well after the primary's
            # is playing a different moment of the ball's flight and
            # shouldn't commit to it.
            if abs(score(role) - primary_score) > self._anim_ms(INTERCEPT_GRACE_S) * 2:
                continue
            # Same can_make filter as primary selection — a fielder who
            # can't physically reach the intercept point shouldn't get
            # a 25% commit toward it either. They lean by default.
            if not intercepts[role]["can_make"]:
                continue
            d = intercepts[role]
            f = self.fielders[role]
            back = _lerp(f.home_pos, d["point"], 0.25)
            f.target = back
            excluded.add(role)

        # Cutoff infielder for deep balls — same XBH-relay positioning
        # the legacy code used, so the visual depth-of-play still reads
        # right when the corner OF has a long chase.
        landing_dist = math.hypot(
            self._hit_end[0] - HOME[0],
            self._hit_end[1] - HOME[1],
        )
        if landing_dist > 280:
            cutoff = "SS" if self._hit_end[0] < HOME[0] else "2B"
            if cutoff not in excluded:
                cutoff_home = self.fielders[cutoff].home_pos
                self.fielders[cutoff].target = _lerp(cutoff_home, self._hit_end, 0.45)
                excluded.add(cutoff)

        self._lean_excluded = excluded

    def _pick_retrieval_role(self, pool):
        """Nobody can catch it, so the play is a retrieval: whoever gets to
        the ball first once it is on the ground. Returns `(role, point)`.

        The fallback this replaced picked whoever's *home* was nearest the
        landing spot, which is only the same question when the ball stops
        where it lands. It does not: a line drive coming down at 226 ft is
        still doing 71 ft/s and has 130 ft to go. So the ball went to the
        second baseman, who chased it into right field while the right
        fielder — standing 76 ft beyond the landing point, with the ball
        rolling straight at them — held their ground and watched. The ball
        then reached the wall on 23% of line drives.

        Searching the ball's own path fixes it without a special case for
        who plays where: a fielder beyond the landing point wins because
        the ball comes to them, one in front of it loses because it is
        running away, and the flight time counts toward everybody's
        journey because they are all already moving.
        """
        path = self._landing_ground_path()
        px_per_ft = self._landing_px_per_ft()
        dx = self._hit_end[0] - HOME[0]
        dy = self._hit_end[1] - HOME[1]
        norm = math.hypot(dx, dy)
        ux, uy = (dx / norm, dy / norm) if norm > 1e-9 else (0.0, -1.0)
        flight_ms = self._anim_ms(self.flight_time_s)
        # One path, walked once — every fielder is racing the same ball.
        route = [(flight_ms + self._anim_ms(t_s),
                  _clamp_inside_wall(
                      (self._hit_end[0] + ux * dist_ft * px_per_ft,
                       self._hit_end[1] + uy * dist_ft * px_per_ft),
                      BALL_WALL_MARGIN_PX))
                 for t_s, dist_ft in ground_roll.trajectory(path)]

        best_role, best_point, best_ms = None, None, None
        for role in pool:
            fielder = self.fielders[role]
            for arrives_ms, point in route:
                if self._eta_to_point(fielder, point) <= arrives_ms:
                    if best_ms is None or arrives_ms < best_ms:
                        best_role, best_point, best_ms = role, point, arrives_ms
                    break
        if best_role is None:
            # Nobody beats it anywhere on its path — a ball to the wall.
            # Closest home to where it comes to rest, so the scramble at
            # least starts in the right direction.
            rest = _clamp_inside_wall(
                (self._hit_end[0] + ux * path.total_distance_ft * px_per_ft,
                 self._hit_end[1] + uy * path.total_distance_ft * px_per_ft),
                BALL_WALL_MARGIN_PX)
            return self._closest_role_in(pool, rest), rest
        return best_role, best_point

    def _eta_to_point(self, fielder, point, reaction_ms=None):
        """Approximate ms for `fielder` to reach `point` from where they
        currently stand, at their true (un-paced) sprint speed.

        Mirrors the phases of _step_fielder closely enough to time a throw
        against: whatever is left of the see-react delay, the acceleration
        ramp (which costs roughly half the ramp window in lost ground),
        cruise, and the slow last few pixels inside the decel radius.
        Deliberately a little pessimistic — arriving at the bag early and
        waiting looks fine, arriving late is the bug this exists to fix.

        `reaction_ms` overrides which reaction clock to charge; callers
        timing a run to a *base* pass `Fielder.break_delay_ms`, since the
        fielding bias in `reaction_delay_ms` doesn't gate a break to the
        bag.
        """
        dist = math.hypot(point[0] - fielder.pos[0], point[1] - fielder.pos[1])
        if dist < 1.0:
            return 0.0
        if reaction_ms is None:
            reaction_ms = fielder.reaction_delay_ms
        reaction = max(0.0, reaction_ms - self._elapsed)
        ramp = self._anim_ms(fielder.accel_time_s * 0.5)
        run = self._travel_ms(fielder, fielder.pos, point,
                              speed_fts=fielder.base_max_speed)
        # The slow last stride into the bag, charged as a fraction of the
        # run it belongs to rather than as a separate distance/speed — the
        # latter needed a px/ms speed, which no longer exists.
        decel_extra = 0.7 * run * min(dist, SECURE_RADIUS_PX) / dist
        return reaction + ramp + run + decel_extra

    def _route_first_base_cover(self, fielding_role):
        """Assign — and keep re-assigning — somebody to first base.

        This is the fix for the play that reads worst on screen: the 1B
        breaks after a ball, a different infielder ends up fielding it,
        and the throw goes to an empty bag because the 1B is still 60 ft
        away with their back turned.

        The rule is the real one: whoever is fielding the ball is not
        covering the bag, and the bag goes to the first fielder in
        COVER_ROLE_PRIORITY who is free and can beat the throw there —
        the 1B, else the pitcher on the 3-1, and only then the 2B.
        Because it's recomputed as `fielding_role` changes, the moment
        the 1B stops being the likely fielder they abandon the chase and
        sprint back — the behaviour a real 1B has.

        Preference is strict rather than an ETA race with bonuses: the
        candidates' ETAs differ by a few hundred ms at most, so any
        weighting fine enough to keep the 1B and the pitcher ahead of the
        2B was fine enough to be flipped by per-fielder speed jitter.
        ETA is now only a veto — "can this fielder actually get there" —
        which is the one thing it should decide.

        Returns `(cover_role, eta_ms)` — the ETA is what
        _trigger_in_flight_intercept times the throw against so the ball
        and the cover man arrive together. Returns `(None, 0.0)` only if
        every candidate is somehow unavailable.
        """
        candidates = [r for r in COVER_ROLE_PRIORITY
                      if r != fielding_role and r in self.fielders]
        if not candidates:
            return None, 0.0

        # Timed on the break clock, not the fielding one — see
        # Fielder.break_delay_ms.
        etas = {r: self._eta_to_point(self.fielders[r], FIRST_BASE_BAG_POS,
                                      reaction_ms=self.fielders[r].break_delay_ms)
                for r in candidates}

        # The deadline is the throw's, not the clock's: whatever is left
        # of the ball's flight to the fielder, plus how long that fielder
        # will hold it waiting for the bag. See COVER_IN_TIME_BUDGET_S.
        budget = (max(0.0, self._fielded_at_ms - self._elapsed)
                  + self._anim_ms(COVER_IN_TIME_BUDGET_S))

        def in_time(role):
            limit = budget
            if role == self._cover_role:
                limit += self._anim_ms(COVER_INCUMBENT_BONUS_S)
            return etas[role] <= limit

        # First choice who can actually beat the throw. If nobody can (the
        # ball was fielded right next to the bag, so it's going to be an
        # unassisted play anyway), fall back to whoever is closest — the
        # assignment is cosmetic at that point.
        cover_role = next((r for r in candidates if in_time(r)),
                          min(candidates, key=etas.get))

        # Release the previous cover man if the job changed hands, so they
        # don't keep standing on a bag that isn't theirs any more. Guarded
        # against releasing someone who has since become the fielder —
        # their chase target must win.
        prev = self._cover_role
        if prev is not None and prev != cover_role and prev != fielding_role:
            old = self.fielders[prev]
            old.target = old.home_pos
            old.max_speed = old.base_max_speed
            old.decel_radius_px = FIELDER_DECEL_RADIUS_PX
            self._lean_excluded.discard(prev)

        cover = self.fielders[cover_role]
        cover.target = FIRST_BASE_BAG_POS
        # Full sprint with a tight decel zone — the cover man is racing a
        # throw. Restoring max_speed matters: if this fielder was the
        # primary a moment ago they were paced *down* to arrive with the
        # ball, and that paced speed would have them jogging to the bag.
        cover.max_speed = cover.base_max_speed
        cover.decel_radius_px = SECURE_RADIUS_PX
        self._lean_excluded.add(cover_role)
        self._cover_role = cover_role
        return cover_role, etas[cover_role]

    def _ball_past_fielder(self, fielder):
        """True when the live ball is radially past the fielder's home
        position by more than their per-role bail-out buffer.

        "Past" is measured in distance from HOME (not in raw y), so a
        slow roller down the line correctly reads as "past 3B" once it
        carries beyond 3B's natural depth, not only when its on-screen
        y dips below the bag. Outfielders are exempt — they're the
        last line of defense, and "past the OF" is the wall, not an
        OF-to-someone-else handoff.

        Pitchers and catchers use a 0 px buffer (any ball past their
        home is hands-off); the 30 px default applies to corner/middle
        infielders so they don't bail out at the very edge of their
        range.

        **Measured from the ball's shadow, not from the drawn ball.** The
        drawn ball carries its lift, and lift is *up* the screen, which is
        the same direction as away from HOME — so a ball in the air read as
        further out than its ground position, by its whole height. That is
        the same fault as the catch gate's: a decision reading the picture.
        It went unnoticed while the lift was a per-shape pixel peak, and the
        docstring above has always said what it meant to measure.
        """
        if fielder.role in OUTFIELD_ROLES:
            return False
        d_ball = math.hypot(self._ball_shadow[0] - HOME[0],
                            self._ball_shadow[1] - HOME[1])
        d_home = math.hypot(fielder.home_pos[0] - HOME[0],
                            fielder.home_pos[1] - HOME[1])
        bail_buffer = ROLE_BAIL_OUT_BEHIND_PX.get(fielder.role, BAIL_OUT_BEHIND_PX)
        return d_ball > d_home + bail_buffer

    def _stand_down_non_primary(self, keep_at_bag):
        """Reset every non-primary fielder back to their home position
        and rebuild self._lean_excluded so _update_lean_targets does
        not re-route them.

        Called whenever a catch fires (in-flight or post-landing).
        Without this, fielders committed to a pre-catch target — the
        pitcher's 25% secondary lerp, a cutoff IF's relay spot, the old
        primary's full sprint route — kept running long after the play
        was over, because _update_lean_targets skips _lean_excluded
        members and never wipes those stale targets.

        `keep_at_bag` preserves the cover man's target during the
        throw-to-1B sub-animation; otherwise they are also sent home.
        """
        new_excluded = {self._primary_role, *self._base_approaches}
        if keep_at_bag and self._cover_role in self.fielders:
            new_excluded.add(self._cover_role)
        for role, f in self.fielders.items():
            if role in new_excluded:
                continue
            f.target = f.home_pos
            f.max_speed = f.base_max_speed
            f.decel_radius_px = FIELDER_DECEL_RADIUS_PX
        self._lean_excluded = new_excluded

    def _chases_in_flight(self, role):
        """Does this fielder actively run at a ball still in the air?

        Only the middle infielders, and only on the two low shapes. FLY
        and POP_UP already route everyone to the landing point through
        the normal primary/lean machinery, and the corner infielders have
        a base to answer for — the 1B especially, whose every step away
        from the bag is a step back before the throw.
        """
        return (role in MIDDLE_INFIELD_ROLES
                and self.shape in ("GROUNDER", "LINER"))

    def _route_in_flight_chase(self, fielder):
        """Run at the ball for as long as there is a ball to run at.

        A middle infielder breaks for the point on the flight path they
        could cut the ball off at, and sprints flat out until the ball
        reaches it. After that the ball is past them and on its way to
        the outfield, so they ease down over a wide decel radius rather
        than braking — being beaten is how this chase is supposed to
        end.

        This replaces a small "lean" that moved them 5–23 px off their
        home and then held: on a ball up the middle both middle
        infielders drifted a couple of steps and stopped while the ball
        went by 40 px away, which is the "they stop and refuse to keep
        running" report.

        Nothing bounds the distance any more. `INFIELD_CHASE_RANGE_PX`
        used to, at 130 px — a number chosen to be *further* than the old
        55 px reach cap so the chase didn't visibly stop short of a ball
        it was about to reach. Both are gone: on the honest clock the
        infielder simply runs, and the ball beats him to the outfield on
        its own, which is what the two constants were arranging by hand.
        """
        hit = self._path_intercept(fielder)
        fielder.target = hit["point"]
        if self._elapsed <= hit["ball_arrives_ms"]:
            fielder.decel_radius_px = SECURE_RADIUS_PX      # still coming — sprint
        else:
            fielder.decel_radius_px = CHASE_PULL_UP_DECEL_PX   # past — ease down

    def _update_lean_targets(self):
        """Recompute non-primary fielder targets each frame.

        Default: small "lean" toward the ball — keeps the team alive at
        rest without committing to a play. Magnitude grows with progress,
        so fielders keep moving a step at a time instead of freezing.

        After the ball has landed and is on the ground, any non-primary
        fielder within POST_LAND_CHASE_RADIUS_FT of the live ball ditches
        the lean and actively chases at full sprint — except infielders
        and P/C for whom the ball is already past their depth (see
        _ball_past_fielder); those defer to the OFs instead of sprinting
        deep into someone else's zone. OFs always chase.

        Once the ball is secured, this method bails out entirely — the
        catch handler has just reset every non-essential fielder to
        their home position, and re-running the lean loop would
        immediately drag them back toward the ball/catcher.
        """
        if self._secured:
            return
        progress = min(1.0, self._elapsed / max(1, self.duration_ms))
        max_lean = LEAN_BASE_PX + LEAN_GROWTH_PX * progress
        # Where the ball is on the *field* — its shadow. The drawn ball
        # carries its lift, which is up the screen, so reading it here had
        # every fielder lean toward a point high over a fly ball and joined
        # (or skipped) the post-landing chase by a distance measured to a
        # ball in mid-hop. It is the fault `_ball_past_fielder` and the
        # secure test in `_update_hit` both already name: a decision reading
        # the picture.
        focus = self._ball_shadow
        ball_on_ground = (self._needs_secure
                          and self._elapsed > self.duration_ms
                          and not self._secured)
        for role, f in self.fielders.items():
            if role in self._lean_excluded:
                continue
            if not ball_on_ground and self._chases_in_flight(role):
                self._route_in_flight_chase(f)
                continue
            if ball_on_ground and not self._ball_past_fielder(f):
                chase_radius_ft = ROLE_POST_LAND_CHASE_RADIUS_FT.get(
                    role, POST_LAND_CHASE_RADIUS_FT
                )
                d_ball_ft = _ft_dist(focus[0] - f.pos[0],
                                     focus[1] - f.pos[1])
                if d_ball_ft < chase_radius_ft:
                    # Route to where the ball will come to rest, not where
                    # it currently is — a straight-line run to the
                    # predicted stop reaches the ball faster than chasing
                    # a moving target through a pursuit curve. Visually
                    # this is what makes OFs "cut off" rolling balls
                    # instead of trailing them across the screen.
                    f.target = self._predict_ball_stop()
                    # Tight decel zone so the chaser doesn't ease off
                    # before reaching the ball — secure-radius approach.
                    f.decel_radius_px = SECURE_RADIUS_PX
                    continue
            home = f.home_pos
            dx = focus[0] - home[0]
            dy = focus[1] - home[1]
            dist = math.hypot(dx, dy) or 1.0
            f.target = (home[0] + max_lean * dx / dist,
                        home[1] + max_lean * dy / dist)

    def _step_fielder(self, fielder, dt_ms, elapsed_ms):
        """Stateful motion with smooth accel/decel ramps.

        Phases:
          1. Reaction delay — fielder reads the ball; the speed fraction
             decays to 0 (carries no momentum into the next play).
          2. Acceleration — the fraction ramps linearly toward 1.0 over
             accel_time_s.
          3. Cruise — the fraction sits at 1.0 (full sprint).
          4. Deceleration — the target fraction is scaled by
             dist/decel_radius_px (with a floor) and ramps down to it.

        The stateful current_speed_frac is what kills the "sudden sprint"
        artifact: when a fielder's target switches from a near-home
        lean to a far-away chase target, decel_factor jumps from
        ~FLOOR back up to 1.0, but the fraction can only climb by
        frac_step per frame — so the eye sees a smooth ramp instead
        of a one-frame velocity discontinuity.

        max_speed, accel_time_s, and decel_radius_px are per-fielder so
        the team naturally staggers.

        The fielder currently covering first is on the shorter
        `break_delay_ms` clock: they are running to a base, not reading a
        batted ball. Left on the fielding clock the pitcher stood on the
        mound for the first ~1.2 s of every 3-1 play before starting for
        the bag, which is the visual half of the bug that had the 2B
        taking the throw instead.
        """
        if dt_ms <= 0:
            return

        # Ramp in *fraction of top speed* rather than in px/ms. The px/ms a
        # fielder is worth depends on which way they are pointing (see
        # `_travel_ms`), so a stateful speed in px/ms would jump whenever
        # the target moved them from a lateral run to a radial one — a
        # discontinuity indistinguishable from the "sudden sprint" the
        # stateful ramp exists to prevent.
        frac_step = dt_ms / max(1.0, self._anim_ms(fielder.accel_time_s))

        reaction_ms = (fielder.break_delay_ms if fielder.role == self._cover_role
                       else fielder.reaction_delay_ms)
        if elapsed_ms < reaction_ms:
            fielder.current_speed_frac = max(0.0, fielder.current_speed_frac - frac_step)
            return

        # Run at the target, but never past the fence. Clamping here as
        # well as after the step matters: a target beyond the wall left
        # the fielder pinned against the clamp with `dist` still large,
        # so they never stopped sprinting and jittered at the wall. Aimed
        # at the containment point instead, they arrive and settle like
        # any other arrival.
        tx, ty = _clamp_inside_wall(fielder.target, FIELDER_WALL_MARGIN_PX)
        dx = tx - fielder.pos[0]
        dy = ty - fielder.pos[1]
        dist = math.hypot(dx, dy)

        if dist < 0.5:
            fielder.current_speed_frac = max(0.0, fielder.current_speed_frac - frac_step)
            return

        if dist < fielder.decel_radius_px:
            decel_factor = max(FIELDER_DECEL_FLOOR, dist / fielder.decel_radius_px)
        else:
            decel_factor = 1.0

        if decel_factor > fielder.current_speed_frac:
            fielder.current_speed_frac = min(
                decel_factor, fielder.current_speed_frac + frac_step)
        elif decel_factor < fielder.current_speed_frac:
            fielder.current_speed_frac = max(
                decel_factor, fielder.current_speed_frac - frac_step)

        # Full-sprint px/ms along *this* direction, then scaled by the ramp.
        full_ms = self._travel_ms(fielder, fielder.pos, (tx, ty))
        step = dist * fielder.current_speed_frac * dt_ms / max(1e-6, full_ms)
        if dist <= step:
            # Arriving snaps the *position*, never the speed. Zeroing it
            # here was a one-frame stop from a full sprint — precisely the
            # discontinuity the stateful ramp above exists to prevent — and
            # it parked the fielder at rest, so the next target switch had
            # to ramp up from a standing start. That pair is what made a
            # pulled-up infielder freeze dead and then visibly burst into a
            # sprint when the post-landing chase engaged. Decay at the
            # normal rate instead, like every other arrival path.
            fielder.pos[0] = tx
            fielder.pos[1] = ty
            fielder.current_speed_frac = max(0.0, fielder.current_speed_frac - frac_step)
        else:
            fielder.pos[0] += dx / dist * step
            fielder.pos[1] += dy / dist * step

    def _ball_behind_wall(self):
        """True when the wall is between the ball and the camera.

        Two conditions, and both are needed. The ball has to be out of
        the park — asked of its *shadow*, the ground point — and it has
        to be below the top of the fence, or we would be hiding a ball
        that is sailing over it. That second term is why a home run
        stays on screen for its whole arc and then drops out of sight in
        its last few feet, instead of blinking out at the apex the
        moment it crossed the fence line.

        Without this the HOME RUN branch of `_update_hit` parked the
        ball at its landing point and left it sitting in the black
        beyond the wall for the remaining seconds of the animation.

        The lift is read off the rendered pair — the ball is drawn at
        `shadow_y - lift` — and converted with FT_TO_PX_Y, the same
        vertical scale the glove-reach test uses.
        """
        # A ball the fence verdict called `OFF_THE_WALL` never left the park,
        # so the fence is never between it and the camera — it is approaching
        # the face, on it, or coming back off it. Needed once the wall band
        # became physical: a wall ball now carries only a few feet past the
        # fence, so its shadow crosses the line in the last frames of an arc
        # whose height there is nearly zero, and it read as "beyond the fence
        # and below its top" for a frame or two before the impact fired. When
        # the arc was aimed a random 5-35 ft past the fence that frame did not
        # exist.
        if self._is_wall_candidate:
            return False
        if not _point_outside_wall(self._ball_shadow):
            return False
        lift_px = self._ball_shadow[1] - self._ball[1]
        return lift_px < WALL_HEIGHT_FT * FT_TO_PX_Y

    def _contain_fielders(self):
        """Keep every defender inside the outfield wall.

        See FIELDER_WALL_MARGIN_PX. Cheap enough to run unconditionally
        over all nine every frame, and it is a no-op for the eight of
        them who are nowhere near the fence.
        """
        for f in self.fielders.values():
            cx, cy = _clamp_inside_wall(f.pos, FIELDER_WALL_MARGIN_PX)
            f.pos[0] = cx
            f.pos[1] = cy

    # ---- Ball on ground -------------------------------------------------

    def _init_ball_on_ground(self):
        """Initialize stateful ball physics at the landing transition.

        `ground_roll` owns the physics and states it in feet and seconds;
        this is the single place it becomes screen motion. The *direction*
        comes from the flight's ground-plane tangent at landing; sampling the
        rendered ball itself would leak the vertical sin lift into the y
        component and push the ball deeper. The
        *magnitude* is not taken from the flight either: a batted ball
        lands at its own speed, near terminal velocity, and how fast the
        animation happened to fly it has no claim on what that is.

        It is no longer a change of speed, though. The flight decelerates
        onto exactly this number — `_landing_speed_ratio` reads it off the
        same cached `GroundPath` — so this transition is now continuous in
        velocity as well as position, and the ball stops appearing to hit
        a wall of molasses where the model changes hands.
        """
        self._ball_pos = [self._hit_end[0], self._hit_end[1]]

        # The flight is over, so nobody is pulled up any more — it is a
        # ranging state that only exists while the ball is in the air. This
        # is the one hook that fires exactly once at the landing transition,
        # which makes it the place to give back the drift speed cap: a
        # fielder the ball beat in flight has to be able to sprint after it
        # like anyone else once the post-landing chase engages.
        for f in self.fielders.values():
            if f.pulled_up:
                f.pulled_up = False
                f.max_speed = f.base_max_speed

        dx, dy = self._landing_direction_px()
        dist_px = math.hypot(dx, dy)
        self._ball_px_per_ft = self._landing_px_per_ft()
        self._ground_path = self._landing_ground_path()

        speed_px_ms = self._fts_to_px_ms(self._ground_path.speed_fts)
        if dist_px > 1e-9:
            self._ball_v = [dx / dist_px * speed_px_ms,
                            dy / dist_px * speed_px_ms]
        else:
            self._ball_v = [0.0, 0.0]

        # Hop schedule on the animated clock: (start_ms, duration_ms,
        # height_px, retention). The retention is applied to the velocity
        # at the *start* of its hop — that is the ground contact — and then
        # the ball is left alone until the next one, because a ball in the
        # air is not being braked by grass.
        self._bounces = []
        t_start = 0.0
        for hop in self._ground_path.hops:
            dur = self._anim_ms(hop.duration_s)
            self._bounces.append(
                (t_start, dur, hop.height_ft * FT_TO_PX_Y, hop.retention))
            t_start += dur
        self._bounces_end_ms = t_start  # ball is rolling after this
        # Impacts already applied — the schedule has one per hop plus the
        # contact that ends the hopping, so this runs to len(hops) + 1.
        self._bounces_completed = 0

    def _landing_direction_px(self):
        """The ball's direction of travel at landing, as a screen vector.

        The roll's bearing and the px-per-ft it is carried at are two
        readings of one direction, so they take it from here rather than
        deriving it separately — a drift between them would roll the ball
        at a speed computed for a bearing it is not travelling on.
        `batted_ball_path` bends the flight, so the departure bearing is
        not the landing one; without a path we fall back to the straight
        line from home to the landing point.
        """
        if self.flight_path is not None:
            progress = (self._current_flight_progress
                        if self._elapsed < self.duration_ms else 1.0)
            tangent_x_ft, tangent_y_ft = self.flight_path.tangent_ft(progress)
            return tangent_x_ft * FT_TO_PX_X, -tangent_y_ft * FT_TO_PX_Y
        return (self._hit_end[0] - HOME[0], self._hit_end[1] - HOME[1])

    def _landing_px_per_ft(self):
        """Pixels per foot along the ball's bearing.

        The projection is anisotropic, so this is the only honest way to
        carry a real speed or a real distance onto the screen — same
        reasoning as `_ft_dist`.
        """
        dx, dy = self._landing_direction_px()
        dist_ft = _ft_dist(dx, dy)
        if dist_ft <= 1e-9:
            return FT_TO_PX_X
        return math.hypot(dx, dy) / dist_ft

    def _landing_ground_path(self):
        """The ball's post-landing physics, from `ground_roll`.

        Deterministic in the shape, the exit velocity and where the ball
        comes down, all of which are fixed at setup — so the defense can
        ask this before the ball has landed, which is what
        `_pick_retrieval_role` needs to route the right fielder at it.
        Cached for the same reason: it is one ball, and the routing pass
        and the landing transition have to be looking at the same one.
        """
        if self._landing_path_cache is not None:
            return self._landing_path_cache
        dist_ft = _ft_dist(self._hit_end[0] - HOME[0], self._hit_end[1] - HOME[1])
        ev = self.exit_velocity_mph
        if self.shape == "GROUNDER":
            # A grounder has no landing transition — it has been on the
            # grass the whole way and its hops are already modelled in
            # flight (_grounder_peaks / _arc_grounder). What it has is an
            # end-of-path speed, taken from the same retention curve the
            # infield verdict is computed against, and no rebound to give
            # it a fresh hop.
            average = dist_ft / max(1e-6, self.flight_time_s)
            path = ground_roll.ground_path(
                self.shape, average * ground_roll.grounder_landing_fraction(ev),
                descent_deg=0.0)
        else:
            path = ground_roll.ground_path(
                self.shape,
                ground_roll.landing_speed_fts(
                    self.shape, ev, dist_ft, self.flight_time_s),
                ev_mph=ev)
        self._landing_path_cache = path
        return path

    def _landing_speed_ratio(self):
        """The ball's landing speed as a fraction of its average, or 1.0.

        The single number the flight's deceleration is parameterised on —
        see the note above `_decel_path_fraction`. Taken from the same
        cached `GroundPath` that `_init_ball_on_ground` will start the
        roll from, which is what makes the two continuous: whatever speed
        the ball is handed to `ground_roll` at is the speed it was already
        travelling on the last frame of the flight.

        1.0 for the scripted flights, which have no landing to be
        continuous with — a HOME RUN never touches the grass in view.
        """
        if not self._needs_secure or self.flight_time_s <= 0:
            return 1.0
        dist_ft = _ft_dist(self._hit_end[0] - HOME[0], self._hit_end[1] - HOME[1])
        average = dist_ft / self.flight_time_s
        if average <= 1e-6:
            return 1.0
        return max(0.0, min(1.0, self._landing_ground_path().speed_fts / average))

    def _flight_path_fraction(self, u):
        """Where along the path the ball is at time fraction `u`."""
        return _decel_path_fraction(u, self._flight_end_speed_ratio)

    def _flight_time_fraction(self, s):
        """When the ball reaches path fraction `s`, as a time fraction."""
        return _decel_time_fraction(s, self._flight_end_speed_ratio)

    def _path_fraction_at_wall(self, norm):
        """Path fraction at which the flight's ground point first reaches
        `norm` in normalized-ellipse units, or None if it never does.

        Bisected on the flight path itself rather than read off as
        `wall_r / dist` along a straight line: the path curves with
        sidespin, and near the end of a sine arc a small error in *where*
        the crossing is becomes a large one in the height there.
        """
        def ellipse_d(s):
            x, y = self._flight_ground_point(s)
            return math.hypot((x - HOME[0]) / WALL_SEMI_X,
                              (HOME[1] - y) / WALL_SEMI_Y)

        if ellipse_d(1.0) < norm:
            return None
        lo, hi = 0.0, 1.0
        for _ in range(40):
            mid = 0.5 * (lo + hi)
            if ellipse_d(mid) < norm:
                lo = mid
            else:
                hi = mid
        return hi

    def _flight_height_ft(self, progress):
        """How high the ball is, in real feet, at path fraction `progress`.

        **The one answer to that question**, and the same arc
        `park.fence_verdict` compared against the fence when it decided
        whether this ball was a home run. There used to be a second, and it
        was the one that got drawn: a per-shape peak in *pixels* (`HR_PEAK_H
        = 200`, a quality lerp over `FLY_HIT_PEAK_RANGE`, `random.uniform`
        over `LINER_PEAK_RANGE` / `POPUP_PEAK_RANGE`) rendered as `peak *
        sin(pi * phase)`, tied to neither the launch angle nor the carry.

        That was not merely redundant. **The catch gate reads how high the
        ball is**, so whether a fielder could take a line drive in flight was
        decided by `random.uniform(25, 40)`; and one frame later, after the
        landing, the identical expression read a genuinely physical height,
        because `_init_ball_on_ground` converts `ground_roll`'s `hop.height_ft`.
        The same number meant two different things either side of the grass.

        `HR_PEAK_H` was `HR_DURATION_MS`'s twin one axis over — the home run
        came off its scripted 5000 ms clock for exactly this reason and kept a
        scripted arc. A 420 ft home run at 27 degrees really does peak at about
        54 ft, which is 59 px, not 200.

        Parameterised on **path fraction times carry** rather than on the
        radial ground distance, which is what lets one expression cover every
        case with no branch. A fair airborne ball has `_hit_end` at the carry,
        so the two are the same number and the height reaches exactly 0 at the
        landing. It sidesteps `batted_ball_path`'s curve, where arc length and
        radius differ. And a flight truncated by something other than the
        ground — a wall ball cut off at the fence, a foul pop clamped onto the
        visible apron by `_setup_foul` — keeps its real apex instead of having
        it compressed onto the shortened draw. That last one is what keeps a
        foul pop-up readable: 65-125 px across the whole 55-85 degree band,
        because a steeper launch buys less carry.

        The GROUNDER is the exception and is deliberately left alone: its
        in-flight hops are still `GROUNDER_BOUNCE_PROFILE`, stated in pixels,
        and are the last px-unit height model in this file.
        """
        return ball_flight.height_at_distance_ft(
            self.launch_deg, self._carry_ft,
            max(0.0, min(1.0, progress)) * self._carry_ft)

    def _flight_lift_px(self, progress):
        """`_flight_height_ft` in drawn pixels — the one seam it crosses."""
        return (max(0.0, self._flight_height_ft(progress)) * FT_TO_PX_Y
                * self._fence_lift_scale)

    def _fence_lift_correction(self):
        """The drawn ball has a radius; the fence's rim is a line.

        `park.fence_verdict` has already put this ball on one side of that
        rim, off its physical height at the fence. What it cannot know is that
        the ball is drawn as 3 px of radius on a 13.2 px face — so a home run
        clearing by inches draws its *bottom* edge under the rim, and a ball
        off the wall arriving 11 ft up draws its *top* edge over it. The
        picture contradicting a verdict that is correct.

        One scale on the whole arc, solved at the fence, so the arc keeps
        its shape. It is 1.0 unless the ball arrives within about a ball's
        radius of the rim, which is the only place either bound can bite.

        It replaced two solves against the *sine*: `_home_run_peak_floor`,
        which raised the peak, and `_wall_impact_landing_phase`, which moved
        where the arc came down. Both existed because the drawn arc and the
        physical trajectory were unrelated, so how high the ball was at the
        fence was whatever the arc happened to give — measured over 162 wall
        balls, 54% were drawn *above* the rim as they struck it. Neither is
        needed against an arc whose height at the fence is the verdict's
        own number, and neither has to wait for `_flight_end_speed_ratio`:
        a sine's height at the fence depended on *when* the ball got there,
        and an arc in the path does not.
        """
        home_run = self.outcome == "HOME RUN"
        if not home_run and not self._is_wall_candidate:
            return 1.0
        s = self._path_fraction_at_wall(1.0 if home_run
                                        else BALL_WALL_LIMIT_NORM)
        if s is None:
            return 1.0
        if home_run:
            # A frame past the crossing, not the crossing: see
            # HR_RIM_CLEARANCE_FT. The wall ball needs no such margin — its
            # bound is a *maximum*, and a descending ball is only lower on
            # the frame after.
            s = min(1.0, s + HR_RIM_CLEARANCE_FT / max(1e-6, self._carry_ft))
        lift = max(0.0, self._flight_height_ft(s)) * FT_TO_PX_Y
        if lift <= 1e-6:
            return 1.0
        if home_run:
            return max(1.0, HR_FENCE_MIN_LIFT_PX / lift)
        return min(1.0, WALL_IMPACT_MAX_LIFT_PX / lift)

    def _wall_impact_lift_px(self):
        """How far up the drawn face this ball strikes the fence.

        The ball's physical height at the fence — the number
        `park.fence_verdict` compared with the fence's height to call it off
        the wall — drawn at the scale every other height in this file is drawn
        at, and held under the rim so no ball off the wall is ever drawn over
        it. The verdict's own bearing, not the curved path's, so this is the
        verdict's number and not a second one.

        It used to reach that height by its own call to `carry_distance_ft`
        and `height_at_distance_ft`; it is `_flight_height_ft` now, because
        this is a question about the arc and the arc is that function.
        """
        wall_ft = park.wall_distance_ft(_fair_field_angle(self.spray_field_rad))
        lift_px = max(0.0, self._flight_height_ft(
            wall_ft / self._carry_ft)) * FT_TO_PX_Y
        return min(lift_px, WALL_IMPACT_MAX_LIFT_PX)

    def _fielded_ft(self):
        """Where the ball was actually gloved, in feet from home.

        Deliberately *not* `_ball`: on a grounder the throw sub-animation
        walks `_ball` over to first base, so by the time the play resolves
        `_ball` reads ~90 ft on every single one of them regardless of
        where it was fielded.
        """
        pos = self._inflight_catch_pos or self._ball
        return math.hypot(*_to_field_ft(pos))

    def _fts_to_px_ms(self, speed_fts):
        """A real ft/s onto the animated clock, along the ball's bearing.

        Direction-dependent for the same reason fielder speed is: the
        projection is anisotropic, so one scalar px/ms would be two
        different real speeds depending on which way the ball went.
        """
        return speed_fts * self._ball_px_per_ft / (1000.0 * self.time_scale)

    def _px_ms_to_fts(self, speed_px_ms):
        """Inverse of `_fts_to_px_ms` — the ball's live speed in real ft/s,
        which is the unit `ground_roll` reasons in."""
        if self._ball_px_per_ft <= 1e-9:
            return 0.0
        return speed_px_ms * 1000.0 * self.time_scale / self._ball_px_per_ft

    def _end_hopping(self):
        """Drop the rest of the hop schedule — the ball is rolling now.

        Both callers are wall contacts, where the wall has absorbed the
        vertical component. `_ground_path` has to be replaced as well as
        the animated schedule, because `_predict_ball_stop` reads its hops
        to work out how much travel is left; leaving them there would aim
        the chasing fielder at a hop the ball is no longer going to take.
        """
        self._bounces = []
        self._bounces_end_ms = 0.0
        self._bounces_completed = 0
        self._wall_drop = None
        if self._ground_path is not None:
            self._ground_path = ground_roll.GroundPath(
                speed_fts=0.0, hops=(), final_retention=1.0,
                grass_decel_ft_s2=self._ground_path.grass_decel_ft_s2)

    def _begin_wall_drop(self, height_px, start_ms=0.0):
        """Let a ball that struck the fence fall down the face.

        `start_ms` is when it struck, on the since-landing clock: 0 for a
        ball off the wall on the fly, which lands by striking it, and the
        moment of contact for one that landed short and hopped into it. The
        second used to have its hop cut to the grass in the frame it
        reached the wall — a median 2.3 px, up to 5.7, straight down.

        It hits the wall several feet up (bounded by
        WALL_IMPACT_MAX_LIFT_PX) and has to get to the grass. Planting
        it there in the same frame is a jump downward at the exact moment
        the viewer is watching the carom — the last of the reported
        abruptness, and the part that survives even once the ball is no
        longer being drawn over the fence. It falls the way a dropped ball
        falls, free fall from rest over `sqrt(2h/g)`, while the rebound
        carries it back out into the field. That is what a carom looks
        like.

        Vertical only. The horizontal is already the rebound
        `_maybe_trigger_in_flight_wall_impact` set, and `_bounces_end_ms`
        is set to the fall so `_integrate_ball`'s existing airborne gate
        suspends friction for exactly as long as the ball is off the
        ground — the module's rule that grass only brakes a ball that is
        touching it. `_end_hopping` has already emptied the hop schedule,
        so the single contact that gate releases carries a retention of
        1.0 and changes nothing.
        """
        height_ft = max(0.0, height_px) / FT_TO_PX_Y
        if height_ft <= 1e-6:
            return
        fall_ms = self._anim_ms(math.sqrt(2.0 * height_ft / ball_flight.G_FT_S2))
        self._wall_drop = (height_px, fall_ms)
        self._wall_drop_start_ms = start_ms
        self._bounces_end_ms = start_ms + fall_ms

    def _hops_completed(self, tau_ms):
        """Ground contacts already made at `tau_ms` since landing."""
        n = 0
        for t_start, t_dur, _h, _r in self._bounces:
            if tau_ms >= t_start + t_dur:
                n += 1
            else:
                break
        return n

    def _predict_ball_stop(self):
        """Predicted resting point of the ball, hops included.

        Delegates the distance to `ground_roll.remaining_distance_ft`,
        which walks the rest of the hop schedule before applying the
        rolling solution — a ball two feet off the ground is not
        decelerating, so the naive v²/2a used to under-predict by most of
        the remaining travel and parked the chasing outfielder well short
        of where the ball was actually going. Clamped inside the
        elliptical wall so a long chase target doesn't sit in geometry the
        fielder can't reach.

        Used as the chaser's target instead of the live ball position —
        running straight to where the ball will come to rest reaches the
        play faster than tracking the live ball through a pursuit curve
        (which is what produced the "OF trails the ball across the
        screen and never catches up" look). Wall caroms aren't modeled
        in the prediction; if the ball hits a wall the velocity flips
        and the next frame's prediction snaps to the new direction,
        which the smooth fielder speed-ramp handles naturally.

        Before the ball lands (or once it's stopped), falls back to the
        current ball position so callers can use this unconditionally.
        """
        if self._ball_pos is None or self._ball_v is None:
            return self._ball
        vx, vy = self._ball_v
        speed = math.hypot(vx, vy)
        if speed < 1e-4:
            return (self._ball_pos[0], self._ball_pos[1])
        stop_ft = ground_roll.remaining_distance_ft(
            self._ground_path, self._px_ms_to_fts(speed),
            min(self._bounces_completed, len(self._ground_path.hops)))
        stop_px = stop_ft * self._ball_px_per_ft
        px = self._ball_pos[0] + vx / speed * stop_px
        py = self._ball_pos[1] + vy / speed * stop_px
        return _clamp_inside_wall((px, py), BALL_WALL_MARGIN_PX)

    def _current_bounce_lift(self, tau_ms):
        """Visual lift (px above ground) at time `tau_ms` since landing,
        looked up from the precomputed hop schedule. Each entry is a real
        projectile arc whose height and air-time both come from the same
        rebound speed. After the last hop, the ball is rolling on the
        ground and lift is 0.
        """
        if self._wall_drop is not None:
            height_px, fall_ms = self._wall_drop
            since_ms = max(0.0, tau_ms - self._wall_drop_start_ms)
            if since_ms >= fall_ms:
                return 0.0
            # Free fall from rest: h − ½gt², with T² = 2h/g.
            return height_px * (1.0 - (since_ms / fall_ms) ** 2)
        if tau_ms >= self._bounces_end_ms:
            return 0.0
        for t_start, t_dur, h, _r in self._bounces:
            if t_start <= tau_ms < t_start + t_dur:
                phase = (tau_ms - t_start) / t_dur
                return h * math.sin(math.pi * phase)
        return 0.0

    def _integrate_ball(self, pos, vel, completed, tau_ms, dt_ms):
        """One step of the ball's ground physics, wall excluded.

        Returns fresh `(pos, vel, completed)` rather than mutating, which
        is what lets `_forecast_ball` run the same physics forward off the
        live state without touching it. The wall stays in
        `_step_ball_on_ground`: a forecast that caroms would have the
        chasing fielder reacting to a bounce that has not happened yet.
        """
        vel = [vel[0], vel[1]]

        # Ground contacts crossed by this step. There is one impact per hop
        # plus the one that ends the hopping, hence `final_retention`.
        crossed = self._hops_completed(tau_ms)
        if tau_ms >= self._bounces_end_ms:
            crossed = len(self._bounces) + 1
        while completed < crossed:
            if completed < len(self._bounces):
                retention = self._bounces[completed][3]
            else:
                retention = self._ground_path.final_retention
            vel[0] *= retention
            vel[1] *= retention
            completed += 1

        airborne = tau_ms < self._bounces_end_ms
        speed = math.hypot(vel[0], vel[1])
        if speed > 0 and not airborne:
            # Grass plus air drag, evaluated at the live speed — the drag
            # term is quadratic, so it cannot be folded into a constant.
            decel_fts2 = ground_roll.roll_decel_ft_s2(
                self._px_ms_to_fts(speed), self._ground_path.grass_decel_ft_s2)
            decel_px_ms2 = (self._fts_to_px_ms(decel_fts2)
                            / (1000.0 * self.time_scale))
            new_speed = max(0.0, speed - decel_px_ms2 * dt_ms)
            if new_speed == 0.0:
                vel[0] = 0.0
                vel[1] = 0.0
            else:
                s = new_speed / speed
                vel[0] *= s
                vel[1] *= s
        return ([pos[0] + vel[0] * dt_ms, pos[1] + vel[1] * dt_ms],
                vel, completed)

    def _forecast_ball(self, tau_ms):
        """Where the live ball will be from here on, as `(dt_ms, (x, y))`
        samples on the animated clock. Cached per frame.

        This is what lets a fielder *charge*. Aiming the chase at the
        ball's resting point is right for a ball rolling away into the gap
        and exactly wrong for one coming at you: an outfielder standing at
        300 ft with a line drive landing at 220 ft would turn and retreat
        to its predicted stop at 390 ft while the ball rolled underneath
        them, and the ball reached the wall — which forces a double. That
        alone took doubles to 69% of hits. A ball dying in front of a
        fielder is a fielder charging, the most ordinary play in baseball,
        and it is the same argument `_path_intercept` makes for the
        in-flight phase.
        """
        if self._forecast_at_ms == tau_ms and self._forecast is not None:
            return self._forecast
        samples = []
        if self._ball_pos is not None and self._ball_v is not None:
            pos, vel = list(self._ball_pos), list(self._ball_v)
            completed = self._bounces_completed
            t = tau_ms
            for _ in range(FORECAST_MAX_STEPS):
                if math.hypot(*vel) < 1e-5:
                    break
                t += FORECAST_STEP_MS
                pos, vel, completed = self._integrate_ball(
                    pos, vel, completed, t, FORECAST_STEP_MS)
                samples.append((t - tau_ms,
                                _clamp_inside_wall(pos, BALL_WALL_MARGIN_PX)))
        self._forecast = samples
        self._forecast_at_ms = tau_ms
        return samples

    def _chase_target(self, fielder, tau_ms):
        """Where a chasing fielder should run: the first point on the
        ball's remaining path they can actually get to.

        Falls back to the predicted resting point when they cannot beat the
        ball anywhere — which is the honest answer for a ball already past
        them, and the only case the old unconditional `_predict_ball_stop`
        was right about.
        """
        for dt_ms, point in self._forecast_ball(tau_ms):
            if self._travel_ms(fielder, fielder.pos, point) <= dt_ms:
                return point
        return self._predict_ball_stop()

    def _step_ball_on_ground(self, dt_ms, tau_ms):
        """Integrate the ball forward one frame.

        Three things act on it, and only ever one at a time:

        * **A ground contact** takes a fraction of the horizontal speed.
          Fires once as `tau_ms` crosses each hop boundary, with the
          fraction `ground_roll` computed for that specific impact — the
          first one is by far the largest, and how large depends on the
          descent angle.
        * **Friction**, but *only while the ball is on the ground*. It used
          to run through the hops as well, which braked the ball while it
          was several feet in the air and is most of why it died so fast.
        * **The wall**: reflect the velocity component along the ellipse's
          outward normal (not the radial direction — the two only coincide
          for a circle), with restitution < 1 so a hard double caroms back
          toward the chasing fielder with reduced speed.
        """
        if dt_ms <= 0:
            return
        (self._ball_pos, self._ball_v,
         self._bounces_completed) = self._integrate_ball(
            self._ball_pos, self._ball_v, self._bounces_completed,
            tau_ms, dt_ms)

        # Wall containment for the elliptical wall. Normalized ellipse
        # distance is √((dx/a)² + (dy/b)²); =1 on the wall, <1 inside.
        dx = self._ball_pos[0] - HOME[0]
        dy_pyg = self._ball_pos[1] - HOME[1]      # pygame y (down +)
        dy_math = -dy_pyg                          # math y (up +)
        a = WALL_SEMI_X
        b = WALL_SEMI_Y
        ellipse_d = math.hypot(dx / a, dy_math / b)
        if ellipse_d <= 0:
            return
        # Shared with `_point_outside_wall`, which is the test for whether
        # the wall is hiding the ball from the camera — the line the ball
        # is held at and the line past which it is out of the park have to
        # be the same line.
        limit = BALL_WALL_LIMIT_NORM
        if ellipse_d > limit:
            # Outward normal at this point is the ellipse-equation gradient
            # ∝ (dx/a², dy_math/b²); normalize, then flip y for pygame.
            nx_m = dx / (a * a)
            ny_m = dy_math / (b * b)
            nm = math.hypot(nx_m, ny_m)
            if nm > 0:
                nx_m /= nm
                ny_m /= nm
            nx_p = nx_m
            ny_p = -ny_m
            v_outward = self._ball_v[0] * nx_p + self._ball_v[1] * ny_p
            if v_outward > 0:
                # Record the impact for HIT classification — any ball that
                # reaches the wall is at minimum a double regardless of how
                # the carom lands.
                self._wall_hit = True
                k = (1.0 + WALL_BOUNCE_RESTITUTION) * v_outward
                self._ball_v[0] -= k * nx_p
                self._ball_v[1] -= k * ny_p
                # Wall absorbs the vertical bounce energy. A hard liner
                # that lands just inside LANDING_WALL_MARGIN_PX and rolls
                # to the wall before its hop schedule is exhausted would
                # otherwise keep pogoing in place at the wall as the
                # remaining hops play out — same visual bug as the
                # in-flight wall impact. Truncate the schedule on contact
                # so the rebounded ball just rolls — once it is down: a
                # ball that reaches the fence mid-hop falls down the face
                # from wherever the hop had it, exactly as one that
                # struck it on the fly does.
                lift_px = self._current_bounce_lift(tau_ms)
                self._end_hopping()
                self._begin_wall_drop(lift_px, start_ms=tau_ms)
            # Pull ball back inside: scale toward home along the radial line
            # in ellipse-normalized space (linear in pygame coords too).
            s = limit / ellipse_d
            self._ball_pos[0] = HOME[0] + dx * s
            self._ball_pos[1] = HOME[1] + dy_pyg * s

    def _maybe_trigger_in_flight_wall_impact(self):
        """Check whether the ball's shadow has reached the fence (the line a
        live ball is held at) during flight. If yes, fire the wall-impact transition:
        plant the ball at the wall edge, kill most of its velocity (and
        flip inward so it rebounds toward the fielder rather than
        continuing radially outward), set self._wall_hit so the
        classifier upgrades the outcome, and truncate self.duration_ms so
        the next frame's in_flight check is false and ball-on-ground
        physics takes over.

        Only called for wall-candidate hits. The hit-end was aimed past
        the wall in _setup_hit; this function is what actually stops the
        ball when it strikes the wall, instead of letting the arc
        continue all the way to its (past-the-wall) landing point.
        """
        sx = self._ball_shadow[0]
        sy = self._ball_shadow[1]
        dx = sx - HOME[0]
        dy_math = HOME[1] - sy   # math convention (+y outward)
        if dx == 0 and dy_math == 0:
            return
        # Fires on the line the impact point is placed on, not on the fence
        # behind it. Triggered at the fence, the ball was pulled back in to
        # that line on the frame it struck — a visible jump toward the camera
        # at the one moment the viewer is watching, which was 8-11 px when the
        # line sat 8 px in. Now the only correction is the part of one frame's
        # travel that overshot it.
        if math.hypot(dx / WALL_SEMI_X, dy_math / WALL_SEMI_Y) < BALL_WALL_LIMIT_NORM:
            return
        angle = math.atan2(dy_math, dx)
        wall_r = _wall_r_at(angle)

        # How far up the face the ball hit. Bounded by
        # WALL_IMPACT_MAX_LIFT_PX, and read off the frame rather than
        # re-derived, so the drop below starts from exactly where the ball
        # was last drawn.
        impact_lift_px = max(0.0, self._ball_shadow[1] - self._ball[1])

        # Impact point: the wall edge along this angle, pulled in to the
        # line a live ball is held at so the ball renders touching the face
        # rather than embedded in it.
        #
        # That line is BALL_WALL_LIMIT_NORM, in normalized-ellipse units.
        # This used to subtract BALL_WALL_MARGIN_PX from the *radius*,
        # which is the same line only at dead centre field: the ellipse's
        # radius runs 440–611 px, so 8 px off it is a smaller normalized
        # bite than 8 px off the 440 the constant normalizes against, and
        # the impact point therefore landed *outside* the boundary at
        # every other angle. `_point_outside_wall` then called it out of
        # the park and `_ball_behind_wall` hid the ball on the very frame
        # it struck the wall, on every carom — which is the other half of
        # "it clips and abruptly appears back in play".
        impact_r = wall_r * BALL_WALL_LIMIT_NORM
        impact_x = HOME[0] + impact_r * math.cos(angle)
        impact_y = HOME[1] - impact_r * math.sin(angle)
        self._hit_end = (impact_x, impact_y)

        # Initialize the on-ground physics at the ball's landing speed,
        # then scale by the wall-impact restitution and flip inward. The
        # inward flip is what makes the carom rebound back toward the
        # field; without it, rolling friction takes the ball outward right
        # back into the rolling-phase wall-containment code, which
        # double-applies the reflection and reads as jittery.
        self._init_ball_on_ground()
        self._ball_v[0] = -self._ball_v[0] * WALL_HIT_FLIGHT_RESTITUTION
        self._ball_v[1] = -self._ball_v[1] * WALL_HIT_FLIGHT_RESTITUTION

        # The wall absorbs the vertical bounce energy on impact — in real
        # video the ball drops down the face and rolls back, it does not
        # pogo at the foot of the wall. _init_ball_on_ground built a fresh
        # hop schedule for a ball landing on grass, which combined with the
        # heavily-damped rebound velocity produced the "ball clips up and
        # down at the wall then settles dead" bug. Clearing the schedule
        # lets the ball roll back cleanly from the impact point.
        self._end_hopping()
        # ...but it does still have to *come down*. Must follow
        # `_end_hopping`, which clears this along with the hops.
        self._begin_wall_drop(impact_lift_px)

        self._wall_hit = True
        self._wall_hit_in_flight = True

        # Render ball at the wall this frame too (otherwise the impact
        # frame briefly shows the ball past the wall before the next
        # frame snaps it back). The shadow is at the foot of the fence;
        # the ball is still up the face, where it just hit.
        self._ball_shadow = (impact_x, impact_y)
        self._ball = (impact_x, impact_y - impact_lift_px)

        # End the flight phase now. Next frame's `in_flight` check is
        # `elapsed <= self.duration_ms`; setting duration_ms to the
        # current elapsed makes that false, and the elif branch picks
        # up with self._ball_pos already set (skipping re-init).
        self.duration_ms = self._elapsed

    # ---- In-flight intercept --------------------------------------------

    def _check_in_flight_intercept(self):
        """Per-frame check: has any eligible fielder reached the ball
        before it lands? Catch fires when (1) the fielder has read the
        ball (past their see-react delay), (2) the ball's *ground
        projection* (shadow) comes within INTERCEPT_REACH_PX of their
        body, and (3) the ball is within `GLOVE_REACH_FT` of the grass — a
        ball higher than the glove is over the fielder and goes through.

        **(3) is asked in feet, of the flight model**, not of the drawn
        pixels. It used to read `_ball_shadow[1] - _ball[1]` against
        `INTERCEPT_MAX_LIFT_PX`, and the drawn lift was a per-shape pixel
        peak with no tie to the launch angle or the carry — so whether a
        fielder could catch a line drive in flight came out of
        `random.uniform(25, 40)`. A decision must not read the picture.

        The shadow-based lateral check decouples "where the ball is on
        the field" from "how high above the ground the ball is", so a
        chest-high liner over the mound no longer registers as a catch
        purely because the rendered ball (lift applied) overlapped the
        pitcher's body in screen space.

        The reaction-delay gate stops the related "ball flies over the
        pitcher and is caught while the sprite hasn't moved" bug:
        pitchers carry a 900 ms follow-through bias on top of the base
        200–400 ms see-react delay (ROLE_REACTION_BIAS_S), so they're
        frozen at the mound for the first ~1.1–1.3 s after contact. A
        liner up the middle reaches the mound in ~400–600 ms, and
        without this gate the stationary pitcher snared anything whose
        shadow happened to pass through them with lift under 25 px —
        even though in real baseball the pitcher hasn't raised their
        glove yet. Now a fielder must have at least read the ball
        before they can intercept; the moving-still-recovering pitcher
        is allowed to take true comebackers (which arrive after their
        reaction window) but not zip-by liners.

        Eligibility (see _eligible_intercept_pool) restricts grounders
        to IFs + pitcher, so a hot one-hopper doesn't get magically
        snagged by the LF as it bounces by — and drops the pitcher
        outright on plays where they lost the clean-fielding roll, so
        hard-hit balls up the middle go through the box.

        Returns True if a catch fired this frame, False otherwise — the
        caller uses this to short-circuit the rest of _update_hit's
        in-flight code (which would otherwise overwrite the targets
        _trigger_in_flight_intercept just set on the fielders).
        """
        bx, by = self._ball
        sx, sy = self._ball_shadow
        if self.shape == "GROUNDER":
            # The one shape whose height is still drawn rather than modelled:
            # `GROUNDER_BOUNCE_PROFILE` states its hops in pixels, so the
            # drawn lift is the only height a grounder has. Left exactly as
            # it was, which is what keeps ground-ball outcomes identical
            # across this change.
            if max(0.0, sy - by) > INTERCEPT_MAX_LIFT_PX:
                return False
        elif self._flight_height_ft(
                self._current_flight_progress) > GLOVE_REACH_FT:
            return False
        for role in self._eligible_intercept_pool():
            # Whoever is covering first is running to receive a throw, not
            # making a play on the ball. Their route to the bag crosses
            # the flight path of anything hit at the 1B, so without this
            # the pitcher on a 3-1 sprinted through the ball and fielded
            # it himself on ~40% of those, and the 1B — the fielder it was
            # hit to — turned around and covered the bag instead.
            if role == self._cover_role:
                continue
            # Both middle infielders break on a ball through the middle,
            # but only one is making the play — the other is converging
            # in support. Whoever was picked as the primary is the one
            # who calls for it; the other cannot convert a catch just by
            # arriving. This is not a new restriction so much as an
            # explicit one: before they chased, the non-primary middle
            # infielder leaned 5–23 px off their home and was never near
            # enough for the proximity test to fire. Freeing their legs
            # without this handed them balls in the hole that used to be
            # hits (+3.4 pp of grounders, +5.3 pp of liners became outs).
            if self._chases_in_flight(role) and role != self._primary_role:
                continue
            f = self.fielders[role]
            if self._elapsed < f.reaction_delay_ms:
                continue
            # Reach cap, enforced on the *ball* rather than implied by
            # where the fielder is standing. This used to be free: a
            # capped fielder's target was clamped, so their body could
            # never get near an out-of-range ball and no catch could
            # fire. Middle infielders now chase well past their reach
            # (INFIELD_CHASE_RANGE_PX), which would otherwise hand them
            # every ball they run down — the exact "2B runs down
            # everything over the bag" outcome the cap exists to
            # prevent. Their legs got longer; their glove did not.
            if self._range_ft(f, (sx, sy)) > self._max_intercept_dist(f):
                continue
            if math.hypot(sx - f.pos[0], sy - f.pos[1]) < INTERCEPT_REACH_PX:
                # Reaching the ball is no longer the same as fielding it.
                # Rolled here rather than at setup — which is how the
                # pitcher's clean-fielding roll works — so the fielder is
                # seen breaking for the ball and failing, instead of never
                # routing to it at all.
                kind = self._roll_misplay(f, in_air=(self.shape != "GROUNDER"))
                if kind == "THROUGH":
                    self._trigger_through(role)
                elif kind == "MUFF":
                    self._trigger_muff(role)
                else:
                    self._trigger_in_flight_intercept(role, (bx, by))
                return True
        return False

    def _resolve_ground_ball(self, catcher, unassisted, cover_role=None):
        """Sample the physical inputs once; the bag schedule settles the race.

        The glove timestamp is the actual contact-to-fielding duration.
        Release variation and bobbles belong in this timeline, never in a
        separate safe/out roll. Coverage and carry motion are finalized by
        `_begin_infield_play` before the result is assigned.
        """
        catch_ft, ball_distance_ft, ranging_ft, is_charging = self._play_geometry(catcher)
        if unassisted:
            throw_fts = catcher.base_max_speed
        elif catcher.role == "1B" and cover_role == "P":
            throw_fts = min(self.defense.throw_fts, infield_timing.FIRST_BASE_SOFT_TOSS_FTS)
        else:
            throw_fts = self.defense.throw_fts
        secured_s = (self._secured_at_ms / (1000.0 * self.time_scale)
                     if self._secured_at_ms is not None else None)
        return infield_timing.resolve_infield_play(
            ev_mph=self.exit_velocity_mph,
            fielder_xy_ft=catch_ft,
            ball_distance_ft=ball_distance_ft,
            ball_to_glove_s=secured_s,
            ranging_ft=ranging_ft,
            is_charging=is_charging,
            handedness=self._runner_handedness,
            sprint_fts=self._runner_sprint_fts(),
            difficulty_offset_s=self._runner_difficulty_offset_s,
            effective_throw_fts=throw_fts,
            defense=self.defense,
            misplay_s=self._misplay_s,
            rng=random,
        )

    def _base_approach(self, fielder, start_s, initial_fraction=None):
        return runner_motion.BaseApproach(
            _to_field_ft(fielder.pos), infield_timing.FIRST_BASE_FT, start_s,
            fielder.base_max_speed, fielder.accel_time_s,
            fielder.current_speed_frac if initial_fraction is None else initial_fraction)

    def _begin_infield_play(self, catcher_role):
        """Schedule possession, bag contact and the runner on one real clock.

        Both a pre-landing grounder and a pickup use this path. Analytic
        approaches own cover/carry motion from here, so the arrival used by
        the verdict is exactly the arrival the renderer and replay show.
        """
        catcher = self.fielders[catcher_role]
        self.extra_base_margin_s = None  # a forecast is not a played extra-base race
        now_s = self._elapsed / (1000.0 * self.time_scale)
        self._return_idle_leads(now_s)  # before anything reads an arrival
        self._circuits["B"].run_through_first = self.shape == "GROUNDER"
        self._advance_forced_runners(now_s)
        self._fielded_at_ms = self._elapsed
        self._go_first_base_pos = FIRST_BASE_BAG_POS
        cover_role, _ = self._route_first_base_cover(catcher_role)
        cover = self.fielders.get(cover_role)
        cover_path = None if cover is None else self._base_approach(
            cover, max(now_s, cover.break_delay_s))
        # Plant and turn toward the bag. A bobble delays the start, not the
        # defender's speed. The clean alternative uses the same approach.
        carry_path = self._base_approach(catcher, now_s + self._misplay_s,
                                         initial_fraction=0.0)
        unassisted = cover_path is None or carry_path.arrival_s <= cover_path.arrival_s
        timing = self._resolve_ground_ball(catcher, unassisted, cover_role)
        pickup_timing = timing
        self._post_fielding = True
        self._go_throw_origin = tuple(catcher.pos)
        if unassisted:
            self._base_approaches = {catcher_role: carry_path}
            catcher.target = FIRST_BASE_BAG_POS
            catcher.max_speed = catcher.base_max_speed
            self._go_throw_start_ms = self._go_throw_arrive_ms = None
            self._go_throw_ms = 0.0
            timing = infield_timing.schedule_first_base(
                timing, self.runner_first_s, carry_s=carry_path.duration_s)
            if cover is not None:
                cover.target = cover.home_pos
                cover.decel_radius_px = FIELDER_DECEL_RADIUS_PX
                self._lean_excluded.discard(cover_role)
            self._cover_role = None
        else:
            self._base_approaches = {cover_role: cover_path}
            # Stay at the fielding point during transfer and release; a
            # moving origin must not bend the already-released throw.
            catcher.target = tuple(catcher.pos)
            throw_fts = self.defense.throw_fts
            if catcher_role == "1B" and cover_role == "P":
                throw_fts = min(throw_fts, infield_timing.FIRST_BASE_SOFT_TOSS_FTS)
            flight_s = math.dist(_to_field_ft(catcher.pos), infield_timing.FIRST_BASE_FT) / throw_fts
            timing = infield_timing.schedule_first_base(
                timing, self.runner_first_s, cover_at_s=cover_path.arrival_s,
                throw_flight_s=flight_s)
            self._go_throw_ms = self._anim_ms(timing.throw_flight_s)
            self._go_throw_start_ms = self._anim_ms(timing.ball_to_glove_s + timing.release_s)
            self._go_throw_arrive_ms = self._anim_ms(timing.defense_s)
        if self.shape == "GROUNDER" and self._try_force_turn(catcher_role, pickup_timing, timing):
            return timing
        self.play_timing = timing
        verdict = infield_timing.timed_verdict(timing)
        self._first_base_retired = verdict == "OUT"
        if verdict == "ERROR":
            self._charge_error(self._misplay_role or catcher_role, "GROUNDOUT")
            self.error_bases = 1
            self.classified_outcome = "REACHED ON ERROR"
        else:
            self.classified_outcome = "GROUNDOUT" if verdict == "OUT" else "SINGLE"
        self._first_base_call_s = max(now_s, min(timing.runner_s, timing.defense_s))
        # Show both arrivals, including the late throw on an infield hit and
        # the runner running through first after an out, before the banner.
        self._go_done_ms = self._anim_ms(max(timing.defense_s, timing.runner_s) + GO_CATCH_HOLD_S)
        if len(self._circuits) > 1 or self.baserunning.mode == "manual":
            retired = timing.defense_s if verdict == "OUT" else None
            touches = () if retired is not None else ((1, timing.runner_s),)
            movements = [RunnerMovement("B", 0, None if retired is not None else 1, touches, retired)]
            through = timing.defense_s if retired is not None and self._two_outs else math.inf
            if through != math.inf:
                self._inning_end_s = through
            for rid, route in self._circuits.items():
                if rid != "B":
                    movements.append(RunnerMovement(rid, route.start_base,
                        route.base_at(through) if through != math.inf else route.target_base,
                        route.touches(through)))
            self.running_result = RunningResult(self.classified_outcome,
                1 if verdict == "HIT" else 0, tuple(movements),
                error_out=self.error_out, error_bases=self.error_bases if self.is_error else 0)
            if through == math.inf:
                self._go_done_ms = max(self._go_done_ms, self._anim_ms(
                    max(r.arrival_s for r in self._circuits.values()) + GO_CATCH_HOLD_S))
        return timing

    def _force_base(self, rid, now_s):
        caught = self._secured_in_flight and self.shape != "GROUNDER" and not self.is_error
        # A fly ball in the air has forced nobody yet: a runner may go back
        # to his base, and the force takes hold if it lands or is dropped.
        if caught or self._ball_airborne():
            return None
        return force_play.forced_base(rid, self._circuits, now_s)

    def _ball_airborne(self):
        """A fair fly ball that has not yet landed, been caught or been dropped."""
        return (self.shape != "GROUNDER" and self.outcome in ("IN_PLAY", outcomes.HOME_RUN)
                and self._ball_pos is None and not self._secured and self._hr_confirmed_s is None)

    def _read_the_drop(self, now_s):
        """Note the moment a fair ball in the air can no longer be caught.

        This is what a runner holding his lead watches for. On a line drive
        into the outfield he cannot wait for the bounce, because it lands
        two seconds out and a quick pickup then forces him at second.

        It is asked of the catch check's own conditions: the same fielders,
        range caps and glove height. Each fielder is credited with going
        straight at the ball at top speed from where he stands, with no
        acceleration and with the catch's grace, so the read only errs
        toward "still catchable" and a runner waits rather than guess.
        Latched: once nobody can get there, nobody will.
        """
        if (self._drop_read_s is not None or self.outcome != "IN_PLAY" or self._two_outs
                or not self._ball_airborne() or len(self._circuits) < 2):
            return
        progress = self._flight_path_fraction(min(1.0, self._elapsed / max(1e-9, self.duration_ms)))
        reach_ft = INTERCEPT_REACH_PX / FT_TO_PX_Y  # the deeper axis: the generous reading
        grace_ms = self._anim_ms(INTERCEPT_GRACE_S)
        fielders = [self.fielders[role] for role in self._eligible_intercept_pool()
                    if role != self._cover_role
                    and not (self._chases_in_flight(role) and role != self._primary_role)]
        samples = 40
        for i in range(samples + 1):
            p = progress + (1.0 - progress) * i / samples
            if self._flight_height_ft(p) > GLOVE_REACH_FT:
                continue
            point = self._flight_ground_point(p)
            ball_ms = self._flight_time_fraction(p) * self.duration_ms
            for f in fielders:
                if self._range_ft(f, point) > self._max_intercept_dist(f):
                    continue
                run_ft = max(0.0, _ft_dist(point[0] - f.pos[0], point[1] - f.pos[1]) - reach_ft)
                arrive_ms = (max(self._elapsed, f.reaction_delay_ms)
                             + self._anim_ms(run_ft / max(0.1, f.base_max_speed)))
                if arrive_ms <= ball_ms + grace_ms:
                    return
        self._drop_read_s = now_s
        self._running_events.append(RunningEvent(now_s, "DROP READ"))

    def _drop_seen(self, now_s):
        """Have the runners seen that the ball in the air will fall in?"""
        return (self._drop_read_s is not None and self._ball_airborne()
                and now_s >= self._drop_read_s + runner_motion.DROP_READ_REACTION_S)

    def _owes_retouch(self, rid, now_s):
        """Is this runner still short of the retouch a catch requires of him?

        After the third out runner motion freezes, but an advantageous
        appeal can still be made. Planned later contacts cannot cure it.
        """
        duty = self._duties.get(rid)
        if duty is None:
            return False
        return tag_up.owes(self._circuits[rid], duty.first_touch_s, now_s,
                           motion_through_s=self._inning_end_s, routes=self._circuits)

    def _retouch_unresolved(self, now_s):
        return any(self._owes_retouch(rid, now_s) and
                   (self._inning_end_s is None or self._appeal_saves_runs(rid)) for rid in self._duties)

    def _runner_movements(self):
        movements = []
        for rid, route in self._circuits.items():
            out_s = route.stopped_at_s
            through = min(out_s if out_s is not None else math.inf,
                          self._inning_end_s if self._inning_end_s is not None else math.inf)
            touches = route.touches(through)
            final = (None if out_s is not None else route.base_at(through)
                     if self._inning_end_s is not None else route.target_base)
            on_throw = tuple(sorted({base for base, _ in touches} & self._on_throw_bases.get(rid, set())))
            movements.append(RunnerMovement(rid, route.start_base, final, touches, out_s, on_throw))
        return movements

    def _observed_retirements(self, movements):
        caught = self._secured_in_flight and self.shape != "GROUNDER"
        return tuple(sorted((self._retirements.get(m.runner_id) or RunnerRetirement(
            m.runner_id, m.out_s, 1 if m.runner_id == "B" else self._circuits[m.runner_id].target_base,
            "catch" if caught and m.runner_id == "B" else "batter_before_first"
            if m.runner_id == "B" and self._first_base_retired else "tag",
            self._primary_role if caught and m.runner_id == "B" else None)
            for m in movements if m.out_s is not None), key=lambda r: r.time_s))

    def _appeal_saves_runs(self, rid):
        """Would this appeal remove a run surviving the outs already made?"""
        movements = self._runner_movements()
        snapshot = RunningResult(self.classified_outcome or self._caught_outcome(), 0, tuple(movements),
                                 retirements=self._observed_retirements(movements))
        start = self._circuits[rid].start_base
        return any(m.start_base <= start and snapshot.counts_run(m, self._outs_before)
                   for m in movements)

    def _note_retouches(self, now_s):
        """Record each retouch once, at the instant the runner reached the bag."""
        now_s = min(now_s, self._inning_end_s) if self._inning_end_s is not None else now_s
        done = {e.runner_id for e in self._running_events if e.label == "RETOUCH"}
        for rid, duty in self._duties.items():
            route = self._circuits[rid]
            back = tag_up.retouch_s(route, duty.first_touch_s, routes=self._circuits)
            if (rid not in done and back is not None and back <= now_s
                    and (route.stopped_at_s is None or back < route.stopped_at_s)):
                self._running_events.append(RunningEvent(back, "RETOUCH", rid, duty.base))

    def _retouch_records(self, through_s):
        records = []
        for rid, duty in sorted(self._duties.items()):
            route = self._circuits[rid]
            back = tag_up.retouch_s(route, duty.first_touch_s, routes=self._circuits)
            retirement = self._retirements.get(rid)
            if retirement is not None and retirement.kind == "appeal":
                resolution, back = "appealed", None
            elif back is not None and back <= through_s and (
                    route.stopped_at_s is None or back < route.stopped_at_s):
                resolution = "retouched"
            else:
                resolution, back = ("pending" if self._inning_end_s is None
                                    and route.stopped_at_s is None else "moot"), None
            records.append(RetouchRecord(rid, duty.base, duty.departed_s, back, resolution))
        return tuple(records)

    def _first_base_held(self):
        """Is the runner from first standing on his bag, or on his way back to it?"""
        runner = self._circuits.get("1")
        return (runner is not None and runner.stopped_at_s is None and runner.target_base == 1
                and (bool(runner.pieces) or runner.lead_ft <= 0))

    def _first_pull_up_s(self):
        """When the batter, still on his first leg, is the spacing short of first."""
        batter = self._circuits.get("B")
        if (batter is None or batter.first is None or batter.pieces or batter.run_through_first
                or batter.first_cutoff_s != math.inf or "1" not in self._circuits):
            return None
        return batter.first.time_short_of_first(runner_motion.RUNNER_SPACING_FT)

    def _give_way_at_first(self, now_s):
        """Keep the batter off first while the runner from first is standing on it.

        With a fly ball in the air that runner may go back to his bag
        (Manual's Retreat), and the bag is his (OBR 5.06(a)(2)): the two
        used to stand on it as one marker. The batter pulls up the runner
        spacing short of it on his line instead, or steps back off it if he
        got there first, and goes on to it once the runner has left: forced
        on a drop, sent, or on a home run, waiting until that runner is the
        spacing past the bag. A catch puts him out where he is.
        """
        batter, runner = self._circuits.get("B"), self._circuits.get("1")
        if (batter is None or batter.first is None or batter.stopped_at_s is not None
                or batter.target_base != 1):
            return
        held = self._first_base_held()
        spacing = runner_motion.RUNNER_SPACING_FT
        if batter.giving_way:
            if not held and (runner is None or runner.stopped_at_s is not None
                             or runner.progress_ft(now_s) >= 90.0 + spacing):
                batter.resume_to(1, now_s)
            return
        pull_up_s = self._first_pull_up_s()
        past_spot = pull_up_s is not None and now_s >= pull_up_s - 1e-9
        on_bag = now_s >= batter.arrival_s and batter.base_at(now_s) >= 1
        if not held or not (past_spot or on_bag):
            return
        line = batter.first
        batter.give_way(line.position_at(line.time_short_of_first(spacing)), now_s)
        self._live_running = True
        self._running_events.append(RunningEvent(now_s, "GIVE WAY", "B", 1))

    def _advance_forced_runners(self, now_s):
        """An uncaught fair ball makes the occupied chain advance, even into an out.

        Risk estimates, manual extra-base limits and a provisional hold are
        for optional running. They cannot leave the batter's required bag
        occupied. Work from the lead runner back, preserving all played motion.
        """
        # A ball read to fall in will force him the moment it lands, so he
        # goes now; the force itself does not take hold until it does.
        seen = self._drop_seen(now_s)
        if (self.outcome != "IN_PLAY" or self._inning_end_s is not None or len(self._circuits) < 2
                or (self.shape != "GROUNDER" and self._ball_pos is None and not self._secured and not seen)):
            return
        for rid, route in sorted(self._circuits.items(), key=lambda pair: pair[1].start_base, reverse=True):
            if rid == "B":
                continue
            required = (force_play.forced_base(rid, self._circuits, now_s) if self._ball_airborne()
                        else self._force_base(rid, now_s))
            if required is None or route.target_base >= required:
                continue
            decision = (rid, route.target_base)
            if self._ball_airborne():
                self._read_sent.add(rid)
            if route.returning:
                route.resume_to(required, now_s)
            else:
                route.commit_next(now_s)
            self._run_decisions.discard(decision)
            self._run_recheck_s.pop(decision, None)
            self._live_running = True
            self._running_events.append(RunningEvent(now_s, "FORCED ADVANCE", rid, required))

    def _try_force_turn(self, holder, pickup, first_timing):
        """Compare the same pickup/transfer at first and second, once."""
        now_s = self._elapsed / (1000*self.time_scale)
        if "1" not in self._circuits or self._force_base("1", now_s) != 2:
            return False
        point = _to_field_ft(self.fielders[holder].pos)
        legs, approaches = self._return_schedule(2, point, now_s, holder=holder,
            transfer_s=pickup.release_s, allow_relay=False, carry_delay_s=self._misplay_s)
        second = return_play.ReturnCandidate("1", 2, self._circuits["1"].arrival_s,
                                            legs, approaches, kind="force")
        first_leg = ThrowLeg(point, BASE_FT[1], now_s, first_timing.defense_s,
                             holder, self._cover_role or holder)
        first = return_play.ReturnCandidate("B", 1, self.runner_first_s,
                                            (first_leg,), self._base_approaches, kind="batter_before_first")
        # Preview the relay from the coverage that will actually have run
        # during the feed, rather than starting the first baseman twice.
        approaches = {**{r: p for r, p in self._base_approaches.items() if r != holder}, **approaches}
        defenders = return_play.project_defenders(self._return_defenders(), approaches, second.arrival_s)
        relay, _ = return_play.schedule_return(1, BASE_FT[2], second.arrival_s, defenders,
            self.defense, holder=legs[-1].receiver,
            transfer_s=infield_play.PIVOT_EXCHANGE_S*self.defense.release_scale, allow_relay=False)
        choice = infield_play.choose_infield(first, second, relay[-1].arrival_s,
            self.runner_first_s, outs=0 if self._unlimited_outs else self._outs_before)
        if choice is first:
            return False
        self._force_turn = self._live_running = True
        self._direct_first_timing = first_timing
        self._hit_defense_s = {base: self._return_schedule(base, point, now_s)[0][-1].arrival_s
                               for base in (2, 3, 4)}
        # The unchosen first-base preview is not a played throw or a call.
        self._go_throw_start_ms = self._go_throw_arrive_ms = None
        self._go_first_base_pos = None
        self._cover_role = None
        # The fielder throwing to second stays planted to release it. A carry
        # to first planned before the turn was chosen would walk him off with
        # the ball while the throw leaves from his pickup spot.
        self._base_approaches.pop(holder, None)
        # Preserve the first baseman's independent coverage during the feed.
        self._replace_return_plan((), legs, approaches, "1", 2, now_s, "FORCE PLAY")
        self._update_return_play(now_s)
        return True

    def _resolve_extra_bases(self):
        """How far a ball that got through the defense is worth.

        A ball an infielder picked up off the ground is not necessarily
        "through" the defense: a grounder or short liner can still be
        thrown to first. Grounders used to skip this race: `_resolve_ground_ball`
        was reachable only from `_trigger_in_flight_intercept`, so a
        grounder that was secured after landing skipped the race entirely
        and became an automatic single.

        That gap was invisible in the aggregate but it removed a specific
        population: the slow roller. A weakly-hit ball dies short of every
        infielder's set position, so it is *never* intercepted in flight —
        it has to be charged and picked up, which is precisely the play
        this branch was handling. Fielded grounders came out with a
        ball-to-glove p75 of 1.67 s against the 2.60 s the reference table
        gives a slow roller, because every slow roller in the sample had
        been classified as a hit before the model saw it.

        A race, like the infield play, and for the same reason. This used
        to be `retrieve_ms` — animated milliseconds from landing to
        pickup — against two fixed thresholds, which knew how *long* the
        fielder took but not how far from a base they ended up, and which
        lived on the presentation clock: unifying that clock moved triples
        from 8% of hits to 23% without anyone editing the thresholds.

        Now the runner runs and the ball has to be thrown somewhere.
        """
        # Bounded by where the ball was fielded, not by who fielded it.
        # Nobody throws to first on a ball picked up in the outfield — the
        # runner is most of the way there and the play is to hold them to a
        # single. An infielder who chased a ball onto the grass is making
        # an outfielder's play, so it goes to the base race below. A muffed
        # liner already has an error charged and stays on that live-ball path.
        infield_ball = (self.shape == "GROUNDER"
                        or (self.shape == "LINER" and not self.is_error))
        if (infield_ball and self._primary_role not in OUTFIELD_ROLES
                and self._fielded_ft() <= INFIELD_PLAY_MAX_FT
                and self._circuits["B"].target_base == 1):
            return self._begin_infield_play(self._primary_role)

        return self._begin_return_play()

    @property
    def runner_first_s(self):
        return (self._circuits["B"].arrival_at(1) if self._live_running
                else self.runner.arrival_s if self.runner is not None else math.inf)

    def _estimate_pickup(self, now_s):
        """Forecast from the currently visible ball and defenders, without RNG."""
        if self._return_legs:
            last = self._return_legs[-1]
            if now_s >= last.arrival_s:
                return _to_field_ft(self.fielders[last.receiver].pos), now_s
            point, available_s, _ = return_play.possession_forecast(self._return_legs, now_s)
            return point, available_s
        if self._secured:
            return _to_field_ft(self._ball_shadow), now_s
        if self._ball_pos is not None:
            samples = [(0.0, self._ball_shadow)] + self._forecast_ball(self._elapsed - self.duration_ms)
            # This is the same rolling forecast used by the fielder chase.
            for dt_ms, point in samples:
                dt_s = dt_ms / (1000.0 * self.time_scale)
                for f in self.fielders.values():
                    if f.role in ("P", "C") or f.role in self._beaten_roles:
                        continue
                    if self._travel_ms(f, f.pos, point, f.base_max_speed) <= dt_ms:
                        return _to_field_ft(point), now_s + dt_s
            point = samples[-1][1]
        else:
            point = _clamp_inside_wall(self._retrieval_point or self._hit_end, BALL_WALL_MARGIN_PX)
        fielder = min((f for f in self.fielders.values() if f.role not in ("P", "C")),
                      key=lambda f: self._travel_ms(f, f.pos, point, f.base_max_speed))
        eta = self._travel_ms(fielder, fielder.pos, point, fielder.base_max_speed) / (1000*self.time_scale)
        return _to_field_ft(point), max(now_s + eta + 0.15, self.flight_time_s)

    def _manual_settled_s(self, now_s):
        if self._rundown is not None:
            return None
        if not self._secured or any(r.stopped_at_s is None and r.arrival_s > now_s
                                    for r in self._circuits.values()):
            return None
        if self._retouch_unresolved(now_s):
            return None  # the runner still has to get back, or the defense to appeal
        ball_s = self._secured_at_ms / (1000*self.time_scale)
        if self._return_legs:
            ball_s = self._return_legs[-1].arrival_s
        elif self.play_timing is not None:
            ball_s = self.play_timing.defense_s
        run_through_s = self._first_base_run_through_end_s()
        if run_through_s is not None:
            ball_s = max(ball_s, run_through_s)
        if now_s < ball_s:
            return None
        return max(ball_s, *(r.stopped_at_s if r.stopped_at_s is not None else r.arrival_s
                             for r in self._circuits.values()))

    def _runner_retired(self, rid, route, now_s):
        return (route.stopped_at_s is not None or (rid == "B" and self._first_base_retired
                and self.play_timing is not None and now_s >= self.play_timing.defense_s))

    def _controllable_runners(self, now_s):
        # A premature home touch remains correctable until the ball is
        # resolved. It must not silently hand control away from its runner.
        return [(rid, r) for rid, r in self._circuits.items()
                if not self._runner_retired(rid, r, now_s) and
                (r.base_at(now_s) < 4 or self._owes_retouch(rid, now_s)
                 or (rid != "B" and self._ball_airborne() and not self._two_outs))]

    def select_runner(self):
        """Cycle live runners; each keeps his own queued sends, which never transfer owners."""
        now_s = self._elapsed / (1000*self.time_scale)
        self._sync_baserunning(now_s)
        control = self.baserunning
        candidates = sorted(self._controllable_runners(now_s), key=lambda pair: pair[1].start_base, reverse=True)
        if self.finished or not control.available(now_s) or len(candidates) < 2:
            return False
        ids = [rid for rid, _ in candidates]
        rid = ids[(ids.index(control.runner_id) + 1) % len(ids)]
        control.open(rid, now_s)
        control.selected_by_player = True
        control.commands.append(dict(action="select", runner_id=rid, time_s=now_s, status="executed"))
        self._running_events.append(RunningEvent(now_s, "RUNNER SELECTED", rid))
        return True

    def _sync_baserunning(self, now_s):
        control = self.baserunning
        if control.mode != "manual" or not self._runs_bases() or control.closed:
            return
        ended = self._inning_end_s is not None and now_s >= self._inning_end_s
        candidates = self._controllable_runners(now_s)
        if ended or not candidates:
            reason = "inning ended" if ended else "runner retired" if any(
                self._runner_retired(rid, r, now_s) for rid, r in self._circuits.items()) else "runner scored"
            self._expire_baserunning(now_s, reason)
            return
        live = {rid for rid, _ in candidates}
        for rid in [rid for rid in control.queued if rid not in live]:
            # Put out with bases still queued; the runners still live keep theirs.
            self._running_events.append(RunningEvent(now_s, "SEND EXPIRED", rid))
            control.cancel_pending("runner retired", rid)
        chosen = next((pair for pair in candidates if pair[0] == control.runner_id), None)
        if chosen is None:
            control.selected_by_player = False
        rid, route = chosen if control.selected_by_player else max(candidates, key=lambda pair: pair[1].start_base)
        if rid == "B":
            opening = route.first.start_delay_s
        elif self.shape == "GROUNDER" or self._two_outs or self._ball_airborne():
            # In flight a runner may leave at once. If the ball is caught he
            # owes a retouch, which the defense can exploit (`tag_up`).
            opening = 0.20
        elif self._secured_in_flight and not self.is_error:
            opening = self._secured_at_ms / (1000*self.time_scale) + TAG_UP_REACTION_S
        elif self._ball_pos is not None or self._secured:
            opening = min(now_s, self.flight_time_s)
        else:
            opening = None
        if opening is not None:
            control.open(rid, opening)
        control.tick(now_s, self._circuits, settled_s=self._manual_settled_s(now_s))

    def _expire_baserunning(self, now_s, reason):
        """Close manual control, noting every runner whose queued sends it drops."""
        for rid in self.baserunning.queued:
            self._running_events.append(RunningEvent(now_s, "SEND EXPIRED", rid))
        self.baserunning.expire(reason)

    def _base_blocked(self, rid, base):
        route = self._circuits[rid]
        now_s = self._elapsed / (1000*self.time_scale)
        return any(other.start_base > route.start_base and other.stopped_at_s is None
            and ((base < 4 and other.target_base <= base)
                 or (other.start_base <= base and self._owes_retouch(other_id, now_s)))
            for other_id, other in self._circuits.items())

    def _send_destination(self, now_s):
        control = self.baserunning
        route = self._circuits.get(control.runner_id)
        if route is None or not control.available(now_s):
            return None
        # Another press while a send is queued names the bag after it.
        base = route.forward_base(now_s) if control.pending_base is None else control.pending_base + 1
        return base if base <= 4 and not self._base_blocked(control.runner_id, base) else None

    def _retreat_destination(self, now_s):
        rid = self.baserunning.runner_id
        route = self._circuits.get(rid)
        # With a fly in the air the only reason to go back is the catch, and
        # after one a runner who left too soon has to retouch his own base,
        # from wherever he is: holding another bag, or already heading back
        # to one. Either way the return is to the original base.
        if (route is not None and rid != "B" and route.stopped_at_s is None
                and (self._owes_retouch(rid, now_s)
                     or (self._ball_airborne() and not self._two_outs))):
            base = route.start_base
            if not tag_up.can_correct(rid, self._circuits, now_s):
                return None
            if route.returning and route.target_base == base:
                return None
            if route.target_base == base and now_s >= route.arrival_s:
                return None  # on the bag already
            # The original runner retains entitlement to this bag after a
            # catch. A following runner's premature advance cannot prevent
            # him correcting; that follower still owes his own base.
            occupied = any(other_id not in (rid, "B") and other.target_base == base
                           and other.start_base > route.start_base and other.stopped_at_s is None
                           for other_id, other in self._circuits.items())
            return None if occupied else base
        return self._legal_return_base(rid, now_s)

    def _legal_return_base(self, rid, now_s):
        """Shared return legality for player commands and automatic escapes."""
        route = self._circuits.get(rid)
        if route is None or route.returning or now_s >= route.arrival_s:
            return None
        base = route.base_at(now_s)
        if base < 1:
            return None  # the batter must run out the force at first
        forced = self._force_base(rid, now_s) is not None
        occupied = any(other_id != rid and other.target_base == base and other.stopped_at_s is None
                       for other_id, other in self._circuits.items())
        return base if not forced and not occupied else None

    def send_runner(self):
        """Queue exactly the next displayed base, independent of the AI's risk."""
        now_s = self._elapsed / (1000*self.time_scale)
        self._sync_baserunning(now_s)
        base = self._send_destination(now_s)
        if self.finished or base is None or not self.baserunning.request(now_s, base):
            return False
        rid = self.baserunning.runner_id
        self._running_events.append(RunningEvent(now_s, "SEND", rid, base))
        self._read_sent.discard(rid)  # the player's risk from here
        route = self._circuits[rid]
        if route.returning:
            route.resume_to(base, now_s)
            self.baserunning.commit(rid, base, now_s)
            self._running_events.append(RunningEvent(now_s, "MANUAL ADVANCE", rid, base))
            self._return_react_s = min(self._return_react_s or math.inf,
                                       now_s + self.defense.reaction_min_s)
            race = self._return_race
            if rid == self._return_runner and race is not None and race.kind == "tag":
                # A tag waiting at the bag he was retreating to has nobody to
                # meet there now. Race him afresh on his new route, as
                # `retreat_runner` does in the other direction.
                self._running_events = [e for e in self._running_events
                    if not (e.label == "TAG OUT" and e.runner_id == rid and e.time_s > now_s)]
                self._return_race = race = self._race_for(rid, race.base, self._return_legs, now_s)
                if race.tag_s is not None:
                    self._running_events.append(RunningEvent(race.tag_s, _OUT_LABELS.get(race.kind, "TAG OUT"),
                                                             rid, race.base, self._return_legs[-1].receiver))
        self._run_decisions.discard((rid, route.target_base))
        self._run_recheck_s.pop((rid, route.target_base), None)
        self._continue_infield_running(now_s)
        self._advance_runners(now_s)
        if self._return_legs:
            self._update_return_play(now_s)
        return True

    def retreat_runner(self):
        """Return toward the last safe bag, or cancel a queued extra base."""
        now_s = self._elapsed / (1000*self.time_scale)
        self._sync_baserunning(now_s)
        control = self.baserunning
        if self.finished or not control.available(now_s):
            return False
        rid = control.runner_id
        route = self._circuits[rid]
        base = self._retreat_destination(now_s)
        pending = control.pending_base is not None
        settled = self._manual_settled_s(now_s) is not None
        hold = base is None and (pending or settled)
        if hold:
            base = route.target_base
        if base is None or not control.retreat(base, now_s, hold=hold):
            return False
        if not hold:
            route.retrace_to(base, now_s)
            self._live_running = True
            self._running_events = [e for e in self._running_events
                if not (e.label in ("TAG OUT", "APPEAL OUT") and e.runner_id == rid and e.time_s > now_s)]
            if rid == self._return_runner and self._return_race is not None:
                race = self._return_race
                if race.kind == "appeal":
                    # The throw already on its way to his base is raced
                    # again by the retouch he has now set out to make.
                    self._return_race = self._race_for(rid, race.base, self._return_legs, now_s)
                    if self._return_race.tag_s is not None:
                        self._running_events.append(RunningEvent(
                            self._return_race.tag_s, "APPEAL OUT", rid, race.base,
                            self._return_legs[-1].receiver))
                else:
                    self._return_race = BaseRace(race.base, route.arrival_s, race.defense_s)
            self._return_react_s = min(self._return_react_s or math.inf,
                                       now_s + self.defense.reaction_min_s)
        if hold and settled:
            control.expire("player held")
        label = "CANCEL SEND" if hold and pending else "HOLD" if hold else "MANUAL RETURN"
        self._running_events.append(RunningEvent(now_s, label, rid, base))
        self._continue_infield_running(now_s)
        if self._return_legs:
            self._update_return_play(now_s)
        return True

    def _advance_runners(self, now_s, *, preparing_return=False):
        self._sync_baserunning(now_s)
        if (not self._circuits or not self._runs_bases()
                or self._hr_confirmed_s is not None or self._inning_end_s is not None):
            return
        self._advance_forced_runners(now_s)
        self._give_way_at_first(now_s)
        if self._post_fielding and not self._return_legs and not preparing_return:
            return  # the force play at first owns its existing finish
        # With fewer than two outs, existing runners wait on airborne balls.
        # With two, keep running/rounding until the ball lands or is caught;
        # there is no tag-up to preserve when a catch ends the inning.
        # A ball read to fall in is run on as though it already had.
        grounded = (self.shape == "GROUNDER" or self._ball_pos is not None or self._secured
                    or self._drop_seen(now_s))
        two_out_flight = self._two_outs and not grounded
        caught = self._secured_in_flight and self.shape != "GROUNDER"
        # In Manual the player may send the controlled runner at any time,
        # including while the ball is in the air; a catch then makes him
        # retouch (`tag_up`).
        eligible = [(rid, r) for rid, r in self._circuits.items()
                    if (rid == "B" or grounded or two_out_flight
                        or self.baserunning.can_override(rid)) and r.target_base < 4
                    and (now_s >= r.arrival_s - 0.45 or r.on_lead(now_s))
                    and r.stopped_at_s is None
                    and not r.returning
                    and not r.giving_way
                    and not (rid == "B" and self._force_turn and r.target_base == 1
                             and now_s < max(self.runner_first_s,
                                 self.play_timing.defense_s if self.play_timing is not None else self.runner_first_s))
                    and (self.baserunning.mode != "manual"
                         or not r.advance_used
                         or self.baserunning.can_override(rid))
                    # A clean catch is one tag-up opportunity, not a loose
                    # ball. Do not round into another free advance while a
                    # return to the original destination is still in flight.
                    and (not caught or (not self._two_outs and
                         (r.target_base == r.start_base or self.baserunning.can_override(rid))))
                    and ((rid, r.target_base) not in self._run_decisions
                         or self.baserunning.can_override(rid))
                    and (preparing_return or self.baserunning.can_override(rid)
                         or now_s >= self._run_recheck_s.get((rid, r.target_base), 0.0))
                    and not (rid == self._return_runner and self._return_race is not None
                             and self._return_race.kind != "appeal"
                             and self._return_race.tag_s is not None)]
        if not eligible:
            return
        if not self._secured and self._fielded_ft() <= INFIELD_PLAY_MAX_FT and self.shape == "GROUNDER":
            return  # keep running out the infield race, not rounding early
        point, pickup_s = self._estimate_pickup(now_s)
        for rid, route in sorted(eligible, key=lambda pair: pair[1].start_base, reverse=True):
            nxt = route.target_base + 1
            # A following runner cannot run into a base a preceding runner
            # is holding. Home has no occupancy limit.
            blocked = self._base_blocked(rid, nxt)
            decision_s = now_s + TAG_UP_REACTION_S if caught else now_s
            if caught and self.baserunning.can_override(rid):
                decision_s = max(now_s, self.baserunning.opened_s)
            # After a catch a runner still off his lead goes by way of his bag.
            preview = route.preview_next(decision_s, retouch=caught)
            runner_s = preview.arrival_s
            released = bool(self._return_legs and now_s >= self._return_legs[0].release_s)
            if released and nxt == self._return_base:
                # This throw already challenges the proposed destination.
                # Do not add a fictitious second transfer at the same bag.
                defense_s = self._return_legs[-1].arrival_s
            elif released:
                defense_s = extra_bases.defense_to_base_s(nxt, point, pickup_s, False, self.defense)
            elif self._return_legs:
                # Until release, possession is still at the pickup. A
                # planned throw to another base has not created free time.
                defense_s = self._hit_defense_s[nxt]
            else:
                # The coach sees the same cover/cutoff constraints as the
                # eventual throw. A receiver reaching the bag late is real
                # time, rather than a free catch in the advance forecast.
                legs, _ = self._return_schedule(nxt, point, pickup_s)
                defense_s = legs[-1].arrival_s
            if released and len(self._return_legs) > 1 and now_s < self._return_legs[-1].release_s:
                # The OF-to-cutoff throw commits only that first leg. Until
                # the relay actually throws elsewhere, it can cut the ball
                # and challenge this advance directly instead of going home.
                first = self._return_legs[0]
                cutoff, _ = self._return_schedule(nxt, first.target, max(now_s, first.arrival_s),
                    holder=first.receiver, transfer_s=extra_bases.RELAY_EXCHANGE_S, allow_relay=False)
                defense_s = min(defense_s, cutoff[-1].arrival_s)
            decision_key = (rid, route.target_base)
            tag_threat = (rid == self._return_runner and self._return_race is not None
                          and self._return_race.base == route.target_base
                          and self._return_race.defense_s + 0.12 < preview.arrival_at(route.target_base))
            safe = two_out_flight or defense_s - runner_s > extra_bases.AGGRESSION_MARGIN_S
            # A queue of sends is taken one bag at a time: round this one
            # if the next base, or one past it, has been called for.
            manual = (self.baserunning.can_override(rid) and self.baserunning.queued[rid] >= nxt
                      and now_s >= self.baserunning.opened_s)
            if self.baserunning.mode == "manual" and route.advance_used:
                safe = False
            if not blocked and not tag_threat and (safe or manual):
                if manual:
                    self.baserunning.commit(rid, nxt, decision_s)
                elif rid != "B" and self._ball_airborne():
                    self._read_sent.add(rid)
                self._run_decisions.add(decision_key)
                self._circuits[rid] = preview
                self._live_running = True
                on_throw = (not caught and released and rid != self._return_runner
                    and (bool(self._on_throw_bases.get(rid))
                         or runner_s > self._hit_defense_s[nxt] + TAG_SWEEP_S))
                if on_throw:
                    self._on_throw_bases.setdefault(rid, set()).add(nxt)
                self._running_events.append(RunningEvent(
                    decision_s, "MANUAL ADVANCE" if manual else
                    "ADVANCE ON THROW" if on_throw else "ADVANCE", rid, nxt))
                if self._return_legs:
                    reaction = decision_s + self.defense.reaction_min_s
                    self._return_react_s = min(reaction, self._return_react_s or math.inf)
            else:
                if self._secured:
                    if (self._return_legs and rid != self._return_runner
                            and now_s < self._return_legs[-1].release_s):
                        self._run_recheck_s[decision_key] = self._return_legs[-1].release_s
                    else:
                        self._run_decisions.add(decision_key)
                else:
                    # A hold is provisional while the ball is loose. A
                    # changed chase/carom can justify a later standing start;
                    # previously displayed movement is never rewritten.
                    self._run_recheck_s[decision_key] = now_s + 0.25
                if rid == "B" and self.play_timing is None and nxt <= 3:
                    # Legacy margin: race to the base declined, without the
                    # coach's safety margin or tag execution folded in.
                    self.extra_base_margin_s = runner_s - defense_s

    def _return_defenders(self):
        return {role: return_play.Defender(role, _to_field_ft(f.pos),
            f.base_max_speed, f.accel_time_s, f.current_speed_frac, f.break_delay_s)
            for role, f in self.fielders.items()}

    def _return_schedule(self, base, point, pickup_s, *, holder=None, transfer_s=None,
                         allow_relay=True, carry_delay_s=None, allow_holder_carry=False):
        """Preview from real actor positions; never move actors or consume RNG."""
        return return_play.schedule_return(base, point, pickup_s, self._return_defenders(), self.defense,
            holder=self._primary_role if holder is None else holder,
            transfer_s=transfer_s, allow_relay=allow_relay, carry_delay_s=carry_delay_s,
            allow_holder_carry=allow_holder_carry)

    def _begin_return_play(self):
        """The retrieved ball is live: route a receiver and an optional relay."""
        now_s = self._elapsed / (1000*self.time_scale)
        self._return_idle_leads(now_s)  # before anything reads an arrival
        self._live_running = True
        point = _to_field_ft(self.fielders[self._primary_role].pos)
        # Freeze the ordinary defense to each base before the chosen throw
        # changes possession or coverage. Scoring can distinguish the hit
        # itself from extra bases conceded by a play on a preceding runner.
        self._hit_defense_s = {base: self._return_schedule(base, point, now_s)[0][-1].arrival_s
                               for base in (2, 3, 4)}
        self._advance_runners(now_s, preparing_return=True)
        moving = [(rid, r) for rid, r in self._circuits.items()
                  if r.stopped_at_s is None and r.target_base > max(1, r.start_base)
                  and r.arrival_s > now_s]
        # Home is a priority only when an actual runner is approaching it
        # and the defense has a plausible tag. Do not chase a held/scored
        # lead runner, or make a hopeless throw which gives the batter second.
        contestable = [(rid, r) for rid, r in moving
                       if self._hit_defense_s[r.target_base] + TAG_SWEEP_S
                       <= r.arrival_s + infield_timing.BANG_BANG_S]
        batter = self._circuits["B"]
        fallback = (("B", batter) if batter.stopped_at_s is None and batter.target_base < 4
                    else max(((rid, r) for rid, r in self._circuits.items() if r.stopped_at_s is None),
                             key=lambda pair: pair[1].target_base, default=("B", batter)))
        rid, route = max(contestable, key=lambda pair: pair[1].target_base, default=fallback)
        still_running = route.target_base > max(1, route.start_base) and route.arrival_s > now_s
        base = route.target_base if still_running else min(4, max(2, route.target_base + 1))
        choice = self._choose_return(point, now_s)
        if choice is not None:
            rid, base = choice.runner_id, choice.base
            route = self._circuits[rid]
        self._return_runner, self._return_base = rid, base
        if choice is not None:
            legs, self._base_approaches = choice.legs, choice.approaches
        else:
            legs, self._base_approaches = self._return_schedule(base, point, now_s)
        self._cover_role = None
        for role, path in self._base_approaches.items():
            f = self.fielders[role]
            f.target = _to_screen(*path.target)
            f.max_speed = f.base_max_speed
            self._lean_excluded.add(role)
        self._return_legs = legs
        self._return_checked_s = now_s
        if not (self._secured_in_flight and self.shape != "GROUNDER"):
            for other_id, other in self._circuits.items():
                if other_id != rid and other.stopped_at_s is None:
                    # A hold judged against the direct defense may be
                    # reconsidered once a real throw elsewhere is released.
                    key = (other_id, other.target_base)
                    self._run_decisions.discard(key)
                    self._run_recheck_s[key] = legs[0].release_s
        receiver = legs[-1].receiver
        self._post_fielding = True
        self.fielders[self._primary_role].target = tuple(self.fielders[self._primary_role].pos)
        arrival = legs[-1].arrival_s
        runner_s = route.arrival_s if route.target_base == base else route.projected_next(now_s)
        # A visible glove sweep starts after reception. Contact is against
        # the runner's physical approach, never an independent tag coin flip.
        kind = ("batter_before_first" if rid == "B" and base == 1 and self._force_base(rid, now_s) == 1 else
                "force" if self._force_base(rid, now_s) == base else "tag")
        tag_s = None
        if route.stopped_at_s is None and route.target_base == base and arrival < runner_s:
            tag_s = schedule_tag_s(route, base, arrival) if kind == "tag" else arrival
        self._return_race = BaseRace(base, runner_s, arrival, tag_s, kind)
        if self._appeal_at(rid, base, now_s):
            self._return_race = self._race_for(rid, base, legs, now_s)
            tag_s, kind = self._return_race.tag_s, "appeal"
        for leg in legs:
            carry = leg.thrower == leg.receiver
            self._running_events.extend((RunningEvent(leg.release_s, "CARRY START" if carry else "THROW RELEASE", role=leg.thrower),
                                         RunningEvent(leg.arrival_s, "BASE POSSESSION" if carry else "THROW ARRIVAL", role=leg.receiver)))
        if tag_s is not None:
            self._running_events.append(RunningEvent(tag_s, _OUT_LABELS.get(kind, "FORCE OUT"),
                                                    rid, base, receiver))
        self._return_done_s = max(arrival, max(r.arrival_s for r in self._circuits.values())) + GO_CATCH_HOLD_S
        self._go_done_ms = self._anim_ms(self._return_done_s)
        # The physical margin of an attempted race has its existing meaning.
        if route.target_base == base and rid == "B" and base <= 3:
            self.extra_base_margin_s = runner_s - arrival
        self._update_return_play(now_s)

    def _appeal_at(self, rid, base, now_s):
        """Is a throw to `base` an appeal against this runner's missing retouch?"""
        duty = self._duties.get(rid)
        return duty is not None and duty.base == base and self._owes_retouch(rid, now_s)

    def _race_for(self, rid, base, legs, now_s):
        """The race a throw to `base` starts against this runner.

        An appeal is won by holding the ball on the base before the runner
        retouches it, with no sweep, like a force: it needs neither the
        runner nor a tag. Against a runner who is not retouching at all
        there is no runner time, and the out is the reception itself.
        """
        route = self._circuits[rid]
        arrival = legs[-1].arrival_s
        if self._appeal_at(rid, base, now_s):
            back = tag_up.retouch_s(route, self._duties[rid].first_touch_s, routes=self._circuits)
            if self._inning_end_s is not None and (back is None or back > self._inning_end_s):
                back = None  # movement ended before the planned correction
            contact = max(arrival, now_s)
            out = route.stopped_at_s is None and (back is None or contact < back - 1e-12)
            return BaseRace(base, back, arrival, contact if out else None, "appeal")
        moving = route.target_base == base and route.arrival_s > now_s and route.stopped_at_s is None
        runner_s = route.arrival_s if moving else route.projected_next(now_s)
        kind = ("batter_before_first" if rid == "B" and base == 1 and self._force_base(rid, now_s) == 1 else
                "force" if self._force_base(rid, now_s) == base else "tag")
        tag_s = ((schedule_tag_s(route, base, arrival) if kind == "tag" else arrival)
                 if moving and arrival < runner_s else None)
        if (kind == "tag" and arrival <= now_s
                and (self._rundown is not None
                     or math.dist(_to_field_ft(self.fielders[legs[-1].receiver].pos), BASE_FT[base]) > 1e-6)):
            tag_s = None  # A carrier who left the bag cannot make its stationary tag.
        return BaseRace(base, runner_s, arrival, tag_s, kind)

    def _update_return_play(self, now_s):
        race = self._return_race
        if race is None:
            return
        if race.kind == "appeal" and self._circuits[self._return_runner].stopped_at_s is None:
            back = tag_up.retouch_s(self._circuits[self._return_runner],
                                    self._duties[self._return_runner].first_touch_s, routes=self._circuits)
            if self._inning_end_s is not None and back is not None and back > self._inning_end_s:
                back = None
            if back != race.runner_s:
                # A new command can cancel a planned retouch. Refresh the
                # existing physical throw before adjudicating its reception.
                self._running_events = [e for e in self._running_events if not
                    (e.label == "APPEAL OUT" and e.runner_id == self._return_runner and e.time_s >= now_s)]
                self._return_race = race = self._race_for(
                    self._return_runner, race.base, self._return_legs, now_s)
                if race.tag_s is not None:
                    self._running_events.append(RunningEvent(race.tag_s, "APPEAL OUT",
                        self._return_runner, race.base, self._return_legs[-1].receiver))
        if (race.tag_s is not None and self._circuits[self._return_runner].stopped_at_s is None
                and race.kind == "tag" and self._force_base(self._return_runner, now_s) is None
                and self.baserunning.mode != "manual"
                and self._return_legs[0].release_s <= now_s < race.defense_s):
            route = self._circuits[self._return_runner]
            last = self._legal_return_base(self._return_runner, now_s)
            if last is not None and math.dist(route.position_at(now_s), BASE_FT[race.base]) > 12:
                # Retreat only after the throw is genuinely committed and
                # with time to beat a physical return throw to the old base.
                back = runner_motion.RunLeg(route.position_at(now_s), last, now_s, route.top_fts)
                defense_back = race.defense_s + extra_bases.IF_RELEASE_S + math.dist(BASE_FT[last], BASE_FT[race.base])/self.defense.throw_fts
                if back.arrival_s + extra_bases.AGGRESSION_MARGIN_S < defense_back:
                    route.return_to(last, now_s)
                    self._running_events = [e for e in self._running_events
                                            if not (e.label == "TAG OUT" and e.time_s > now_s)]
                    self._running_events.append(RunningEvent(now_s, "RETURN", self._return_runner, last))
                    self._return_race = race = BaseRace(race.base, route.arrival_s, race.defense_s)
        if (race.tag_s is not None and now_s >= race.tag_s
                and self._circuits[self._return_runner].stopped_at_s is None):
            route = self._circuits[self._return_runner]
            if race.kind == "appeal":
                # Out only if he has not retouched by the time the ball is
                # held on the base. A tie is safe, as it is at first.
                back = tag_up.retouch_s(route, self._duties[self._return_runner].first_touch_s, routes=self._circuits)
                retired = back is None or back > race.tag_s + 1e-12
            elif self._rundown is not None:
                holder = self.fielders[self._rundown.holder]
                retired = (math.dist(_to_field_ft(holder.pos), route.position_at(race.tag_s))
                           <= rundown.TAG_REACH_FT + 1e-9 and not rundown.on_base(route, race.tag_s))
            else:
                retired = route.returning or route.base_at(race.tag_s) < race.base
            if retired:
                self._tagged_runner = self._return_runner
                route.stopped_at_s = race.tag_s
                if race.kind == "tag":
                    self._running_tags[self._return_runner] = (race.base, race.tag_s)
                self._retirements[self._return_runner] = RunnerRetirement(
                    self._return_runner, race.tag_s, race.base, race.kind, self._return_legs[-1].receiver,
                    official=self._unlimited_outs or self._inning_end_s is None)
                if race.kind == "batter_before_first":
                    self._first_base_retired = True
                    self._runner_stop_s = race.tag_s
                self._last_base_call = ("OUT", race.base, race.tag_margin_s, race.tag_s)
                # Retain the completed glove-contact pose before transferring
                # possession for a follow-up. This is an exact event boundary.
                self._return_react_s = max(self._return_react_s or 0.0,
                    race.tag_s + (TAG_SWEEP_S if race.kind == "tag" else 0.0))
            elif race.kind == "appeal":
                self._running_events = [e for e in self._running_events
                                        if not (e.label == "APPEAL OUT" and e.time_s >= now_s)]
                self._return_race = BaseRace(race.base, back, race.defense_s, None, "appeal")
            else:
                self._running_events = [e for e in self._running_events
                                        if not (e.label in ("TAG OUT", "FORCE OUT") and e.time_s >= now_s)]
                self._return_race = BaseRace(race.base, route.arrival_at(race.base), race.defense_s)
        outs = sorted(r.stopped_at_s for r in self._circuits.values() if r.stopped_at_s is not None)
        # Only modes with innings can stop a play at a third out.
        outs_needed = 3 - self._outs_before
        if not self._unlimited_outs and 0 < outs_needed <= len(outs):
            self._inning_end_s = outs[outs_needed - 1]
        self._redirect_cutoff(now_s)
        self._advance_runners(now_s)
        self._reconsider_return(now_s)
        self._sync_baserunning(now_s)
        self._note_retouches(now_s)
        # A throw is a commitment too. Later runner decisions see the actual
        # possession/throw schedule, and never retarget a ball already in air.
        movements = self._runner_movements()
        batter = next(m for m in movements if m.runner_id == "B")
        caught = self._secured_in_flight and self.shape != "GROUNDER"
        force_out = self.play_timing is not None and self._first_base_retired
        credited = 0 if caught or force_out else max((b for b, t in batter.touches), default=1)
        if self.play_timing is not None and not caught:
            credited = min(credited, 1)  # extra bases after the infield throw are on the throw
        if batter.on_throw_bases and not self.is_error:
            credited = min(credited, min(batter.on_throw_bases) - 1)
        if not self.is_error:
            # Rule 9.06(b): a putout of a preceding runner at home precludes
            # a triple; a runner from first put out at third precludes a double.
            for rid, (base, _) in self._running_tags.items():
                if rid != "B" and base == 4:
                    credited = min(credited, 2)
                elif rid != "B" and base == 3 and self._circuits[rid].start_base == 1:
                    credited = min(credited, 1)
        if not caught and not self.is_error:
            on_throw = tuple(sorted({base for base, _ in batter.touches if base > credited}))
            if on_throw != batter.on_throw_bases:
                batter = replace(batter, on_throw_bases=on_throw)
                movements = [batter if m.runner_id == "B" else m for m in movements]
        outcome = outcomes.REACHED_ON_ERROR if self.is_error else {v:k for k,v in outcomes.HIT_BASES.items()}.get(credited, self._caught_outcome())
        if caught:
            outcome = self._caught_outcome()
        elif force_out:
            outcome = outcomes.GROUNDOUT
        elif any(r.runner_id != "B" and r.kind == "force" for r in self._retirements.values()):
            outcome, credited = outcomes.FIELDERS_CHOICE, 0
        elif self._force_turn:
            # Choosing a preceding runner cannot manufacture a hit when the
            # ordinary play at first would retire the batter (9.05(b)).
            if self._direct_first_timing.defense_s < self.runner_first_s:
                outcome, credited = outcomes.FIELDERS_CHOICE, 0
            elif (now_s >= max(self.runner_first_s, self._return_legs[-1].arrival_s)
                  and infield_timing.timed_verdict(self._direct_first_timing) == "ERROR"):
                if not self.is_error:
                    self._charge_error(self._misplay_role or self._primary_role, outcomes.GROUNDOUT)
                outcome, credited = outcomes.REACHED_ON_ERROR, max(1, credited)
        retirements = self._observed_retirements(movements)
        sequence = []
        if retirements:
            last_official_s = max((r.time_s for r in retirements if r.official), default=0.0)
            for leg in self._return_legs:
                if leg.arrival_s <= last_official_s:
                    for role in (leg.thrower, leg.receiver):
                        if not sequence or sequence[-1] != role:
                            sequence.append(role)
        self.classified_outcome = outcome
        self.error_bases = credited if self.is_error else self.error_bases
        self.running_result = RunningResult(outcome, 0 if self.is_error else credited,
            tuple(movements), tuple(e for e in self._running_events
                if e.time_s <= min(now_s, self._inning_end_s if self._inning_end_s is not None
                                   and not self._appeal_play else math.inf)), self.error_out,
            credited if self.is_error else 0, retirements, tuple(sequence),
            self._first_touch_s, self._retouch_records(
                min(now_s, self._inning_end_s if self._inning_end_s is not None else math.inf)))
        self._return_done_s = max(self._return_legs[-1].arrival_s,
            max((r.stopped_at_s if r.stopped_at_s is not None else r.arrival_s)
                for r in self._circuits.values())) + GO_CATCH_HOLD_S
        self._go_done_ms = self._anim_ms(self._return_done_s)
        if self._inning_end_s is not None:
            finish = max(self._inning_end_s, self._return_legs[-1].arrival_s if self._appeal_play else 0.0)
            self._go_done_ms = self._anim_ms(finish + GO_CATCH_HOLD_S)

    def _choose_return(self, point, now_s, *, holder=None, transfer_s=None,
                       allow_relay=True, current=None):
        candidates = []
        for rid, route in self._circuits.items():
            if route.stopped_at_s is not None:
                continue
            targets = []
            # A runner who left too soon is still out if the ball beats him
            # back to his base, wherever he is now: holding another bag,
            # heading home or already across it. Holding the ball on the
            # bag is the play; it needs no tag.
            appeal = self._duties.get(rid)
            if appeal is not None and self._owes_retouch(rid, now_s):
                if self._inning_end_s is None or self._appeal_saves_runs(rid):
                    back = (tag_up.retouch_s(route, appeal.first_touch_s, routes=self._circuits)
                            if self._inning_end_s is None else None)
                    targets.append((appeal.base, math.inf if back is None else back, "appeal"))
            base = route.target_base
            if not (self._inning_end_s is not None or base < 1
                    or (not route.returning and ((base < 2 and not (self._force_turn and rid == "B"))
                                                or base <= route.start_base))
                    or route.arrival_s <= now_s
                    or any(b == base for b, _, _ in targets)):
                kind = ("batter_before_first" if rid == "B" and base == 1 and self._force_base(rid, now_s) == 1 else
                        "force" if self._force_base(rid, now_s) == base else "tag")
                targets.append((base, route.arrival_s, kind))
            for base, runner_s, kind in targets:
                legs, approaches = self._return_schedule(base, point, now_s, holder=holder,
                    transfer_s=transfer_s, allow_relay=allow_relay,
                    carry_delay_s=0.0 if kind == "appeal" else None, allow_holder_carry=kind == "appeal")
                candidates.append(return_play.ReturnCandidate(rid, base, runner_s, legs, approaches,
                    self._concession_cost(rid, base, legs), kind,
                    saves_run=kind == "appeal" and self._appeal_saves_runs(rid)))
        outs = self._outs_before + sum(r.stopped_at_s is not None for r in self._circuits.values())
        return return_play.choose_return(candidates, 0 if self._unlimited_outs else outs, current)

    def _concession_cost(self, rid, base, legs):
        """Charge a throw for a plausible extra base taken behind it."""
        if self._inning_end_s is not None:
            return 0.0
        cost = 0.0
        for other_id, other in self._circuits.items():
            if other_id == rid or other.stopped_at_s is not None or other.target_base >= 4 or other.returning:
                continue
            if legs[0].release_s < other.arrival_s - 0.45:
                continue
            nxt = other.target_base + 1
            arrival = other.projected_next(max(legs[0].release_s, other.arrival_s - 0.45))
            onward = (legs[-1].arrival_s + extra_bases.IF_RELEASE_S * self.defense.release_scale
                + math.dist(BASE_FT[base], BASE_FT[nxt]) / self.defense.throw_fts)
            if arrival + extra_bases.AGGRESSION_MARGIN_S < onward:
                cost += 0.20 if nxt < 4 else 0.70
        return cost

    def _prepare_return_coverage(self, now_s):
        """Free defenders cover visible threats while retrieval stays assigned."""
        if self._secured or self.outcome != "IN_PLAY" or self._inning_end_s is not None:
            return
        if self.shape == "GROUNDER" and self._fielded_ft() <= INFIELD_PLAY_MAX_FT:
            self._prepare_force_coverage()
            return
        self._cover_left_base(now_s)
        threats = [(rid, r) for rid, r in self._circuits.items()
                   if r.stopped_at_s is None and not r.returning and r.target_base > max(1, r.start_base)
                   and r.arrival_s > now_s and r.pieces
                   and now_s >= r.pieces[0].start_s + self.defense.reaction_min_s]
        if not threats:
            return
        rid, route = max(threats, key=lambda pair: pair[1].target_base)
        goal = (rid, route.target_base)
        if self._early_return_goal == goal:
            return
        available = set(self.fielders) - (self._lean_excluded - self._early_return_roles)
        available.discard(self._primary_role)
        available.discard(self._appeal_cover_role)
        pool = {2: ("SS", "2B"), 3: ("3B", "SS"), 4: ("C", "P")}[route.target_base]
        receivers = [self.fielders[r] for r in pool if r in available]
        if not receivers:
            return
        target = _to_screen(*BASE_FT[route.target_base])
        cover = min(receivers, key=lambda f: self._travel_ms(f, f.pos, target, f.base_max_speed))
        cover.target, cover.max_speed = target, cover.base_max_speed
        self._lean_excluded.add(cover.role)
        self._early_return_roles.add(cover.role)
        # A second free defender backs up the receiving bag, behind the
        # projected throw direction. Neither steals the ball backup's job.
        backup = next((self.fielders[r] for r in ("P", "1B")
                       if r in available and r != cover.role), None)
        if backup is not None:
            ball = _to_field_ft(self._ball_shadow)
            bag = BASE_FT[route.target_base]
            length = max(1.0, math.dist(ball, bag))
            backup.target = _to_screen(*(b + 18*(b-a)/length for a, b in zip(ball, bag)))
            backup.max_speed = backup.base_max_speed
            self._lean_excluded.add(backup.role)
            self._early_return_roles.add(backup.role)
        self._early_return_goal = goal

    def _cover_left_base(self, now_s):
        """Hold the base a runner has left with a fly ball still in the air.

        If it is caught he can be doubled off there, so once his departure
        is visible the nearest free infielder for that base goes to it.
        With fewer than two out a runner leaves in flight only when Manual
        sends him or the read says the ball will fall in (`_read_the_drop`).
        """
        if self._appeal_cover_role is not None or self._two_outs or not self._ball_airborne():
            return
        left = [r for rid, r in self._circuits.items()
                if rid != "B" and r.pieces and r.stopped_at_s is None
                and now_s >= r.pieces[0].start_s + self.defense.reaction_min_s
                and not any(a <= now_s <= b for a, b in r.contacts(r.start_base))]
        if not left:
            return
        base = max(left, key=lambda r: r.start_base).start_base
        available = set(self.fielders) - self._lean_excluded
        available.discard(self._primary_role)
        receivers = [self.fielders[r] for r in {1: ("1B", "2B"), 2: ("SS", "2B"), 3: ("3B", "SS")}[base]
                     if r in available]
        if not receivers:
            return
        target = _to_screen(*BASE_FT[base])
        cover = min(receivers, key=lambda f: self._travel_ms(f, f.pos, target, f.base_max_speed))
        cover.target, cover.max_speed = target, cover.base_max_speed
        self._lean_excluded.add(cover.role)
        self._appeal_cover_role = cover.role

    def _prepare_force_coverage(self):
        """The free middle infielder prepares second before the pickup."""
        if "1" not in self._circuits:
            return
        role = "SS" if self._primary_role == "2B" else "2B"
        if role == self._cover_role:
            role = "SS"
        previous = self._force_cover_role
        if previous is not None and previous != role and previous not in (self._primary_role, self._cover_role):
            self.fielders[previous].target = self.fielders[previous].home_pos
            self._lean_excluded.discard(previous)
        self._force_cover_role = role
        f = self.fielders[role]
        f.target, f.max_speed = _to_screen(*BASE_FT[2]), f.base_max_speed
        self._lean_excluded.add(role)

    def _replace_return_plan(self, prefix, legs, approaches, rid, base, now_s, label):
        """Retain released history and replace only the unthrown future."""
        self._rundown = None
        keep = {(leg.release_s, "THROW RELEASE", leg.thrower) for leg in prefix}
        keep.update((leg.arrival_s, "THROW ARRIVAL", leg.receiver) for leg in prefix)
        self._running_events = [e for e in self._running_events
            if e.time_s <= now_s or e.label not in ("THROW RELEASE", "THROW ARRIVAL", *_OUT_LABELS.values())
            or (e.time_s, e.label, e.role) in keep]
        self._return_legs = tuple(prefix) + tuple(legs)
        # A cancelled receiver must not keep running to an abandoned bag.
        retained = {leg.receiver for leg in prefix if now_s < leg.arrival_s}
        retained.add(legs[0].thrower)  # keep the pivot planted on the completed force bag
        for role in set(self._base_approaches) - set(approaches) - retained:
            self.fielders[role].target = tuple(self.fielders[role].pos)
            self._base_approaches.pop(role)
        self._base_approaches.update(approaches)
        for role, path in approaches.items():
            self.fielders[role].target = _to_screen(*path.target)
            self._lean_excluded.add(role)
        self.fielders[legs[0].thrower].target = tuple(self.fielders[legs[0].thrower].pos)
        self._return_runner, self._return_base = rid, base
        self._return_race = race = self._race_for(rid, base, legs, now_s)
        runner_s, arrival, tag_s, kind = race.runner_s, race.defense_s, race.tag_s, race.kind
        if self._force_turn and kind == "batter_before_first":
            timing = self._direct_first_timing
            self.play_timing = replace(timing, ball_to_glove_s=now_s,
                release_s=legs[0].release_s-now_s,
                throw_flight_s=legs[-1].arrival_s-legs[-1].release_s,
                defense_s=arrival, runner_s=runner_s, margin_s=runner_s-arrival,
                p_out=infield_timing.p_out_from_margin(runner_s-arrival),
                misplay_s=0.0, clean_defense_s=arrival)
            self._first_base_retired = tag_s is not None
            self._first_base_call_s = min(arrival, runner_s)
        elif (self._force_turn and self.play_timing is not None
              and self._circuits["B"].stopped_at_s is None):
            # The relay to first was redirected before it retired the batter.
            # Its forecast out at first goes with it: no play is made there.
            self.play_timing = None
            self._first_base_retired = False
            self._first_base_call_s = None
        self._running_events.append(RunningEvent(now_s, label, rid, base, legs[0].thrower))
        for leg in legs:
            carry = leg.thrower == leg.receiver
            self._running_events.extend((RunningEvent(leg.release_s, "CARRY START" if carry else "THROW RELEASE", role=leg.thrower),
                                         RunningEvent(leg.arrival_s, "BASE POSSESSION" if carry else "THROW ARRIVAL", role=leg.receiver)))
        if tag_s is not None:
            self._running_events.append(RunningEvent(tag_s, _OUT_LABELS.get(kind, "FORCE OUT"),
                                                    rid, base, legs[-1].receiver))
        if rid == "B" and 2 <= base <= 3:
            self.extra_base_margin_s = runner_s - arrival
        self._return_checked_s, self._return_react_s = now_s, None

    def _redirect_cutoff(self, now_s):
        if self._inning_end_s is not None or len(self._return_legs) < 2:
            return
        first, last = self._return_legs[-2:]
        if not (first.receiver == last.thrower and first.arrival_s <= now_s < last.release_s):
            return
        threat = self._circuits[self._return_runner]
        if threat.stopped_at_s is None and threat.target_base == self._return_base and threat.arrival_s > now_s:
            return
        choice = self._choose_return(first.target, now_s, holder=first.receiver,
            transfer_s=max(0.0, last.release_s-now_s), allow_relay=False)
        if choice is None:
            eligible = [(rid, r) for rid, r in self._circuits.items()
                        if r.stopped_at_s is None and r.target_base < 4 and not r.returning]
            if not eligible:
                return
            rid, route = min(eligible, key=lambda pair: pair[1].start_base)
            base = route.target_base if route.target_base > 1 and route.arrival_s > now_s else max(2, route.target_base+1)
            legs, approaches = self._return_schedule(base, first.target, now_s,
                holder=first.receiver, transfer_s=max(0.0, last.release_s-now_s), allow_relay=False)
        else:
            rid, base, legs, approaches = choice.runner_id, choice.base, choice.legs, choice.approaches
        if (rid, base) != (self._return_runner, self._return_base):
            self._replace_return_plan(self._return_legs[:-1], legs, approaches,
                                      rid, base, now_s, "CUTOFF REDIRECT")

    def _start_rundown(self, now_s):
        """The receiver runs down a runner who turned away from his bag."""
        rid, holder = self._return_runner, self._return_legs[-1].receiver
        route = self._circuits[rid]
        self._rundown = rundown.Rundown(rid, holder, now_s)
        self._base_approaches.pop(holder, None)
        self._lean_excluded.add(holder)
        self.fielders[holder].max_speed = self.fielders[holder].base_max_speed
        # The free receiver guards the escape bag while the holder closes.
        _, coverage = self._return_schedule(route.target_base,
            _to_field_ft(self.fielders[holder].pos), now_s, holder=holder, allow_relay=False)
        for role, path in coverage.items():
            self._base_approaches[role] = path
            self.fielders[role].target = _to_screen(*path.target)
            self._lean_excluded.add(role)
        self._return_race = BaseRace(route.target_base, route.arrival_s, now_s)
        self._return_base = route.target_base
        self._running_events.append(RunningEvent(now_s, "RUNDOWN START", rid, role=holder))

    def _prepare_rundown_step(self, next_ms):
        """Plan one bounded pursuit step and split exactly at glove contact."""
        chase = self._rundown
        if chase is None:
            return next_ms
        route = self._circuits[chase.runner_id]
        if route.stopped_at_s is not None:
            chase.path = None
            return next_ms
        now_s, end_s = self._elapsed/(1000*self.time_scale), next_ms/(1000*self.time_scale)
        f = self.fielders[chase.holder]
        chase.path = rundown.Pursuit(_to_field_ft(f.pos), chase.velocity, route.position_at(now_s),
                                     now_s, f.base_max_speed, f.accel_time_s)
        contact_s = rundown.tag_contact_s(chase.path, route, max(now_s, chase.ready_s), end_s)
        if contact_s is not None:
            # Store the same instant the update loop will compare after its
            # ms -> seconds conversion; a one-ULP delay could duplicate a tag.
            contact_ms = max(self._elapsed, self._anim_ms(contact_s))
            contact_s = contact_ms/(1000*self.time_scale)
            self._return_base = route.target_base
            self._return_race = BaseRace(route.target_base, route.arrival_s, chase.start_s, contact_s)
            self._running_events.append(RunningEvent(contact_s, "TAG OUT", chase.runner_id,
                                                     route.target_base, chase.holder))
            return contact_ms
        return next_ms

    def _reconsider_return(self, now_s):
        if self._rundown is not None:
            chase = self._rundown
            route = self._circuits[chase.runner_id]
            if route.stopped_at_s is None and (route.arrival_s > now_s or not rundown.on_base(route, now_s)):
                return  # Keep closing; another reversal cannot restart a throw exchange.
            if route.stopped_at_s is not None and now_s < route.stopped_at_s + TAG_SWEEP_S:
                return  # Retain glove contact before a follow-up transfer.
            self.fielders[chase.holder].target = tuple(self.fielders[chase.holder].pos)
            self._rundown = None
        # Movement cues, never the hidden armed instruction, trigger reaction.
        changes = [e.time_s for e in self._running_events
                   if e.label in ("ADVANCE", "ADVANCE ON THROW", "FORCED ADVANCE", "MANUAL ADVANCE", "MANUAL RETURN")
                   and self._return_checked_s < e.time_s <= now_s]
        if changes and self._return_react_s is None:
            self._return_react_s = min(changes) + self.defense.reaction_min_s
        last = self._return_legs[-1]
        race = self._return_race
        if race.kind == "tag" and race.tag_s is not None and race.defense_s <= now_s <= race.tag_s:
            return  # finish the glove sweep before transferring the ball
        if any(leg.release_s <= now_s < leg.arrival_s for leg in self._return_legs):
            return  # a ball in flight cannot turn toward a different runner
        received = now_s >= last.arrival_s
        if received and self._return_react_s is not None and now_s < self._return_react_s:
            return
        route = self._circuits[self._return_runner]
        if (received and race.kind == "tag" and race.tag_s is None
                and route.stopped_at_s is None and route.arrival_s > now_s
                and (route.target_base != self._return_base
                     or math.dist(_to_field_ft(self.fielders[last.receiver].pos), BASE_FT[self._return_base]) > 1e-6)
                and rundown.reversal_count(route, now_s) >= 2
                and self._force_base(self._return_runner, now_s) is None
                and not self._owes_retouch(self._return_runner, now_s)
                and not rundown.on_base(route, now_s)):
            self._start_rundown(now_s)
            return
        if (received and race.tag_s is None and race.kind == "tag"
                and math.dist(_to_field_ft(self.fielders[last.receiver].pos), BASE_FT[self._return_base]) < 1e-6):
            # A new send toward the bag already holding the ball needs a
            # glove sweep, not a fictitious throw from that bag to itself.
            route = self._circuits[self._return_runner]
            if (route.target_base == self._return_base and route.stopped_at_s is None
                    and route.arrival_s > now_s):
                tag_s = schedule_tag_s(route, self._return_base, now_s)
                if tag_s is not None:
                    self._return_race = BaseRace(self._return_base, route.arrival_s,
                                                last.arrival_s, tag_s)
                    self._running_events.append(RunningEvent(tag_s, "TAG OUT",
                        self._return_runner, self._return_base, last.receiver))
                    return
        if not received and (self._return_react_s is None or now_s < self._return_react_s):
            return
        prefix = tuple(leg for leg in self._return_legs if leg.release_s <= now_s)
        if received:
            holder, transfer = last.receiver, None
        else:
            # The ball is with whoever throws the first unreleased leg: the
            # catcher before his throw to a cutoff, not the cutoff man.
            pending = self._return_legs[len(prefix)]
            holder = pending.thrower
            transfer = max(0.0, pending.release_s-now_s) + return_play.TURN_SETUP_S
        point = _to_field_ft(self.fielders[holder].pos)
        if received and self._force_turn and self._return_base == 2:
            transfer = infield_play.PIVOT_EXCHANGE_S*self.defense.release_scale
        choice = self._choose_return(point, now_s, holder=holder, transfer_s=transfer,
            allow_relay=not prefix, current=(self._return_runner, self._return_base))
        self._return_checked_s, self._return_react_s = now_s, None
        if choice is None or (not received and (choice.runner_id, choice.base) ==
                              (self._return_runner, self._return_base)):
            return
        if self._inning_end_s is not None:
            self._appeal_play = True
        self._replace_return_plan(prefix, choice.legs, choice.approaches, choice.runner_id,
                                  choice.base, now_s, "FOLLOW-UP THROW" if received else "THROW REDIRECT")

    def _render_return_play(self, now_s):
        legs = self._return_legs
        for i, leg in enumerate(legs):
            if leg.thrower == leg.receiver and now_s <= leg.arrival_s:
                holder = self.fielders[leg.thrower]
                self._ball_shadow = tuple(holder.pos)
                self._ball = (holder.pos[0], holder.pos[1]-9.0)
                return
            if now_s < leg.release_s:
                holder = self.fielders[leg.thrower]
                self._ball_shadow = tuple(holder.pos)
                lift = self._secured_ball_lift_px if i == 0 else 6.0
                self._ball = (holder.pos[0], holder.pos[1] - lift)
                return
            if now_s <= leg.arrival_s:
                point = _to_screen(*leg.position_at(now_s))
                u = min(1.0, (now_s-leg.release_s) / max(1e-9, leg.arrival_s-leg.release_s))
                start_lift = self._secured_ball_lift_px if i == 0 else 6.0
                self._ball_shadow = point
                self._ball = (point[0], point[1] - (1-u)*start_lift - u*6 - math.sin(math.pi*u)*THROW_PEAK_H)
                return
        receiver = self.fielders[legs[-1].receiver]
        point = tuple(receiver.pos)
        race = self._return_race
        if race.kind == "tag" and race.tag_s is not None and now_s >= race.defense_s:
            contact = _to_screen(*self._circuits[self._return_runner].position_at(race.tag_s))
            sweep_s = max(race.defense_s, race.tag_s - TAG_SWEEP_S)
            u = min(1.0, max(0.0, (now_s-sweep_s) / max(1e-9, race.tag_s-sweep_s)))
            point = _lerp(point, contact, u)
        self._ball_shadow = point
        self._ball = (point[0], point[1]-9.0)

    def _batter_handedness(self):
        batter = getattr(self.game, "batter", None)
        try:
            return batter.get_handedness()
        except Exception:
            return "R"

    def _runner_sprint_fts(self):
        """Top-end speed for this batter-runner, in ft/s.

        No per-batter speed attribute exists yet, so this is drawn from the
        league distribution — **once per play**, on first use, and every race
        in the play reads the same runner. It used to draw on every call, so a
        ball through a fielder judged the error-or-hit counterfactual with one
        runner and ran the base race with another. The first use is now at
        contact so the visible runner has a fixed clock from its first frame.

        Making it a real batter property is the natural next step and would
        give BatterProfile something new to model.
        """
        if self._runner_fts is None:
            self._runner_fts = random.gauss(infield_timing.SPRINT_SPEED_LEAGUE_FTS,
                                            RUNNER_SPRINT_SIGMA_FTS)
        return self._runner_fts

    def _difficulty_time_offset_s(self):
        """Difficulty as seconds on the runner's clock rather than a
        multiplier on the verdict — see infield_timing.home_to_first_s.

        Derived from the existing `out_probability_modifier` so difficulty
        stays in one place: >1 means "more outs", which here means giving
        the batter-runner a slower clock.
        """
        settings = getattr(self.game, "settings_manager", None)
        try:
            modifier = settings.get_difficulty_multipliers()["out_probability_modifier"]
        except Exception:
            return 0.0
        return (modifier - 1.0) * DIFFICULTY_SECONDS_PER_MODIFIER

    def _roll_misplay(self, fielder, in_air):
        """Did this fielder handle the ball cleanly? Rolled once, then latched.

        `in_air` means the ball was going to be *caught* for an out, as
        opposed to fielded off the ground — which is what decides whether a
        misplay can be a through-ball at all. A ball does not go "through" a
        fielder who was going to catch it; that is a drop.

        Returns None (clean), "BOBBLE", "THROUGH" or "MUFF".
        """
        if self._misplay_rolled:
            return None
        self._misplay_rolled = True
        _, _, ranging_ft, is_charging = self._play_geometry(fielder)
        play = dict(ranging_ft=ranging_ft, ev_mph=self.exit_velocity_mph,
                    is_charging=is_charging, in_air=in_air)
        # Kept so the per-reach difficulty can be read without the draw's
        # noise: whether exit velocity survives the mix of plays fielders
        # actually reach is a property of this number averaged over a sweep,
        # and at a sample a test can afford the draws alone cannot show it.
        # Draws nothing, so the RNG stream is unchanged.
        self._misplay_p = defense_model.misplay_prob(self.defense, **play)
        kind = defense_model.roll_misplay(self.defense, random, **play)
        if kind is not None:
            self._misplay_kind = kind
            self._misplay_role = fielder.role
            if kind == "BOBBLE":
                self._misplay_s = defense_model.misplay_cost_s(random)
        return kind

    def _charge_error(self, role, out):
        """Charge the play as an error, and pop the "!" over the fielder.

        Every site that decides there was an error goes through here, for
        the same reason `spray_deg` is resolved once: the mark on screen and
        the outcome in the record are then the same fact rendered twice
        rather than two things that could drift apart. `role` is who
        misplayed the ball, which the play may well move on from — a ball
        through the shortstop is retrieved by the left fielder, who becomes
        the primary and did nothing wrong.

        The mark's clock starts now rather than at the banner, because the
        moment worth seeing is the misplay itself: the fielder gets there,
        and the ball does not stay in the glove.

        `out` is the out the clean play would have been. Every caller knows
        it, because an error is only ever charged where a clean play was an
        out: an infield play is a GROUNDOUT, a drop is the catch it was.
        """
        self.is_error = True
        self.error_out = out
        self._error_role = role
        self._error_marked_at_ms = self._elapsed

    def _clean_play_p_out(self, fielder):
        """What this play would have been had the fielder handled it cleanly.

        The counterfactual half of the scorer's rule. For a ball that went
        through a fielder there is no `PlayTiming` to read a `p_out_clean`
        off — no play happened — so it is computed here from the same inputs
        the real race would have used, with no misplay on the clock.
        """
        catch_ft, ball_distance_ft, ranging_ft, is_charging = \
            self._play_geometry(fielder)
        timing = infield_timing.resolve_infield_play(
            ev_mph=self.exit_velocity_mph,
            fielder_xy_ft=catch_ft,
            ball_distance_ft=ball_distance_ft,
            ranging_ft=ranging_ft,
            is_charging=is_charging,
            handedness=self._runner_handedness,
            sprint_fts=self._runner_sprint_fts(),
            difficulty_offset_s=self._runner_difficulty_offset_s,
            defense=self.defense,
            rng=None,          # the counterfactual must not add its own noise
        )
        return timing.p_out

    def _trigger_through(self, role):
        """The ball goes through the fielder and on into the outfield.

        The third state, and until now the model had only two: a ball was
        either untouched (a hit) or touched (a race). Real baseball has
        "reached, and still through", and §8 of
        docs/infield-timing-refactor.md names it as the missing 2.7 points of
        ground-ball hit rate: "our fielders execute a clean route on every
        ball they can reach; MLB's do not."

        The play does *not* end here. The ball keeps most of its pace, the
        beaten fielder is latched out of the pool, and the outfield runs it
        down — which needs no new routing, because `_pick_retrieval_role`
        already sends the responsible outfielder as a backup from the first
        frame.
        """
        f = self.fielders[role]
        self._beaten_roles.add(role)
        self._hit_end = (f.pos[0], f.pos[1])
        self._init_ball_on_ground()
        # How much it kept says what happened: a ball that kept everything
        # went clean under the glove and did not turn; one that lost half its
        # pace clearly hit something, and should have deflected. Coupling the
        # bearing to the speed lost is the physical statement, and it has a
        # consequence — a deflected ball is slower and easier to run down, so
        # it is more often a single than a gapper.
        retention = defense_model.through_retention(random)
        deflect = (1.0 - retention) * random.uniform(-1.2, 1.2)
        # The ball keeps a fraction of the speed it *actually had*, not of the
        # nominal landing speed `_init_ball_on_ground` builds for the shape.
        # A grounder is intercepted partway along its path, where it is still
        # moving far faster than it would be when it finally settles; scaling
        # the landing speed instead left the ball dead 16 ft past the fielder
        # (median, over 400 sandlot grounders), so they simply turned round
        # and picked it up — 28 of 35 through-balls were retrieved by the very
        # fielder they went through, and a third of them were still outs.
        #
        # The live speed comes off `infield_timing`'s retention curve rather
        # than a new estimate, because that is the same curve the infield race
        # times the ball with: the ball that beats the shortstop has to be the
        # ball the verdict was computed against.
        live_fts = infield_timing.ground_speed_fts(self.exit_velocity_mph)
        speed_px_ms = self._fts_to_px_ms(
            max(infield_timing.MIN_GROUND_SPEED_FTS, live_fts * retention))
        vx, vy = self._ball_v
        mag = math.hypot(vx, vy)
        if mag > 1e-9:
            vx, vy = vx / mag * speed_px_ms, vy / mag * speed_px_ms
        self._ball_v = [
            vx * math.cos(deflect) - vy * math.sin(deflect),
            vx * math.sin(deflect) + vy * math.cos(deflect),
        ]
        self._ball = self._ball_shadow = self._hit_end
        # End the flight here, so the next frame takes the ball-on-ground
        # path — the same idiom `_maybe_trigger_in_flight_wall_impact` uses.
        # The play is not over; the ball is loose in the outfield.
        self.duration_ms = self._elapsed
        # The ball is past them: they have to turn and go after it, and
        # cannot re-secure it on the very next frame just by standing there.
        self._misplay_recovered_at_ms = (
            self._elapsed + self._anim_ms(self.defense.through_turn_s))
        # The `p_out = 0` case of the scorer's rule: no race ran, so the batter
        # reached, and the only question is whether the clean play would have
        # been an out. Deferred to `infield_timing` rather than written out as
        # a second draw here — it is the same rule a bobble is judged by, and
        # two copies of it are two things to keep in step.
        #
        # It gives the right baseball answer without being asked for: a ball
        # through a diving fielder in the hole was a bang-bang play anyway and
        # is scored a hit, while the same ball through a fielder standing still
        # on a routine hop is an error. That extends to the outfield on its
        # own — `_clean_play_p_out` is ~0 at 250 ft, so a ball past an
        # outfielder is a hit, and an outfielder who *drops* one is a MUFF,
        # charged unconditionally. There used to be a `role in OUTFIELD_ROLES`
        # short-circuit here asserting the opposite (always an error); it never
        # fired in 5000 plays, because a through-ball only comes from
        # `_check_in_flight_intercept` and outfielders do not reach that state.
        if infield_timing.verdict_from(0.0, self._clean_play_p_out(f)) == "ERROR":
            self._charge_error(role, "GROUNDOUT")

    def _trigger_muff(self, role):
        """Off the glove. The ball is on the grass at the fielder's feet.

        The play stays live: an error is a *fielding* event, and the races
        already in this class decide what it costs. Nothing here decides an
        out. A drop in shallow left stays a one-base error and one at the
        track becomes a two-base error, out of the same `extra_bases` model
        that already decides doubles — no new distance thresholds.
        """
        if self.live_foul:
            self._foul_muffed(role)
            return
        f = self.fielders[role]
        self._hit_end = (f.pos[0], f.pos[1])
        self._init_ball_on_ground()
        # The glove takes nearly all of it, so the ball squirts a few feet
        # and dies. A small bearing jitter so it reads as a muff rather than
        # a teleport, and so the fielder has to take a step to it.
        theta = random.uniform(-0.7, 0.7)
        vx, vy = self._ball_v
        self._ball_v = [
            (vx * math.cos(theta) - vy * math.sin(theta)) * defense_model.MUFF_RETENTION,
            (vx * math.sin(theta) + vy * math.cos(theta)) * defense_model.MUFF_RETENTION,
        ]
        self._ball = self._ball_shadow = self._hit_end
        self._primary_role = role
        # Touched, not caught: no runner owes a retouch, and the force on
        # the occupied chain takes hold now that the ball is down.
        if self._first_touch_s is None:
            self._first_touch_s = self._elapsed / (1000.0 * self.time_scale)
        self.duration_ms = self._elapsed
        # What stops it being re-secured on the very next frame, and the one
        # place the drop's cost is charged. These seconds flow into
        # `_secured_at_ms` -> `retrieved_at_s` -> `extra_bases.final_base`.
        self._misplay_recovered_at_ms = (
            self._elapsed + self._anim_ms(self.defense.muff_recovery_s))
        # No counterfactual roll needed: the fielder was going to catch it,
        # so the clean play was a certain out and the drop is what the batter
        # reached on.
        self._charge_error(role, self._caught_outcome())

    def _caught_outcome(self):
        """The out this ball is when it is caught in the air.

        A line drive caught before it lands is a LINEOUT; everything else
        caught in the air (fly balls, pop-ups) is classified by its trajectory
        shape so pop-ups remain distinct from sac flies. Shared by the catch
        and by the drop (`_trigger_muff`), which has to say what it cost.

        NB two namespaces meet here. self.shape is the internal trajectory
        enum (GROUNDER / LINER / FLY / POP_UP), which keeps its underscore;
        the result is a recorded outcome, which is spelled like the rest of
        them ("POP UP", cf. "HOME RUN").
        """
        if self.shape == "LINER":
            return "LINEOUT"
        if self.shape == "POP_UP":
            return "POP UP"
        return "FLYOUT"

    def _trigger_in_flight_intercept(self, catcher_role, catch_pos):
        """A fielder reached the ball pre-landing. Switch to the
        appropriate finishing sub-animation: throw-to-1B for grounders
        fielded by an infielder, a catch-hold for everything else.
        """
        if self.live_foul:
            # A caught foul is a fly ball out like any other: the batter is
            # out, and the runners tag. Set first, so the running code below
            # treats it as a play the runners run on.
            self._foul_caught = True
            self.foul_result = outcomes.FOUL_CAUGHT
            catch_ft = math.hypot(*_to_field_ft(self.fielders[catcher_role].pos))
            self._sound_cues.append((CUE_CATCH, max(
                CATCH_SOUND_MIN_GAIN, 1.0 - catch_ft / CATCH_SOUND_FALLOFF_FT)))
        self._secured = True
        self._secured_in_flight = True
        self._post_fielding = True
        self._secured_at_ms = self._elapsed
        # The catcher becomes the primary so subsequent draw logic shows
        # them holding the ball.
        self._primary_role = catcher_role
        # Snap the ball + shadow to the catcher right now so there's no
        # one-frame flicker before the post-catch render takes over.
        catcher = self.fielders[catcher_role]
        self._inflight_catch_pos = (catcher.pos[0], catcher.pos[1])
        self._ball = self._inflight_catch_pos
        self._ball_shadow = self._inflight_catch_pos

        if self.shape == "GROUNDER":
            self._begin_infield_play(catcher_role)
        else:
            self.classified_outcome = self._caught_outcome()
            self.extra_base_margin_s = None
            self._runner_stop_s = self._elapsed / (1000.0 * self.time_scale)
            self._circuits["B"].stopped_at_s = self._runner_stop_s
            # The catch and the first touch are one instant in this model.
            if self._first_touch_s is None:
                self._first_touch_s = self._runner_stop_s
            self._running_events.extend((RunningEvent(self._first_touch_s, "FIRST TOUCH", role=catcher_role),
                                         RunningEvent(self._runner_stop_s, "CATCH", "B", role=catcher_role)))
            self._go_done_ms = self._elapsed + FLYOUT_CATCH_HOLD
            if self._two_outs:
                # Stop at the catch, without inventing a return throw or a
                # later tag. Keep earlier physical touches in the replay;
                # the scorer annuls all runs on this batter-out third out.
                self._inning_end_s = self._runner_stop_s
                self._live_running = True
                self.running_result = RunningResult(self.classified_outcome, 0, tuple(
                    RunnerMovement(rid, route.start_base,
                        None if rid == "B" else route.base_at(self._inning_end_s),
                        route.touches(self._inning_end_s),
                        self._inning_end_s if rid == "B" else None)
                    for rid, route in self._circuits.items()),
                    tuple(e for e in self._running_events if e.time_s <= self._inning_end_s),
                    first_touch_s=self._first_touch_s)
            elif len(self._circuits) > 1:
                self._recall_misread(self._runner_stop_s)
                self._claim_retouches(self._first_touch_s)
                self._begin_return_play()

        # Stand down everyone else now that the play is over. The
        # catcher (new primary) and — on grounders — whoever is covering
        # first are the only fielders with live responsibilities; the
        # old primary and any pre-catch secondaries would otherwise
        # keep sprinting toward stale targets through the entire
        # post-catch hold (most visibly: pitcher running into the
        # diamond after a 2B catch).
        self._stand_down_non_primary(keep_at_bag=(self.shape == "GROUNDER"))

    def _return_idle_leads(self, now_s):
        """Send back to his bag every runner still standing on his lead.

        On a fair ball in the air he holds his lead, so he can go if it
        drops or get back if it is caught. Once a fielder has the ball there
        is nothing left to wait for, so a runner who has not gone heads back
        after the usual reaction. Off a catch this return is his retouch
        (`tag_up`). He can still break for the next base: `commit_next`
        turns him round from wherever he is.
        """
        start_s = now_s + runner_motion.LEAD_RETURN_REACTION_S
        for route in self._circuits.values():
            if route.stopped_at_s is None:
                route.return_from_lead(start_s)

    def _recall_misread(self, now_s):
        """Turn back a runner the read sent, when the ball is caught after all.

        The read is cautious, so this is rare. He was not the player's send
        and nobody else will bring him back, so he goes at once, retracing
        the bases he passed as Retreat would.
        """
        start_s = now_s + runner_motion.LEAD_RETURN_REACTION_S
        for rid in sorted(self._read_sent):
            route = self._circuits[rid]
            if (route.stopped_at_s is None and not route.returning
                    and tag_up.can_correct(rid, self._circuits, start_s)):
                route.retrace_to(route.start_base, start_s)
                self._running_events.append(RunningEvent(start_s, "RETURN", rid, route.start_base))

    def _claim_retouches(self, touch_s):
        """Name every runner who was off his base when the catch was touched.

        Nothing moves here. A runner who was only holding his lead goes
        back as the return play begins (`_return_idle_leads`). One the
        player sent is an explicit risk: only the player's Retreat starts
        his correction, and the warning is not an out.
        """
        self._duties = tag_up.duties(self._circuits, touch_s)
        for rid, duty in sorted(self._duties.items()):
            # A runner still on his lead, or on his way back from it, owes
            # the retouch like anyone else off his bag. He left early only
            # if he had set off for the next base.
            route = self._circuits[rid]
            if any(p.base > route.start_base and p.start_s <= touch_s for p in route.pieces):
                self._running_events.append(RunningEvent(touch_s, "LEFT EARLY", rid, duty.base))

    def _render_post_fielding(self, elapsed):
        """Ball rendering during the post-catch sub-animation.

        Two sub-animations, told apart by *what happened* rather than by
        the outcome's name. A ball caught in the air — FLYOUT, LINEOUT or
        POP UP — is pinned to the catcher (who may still be decelerating
        into position) for the catch hold. A grounder an infielder came up
        with stays in the glove until the throw fires, arcs to 1B, then
        sits at the bag; or, unassisted, rides in the glove to the bag.

        It used to branch on `classified_outcome == "FLYOUT"`, so a LINEOUT
        or a POP UP fell into the throw-to-first code and was drawn right
        only because no throw had been scheduled for it. The throw exists
        exactly when `_begin_infield_play` ran, which is what sets
        `_go_first_base_pos`, so that is the question asked here.
        """
        catcher = self.fielders[self._primary_role]
        catcher_pos = (catcher.pos[0], catcher.pos[1])

        if self._return_legs:
            now_s = elapsed / (1000*self.time_scale)
            self._update_return_play(now_s)
            self._render_return_play(now_s)
            return

        if self._go_first_base_pos is None:
            self._ball = catcher_pos
            self._ball_shadow = catcher_pos
            return

        # An infield play — either the throw-to-1B sequence, or (when the
        # fielder is nearer the bag than any cover man) the carry to it.
        first_base = self._go_first_base_pos
        if self._go_throw_start_ms is None:
            # 1B is the catcher: ball stays with them while they run to
            # the base. catcher_pos updates per-frame as 1B moves, so
            # this naturally pins the ball to their glove.
            self._ball = catcher_pos
            self._ball_shadow = catcher_pos
            return
        if elapsed <= self._go_throw_start_ms:
            self._ball = catcher_pos
            self._ball_shadow = catcher_pos
        elif elapsed <= self._go_throw_arrive_ms:
            t = (elapsed - self._go_throw_start_ms) / max(1e-9, self._go_throw_ms)
            self._ball = _arc_sine(self._go_throw_origin, first_base, THROW_PEAK_H, t)
            self._ball_shadow = _lerp(self._go_throw_origin, first_base, t)
        else:
            self._ball = first_base
            self._ball_shadow = first_base

    # ---- Update ---------------------------------------------------------

    def _confirm_home_run(self, now_s):
        """Release every runner only once the ball visibly clears the fence."""
        if (self.outcome != outcomes.HOME_RUN or self._hr_confirmed_s is not None
                or not _point_outside_wall(self._ball_shadow)):
            return
        self._hr_confirmed_s = now_s
        self._expire_baserunning(now_s, "home run confirmed")
        self._running_events.append(RunningEvent(now_s, "HOME RUN CONFIRMED"))
        # Lead runner first: each one behind trails the route just set for
        # the runner in front of him, and never passes it.
        ahead = None
        for route in sorted(self._circuits.values(), key=lambda r: r.start_base, reverse=True):
            runner_motion.run_home(route, now_s, ahead=ahead)
            if route.stopped_at_s is None:
                ahead = route

    def update(self, current_time):
        if self.start_time is None:
            self.start_time = current_time
        target_ms = current_time - self.start_time
        self._presentation_boundaries = []
        # Split at race events, independently of the host frame rate. The
        # recorder retains these exact poses instead of guessing the order
        # of two arrivals that happened within the same rendered frame.
        while self._elapsed < target_ms:
            boundaries = []
            if self._hr_fence_ms is not None and self._hr_confirmed_s is None:
                boundaries.append(self._hr_fence_ms)
            pull_up_s = self._first_pull_up_s()
            if pull_up_s is not None and self._first_base_held():
                boundaries.append(self._anim_ms(pull_up_s))
            run_through_s = self._first_base_run_through_end_s()
            if run_through_s is not None and self._post_fielding:
                boundaries.extend((self._anim_ms(self.runner.arrival_s), self._anim_ms(run_through_s)))
            if self.play_timing is not None and self.runner is not None and self._runner_stop_s is None:
                boundaries.append(self._anim_ms(self.runner.arrival_s))
            if self.play_timing is not None:
                boundaries.extend((self._anim_ms(self.play_timing.defense_s),
                                   self._anim_ms(self._first_base_call_s),
                                   self._go_done_ms))
                boundaries.extend(self._anim_ms(path.arrival_s) for path in self._base_approaches.values())
                if self._go_throw_start_ms is not None:
                    boundaries.append(self._go_throw_start_ms)
            if self._circuits:
                for rid, route in self._circuits.items():
                    if self._live_running or self._return_legs:
                        boundaries.extend(self._anim_ms(t) for _, t in route.touches())
                boundaries.extend(self._anim_ms(e.time_s) for e in self._running_events)
                if self._return_react_s is not None:
                    boundaries.append(self._anim_ms(self._return_react_s))
            next_event_ms = min((t for t in boundaries if self._elapsed < t < target_ms), default=target_ms)
            next_ms = min(next_event_ms, self._elapsed + MAX_UPDATE_STEP_MS)
            next_ms = self._prepare_rundown_step(next_ms)
            secured_before = self._secured
            retirements_before = len(self._retirements)
            self._advance_to(next_ms)
            if next_ms < target_ms and (next_ms == next_event_ms or self._secured != secured_before
                                       or len(self._retirements) != retirements_before):
                self._presentation_boundaries.append(self.presentation_frame())
        if self._elapsed != target_ms or target_ms == 0:
            self._advance_to(target_ms)

    def _advance_to(self, elapsed_ms):
        """Advance to a presentation instant, including exact race boundaries."""
        self._last_elapsed = self._elapsed
        self._elapsed = elapsed_ms
        dt_ms = max(0, self._elapsed - self._last_elapsed)
        self._prepare_return_coverage(self._elapsed / (1000*self.time_scale))

        # Re-target lean fielders against the live ball position. Magnitude
        # grows with play progress so they keep moving instead of snapping
        # to a single position at t=0 and freezing.
        self._update_lean_targets()

        # Step all fielders FIRST so per-outcome phase logic can override the
        # primary's position last (preventing the override from being eased
        # back the next frame).
        for f in self.fielders.values():
            path = self._base_approaches.get(f.role)
            chase = self._rundown
            if chase is not None and f.role == chase.holder:
                if chase.path is not None:
                    now_s = self._elapsed/(1000*self.time_scale)
                    f.pos[:] = _to_screen(*chase.path.position_at(now_s))
                    chase.velocity = chase.path.velocity_at(now_s)
                    f.current_speed_frac = math.hypot(*chase.velocity)/f.base_max_speed
            elif path is None:
                self._step_fielder(f, dt_ms, self._elapsed)
            else:
                pos_ft = (path.target if self._elapsed >= self._anim_ms(path.arrival_s)
                          else path.position_at(self._elapsed / (1000.0 * self.time_scale)))
                f.pos[:] = _to_screen(*pos_ft)

        # IN_PLAY, HOME RUN and FOUL flow through pitch_simulation now;
        # _update_hit handles the first two, _update_foul the scripted foul
        # playback. Legacy _update_groundout / _update_flyout are
        # unreachable from the live game but kept for any direct callers.
        if self.outcome == "FOUL":
            self._update_foul(self._elapsed)
        else:
            self._update_hit(self._elapsed)
        self._confirm_home_run(self._elapsed / (1000*self.time_scale))

        # Last word on where a defender may stand, after the per-outcome
        # phase logic has had its turn at writing positions directly (the
        # HOME RUN retreat eases `pos` rather than stepping toward a
        # target, and the post-catch flow pins fielders outright).
        self._contain_fielders()
        if self.outcome == "FOUL":
            self._contain_foul_fielders()
        self._continue_infield_running(self._elapsed / (1000*self.time_scale))
        self._read_the_drop(self._elapsed / (1000*self.time_scale))
        self._advance_runners(self._elapsed / (1000*self.time_scale))
        if self._secured:
            # Whatever play the ball is in, nobody is left on his lead.
            self._return_idle_leads(self._elapsed / (1000*self.time_scale))

        # Finishing rules:
        #   * Ball secured in flight (FLYOUT/GROUNDOUT branch): the
        #     post-catch sub-animation owns timing — finish once
        #     `_go_done_ms` has elapsed.
        #   * IN_PLAY ball lands and rolls (SINGLE/DOUBLE/TRIPLE): finish
        #     once secured and the runner has shown the first-base leg.
        #   * HOME RUN: finish after the ball lands and every runner gets home.
        if self._post_fielding:
            if self._go_done_ms is not None and self._elapsed >= self._go_done_ms:
                self.finished = True
        elif self._elapsed >= self.duration_ms:
            if self._needs_secure:
                if self._secured:
                    self.finished = (self.runner is None or self._elapsed >= self._anim_ms(
                        self.runner.arrival_s + GO_CATCH_HOLD_S))
            else:
                if self.outcome == "HOME RUN":
                    self.finished = self._elapsed >= self._anim_ms(
                        max(r.arrival_s for r in self._circuits.values()) + GO_CATCH_HOLD_S)
                else:
                    self.finished = True
        now_s = self._elapsed / (1000*self.time_scale)
        run_through_s = self._first_base_run_through_end_s()
        if run_through_s is not None and self._elapsed < self._anim_ms(run_through_s):
            self.finished = False
        if self._send_unresolved(now_s) or self._retouch_unresolved(now_s):
            # A runner still owing his base is a pending appeal: scoring,
            # the replay and Continue all wait for the retouch or the out.
            self.finished = False

    def _send_unresolved(self, now_s):
        control = self.baserunning
        return (self._inning_end_s is None and control.available(now_s))

    def _continue_infield_running(self, now_s):
        if self.play_timing is None or self._return_legs:
            return
        control = self.baserunning

        def live():
            # Any runner's queued send, not only the selected one's, or a
            # retreat the player has started, is still to be run.
            return bool(control.queued) or control.state == "returning"

        if self._first_base_retired:
            if control.mode == "manual" and now_s >= self.play_timing.defense_s:
                # Retire on the original event boundary, even when the
                # player waits before sending another runner. A later input
                # must never rewind the batter's already displayed route.
                self._circuits["B"].stopped_at_s = self.play_timing.defense_s
                self._runner_stop_s = self.play_timing.defense_s
            if now_s >= self.play_timing.defense_s and control.runner_id == "B":
                # Out at first: his queue goes and the keys pass back to the
                # lead runner still live, whose own queue stands. With
                # nobody left, control closes ("runner retired").
                control.selected_by_player = False
                self._sync_baserunning(now_s)
            if (self._two_outs or control.runner_id == "B"
                    or not live() or now_s < self.play_timing.defense_s):
                return
        ready_s = (self.play_timing.defense_s if self._first_base_retired
                   else max(self.play_timing.runner_s, self.play_timing.defense_s))
        if not live() or now_s < ready_s:
            return
        # The force has resolved. Possession is at its actual receiver;
        # the queued send now participates in an ordinary live return play.
        holder = self._cover_role or self._primary_role
        if self._go_throw_start_ms is not None:
            holder = next(iter(self._base_approaches))
        self._primary_role = holder
        self._begin_return_play()

    def _update_foul(self, elapsed):
        """One frame of a foul.

        A dead foul is its flight played out: a ground ball hopping to where
        it stops, a fly into the stands, or one into the net that stops there
        and drops down its face. A live one is the same flight with the
        defense allowed to catch it — the ordinary in-flight catch, so a foul
        fly is caught or dropped by exactly the reach, glove height and
        misplay roll a fair one is.
        """
        if self._post_fielding:
            # Caught: the catch hold and any tag-up play own the ball, as on
            # a fly ball out.
            self._render_post_fielding(elapsed)
            return
        if self._foul_dead_at_ms is not None:
            return  # down untouched, or dropped: it lies where it fell
        if self.shape == "GROUNDER":
            t = min(1.0, elapsed / max(1.0, self._foul_flight_ms))
            ground = self._flight_ground_point(t)
            self._ball = _arc_grounder(
                HOME, self._hit_end, self._grounder_peaks, t, ground=ground)
            self._ball_shadow = ground
            if t >= 1.0 and self._foul_grounder_reaches_net:
                self._hear_the_net()
            return
        stop = self._foul_net_stop
        if stop is not None and elapsed >= stop[1]:
            self._hear_the_net()
            # Stopped by the net: it falls straight down the face from the
            # height it hit at, under gravity.
            progress, stop_ms, height_ft, drop_ms = stop
            fall = min(1.0, (elapsed - stop_ms) / max(1e-6, drop_ms))
            ground = self._flight_ground_point(progress)
            self._current_flight_progress = progress
            self._ball = (ground[0],
                          ground[1] - height_ft * (1.0 - fall * fall) * FT_TO_PX_Y)
            self._ball_shadow = ground
            return
        phase = min(1.0, elapsed / max(1.0, self._anim_ms(self.flight_time_s)))
        t = self._flight_path_fraction(phase)
        self._current_flight_progress = t
        ground = self._flight_ground_point(t)
        self._ball = (ground[0], ground[1] - self._flight_lift_px(t))
        self._ball_shadow = ground
        if not self.live_foul:
            self._end_when_out_of_view(elapsed)
            return
        if self._check_in_flight_intercept():
            if self._secured_in_flight:
                self._render_post_fielding(elapsed)
            return
        if phase >= 1.0:
            self._foul_comes_down(elapsed)

    def _hear_the_net(self):
        """The ball reached the backstop net: one thud, as loud as it was hit."""
        if self._foul_net_heard:
            return
        self._foul_net_heard = True
        (ev_lo, ev_hi), (lo, hi) = NET_SOUND_EV_MPH, NET_SOUND_GAIN
        frac = max(0.0, min(1.0, (self.exit_velocity_mph - ev_lo) / (ev_hi - ev_lo)))
        self._sound_cues.append((CUE_NET, lo + (hi - lo) * frac))

    def take_sound_cues(self):
        """The sounds this play has made since the last call, as
        `(cue, gain)` pairs, oldest first. Collecting them empties the list.

        Cues rather than playback because this class is a simulation with no
        speaker: it is run out of sight with the foul animation off, replayed
        from frames, and swept thousands of times by the calibration tools,
        and none of those should make a sound. Whoever is showing the play
        collects them once a frame (`PitchSimulation._handle_hit_animation_phase`).
        """
        cues, self._sound_cues = self._sound_cues, []
        return cues

    def _end_when_out_of_view(self, elapsed):
        """A dead foul that has left the picture ends there.

        A pop fouled back over the net comes down 100-200 ft behind the plate,
        far below the bottom of the screen, and used to be flown for its whole
        hang time with nothing on screen. Presentation pacing only — the ball
        was foul from contact, so nothing is being decided here.
        """
        if self._foul_out_of_view:
            return
        width, height = VIEW_SIZE_PX
        r = BALL_RADIUS_PX
        def outside(point):
            return (point[1] > height + r or point[0] < -r or point[0] > width + r)
        if outside(self._ball) and outside(self._ball_shadow):
            self._foul_out_of_view = True
            self.duration_ms = min(self.duration_ms,
                                   int(elapsed + self._anim_ms(FOUL_DEAD_BALL_HOLD_S)))

    def _foul_comes_down(self, elapsed):
        """A live foul reached the ground untouched: a dead ball and a strike."""
        self._foul_dead_at_ms = elapsed
        self.foul_result = outcomes.FOUL_LANDED
        self._end_live_foul(elapsed, FOUL_DEAD_BALL_HOLD_S)

    def _foul_muffed(self, role):
        """Off the glove of a fielder who got to a foul fly.

        Still a dead ball and a strike — the batter stays at the plate — but
        it is an error in the scorebook, so the fielder wears the "!". Not
        through `_charge_error`: that is the error a batter *reaches* on, and
        `is_error` is what sends a play to REACHED ON ERROR.
        """
        f = self.fielders[role]
        self._ball = self._ball_shadow = (f.pos[0], f.pos[1])
        self._foul_dead_at_ms = self._elapsed
        self.foul_result = outcomes.FOUL_MUFFED
        self._error_role = role
        self._error_marked_at_ms = self._elapsed
        self._end_live_foul(self._elapsed, FOUL_MUFF_HOLD_S)

    def _end_live_foul(self, elapsed, hold_s):
        self.classified_outcome = "FOUL"
        self.duration_ms = int(elapsed + self._anim_ms(hold_s))
        # The play is dead. Whoever was going after it pulls up.
        for role in self._lean_excluded:
            f = self.fielders[role]
            f.target = (f.pos[0], f.pos[1])

    def _runs_bases(self):
        """Is this a play the runners run on? A fair ball, or a foul fly that
        was caught — which is a fly ball out, tag-ups and all."""
        return self.outcome in ("IN_PLAY", outcomes.HOME_RUN) or self._foul_caught

    def _foul_ball_gone(self):
        """A foul that came down in the seats is out of sight once it lands."""
        return (self.outcome == "FOUL" and self.foul_destination == park.STANDS
                and self._elapsed >= self._foul_flight_ms)

    def _contain_foul_fielders(self):
        """Keep the defense on the field on a foul: the rail and the net are
        walls. Only on fouls, so no fair ball's fielding can change."""
        for f in self.fielders.values():
            # The margin keeps the drawn body, idle sway included, this side.
            x, y = self._foul_point_in_play(f.pos)
            f.pos[0], f.pos[1] = x, y

    def _update_hit(self, elapsed):
        # Post-intercept sub-animations (the in-flight catch + the throw
        # to first on a fielded grounder) own ball rendering once the
        # catch fires — bypass the standard flight/ground branches.
        if self._post_fielding:
            self._render_post_fielding(elapsed)
            return

        in_flight = elapsed <= self.duration_ms

        if in_flight:
            # Two parameters, because the ball decelerates: `phase` is how
            # far through the flight time it is, `t` how far along the path
            # that puts it. The grounder's hop schedule still needs both —
            # its hops are spaced over the flight *time*, so a decelerating
            # ball takes equal-duration hops covering less and less ground.
            #
            # **The airborne ball needs only `t` now**, and that is a real
            # simplification rather than an oversight. The old sine had no
            # tie to position at all, so its apex had to be pinned to the
            # flight time by hand; an arc in the *path* is a function of
            # where the ball *is*, and where the ball is already carries the
            # deceleration. One fewer thing that can disagree with itself.
            phase = elapsed / self.duration_ms
            t = self._flight_path_fraction(phase)
            self._current_flight_progress = t
            ground = self._flight_ground_point(t)
            if self.shape == "GROUNDER":
                self._ball = _arc_grounder(HOME, self._hit_end,
                                           self._grounder_peaks, t, phase,
                                           ground=ground)
            else:
                self._ball = (ground[0], ground[1] - self._flight_lift_px(t))
            self._ball_shadow = ground
            # Keep first base covered as the play develops. `_primary_role`
            # can change mid-flight, and whoever it lands on has to be off
            # the bag — so the assignment is re-resolved rather than fixed
            # at setup. This is what turns the 1B around and sends them
            # back the instant they stop being the likely fielder.
            if self.shape == "GROUNDER" and not self._secured:
                self._route_first_base_cover(self._primary_role)
            # In-flight intercept check — any fielder reaching the ball
            # before it lands turns this into a FLYOUT or GROUNDOUT.
            #
            # **A ball on its way to the fence is checked like any other**,
            # and it is asked *before* the fence is, because the glove is in
            # front of the wall. This used to be suppressed outright for
            # wall candidates, on the grounds that they "pass every fielder
            # by design" — true of the coin flip that once picked them, which
            # also aimed the ball into a gap, and false of the carry model
            # that picks them now. Candidacy is `park.fence_verdict` off this
            # ball's own launch angle, exit velocity and bearing, so a fly
            # that carries 402 ft straight at the centre fielder is a wall
            # candidate, and the suppression made it an automatic extra-base
            # hit: measured over 2,500 balls in play, all 72 wall candidates
            # were doubles, and on 60 of them a fielder was standing inside
            # glove range of the ball at glove height while the catch check
            # was not allowed to run. What the viewer saw was the centre
            # fielder camped at the warning track and the ball dropping
            # through him.
            #
            # Nor is there anything left to defeat. A wall ball is *by
            # definition* one that reaches the fence below its 12 ft rim —
            # anything higher cleared it and is a home run — so it arrives at
            # glove height, and whether it is caught is the ordinary question
            # of whether somebody got there. About one in six still are not
            # (gappers and balls down the line), and those still carom.
            if self.outcome == "IN_PLAY" and not self._secured:
                if self._check_in_flight_intercept():
                    # Something happened at the ball this frame. Returning
                    # short-circuits the in-flight primary motion block
                    # below, which would otherwise reset the catcher's
                    # target to self._hit_end and pull the 1B away from the
                    # bag we just routed them to.
                    #
                    # Only a *catch* hands rendering to the post-catch flow.
                    # A ball that went through the fielder or off their glove
                    # is loose: its triggers truncated the flight, so the
                    # next frame takes the ball-on-ground path instead.
                    if self._secured_in_flight:
                        self._render_post_fielding(elapsed)
                    return
            # Nobody got to it, so the fence does. Wall-candidate
            # trajectories aim past the wall; this is what actually stops
            # the ball at the face and routes it through the wall-hit
            # classifier. No-op for non-wall-candidates.
            #
            # Last, because a fielder who reaches the ball reaches it in
            # front of the fence. Run before the catch check — where it
            # used to sit — it plants the ball at the wall and truncates
            # the flight on the crossing frame, and the check above would
            # then hand the carom to whichever fielder was standing at the
            # impact point.
            if self._is_wall_candidate and not self._wall_hit:
                self._maybe_trigger_in_flight_wall_impact()
        elif self._needs_secure:
            # SINGLE/DOUBLE/TRIPLE: stateful ball-on-ground physics — linear
            # friction + radial reflection off the wall, lazy-initialized
            # at the landing transition. Once secured, pin to fielder so
            # the ball stops cleanly in the glove. Otherwise integrate
            # forward and add a decaying-sin lift on top so the ball
            # visibly bounces a few times instead of looking like it's
            # stuck to the ground.
            if self._ball_pos is None:
                self._init_ball_on_ground()
            if self._secured:
                primary = self.fielders[self._primary_role]
                self._ball_pos[0] = primary.pos[0]
                self._ball_pos[1] = primary.pos[1]
                self._ball_v[0] = 0.0
                self._ball_v[1] = 0.0
                self._ball = (self._ball_pos[0], self._ball_pos[1] - self._secured_ball_lift_px)
            else:
                dt_ms = max(0.0, self._elapsed - self._last_elapsed)
                tau = elapsed - self.duration_ms
                self._step_ball_on_ground(dt_ms, tau)
                lift = self._current_bounce_lift(tau)
                self._ball = (self._ball_pos[0], self._ball_pos[1] - lift)
            self._ball_shadow = (self._ball_pos[0], self._ball_pos[1])
        else:
            # HOME RUN: ball is over the wall, no retrieval. Freeze at HR spot.
            self._ball = self._hit_end
            self._ball_shadow = self._hit_end

        if not hasattr(self, "_primary_start"):
            return

        # Primary fielder motion is split by outcome:
        #   HOME RUN — fielder retreats to a fixed wall spot; ball clears
        #     the wall, no live retrieval. Phase-tied cosine ease reads
        #     right because there's no chase.
        #   SINGLE/DOUBLE/TRIPLE — full-speed pursuit. Target is the
        #     projected landing during flight, then the live (rolling)
        #     ball after landing. The constant-velocity stepper (called
        #     in update()) handles motion — no phase-tied easing — so
        #     the fielder runs continuously and doesn't slow down to
        #     ball-watch before the bounce.
        primary = self.fielders[self._primary_role]
        if self.outcome == "HOME RUN":
            if in_flight:
                # Reaction delay before the OF turns and retreats to the wall.
                delay = primary.reaction_delay_ms
                move_window = max(1.0, self.duration_ms - delay)
                move_t = max(0.0, min(1.0, (elapsed - delay) / move_window))
                eased = 0.5 - 0.5 * math.cos(math.pi * move_t)
                cx, cy = _lerp(self._primary_start, self._primary_stop, eased)
                primary.pos[0] = cx
                primary.pos[1] = cy
        elif in_flight:
            # Most primaries route toward the landing during flight —
            # "full-speed pursuit" — and the pacing math ensures they
            # arrive late enough that they only intercept some of the
            # time (which is what produces a realistic hit/out split).
            #
            # The pitcher and catcher are the exception: their max
            # intercept radius (ROLE_MAX_INTERCEPT_DIST_PX) keeps them
            # close to home, but the target-to-landing override would
            # pull them 100 px past that on a routine grounder. For
            # those two, preserve the perp-foot intercept set by
            # _assign_in_play_targets so they stay near the mound /
            # plate and only convert genuine comebackers.
            #
            # A middle infielder chases the same way whether or not they
            # happen to be the primary — see `_route_in_flight_chase`.
            # Routing them here instead left the pair visibly
            # inconsistent on a ball up the middle: the SS ran 90 px at
            # it while the 2B, who was closer and had been picked as the
            # primary, pulled up at 52 px. The fielder nearest the ball
            # was the one who gave up on it.
            #
            # Everyone else gets the landing point clamped to their own
            # range cap — without that clamp this line silently undid
            # every cap, since it overwrites the routed intercept with
            # an unbounded sprint to the landing spot. `_pursuit_point`
            # applies that clamp and keeps a pulled-up fielder moving
            # with the play rather than frozen on the clamp point.
            #
            # On a ball nobody can catch, the landing spot is the wrong
            # place to stand: `_pick_retrieval_role` has already worked out
            # where on the roll this fielder actually meets the ball, and
            # this is the line that used to throw that answer away every
            # frame and send them to watch it land instead.
            if self._chases_in_flight(self._primary_role):
                self._route_in_flight_chase(primary)
            elif self._primary_role not in ("P", "C"):
                primary.target = self._pursuit_point(
                    primary, self._retrieval_point or self._hit_end)
        elif self._needs_secure and not self._secured:
            tau_now = elapsed - self.duration_ms
            # Reassign the primary to whichever fielder is geographically
            # closest to the live ball. Real baseball — once the ball is
            # rolling, the chase passes to whoever is closest, not to
            # whoever was originally routed during flight. Without this,
            # an IF tagged as primary for an in-flight grounder keeps
            # sprinting deep into the OF after the ball rolls past them,
            # while the OFs stand around watching (the bug reported).
            #
            # Pitcher and catcher are excluded from the post-landing
            # chase pool: a ball rolling 50 ft from the mound shouldn't
            # be the pitcher's responsibility, and the catcher only
            # comes off the plate for bunts/pop-fouls (covered by the
            # in-flight intercept gating). The chase belongs to the
            # position players.
            # Measured against the shadow, not the rendered ball. They are
            # the same point for a rolling ball and several feet apart
            # mid-hop, and what decides who is closest to the play is where
            # the ball is on the *field*.
            ball_ground = self._ball_shadow
            chase_pool = [r for r in self.fielders.keys() if r not in ("P", "C")]
            closest_role = min(
                chase_pool,
                key=lambda r: math.hypot(
                    self.fielders[r].pos[0] - ball_ground[0],
                    self.fielders[r].pos[1] - ball_ground[1],
                ),
            )
            if closest_role != self._primary_role:
                # Old primary stops sprinting — they go back to their
                # natural max_speed and standard decel; lean takes over.
                old = self.fielders[self._primary_role]
                old.max_speed = old.base_max_speed
                old.decel_radius_px = FIELDER_DECEL_RADIUS_PX
                self._lean_excluded.discard(self._primary_role)
                # New primary's "full speed" is their natural jittered max.
                # Read it off base_max_speed rather than max_speed — the
                # latter may still hold a paced-down intercept value.
                self._primary_role = closest_role
                self._primary_full_speed = self.fielders[closest_role].base_max_speed
                self._lean_excluded.add(closest_role)

            primary = self.fielders[self._primary_role]
            # Aim at the first point on the ball's path the primary can
            # reach, so they cut the ball off instead of trailing it —
            # charging it when it is coming at them, running to the spot
            # when it is not. Same straight-line-to-a-fixed-point logic
            # the lean-target chase uses; only the point is smarter.
            primary.target = self._chase_target(primary, tau_now)
            # Pacing was for the in-flight phase only — once the ball is on
            # the ground the fielder sprints to chase it down.
            primary.max_speed = self._primary_full_speed
            primary.decel_radius_px = SECURE_RADIUS_PX
            # Securing — any fielder within SECURE_RADIUS_PX of the ball
            # wins the race. With the closest-role reassignment above this
            # is usually the current primary, but a fielder activated by
            # the post-landing chase radius in _update_lean_targets can
            # also secure if their step happens to reach first.
            closest_dist = math.hypot(
                primary.pos[0] - ball_ground[0],
                primary.pos[1] - ball_ground[1],
            )
            for role, f in self.fielders.items():
                d = math.hypot(f.pos[0] - ball_ground[0],
                               f.pos[1] - ball_ground[1])
                if d < closest_dist:
                    closest_dist = d
                    closest_role = role
            # A ball over their head is not in their glove. Never bound
            # before, because the old hop schedule topped out at 26 px of
            # cosmetic lift; a real first bounce off a fly ball clears 7 ft,
            # and without this the centre fielder gloves it at the top of
            # its arc.
            in_reach = (self._ball_shadow[1] - self._ball[1]
                        <= GLOVE_REACH_FT * FT_TO_PX_Y)
            if (closest_dist < SECURE_RADIUS_PX and in_reach
                    and self._elapsed >= self._misplay_recovered_at_ms):
                self._secured = True
                self._secured_at_ms = self._elapsed
                # A pickup can be at glove height. Keep that height while
                # waiting for the batter to finish the first-base leg;
                # pinning to the defender's ground point would drop the
                # ball abruptly on the frame after it was secured.
                self._secured_ball_lift_px = max(0.0, self._ball_shadow[1] - self._ball[1])
                if closest_role is not None and closest_role != self._primary_role:
                    self._primary_role = closest_role
                # Resolve *before* standing anyone down. On an infield
                # grounder this schedules the throw and names the cover
                # man, and `keep_at_bag` then has to spare them — sending
                # the whole defense home first left the throw arcing to an
                # empty bag. Everyone else is reset because without it the
                # remaining frames still show the pitcher / cutoff IF /
                # unused secondaries running at stale targets, which reads
                # as them not noticing the play is over.
                if self.outcome == "IN_PLAY" and self.classified_outcome is None:
                    self._resolve_extra_bases()
                self._stand_down_non_primary(keep_at_bag=self._post_fielding)

    @property
    def fielder_role(self):
        """Who ended up with the ball, or None if nobody did.

        Deliberately gated on `_secured` rather than just reporting
        `_primary_role`: the primary is a *routing* assignment that exists
        from the first frame and changes as the play develops, so reading it
        unconditionally would record a fielder for balls that were never
        fielded at all — exactly the rows a fielding aggregate must not
        count.
        """
        return self._primary_role if self._secured else None

    # ---- Draw -----------------------------------------------------------

    @property
    def banner_ready(self):
        """A home run is resolved at the fence, before the optional base tour."""
        return self.finished or self._hr_confirmed_s is not None

    def _first_base_run_through_end_s(self):
        route = self._circuits.get("B")
        if (self.shape == "GROUNDER" and self.runner is not None and route is not None
                and route.target_base == 1 and not route.returning):
            return self.runner.arrival_s + GO_CATCH_HOLD_S
        return None

    @property
    def can_continue_early(self):
        """A resolved play may continue once its required motion is visible.

        Every ground-ball first-base sprint runs through the bag. The shared
        close-play threshold also retains both arrivals on other races.
        """
        if self.finished:
            return False
        run_through_s = self._first_base_run_through_end_s()
        if run_through_s is not None and self._elapsed < self._anim_ms(run_through_s):
            return False
        now_s = self._elapsed / (1000*self.time_scale)
        if self._send_unresolved(now_s) or self._retouch_unresolved(now_s):
            return False
        if self.outcome == "HOME RUN":
            return self._hr_confirmed_s is not None
        if self.outcome == "FOUL" and not self._foul_caught:
            # A strike once it is dead: from contact for most fouls, and from
            # the moment it lands or is dropped for a live one. A caught one
            # is a fly ball out, and waits like one.
            return not self.live_foul or self._foul_dead_at_ms is not None
        if self._inning_end_s is not None:
            return self._elapsed >= self._anim_ms(self._inning_end_s)
        if self._return_race is not None:
            now_s = self._elapsed / (1000*self.time_scale)
            race = self._return_race
            settled = all(r.stopped_at_s is not None or now_s >= r.arrival_s
                          for r in self._circuits.values())
            return (settled and now_s >= self._return_legs[-1].arrival_s
                    and (race.margin_s is None or abs(race.margin_s) >= infield_timing.BANG_BANG_S))
        others_settled = (self._inning_end_s is not None or all(
            self._elapsed >= self._anim_ms(r.arrival_s) for rid, r in self._circuits.items() if rid != "B"))
        return (others_settled and self.play_timing is not None
                and self.classified_outcome == "GROUNDOUT"
                and self.play_timing.margin_s >= infield_timing.BANG_BANG_S
                and self._elapsed >= self._anim_ms(self.play_timing.defense_s))

    def skip_remaining(self):
        """End the resolved play at its current pose, without advancing time."""
        if not self.can_continue_early:
            return False
        self.finished = True
        return True

    def runner_frame(self, elapsed_ms):
        """Read the runner at any instant without advancing ball/fielders."""
        from strikefactor.gameplay.fielding_record import RunnerFrame

        if self.runner is None:
            if self.outcome == "FOUL":
                # The field's plate and player markers are enlarged. This
                # cosmetic box offset keeps the batter beside the plate;
                # it never enters the 90-foot runner timing or geometry.
                side = 1 if self._runner_handedness == "L" else -1
                return RunnerFrame((HOME[0] + side * 18, HOME[1] + 4), False)
            return None
        runner_s = elapsed_ms / (1000.0 * self.time_scale)
        if self._first_base_run_through_end_s() is not None or self._live_running or (self.outcome == "IN_PLAY" and
                                  (not self._post_fielding or self.baserunning.mode == "manual")):
            return self._circuit_frame("B", runner_s)
        if self._runner_stop_s is not None:
            runner_s = min(runner_s, self._runner_stop_s)
        reached_first = (elapsed_ms >= self._anim_ms(self.runner.arrival_s)
                         and (self._runner_stop_s is None or self._runner_stop_s >= self.runner.arrival_s))
        if reached_first:
            # Compare discrete events on their scheduled clock. Dividing
            # animated ms back to seconds can lose one float ULP at arrival.
            runner_s = max(runner_s, self.runner.arrival_s)
        return RunnerFrame(_to_screen(*self.runner.position_at(runner_s)), reached_first)

    def _circuit_frame(self, rid, now_s):
        from strikefactor.gameplay.fielding_record import RunnerFrame
        route = self._circuits[rid]
        run_through = rid == "B" and self._first_base_run_through_end_s() is not None
        motion_s = now_s
        if run_through and abs(motion_s-self.runner.arrival_s) < 1e-12:
            motion_s = self.runner.arrival_s
        out_s = route.stopped_at_s
        if run_through and self._first_base_retired and self.play_timing is not None:
            out_s = self.play_timing.defense_s
            now_s = min(now_s, out_s)
        if self._inning_end_s is not None:
            now_s = min(now_s, self._inning_end_s)
        if self._runner_stop_s is not None and rid == "B":
            now_s = min(now_s, self._runner_stop_s)
        # Match discrete bag contacts despite a floating-point round-trip
        # through presentation milliseconds (not a frame-sized grace period).
        for _, t in route.touches():
            if abs(now_s-t) < 1e-12:
                now_s = t
        base = route.base_at(now_s)
        state = ("out" if out_s is not None and motion_s >= out_s
                 else "holding" if now_s >= route.arrival_s and base != 4
                 else "leading" if route.on_lead(now_s) and not route.pieces
                 else "returning" if route.returning or route.on_lead(now_s)
                 else "scored" if base == 4
                 else "sliding" if now_s >= route.arrival_s - 0.25 and route.target_base > 1 else "running")
        # Retiring the batter ends legal movement at the original out time.
        # His ground-ball sprint still carries through first in the picture,
        # including after a third out; it awards no additional base contacts.
        point = self.runner.position_at(motion_s) if run_through else route.position_at(now_s)
        reached_first = motion_s >= self.runner.arrival_s if run_through else base >= 1
        return RunnerFrame(_to_screen(*point), reached_first, rid, base, route.target_base, state)

    def presentation_frame(self):
        """Copy only visible state; no game references or mutable fielder data."""
        from strikefactor.gameplay.fielding_record import FielderFrame, FieldingFrame

        fielders = []
        error = None
        now_s = self._elapsed / (1000*self.time_scale)
        holder_role = None
        for leg in self._return_legs:
            if now_s < leg.release_s or leg.thrower == leg.receiver:
                holder_role = leg.thrower
                if now_s <= leg.arrival_s:
                    break
            if now_s < leg.arrival_s:
                holder_role = None
                break
            holder_role = leg.receiver
        for f in self.fielders.values():
            x, y = f.pos
            if (f.role not in self._base_approaches and math.dist(f.target, f.pos) < 2.0
                    and not (self._rundown is not None and f.role == self._rundown.holder)):
                y += math.sin(self._elapsed * SWAY_FREQUENCY + f.sway_phase) * SWAY_AMPLITUDE
            dx, dy = self._ball[0] - x, self._ball[1] - y
            length = math.hypot(dx, dy) or 1.0
            fielders.append(FielderFrame(f.role, (x, y), (x + 6 * dx / length, y + 6 * dy / length)))
            if f.role == holder_role:
                fielders[-1] = FielderFrame(f.role, (x, y), self._ball)
            if f.role == self._error_role and self._error_mark_alpha() > 0:
                since = self._elapsed - self._error_marked_at_ms
                rise = ERROR_MARK_RISE_PX * min(1.0, since / max(1e-6, self._anim_ms(ERROR_MARK_POP_S)))
                error = (x, y - ERROR_MARK_OFFSET_PX - rise, self._error_mark_alpha())
        distance = None
        if self.hr_distance_ft is not None and self._hr_distance_alpha() > 0:
            distance = (self.hr_distance_ft, self._hit_end[0], int(self._hit_end[1]) - 28,
                        self._hr_distance_alpha())
        runner = self.runner_frame(self._elapsed)
        call = None
        if (self.play_timing is not None and not self._force_turn
                and self._elapsed >= self._anim_ms(self._first_base_call_s)):
            call = ("OUT" if self._first_base_retired else "SAFE", self.play_timing.margin_s)
        others = tuple(self._circuit_frame(rid, self._elapsed / (1000*self.time_scale))
                       for rid in self._circuits if rid != "B")
        base_call = None
        if self._return_race is not None:
            race = self._return_race
            now_s = self._elapsed / (1000*self.time_scale)
            route = self._circuits[self._return_runner]
            if route.stopped_at_s is not None and race.tag_s is not None and now_s >= race.tag_s:
                base_call = ("OUT", race.base, race.tag_margin_s)
            elif race.kind == "appeal":
                if not self._owes_retouch(self._return_runner, now_s) and route.stopped_at_s is None:
                    base_call = ("SAFE", race.base, race.margin_s)
            elif route.stopped_at_s is None and now_s >= route.arrival_s:
                base_call = ("SAFE", route.target_base, race.margin_s)
            elif not route.returning and route.base_at(now_s) >= race.base:
                base_call = ("SAFE", race.base, race.margin_s)
        if base_call is None and self._last_base_call is not None:
            verdict, base, margin, called_s = self._last_base_call
            if now_s < called_s + GO_CATCH_HOLD_S:
                base_call = (verdict, base, margin)
        control = self.baserunning
        send = None
        now_s = self._elapsed / (1000*self.time_scale)
        if control.available(now_s):
            route = self._circuits[control.runner_id]
            retreat = self._retreat_destination(now_s)
            hold = retreat is None and (control.pending_base is not None or
                                        self._manual_settled_s(now_s) is not None)
            if hold:
                retreat = route.target_base
            send = (control.runner_id, control.state,
                    control.remaining(now_s) if control.closes_s is not None else None,
                    route.target_base, self.send_key_name, retreat, self.retreat_key_name,
                    self._send_destination(now_s), control.pending_base, hold,
                    self.select_key_name if len(self._controllable_runners(now_s)) > 1 else None,
                    tuple(p.base for p in route.pieces if route.returning and
                          p.arrival_s > now_s and p.arrival_s <= p.cutoff_s and p.base != route.target_base))
        owed = tuple((rid, duty.base) for rid, duty in sorted(self._duties.items())
                     if self._owes_retouch(rid, now_s))
        gone = self._foul_ball_gone()
        return FieldingFrame(self._elapsed, tuple(self._ball), tuple(self._ball_shadow),
                             not self._ball_behind_wall() and not gone,
                             not _point_outside_wall(self._ball_shadow) and not gone,
                             tuple(fielders), error, distance, runner, call, others, base_call, send, owed)

    def draw(self, screen):
        from strikefactor.ui.fielding_renderer import draw_frame
        draw_frame(screen, self.presentation_frame())
        # A foul can be skipped with any key once it is dead, but the prompt
        # waits for the banner: on most fouls that is from contact, and a
        # prompt over the whole flight would only be in the way.
        if self.banner_fired or (self.can_continue_early and self.outcome != "FOUL"):
            self._draw_continue_prompt(screen)

    def _draw_continue_prompt(self, screen):
        if self._prompt_font is None:
            self._prompt_font = pygame.font.SysFont(None, 28, bold=True)

        # Subtle pulse so the prompt is unmistakably interactive.
        pulse = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(self._elapsed * 0.005))
        text = "PRESS ANY KEY OR CLICK TO CONTINUE"
        body = self._prompt_font.render(text, True, (235, 235, 235))
        shadow = self._prompt_font.render(text, True, (0, 0, 0))
        body.set_alpha(int(255 * pulse))
        shadow.set_alpha(int(200 * pulse))

        screen_rect = screen.get_rect()
        # Leave home plate and the stationary foul batter visible above it.
        rect = body.get_rect(center=(screen_rect.centerx, screen_rect.bottom - 20))
        screen.blit(shadow, rect.move(2, 2))
        screen.blit(body, rect)

    def _error_mark_alpha(self):
        """Fade ramp for the error "!": 1 through the hold, then down.

        Split out from the draw for the same reason `_hr_distance_alpha` is:
        *when the mark is on screen* becomes one pure expression that can be
        tested without a display.
        """
        if self._error_marked_at_ms is None:
            return 0.0
        since = self._elapsed - self._error_marked_at_ms
        if since < 0.0:
            return 0.0
        hold = self._anim_ms(ERROR_MARK_HOLD_S)
        if since <= hold:
            return 1.0
        return max(0.0, 1.0 - (since - hold) / self._anim_ms(ERROR_MARK_FADE_S))

    def _hr_distance_alpha(self):
        """Reveal ramp for the distance readout: 0 until it appears, then
        up to 1 over the fade.

        Nothing until the ball is down, then a beat, then fade up — see
        HR_DISTANCE_REVEAL_DELAY_MS. It used to fade in at 70% of the
        flight, which put the number on screen while the ball was still
        on its way to the wall and gave away how far it was going to go
        before it had gone there.

        Split out from the draw so *when the number appears* is one pure
        expression, testable without a display.
        """
        since_landing = self._elapsed - self.duration_ms
        if since_landing < HR_DISTANCE_REVEAL_DELAY_MS:
            return 0.0
        return min(1.0, (since_landing - HR_DISTANCE_REVEAL_DELAY_MS)
                   / HR_DISTANCE_FADE_MS)
