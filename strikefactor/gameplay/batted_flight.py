"""A batted ball's flight in three dimensions, as a function of real time.

`HitAnimation` flies every batted ball off a handful of numbers it settles at
setup: the curved ground track (`batted_ball_path.BattedBallPath`), the launch
angle and carry that give the arc its height, the flight time, and how hard the
ball decelerates along the way. The swing replay wants to show that same ball
leaving the bat, and it has no animation to ask — it is drawn from a stored
`SwingRecord` long after the play ended. `BattedFlight` is those numbers kept,
so the replay can re-evaluate the flight at any instant without a second
flight model growing beside the first. Same contract as `swing_record`: pure
data, real feet and seconds, no pygame.

Positions are in the animation's field frame — feet from the plate, `x`
toward first base, `y` toward centre field — plus a height. The replay
converts to its world frame once (`field_x = -world_x`, see
`spray.field_angle_deg`).
"""

import math
from dataclasses import dataclass
from functools import cached_property

from strikefactor.gameplay import ball_flight, bat_contact, park
from strikefactor.gameplay.batted_ball_path import BattedBallPath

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
#
# These live here rather than in `hit_animation`, which keeps its old private
# names for them, because the replay evaluates the same flight from a module
# that must not import pygame.


def decel_path_fraction(u, end_speed_ratio):
    """Fraction of the path covered at time fraction `u`.

    `end_speed_ratio` is the ball's speed at landing over its average
    speed across the flight. Clamped into [0, 1]: above 1 would mean a
    ball that speeds up on its way down, and below 0 one that goes
    backwards.
    """
    u = max(0.0, min(1.0, u))
    f = max(0.0, min(1.0, end_speed_ratio))
    return (2.0 - f) * u - (1.0 - f) * u * u


