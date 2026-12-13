"""Analytic base-path motion in real feet and seconds, without pygame or RNG.

The batter's fitted home-to-first time includes the swing recovery and start.
Integrating a short delay, acceleration, then cruise to that exact endpoint
keeps the picture on the clock used by both infield and extra-base races.
Defenders use their own speed and current momentum on a fixed approach to
the bag; its arrival and its drawn position are two readings of one path.
"""

import copy
import math
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from functools import cached_property

from strikefactor.gameplay.base_geometry import BASE_FT
from strikefactor.gameplay.infield_timing import FIRST_BASE_FT

# Where the batter stands, in field feet from the plate's apex: the middle of
# his box, 6 in off a 17 in plate and 4 ft wide, level with the plate's centre.
# `+x` is the first-base side, so a right-hander is at `-x`.
BATTERS_BOX_OFFSET_FT = (3.2, 0.7)


def batters_box_ft(handedness):
    """The batter's standing spot for `handedness` ("L" or anything else)."""
    side = 1.0 if handedness == "L" else -1.0
    return (side * BATTERS_BOX_OFFSET_FT[0], BATTERS_BOX_OFFSET_FT[1])


@dataclass(frozen=True)
class BatterRun:
    arrival_s: float
    # Where the run starts. **Drawing only**: `arrival_s` is a fitted
    # home-to-first time that already starts in the box, on each side of the
    # plate, so the origin changes the line he runs and not when he gets there.
    origin: tuple = (0.0, 0.0)

    @property
    def start_delay_s(self):
        return 0.05 * self.arrival_s

    @property
    def acceleration_s(self):
        return 0.22 * self.arrival_s

    @property
    def cruise_fts(self):
        return 90.0 / (self.arrival_s - self.start_delay_s - self.acceleration_s / 2)

    def time_at(self, distance_ft):
        """When he is `distance_ft` of his 90 up the line (`position_at` inverted)."""
        ramp = self.acceleration_s
        if distance_ft <= self.cruise_fts * ramp / 2:
            return self.start_delay_s + math.sqrt(2 * ramp * max(0.0, distance_ft) / self.cruise_fts)
        return self.start_delay_s + ramp / 2 + distance_ft / self.cruise_fts

    def time_short_of_first(self, feet):
        """When he is `feet` from the bag, measured along the line he runs."""
        return self.time_at(90.0 * (1.0 - feet / math.dist(self.origin, FIRST_BASE_FT)))

    def position_at(self, elapsed_s):
        t = max(0.0, elapsed_s - self.start_delay_s)
        ramp = self.acceleration_s
        if elapsed_s >= self.arrival_s:
            # Run through the bag, with a short deceleration on the far side,
            # along the line he came in on.
            since = elapsed_s - self.arrival_s
            beyond = 10.0 * (1.0 - math.exp(-self.cruise_fts * since / 10.0))
            line = math.dist(self.origin, FIRST_BASE_FT)
            return tuple(b + (b - a) * beyond / line
                         for a, b in zip(self.origin, FIRST_BASE_FT))
        if t < ramp:
            distance = self.cruise_fts * t * t / (2 * ramp)
        else:
            distance = self.cruise_fts * (t - ramp / 2)
        return tuple(a + (b - a) * distance / 90.0
                     for a, b in zip(self.origin, FIRST_BASE_FT))


@dataclass(frozen=True)
class BaseApproach:
    origin: tuple
    target: tuple
    start_s: float
    speed_fts: float
    acceleration_s: float
    initial_fraction: float = 0.0

    @property
    def distance_ft(self):
        return math.dist(self.origin, self.target)

    @property
    def initial_fts(self):
        return self.speed_fts * min(1.0, max(0.0, self.initial_fraction))

    @property
    def acceleration(self):
        return self.speed_fts / max(0.001, self.acceleration_s)

    @property
    def ramp_s(self):
        return (self.speed_fts - self.initial_fts) / self.acceleration

    @property
    def duration_s(self):
        distance = self.distance_ft
        ramp_distance = (self.initial_fts + self.speed_fts) * self.ramp_s / 2
        if distance <= ramp_distance:
            return 2 * distance / (math.sqrt(self.initial_fts ** 2 + 2 * self.acceleration * distance)
                                   + self.initial_fts) if distance else 0.0
        return self.ramp_s + (distance - ramp_distance) / self.speed_fts

    @property
    def arrival_s(self):
        return self.start_s + self.duration_s

    def position_at(self, elapsed_s):
        if elapsed_s >= self.arrival_s:
            return self.target
        t = max(0.0, elapsed_s - self.start_s)
        ramp_t = min(t, self.ramp_s)
        distance = (self.initial_fts * ramp_t + self.acceleration * ramp_t ** 2 / 2
                    + self.speed_fts * max(0.0, t - self.ramp_s))
        fraction = min(1.0, distance / self.distance_ft) if self.distance_ft else 1.0
        return tuple(a + (b - a) * fraction for a, b in zip(self.origin, self.target))


