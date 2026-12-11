"""What the STATS screen shows: Arcade history, read from the pitch database.

Every Arcade pitch is already a row in ``strikefactor.db`` (`PitchDB`), so the
screen keeps nothing of its own. It reads the table the offline reports read
(`analysis.data`), and its rates come from `analysis.metrics`. The screen and
`pitch_analysis.py` therefore agree on what a plate appearance, a sacrifice fly
or a reached-on-error is.

No pygame here. The screen loads on a worker thread, and the tests run these
functions without a display.

Locations are in the *screen view*: the camera looks out from behind the
plate and draws +x on the left (`PitchCamera.project`), so x is mirrored here
and a chart shows a pitch where the player saw it.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from analysis import data as analysis_data
from analysis import metrics, theme
from analysis.filters import DIFFICULTY_CHOICES, PITCHER_ALIASES, Filter
from strikefactor import config, paths

MODE = "arcade"

# The filter chips, in order. None is every difficulty together.
DIFFICULTIES = (None,) + DIFFICULTY_CHOICES
DIFFICULTY_LABELS = {        # on the chips, where room is short
    None: "ALL",
    "rookie": "ROOKIE",
    "amateur": "AMATEUR",
    "professional": "PRO",
    "all_star": "ALL-STAR",
    "hall_of_fame": "HOF",
}
DIFFICULTY_NAMES = {         # in titles and messages
    None: "ALL DIFFICULTIES",
    "rookie": "ROOKIE",
    "amateur": "AMATEUR",
    "professional": "PROFESSIONAL",
    "all_star": "ALL-STAR",
    "hall_of_fame": "HALL OF FAME",
}

# A zone cell with fewer pitches than this shows no rate.
ZONE_MIN_N = 5

# How many of a pitcher's most recent pitches the location plot shows.
LOCATION_LIMIT = 700


@dataclass(frozen=True)
class ZoneMetric:
    """One rate the zone heatmap can show.

    ``good_high`` says which way is good for the batter: True when more is
    better (hits), False when less is (whiffs), None when it is neither
    (swing rate). The chart colours good red and bad blue, the same on every
    tab, and a neither-way rate on a violet-to-yellow ramp. ``spread`` is how
    many points from your average a cell must be to get the strongest colour.
    """

    key: str            # metrics.zone_grid's `value`
    label: str
    caption: str
    good_high: object   # True / False / None
    spread: float = 20.0


ZONE_METRICS = (
    ZoneMetric('damage', "HIT%", "HITS PER BALL IN PLAY", True),
    ZoneMetric('whiff', "WHIFF%", "MISSES PER SWING", False),
    ZoneMetric('swing', "SWING%", "SWINGS PER PITCH", None, spread=30.0),
)
ZONE_METRIC = {m.key: m for m in ZONE_METRICS}


@dataclass(frozen=True)
class PitcherTab:
    """One pitcher, under each name the game and the database use."""

    key: str        # roster key, as in config.ALL_PITCHERS
    db_name: str    # pitches.pitcher_name
    name: str       # display name
    hand: str       # 'LHP' / 'RHP'

    @property
    def short(self):
        """The chip label: the surname in capitals."""
        return self.name.split()[-1].upper()


def _tab(key):
    db_name = PITCHER_ALIASES.get(key, key)
    return PitcherTab(key, db_name, theme.pitcher_display(db_name),
                      f"{theme.PITCHER_HAND.get(db_name, 'R')}HP")


PITCHER_TABS = tuple(_tab(key) for key in config.ALL_PITCHERS)


# ── Loading ──────────────────────────────────────────────────────────────

def load(db_path=None):
    """Every recorded pitch, read again from disk.

    Empty when there is no database yet: the game creates it on the first
    recorded pitch. Never a cached frame, so an inning played since the last
    visit shows up.
    """
    path = db_path or paths.db_path()
    try:
        return analysis_data.load_pitches(path, fresh=True)
    except FileNotFoundError:
        return pd.DataFrame()


class ArcadeStats:
    """Arcade history at one difficulty, or at all of them (``None``)."""

    def __init__(self, frame, difficulty=None):
        self.difficulty = difficulty
        if frame.empty or 'game_mode' not in frame.columns:
            self.pitches = frame.iloc[0:0]
        else:
            self.pitches = Filter(
                modes=(MODE,),
                difficulties=(difficulty,) if difficulty else (),
            ).apply(frame)

    @property
    def empty(self):
        return self.pitches.empty

    def for_pitcher(self, tab):
        if self.empty:
            return self.pitches
        return self.pitches[self.pitches['pitcher_name'] == tab.db_name]

    def since(self):
        """The day of the first pitch in the slice, or None."""
        if self.empty or 'date' not in self.pitches.columns:
            return None
        days = self.pitches['date'].dropna()
        return days.min() if len(days) else None


# ── Lines ────────────────────────────────────────────────────────────────

def batting_line(df):
    """The batter's line over ``df``, or None if it holds no plate appearance.

    The keys are those of `metrics.outcome_metrics` and `metrics.pitch_metrics`
    (rates as fractions), plus ``innings`` (Arcade games with a pitch in
    ``df``), ``runs`` and ``runs_per_inning``.
    """
    if df.empty or not df['is_terminal'].any():
        return None
    line = dict(metrics.outcome_metrics(df))
    line.update(metrics.pitch_metrics(df))
    innings = int(df['game_id'].dropna().nunique()) if 'game_id' in df else 0
    runs = (int(df['runs_scored_on_pitch'].fillna(0).sum())
            if 'runs_scored_on_pitch' in df else 0)
    line.update(innings=innings, runs=runs,
                runs_per_inning=runs / innings if innings else 0.0)
    return line


def vs_pitchers(stats):
    """``[(PitcherTab, line or None)]`` in tab order: your line against each."""
    return [(tab, batting_line(stats.for_pitcher(tab))) for tab in PITCHER_TABS]


# ── Arsenal ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ArsenalRow:
    code: str
    name: str
    n: int
    usage: float          # share of the pitcher's pitches in the slice, 0-1
    velo: float           # mph, mean
    velo_max: float
    whiff_pct: float      # 0-1, of swings
    csw_pct: float        # 0-1, called strikes + whiffs per pitch
    ab: int
    avg: float            # batting average against, on at-bats ending on it


def arsenal(df):
    """One row per pitch type in ``df`` (one pitcher), most thrown first."""
    if df.empty:
        return []
    total = len(df)
    rows = []
    for code, g in df.groupby('pitch_type'):
        rates = metrics.pitch_metrics(g)
        line = metrics.outcome_metrics(g)
        speed = g['speed_mph'].dropna()
        rows.append(ArsenalRow(
            code=code,
            name=theme.pitch_name(code),
            n=len(g),
            usage=len(g) / total,
            velo=float(speed.mean()) if len(speed) else float('nan'),
            velo_max=float(speed.max()) if len(speed) else float('nan'),
            whiff_pct=rates['whiff_pct'],
            csw_pct=rates['csw_pct'],
            ab=int(line['ab']),
            avg=line['avg'],
        ))
    return sorted(rows, key=lambda row: (-row.n, row.code))


def arsenal_total(df):
    """The arsenal table's first row: every pitch in ``df`` together.

    ``code`` is None, which is how the location plot and the whiff map know
    no single pitch type is picked. Velocity is left blank: an average over
    a fastball and a curveball describes neither.
    """
    rates = metrics.pitch_metrics(df)
    line = metrics.outcome_metrics(df)
    return ArsenalRow(code=None, name="All pitches", n=len(df), usage=1.0,
                      velo=float('nan'), velo_max=float('nan'),
                      whiff_pct=rates['whiff_pct'], csw_pct=rates['csw_pct'],
                      ab=int(line['ab']), avg=line['avg'])


# ── Locations and zones ──────────────────────────────────────────────────

def locations(df, limit=LOCATION_LIMIT):
    """The most recent ``limit`` pitches as ``[(x_ft, z_ft, pitch_type)]``.

    x is in the screen view (mirrored; see the module docstring). Oldest
    first, so the newest pitches draw on top.
    """
    if df.empty:
        return []
    placed = df.dropna(subset=['plate_x_ft', 'plate_z_ft'])
    if 'created_at' in placed.columns:
        placed = placed.sort_values('created_at', kind='stable')
    placed = placed.tail(limit)
    return list(zip((-placed['plate_x_ft']).tolist(),
                    placed['plate_z_ft'].tolist(),
                    placed['pitch_type'].tolist()))


def zone_rate(df, metric):
    """The metric over all of ``df``, in percent: the heatmap's midpoint."""
    if df.empty:
        return float('nan')
    if metric == 'damage':
        in_play = df[df['is_in_play']]
        if not len(in_play):
            return float('nan')
        return 100.0 * in_play['is_hit_outcome'].sum() / len(in_play)
    if metric == 'whiff':
        swings = int(df['is_swing'].sum())
        return 100.0 * df['is_whiff'].sum() / swings if swings else float('nan')
    if metric == 'swing':
        return 100.0 * df['is_swing'].mean()
    raise ValueError(f"unknown zone metric: {metric}")


