"""Slow-motion replay of the last swing: bat path, contact point, timing.

The game tells a player *what* happened to a swing and never *why*. The three
facts that decided it — when the bat arrived, where it was, and where the ball
was at that instant — were each computed for one frame and discarded. This
draws them.

`review_views.SwingView` owns this renderer. `trigger()` prepares the
record's geometry and `render_review()` samples it at the workspace's pitch
time. The workspace owns playback, camera controls and modal input; this
renderer draws only the swing, the ball it hit, and its diagnostics using
`gameday_theme`.

**Three views, one source.** SIDE looks down the world x axis, so the
horizontal screen axis is `y` (feet from the plate) and the timing error
appears as literal horizontal separation between barrel and ball — that is the
whole reason this view exists. OVERHEAD looks down z and shows the barrel
sweeping across the plate, which is where pull-versus-oppo contact reads.
UMPIRE looks up the y axis from behind the plate, the way the player faces the
pitch, and is where *location* reads: whether the barrel got down to the
ball's height and out to its side of the plate, against the zone the pitch was
called in. All three project from the same world-feet models, so they cannot
tell different stories.

**Both views are seen from a real place, and both used to be mirror images of
it.** The world's `+x` is the third-base side (a right-hander's spine is at
`+bat_path.SPINE_OFFSET_FT`, and a right-hander stands at third). A camera on
that line sees the pitcher on its *left* and the catcher on its right, and a
camera above the field sees third base on the left — which is why `_project`
orients its horizontal axis
rather than taking `y` and `x` as they come. Drawn the other way the SIDE view
was a first-base camera captioned as a third-base one, and the OVERHEAD view
put `+x` on the right under a label reading `<- 3B`, i.e. a bird's eye from
underneath the infield. Nothing about a swing is symmetric, so a mirrored
replay quietly reverses which way the batter is turning.

**The SIDE camera changes sides with the batter** (`_side_camera_x`): it stands
down the first-base line for a right-hander and the third-base line for a
left-hander, which in both cases is the hitter's **open** side. Fixed on one
line — as it was — it was the open side for one hand and the *closed* side for
the other, and those are not two renderings of the same swing. From behind the
hitter the hands travel away from the camera, the barrel spends the swing
hidden behind the body, and the ball comes in over the batter's back, so every
quantity this view exists to show (how far out front contact was, whether the
barrel got on plane, the daylight between bat and ball) is a foreshortened
guess. It is the same reason a broadcast's swing camera and a hitting coach's
phone are both on the open side. OVERHEAD does *not* flip: a bird's eye has no
open side, and keeping 3B left / 1B right shared with the hit animation means
the spray ray reads the same way in both.

**SIDE and OVERHEAD are deliberately separate from the game's camera.** The
`UmpireCamera` is a perspective projection from behind the plate; a bat path
seen from there sweeps almost entirely toward the viewer, which is exactly the
axis the timing analysis is about. Those two are plain orthographic
feet-to-pixel maps, and the conversion happens in one place (`_project`, via
`_screen_ft`) so no drawing code ever handles a raw pixel scale.

**UMPIRE is the game's camera, on purpose.** It stands where `DEFAULT_CAMERA`
stands — 30 ft behind the plate, eye at the zone's midpoint — and keeps its
perspective, so the pitch comes in growing exactly as it did in the at-bat and
the zone sits where the player is used to judging it. Being 30 ft back, the
perspective is mild near the plate (the loaded bat, ~4 ft behind it, is drawn
15% larger), but it is the depth cue that lets a bat sweeping toward the
viewer read as one. It takes the camera's *position* and not its pixel
scales: `DEFAULT_CAMERA` draws a foot 22% wider than it draws one tall (its
zone is 130 x 150 px for 17 x 24 in), and a rigid bat turning under that
stretch changes length as it turns.

**A foot is a foot in every direction, in both views.** Each view has one
scale, shared by its two axes (`_fit_isotropic`): the axis with the least room
per foot sets it, and the other is widened about its centre until it fills its
side of the rect. It used to be two scales per view — the range framed along
each axis was simply stretched across the rect — and the OVERHEAD picture was
fitting 11 ft of width into 1072 px and 14 ft of depth into 340, a 4:1 squash
that drew the swing's round arc as a flattened ellipse and a bat lying across
the plate at four times the length of one pointing at the mound. SIDE carried
the same fault at 1.6:1. The isotropic OVERHEAD window shows some 30 ft of
field either side of the plate, so the batter's boxes and the foul lines are
drawn in it — that is what makes the width read as a field rather than as the
picture having shrunk, and it puts the spray ray's fair-or-foul against the
lines it is a verdict about. UMPIRE keeps the one scale too, stated at the
plate; perspective is the single, deliberate exception, and the radii of the
ball and the bat shrink with distance by the same factor as their positions
(`_depth_scale`), so a touch in the world is still a touch on the screen.

**The clip ends when the bat and the ball met, not when the barrel arrived.**
Those are two different instants on any swing that was not squared up:
`bat_arrival_s` is a fact about the swing alone, while `bat_contact`'s sweep is
free to find the two at their closest anywhere in the arc, and on a mistimed
swing it does — up to ~25 ms of pitch time away, which at 101 mph is six feet
of ball. Running to the first while marking the second put a bat, a ball and a
crosshair in three different places on the one frame the player actually
studies, which is what made a HOME RUN look like a whiff. See
`SwingRecord.contact_time_s`.

**A swing that missed names neither instant, so it runs to the plate.** There
was no meeting to freeze on, and the fallback — the barrel's arrival — is a
fact about the bat alone: on an early miss the ball is still feet out in front
there, so the clip stopped with the pitch hanging in mid-air, which is the one
frame nothing can be read off. Followed to the plate the pitch finishes, the
swing carries into its follow-through beside it, and the ball the batter missed
is last seen where the call is made. `SwingRecord.clip_end_s` owns the choice;
the crosshair still marks the barrel's arrival and `_draw_missed_ball` outlines
the ball as it was at that same moment, so the instant the panel reports is
still on screen.

**After its frame the clip runs on.** The frame — contact, or on a miss the
plate — is still the one the clip is built around: the transport holds on it
(`SwingView`), and every diagnostic appears there. Then two things finish.

*The ball.* Struck, it leaves on the flight the animation flew
(`SwingRecord.flight`, a `batted_flight.BattedFlight`): the same curved track,
arc and pacing, started from the contact point rather than from the plate, and
followed until it first touches something — the ground where it lands, a
grounder's first bounce, the foot of the backstop net, or the face of the
outfield wall — and no further. Every ball ends the same way, whoever caught
it: a fly is followed to where it was coming down, not cut off where a glove
took it. The wall is drawn in every view (`_draw_fence`), from where the ball
was struck as the field lays it out from the plate, so a home run is seen to
clear it and a ball off the wall stops against it. Missed, the ball carries on
into the mitt. The views are framed on a few feet of plate, which a 100 mph ball leaves
in a tenth of a second, so once the ball is away **each camera pulls back** to
hold the plate and the ball together (`_compute_flight_frame`). The pull-back
is a function of the clip time alone, so a scrubbed frame and a played one are
the same picture, and at the frame it is exactly the swing's own framing.

*The bat.* The engine's swing stops 70 ms past contact with the barrel pointed
at the mound, because that is as far as anything is graded. Drawn there for
the seconds a fly ball hangs, it read as a swing frozen halfway. From the
frame on, the bat carries on into a finish (`bat_path.SwingFinish`): the
barrel keeps the speed it had and wraps over the lead shoulder to rest across
the back. Up to the frame it is the engine's bat exactly, so nothing the
player is graded on is drawn differently. The clip runs until the later of
the two has come to rest.

**One clock, the workspace's.** The clip's length is the length of the slice
it shows, in pitch time, and the transport plays it at the speed it was asked
for — so the swing sweeps at one rate on every timing, and a clip with more
pitch to show simply runs longer. A fixed wall-clock duration, divided out by
whatever window the swing needed, once made the rate a function of the swing:
the clips with most to show played fastest.

**The bat and the ball touch, and it took a model change to make that true.**
Difficulty forgiveness once enlarged the collision solid invisibly, so the
engine could award a hit while the real bat and ball had daylight between
them. It now slides the swing in time and, for a bounded near miss, translates
the whole swing visibly in x/z before a strict physical re-sweep. The frozen
contact frame therefore always contains a real intersection.

**The bat drawn is the bat that was swept.** `SwingRecord.swing_launch_s`
carries the timing shift and `bat_swing()` carries the rigid spatial shift.
The timing readouts stay on what the player actually did (`signed_timing_ms`),
so the panel reports the real error while the picture shows the swing the
engine graded. Those are two different true things and this view needs both.

**The ball is drawn unclamped.** The engine tests contact against a ball frozen
at the plate (see `swing_record`), but the pitch model keeps describing a real
ball for the few feet past it, and on a late swing that extrapolation *is* the
finding. Drawing the clamped ball would show every late swing meeting the ball
exactly at the plate, which is the one thing that cannot have happened.
"""


import math

import pygame

from strikefactor import config, outcomes
from strikefactor.gameplay import bat_contact, bat_path, batted_flight, park, spray
from strikefactor.ui import gameday_theme as gdt
from strikefactor.utils.pitch_physics import DEFAULT_CAMERA

# How much of the pitch to replay before the bat starts moving. The whole
# flight is ~0.4 s and the bat is only present for the last 0.15, so starting at
# release would spend most of the replay on an empty screen. Anchored to the
# swing's *launch* rather than measured back from the end, so the bat can never
# pop into existence already mid-arc however the swing was timed.
_PRE_SWING_S = 0.03
# **The pitch ends at contact, with no tail.** Letting the *pitch* carry on
# past the barrel for a moment looks free, but at 93 mph even 60 ms of tail
# drags it eight feet past the contact marker, so the frame the player studies
# would show the bat and the ball in different places. What carries on after
# contact is the *batted* ball, which starts on the contact point and is
# followed until it first touches the ground or the wall (`BattedFlight.end_s`).
#
# A pitch that was missed carries on past the plate after its frame, into the
# catcher's mitt about this far behind the plate's front edge, and stops there
# — or where the clip already had it, on a swing so late the ball was past the
# mitt when the barrel arrived. The plate is 1.42 ft deep and a catcher sets
# up a couple of feet behind its point.
_MITT_DEPTH_FT = -3.5
# How far ahead of the ball the pull-back frames, in seconds of flight, so the
# ball is not pinned to the edge of the picture it is leaving. Ramped in from
# nothing at contact (`_flight_frame_span_s`), or the frame would jump the
# instant the ball left the bat.
_FLIGHT_FRAME_LEAD_S = 0.08
# Room around the ball's flight in the pulled-back frame: a share of the
# flight's own extent, plus up to a fixed margin. Both start from nothing at
# contact, for the same reason as the lead.
_FLIGHT_FRAME_MARGIN_FRAC = 0.10
_FLIGHT_FRAME_MARGIN_FT = 1.5
# The grid the pull-back's running extents are measured on, in seconds of
# flight (`_compute_flight_extents`). Fine, because a grounder touches the
# grass for an instant between hops and the bat sweeps a yard in a hundredth
# of a second; on a coarse grid the frame caught those extremes only when the
# current instant happened to fall on them, and zoomed back in as it passed.
_FLIGHT_FRAME_STEP_S = 0.002
# ...up to this many rows. A pop-up hangs for six seconds, and its arc is
# smooth enough that a coarser grid misses nothing worth a frame.
_FLIGHT_FRAME_ROWS = 1500
_FLIGHT_TRAIL_LEN = 40
# A ball 200 ft away in a pulled-back frame is a fraction of a pixel; drawn
# true it vanishes. The flying ball is drawn at least this big.
_FLIGHT_BALL_MIN_PX = 3

