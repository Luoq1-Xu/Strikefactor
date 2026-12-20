"""The batter swings where the bat is going.

The sprites are whole swings cut from video, each at a different height
(tools/make_batter_sprites.py). When the player swings, the batter plays the
one whose sweet spot at contact is nearest, on screen, to where the barrel
meets the ball, and its contact sprite is up from the pitch's contact time.
"""

import json
from types import SimpleNamespace

import pygame
import pytest

from strikefactor.config import get_path
from strikefactor.gameplay import batter as batter_mod
from strikefactor.gameplay.batter import (
    BANK_DIR,
    FEET_R,
    FOOT_DOWN_AFTER_RELEASE_MS,
    PLATE_CENTRE_X,
    Batter,
    SwingBank,
)
from strikefactor.gameplay.pitch_simulation import PitchSimulation
from strikefactor.utils.pitch_physics import DEFAULT_CAMERA


class Screen:
    """Records what was drawn where."""

    def __init__(self):
        self.blits = []

    def blit(self, image, pos):
        self.blits.append((image, pos))


def _png(folder, name, w, h, colour=(200, 30, 30, 255)):
    s = pygame.Surface((w, h), pygame.SRCALPHA)
    s.fill(colour)
    s.fill((255, 255, 255, 255), (0, 0, 3, 3))  # a corner mark, so a mirrored sprite is told apart
    pygame.image.save(s, str(folder / name))
    return name


def _frame(folder, name, t_ms, offset=(-40, -100), size=(80, 100)):
    return {"file": _png(folder, name, *size), "t_ms": t_ms, "offset": list(offset)}


@pytest.fixture(scope="module", autouse=True)
def _display():
    if pygame.display.get_surface() is None:
        pygame.display.set_mode((1280, 720))


@pytest.fixture
def bank(tmp_path):
    """A take whose front foot comes down at 0 ms, and two swings: one
    meeting the ball 300 px above his feet, whose bat can be turned and
    stretched, and one 150 px, whose can't."""
    meta = {
        "stance_height_px": 430,
        "take": {"frames": [_frame(tmp_path, "take_01.png", None),
                            _frame(tmp_path, "take_02.png", -500),
                            _frame(tmp_path, "take_03.png", 0),
                            _frame(tmp_path, "take_04.png", 200)],
                 "lift_ms": -500, "leg_kick_top_ms": -300, "foot_down_ms": 0},
        "swings": [
            {"name": "belt", "launch_ms": -60, "contact_index": 2, "sweet_spot": [124, -300],
             "frames": [_frame(tmp_path, "belt_01.png", -90), _frame(tmp_path, "belt_02.png", -60),
                        _frame(tmp_path, "belt_03.png", 0, (-40, -120)), _frame(tmp_path, "belt_04.png", 40)],
             # The bat lies flat, pointing right from his hands, 80 px long.
             "contact_layers": {
                 "body": {"file": _png(tmp_path, "belt_contact_body.png", 80, 100), "offset": [-40, -340]},
                 "bat": {"file": _png(tmp_path, "belt_contact_bat.png", 100, 9, (0, 255, 0, 255)),
                         "pivot": [12, 4], "hands": [60, -300], "length": 80.0, "angle_deg": 0.0}}},
            {"name": "knee", "launch_ms": -50, "contact_index": 1, "sweet_spot": [140, -150],
             "frames": [_frame(tmp_path, "knee_01.png", -50), _frame(tmp_path, "knee_02.png", 0, (-30, -90)),
                        _frame(tmp_path, "knee_03.png", 30)]},
        ],
    }
    (tmp_path / "batter.json").write_text(json.dumps(meta))
    return SwingBank(str(tmp_path))


def _batter(bank, hand="R"):
    b = Batter(Screen(), bank=bank)
    b.set_handedness(hand)
    return b


def _drawn(b):
    return b.screen.blits[-1]


def _contact_drawn(b, bank, name):
    """The contact sprite was drawn last: him, then the bat over him."""
    swing = next(s for s in bank.swings if s.name == name)
    return b.screen.blits[-2][0] is swing.layers.body.image and b.screen.blits[-1][0] is b.contact.bat()[0]


def _sequence_frame(bank, name, k):
    seq = bank.take if name == "take" else next(s for s in bank.swings if s.name == name)
    return seq.frames[k]