# ---- Continuous routes around the diamond ---------------------------------

def _unit(vector):
    length = math.hypot(*vector) or 1.0
    return tuple(x / length for x in vector)


def _corner_direction(base):
    before, after = BASE_FT[base - 1], BASE_FT[base + 1]
    return _unit(tuple(c - a for a, c in zip(before, after)))


# A runner carries through a bag he is rounding at this share of top speed,
# forward or retracing.
ROUNDING_SPEED_SHARE = 0.72
# A runner behind another keeps at least this far back along the base path:
# off a bag the runner in front is standing on, and on a home-run trot.
# Runner markers are ~6 px across at 1.85 px/ft, so this keeps two apart.
RUNNER_SPACING_FT = 12.0

# How far off his bag a runner is when the ball is hit: the standing lead plus
# the shuffle he takes as the pitch is delivered (primary + secondary).
LEAD_FT = {1: 18.0, 2: 20.0, 3: 15.0}
# The lead off third is taken in foul ground, so a batted ball that hits him
# is not an out.
THIRD_LEAD_FOUL_FT = 3.0
# How long a runner who is not going takes to start back to his bag: after
# contact on a foul, after a fielder gets the ball on a fair one.
LEAD_RETURN_REACTION_S = 0.20
# How long a runner holding his lead takes to go once a ball still in the air
# can no longer be caught. Longer than a grounder's break: a liner has to be
# seen past the infielders. It costs nothing at 0.4 s (forced at second on 6
# in 100 balls that fell in with a runner on first, as at 0.2 s) and starts
# to cost at 0.6 s (8 in 100).
DROP_READ_REACTION_S = 0.40


def lead_point_ft(base, lead_ft=None):
    """Where a runner leading off `base` stands at contact."""
    lead = LEAD_FT[base] if lead_ft is None else lead_ft
    along = _unit(tuple(b - a for a, b in zip(BASE_FT[base], BASE_FT[base + 1])))
    point = tuple(a + lead * d for a, d in zip(BASE_FT[base], along))
    if base == 3:
        foul = THIRD_LEAD_FOUL_FT * min(1.0, lead / max(1e-9, LEAD_FT[3]))
        point = (point[0] - foul / math.sqrt(2), point[1] - foul / math.sqrt(2))
    return point


