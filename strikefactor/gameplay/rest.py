"""What an arm still carries from the days before.

GameDay's games were one-offs: every arm was fresh. In a series they are a day
apart, and a pitcher takes into each game the pitches he has not recovered
from. `GameDayManager(carried=)` is told those, and
`GameDayManager.carried_into_next_game` says what they come to a day later.

Tiredness from the game itself starts slowly (`PitcherStats.fatigue` is nothing
for 30 pitches), because that is what pitching deep into a game is like. What
is left over is there from the first pitch, so it is a separate term and not a
head start on the same count, and it is measured against the arm's own
workload: twelve pitches are nothing to a starter and half a closer's night.

The two staffs pay the same price in their own currencies. The player's arms
are only simulated, so theirs is hits (`HIT_BOOST`). The opponent's are thrown
at the player, so theirs is that they are easier to time (`TIMING_WINDOW`),
which is what a hitter can turn into hits: with the standard batter of
`tools.calibrate_contact`, a window a fifth wider is worth about a sixth more
hits, and neither a larger bat zone nor the height of the pitch is worth any.

`tools.series_odds` plays whole series under these numbers. They are set so
that a starter back on three days' rest is about as good as the next man in
the rotation, and leaning on two of them all series is a mistake.
"""

# Pitches a day. A starter who threw 90 has 70 left the next day and 10 by the
# fifth. A reliever is up again tomorrow after a short night, not a long one.
STARTER_RECOVERY = 20
RELIEVER_RECOVERY = 10

# What a whole workload left in the arm would do. Every use scales it by the
# share that is left (`PitcherStats.short_rest`).
FATIGUE = 1.0           # added to `fatigue`: speed, movement and the label
TIMING_WINDOW = 1.0     # added to how forgiving the player's timing is
HIT_BOOST = 1.0         # added to the hits off an arm that is only simulated

# With more than this share left, a reliever is used only when nobody else is.
SPENT_SHARE = 0.5


def next_day(pitches: int, is_reliever: bool) -> int:
    """How many of the ``pitches`` in an arm are still there a day later."""
    recovery = RELIEVER_RECOVERY if is_reliever else STARTER_RECOVERY
    return max(0, pitches - recovery)
