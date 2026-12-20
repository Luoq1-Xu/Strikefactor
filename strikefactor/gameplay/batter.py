"""The batter on screen: his stance, the take, and a swing that goes where
the bat is going.

The sprites are a bank cut from video by `tools/make_batter_sprites.py`:
one take (stance, leg kick, load, and the take itself) and several whole
swings, each at a different height. A real hitter reaches a low pitch by
bending his knees and tipping his spine and bat down, and a high one by
standing tall with the bat flat, so a swing cut from one clip always looks
like it is swinging at that clip's pitch. When the player swings, the batter
plays the swing whose sweet spot at contact is nearest, on screen, to where
`bat_path` says the barrel meets the ball. On the contact sprite the bat is
then turned a little about his hands, and drawn a little longer or shorter,
to put the barrel exactly on the ball: what a hitter's wrists do to the
bat's angle for a lower or higher pitch, and the bat pointing more across
the plate on a pitch away or more at the pitcher on one inside (see
`MAX_BAT_TURN_DEG`). Nothing else is moved or bent and nothing about the
choice is random: every other frame on screen is a frame of real footage.

Two clocks drive it, both the pitch's own:

  * the take runs on the pitch's release: his front foot comes down
    `FOOT_DOWN_AFTER_RELEASE_MS` after it, as in the clip it was cut from,
    and he holds the plant until the swing decision closes. A take
    continues through the recovery between pitches;
  * a swing runs on its contact time: the contact sprite is on screen from
    the instant `PitchSimulation.contact_time` names (when the barrel and
    the ball meet, or when the barrel reaches the contact pose on a miss).
    Before the swing's launch the take is still playing; the swing takes
    over from its launch, a few tens of ms before contact, at the clip's
    own speed. An early swing therefore visibly comes through before the
    ball does and a late one after, and a pitch met out in front arrives
    earlier than one let travel deep, because `contact_time` already does.

Sizes and places are in real feet, through the offsets the tool stores from
his feet: the bank's stance is `stance_height_px` tall, and his feet stand
on `FEET_R`, the ground beside the plate. The left-handed batter is the
right-handed one mirrored about the plate's centre line.
"""

import bisect
import json
import math
import os

import pygame

from strikefactor.config import get_path
from strikefactor.utils.pitch_physics import DEFAULT_CAMERA

BANK_DIR = 'assets/images/batter/trout'

# Where a right-handed batter's feet are on screen: the point every sprite's
# offset is measured from. x keeps him where the old hand-cut stance stood;
# y is the ground where he stands, 0.7 ft nearer the camera than the plate's
# front edge: DEFAULT_CAMERA's centre + 2.5 ft * 2250 / 29.3.
FEET_R = (410, 677)
PLATE_CENTRE_X = DEFAULT_CAMERA.screen_center_x

# Release to his front foot coming down, from the take clip (pitch released
# at 1.69 s, foot down at 1.93 s).
FOOT_DOWN_AFTER_RELEASE_MS = 235

# The bat on the contact sprite can be turned about his hands, and drawn
# longer or shorter, to put the barrel on the ball. Turning it is what a
# hitter's wrists do to the bat's angle from pitch to pitch (it comes
# through steeper on a pitch at the knees than at the belt, as the clips
# show); lengthening it on screen is the bat pointing more across the
# plate, met deeper on a pitch away, and shortening it the bat pointing
# more at the pitcher, met out in front on one inside.
MAX_BAT_TURN_DEG = 15
BAT_LENGTH_RANGE = (0.8, 1.35)
# When the simulation actually found contact, an outside pitch can catch
# the end of the barrel. Limit its projection to about 2.5 ft past the
# top glove at the plate (75 px/ft), even on a foreshortened swing.
MAX_VISIBLE_BAT_PX = 188
MAX_REACH_TURN_DEG = 44
MAX_REACH_STRETCH = 2.2
# Leave room for the rounded cap at the end of the visible barrel.
BARREL_RANGE = (0.5, 0.96)
# What each costs, against px of miss, so a swing nearer as filmed wins:
# turning the bat 5 degrees costs as much as missing by 2 px.
TURN_COST_PX_PER_DEG = 0.4
LENGTH_COST_PX = 40  # for a bat drawn twice as long
SWEET_SPOT_FRACTION = 0.8  # hands to sweet spot, of hands to tip (the tool's)


class _Frame:
    """A sprite and its top-left from his feet (for a right-handed batter).
    `image` faces the way he bats: the bank mirrors it for a left-hander."""
    __slots__ = ('image', 'offset', 't_ms')

    def __init__(self, image, offset, t_ms):
        self.image = image
        self.offset = tuple(offset)
        self.t_ms = t_ms