@dataclass(frozen=True)
class RunLeg:
    origin: tuple
    base: int
    start_s: float
    speed_fts: float
    initial_fts: float = 0.0
    end_fts: float = 0.0
    start_direction: tuple | None = None
    end_direction: tuple | None = None
    cutoff_s: float = math.inf
    # Going back to the bag he led off, having never left it for another. It
    # puts him on his base again but is not a base touched on the way round.
    lead_return: bool = False
    # Where he stops instead of on `base`, giving way to the runner in front,
    # who is standing on it. This leg never touches the bag.
    stop_ft: tuple | None = None

    @property
    def end_ft(self):
        return BASE_FT[self.base] if self.stop_ft is None else self.stop_ft

    @cached_property
    def samples(self):
        target = self.end_ft
        straight = _unit(tuple(b - a for a, b in zip(self.origin, target)))
        start = self.start_direction or straight
        end = self.end_direction or straight
        handle = min(8.0, math.dist(self.origin, target) / 3)
        p = tuple(a + handle * d for a, d in zip(self.origin, start))
        q = tuple(b - handle * d for b, d in zip(target, end))
        points, distances = [self.origin], [0.0]
        for i in range(1, 41):
            t = i / 40
            point = tuple((1-t)**3*a + 3*(1-t)**2*t*b + 3*(1-t)*t*t*c + t**3*d
                          for a, b, c, d in zip(self.origin, p, q, target))
            distances.append(distances[-1] + math.dist(points[-1], point))
            points.append(point)
        return tuple(points), tuple(distances)

    # A leg is frozen, so its timing is read once, like `samples`.
    @cached_property
    def acceleration_s(self):
        return min(0.70 if self.initial_fts == 0 else 0.24,
                   self.samples[1][-1] / max(1.0, self.speed_fts) / 3)

    @cached_property
    def braking_s(self):
        return min(0.24, self.samples[1][-1] / max(1.0, self.speed_fts) / 3)

    @cached_property
    def duration_s(self):
        # Accelerate and brake along the curved path, never above top speed.
        lost = ((self.speed_fts-self.initial_fts)*self.acceleration_s
                + (self.speed_fts-self.end_fts)*self.braking_s) / 2
        return (self.samples[1][-1] + lost) / self.speed_fts

    @cached_property
    def arrival_s(self):
        return self.start_s + self.duration_s

    def distance_at(self, time_s):
        t = min(self.duration_s, max(0.0, time_s - self.start_s))
        ramp = self.acceleration_s
        if ramp == 0:
            return 0.0
        if t <= ramp:
            return self.initial_fts*t + (self.speed_fts-self.initial_fts)*t*t/(2*ramp)
        first = (self.initial_fts + self.speed_fts)*ramp/2
        cruise = self.duration_s - ramp - self.braking_s
        if t <= ramp + cruise:
            return first + self.speed_fts*(t-ramp)
        down = t-ramp-cruise
        return (first + self.speed_fts*cruise + self.speed_fts*down
                - (self.speed_fts-self.end_fts)*down*down/(2*self.braking_s))

    def position_at(self, time_s):
        if time_s >= self.arrival_s:
            return self.end_ft
        points, distances = self.samples
        distance = self.distance_at(time_s)
        i = min(len(points)-2, max(0, bisect_right(distances, distance)-1))
        u = (distance-distances[i]) / max(1e-9, distances[i+1]-distances[i])
        return tuple(a+(b-a)*u for a, b in zip(points[i], points[i+1]))


