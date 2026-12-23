"""Whole best-of-fives, for `gameplay.rest` and the clubs in `gameplay.clubs`.

    python -m tools.series_odds                     # every club
    python -m tools.series_odds --plans             # ways of using the starters
    python -m tools.series_odds --carry             # single games by tiredness

Plays the real `Series`: the club's rotation, bullpen and bats, its park and
the player's, both staffs carrying what they threw. The half the player bats
in is a stand-in: an inning scores with some chance and then averages two
runs, to the `--runs` a game asked for, and off a tired pitcher the chance
grows by the share of an outing he still carries. That is about what the wider
timing window is worth in runs. So the numbers compare clubs and plans; how
often anyone really wins turns on their own runs, which `--runs` stands for.
"""

import argparse
import collections
import multiprocessing
import random

from strikefactor.gameplay import clubs, rest
from strikefactor.gameplay import gameday_manager as gdm
from strikefactor.gameplay.series import Series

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


def new_series(args, club=None):
    return Series("", club or args.club, args.home, args.difficulty, "")


def play(series, starter, runs):
    """Play the next game of ``series`` to its end. Returns its manager."""
    gm = series.new_game(starter)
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
        tired = gm.get_active_pitcher_stats().short_rest
        if random.random() < runs / 9 / 2 * (1 + tired):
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
    club, plan, n, seed, args = job
    _setup(args, seed)
    tally = collections.Counter()
    for _ in range(n):
        series = new_series(args, club)
        while not series.over:
            game = series.game_number
            starter = PLANS[plan][game - 1]
            gm = play(series, starter, args.runs)
            tally[f"games{game}"] += 1
            tally[f"allowed{game}"] += gm.opponent_score
            theirs = gm.opponent_pitcher_stats[gm.opponent_pitcher_preset["starter"]]
            tally[f"theirs{game}"] += theirs.carried
            mine = gm.player_pitcher_stats[starter]
            tally[f"outs{game}"] += mine.outs_recorded
            series.finish_game(gm)
        tally["won"] += series.won
        tally["games"] += len(series.games)
    return (club, plan), n, tally


def _single(job):
    starter, left, n, seed, args = job
    _setup(args, seed)
    tally = collections.Counter()
    for _ in range(n):
        series = new_series(args)
        series.carried = {starter: left}
        gm = play(series, starter, args.runs)
        tally["won"] += gm.player_score > gm.opponent_score
        tally["allowed"] += gm.opponent_score
        tally["outs"] += gm.player_pitcher_stats[starter].outs_recorded
    return starter, left, n, tally


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=4000, help="series, or games, per row")
    ap.add_argument("--runs", type=float, default=5.0, help="the player's, a game")
    ap.add_argument("--hits", type=float, default=1.0,
                    help="times as many hits off the player's staff again")
    ap.add_argument("--home", default="neutral", help="the player's ballpark")
    ap.add_argument("--difficulty", default="amateur")
    ap.add_argument("--hit-boost", type=float, default=None,
                    help="try this `rest.HIT_BOOST`")
    ap.add_argument("--club", choices=clubs.CLUBS, default="nightcaps")
    what = ap.add_mutually_exclusive_group()
    what.add_argument("--plans", action="store_true",
                      help="one club, each way of using the starters")
    what.add_argument("--carry", action="store_true",
                      help="one club, single games: each starter by what he carries")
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
        rows = ([(args.club, plan) for plan in PLANS] if args.plans
                else [(club, "ace back for game 5") for club in clubs.CLUBS])
        jobs = [(*row, n, seed, args) for row in rows for seed in range(parts)]
        for row, _, tally in pool.imap_unordered(_series, jobs):
            totals[row].update(tally)
    print("series won, games in it, runs allowed in each, "
          "and what their starter carried into it\n")
    for row in rows:
        t = totals[row]
        allowed = " ".join(
            f"{t[f'allowed{g}'] / max(1, t[f'games{g}']):.1f}" for g in range(1, 6))
        theirs = " ".join(
            f"{t[f'theirs{g}'] / max(1, t[f'games{g}']):.0f}" for g in range(1, 6))
        print("%-26s %.3f  %.1f   %s   %s"
              % (row[1] if args.plans else row[0], t["won"] / args.n,
                 t["games"] / args.n, allowed, theirs))


if __name__ == "__main__":
    main()
