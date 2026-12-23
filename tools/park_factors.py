"""How each ballpark plays against the neutral one, for `park.Park.factors`.

    python -m tools.park_factors

GameDay only plays one half of an inning on the field. The other team's bats
are drawn from a table (`GameDayManager.BASE_OPPONENT_OUTCOMES`), which has no
ball to fly at a fence, so a park's walls have to reach it as numbers. These
are those numbers: the same batted balls, half of them from each side of the
plate, put in play in every park, and each kind of hit counted against the
neutral park's.

The balls are identical from park to park, so most of the noise cancels and
what is left is the walls. Triples are the exception to trust least: there are
about six in a thousand balls.
"""

import argparse
import collections
import multiprocessing

from strikefactor.gameplay import defense as d
from strikefactor.gameplay import park
from tools import sim

HITS = ("SINGLE", "DOUBLE", "TRIPLE", "HOME RUN")


def count(job):
    """`(park key, Counter)` of what `n` balls became in one park."""
    key, seed, hand, n = job
    sim.init_headless()
    park.use(key)
    # Memoized plays belong to the park they were played in.
    sim._PLAY_CACHE.clear()
    tally = collections.Counter()
    for play in sim.sweep(d.profile_for("league"), n, seed=seed, handedness=hand):
        gone = park.fence_verdict(
            play.launch_deg, play.exit_velocity_mph,
            play.spray_field_rad) == park.OUT_OF_PARK
        tally["HOME RUN" if gone else play.classified_outcome] += 1
    return key, tally


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=1250,
                    help="balls per park, seed and side of the plate")
    ap.add_argument("--seeds", type=int, default=4)
    ap.add_argument("--jobs", type=int,
                    default=max(1, multiprocessing.cpu_count() - 3))
    args = ap.parse_args(argv)

    jobs = [(key, 900 + s, hand, args.n)
            for key in park.PARKS for s in range(args.seeds) for hand in "RL"]
    totals = collections.defaultdict(collections.Counter)
    with multiprocessing.get_context("spawn").Pool(args.jobs) as pool:
        for key, tally in pool.imap_unordered(count, jobs):
            totals[key].update(tally)

    base = totals[park.NEUTRAL.key]
    balls = sum(base.values())
    print(f"{balls} balls per park\n")
    print("%-9s" % "PARK" + "".join("%20s" % h for h in HITS))
    for key in park.PARKS:
        cells = []
        for hit in HITS:
            n = totals[key][hit]
            cells.append("%20s" % f"x{n / max(1, base[hit]):.2f} ({n})")
        print("%-9s" % key + "".join(cells))


if __name__ == "__main__":
    main()