@dataclass
class CircuitRun:
    first: BatterRun | None
    sprint_fts: float
    start_base: int = 0
    pieces: list = field(default_factory=list)
    first_cutoff_s: float = math.inf
    target_base: int = 1
    stopped_at_s: float | None = None
    returning: bool = False
    run_through_first: bool = False  # keep the first-leg deceleration beyond the bag when holding
    advance_used: bool = False  # a corrective return never grants a new automatic advance
    box_ft: tuple | None = None  # where a batter who never leaves home is standing
    # Feet off `start_base` at contact. A runner with a lead is not on his bag
    # at time zero: he either breaks from the lead (`commit_next`) or goes
    # back to the bag (`return_from_lead`), and until he does either he owes a
    # retouch on a catch like anyone else who is off his base.
    lead_ft: float = 0.0

    def __post_init__(self):
        if self.start_base:
            self.target_base = self.start_base
        elif self.first is not None:
            self.advance_used = True

    @property
    def top_fts(self):
        # Curves, acceleration and braking are explicit here. Multiplying
        # by the old running-start efficiency would charge those losses twice.
        return max(1.0, self.sprint_fts)

    @property
    def lead_point(self):
        return lead_point_ft(self.start_base, self.lead_ft)

    def on_lead(self, time_s):
        """Has he neither left his lead for the next base nor got back to his own?"""
        if self.lead_ft <= 0 or self.returning or self.target_base != self.start_base:
            return False
        if not self.pieces:
            return True
        return (len(self.pieces) == 1 and self.pieces[0].lead_return
                and time_s < min(self.pieces[0].arrival_s, self.pieces[0].cutoff_s))

    def return_from_lead(self, time_s=LEAD_RETURN_REACTION_S):
        """Go back to the bag: the ball is dead, or a fielder has it."""
        if self.on_lead(time_s) and not self.pieces:
            self.pieces.append(RunLeg(self.lead_point, self.start_base, time_s,
                                      self.top_fts, lead_return=True))

    def arrival_at(self, base):
        if base == self.start_base and self.lead_ft <= 0:
            return 0.0
        for piece in self.pieces:
            if piece.base == base and piece.arrival_s <= piece.cutoff_s and piece.stop_ft is None:
                return piece.arrival_s
        if base == 1 and self.first is not None and self.first.arrival_s <= self.first_cutoff_s:
            return self.first.arrival_s
        return math.inf

    @property
    def arrival_s(self):
        return self.pieces[-1].arrival_s if self.pieces else self.arrival_at(self.target_base)

    def position_at(self, time_s):
        if self.stopped_at_s is not None:
            time_s = min(time_s, self.stopped_at_s)
        if self.first is not None and time_s <= self.first_cutoff_s:
            return self.first.position_at(time_s if self.run_through_first else min(time_s, self.first.arrival_s))
        for piece in self.pieces:
            if time_s <= min(piece.cutoff_s, piece.arrival_s):
                return piece.position_at(time_s)
        if self.target_base == 0 and self.box_ft is not None:
            return self.box_ft
        if not self.pieces and self.lead_ft > 0 and self.target_base == self.start_base:
            return self.lead_point
        if self.giving_way:
            return self.pieces[-1].stop_ft
        return BASE_FT[self.target_base]

    def velocity_at(self, time_s):
        if time_s >= self.arrival_s and not (self.run_through_first and self.first is not None and not self.pieces):
            return (0.0, 0.0)
        a, b = self.position_at(time_s), self.position_at(time_s + 0.001)
        return tuple((y-x)/0.001 for x, y in zip(a, b))

    def _truncate(self, time_s):
        """End the played route at `time_s`, keeping everything before it.

        The leg in progress is cut there and any leg that has not started
        is dropped. Cutting only the last leg used to leave a rounding tail
        running after a retreat: the runner kept going to the bag, touched
        it after he had turned back, and then jumped onto the return leg.
        """
        kept = []
        for piece in self.pieces:
            if piece.start_s >= time_s:
                continue
            if time_s < min(piece.cutoff_s, piece.arrival_s):
                piece = replace(piece, cutoff_s=time_s)
            kept.append(piece)
        self.pieces[:] = kept
        if (not kept and self.first is not None
                and time_s < min(self.first_cutoff_s, self.first.arrival_s)):
            self.first_cutoff_s = time_s

    def commit_next(self, time_s, *, retouch=False):
        """Change only the unplayed tail; committed movement never jumps.

        A runner still on his lead breaks for the next base from where he is.
        `retouch` is for a ball that was caught: he has to touch his own bag
        first, so he carries on to it and goes from there.
        """
        if (self.target_base >= 4 or self.stopped_at_s is not None or self.returning
                or self.giving_way):
            return False
        self.advance_used = True
        current, nxt = self.target_base, self.target_base + 1
        origin = BASE_FT[current]
        if self.on_lead(time_s) and not retouch:
            origin = self.position_at(time_s)
            self._truncate(time_s)
            start, initial, direction = time_s, 0.0, None
        elif time_s < self.arrival_s:
            point = self.position_at(time_s)
            velocity = self.velocity_at(time_s)
            speed = min(self.top_fts, math.hypot(*velocity))
            self._truncate(time_s)
            tail = RunLeg(point, current, time_s, self.top_fts, speed,
                          self.top_fts*ROUNDING_SPEED_SHARE,
                          _unit(velocity), _corner_direction(current))
            self.pieces.append(tail)
            start, initial, direction = tail.arrival_s, tail.end_fts, tail.end_direction
        else:
            start, initial, direction = time_s, 0.0, None
            if self.first is not None and not self.pieces:
                if self.run_through_first:
                    origin = self.position_at(time_s)
                    velocity = self.velocity_at(time_s)
                    initial = min(self.top_fts, math.hypot(*velocity))
                    direction = _unit(velocity) if initial > 0 else None
                self.first_cutoff_s = time_s if self.run_through_first else self.first.arrival_s
        self.pieces.append(RunLeg(origin, nxt, start, self.top_fts, initial,
                                  start_direction=direction))
        self.target_base = nxt
        return True

    def preview_next(self, time_s, *, retouch=False):
        projected = copy.deepcopy(self)
        projected.commit_next(time_s, retouch=retouch)
        return projected

    def projected_next(self, time_s):
        return self.preview_next(time_s).arrival_s

    def touches(self, through_s=math.inf):
        if self.stopped_at_s is not None:
            through_s = min(through_s, self.stopped_at_s)
        contacts = [(p.base, p.arrival_s) for p in self.pieces
                    if p.arrival_s <= p.cutoff_s and not p.lead_return and p.stop_ft is None]
        if self.first is not None and self.first.arrival_s <= self.first_cutoff_s:
            contacts.insert(0, (1, self.first.arrival_s))
        return tuple((b, t) for b, t in contacts if t <= through_s)

    def base_at(self, time_s):
        return next((base for base, t in reversed(self.touches(time_s))), self.start_base)

    def progress_ft(self, time_s):
        """How far round the bases he is: 90 ft per bag touched, plus his
        distance along the line to the next one. A lead counts; running
        through or rounding a bag he has not touched yet does not."""
        base = self.base_at(time_s)
        if base >= 4:
            return 360.0
        point, a, b = self.position_at(time_s), BASE_FT[base], BASE_FT[base + 1]
        along = sum((p - x) * (y - x) for p, x, y in zip(point, a, b)) / 90.0
        return 90.0 * base + min(90.0, max(0.0, along))

    def contacts(self, base):
        """`(arrive_s, leave_s)` for each time the runner is on `base`.

        Read off the played and planned legs. A bag he carries through is a
        zero-length contact; a bag he holds has `leave_s = inf`. Nothing
        after a retirement counts.
        """
        out_s = math.inf if self.stopped_at_s is None else self.stopped_at_s
        arrivals = []
        if base == self.start_base and self.start_base > 0 and self.lead_ft <= 0:
            arrivals.append((0.0, 0))
        if base == 1 and self.first is not None and self.first.arrival_s <= self.first_cutoff_s:
            arrivals.append((self.first.arrival_s, 0))
        for i, piece in enumerate(self.pieces):
            if piece.base == base and piece.arrival_s <= piece.cutoff_s and piece.stop_ft is None:
                arrivals.append((piece.arrival_s, i + 1))
        spans = []
        for arrive, after in arrivals:
            if arrive > out_s:
                continue
            leave = next((p.start_s for p in self.pieces[after:] if p.start_s >= arrive), math.inf)
            if base == 1 and after == 0 and self.first is not None and self.run_through_first:
                leave = min(leave, self.first.arrival_s)
            spans.append((arrive, min(leave, out_s)))
        return tuple(spans)

    def retrace_to(self, base, time_s):
        """Go back to `base`, retouching every bag passed on the way out.

        A runner returning to his original base must touch the bases in
        reverse order (OBR 5.09(c)(2)), so a return from beyond second to
        first goes through second rather than across the diamond. He
        carries through an intermediate bag at rounding speed. Past
        positions and contacts are kept; only the unplayed tail changes.
        """
        point = self.position_at(time_s)
        last = self.base_at(time_s)
        self._truncate(time_s)
        stops = [b for b in range(max(last, base), base - 1, -1)]
        if len(stops) > 1 and math.dist(point, BASE_FT[stops[0]]) < 1e-6:
            stops = stops[1:]
        start, initial, direction, origin = time_s, 0.0, None, point
        for i, stop in enumerate(stops):
            through = i < len(stops) - 1
            leg = RunLeg(origin, stop, start, self.top_fts, initial,
                         self.top_fts*ROUNDING_SPEED_SHARE if through else 0.0,
                         direction, tuple(-x for x in _corner_direction(stop)) if through else None)
            self.pieces.append(leg)
            start, initial, direction, origin = leg.arrival_s, leg.end_fts, leg.end_direction, BASE_FT[stop]
        self.target_base, self.returning = base, True

    def return_to(self, base, time_s):
        self.retrace_to(base, time_s)

    def forward_base(self, time_s):
        """The next forward bag when interrupting a corrective return."""
        if not self.returning:
            return self.target_base + 1
        point = self.position_at(time_s)
        for base in range(1, 5):
            if math.dist(point, BASE_FT[base]) < 1e-6:
                return base + 1
        return next((p.base + 1 for p in self.pieces
                     if p.start_s <= time_s < min(p.arrival_s, p.cutoff_s)), self.target_base + 1)

    def resume_to(self, base, time_s):
        """Turn back toward an attempted bag without rewriting past contacts."""
        point = self.position_at(time_s)
        self._truncate(time_s)
        self.pieces.append(RunLeg(point, base, time_s, self.top_fts))
        self.target_base, self.returning = base, False
        self.advance_used = True

    @property
    def giving_way(self):
        """Is he stopping, or stopped, short of his bag for the runner on it?"""
        return bool(self.pieces) and self.pieces[-1].stop_ft is not None

    def give_way(self, spot, time_s):
        """From `time_s`, stop at `spot` short of his bag and wait there.

        The runner in front is standing on that bag, and it is his
        (OBR 5.06(a)(2)). On his way to it he pulls up at `spot` without
        touching it, coming back to it if he is past it; on the bag
        already, he steps back off it. Contacts made before `time_s`
        stand. `resume_to` takes him on to the bag again.
        """
        point = self.position_at(time_s)
        self._truncate(time_s)
        if self.first is not None and not self.pieces:
            # A first leg that reached the bag ends there, touch and all.
            self.first_cutoff_s = min(self.first_cutoff_s, self.first.arrival_s)
        self.pieces.append(RunLeg(point, self.target_base, time_s, self.top_fts, stop_ft=spot))


