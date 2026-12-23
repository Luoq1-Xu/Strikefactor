"""Ground-ball defensive choices, expressed in real seconds and feet.

The initial transfer is sampled by infield_timing once, then shared by the
first- and second-base previews. Probabilities rank choices only; reception
and base contacts adjudicate the executed play.
"""

from strikefactor.gameplay import infield_timing

# The middle infielder's catch, foot on the bag and throw. Set by the share of
# grounders with a man on first and under two outs that become two: MLB's is
# 33-38% for those hit 71 mph or harder (2023-25). At 0.85 s this game's is 34%
# against the league defense, and at 0.45 s it was 53%. Scaled by the profile.
PIVOT_EXCHANGE_S = 0.85
CHOICE_MARGIN = 0.10


def choose_infield(first, second, relay_arrival_s, batter_arrival_s, *, outs=0):
    """Take a plausible turn only when it improves the available outs."""
    if second.arrival_s > second.runner_s + infield_timing.BANG_BANG_S:
        return first
    first_value = infield_timing.p_out_from_margin(first.runner_s - first.arrival_s)
    second_value = infield_timing.p_out_from_margin(second.runner_s - second.arrival_s)
    if outs < 2:
        second_value += infield_timing.p_out_from_margin(batter_arrival_s - relay_arrival_s)
    return second if second_value > first_value + CHOICE_MARGIN else first
