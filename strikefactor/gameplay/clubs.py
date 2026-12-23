"""The clubs a series is played against, easiest first.

Every one of the six pitchers throws for every club; what differs is who
starts. The three in the rotation take turns and never relieve, and the other
three are the bullpen, so a club's staff is the same all series and its arms
can tire. A club also hits better or worse, which is the rest of what makes it
easy or hard: `tools.series_odds` plays series against each.
"""

from dataclasses import dataclass

from strikefactor.config import ALL_PITCHERS


@dataclass(frozen=True)
class Club:
    key: str
    city: str
    abbrev: str
    nickname: str
    ballpark: str       # `park.PARKS` key of its home
    rotation: tuple     # game 1's starter first
    hits: float         # hits off the player's staff, against a one-off game's

    @property
    def name(self) -> str:
        return f"{self.city} {self.nickname}"

    @property
    def bullpen(self) -> list:
        return [p for p in ALL_PITCHERS if p not in self.rotation]

    def starter(self, game: int) -> str:
        """Who starts game ``game`` of a series, counting from 1."""
        return self.rotation[(game - 1) % len(self.rotation)]


SOURDOUGHS = Club("sourdoughs", "San Francisco", "SF", "Sourdoughs", "oracle",
                  ("mcclanahan", "misiorowski", "sale"), 1.1)
NIGHTCAPS = Club("nightcaps", "New York", "NY", "Nightcaps", "yankee",
                 ("sale", "degrom", "misiorowski"), 1.2)
HEADLINERS = Club("headliners", "Los Angeles", "LA", "Headliners", "dodger",
                  ("yamamoto", "degrom", "sasaki"), 1.3)

CLUBS = {c.key: c for c in (SOURDOUGHS, NIGHTCAPS, HEADLINERS)}
