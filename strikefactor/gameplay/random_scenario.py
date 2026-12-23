"""Random scenarios: come up in the bottom of the ninth and win it.

Every scenario is the same bet. The runs in `runs_needed` win the game, the
third out loses it, and `Game.check_inning_end` ends the inning on whichever
comes first. What changes is the pitcher, the bases, the outs and the count.
"""

import random
from dataclasses import dataclass

from strikefactor.config import ALL_PITCHERS


@dataclass(frozen=True)
class Scenario:
    pitcher: str            # roster key, as in config.ALL_PITCHERS
    outs: int
    runners: tuple          # the occupied bases: (2, 3)
    runs_needed: int
    balls: int = 0
    strikes: int = 0


# (outs, occupied bases, runs needed to win).
#
# Picked from 850 recorded Amateur innings, so that each was won somewhere
# between a fifth and a half of the time from a fresh count. The rarer ones
# (runners on second and third, bases loaded with nobody out) rest on only
# ten to forty innings each, so treat those as rough. Harder difficulties win
# far fewer.
SITUATIONS = (
    (0, (), 1),
    (0, (1,), 2),
    (0, (2,), 2),
    (0, (1, 2), 2),
    (0, (1, 2, 3), 2),
    (1, (1,), 1),
    (1, (2,), 1),
    (1, (1, 2), 1),
    (1, (2, 3), 2),
    (1, (1, 2, 3), 2),
    (2, (2,), 1),
    (2, (3,), 1),
    (2, (1, 3), 1),
    (2, (2, 3), 1),
    (2, (2, 3), 2),
    (2, (1, 2, 3), 1),
    (2, (1, 2, 3), 2),
)

# How often the first batter is already in a full count, or down to his last
# strike. The rest of the time he starts fresh.
FULL_COUNT_CHANCE = 0.2
TWO_STRIKE_CHANCE = 0.2


def _starting_count():
    """(balls, strikes) for the first batter."""
    roll = random.random()
    if roll < FULL_COUNT_CHANCE:
        return 3, 2
    if roll < FULL_COUNT_CHANCE + TWO_STRIKE_CHANCE:
        return random.randint(0, 2), 2
    return 0, 0


def random_scenario():
    """A scenario against anyone on the roster."""
    outs, runners, runs_needed = random.choice(SITUATIONS)
    balls, strikes = _starting_count()
    return Scenario(random.choice(ALL_PITCHERS), outs, runners, runs_needed,
                    balls, strikes)