class _Sequence:
    """Frames on one clock: frame k is up from its t_ms until the next's."""

    def __init__(self, frames):
        self.frames = frames
        self._times = [f.t_ms for f in frames]

    def at(self, t_ms):
        k = bisect.bisect_right(self._times, t_ms) - 1
        return self.frames[max(0, k)]


class _BatLayers:
    """A swing's contact sprite in two layers: him, and the bat out past
    his hands, stored lying flat and pointing right with his hands at
    `pivot`."""

    def __init__(self, body, bat_image, pivot, hands, length, angle_deg):
        self.body = body
        self.bat_image = bat_image
        # The grip up to the top glove is baked into the body. Rotating
        # transparent padding about the original pivot opens a gap there.
        # Anchor the first opaque shaft pixels, keeping the filmed pose.
        grip = max(0, bat_image.get_bounding_rect(min_alpha=128).left - pivot[0])
        a = math.radians(angle_deg)
        self.pivot = (pivot[0] + grip, pivot[1])
        self.hands = (hands[0] + grip * math.cos(a), hands[1] + grip * math.sin(a))
        self.length = length - grip
        self.sweet_distance = SWEET_SPOT_FRACTION * length - grip
        self.angle_deg = angle_deg


class Contact:
    """How a swing meets the ball: the bat turned `turn_deg` (clockwise on
    screen for a right-handed batter) about his hands and drawn `stretch`
    times as long, which puts its sweet spot at `sweet_spot` (from his feet,
    game px, right-handed)."""

    def __init__(self, swing, turn_deg=0.0, stretch=1.0):
        self.swing = swing
        self.turn_deg = turn_deg
        self.stretch = stretch
        layers = swing.layers
        if layers is None:
            self.sweet_spot = swing.sweet_spot
        else:
            a = math.radians(layers.angle_deg + turn_deg)
            r = layers.sweet_distance * stretch
            self.sweet_spot = (layers.hands[0] + r * math.cos(a), layers.hands[1] + r * math.sin(a))
        self._bat = None

    def barrel_gap(self, target):
        """Distance to the visible barrel, including contact off the sweet spot."""
        layers = self.swing.layers
        if layers is None:
            return math.dist(target, self.sweet_spot)
        dx, dy = target[0] - layers.hands[0], target[1] - layers.hands[1]
        a = math.radians(layers.angle_deg + self.turn_deg)
        ux, uy = math.cos(a), math.sin(a)
        length = layers.length * self.stretch
        along = max(BARREL_RANGE[0] * length, min(BARREL_RANGE[1] * length, dx * ux + dy * uy))
        return math.hypot(dx - along * ux, dy - along * uy)

    def bat(self):
        """The bat as drawn, and its top-left from his feet (right-handed)."""
        if self._bat is None:
            layers = self.swing.layers
            img = layers.bat_image
            w, h = img.get_size()
            stretched = pygame.transform.smoothscale(img, (max(1, round(w * self.stretch)), h))
            px, py = layers.pivot[0] * self.stretch, layers.pivot[1]
            angle = layers.angle_deg + self.turn_deg
            turned = pygame.transform.rotozoom(stretched, -angle, 1.0)
            # The pivot's place on the turned image: turned about the centre,
            # clockwise on screen.
            cx, cy = (px - stretched.get_width() / 2, py - h / 2)
            a = math.radians(angle)
            qx = turned.get_width() / 2 + cx * math.cos(a) - cy * math.sin(a)
            qy = turned.get_height() / 2 + cx * math.sin(a) + cy * math.cos(a)
            self._bat = (turned, (layers.hands[0] - qx, layers.hands[1] - qy))
        return self._bat


