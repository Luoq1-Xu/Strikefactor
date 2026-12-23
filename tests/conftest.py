"""Shared test setup.

Forces SDL onto its dummy video/audio drivers *before* pygame is imported by
any test or module under test, so the suite needs no display and no sound
device. This must stay at import time of conftest — pygame caches the driver
choice on first init.
"""

import atexit
import os
import random
import shutil
import tempfile
import zlib

import pytest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
# SDL otherwise catches SIGTERM and SIGINT and turns them into quit events, and
# a process forked from this one inherits that handler and ignores SIGTERM. A
# `multiprocessing.Pool` stops its workers with SIGTERM, so a test that ran one
# (test_calibrate_contact.py) hung for ever whenever a worker was still alive
# when the pool shut down.
os.environ.setdefault("SDL_NO_SIGNAL_HANDLERS", "1")

# The player's data directory (strikefactor/paths.py), pointed at a scratch
# directory for the whole run — per process, so each xdist worker gets its
# own. Assigned rather than defaulted: a developer's own STRIKEFACTOR_DATA_DIR
# names their real data, and the suite must never write settings, stores or
# pitch rows there. Set before anything imports the game, because the stores
# resolve their file paths at import.
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="strikefactor-tests-")
os.environ["STRIKEFACTOR_DATA_DIR"] = _TEST_DATA_DIR
atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)

import pygame  # noqa: E402  (must follow the env setup above)

from strikefactor.gameplay import park  # noqa: E402
from tools import sim  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _pygame_session():
    """Initialise pygame once for the whole session and tear it down after."""
    sim.init_headless()
    yield
    pygame.quit()


@pytest.fixture(autouse=True)
def _seeded_rng(request):
    """Start every test from its own fixed random stream.

    The game draws from the global `random`, so a test that does not seed it
    sees different numbers on every run, and different numbers again depending
    on which tests ran before it in the same worker. Seeding from the test's
    id makes each one reproducible and independent of order. `crc32` rather
    than `hash()`, which is salted per process.
    """
    random.seed(zlib.crc32(request.node.nodeid.encode()))


@pytest.fixture(autouse=True)
def _neutral_park():
    """Leave the next test in the neutral park, whatever this one played in."""
    yield
    park.use("neutral")


@pytest.fixture(params=list(park.PARKS))
def every_park(request):
    """Run a test once in each ballpark, and hand it the park."""
    return park.use(request.param)


# ---- Letting a ball reach the fence ---------------------------------------


def uncaught(anim):
    """Hold the defense off a ball in flight; returns the animation.

    For tests about how something is *drawn* — the carom off the wall, the
    fielding clip's event list — rather than about who caught it.

    A ball that reaches the fence gets there below its 12 ft rim by definition
    (anything higher cleared it and is a home run), so it arrives at glove
    height and an outfielder standing there catches it, which is the whole
    point of the wall-ball fix in `_update_hit`. Roughly one wall ball in six
    still gets past everybody, but *which* one depends on where the defense
    happened to be routed — and a rendering test that had to be threaded
    through the defense would be pinning the calibration instead of the
    picture. So the defense is held off explicitly, and the frames these tests
    inspect are exactly the frames the balls that do beat it produce.
    """
    anim._check_in_flight_intercept = lambda: False
    return anim


@pytest.fixture
def no_leads(monkeypatch):
    """Runners start on their bags, as they did before leads existed.

    For scenarios whose clock was written against a runner covering the full
    90 ft -- a catch placed just before he arrives, a pickup timed so a feed
    just beats him. Those are tests of the race, not of where he started.
    """
    from strikefactor.gameplay import runner_motion
    monkeypatch.setattr(runner_motion, "LEAD_FT", {1: 0.0, 2: 0.0, 3: 0.0})