def test_a_low_ball_gets_the_low_swing_and_a_high_one_the_high_swing(bank):
    b = _batter(bank)
    fx, fy = b.feet
    assert b.choose_swing((fx + 130, fy - 160)).swing.name == "knee"
    assert b.choose_swing((fx + 130, fy - 290)).swing.name == "belt"
    # Height decides, not which side of the plate.
    assert b.choose_swing((fx - 400, fy - 160)).swing.name == "knee"


def test_the_bat_is_turned_and_stretched_to_put_the_barrel_on_the_ball(bank):
    b = _batter(bank)
    fx, fy = b.feet
    # Right on the swing's own sweet spot: the bat as filmed.
    contact = b.choose_swing((fx + 124, fy - 300))
    assert contact.turn_deg == pytest.approx(0) and contact.stretch == pytest.approx(1)
    # A little lower and further out: turned down (clockwise) and longer,
    # with the sweet spot right on it.
    contact = b.choose_swing((fx + 132, fy - 285))
    assert contact.swing.name == "belt"
    assert contact.turn_deg > 0 and contact.stretch > 1
    assert contact.sweet_spot == pytest.approx((132, -285), abs=0.01)
    # Only so far: past the limits it is turned and stretched as far as it
    # goes, and the nearer swing is still chosen.
    contact = b.choose_swing((fx + 300, fy - 300))
    assert contact.stretch == pytest.approx(batter_mod.BAT_LENGTH_RANGE[1])


@pytest.mark.parametrize("hand", ["R", "L"])
def test_the_turned_bat_is_drawn_where_its_sweet_spot_is(bank, hand):
    screen = pygame.Surface((1280, 720))
    b = Batter(screen, bank=bank)
    b.set_handedness(hand)
    fx, fy = b.feet
    sign = 1 if hand == "R" else -1
    target = (fx + sign * 128, fy - 288)
    release, at = 10_000, 10_400
    b.start_swing(target, at)
    assert b.contact.turn_deg != 0
    screen.fill((0, 0, 0))
    b.draw_swing(at, release)
    # The bat layer is green; the sweet spot is on it, and so is a point
    # halfway out to it from his hands.
    assert screen.get_at((round(target[0]), round(target[1])))[:3] == (0, 255, 0)
    hands = (fx + sign * 60, fy - 300)
    mid = ((hands[0] + target[0]) / 2, (hands[1] + target[1]) / 2)
    assert screen.get_at((round(mid[0]), round(mid[1])))[:3] == (0, 255, 0)
    # Off the contact sprite, the frames as filmed.
    screen.fill((0, 0, 0))
    b.draw_swing(at + 45, release)
    assert screen.get_at((round(target[0]), round(target[1])))[:3] != (0, 255, 0)


def test_the_contact_sprite_is_up_from_contact_time(bank):
    b = _batter(bank)
    release, contact = 10_000, 10_400
    b.start_swing((b.feet[0] + 120, b.feet[1] - 300), contact)
    b.draw_swing(contact, release)
    assert _contact_drawn(b, bank, "belt")
    b.draw_swing(contact - 1, release)
    assert _drawn(b)[0] is _sequence_frame(bank, "belt", 1).image
    b.draw_swing(contact + 45, release)
    assert _drawn(b)[0] is _sequence_frame(bank, "belt", 3).image


def test_before_the_launch_the_take_is_still_playing(bank):
    b = _batter(bank)
    release, contact = 10_000, 10_400
    b.start_swing((b.feet[0] + 120, b.feet[1] - 300), contact)
    b.draw_swing(contact - 61, release)
    t_take = contact - 61 - release - FOOT_DOWN_AFTER_RELEASE_MS
    assert _drawn(b)[0] is bank.take.at(t_take).image


def test_an_early_swing_comes_through_before_the_ball(bank):
    """`contact_time` on a miss is when the barrel reaches its contact pose,
    so an early swing's contact sprite is up while the ball is still out."""
    b = _batter(bank)
    release, arrival = 10_000, 10_420
    b.start_swing((b.feet[0] + 120, b.feet[1] - 300), arrival - 80)
    b.draw_swing(arrival - 80, release)
    assert _contact_drawn(b, bank, "belt")


