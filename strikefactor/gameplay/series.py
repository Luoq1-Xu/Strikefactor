"""A best-of-five against one club: who plays where, who is tired, who won.

The series only knows about whole games. It builds the manager for each one
(`new_game`) with the club's staff and everything both teams still carry, and
takes the finished one back (`finish_game`). Keeping it between launches is
`data.series_store`'s business.
"""

from dataclasses import dataclass, field, fields
from typing import Optional

from strikefactor.gameplay import clubs
from strikefactor.gameplay.gameday_manager import GameDayManager

GAMES = 5
WINS_NEEDED = 3
# The player has home advantage: the first two and the decider.
HOME_GAMES = (1, 2, 5)


def _starter(stats, preset) -> str:
    """The one arm who pitched that is a starter; they never relieve."""
    return next(name for name in stats if name in preset['starters'])


@dataclass
class Series:
    id: str
    club_key: str
    home_park: str              # the player's own, `park.PARKS` key
    difficulty: str             # every game of it is played at this one
    started_at: str
    games: list = field(default_factory=list)       # finished, in order
    carried: dict = field(default_factory=dict)     # into the next game
    # The game in progress, as `gameday_sessions.build_record` makes it.
    current: Optional[dict] = None
    forfeited: bool = False

    def __post_init__(self):
        self.club = clubs.CLUBS[self.club_key]

    # ---- Where it stands ----------------------------------------------------

    @property
    def wins(self) -> int:
        return sum(g['player_score'] > g['opponent_score'] for g in self.games)

    @property
    def losses(self) -> int:
        return len(self.games) - self.wins

    @property
    def won(self) -> bool:
        return self.wins >= WINS_NEEDED

    @property
    def lost(self) -> bool:
        return self.forfeited or self.losses >= WINS_NEEDED

    @property
    def over(self) -> bool:
        return self.won or self.lost

    @property
    def begun(self) -> bool:
        """Whether anything has been played, a pitch of game 1 included."""
        return bool(self.games or self.current)

    @property
    def game_number(self) -> int:
        """The game in progress, or the next one."""
        return len(self.games) + 1

    @property
    def current_starter(self) -> Optional[str]:
        """The player's starter in the game in progress, None between games."""
        if self.current is None:
            return None
        return _starter(self.current['state']['player_pitcher_stats'],
                        self.current['state']['player_pitcher_preset'])

    # ---- Its games ----------------------------------------------------------

    def is_home(self, game: int) -> bool:
        return game in HOME_GAMES

    def ballpark(self, game: int) -> str:
        return self.home_park if self.is_home(game) else self.club.ballpark

    def new_game(self, player_starter: str) -> GameDayManager:
        """The next game, with ``player_starter`` on the mound for the player."""
        game = self.game_number
        manager = GameDayManager(
            difficulty=self.difficulty, starter_name=self.club.starter(game),
            ballpark=self.ballpark(game), player_is_home=self.is_home(game),
            club=self.club_key, player_starter=player_starter,
            carried=self.carried)
        manager.series_game = {'id': self.id, 'game': game}
        return manager

    def finish_game(self, manager: GameDayManager):
        """Count a finished game and rest both staffs until the next."""
        self.games.append({
            'player_score': manager.player_score,
            'opponent_score': manager.opponent_score,
            # The longer line: the home side may not bat in the last inning.
            'innings': max(len(manager.opponent_inning_scores),
                           len(manager.player_inning_scores)),
            'walkoff': manager.is_walkoff,
            'player_starter': _starter(manager.player_pitcher_stats,
                                       manager.player_pitcher_preset),
            'opponent_starter': manager.opponent_pitcher_preset['starter'],
        })
        self.carried = manager.carried_into_next_game()
        self.current = None

    def forfeit(self):
        """Give it up for a new one."""
        self.forfeited = True
        self.current = None

    # ---- On disk ------------------------------------------------------------

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict) -> 'Series':
        return cls(**data)