_VIEW_SIDE = 0
_VIEW_OVERHEAD = 1
_VIEW_UMPIRE = 2
# TAB order. UMPIRE is appended rather than slotted in, so the first press
# still lands on OVERHEAD for anyone who learned the two-view toggle.
_VIEWS = (_VIEW_SIDE, _VIEW_OVERHEAD, _VIEW_UMPIRE)
CAMERA_NAMES = ("SIDE", "OVERHEAD", "UMPIRE")

# --- The umpire camera -------------------------------------------------------
# Read off the game's own camera rather than restated, so the replay stands
# where the at-bat did if that camera is ever recalibrated.
_UMP_CAM_DIST_FT = DEFAULT_CAMERA.cam_dist
_UMP_EYE_Z_FT = DEFAULT_CAMERA.cam_height
# Margin around what the frame has to hold, in feet at the plate. Height binds
# this view's scale, so the margin is a direct cost: at 1.5 ft (the depth
# margin) the swing would be drawn a fifth smaller for empty sky.
_UMP_MARGIN_FT = 0.5
# How far the foul lines are drawn: to the corner of an ordinary park. Seen
# from behind the plate they run off toward the horizon, and the view's clip
# trims them wherever they leave the frame.
_UMP_FOUL_LINE_FT = 330.0
# A ball fouled straight back comes at this camera. Nearer than this to the
# plate (in depth) it is not framed: the pull-back would otherwise chase it to
# an enormous frame as it fills the lens, where a camera simply lets it fly
# past. Within `_UMP_NEAR_PLANE_FT` of the lens it is not drawn at all.
_UMP_FRAME_NEAREST_Y_FT = -15.0
_UMP_NEAR_PLANE_FT = 2.0

# --- The outfield wall -------------------------------------------------------
# `park`'s fence, drawn in every view so a home run is seen to clear it and a
# ball off the wall to stop against it (`_draw_fence`). Points along it from
# pole to pole: enough to keep the ellipse round with the whole of it framed.
_FENCE_SAMPLES = 64
# From the side the wall is the one place on it the ball meets, drawn as a
# block this deep — about what padding on a block wall is — and never thinner
# than a few pixels, which at the scale a 400 ft flight is framed at a foot
# and a half would otherwise be.
_FENCE_THICKNESS_FT = 1.5
_FENCE_MIN_PX = 4
# **It comes in after the frame, over this many seconds of the tail.** From
# behind the plate the wall is a band across the horizon, and the umpire's
# eye is at the middle of the zone — so at the frame the player studies, it
# would cut straight across the zone the swing is read against. It is scenery
# for the flight, and arrives with it.
_FENCE_FADE_S = 0.25
_FENCE_FILL = (34, 34, 34)
_FENCE_SIDE_FILL = gdt.DIM_SOFT

# --- Field of view, in feet --------------------------------------------------
# These are the ranges each view *must* hold; `_fit_isotropic` then widens
# whichever axis has room to spare so both share one scale. Depth is framed per
# swing (`_compute_depth_range`) rather than fixed: contact ranges from about
# 11 ft out front on a badly early swing to 11 ft deep on a late one, and any
# single window wide enough for both squeezes the ordinary swing into the
# middle sixth of the view.
_SIDE_Z_RANGE = (0.0, 7.5)   # the loaded barrel tip sits at ~7 ft
_OVER_X_RANGE = (-5.5, 5.5)
# How far the spray ray is drawn, in feet. Long enough to leave the framed box
# from anywhere inside it, so the ray reads as a direction rather than as a
# segment with a meaningful end; the view's own clip trims it, and the label
# sits where the ray leaves the frame (`_draw_spray`), not at this end.
_SPRAY_RAY_FT = 40.0
# Points along that ray. The flown track is a quadratic, so a handful of
# segments draws it smoothly; the bend is worth having because it is not
# uniformly small. Over the drawn 40 ft it is 2-4 inches on a 380 ft fly and
# **2.4 ft on a 110 ft foul**, since the drift goes as the square of the
# fraction of the carry covered — and the short balls are most of what this
# view is opened to look at.
_SPRAY_TRACK_SAMPLES = 12
_DEGREE = "\u00b0"
# The depth window is what the frozen frame draws, plus this margin. It stands
# on the OVERHEAD view's *short* axis and so sets that picture's scale
# directly: at the old 4 ft margin over a (-5, 9) floor it was 14 ft deep in
# 340 px, 24 px/ft, and a bat was a 67 px sliver. The swing's own path is part
# of what is framed (the load pose puts the barrel nearly 4 ft behind the
# plate), so the floor only has to guarantee the plate and its surrounds.
_DEPTH_MARGIN_FT = 1.5
_MIN_DEPTH_RANGE = (-4.0, 5.0)
_FRAME_TRACK_SAMPLES = 24

_STRIKE_ZONE_Z = (config.ZONE_BOTTOM_FT, config.ZONE_TOP_FT)
_STRIKE_ZONE_X = (-0.708, 0.708)   # 17 in
# The plate and the boxes beside it, from the MLB field diagram: the plate is
# 17 in across and 17 in from its front edge to the apex; each batter's box is
# 4 ft by 6 ft, 6 in off the plate's edge and centred on the plate's centre
# line. OVERHEAD only, where the isotropic window has the room for them.
_PLATE_DEPTH_FT = 1.42
_BATTERS_BOX_W_FT = 4.0
_BATTERS_BOX_L_FT = 6.0
_BATTERS_BOX_GAP_FT = 0.5

_TRAIL_LEN = 26
# Enough samples to keep the barrel's path round through the finish, where it
# sweeps three-quarters of a turn in under half a second.
_BAT_TRACK_LEN = 48

# --- The shape of a bat ------------------------------------------------------
# Drawn as a line, a bat is a line. It is drawn instead as a *swept sphere of
# varying radius*, which is what a bat is — and which gives the rounded end cap
# and the knob flare for free rather than as two special cases — sampled from
# `bat_path.BAT_PROFILE_IN`: fraction of the way from the knob to the tip,
# against the real radius there in inches.
#
# The profile lives in `bat_path` rather than here because `bat_contact` sweeps
# the same radii against the ball. One profile, or the bat the player is graded
# by is a different object from the bat they are shown.
#
# Radii are stated in **inches and scaled**, never set as a pixel width: each
# view frames a different number of feet and reframes depth per swing, so one
# pixel width is a different real bat in each view. They go through the same
# `_projected_radius` as everything else, which is only honest because the
# projection is isotropic — under the old per-axis scales a bat lying across
# the OVERHEAD view was a needle a quarter as thick as one pointing up it.
_BAT_PROFILE_IN = bat_path.BAT_PROFILE_IN
_BAT_RENDER_SAMPLES = 96
# The stations every bat is sampled at: an even sweep plus the profile's
# own breakpoints, so the taper's corners survive the resampling. Constant,
# so it is built once rather than per bat per frame.
_BAT_BASE_FRACTIONS = frozenset(
    [i / (_BAT_RENDER_SAMPLES - 1) for i in range(_BAT_RENDER_SAMPLES)]
    + [frac for frac, _ in _BAT_PROFILE_IN])
_BAT_SORTED_FRACTIONS = tuple(sorted(_BAT_BASE_FRACTIONS))


def _fit_isotropic(h_range, v_range, width_px, height_px):
    """One scale for both axes: the ranges a view must hold, widened to fill it.

    Whichever axis has the least room per foot sets the scale; the other is
    widened symmetrically about its own centre until it fills its side of the
    rect at that same scale. So the binding axis comes back exactly as given
    and the other comes back wider, never narrower — isotropy is bought with
    field of view, not by shrinking anything the view had to hold. Returns
    `((h_lo, h_hi), (v_lo, v_hi))`, in feet along the screen's axes.
    """
    scale = min(width_px / (h_range[1] - h_range[0]),
                height_px / (v_range[1] - v_range[0]))

    def widen(rng, px):
        half = px / scale / 2.0
        mid = (rng[0] + rng[1]) / 2.0
        return (mid - half, mid + half)

    return widen(h_range, width_px), widen(v_range, height_px)


def _umpire_scale(y_ft):
    """How much larger a point `y_ft` in front of the plate is drawn than one
    on it, from the umpire camera: 1 at the plate, more toward the camera.

    The same ratio `UmpireCamera.project` divides by. Floored a foot in front
    of the lens, which nothing the replay draws comes near — the deepest late
    swing leaves the ball about 11 ft past the plate, 19 ft from the camera.
    """
    return _UMP_CAM_DIST_FT / max(1.0, _UMP_CAM_DIST_FT + y_ft)


def _exit_point(a, b, rect):
    """Where the segment `a -> b` leaves `rect`; `b` itself if it never does.

    `a` is taken to be inside. Written for the spray label, which wants to sit
    where the ray crosses out of the view rather than at a far end the clip
    has removed.
    """
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = 1.0
    for lo, hi, start, delta in ((rect.left, rect.right, a[0], dx),
                                 (rect.top, rect.bottom, a[1], dy)):
        if delta > 0:
            t = min(t, (hi - start) / delta)
        elif delta < 0:
            t = min(t, (lo - start) / delta)
    t = max(0.0, t)
    return (a[0] + dx * t, a[1] + dy * t)


def _lerp(a, b, t):
    return a + (b - a) * t


def _draw_dashed_line(surface, color, a, b, dash=6, gap=5):
    """A dashed segment. Dashed so it reads as an annotation, not as an object
    in the scene — a solid line between the bat and the ball would look like
    part of one or the other."""
    span = math.dist(a, b)
    if span < 1.0:
        return
    ux, uy = (b[0] - a[0]) / span, (b[1] - a[1]) / span
    pos = 0.0
    while pos < span:
        end = min(span, pos + dash)
        pygame.draw.line(surface, color,
                         (a[0] + ux * pos, a[1] + uy * pos),
                         (a[0] + ux * end, a[1] + uy * end), 1)
        pos = end + gap