def test_the_front_foot_comes_down_after_release(bank):
    b = _batter(bank)
    release = 10_000
    b.leg_kick(release + FOOT_DOWN_AFTER_RELEASE_MS, release)
    assert _drawn(b)[0] is _sequence_frame(bank, "take", 2).image
    b.leg_kick(release + FOOT_DOWN_AFTER_RELEASE_MS - 1, release)
    assert _drawn(b)[0] is _sequence_frame(bank, "take", 1).image
    b.leg_kick(release - 5_000, release)
    assert _drawn(b)[0] is bank.stance.image


def test_sprites_stand_on_his_feet(bank):
    b = _batter(bank)
    b.draw_stance()
    frame = bank.stance
    assert _drawn(b)[1] == (FEET_R[0] + frame.offset[0], FEET_R[1] + frame.offset[1])


def test_the_left_handed_batter_is_the_mirror_image(bank):
    b = _batter(bank, "R")
    b.draw_stance()
    right_image, (rx, ry) = _drawn(b)
    right_pixels = pygame.image.tobytes(right_image, "RGBA")
    b.set_handedness("L")
    assert b.feet == (2 * PLATE_CENTRE_X - FEET_R[0], FEET_R[1])
    b.draw_stance()
    image, (lx, ly) = _drawn(b)
    w = image.get_width()
    assert ly == ry
    assert lx + w - PLATE_CENTRE_X == pytest.approx(PLATE_CENTRE_X - rx)
    mirrored = pygame.transform.flip(pygame.image.frombytes(right_pixels, image.get_size(), "RGBA"), True, False)
    assert pygame.image.tobytes(image, "RGBA") != right_pixels
    assert pygame.image.tobytes(image, "RGBA") == pygame.image.tobytes(mirrored, "RGBA")
    # Its sweet spots are mirrored too.
    fx, fy = b.feet
    assert b.choose_swing((fx - 140, fy - 150)).swing.name == "knee"
    # And back.
    b.set_handedness("R")
    b.draw_stance()
    assert pygame.image.tobytes(_drawn(b)[0], "RGBA") == right_pixels


def test_the_shipped_bank_loads_and_spans_the_zone():
    bank = SwingBank(get_path(BANK_DIR))
    assert bank.take.frames[0] is bank.stance
    times = [f.t_ms for f in bank.take.frames]
    assert times == sorted(times)
    heights = []
    for s in bank.swings:
        assert [f.t_ms for f in s.frames] == sorted(f.t_ms for f in s.frames)
        assert s.frames[s.contact_index].t_ms == 0
        assert s.launch_ms < 0
        heights.append(FEET_R[1] + s.sweet_spot[1])
    zone_top, zone_bottom = 410, 560
    # The highest swing meets the ball in the top half of the zone and the
    # lowest in the bottom half.
    assert min(heights) < (zone_top + zone_bottom) / 2 < max(heights)


def test_the_swing_is_chosen_from_where_the_barrel_meets_the_ball():
    sim = PitchSimulation.__new__(PitchSimulation)
    sim.bat_swing = SimpleNamespace(contact_ft=(0.2, 0.5, 2.0))
    sim.contact = None
    x, y, _ = DEFAULT_CAMERA.project(0.2, 0.5, 2.0)
    assert sim._barrel_screen_at_contact() == (x, y)
    sim.contact = SimpleNamespace(ball_ft=(0.1, 0.8, 3.1))
    x, y, _ = DEFAULT_CAMERA.project(0.1, 0.8, 3.1)
    assert sim._barrel_screen_at_contact() == (x, y)


def test_take_waits_for_the_swing_decision_then_finishes_between_pitches(bank, monkeypatch):
    b = _batter(bank)
    release = 10_000
    decision = release + 350
    b.leg_kick(decision - 1, release, decision_ms=decision)
    assert _drawn(b)[0] is bank.take.at(0).image
    monkeypatch.setattr(pygame.time, "get_ticks", lambda: decision + 100)
    b.draw_stance()
    assert _drawn(b)[0] is bank.take.at(100).image
    monkeypatch.setattr(pygame.time, "get_ticks", lambda: decision + 201)
    b.draw_stance()
    assert _drawn(b)[0] is bank.stance.image

    b.leg_kick(decision, release, decision_ms=decision)
    b.end_swing()  # a quick pitch interrupts the recovery
    assert b.take_origin_ms is None


