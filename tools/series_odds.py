"""How much rest is worth over a best-of-five, for `strikefactor.gameplay.rest`.

    python -m tools.series_odds
    python -m tools.series_odds --hits 1.3 --carry

Plays whole series through the real `GameDayManager`, both staffs carrying
what they threw from game to game, once for each way of choosing the player's
starters. The half the player bats in is a stand-in: an inning scores with
some chance and then averages two runs, to the `--runs` a game asked for. So
the numbers compare *plans*. They do not see that a tired opponent is easier
to hit, and they are not a prediction for anyone's own series.
"""

import argparse
import collections
import multiprocessing
import random

from strikefactor.gameplay import clubs, rest
from strikefactor.gameplay import gameday_manager as gdm

ACES = ("kershaw", "scherzer", "glasnow", "snell", "yesavage")
K, S, G, N, Y = ACES
PLANS = {
    "five rested, best first": (K, S, G, N, Y),
    "five rested, worst first": (Y, N, G, S, K),
    "ace back for game 5": (K, S, G, N, K),
    "aces back for 4 and 5": (K, S, G, K, S),
    "two aces in turn": (K, S, K, S, K),
    "one ace every day": (K,) * 5,
}
HOME_GAMES = (1, 2, 5)


def play(club, game, starter, carried, runs):
    """One finished game of a series, as its manager."""
    home = game in HOME_GAMES
    gm = gdm.GameDayManager(
        starter_name=club.starter(game), opponent_relievers=club.bullpen,
        ballpark="neutral" if home else club.ballpark, player_is_home=home,
        player_starter=starter, carried=carried)
    chance = runs / 9 / 2
    while not gm.game_over:
        if gm.opponent_batting:
            while gm.current_outs < 3 and not gm.check_walkoff():
                gm.simulate_opponent_at_bat()
                if gm.current_outs < 3 and gm.should_consider_player_relief_pitcher():
                    gm.substitute_player_relief_pitcher()
            if gm.game_over:
                break
            gm.end_half_inning()
            if (not gm.game_over
                    and gm.should_consider_player_relief_pitcher(between_innings=True)):
                gm.substitute_player_relief_pitcher()
            continue
        scored = 0
        if random.random() < chance:
            scored = 1
            while random.random() < 0.5:
                scored += 1
        gm.player_score += scored
        gm._current_half_runs += scored
        # About what the player sees in a half: 84 pitches over nine.
        for _ in range(random.randint(5, 14)):
            gm.get_active_pitcher_stats().record_pitch()
        if gm.check_walkoff():
            break
        if gm.should_consider_relief_pitcher():
            gm.substitute_relief_pitcher()
        gm.end_half_inning()
    return gm


_BASE = dict(gdm.GameDayManager.BASE_OPPONENT_OUTCOMES)


def _setup(args, seed):
    """Seed a job and set the opponent's bats and the rest under test. From
    the numbers as imported, because a worker runs many jobs."""
    random.seed(seed)
    gdm.GameDayManager.BASE_OPPONENT_OUTCOMES = {
        k: v * (args.hits if k in gdm._HIT_RESULTS else 1)
        for k, v in _BASE.items()}
    if args.hit_boost is not None:
        rest.HIT_BOOST = args.hit_boost


def _series(job):
    plan, n, seed, args = job
    _setup(args, seed)
    tally = collections.Counter()
    for _ in range(n):
        carried, won, lost, game = {}, 0, 0, 0
        while max(won, lost) < 3:
            game += 1
            starter = PLANS[plan][game - 1]
            gm = play(clubs.CLUBS[args.club], game, starter, carried, args.runs)
            tally[f"games{game}"] += 1
            tally[f"allowed{game}"] += gm.opponent_score
            theirs = gm.opponent_pitcher_stats[gm.opponent_pitcher_preset["starter"]]
            tally[f"theirs{game}"] += theirs.carried
            mine = gm.player_pitcher_stats[starter]
            tally[f"outs{game}"] += mine.outs_recorded
            tally["tired relievers"] += sum(
                s.short_rest > 0.5 for name, s in gm.player_pitcher_stats.items()
                if name != starter)
            carried = gm.carried_into_next_game()
            won += gm.player_score > gm.opponent_score
            lost += gm.player_score < gm.opponent_score
        tally["won"] += won == 3
    return plan, n, tally


def _single(job):
    starter, left, n, seed, args = job
    _setup(args, seed)
    tally = collections.Counter()
    for _ in range(n):
        gm = play(clubs.CLUBS[args.club], 1, starter, {starter: left}, args.runs)
        tally["won"] += gm.player_score > gm.opponent_score
        tally["allowed"] += gm.opponent_score
        tally["outs"] += gm.player_pitcher_stats[starter].outs_recorded
    return starter, left, n, tally


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=4000, help="series, or games, per row")
    ap.add_argument("--runs", type=float, default=5.0, help="the player's, a game")
    ap.add_argument("--hits", type=float, default=1.0,
                    help="times as many hits off the player's staff")
    ap.add_argument("--hit-boost", type=float, default=None,
                    help="try this `rest.HIT_BOOST`")
    ap.add_argument("--club", choices=clubs.CLUBS, default="nightcaps")
    ap.add_argument("--carry", action="store_true",
                    help="single games instead: each starter by what he carries")
    ap.add_argument("--jobs", type=int,
                    default=max(1, multiprocessing.cpu_count() - 3))
    args = ap.parse_args(argv)
    parts = 4
    n = args.n // parts
    totals = collections.defaultdict(collections.Counter)
    with multiprocessing.get_context("spawn").Pool(args.jobs) as pool:
        if args.carry:
            carries = (0, 10, 30, 50, 70)
            jobs = [(s, c, n, seed, args)
                    for s in ACES for c in carries for seed in range(parts)]
            for starter, left, _, tally in pool.imap_unordered(_single, jobs):
                totals[starter, left].update(tally)
            print("won (runs allowed, innings started) by pitches left over\n")
            print("%-10s" % "" + "".join("%20d" % c for c in carries))
            for starter in ACES:
                print("%-10s" % starter + "".join(
                    "%20s" % (f"{t['won'] / args.n:.3f} ({t['allowed'] / args.n:.1f}, "
                              f"{t['outs'] / 3 / args.n:.1f})")
                    for t in (totals[starter, c] for c in carries)))
            return
        jobs = [(p, n, seed, args) for p in PLANS for seed in range(parts)]
        for plan, _, tally in pool.imap_unordered(_series, jobs):
            totals[plan].update(tally)
    print("series won, then runs allowed in each game\n")
    for plan in PLANS:
        t = totals[plan]
        allowed = " ".join(
            f"{t[f'allowed{g}'] / max(1, t[f'games{g}']):.1f}" for g in range(1, 6))
        theirs = " ".join(
            f"{t[f'theirs{g}'] / max(1, t[f'games{g}']):.0f}" for g in range(1, 6))
        print("%-26s %.3f   %s   their starter carries %s   worn-out relievers %.2f a series"
              % (plan, t["won"] / args.n, allowed, theirs,
                 t["tired relievers"] / args.n))


if __name__ == "__main__":
    main()