# ---- The home-run trot ------------------------------------------------------

# The slowest share of his own speed he eases up to. If even that would bring
# him up behind the runner in front, he waits at a bag instead.
MIN_TROT_SHARE = 0.6
# The longest he waits there.
MAX_TROT_HOLD_S = 3.0
# How finely the trot is checked for one runner catching another.
TROT_CHECK_S = 0.1
_TROT_SEARCH_STEPS = 7


def _circle_home(route, time_s, hold_s=None):
    """Commit the rest of his way home from `time_s`, rounding every bag.

    With `hold_s` he first stops at the bag he is going to, or stays on his
    lead, and leaves it `hold_s` after he could have. One giving way to
    the runner in front waits where he is instead. Returns when he
    leaves: the running from then on is what this changed.
    """
    depart_s = time_s
    if route.giving_way:
        # He waits where he gave way, then goes on to the bag and round.
        depart_s = time_s + (hold_s or 0.0)
        route.resume_to(route.target_base, depart_s)
    else:
        if route.returning:
            route.resume_to(route.base_at(time_s) + 1, time_s)
        if hold_s is not None:
            depart_s = (time_s if route.on_lead(time_s) else max(time_s, route.arrival_s)) + hold_s
            if not route.commit_next(depart_s):
                return depart_s
    while route.target_base < 4:
        # Off his lead there is no arrival to round from; he goes now.
        if not route.commit_next(time_s if route.on_lead(time_s)
                                 else max(time_s, route.arrival_s - 0.45)):
            break
    return depart_s