def decel_time_fraction(s, end_speed_ratio):
    """Inverse of `decel_path_fraction` — when the ball reaches `s`.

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


# How a flight ends for the replay: where the ball first touches the ground,
# or the face of the outfield wall it struck.
LANDS = "LANDS"
WALL = "WALL"
# A foul stopped in the air by the backstop net, which it then falls down.
NET = "NET"

# How far either side of the fence's rim the replay holds the ball where it
# meets the fence, in feet: a home run at least this far over it, a ball off
# the wall at least this far under.
#
# The replay's twin of `hit_animation._fence_lift_correction`, and needed for
# the same reason: `park.fence_verdict` put the ball on one side of the rim
# off its physical height, but the ball is drawn bigger than it is — at
# least `_FLIGHT_BALL_MIN_PX` across, which at the scale a 400 ft flight is
# framed at (about 2.5 px/ft) is a ball over a foot in radius. A wall-scraper
# clearing by inches would be drawn through the top of the fence, and a ball
# arriving just under it would be drawn over. Two feet puts the drawn ball's
# edge a pixel clear of the rim either way. Solved at the fence and grown
# in evenly from the bat, so it is never more than those few feet.
RIM_CLEARANCE_FT = 2.0


def rim_shift_share(s, fence_s):
    """How much of the shift that clears the rim applies `s` of the way along
    a flight that meets the fence at `fence_s`: grown in evenly from the bat,
    all of it at the fence, and gone again by the landing, so the ball still
    comes down where it carries."""
    if s <= fence_s:
        return s / fence_s
    return max(0.0, 1.0 - s) / max(1e-9, 1.0 - fence_s)


@dataclass(frozen=True)
class BattedFlight:
    """One batted ball's flight, as the animation flew it.

    `flight_time_s` is contact to the end of the flight phase: the landing for
    an airborne ball, the end of the hops for a grounder (after which
    `ground_roll` takes over). The replay follows a ball only as far as it
    first touches something (`end_s`): the landing, a grounder's first
    bounce, the foot of the backstop net, or the outfield wall's face.

    **The park is laid out from the track's origin**, as the animation lays it
    out from `HOME`, so where the ball meets the fence is a question about
    this flight alone (`fence_s`). The replay starts the track where the bat
    met the ball, a foot or two off the plate, and draws the fence from there
    too — so the ball strikes the fence that is drawn.

    `fence` is `park.fence_verdict`'s answer for a fair ball that reached the
    fence — `park.OUT_OF_PARK` for a home run, `park.OFF_THE_WALL` for a ball
    that strikes the face and ends there — and None for any other ball.
    `net_s` is when the backstop net stopped a foul in the air, or None. A
    fielder securing the ball is deliberately not in it: the replay shows
    where the ball was going, so every flight ends the same way.
    """

    path: BattedBallPath
    launch_deg: float
    carry_ft: float
    flight_time_s: float
    end_speed_ratio: float = 1.0
    is_grounder: bool = False
    exit_velocity_mph: float = 0.0
    fence: str = None
    net_s: float = None

    def _phase(self, t_s):
        """How far through the flight time `t_s` is, in [0, 1]."""
        return max(0.0, min(1.0, t_s / max(1e-9, self.flight_time_s)))

    def _time_at_fraction(self, s):
        """When the ball is `s` of the way along its track."""
        return self.flight_time_s * decel_time_fraction(s, self.end_speed_ratio)

    def path_fraction(self, t_s):
        """How far along the ground track the ball is at `t_s`."""
        return decel_path_fraction(self._phase(t_s), self.end_speed_ratio)

    def ground_ft(self, t_s):
        """`(x, y)` field feet from the track's origin, `t_s` after contact.

        The same point `HitAnimation._flight_ground_point` draws at
        `_flight_path_fraction(elapsed / duration)`. Held at the end of the
        track past the flight time.
        """
        return self.path.point_ft(self.path_fraction(t_s))

    def _track_ft(self):
        """The ground track's length, near enough: its chord."""
        return max(1e-6, math.hypot(*self.path.endpoint_ft))

    def first_bounce_ft(self, contact_z_ft):
        """How far along the track a grounder first touches the grass.

        `ball_flight.first_bounce_distance_ft`, from the height it was struck
        at: the ball at its launch angle and exit velocity, started off the
        bat rather than the grass. **Not the animation's first hop.** Those
        hops are drawn for the field's broadcast view and every one of them
        rises first — the same 4 ft for a ball chopped straight down as for
        one hit flat — so followed to its first bounce in the replay, which
        is drawn to scale beside the bat, the field's hop would show a ball
        hit into the ground going up. Held to the track's end.
        """
        reach = ball_flight.first_bounce_distance_ft(
            self.launch_deg, self.exit_velocity_mph, max(0.0, contact_z_ft))
        return max(1e-3, min(reach, self._track_ft()))

    # -- the fence ----------------------------------------------------------

    @cached_property
    def _fence_fraction(self):
        """How far along the track the ball's shadow first comes within a
        ball's radius of the fence's face, or None if it never does.

        The face at the shadow's own bearing (`park.wall_distance_ft`), so a
        track that curves meets the fence where it actually gets to it.
        Bisected on the track, and cached: the arc asks for it at every
        instant it is evaluated. A grounder is left out — it is followed to
        its first bounce, nowhere near a fence.
        """
        if self.is_grounder:
            return None

        def reached(s):
            x, y = self.path.point_ft(s)
            return (math.hypot(x, y) + bat_contact.BALL_RADIUS_FT
                    >= park.wall_distance_ft(math.atan2(y, x)))

        if not reached(1.0):
            return None
        lo, hi = 0.0, 1.0
        for _ in range(40):
            mid = 0.5 * (lo + hi)
            if reached(mid):
                hi = mid
            else:
                lo = mid
        return hi

    def fence_s(self):
        """When the ball reaches the fence along its track — strikes it, or
        passes over it — in seconds after contact; None if it never gets
        there in flight."""
        s = self._fence_fraction
        return None if s is None else self._time_at_fraction(s)

    def fence_point_ft(self):
        """`(x, y)` field feet from the track's origin of the fence's face
        where this ball meets it, or None. The ball is a radius short of it
        then, along its bearing."""
        s = self._fence_fraction
        if s is None:
            return None
        x, y = self.path.point_ft(s)
        bearing = math.atan2(y, x)
        reach = park.wall_distance_ft(bearing)
        return reach * math.cos(bearing), reach * math.sin(bearing)

    def _rim_shift_ft(self, contact_z_ft):
        """What to add to the arc at the fence so the ball meets it on the
        side of its rim the verdict put it: 0, unless it would arrive within
        `RIM_CLEARANCE_FT` of the rim on either side."""
        s = self._fence_fraction
        if self.fence is None or s is None:
            return 0.0
        arrives = (ball_flight.height_at_distance_ft(
            self.launch_deg, self.carry_ft, s * self.carry_ft)
            + contact_z_ft * (1.0 - s))
        x, y = self.path.point_ft(s)
        rim = park.fence_height_ft(math.atan2(y, x))
        if self.fence == park.OUT_OF_PARK:
            return max(0.0, rim + RIM_CLEARANCE_FT - arrives)
        return min(0.0, max(0.0, rim - RIM_CLEARANCE_FT) - arrives)

    # -- the flight ---------------------------------------------------------

    def height_ft(self, t_s, contact_z_ft=0.0):
        """How high the ball is `t_s` after contact, in feet, on its flight as
        flown — before anything stops it (see `position_ft`).

        **The animation's own arc, plus where it was struck.** The animation
        launches every ball from the grass, because its field has no contact
        height to start from; the replay starts the ball on the bat, so the
        contact height is carried in and bled off linearly along the path, so
        the ball still comes down exactly at the carry. The arc is
        `ball_flight.height_at_distance_ft` over `carry_ft`, which is
        `HitAnimation._flight_height_ft` — the arc the fence was judged
        against — moved only to keep a ball that meets the fence clear of
        its rim (`RIM_CLEARANCE_FT`), by a foot or two there and less the
        nearer it is to the bat.

        A grounder's is its flight to the first bounce (`first_bounce_ft`):
        leaving the bat at the launch angle and coming down on a parabola,
        flat on the grass after it.
        """
        z0 = max(0.0, contact_z_ft)
        if self.is_grounder:
            reach = self.first_bounce_ft(z0)
            x = min(reach, self.path_fraction(t_s) * self._track_ft())
            slope = math.tan(math.radians(self.launch_deg))
            drop = (z0 + reach * slope) / (reach * reach)
            return max(0.0, z0 + x * slope - drop * x * x)
        s = self.path_fraction(t_s)
        arc = ball_flight.height_at_distance_ft(
            self.launch_deg, self.carry_ft, s * self.carry_ft)
        shift = self._rim_shift_ft(z0)
        if shift:
            shift *= rim_shift_share(s, self._fence_fraction)
        return max(0.0, arc + z0 * (1.0 - s) + shift)

    @property
    def stop_label(self):
        """What stopped the ball before it came down — `NET` or `WALL` — or
        None if nothing did."""
        if (self.net_s is not None and not self.is_grounder
                and self.net_s < self.flight_time_s):
            return NET
        if self.fence == park.OFF_THE_WALL and self._fence_fraction is not None:
            return WALL
        return None

    @property
    def stop_s(self):
        """When it was stopped, in seconds after contact, or None."""
        label = self.stop_label
        if label == NET:
            return self.net_s
        if label == WALL:
            return self.fence_s()
        return None

    @property
    def end_label(self):
        """How the replay's flight ends: `WALL` for a ball that struck the
        fence, `LANDS` for every ball that came down."""
        return WALL if self.stop_label == WALL else LANDS

    def _drop_s(self, contact_z_ft):
        """`(height, seconds)` of a ball's fall down the net from where it
        stopped: free fall from rest, as `hit_animation` drops it."""
        height = self.height_ft(self.net_s, contact_z_ft)
        return height, math.sqrt(2.0 * height / ball_flight.G_FT_S2)

    def end_s(self, contact_z_ft=0.0):
        """When the replay's flight ends, in seconds after contact.

        The landing for an airborne ball; a grounder's first bounce, at the
        pace the animation rolls it along its track; for a foul into the
        net, the foot of the net it fell down; and for a ball off the wall,
        the instant it struck the face — the replay stops there rather than
        following the carom.
        """
        if self.is_grounder:
            return self._time_at_fraction(
                self.first_bounce_ft(contact_z_ft) / self._track_ft())
        label = self.stop_label
        if label == NET:
            return self.net_s + self._drop_s(contact_z_ft)[1]
        if label == WALL:
            return self.fence_s()
        return self.flight_time_s

    def position_ft(self, t_s, contact_z_ft=0.0):
        """`(x, y, z)`: the ball `t_s` after contact, in field feet from the
        track's origin and feet up — on its flight until it ends
        (`end_s`), and held where it ended after that."""
        t = max(0.0, min(t_s, self.end_s(contact_z_ft)))
        if self.stop_label == NET and t > self.net_s:
            x, y = self.ground_ft(self.net_s)
            height, drop_s = self._drop_s(contact_z_ft)
            fall = min(1.0, (t - self.net_s) / max(1e-9, drop_s))
            return x, y, height * (1.0 - fall * fall)
        x, y = self.ground_ft(t)
        return x, y, self.height_ft(t, contact_z_ft)