def test_late_swing_stays_loaded_until_launch(bank):
    b = _batter(bank)
    b.start_swing((b.feet[0] + 124, b.feet[1] - 300), 10_550)
    b.draw_swing(10_480, 10_000)
    assert _drawn(b)[0] is bank.take.at(0).image


@pytest.fixture(scope="module")
def trout():
    return SwingBank(get_path(BANK_DIR))


@pytest.mark.parametrize("hand", ["R", "L"])
def test_stance_gaps_show_the_background_on_both_sides(trout, hand):
    screen = pygame.Surface((1280, 720), pygame.SRCALPHA)
    b = Batter(screen, bank=trout)
    b.set_handedness(hand)
    b.draw_stance()

    def alpha(x, y):
        # Sample the filmed pose in pixels relative to the player's feet.
        dx = x if hand == "R" else -x - 1
        return screen.get_at((b.feet[0] + dx, b.feet[1] + y)).a

    # Behind helmet, below chin, between visor and glove.
    for point in [(8, -394), (41, -360), (66, -396)]:
        assert alpha(*point) == 0
    # Bat handle, helmet and forearm.
    for point in [(15, -437), (25, -396), (30, -410)]:
        assert alpha(*point) == 255


def test_take_clears_background_without_losing_the_gloves(trout):
    trout.mirror(False)

    def alpha(number, x, y):
        frame = trout.take.frames[number - 1]
        return frame.image.get_at((x - frame.offset[0], y - frame.offset[1])).a

    for sample in [(32, 0, -382), (60, 7, -369), (76, 87, -299), (106, 43, -340),
                   (121, -8, -365), (390, 65, -298), (405, 43, -337), (423, 59, -363)]:
        assert alpha(*sample) == 0, sample
    assert alpha(121, 14, -355) == 255
    assert alpha(390, 69, -323) == 255
    assert pygame.image.tobytes(trout.stance.image, "RGBA") == pygame.image.tobytes(
        trout.take.frames[-1].image, "RGBA")


def test_checked_take_is_a_sandbox_preview_and_does_not_commit_a_swing(trout):
    b = _batter(trout)
    sim = PitchSimulation.__new__(PitchSimulation)
    sim.game = SimpleNamespace(batter=b, game_mode="sandbox", swing_started=0)
    sim.arrival_time = 10_400
    sim._handle_swing_input(SimpleNamespace(key=pygame.K_s), 10_200)
    b.leg_kick(sim.arrival_time, 10_000)
    assert _drawn(b)[0] is trout.check.at(0).image
    assert sim.game.swing_started == 0 and b.swing is None
    b.start_swing((595, 430), sim.arrival_time)
    assert b.check_ms is None
    b.draw_swing(sim.arrival_time, 10_000)
    assert _contact_drawn(b, trout, b.swing.name)


@pytest.mark.parametrize("hand", ["R", "L"])
def test_shipped_contact_layers_stay_attached_and_reach_the_ball(trout, hand):
    screen = pygame.Surface((1280, 720), pygame.SRCALPHA)
    b = Batter(screen, bank=trout)
    b.set_handedness(hand)
    seen = set()
    # The six filmed poses and difficult spots at both edges of the zone.
    for x, y in [(584, 397), (596, 430), (582, 442), (621, 523), (629, 508), (667, 539),
                 (565, 500), (565, 560), (695, 410), (695, 445), (695, 560)]:
        point = (x if hand == "R" else int(2 * PLATE_CENTRE_X - x), y)
        swing = b.start_swing(point, 10_400, hit=True)
        seen.add(swing.name)
        screen.fill((0, 0, 0, 0))
        b.draw_swing(10_400, 10_000)
        # The barrel must reach the ball and connect to the same silhouette
        # as the player, even when the visible shaft starts past the pivot.
        mask = pygame.mask.from_surface(screen, 55).connected_component()
        box = pygame.Rect(0, 0, 15, 15)
        box.center = point
        assert mask.overlap(pygame.mask.Mask(box.size, fill=True), box.topleft)
    assert seen == {s.name for s in trout.swings}
