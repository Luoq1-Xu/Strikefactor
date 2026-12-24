"""The pitched ball spins in order and grows smoothly from hand to plate.

`os.listdir` returns names in an arbitrary order — hash order on APFS — and
the loader used it as-is, so the 160-frame spin played scrambled.
"""

import math
import os

import numpy as np
import pygame
import pytest

from strikefactor.config import get_path
from strikefactor.main import AssetManager
from strikefactor.utils.pitch_physics import DEFAULT_CAMERA


@pytest.fixture(scope="module")
def assets():
    if pygame.display.get_surface() is None:
        pygame.display.set_mode((1280, 720))
    return AssetManager()


def _drawn_ball(assets, world_y, at=(16.0, 16.0)):
    screen = pygame.Surface((32, 32), pygame.SRCALPHA)
    assets.create_ball_renderer()(screen, [*at, world_y])
    return screen


def _diameter(ball):
    """Count fractional coverage at the antialiased edge of the disc."""
    area = pygame.surfarray.array_alpha(ball).sum() / 255
    return 2 * math.sqrt(area / math.pi)


def test_ball_frames_load_in_numeric_order_and_only_images(tmp_path):
    for name in ("frame_003.png", "frame_001.png", ".DS_Store", "frame_002.png", "notes.txt"):
        (tmp_path / name).write_bytes(b"")
    assert AssetManager.ball_frame_files(str(tmp_path)) == [
        "frame_001.png", "frame_002.png", "frame_003.png"]


def test_the_shipped_frames_sort_into_playback_order():
    frames = AssetManager.ball_frame_files(get_path("assets/images/ball"))
    assert len(frames) == 160
    numbers = [int(name.rsplit("_", 1)[1].split(".")[0]) for name in frames]
    assert numbers == list(range(1, 161))


def test_the_crop_is_exactly_the_ball():
    """BALL_FRAME_RECT sets the ball's drawn width, so a frame whose ball sat
    elsewhere would be drawn the wrong size or lose an edge."""
    ball_dir = get_path("assets/images/ball")
    for name in AssetManager.ball_frame_files(ball_dir):
        alpha = pygame.surfarray.array_alpha(pygame.image.load(os.path.join(ball_dir, name)))
        xs, ys = np.nonzero(alpha > 127)
        assert AssetManager.BALL_FRAME_RECT == (
            xs.min(), ys.min(), np.ptp(xs) + 1, np.ptp(ys) + 1), name


@pytest.mark.parametrize("world_y, diameter", [
    (54, 4.9), (40, 6.0), (27, 7.7), (10, 12.1), (0, 2 * DEFAULT_CAMERA.project_radius(0)),
])
def test_the_ball_matches_the_pitcher_at_release_and_the_aim_ring_at_the_plate(assets, world_y, diameter):
    assert _diameter(_drawn_ball(assets, world_y)) == pytest.approx(diameter, abs=0.4)


@pytest.mark.parametrize("world_y", [54, 27, 0.2])
def test_the_ball_stays_round_and_centred_between_pixels(assets, world_y):
    at = (15.25, 16.7)
    alpha = pygame.surfarray.array_alpha(_drawn_ball(assets, world_y, at)) / 255
    x, y = alpha.sum(axis=1), alpha.sum(axis=0)
    assert x.max() == pytest.approx(y.max(), abs=0.2)
    for coverage, centre in zip((x, y), at):
        pixels = np.arange(len(coverage)) + 0.5
        assert np.average(pixels, weights=coverage) == pytest.approx(centre, abs=0.2)


def test_the_ball_grows_without_whole_pixel_jumps_out_of_the_hand(assets):
    widths = [_diameter(_drawn_ball(assets, y)) for y in range(55, -1, -1)]
    assert widths == sorted(widths)
    # About two feet per frame at 60 fps, over the first 16 feet of flight.
    assert max(np.diff(widths[:17:2])) < 0.4


def test_the_ball_is_bright(assets):
    """Measure the visible leather, excluding the mostly transparent fringe."""
    for world_y in (55, 25, 0.2):
        ball = _drawn_ball(assets, world_y)
        core = pygame.surfarray.array_alpha(ball) > 127
        assert pygame.surfarray.array3d(ball)[core].mean() > 160