class Swing(_Sequence):
    def __init__(self, name, frames, launch_ms, contact_index, sweet_spot, layers=None):
        super().__init__(frames)
        self.name = name
        self.launch_ms = launch_ms
        self.contact_index = contact_index
        # The sweet spot on the contact sprite as filmed, from his feet (game
        # px), for a right-handed batter.
        self.sweet_spot = tuple(sweet_spot)
        self.layers = layers

    @property
    def contact_frame(self):
        return self.frames[self.contact_index]

    def meet(self, target, *, reach=False):
        """The `Contact` that puts this swing's sweet spot nearest `target`
        (from his feet, right-handed), within how far the bat may turn and
        stretch."""
        if self.layers is None:
            return Contact(self)
        hx, hy = self.layers.hands
        r0 = self.layers.sweet_distance
        dx, dy = target[0] - hx, target[1] - hy
        turn = math.degrees(math.atan2(dy, dx)) - self.layers.angle_deg
        turn = (turn + 180) % 360 - 180
        limit = MAX_REACH_TURN_DEG if reach else MAX_BAT_TURN_DEG
        turn = max(-limit, min(limit, turn))
        a = math.radians(self.layers.angle_deg + turn)
        # The length along the turned bat that comes nearest the target.
        along = dx * math.cos(a) + dy * math.sin(a)
        if reach:
            # Use as much of the original bat as possible. The ball only
            # has to be on the barrel, not centred on the sweet spot.
            length = self.layers.length
            maximum = min(MAX_REACH_STRETCH, MAX_VISIBLE_BAT_PX / length)
            stretch = min(maximum, max(1.0, along / (BARREL_RANGE[1] * length)))
            stretch = max(BAT_LENGTH_RANGE[0], min(stretch, along / (BARREL_RANGE[0] * length)))
        else:
            stretch = max(BAT_LENGTH_RANGE[0], min(BAT_LENGTH_RANGE[1], along / r0))
        return Contact(self, turn, stretch)


class SwingBank:
    """The take and the swings, loaded from `batter.json`."""

    def __init__(self, folder):
        with open(os.path.join(folder, 'batter.json')) as f:
            meta = json.load(f)
        self.stance_height_px = meta['stance_height_px']
        self.mirrored = False
        cache = {}

        def frame(entry, t_ms):
            name = entry['file']
            if name not in cache:
                cache[name] = pygame.image.load(os.path.join(folder, name)).convert_alpha()
            return _Frame(cache[name], entry['offset'], t_ms)

        take = meta['take']['frames']
        # The stance (sprite 1, t_ms None) is up from the start of the pitch
        # until the leg kick.
        self.take = _Sequence([frame(take[0], -10 ** 9)] + [frame(e, e['t_ms']) for e in take[1:]])
        self.stance = self.take.frames[0]
        check = meta.get('check_swing', {}).get('frames', [])
        self.check = _Sequence([frame(e, e['t_ms']) for e in check]) if check else None
        self.swings = []
        for s in meta['swings']:
            layers = None
            if 'contact_layers' in s:
                body, bat = s['contact_layers']['body'], s['contact_layers']['bat']
                layers = _BatLayers(frame(body, 0),
                                    pygame.image.load(os.path.join(folder, bat['file'])).convert_alpha(),
                                    bat['pivot'], bat['hands'], bat['length'], bat['angle_deg'])
            self.swings.append(Swing(s['name'], [frame(e, e['t_ms']) for e in s['frames']],
                                     s['launch_ms'], s['contact_index'], s['sweet_spot'], layers))
        if not self.swings:
            raise ValueError(f'{folder}: no swings in the bank')

    def frames(self):
        yield from self.take.frames
        if self.check:
            yield from self.check.frames
        for s in self.swings:
            yield from s.frames
            if s.layers is not None:
                yield s.layers.body

    def mirror(self, on):
        """Face every sprite the other way (for a left-handed batter), in
        place: there are a few hundred of them, and they are big."""
        if on == self.mirrored:
            return
        flipped = {}
        for frame in self.frames():
            key = id(frame.image)
            if key not in flipped:
                flipped[key] = pygame.transform.flip(frame.image, True, False)
            frame.image = flipped[key]
        self.mirrored = on

    def choose(self, target, feet, handedness, *, hit=False):
        """How to meet a ball at `target`, a screen point, standing on
        `feet`: the `Contact` whose sweet spot comes nearest it. Height
        counts most (a bat at the knees under a ball at the belt is plain to
        see; a bat a little short of the outside corner, sweeping across it,
        is not), and turning or stretching the bat costs a little, so a
        swing nearer as filmed wins."""
        sign = 1 if handedness == 'R' else -1
        # The target from his feet, as if he batted right-handed.
        rel = (sign * (target[0] - feet[0]), target[1] - feet[1])

        def miss(c):
            return (abs(c.sweet_spot[1] - rel[1]) + 0.3 * abs(c.sweet_spot[0] - rel[0])
                    + TURN_COST_PX_PER_DEG * abs(c.turn_deg) + LENGTH_COST_PX * abs(c.stretch - 1.0))
        best = min((s.meet(rel) for s in self.swings), key=miss)
        if hit and best.barrel_gap(rel) > 5:
            # Only adjust an already resolved hit. Never bend a missed
            # swing toward the pitch, or feed this pose back into physics.
            options = [best] + [s.meet(rel, reach=True) for s in self.swings]
            def reach_cost(c):
                # Prefer a longer projection of a level bat over turning a
                # knee-high swing flat across an outside fastball.
                excess_turn = max(0, abs(c.turn_deg) - MAX_BAT_TURN_DEG)
                return max(0, c.barrel_gap(rel) - 4), miss(c) + 2 * excess_turn

            best = min(options, key=reach_cost)
        return best