def run_home(route, time_s, *, ahead=None, spacing_ft=RUNNER_SPACING_FT):
    """Send `route` round to score from `time_s` without passing `ahead`.

    A runner who passes a preceding runner is out (OBR 5.09(b)(9)). On a
    home run nobody is throwing, so the runner behind gives way instead.
    `ahead` is the runner in front, already on his way home; until he
    scores this one stays `spacing_ft` behind him along the base path:

    * at full speed, if that does it, as it nearly always does;
    * else at the fastest share of his speed, down to `MIN_TROT_SHARE`,
      that does it: he eases into a trot behind;
    * else he waits at the bag he is going to (or on his lead, or where
      he is giving way) until the runner in front is far enough on, then
      goes no faster than him. This is for two runners who start the trot
      level or close together.

    Movement before `time_s` is never changed, and nor is his own speed:
    only the legs he runs from here. Returns `(pace_fts, hold_s)`, with
    `hold_s` None when he did not stop.
    """
    samples = []
    if ahead is not None and ahead.stopped_at_s is None and math.isfinite(ahead.arrival_s):
        steps = max(1, math.ceil((ahead.arrival_s - time_s) / TROT_CHECK_S))
        samples = [(t, ahead.progress_ft(t)) for t in
                   (time_s + (ahead.arrival_s - time_s) * k / steps for k in range(steps + 1))]

    def behind(pace, hold_s):
        trial = copy.deepcopy(route)
        trial.sprint_fts = pace
        depart_s = _circle_home(trial, time_s, hold_s)
        return all(trial.progress_ft(t) <= front - spacing_ft + 1e-6
                   for t, front in samples if t >= depart_s)

    def search(lo, hi, ok):
        """The `ok` end of [lo, hi] nearest the other, assuming `ok(lo)`."""
        for _ in range(_TROT_SEARCH_STEPS):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if ok(mid) else (lo, mid)
        return lo

    speed = route.sprint_fts
    pace, hold_s = speed, None
    if not behind(speed, None):
        if behind(speed * MIN_TROT_SHARE, None):
            pace = search(speed * MIN_TROT_SHARE, speed, lambda p: behind(p, None))
        else:
            pace = min(speed, ahead.pieces[-1].speed_fts if ahead.pieces else ahead.top_fts)
            hold_s = (0.0 if behind(pace, 0.0)
                      else search(MAX_TROT_HOLD_S, 0.0, lambda h: behind(pace, h)))
    route.sprint_fts = pace
    _circle_home(route, time_s, hold_s)
    route.sprint_fts = speed
    return pace, hold_s
