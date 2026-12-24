"""The pitched ball: its spin plays in order, and it is drawn at its real size.

`os.listdir` returns names in an arbitrary order — hash order on APFS — and
the loader used it as-is, so the 160-frame spin played scrambled.

The renderer used to take the ball's projected *radius* for its width, so the
ball was drawn at under half its size: 2-3 px at release and 8 px at the plate,
where the ring and the strike call both have it 22 px across.
"""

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


def _drawn_ball(assets, world_y, at=(300.0, 200.0)):
    """Bounding rect and mean brightness of the ball drawn at ``world_y`` ft."""
    screen = pygame.Surface((600, 400))
    assets.create_ball_renderer()(screen, [*at, world_y])
    light = pygame.surfarray.array3d(screen).mean(axis=2)
    xs, ys = np.nonzero(light > 20)
    rect = pygame.Rect(xs.min(), ys.min(), np.ptp(xs) + 1, np.ptp(ys) + 1)
    return rect, light[light > 20].mean()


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


@pytest.mark.parametrize("world_y", [55, 40, 25, 10, 0.2])
def test_the_ball_is_drawn_as_wide_as_the_camera_sees_it(assets, world_y):
    rect, _ = _drawn_ball(assets, world_y)
    width = 2 * DEFAULT_CAMERA.project_radius(world_y)
    assert rect.width == pytest.approx(width, abs=1.0)
    assert rect.height == pytest.approx(width, abs=1.0)
    assert rect.x + rect.width / 2 == pytest.approx(300, abs=1.0)
    assert rect.y + rect.height / 2 == pytest.approx(200, abs=1.0)


def test_the_ball_never_shrinks_on_its_way_in(assets):
    widths = [_drawn_ball(assets, y)[0].width for y in range(55, -1, -1)]
    assert widths == sorted(widths)


def test_the_ball_is_bright(assets):
    """The frames are a ball in shade; drawn as they are, it is dark gray."""
    for world_y in (55, 25, 0.2):
        assert _drawn_ball(assets, world_y)[1] > 150