class Batter:
    def __init__(self, screen, bank=None):
        self.screen = screen
        self.bank = bank if bank is not None else SwingBank(get_path(BANK_DIR))
        self.set_handedness('R')
        self.end_swing()

    # ------------------------------------------------------------ handedness

    def set_handedness(self, hand):
        self.handedness = 'L' if hand == 'L' else 'R'
        self.bank.mirror(self.handedness == 'L')

    def get_handedness(self):
        return self.handedness

    def toggle_handedness(self):
        self.set_handedness('L' if self.handedness == 'R' else 'R')

    @property
    def feet(self):
        """Where his feet are on screen."""
        if self.handedness == 'R':
            return FEET_R
        return (2 * PLATE_CENTRE_X - FEET_R[0], FEET_R[1])

    # ------------------------------------------------------------ drawing

    def _blit(self, frame):
        fx, fy = self.feet
        ox, oy = frame.offset
        if self.handedness == 'R':
            self.screen.blit(frame.image, (fx + ox, fy + oy))
        else:
            self.screen.blit(frame.image, (fx - ox - frame.image.get_width(), fy + oy))

    def draw_stance(self, number=1, xoffset=0, yoffset=0):
        """His stance, between pitches. (`number` and the offsets are the old
        hand-cut set's and are ignored.)"""
        # The pitch loop ends 700 ms after arrival. Let the take finish
        # here without blocking Q, which resets us for the next delivery.
        if self.take_origin_ms is not None:
            elapsed = pygame.time.get_ticks() - self.take_origin_ms
            if elapsed < self.bank.take.frames[-1].t_ms:
                self._blit(self.bank.take.at(elapsed))
                return
            self.take_origin_ms = None
        self._blit(self.bank.stance)

    def leg_kick(self, current_time, release_time, *, decision_ms=None):
        """The take, timed on the pitch's release (game ms)."""
        plant = release_time + FOOT_DOWN_AFTER_RELEASE_MS
        if self.check_ms is not None and current_time >= self.check_ms + self.bank.check.frames[0].t_ms:
            self._blit(self.bank.check.at(current_time - self.check_ms))
            return
        # The new take flinches away from an inside pitch just after
        # planting. Stay loaded until a swing can no longer be committed.
        if self.swing or self.check_ms is not None:
            elapsed = min(0, current_time - plant)
        elif current_time >= plant:
            self.take_origin_ms = max(plant, decision_ms or plant)
            elapsed = max(0, current_time - self.take_origin_ms)
        else:
            elapsed = current_time - plant
        self._blit(self.bank.take.at(elapsed))

    def preview_check(self, arrival_ms):
        """Sandbox only. Play a checked take without committing a swing."""
        if self.bank.check and not self.swing:
            self.check_ms = arrival_ms
            self.take_origin_ms = None

    def choose_swing(self, target, *, hit=False):
        """How the bank would meet a ball at `target` (a screen point): a
        `Contact`, whose `.swing` is the swing played."""
        return self.bank.choose(target, self.feet, self.handedness, hit=hit)

    def start_swing(self, target, contact_ms, *, hit=False):
        """Commit to a swing whose barrel meets the ball at `target`, a
        screen point, at game time `contact_ms`. Returns the swing."""
        self.end_swing()
        self.contact = self.choose_swing(target, hit=hit)
        self.swing = self.contact.swing
        self.contact_ms = contact_ms
        return self.swing

    def end_swing(self):
        self.take_origin_ms = None
        self.check_ms = None
        self.swing = None
        self.contact = None
        self.contact_ms = None

    def draw_swing(self, current_time, release_time):
        """The committed swing; the take until its launch."""
        if self.swing is None:
            self.leg_kick(current_time, release_time)
            return
        t = current_time - self.contact_ms
        if t < self.swing.launch_ms:
            self.leg_kick(current_time, release_time)
            return
        frame = self.swing.at(t)
        if frame is self.swing.contact_frame and self.swing.layers is not None:
            self._blit(self.swing.layers.body)
            self._blit_bat(*self.contact.bat())
        else:
            self._blit(frame)

    def _blit_bat(self, image, offset):
        fx, fy = self.feet
        if self.handedness == 'R':
            self.screen.blit(image, (fx + offset[0], fy + offset[1]))
        else:
            self.screen.blit(pygame.transform.flip(image, True, False),
                             (fx - offset[0] - image.get_width(), fy + offset[1]))
