"""Every series ever started, oldest first, in one JSON file.

At most the last one is still going, and it carries its game in progress with
it. That game is not in `gameday_sessions`, which keeps the latest ten and
would drop it. Series won and lost are counted from the list rather than kept
beside it, so the two cannot disagree.
"""

import json
import os
import uuid
from datetime import datetime
from typing import Optional

from strikefactor import paths
from strikefactor.gameplay.series import Series
from strikefactor.utils.io import atomic_write_json


def _path():
    return paths.data_path(paths.GAMEDAY_SERIES_FILE)


def _load() -> list:
    """All of them. An unreadable file is moved aside, not written over."""
    path = _path()
    try:
        with open(path) as f:
            every = [Series.from_dict(s) for s in json.load(f)['series']]
        for series in every:
            series.over     # reads every score, so a bad one is found here
        return every
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
        kept = f"{path}.corrupt-{datetime.now():%Y%m%d_%H%M%S}"
        print(f"Unreadable series file ({e!r}) moved to {kept}")
        try:
            os.replace(path, kept)
        except OSError as move_error:
            print(f"Could not move it aside: {move_error}")
    return []


def _write(every):
    atomic_write_json(_path(), {
        'version': 1,
        'series': [s.to_dict() for s in every],
        'last_updated': datetime.now().isoformat(timespec='seconds')})


def latest() -> Optional[Series]:
    """The one in progress, or the last one finished."""
    every = _load()
    return every[-1] if every else None


def begin(club_key: str, home_park: str, difficulty: str) -> Series:
    """Start a series. One that was still going is forfeited, which is a loss,
    unless nothing of it had been played."""
    every = _load()
    if every and not every[-1].over:
        if every[-1].begun:
            every[-1].forfeit()
        else:
            every.pop()
    series = Series(id=str(uuid.uuid4()), club_key=club_key,
                    home_park=home_park, difficulty=difficulty,
                    started_at=datetime.now().isoformat(timespec='seconds'))
    _write(every + [series])
    return series


def save(series: Series):
    """Write ``series`` over the copy of it on disk."""
    _write([s for s in _load() if s.id != series.id] + [series])


def record(club_key: str) -> tuple[int, int]:
    """Series `(won, lost)` against a club."""
    against = [s for s in _load() if s.club_key == club_key]
    return sum(s.won for s in against), sum(s.lost for s in against)