class SwingReplayOverlay:
    """Swing geometry and diagnostics sampled by the review workspace."""

    PANEL_W = 1120
    PANEL_H = 640
    VIEW_H = 340

    def __init__(self, game):
        self.screen_w = game.internal_width
        self.screen_h = game.internal_height

        # The workspace's pitch time, in seconds from the start of the window.
        self._t_s = 0.0

        self._record = None
        self._swing = None
        # The swing carried on to its finish, which is what is drawn: the
        # engine's bat up to the clip's frame, then `bat_path.SwingFinish`.
        self._bat = None
        self._ghost = None   # a BatState, not a second swing — see _draw_ghost
        self._depth_span = None
        self._umpire_span = None
        self._frames = None   # per-view isotropic windows, see _compute_frame
        # What follows the clip's frame, set at `trigger` and defaulted so the
        # clock methods are total with no record: the batted ball's flight and
        # when it ends (touches down, or meets the wall), when a missed
        # pitch reaches the mitt,
        # and how long the tail runs — to whichever of the ball and the bat
        # comes to rest last.
        self._flight = None
        self._flight_end_s = 0.0
        self._umpire_trail_end_s = 0.0
        # The outfield wall in world feet, laid out at `trigger`: its foot and
        # its rim from pole to pole, and the bearing the SIDE view draws it
        # at (`_compute_fence`).
        self._fence_base = self._fence_top = ()
        self._fence_bearing = None
        self._fence_span = (math.pi / 4.0, 3.0 * math.pi / 4.0)
        self._pitch_end_s = None
        self._tail_end_s = 0.0
        # The pulled-back frame, cached per (view, tail time) because
        # `_project` asks for it on every point it converts.
        self._live_key = None
        self._live_frame = None
        self._flight_extents = None   # per view, see _compute_flight_extents
        self._view = _VIEW_SIDE

        self._fonts = None

    # -- lifecycle --------------------------------------------------------

    def _f(self):
        if self._fonts is None:
            self._fonts = gdt.load_fonts()
        return self._fonts

    def trigger(self, *, record):
        """Open the replay on `record`. Builds both bats once, up front.

        The timing windows are measured here too, for the same reason the
        depth range is: `timing_windows_ms` re-sweeps the swing about 37 times
        and costs ~54 ms once. Left to compute lazily it would fire on the
        first frame `_draw_stats` runs, causing a visible stutter. Paid
        when the workspace opens the swing, it lands on a frame that was
        changing anyway.
        """
        self._review_rect = None
        self._record = record
        self._swing = record.bat_swing()
        frame_swing_t = record.clip_end_s - record.swing_launch_s
        self._bat = bat_path.SwingFinish(self._swing, frame_swing_t)
        self._ghost = record.bat_state_at_ball_arrival()
        self._flight = (record.flight if record.contact is not None else None)
        self._flight_end_s = (
            self._flight.end_s(record.replay_contact.ball_ft[2])
            if self._flight is not None else 0.0)
        self._pitch_end_s = (
            None if record.contact is not None
            else max(record.clip_end_s,
                     record.trajectory.time_at_depth(_MITT_DEPTH_FT)))
        self._tail_end_s = max(self._flight_end_s,
                               self._bat.end_s - frame_swing_t)
        self._compute_fence()
        self._umpire_trail_end_s = self._visible_flight_end_s()
        self._live_key = None
        self._flight_extents = self._compute_flight_extents()
        self._depth_span = self._compute_depth_range()
        self._umpire_span = self._compute_umpire_ranges()
        self._frames = {view: self._compute_frame(view) for view in _VIEWS}
        # Warmed here rather than on the first frame that draws the bands:
        # measuring them re-sweeps the swing about 26 times, which is a
        # visible stutter partway through an already-running replay.
        record.warm_timing_windows()
        self._t_s = 0.0

    # -- the replay clock -------------------------------------------------

    def _contact_window_s(self):
        """Length of the swing's slice of the pitch: window start to contact
        (or, on a miss, to where the clip ends)."""
        start, end = self._window_s()
        return max(0.0, end - start)

    def _replay_progress(self):
        """0 at the start of the shown window, 1 at contact and after it."""
        span = self._contact_window_s()
        if span <= 0.0:
            return 1.0
        return max(0.0, min(1.0, self._t_s / span))

    def _tail_s(self):
        """Seconds past the clip's frame (contact, or on a miss the frame the
        miss is read on): 0 up to it, then running to the end of the tail."""
        return max(0.0, min(self._tail_end_s,
                            self._t_s - self._contact_window_s()))

    def _flight_s(self):
        """Seconds of the batted ball's flight shown so far: 0 up to contact,
        held where it ended, and always 0 for a swing with no flight."""
        return min(self._flight_end_s, self._tail_s())

    def _window_s(self):
        """(start, end) of the replayed slice of the pitch, in seconds.

        **It ends when the bat and the ball met, not when the barrel reached
        its contact pose.** Those are two different instants on any swing that
        was not squared up, and running to the second one is what made the
        frozen frame — the one the player actually studies — show the bat and
        the ball feet apart under a HOME RUN banner. The clip used to run
        ~25 ms of pitch time past a late contact, which at 101 mph is six feet
        of ball, and stop ~3 ms short of an early one; the crosshair marked the
        real contact point, so the freeze had a bat, a ball and a mark in three
        different places. See `SwingRecord.contact_time_s`.

        **A swing that missed has no such instant, and used to stop the pitch
        in mid-air.** It runs to the plate instead — see
        `SwingRecord.clip_end_s`, which owns that choice because it is a fact
        about the swing rather than about the drawing.

        The start is anchored to the swing's launch rather than measured back
        from the end, so moving the end cannot pull the bat into the frame
        already mid-arc.
        """
        rec = self._record
        return (rec.swing_launch_s - _PRE_SWING_S, rec.clip_end_s)

    def _now_s(self):
        """Where the replay clock currently sits, in pitch seconds.

        Runs on past the clip's frame, so the bat carries on into its finish
        beside the departing ball; the ball itself switches from the pitch to
        the flight there (`_ball_ft`).
        """
        start, _ = self._window_s()
        return start + self._contact_window_s() * self._replay_progress() + self._tail_s()

    def _swing_t(self, now_s):
        """Where the barrel is, in swing seconds. Clamped at both ends.

        The upper clamp is the bat at rest in its finish, not contact: the bat
        keeps moving after the ball is met, and on an early swing it is still
        moving when the ball arrives.
        """
        launch = self._record.swing_launch_s
        return max(0.0, min(self._bat.end_s, now_s - launch))

    # -- projection -------------------------------------------------------

    def _view_rect(self):
        panel = self._panel_rect()
        if getattr(self, '_review_rect', None) is not None:
            return pygame.Rect(panel.x + 24, panel.y + 6, panel.width - 48, panel.height - 190)
        return pygame.Rect(panel.x + 24, panel.y + 76, panel.width - 48, self.VIEW_H)

    def _depth_range(self):
        """The framed slice of depth, in feet, for this swing.

        Computed at `trigger`, because `_project` asks for it on every point
        it converts and it cannot change while a record is open.
        """
        return self._depth_span

    def _compute_depth_range(self):
        """Everything the frozen frame has to hold, plus a margin.

        Framed per swing rather than fixed because contact runs from about
        11 ft out front on a badly early swing to 11 ft deep on a late one, and
        any single window wide enough for both squeezes the ordinary swing into
        the middle sixth of the view.

        What it has to hold is what gets *drawn*: the plate, the ball and the
        bat at the freeze, and the barrel's nominal arrival, which the stats
        name and the ghost sits near. It used to be framed on the ball at bat
        arrival — which on a late swing is several feet past anything the clip
        now reaches, so half the view was empty air behind the catcher.

        Everything here is asked at `clip_end_s`, which is where the clip
        actually stops: on a miss that is the plate rather than the barrel's
        arrival, and the bat has carried further into its follow-through by
        then.

        **The swing's own path is in it too**, sampled as far as the clip
        runs, plus the ghost. This range stands on the OVERHEAD view's short
        axis, where it sets the scale of the whole picture, so it is framed
        on what is drawn at a small margin rather than on the end points at a
        large one: the load pose puts the barrel nearly 4 ft behind the
        plate, which the old (-5, 9) floor happened to cover and this one
        does not need to.
        """
        rec = self._record
        marks = [rec.struck_depth_ft, rec.barrel_depth_ft,
                 rec.ball_at(rec.clip_end_s)[1]]
        for state in self._framed_bat_states():
            marks += [state.knob_ft[1], state.barrel_ft[1]]
        return (min([_MIN_DEPTH_RANGE[0]] + [d - _DEPTH_MARGIN_FT for d in marks]),
                max([_MIN_DEPTH_RANGE[1]] + [d + _DEPTH_MARGIN_FT for d in marks]))

    def _framed_bat_states(self):
        """Every bat a frame has to hold: the swing, sampled as far as the
        clip runs, and the ghost. One list for the depth range and the umpire
        frame, so the two views cannot disagree about which bats are drawn."""
        t_end = self._swing_t(self._record.clip_end_s)
        states = [self._bat.state_at(t_end * i / _FRAME_TRACK_SAMPLES)
                  for i in range(_FRAME_TRACK_SAMPLES + 1)]
        states.append(self._ghost)
        return states

    def _umpire_ranges(self):
        """What the UMPIRE view must hold — see `_compute_umpire_ranges`."""
        return self._umpire_span

    def _compute_umpire_ranges(self):
        """The UMPIRE view's required window, in feet at the plate along the
        screen's axes: `((h_lo, h_hi), (v_lo, v_hi))`.

        Framed per swing on what is drawn, like the depth range and for the
        same reason: the loaded barrel stands nearly 7 ft up, and a late swing
        carries the ball well past the plate toward the camera, where
        perspective draws it lower and larger. The strike zone and the plate
        are always in it, since they are what this view is read against.

        **Symmetric about the plate across.** The swing lives on the batter's
        side, and a window centred on it would push the zone off the middle of
        the picture — the one thing that has to stay where the player expects
        it. Height binds this view's scale, so the extra width costs nothing.

        Computed at `trigger`, because `_compute_frame` asks for it on every
        resize and it cannot change while a record is open.
        """
        rec = self._record
        points = [p for state in self._framed_bat_states()
                  for p in (state.knob_ft, state.barrel_ft)]
        points += [rec.ball_at(rec.clip_end_s), rec.ball_at(rec.bat_arrival_s),
                   self._swing.contact_ft]
        points += self._plate_outline_ft()
        points += [(x, 0.0, z) for x in _STRIKE_ZONE_X for z in _STRIKE_ZONE_Z]
        hv = [self._screen_ft(p, _VIEW_UMPIRE) for p in points]
        half = max(abs(h) for h, _ in hv) + _UMP_MARGIN_FT
        heights = [v for _, v in hv]
        return ((-half, half),
                (min(heights) - _UMP_MARGIN_FT, max(heights) + _UMP_MARGIN_FT))

    def _side_camera_x(self):
        """Which foul line the SIDE camera stands on, as the sign of world x.

        The batter's **open** side, so it depends on which box they are in: a
        right-hander stands on the third-base side (`+x`), and the camera that
        sees the front of that swing is the one down the *first*-base line.
        A left-hander is the mirror of it and gets the third-base camera.

        Fixed on one line it was the open side for one hand and the closed
        side for the other, and those are not two renderings of one swing —
        from behind, the hands travel away from the camera, the barrel spends
        the swing hidden behind the body, and the ball arrives from behind the
        hitter's back. Everything this view is read for (how far in front
        contact was, whether the barrel got on plane, the daylight between bat
        and ball) is a foreshortened guess from there. It is also why a
        broadcast and a hitting coach both film from the open side.

        Stated as the negative of `spray.spin_for`, which is already the sign
        of the batter's own box, rather than as a second reading of `"L"`:
        the camera is *opposite* the hitter by definition, so there is one
        handedness convention here and not two that could drift apart.
        """
        return -spray.spin_for(self._record.handedness)

    def _compute_frame(self, view):
        """The window `view` shows, as `((h_lo, h_hi), (v_lo, v_hi))` in feet
        along the screen's own axes — the ranges the view must hold, fitted
        to the rect at one scale by `_fit_isotropic`.

        SIDE must hold the depth range across and `_SIDE_Z_RANGE` up; depth
        has the long side of the rect and so is the one that gets widened.
        OVERHEAD must hold `_OVER_X_RANGE` across and the depth range up, and
        there depth is on the short side and sets the scale, which is why
        `_compute_depth_range` frames tightly. UMPIRE must hold
        `_umpire_ranges`, and height binds. All are computed at `trigger`
        for every view, since `_project` asks on every point and TAB can
        switch views mid-replay.
        """
        rect = self._view_rect()
        return _fit_isotropic(*self._required_ranges(view),
                              rect.width, rect.height)

    def _required_ranges(self, view):
        """What `view` must hold, as `(h_range, v_range)` in feet along the
        screen's own axes, before `_fit_isotropic` widens one of them."""
        lo, hi = self._depth_range()
        if view == _VIEW_SIDE:
            # One sign, applied to the range here and to the point in
            # `_screen_ft`, so the two can never disagree about which way is
            # which.
            sign = -self._side_camera_x()
            return tuple(sorted((sign * lo, sign * hi))), _SIDE_Z_RANGE
        if view == _VIEW_OVERHEAD:
            return (-_OVER_X_RANGE[1], -_OVER_X_RANGE[0]), (lo, hi)
        return self._umpire_ranges()

    def _frame_ft(self):
        """The active view's window: the swing's own (`_compute_frame`) up to
        the clip's frame, and the pulled-back one (`_compute_flight_frame`)
        after it, while the ball flies and the bat finishes."""
        tail_s = self._tail_s()
        if tail_s <= 0.0:
            return self._frames[self._view]
        key = (self._view, tail_s)
        if self._live_key != key:
            self._live_frame = self._compute_flight_frame(self._view, tail_s)
            self._live_key = key
        return self._live_frame

    def _flight_frame_span_s(self, tail_s):
        """How much of the tail the pull-back frames at `tail_s`: what has
        happened, plus a lead that grows in from nothing at the clip's frame."""
        lead = min(_FLIGHT_FRAME_LEAD_S, tail_s)
        return min(self._tail_end_s, tail_s + lead)

    def _framed_by_umpire(self, point_ft):
        """Whether the UMPIRE pull-back follows a point: not once a ball
        fouled back is nearly on top of the camera (`_UMP_FRAME_NEAREST_Y_FT`)."""
        return point_ft[1] > _UMP_FRAME_NEAREST_Y_FT

    def _compute_flight_extents(self):
        """Per view, the running extent of what the pull-back frames.

        For each view, rows on a grid over the tail: the bounds of the ball
        from the clip's frame up to that instant, and of the bat's finish, in
        feet along the view's screen axes. Each row holds every earlier one,
        so a frame read off them can only grow — the camera never zooms back
        in — and reading between two rows (`_compute_flight_frame`) keeps it
        continuous. The grid is `_FLIGHT_FRAME_STEP_S`, coarsened on a long
        flight so a towering fly costs no more than `_FLIGHT_FRAME_ROWS`.

        From behind the plate, framing stops for good the first time the ball
        comes back past `_UMP_FRAME_NEAREST_Y_FT`: a ball fouled at the lens
        is let go rather than chased.

        Paid at `trigger`, a few thousand point projections, so that each
        frame costs two row lookups rather than a re-sample of the flight.
        """
        if self._tail_end_s <= 0.0:
            return None
        step = max(_FLIGHT_FRAME_STEP_S, self._tail_end_s / _FLIGHT_FRAME_ROWS)
        n = max(1, math.ceil(self._tail_end_s / step))
        dt = self._tail_end_s / n
        frame_s = self._record.clip_end_s
        bat_still_s = self._bat.end_s - self._swing_t(frame_s)
        ball_still_s = max(self._flight_end_s,
                           (self._pitch_end_s or frame_s) - frame_s)
        balls, bats, ball, state = [], [], None, None
        for k in range(n + 1):
            t = k * dt
            if k == 0 or t <= ball_still_s + dt:
                ball = self._ball_ft(frame_s + t)
            balls.append(ball)
            if state is None or t <= bat_still_s + dt:
                state = self._bat.state_at(self._swing_t(frame_s + t))
            bats.append((state.knob_ft, state.barrel_ft))

        def grow(bounds, h, v):
            if bounds is None:
                return (h, h, v, v)
            return (min(bounds[0], h), max(bounds[1], h),
                    min(bounds[2], v), max(bounds[3], v))

        extents = {}
        for view in _VIEWS:
            ball_rows, bat_rows = [], []
            ball_b = bat_b = None
            framing = True
            for ball, bat in zip(balls, bats):
                if ball is None or (view == _VIEW_UMPIRE
                                    and not self._framed_by_umpire(ball)):
                    framing = False
                if framing:
                    ball_b = grow(ball_b, *self._screen_ft(ball, view))
                for point in bat:
                    bat_b = grow(bat_b, *self._screen_ft(point, view))
                ball_rows.append(ball_b)
                bat_rows.append(bat_b)
            extents[view] = (dt, ball_rows, bat_rows)
        return extents

    def _compute_flight_frame(self, view, tail_s):
        """The pulled-back window for `view`, `tail_s` past the clip's frame.

        The swing's own required ranges, widened to hold the ball so far
        (plus a lead) with a margin, and the bat's finish so far, then fitted
        to the rect at one scale like every other frame. At the clip's frame
        the tail adds nothing, so this is exactly the swing's frame; the lead
        and the margin both grow in from zero, so it pulls away from there
        continuously rather than cutting. What is framed only grows
        (`_compute_flight_extents`), so the camera only zooms out; it pans as
        it does, because `_fit_isotropic` centres the axis with room to spare
        on what it holds, and that follows the ball.

        UMPIRE stays symmetric about the plate, for the reason
        `_compute_umpire_ranges` gives. SIDE never frames below the ground,
        which nothing goes.
        """
        (h_lo, h_hi), (v_lo, v_hi) = self._required_ranges(view)
        floor = v_lo
        dt, ball_rows, bat_rows = self._flight_extents[view]
        span = self._flight_frame_span_s(tail_s)
        if view == _VIEW_UMPIRE and self._umpire_trail_end_s < self._flight_end_s:
            # Even the camera's lead must stop at the rim.
            span = min(span, self._umpire_trail_end_s)
        x = span / dt
        k = min(int(x), len(bat_rows) - 1)
        k2 = min(k + 1, len(bat_rows) - 1)
        f = x - k

        def between(rows):
            a, b = rows[k], rows[k2]
            if a is None or b is None:
                return a or b
            return tuple(lo + (hi - lo) * f for lo, hi in zip(a, b))

        ball_b = between(ball_rows)
        if ball_b is not None:
            b_h_lo, b_h_hi, b_v_lo, b_v_hi = ball_b
            extent = max(b_h_hi - b_h_lo, b_v_hi - b_v_lo)
            margin = (_FLIGHT_FRAME_MARGIN_FRAC * extent
                      + min(_FLIGHT_FRAME_MARGIN_FT, extent))
            h_lo, h_hi = min(h_lo, b_h_lo - margin), max(h_hi, b_h_hi + margin)
            v_lo, v_hi = min(v_lo, b_v_lo - margin), max(v_hi, b_v_hi + margin)
        s_h_lo, s_h_hi, s_v_lo, s_v_hi = between(bat_rows)
        h_lo, h_hi = min(h_lo, s_h_lo), max(h_hi, s_h_hi)
        v_lo, v_hi = min(v_lo, s_v_lo), max(v_hi, s_v_hi)
        if view == _VIEW_SIDE:
            v_lo = max(v_lo, floor)
        if view == _VIEW_UMPIRE:
            half = max(abs(h_lo), abs(h_hi))
            h_lo, h_hi = -half, half
        rect = self._view_rect()
        return _fit_isotropic((h_lo, h_hi), (v_lo, v_hi), rect.width, rect.height)

    def _screen_ft(self, point_ft, view=None):
        """World feet to feet along `view`'s screen axes (default: the active
        view), `(across, up)`. Everything but the pixel scale.

        Each horizontal axis is oriented so that its camera stands where its
        label says it does — see the note on mirroring at the top of the
        module.
        """
        view = self._view if view is None else view
        x_ft, y_ft, z_ft = point_ft
        if view == _VIEW_SIDE:
            # Facing the batter from `_side_camera_x`: from the third-base
            # line the pitcher (+y) is to the left, from first base to the
            # right.
            return -self._side_camera_x() * y_ft, z_ft
        if view == _VIEW_OVERHEAD:
            # From above: third base (+x) is to the left, the pitcher is up.
            return -x_ft, y_ft
        # From behind the plate, facing the pitcher: third base (+x) is to
        # the left, as it is in the at-bat (`UmpireCamera.project` negates x
        # the same way). Perspective about the camera's eye line, so a point
        # on the plate is drawn at its true feet and one nearer the camera
        # further out from the eye, which is what makes it look nearer.
        k = _umpire_scale(y_ft)
        return -x_ft * k, _UMP_EYE_Z_FT + (z_ft - _UMP_EYE_Z_FT) * k

    def _depth_scale(self, y_ft):
        """How much a sphere at depth `y_ft` is magnified in the active view.
        1 in the two orthographic views; the perspective factor in UMPIRE,
        where the radius has to shrink with distance exactly as the position
        does or a real touch opens into daylight on screen."""
        return _umpire_scale(y_ft) if self._view == _VIEW_UMPIRE else 1.0

    def _project(self, point_ft):
        """World feet to screen pixels for the active view.

        The single crossing from feet to pixels. Every view flips its vertical
        axis, since screen y grows downward while every world quantity here
        grows up or out.
        """
        rect = self._view_rect()
        h, v = self._screen_ft(point_ft)
        (h_lo, h_hi), (v_lo, v_hi) = self._frame_ft()
        px = rect.x + (h - h_lo) / (h_hi - h_lo) * rect.width
        py = rect.bottom - (v - v_lo) / (v_hi - v_lo) * rect.height
        return (px, py)

    def _px_per_ft(self):
        """Pixels per foot along each screen axis, for the active view.

        Two numbers that are equal by construction (`_fit_isotropic`), still
        handed out as a pair because a projected sphere has a radius along
        each axis and the drawing code asks for both; a test pins them equal.
        They were genuinely different — ~97 px/ft across against ~24 down in
        OVERHEAD — which is the squash this module no longer has. In UMPIRE
        it is the scale *at the plate*; see `_depth_scale` for elsewhere.
        """
        rect = self._view_rect()
        (h_lo, h_hi), (v_lo, v_hi) = self._frame_ft()
        return (rect.width / (h_hi - h_lo), rect.height / (v_hi - v_lo))

    def _projected_radius(self, radius_ft, depth_ft=0.0):
        """Ellipse radii produced by projecting a world-space sphere whose
        centre is `depth_ft` in front of the plate (which only UMPIRE's
        perspective cares about)."""
        sx, sy = self._px_per_ft()
        k = self._depth_scale(depth_ft)
        return radius_ft * sx * k, radius_ft * sy * k

    def _bat_ellipses(self, state, extra_fracs=()):
        """Project the shared swept-sphere bat used by collision.

        Sampling the same centre/radius function as `bat_contact` prevents a
        real intersection from opening into visible daylight merely because
        the bat happens to point across the view. The radii come back as a
        pair because `_projected_radius` is a general projection of a
        sphere; with one scale per view they are equal and the ellipses are
        circles.
        """
        if extra_fracs:
            fractions = sorted(_BAT_BASE_FRACTIONS.union(
                max(0.0, min(1.0, f)) for f in extra_fracs))
        else:
            fractions = _BAT_SORTED_FRACTIONS
        # One scale for the whole bat: `_projected_radius` would re-derive it
        # per station, and it builds a fresh Rect each time via `_view_rect`.
        # That is ~100 redundant Rect constructions per bat per frame for a
        # value that cannot change within one projection.
        sx, sy = self._px_per_ft()
        result = []
        for frac in fractions:
            centre, radius = bat_path.bat_solid_point(state, frac)
            radius *= self._depth_scale(centre[1])
            result.append((self._project(centre), (radius * sx, radius * sy)))
        return result

    # -- render -----------------------------------------------------------

    def review_duration_ms(self):
        """Length of the replayed slice, in milliseconds of pitch time: the
        swing's window to its frame, then the tail after it — the ball to the
        end of its flight and the bat to its finish, whichever is later.

        The transport and this renderer must measure the clip against the
        same `_window_s`; computing it in both places means a change to the
        window (`_PRE_SWING_S`, the miss-to-plate rule) has to be edited
        twice, and if they diverge the scrubber runs off the end of the clip
        with no error.
        """
        return (self._contact_window_s() + self._tail_end_s) * 1000

    def contact_ms(self):
        """Where the clip's frame falls, in ms from its start — the frame the
        transport holds on: contact, or on a miss the frame it is read on."""
        return self._contact_window_s() * 1000

    @property
    def has_tail(self):
        """Whether the clip runs on past its frame."""
        return self._tail_end_s > 0.0

    @property
    def has_flight(self):
        """Whether the clip follows a batted ball on after contact."""
        return self._flight_end_s > 0.0

    def review_events(self):
        """`(ms, label)` for the timeline, in order: the start, the frame
        (CONTACT, or MISS), the net when a foul struck it, how the flight ended
        (LANDS, or WALL), and the bat at rest when that comes after the ball."""
        frame = self.contact_ms()
        events = [(0.0, "START"),
                  (frame, "CONTACT" if self._record.contact is not None else "MISS")]
        flight = self._flight
        if self.has_flight:
            if (flight.stop_label == batted_flight.NET
                    and flight.stop_s < self._flight_end_s):
                events.append((frame + flight.stop_s * 1000, flight.stop_label))
            events.append((frame + self._flight_end_s * 1000, flight.end_label))
        end = self.review_duration_ms()
        if end > events[-1][0] + 1e-6:
            events.append((end, "FINISH"))
        return events

    @property
    def camera(self):
        """Which camera is live: `_VIEW_SIDE`, `_VIEW_OVERHEAD` or
        `_VIEW_UMPIRE`."""
        return self._view

    @property
    def camera_name(self):
        """The live camera's name, as the workspace's camera button shows it."""
        return CAMERA_NAMES[self._view]

    def toggle_camera(self):
        """The next camera in `_VIEWS`, wrapping."""
        self._view = _VIEWS[(_VIEWS.index(self._view) + 1) % len(_VIEWS)]

    def render_review(self, surface, rect, time_ms):
        """Draw the clip at `time_ms` of pitch time from the window's start.

        The workspace owns playback in pitch milliseconds and this is its only
        clock. Everything drawn is a function of that time, so a scrubbed
        frame and a played one are the same picture.
        """
        if getattr(self, '_review_rect', None) != rect:
            self._review_rect = rect.copy()
            self._frames = {view: self._compute_frame(view) for view in _VIEWS}
            self._live_key = None
        self._t_s = min(self.review_duration_ms(), max(0.0, time_ms)) / 1000.0
        previous = surface.get_clip()
        surface.set_clip(rect)
        self._draw_view(surface)
        self._draw_stats(surface)
        surface.set_clip(previous)

    def _panel_rect(self):
        if getattr(self, '_review_rect', None) is not None:
            return self._review_rect
        rect = pygame.Rect(0, 0, self.PANEL_W, self.PANEL_H)
        rect.center = (self.screen_w // 2, self.screen_h // 2)
        return rect

    def _draw_view(self, surface):
        rect = self._view_rect()
        prev_clip = surface.get_clip()
        surface.set_clip(rect)

        self._draw_reference(surface)
        now_s = self._now_s()
        self._draw_ball_trail(surface, now_s)
        self._draw_bat_track(surface, now_s)
        self._draw_ghost(surface)
        self._draw_bat(surface, now_s)
        self._draw_contact_marker(surface)
        self._draw_spray(surface)
        self._draw_ball(surface, now_s)

        surface.set_clip(prev_clip)
        pygame.draw.rect(surface, gdt.DIVIDER, rect, 1)
        self._draw_axis_labels(surface)

    # -- static reference -------------------------------------------------

    def _draw_reference(self, surface):
        """The plate, the ground or the batter's box, and the strike zone.

        Without these the view is two dots in a black rectangle; the whole
        readout depends on being able to see where the plate is.
        """
        rect = self._view_rect()
        if self._view == _VIEW_SIDE:
            ground = self._project((0.0, 0.0, 0.0))[1]
            pygame.draw.line(surface, gdt.DIVIDER,
                             (rect.x, ground), (rect.right, ground), 1)
            self._draw_fence(surface)
            # Plate: a vertical band at y = 0, the timing datum.
            plate_x = self._project((0.0, 0.0, 0.0))[0]
            pygame.draw.line(surface, gdt.DIM_SOFT,
                             (plate_x, rect.y), (plate_x, ground), 1)
            # Labelled on the catcher's side of the line, which changes screen
            # side with the camera. Pinned to +4 px it sat out in front of the
            # plate for a first-base camera, i.e. across the contact point,
            # the bat and the ball — the busiest few inches of the view.
            behind = 1 if self._project((0.0, -1.0, 0.0))[0] > plate_x else -1
            gdt.blit_text(surface, "PLATE", self._f()['micro'],
                          (plate_x + 4 * behind, ground - 16), gdt.DIM_SOFT,
                          align='left' if behind > 0 else 'right')
            top = self._project((0.0, 0.0, _STRIKE_ZONE_Z[1]))[1]
            bottom = self._project((0.0, 0.0, _STRIKE_ZONE_Z[0]))[1]
            pygame.draw.rect(surface, gdt.DIM_SOFT,
                             pygame.Rect(plate_x - 10, top, 20, bottom - top), 1)
        elif self._view == _VIEW_OVERHEAD:
            # Faintest first: the depth ruler, then the field lines, then
            # the plate on top of both.
            self._draw_depth_ruler(surface, rect)
            self._draw_fence(surface)
            self._draw_field_lines(surface)
            self._draw_plate(surface)
        else:
            # From behind the plate the ground runs up to the horizon at the
            # camera's eye height, so there is no ground line to draw; the
            # boxes and foul lines are what make the floor read as one, and
            # the wall stands across the far end of it at the horizon.
            self._draw_fence(surface)
            self._draw_field_lines(surface)
            self._draw_plate(surface)
            # The zone stands over the plate's front edge — the frame
            # `UmpireCamera` maps to the live zone. Brighter than in SIDE:
            # here it is the thing the swing is read against.
            corners = [self._project((x, 0.0, z))
                       for x in _STRIKE_ZONE_X for z in _STRIKE_ZONE_Z]
            xs, ys = [c[0] for c in corners], [c[1] for c in corners]
            pygame.draw.rect(surface, gdt.DIM, pygame.Rect(
                round(min(xs)), round(min(ys)),
                round(max(xs) - min(xs)), round(max(ys) - min(ys))), 1)

    def _draw_depth_ruler(self, surface, rect):
        """OVERHEAD's faint lines across the field, one per step of depth.

        A foot apart on the swing's own frame. Once the camera pulls back to
        follow the ball a foot is a pixel or two, and a line per foot would
        fill the view solid, so the step widens to keep the lines at least
        `min_px` apart.
        """
        _, (lo, hi) = self._frame_ft()
        px_per_ft = self._px_per_ft()[1]
        min_px = 12
        step = next((s for s in (1, 5, 10, 25, 50, 100) if s * px_per_ft >= min_px), 250)
        for depth in range(math.floor(lo / step) * step + step, math.ceil(hi), step):
            if depth == 0:
                continue
            y = self._project((0.0, float(depth), 0.0))[1]
            pygame.draw.line(surface, (24, 24, 24),
                             (rect.x, y), (rect.right, y), 1)

    @staticmethod
    def _plate_outline_ft():
        """Home plate in world feet, point toward the catcher: the 17 in edge
        faces the pitcher at y = 0 and the apex is the far end, at y = -1.42.
        It was once drawn apex-first, which is a plate laid in back to front.
        """
        left, right = _STRIKE_ZONE_X
        mid = -_PLATE_DEPTH_FT / 2.0
        return [(left, 0.0, 0.0), (right, 0.0, 0.0), (right, mid, 0.0),
                (0.0, -_PLATE_DEPTH_FT, 0.0), (left, mid, 0.0)]

    def _draw_plate(self, surface):
        """The plate, in OVERHEAD or UMPIRE. One outline in world feet for
        both, so the zone drawn over it in UMPIRE stands on the same plate
        OVERHEAD shows from above."""
        pygame.draw.polygon(surface, gdt.DIM_SOFT,
                            [self._project(p) for p in self._plate_outline_ft()], 1)

    def _draw_field_lines(self, surface):
        """The batter's boxes and the foul lines. OVERHEAD and UMPIRE.

        The isotropic window is some 30 ft wide from above and the swing uses
        the middle six; drawn bare, the rest read as the picture having shrunk
        rather than as the field it is. The boxes say where the hitter is
        standing (`bat_path` puts a right-hander's hands about 2.4 ft off the
        centreline on a middle pitch, in the third-base box), and the foul
        lines put the spray ray's
        verdict beside the thing it is a verdict about. They are drawn at
        `spray.FOUL_LINE_DEG` from the apex through `spray.world_direction`,
        the same number and the same frame conversion `is_foul` and the ray
        use, so the ray and the lines cannot disagree about which side of
        fair a ball left on.

        From behind the plate (UMPIRE) the same world lines are seen in
        perspective: the boxes flatten into trapezoids either side of the
        plate and the foul lines climb toward the horizon at eye height. They
        are what says the batter is standing *in a box* rather than floating
        beside the zone.
        """
        inner = _STRIKE_ZONE_X[1] + _BATTERS_BOX_GAP_FT
        outer = inner + _BATTERS_BOX_W_FT
        mid_y = -_PLATE_DEPTH_FT / 2.0
        front, back = mid_y + _BATTERS_BOX_L_FT / 2.0, mid_y - _BATTERS_BOX_L_FT / 2.0
        apex = (0.0, -_PLATE_DEPTH_FT, 0.0)
        _, (_, v_hi) = self._frame_ft()
        for side in (1.0, -1.0):
            box = [(side * inner, front, 0.0), (side * outer, front, 0.0),
                   (side * outer, back, 0.0), (side * inner, back, 0.0)]
            pygame.draw.polygon(surface, gdt.DIVIDER,
                                [self._project(p) for p in box], 1)
            direction = spray.world_direction(spray.FOUL_LINE_DEG, side)
            # Long enough to leave the frame; the clip trims it. From above
            # that is the top edge; from behind the plate a line on the
            # ground never reaches the horizon, so it runs to the corner.
            if self._view == _VIEW_OVERHEAD:
                length = (v_hi + _PLATE_DEPTH_FT + 1.0) / direction[1]
            else:
                length = _UMP_FOUL_LINE_FT
            end = tuple(apex[i] + length * direction[i] for i in range(3))
            pygame.draw.line(surface, gdt.DIVIDER,
                             self._project(apex), self._project(end), 1)

    # -- the outfield wall -------------------------------------------------

    def _park_origin_ft(self):
        """Where the park is laid out from, on the ground in world feet.

        The point the ball was struck at, when it has a flight: its track
        starts there, and `BattedFlight` measures where it meets the fence
        from there, as the field measures both from `HOME`. Laid out from the
        plate instead, the ball would strike a fence a foot or two from the
        one drawn. Without a flight, the plate's apex, where the foul lines
        start.
        """
        if self._flight is not None:
            x, y, _ = self._record.replay_contact.ball_ft
            return (x, y, 0.0)
        return (0.0, -_PLATE_DEPTH_FT, 0.0)

    def _fence_ft(self, bearing, z_ft=0.0, beyond_ft=0.0):
        """The fence's face at field bearing `bearing` (`spray`'s frame: pi/2
        is centre field), `z_ft` up it, in world feet — or `beyond_ft`
        further out, through the wall."""
        reach = park.wall_distance_ft(bearing) + beyond_ft
        return self._field_to_world(self._park_origin_ft(),
                                    reach * math.cos(bearing),
                                    reach * math.sin(bearing), z_ft)

    def _rim_in_front_ft(self, point_ft):
        """The top of the wall between the plate and a point beyond it."""
        ox, oy, _ = self._park_origin_ft()
        fx, fy = ox - point_ft[0], point_ft[1] - oy
        bearing = math.atan2(fy, fx)
        lo, hi = self._fence_span
        if lo <= bearing <= hi and math.hypot(fx, fy) > park.wall_distance_ft(bearing):
            return self._fence_ft(bearing, park.FENCE_HEIGHT_FT)
        return None

    def _behind_fence(self, point_ft):
        """Compare projected heights, since the ball is farther away than the rim."""
        rim = self._rim_in_front_ft(point_ft)
        return (rim is not None and self._screen_ft(point_ft, _VIEW_UMPIRE)[1]
                < self._screen_ft(rim, _VIEW_UMPIRE)[1])

    def _visible_flight_end_s(self):
        """Last instant the umpire sees the ball's centre, independent of playback.

        Stop sampling the trail here. Dropping individual hidden samples lets
        the last visible one jump backwards as the sample times advance.
        """
        hi = self._flight_end_s
        if not hi or not self._behind_fence(self._flight_point_ft(hi)):
            return hi
        lo = self._flight.fence_s() or 0.0
        for _ in range(24):
            mid = (lo + hi) / 2
            if self._behind_fence(self._flight_point_ft(mid)):
                hi = mid
            else:
                lo = mid
        return lo

    def _fence_shade(self):
        """How far the wall has come in, 0 to 1: nothing up to the frame and
        for a swing with no ball in flight, all of it `_FENCE_FADE_S` into
        the flight."""
        if self._flight is None:
            return 0.0
        return min(1.0, self._tail_s() / _FENCE_FADE_S)

    def _compute_fence(self):
        """Lay the wall out for this record: its foot and rim from pole to
        pole, and where the SIDE view stands it.

        From the side the wall is one place on it — where this ball meets
        it, struck or cleared (`BattedFlight.fence_point_ft`), or, for a ball
        that comes down short, straight out along the way it went, so a deep
        fly is seen to fall in front of it. A ball that went foul has no wall
        in that picture, even one hit far enough to reach where the fence's
        curve would run on into the stands. From above and from behind the
        plate it is the whole of it, and runs on past a pole as far as a fair
        ball met it there.
        """
        flight = self._flight
        lo, hi = math.pi / 4.0, 3.0 * math.pi / 4.0
        bearing = None
        if flight is not None:
            point = flight.fence_point_ft() if flight.fence is not None else None
            if point is None:
                point = flight.ground_ft(flight.flight_time_s)
                if not lo - 1e-9 <= math.atan2(point[1], point[0]) <= hi + 1e-9:
                    point = None
            if point is not None:
                bearing = math.atan2(point[1], point[0])
                lo, hi = min(lo, bearing), max(hi, bearing)
        self._fence_bearing = bearing
        self._fence_span = (lo, hi)
        bearings = [lo + (hi - lo) * i / (_FENCE_SAMPLES - 1)
                    for i in range(_FENCE_SAMPLES)]
        self._fence_base = tuple(self._fence_ft(b) for b in bearings)
        self._fence_top = tuple(self._fence_ft(b, park.FENCE_HEIGHT_FT)
                                for b in bearings)

    def _draw_fence(self, surface):
        """The outfield wall, `park.FENCE_HEIGHT_FT` high at
        `park.wall_distance_ft`, once the ball is away (`_fence_shade`).

        SIDE stands it where the ball meets it (`_compute_fence`), as a block
        rising from the ground line with the ball's arc passing over it or
        ending against its face. OVERHEAD draws its foot, the arc across the
        far end of the field. From behind the plate it is a band across the
        horizon, its rim above the foot by the perspective at its distance,
        and solid: what passes behind it is hidden (`_behind_fence`).
        """
        shade = self._fence_shade()
        if shade <= 0.0:
            return

        def faded(color):
            return tuple(round(c * shade) for c in color)

        if self._view == _VIEW_SIDE:
            if self._fence_bearing is not None:
                self._draw_side_fence(surface, faded)
            return
        base = [self._project(p) for p in self._fence_base]
        if self._view == _VIEW_OVERHEAD:
            pygame.draw.lines(surface, faded(gdt.DIM_SOFT), False, base, 2)
            return
        top = [self._project(p) for p in self._fence_top]
        pygame.draw.polygon(surface, faded(_FENCE_FILL), base + top[::-1])
        pygame.draw.lines(surface, faded(gdt.DIM_SOFT), False, top, 1)
        pygame.draw.lines(surface, faded(gdt.DIVIDER), False, base, 1)

    def _draw_side_fence(self, surface, faded):
        """SIDE's wall: the block, and its name where the ball's arc is not.

        A short grey post on the ground line is not obviously a wall, so it
        is labelled — on whichever side of it the arc leaves clear. A home
        run passes over the top and comes down beyond it, so the name goes
        at its foot on the near side, under the ball's path; anything else
        arrives from the near side at or under the rim, so it goes over the
        rim on the far side.
        """
        bearing = self._fence_bearing
        face = self._project(self._fence_ft(bearing))
        back = self._project(self._fence_ft(bearing, beyond_ft=_FENCE_THICKNESS_FT))
        top = self._project(self._fence_ft(bearing, park.FENCE_HEIGHT_FT))[1]
        away = 1.0 if back[0] >= face[0] else -1.0
        width = max(_FENCE_MIN_PX, abs(back[0] - face[0]))
        left = face[0] if away > 0 else face[0] - width
        block = pygame.Rect(round(left), round(top), round(width),
                            max(1, round(face[1] - top)))
        pygame.draw.rect(surface, faded(_FENCE_SIDE_FILL), block)
        pygame.draw.rect(surface, faded(gdt.DIM), block, 1)
        if self._flight.fence == park.OUT_OF_PARK:
            edge, y, side = block.left if away > 0 else block.right, block.bottom - 14, -away
        else:
            edge, y, side = block.right if away > 0 else block.left, block.top - 14, away
        gdt.blit_text(surface, "WALL", self._f()['micro'], (edge + 4 * side, y),
                      faded(gdt.DIM), align='left' if side > 0 else 'right')

    def _axis_label(self):
        """The caption under the view, naming what each screen axis is.

        A method rather than a literal because the SIDE camera swaps foul
        lines with the batter, and which line it is standing on is the one
        thing the player cannot read off the picture — a mirrored swing is
        still a swing. Kept together with the projection so a test can hold
        the two to the same story; a caption that outlives the geometry it
        describes is exactly the fault this view was drawn wrong by before.
        """
        if self._view == _VIEW_OVERHEAD:
            return "OVERHEAD  <- 3B   1B ->"
        if self._view == _VIEW_UMPIRE:
            return "UMPIRE  <- 3B   1B ->"
        if self._side_camera_x() > 0:
            return "FROM 3B SIDE  <- PITCHER   CATCHER ->"
        return "FROM 1B SIDE  <- CATCHER   PITCHER ->"

    def _draw_axis_labels(self, surface):
        rect = self._view_rect()
        gdt.blit_text(surface, self._axis_label(), self._f()['micro'],
                      (rect.x + 6, rect.bottom - 18), gdt.DIM_SOFT)

    # -- moving parts -----------------------------------------------------

    def _field_to_world(self, start, fx, fy, z=None):
        """A point `(fx, fy)` field feet from `start` along the animation's
        frame, in the replay's world feet — at `start`'s height unless `z` is
        given. `field_x = -world_x` (see `spray.field_angle_deg`) is the one
        conversion; a track starts at its own origin, so it is translated
        onto wherever the ball was struck."""
        return (start[0] - fx, start[1] + fy, start[2] if z is None else z)

    def _flight_point_ft(self, t_s):
        """The batted ball, `t_s` seconds after contact, in world feet.

        The animation's own flight (`SwingRecord.flight`), started from the
        point where the bat met the ball rather than from the plate, lifted
        from the height it was met at, and held where it ended: where it first
        touched the ground, or against the wall (`BattedFlight.position_ft`).
        """
        start = self._record.replay_contact.ball_ft
        return self._field_to_world(start, *self._flight.position_ft(t_s, start[2]))

    def _ball_ft(self, now_s):
        """The ball at pitch time `now_s`, or None when there is none to draw.

        The pitch up to the clip's frame. After it, the batted ball on its
        flight; on a miss, the pitch carrying on into the mitt
        (`_MITT_DEPTH_FT`) and stopping there, kept off the dirt on a pitch
        that would have reached it first; and on contact with no flight to
        follow (a record from before flights were kept), nothing — where it
        went is not known.
        """
        rec = self._record
        if now_s <= rec.clip_end_s:
            return rec.ball_at(now_s)
        if self._flight is not None:
            return self._flight_point_ft(now_s - rec.clip_end_s)
        if self._pitch_end_s is None:
            return None
        x, y, z = rec.ball_at(min(now_s, self._pitch_end_s))
        return x, y, max(bat_contact.BALL_RADIUS_FT, z)

    def _drawable(self, point_ft):
        """False, from behind the plate, for a point on or behind the
        camera's lens, which a perspective projection would throw across the
        screen inside out — and for one behind the outfield wall and below
        its rim, which the wall hides (`_behind_fence`)."""
        if self._view != _VIEW_UMPIRE:
            return True
        return (point_ft[1] > -_UMP_CAM_DIST_FT + _UMP_NEAR_PLANE_FT
                and (self._fence_shade() <= 0.0 or not self._behind_fence(point_ft)))

    def _draw_ball_trail(self, surface, now_s):
        """The pitch's path in, and after contact the batted ball's out.

        The pitch trail stops at contact rather than following `now_s` on:
        past that instant the pitch model describes a ball that is no longer
        there. On a miss it carries on into the mitt with the ball. The
        flight's trail is drawn brighter, since it is the thing moving."""
        start, _ = self._window_s()
        end = min(now_s, self._pitch_end_s or self._record.clip_end_s)
        pts = []
        for i in range(_TRAIL_LEN):
            t = _lerp(start, end, i / (_TRAIL_LEN - 1))
            pts.append(self._project(self._ball_ft(t)))
        for i in range(1, len(pts)):
            shade = int(_lerp(40, 150, i / (len(pts) - 1)))
            pygame.draw.line(surface, (shade, shade, shade), pts[i - 1], pts[i], 1)
        self._draw_flight_trail(surface)

    def _draw_flight_trail(self, surface):
        flight_s = self._flight_s()
        if self._view == _VIEW_UMPIRE:
            flight_s = min(flight_s, self._umpire_trail_end_s)
        if flight_s <= 0.0:
            return
        last = None
        for i in range(_FLIGHT_TRAIL_LEN):
            fade = i / (_FLIGHT_TRAIL_LEN - 1)
            point = self._flight_point_ft(flight_s * fade)
            if not self._drawable(point):
                last = None
                continue
            px = self._project(point)
            if last is not None:
                shade = int(_lerp(60, 220, fade))
                pygame.draw.line(surface, (shade, shade, shade), last, px, 2)
            last = px

    def _draw_ball(self, surface, now_s):
        ball = self._ball_ft(now_s)
        if ball is None:
            return
        # The distant ball has a minimum pixel radius. Let the wall cover it
        # progressively, including the cap still visible above a hidden centre.
        rim = (self._rim_in_front_ft(ball) if self._view == _VIEW_UMPIRE
               and self._fence_shade() > 0.0 else None)
        if rim is None and not self._drawable(ball):
            return
        px, py = self._project(ball)
        rx, ry = self._projected_radius(bat_contact.BALL_RADIUS_FT, ball[1])
        if self._flight_s() > 0.0:
            rx, ry = max(rx, _FLIGHT_BALL_MIN_PX), max(ry, _FLIGHT_BALL_MIN_PX)
        rect = pygame.Rect(round(px - rx), round(py - ry),
                           max(1, round(2 * rx)), max(1, round(2 * ry)))
        if rim is not None:
            previous = surface.get_clip()
            clip = previous.copy()
            clip.height = max(0, min(clip.bottom, int(self._project(rim)[1])) - clip.top)
            surface.set_clip(clip)
        pygame.draw.ellipse(surface, gdt.FG, rect)
        # Projected silhouettes can overlap even at true 3D contact.
        # An inner edge keeps the ball distinct without moving its surface.
        pygame.draw.ellipse(surface, gdt.BG, rect, 1)
        if rim is not None:
            surface.set_clip(previous)

    def _draw_bat_track(self, surface, now_s):
        """The barrel's path so far — the 'bat path' the feature is named for —
        and the hands' path under it, dimmer. The two arcs are the two facts
        of a swing (a small hand arc, a barrel whipping around it), and the
        hand path is what makes an inside-out or pulled contact legible as a
        body doing something rather than a line finding a point."""
        t_now = self._swing_t(now_s)
        if t_now <= 0:
            return
        sweet, knob = [], []
        for i in range(_BAT_TRACK_LEN):
            state = self._bat.state_at(t_now * i / (_BAT_TRACK_LEN - 1))
            sweet.append(self._project(state.sweet_spot_ft))
            knob.append(self._project(state.knob_ft))
        for i in range(1, _BAT_TRACK_LEN):
            fade = i / (_BAT_TRACK_LEN - 1)
            shade = int(_lerp(18, 70, fade))
            pygame.draw.line(surface, (shade, shade, shade), knob[i - 1], knob[i], 1)
            shade = int(_lerp(30, 120, fade))
            pygame.draw.line(surface, (shade, shade, shade), sweet[i - 1], sweet[i], 2)

    def _draw_bat(self, surface, now_s, state=None, color=None):
        """The same swept-sphere bat that the contact solver tested."""
        live = state is None
        state = state or self._bat.state_at(self._swing_t(now_s))
        color = color or gdt.FG
        extra = ()
        contact = self._record.replay_contact
        if live and contact is not None and self._replay_progress() >= 1.0:
            extra = (contact.along,)
        for (cx, cy), (rx, ry) in self._bat_ellipses(state, extra):
            pygame.draw.ellipse(
                surface, color,
                pygame.Rect(round(cx - rx), round(cy - ry),
                            max(1, round(2 * rx)), max(1, round(2 * ry))))

    def _draw_ghost(self, surface):
        """Where the bat was when the ball reached the barrel's plane.

        The reference the player reads the error off, and it costs nothing:
        with the path independent of the pitch, "the swing timed properly" is
        *this* swing at a different phase, so the ghost is one more sample of
        the same motion rather than a second bat built from a second model.
        A late swing was still on its way; an early one is already into the
        follow-through, which is one of the things `bat_path` is defined past
        contact for.

        Drawn from contact on, and never before: during the swing it would be
        a second bat moving in step with the first, which reads as a rendering
        fault rather than a reference. The transport holds on the contact
        frame, which is the time to find it.
        """
        if self._replay_progress() < 1.0:
            return
        self._draw_bat(surface, 0.0, state=self._ghost, color=(90, 90, 90))

    def _draw_contact_marker(self, surface):
        """Where the bat and the ball actually met.

        Falls back to where the barrel arrived when they never met at all — a
        whiff, where the gap between this mark and the ball is exactly what
        the view is for. On contact the transport holds *at* this instant, so
        the mark sits on the drawn ball rather than somewhere neither the bat
        nor the ball ever reached; it stays up while the ball flies away from
        it.
        """
        if self._replay_progress() < 1.0:
            return
        contact = self._record.replay_contact
        point = contact.ball_ft if contact is not None else self._swing.contact_ft
        px, py = self._project(point)
        pygame.draw.circle(surface, gdt.FG, (int(px), int(py)), 9, 1)
        pygame.draw.line(surface, gdt.FG, (px - 12, py), (px + 12, py), 1)
        pygame.draw.line(surface, gdt.FG, (px, py - 12), (px, py + 12), 1)
        self._draw_missed_ball(surface, contact)

    def _draw_missed_ball(self, surface, contact):
        """On a miss, the ball as it was when the barrel arrived — outlined.

        The crosshair beside it marks where the bat got to, and the two
        together are the miss: one moment, two objects, however far apart the
        swing left them. It is also the frame `BALL AT` reports, which is why
        it has to be drawn now that the clip carries on to the plate — without
        it the panel names a depth that is nowhere on screen, and the solid
        ball sitting on the plate is a later instant than the mark.

        Outlined rather than filled, and never on a contact: the solid circle
        is *the* ball, and a second filled one would read as two balls rather
        than as one ball twice.
        """
        rec = self._record
        if contact is not None:
            return
        # A late miss ends *at* the barrel's arrival, so the outline would be
        # a halo around the ball already drawn there. One ball, one circle.
        if rec.clip_end_s <= rec.bat_arrival_s:
            return
        px, py = self._project(rec.ball_at(rec.bat_arrival_s))
        pygame.draw.circle(surface, gdt.DIM, (int(px), int(py)), 5, 1)

    def _draw_spray(self, surface):
        """Where the ball went, drawn from where it was struck.

        OVERHEAD only, and this is what that view was always for — the module
        docstring calls it the view "where pull-versus-oppo contact reads", and
        until the ball had a bearing there was nothing there to read.

        **This is the track the animation flew, not a second answer to the
        same question**, and getting that wrong is what this method is a
        rewrite of. It used to draw `Contact.spray_deg` — the bearing the
        *bat* pointed — under a docstring claiming it was the number the
        animation used. For fouls it never was: a tipped ball keeps a
        fair-looking bearing while the ball itself deflects into foul ground,
        so the ray and the flight disagreed by a median of 40.7 degrees, 45%
        of fouls were drawn as a *fair* ray under a FOUL banner, and on 272 of
        600 the animation put the ball behind the plate while this pointed
        forward. `spray.foul_departure_deg` answers that question once now,
        upstream, and `SwingRecord.flight_path` carries the track that came of
        it.

        **The ray and the drawn bat describe one collision.** The bat is near
        square at contact and the ball leaves about 1.6 times as far round as
        the bat's face points (`bat_ball_collision`), so on an on-time swing
        the ray lies within a few degrees of the face normal. It did not
        always: the bat used to be drawn 49 degrees past square on a middle
        pitch, beside a ray `spray` had remapped to centre field.

        Drawn as the real path rather than its tangent, because
        `batted_ball_path` bends the flight by up to 18 ft. Anchored at the
        contact point rather than at home plate, where the animation flies it
        from: the distance between them is not worth a ray that appears to
        leave from somewhere the ball never was.

        From the contact frame on, like the contact marker and for the same
        reason — until the two have met there is no direction yet.
        """
        if self._view != _VIEW_OVERHEAD or self._replay_progress() < 1.0:
            return
        contact = self._record.replay_contact
        if contact is None:
            return

        deg = self._record.departure_or_spray_deg
        if deg is None:
            return
        points = [self._project(p) for p in self._spray_track_ft(deg)]

        foul = spray.is_foul(deg)
        color = gdt.DIM if foul else gdt.FG
        for a, b in zip(points, points[1:]):
            _draw_dashed_line(surface, color, a, b, dash=7, gap=6)
        a, b = points[0], points[-1]

        side = "PULL" if deg > 0 else "OPPO"
        text = "%s %.0f%s" % (side, abs(deg), _DEGREE)
        if foul:
            text = "FOUL  " + text
        # Labelled where the ray *leaves* the view, not at its end. The ray
        # is drawn long enough to run out of the frame from anywhere inside
        # it, so a label at the end was clipped with the rest and had never
        # once appeared on screen. Anchored a few pixels inside the edge it
        # exits through, on the side of the ray away from the nearer edge.
        rect = self._view_rect()
        ex, ey = _exit_point(a, b, rect.inflate(-24, -24))
        align = 'right' if ex > rect.centerx else 'left'
        x = ex - 8 if align == 'right' else ex + 8
        y = min(max(ey - 6, rect.y + 4), rect.bottom - 18)
        gdt.blit_text(surface, text, self._f()['micro'], (x, y), color,
                      align=align)

    def _spray_track_ft(self, deg):
        """The drawn ray as world-feet points: the ball's own track.

        `SwingRecord.flight_path` is the `BattedBallPath` the animation
        actually flew, in field feet from home plate, so this is a piece of
        that object rather than a line reconstructed from a bearing — which is
        the whole point. `field_x = -world_x` (see `spray.field_angle_deg`) is
        the one conversion; the track is then translated onto the contact
        point, which it can be because a path starts at its own origin.

        Falls back to a straight ray at `deg` when there is no path — a whiff
        has none, and neither does a foul played with the animation switched
        off. That fallback is a *bearing* and says so; it is not a second
        flight model.
        """
        start = self._record.replay_contact.ball_ft
        path = self._record.flight_path
        if path is None or getattr(path, "carry_ft", 0.0) <= 1e-6:
            direction = spray.world_direction(
                deg, spray.spin_for(self._record.handedness))
            return [start,
                    tuple(start[i] + _SPRAY_RAY_FT * direction[i]
                          for i in range(3))]
        # Only the first stretch of the flight. The ball itself flies the
        # rest after the contact frame (`_flight_point_ft`).
        span = min(1.0, _SPRAY_RAY_FT / path.carry_ft)
        return [self._field_to_world(
                    start, *path.point_ft(span * i / _SPRAY_TRACK_SAMPLES))
                for i in range(_SPRAY_TRACK_SAMPLES + 1)]

    # -- numbers ----------------------------------------------------------

    def _draw_stats(self, surface):
        panel = self._panel_rect()
        rect = self._view_rect()
        fonts = self._f()
        rec = self._record
        top = rect.bottom + 16

        self._draw_timing_scale(surface, panel.x + 24, top, panel.width - 48)

        cells = [
            ("TIMING", self._timing_text()),
            # On contact, where the ball was struck — the frame on screen. On
            # a miss, where it had got to when the barrel arrived, which is
            # the instant the crosshair marks and `_draw_missed_ball` outlines
            # rather than the last frame, since that clip runs on to the
            # plate. It read `contact_depth_ft` unconditionally, so a late
            # swing showed the ball 6 ft behind the one it drew.
            ("BALL AT", "%+.1f FT" % (rec.replay_contact.depth_ft
                                      if rec.contact is not None else rec.struck_depth_ft)),
            ("BARREL AT", "%+.1f FT" % rec.barrel_depth_ft),
            ("RESULT", self._result_text()),
            ("PITCH", "%s %.0f MPH" % (rec.pitch_type or "-", rec.speed_mph or 0)),
            ("QUALITY", "-" if rec.contact_quality is None
                        else "%.2f" % rec.contact_quality),
            ("BAT / BALL", self._offset_text()),
            ("EXIT VELO", "-" if rec.exit_velocity_mph is None
                          else "%.0f MPH" % rec.exit_velocity_mph),
        ]
        col_w = (panel.width - 48) // 4
        for i, (label, value) in enumerate(cells):
            cx = panel.x + 24 + (i % 4) * col_w
            cy = top + 54 + (i // 4) * 46
            gdt.blit_text(surface, label, fonts['micro'], (cx, cy), gdt.DIM)
            gdt.blit_text(surface, value, fonts['med'], (cx, cy + 15), gdt.FG)

    def _draw_timing_scale(self, surface, x, y, width):
        """The timing this swing had, and where in it the swing landed.

        **The bands are measured, not assumed** — `SwingRecord.timing_windows_ms`
        re-sweeps this swing against its own pitch, so the outer band is where
        it would have touched the ball at all and the inner one where it would
        have been fair. They used to be `perfect_ms` / `foul_ms`, 30 and 60 ms
        scaled by difficulty, inherited from the timing *gate* the geometry
        replaced; by the end they were fiction, drawing an ON TIME band across
        a range over which quality ran from 1.00 to 0.12.

        The measured bands are **strongly asymmetric** — roughly -42..+81 ms at
        AMATEUR — and that asymmetry is the most useful thing on the bar: a
        late bat still catches the ball on the handle, an early one runs out of
        barrel. A symmetric pair of constants could not show it, and the player
        has no other way to learn it.
        """
        rec = self._record
        fonts = self._f()
        windows = rec.timing_windows_ms
        reach = max(abs(v) for v in (windows.contact or (0.0, 0.0)))
        span = max(reach * 1.2, abs(rec.signed_timing_ms) * 1.15, 40.0)
        centre = x + width / 2

        def at(ms):
            return centre + (max(-span, min(span, ms)) / span) * (width / 2)

        def band(pair, color):
            if pair is None:
                return
            lo, hi = at(pair[0]), at(pair[1])
            pygame.draw.rect(surface, color,
                             pygame.Rect(lo, bar_y - 7, max(1.0, hi - lo), 14))

        bar_y = y + 22
        pygame.draw.line(surface, gdt.DIVIDER, (x, bar_y), (x + width, bar_y), 1)
        # Any contact, then the fair band inside it.
        band(windows.contact, (38, 38, 38))
        band(windows.fair, (78, 78, 78))
        self._draw_budget_ticks(surface, at, bar_y)

        gdt.blit_text(surface, "EARLY", fonts['micro'], (x, y), gdt.DIM_SOFT)
        gdt.blit_text(surface, "LATE", fonts['micro'],
                      (x + width, y), gdt.DIM_SOFT, align='right')

        marker = at(max(-span, min(span, rec.signed_timing_ms)))
        pygame.draw.line(surface, gdt.FG,
                         (marker, bar_y - 12), (marker, bar_y + 12), 2)
        self._draw_assist(surface, at, bar_y, y)

    def _draw_budget_ticks(self, surface, at, bar_y):
        """How much of the clock the difficulty covers for free.

        Ticks rather than a third band, because the assist budget and the fair
        window very nearly coincide — measured on a well-aimed swing, +/-39 ms
        of budget against a fair window of -41..+42 at ROOKIE, and +/-26
        against -32..+33 at AMATEUR. A band would imply a distinction that is
        not there and would be drawn all but on the edge of the one beneath it.
        As ticks it reads as what it is: inside here the slide covers the error
        outright, which at every difficulty is very nearly the same line as
        squaring the ball up.
        """
        budget = self._record.timing_assist_ms
        if budget <= 0.0:
            return
        for ms in (-budget, budget):
            px = at(ms)
            pygame.draw.line(surface, gdt.DIM_SOFT,
                             (px, bar_y - 7), (px, bar_y - 2), 1)
            pygame.draw.line(surface, gdt.DIM_SOFT,
                             (px, bar_y + 2), (px, bar_y + 7), 1)

    def _draw_assist(self, surface, at, bar_y, y):
        """Where the engine put the swing, against where the player put it.

        `bat_contact` slides a swing by up to `timing_assist_s` before sweeping
        it, so a swing that reads 40 ms late can still meet the ball squarely —
        and the quality it scores is charged for exactly that borrowed time.
        Leaving it off the panel would put this screen back to reporting a
        number the player has no way to account for, which is the fault the
        model change removed: the old cushion charged for its reach too, as
        five inches of "bat over ball" that no aim error explained.

        Drawn dim and thin against the player's own solid marker: the bright
        one is what they did, which is the thing worth learning.
        """
        rec = self._record
        shift_ms = rec.shift_s * 1000.0
        if abs(shift_ms) < 1.0:
            return
        slid = at(rec.signed_timing_ms + shift_ms)
        pygame.draw.line(surface, gdt.DIM,
                         (slid, bar_y - 12), (slid, bar_y + 12), 1)
        gdt.blit_text(surface, "ASSIST %.0f MS" % abs(shift_ms),
                      self._f()['micro'], (slid, y + 34), gdt.DIM,
                      align='center')

    def _timing_text(self):
        rec = self._record
        if rec.timing_label == "ON TIME":
            return "ON TIME"
        return "%s %.0f MS" % (rec.timing_label, abs(rec.signed_timing_ms))

    def _offset_text(self):
        inches = self._record.vertical_offset_inches
        if inches is None:
            return "-"
        # Positive offset means the bat sat below the ball (pygame y-down),
        # which is what `hit_outcome_manager.contact_metrics` means by it.
        return "%.1f IN %s" % (abs(inches), "UNDER" if inches > 0 else "OVER")

    def _result_text(self):
        rec = self._record
        if rec.made_contact == "swung_and_miss":
            return "WHIFF"
        if rec.made_contact == "fouled":
            # A foul fly that was caught is recorded as the out it was.
            return (outcomes.FOUL_OUT_DISPLAY
                    if rec.outcome in outcomes.BATTED_OUT_OUTCOMES else "FOUL")
        return (rec.outcome or "IN PLAY").upper()
