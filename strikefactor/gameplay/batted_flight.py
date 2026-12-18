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

from strikefactor.gameplay import ball_flight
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


# What the flight's end is called when nothing secured or stopped it first.
LANDS = "LANDS"
FLIGHT_END = "FLIGHT END"
CAUGHT = "CAUGHT"
FIELDED = "FIELDED"
NET = "NET"


@dataclass(frozen=True)
class BattedFlight:
    """One batted ball's flight, as the animation flew it.

    `flight_time_s` is contact to the end of the flight phase: the first
    landing for an airborne ball, the end of the hops for a grounder (after
    which `ground_roll` takes over and the replay stops following it).
    `end_s` is when something ended the ball's travel sooner or later than
    that — a fielder securing it, or the backstop net — and `end_label`
    names it; None when nothing did.
    """

    path: BattedBallPath
    launch_deg: float
    carry_ft: float
    flight_time_s: float
    end_speed_ratio: float = 1.0
    # A grounder's hops, in feet, one per entry; empty for an airborne ball.
    hop_peaks_ft: tuple = ()
    end_s: float = None
    end_label: str = None

    @property
    def is_grounder(self):
        return bool(self.hop_peaks_ft)

    def _phase(self, t_s):
        """How far through the flight time `t_s` is, in [0, 1]."""
        return max(0.0, min(1.0, t_s / max(1e-9, self.flight_time_s)))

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

    def height_ft(self, t_s, contact_z_ft=0.0):
        """How high the ball is `t_s` after contact, in feet.

        **The animation's own arc, plus where it was struck.** The animation
        launches every ball from the grass, because its field has no contact
        height to start from; the replay starts the ball on the bat, so the
        contact height is carried in and bled off over the flight — linearly
        along the path for an airborne ball, so it still comes down exactly
        at the carry, and over the first hop for a grounder, which is the
        ball going down to its first bounce.

        The airborne arc is `ball_flight.height_at_distance_ft` over
        `carry_ft`, which is `HitAnimation._flight_height_ft` — the arc the
        fence was judged against. A grounder's hops are spread evenly over
        the flight *time*, one `peak * sin(pi * frac)` each, the way
        `hit_animation._arc_grounder` lays them out.
        """
        z0 = max(0.0, contact_z_ft)
        if self.is_grounder:
            n = len(self.hop_peaks_ft)
            phase = self._phase(t_s)
            index = min(n - 1, int(phase * n))
            frac = phase * n - index
            lift = self.hop_peaks_ft[index] * math.sin(math.pi * frac)
            bridge = z0 * max(0.0, 1.0 - phase * n)
            return max(0.0, lift + bridge)
        s = self.path_fraction(t_s)
        arc = ball_flight.height_at_distance_ft(
            self.launch_deg, self.carry_ft, s * self.carry_ft)
        return max(0.0, arc + z0 * (1.0 - s))

    def shown(self, cap_s):
        """`(seconds, label)`: how much of this flight a replay shows.

        Whichever comes first of the ball being secured or stopped, its
        flight phase ending, and `cap_s`. Ties go to the fielder, since a
        catch at the instant of landing is still a catch.
        """
        landed = (self.flight_time_s, FLIGHT_END if self.is_grounder else LANDS)
        candidates = [landed]
        if self.end_s is not None:
            candidates.insert(0, (self.end_s, self.end_label or FLIGHT_END))
        t, label = min(candidates, key=lambda c: c[0])
        if cap_s < t:
            return cap_s, FLIGHT_END
        return max(0.0, t), label
