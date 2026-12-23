"""Random scenarios won, played and in a row, kept per difficulty.

One small JSON file. Per difficulty because a streak means something only
against the same odds: the scenarios are the same on every setting and far
harder to win on the upper ones.
"""

import json
import os
from datetime import datetime
from typing import NamedTuple

from strikefactor import paths
from strikefactor.utils.io import atomic_write_json


class Record(NamedTuple):
    played: int = 0
    won: int = 0
    streak: int = 0         # won in a row, up to now
    best_streak: int = 0


def _path():
    return paths.data_path(paths.SCENARIO_RECORD_FILE)


def _load():
    """The whole file. An unreadable one is moved aside, not written over."""
    path = _path()
    try:
        with open(path) as f:
            data = json.load(f)
        for bucket in data['buckets'].values():
            Record(**{key: int(value) for key, value in bucket.items()})
        return data
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
        kept = f"{path}.corrupt-{datetime.now():%Y%m%d_%H%M%S}"
        print(f"Unreadable scenario record ({e!r}) moved to {kept}")
        try:
            os.replace(path, kept)
        except OSError as move_error:
            print(f"Could not move it aside: {move_error}")
    return {'version': 1, 'buckets': {}}


def get(difficulty):
    return Record(**_load()['buckets'].get(difficulty, {}))


def add(difficulty, won):
    """Count one finished scenario. Returns the record it leaves."""
    data = _load()
    old = Record(**data['buckets'].get(difficulty, {}))
    streak = old.streak + 1 if won else 0
    record = Record(old.played + 1, old.won + bool(won), streak,
                    max(old.best_streak, streak))
    data['buckets'][difficulty] = record._asdict()
    data['last_updated'] = datetime.now().isoformat(timespec='seconds')
    atomic_write_json(_path(), data)
    return record
