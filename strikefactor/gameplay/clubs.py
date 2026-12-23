"""The clubs a series is played against, easiest first.

Every one of the six pitchers throws for every club; what differs is who
starts. The three in the rotation take turns and never relieve, and the other
three are the bullpen, so a club's staff is the same all series and its arms
can tire. Which three start is most of what makes a club easy or hard.
"""

from dataclasses import dataclass

from strikefactor.config import ALL_PITCHERS


@dataclass(frozen=True)
class Club:
    key: str
    city: str
    nickname: str
    ballpark: str       # `park.PARKS` key of its home
    rotation: tuple     # game 1's starter first

    @property
    def name(self) -> str:
        return f"{self.city} {self.nickname}"

    @property
    def bullpen(self) -> list:
        return [p for p in ALL_PITCHERS if p not in self.rotation]

    def starter(self, game: int) -> str:
        """Who starts game ``game`` of a series, counting from 1."""
        return self.rotation[(game - 1) % len(self.rotation)]


SOURDOUGHS = Club("sourdoughs", "San Francisco", "Sourdoughs", "oracle",
                  ("mcclanahan", "misiorowski", "sale"))
NIGHTCAPS = Club("nightcaps", "New York", "Nightcaps", "yankee",
                 ("sale", "degrom", "misiorowski"))
HEADLINERS = Club("headliners", "Los Angeles", "Headliners", "dodger",
                  ("yamamoto", "degrom", "sasaki"))

CLUBS = {c.key: c for c in (SOURDOUGHS, NIGHTCAPS, HEADLINERS)}