# What each rate is out of: the pitches a cell needs `ZONE_MIN_N` of before
# its rate means anything. A whiff rate is per swing, so a cell of forty
# pitches with one swing at them would otherwise read 0% or 100%.
_ZONE_DENOMINATOR = {'damage': 'is_in_play', 'whiff': 'is_swing', 'swing': None}


@dataclass
class Zone:
    """A 5x5 heatmap, row 0 at the top and column 0 on the screen's left.

    The inner 3x3 is the strike zone. ``values`` are percentages. ``counts``
    are what each cell's rate is out of (balls in play, swings or pitches),
    and a cell with fewer than `ZONE_MIN_N` of them is NaN.
    """

    metric: ZoneMetric
    values: np.ndarray
    counts: np.ndarray
    overall: float      # percent, over the whole slice
    n: int              # pitches in the slice


def zone(df, metric_key):
    metric = ZONE_METRIC[metric_key]
    if df.empty:
        return Zone(metric, np.full((5, 5), np.nan), np.zeros((5, 5), dtype=int),
                    float('nan'), 0)
    values, counts = metrics.zone_grid(df, value=metric_key, batter_view=False,
                                       min_n=0)
    column = _ZONE_DENOMINATOR[metric_key]
    if column is not None:
        _, counts = metrics.zone_grid(df[df[column]], value='density',
                                      batter_view=False, min_n=0)
    values = np.where(counts >= ZONE_MIN_N, values, np.nan)
    # zone_grid's column 0 is the most negative plate_x, which the camera
    # draws on the right. Flip so column 0 is the screen's left.
    return Zone(metric, values[:, ::-1].copy(), counts[:, ::-1].copy(),
                zone_rate(df, metric_key), len(df))
