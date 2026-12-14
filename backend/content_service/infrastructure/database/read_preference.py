"""Read routing for read-only Content queries (`READ_PREFERENCE`, `READ_MAX_STALENESS_SECONDS`).

The default `secondaryPreferred` with `maxStalenessSeconds=90` sends statistics, player profiles, map-reduce,
document lists and the shadow reader to a replica-set SECONDARY (through mongos on sharded stands: mongos applies
the preference on every shard). With no secondary, for example on the single-member `rs0`, the PRIMARY answers.
Transactions, the outbox, the point read of a document (after an edit) and the whole Ingestion service stay on
PRIMARY. 90 s is the smallest staleness MongoDB accepts; -1 disables the limit.
"""
import os

from pymongo.read_preferences import (Nearest, Primary, PrimaryPreferred, ReadPreference, Secondary,
                                      SecondaryPreferred)

DEFAULT_MODE = 'secondaryPreferred'
DEFAULT_MAX_STALENESS = 90
MODES = {'primary': Primary, 'primaryPreferred': PrimaryPreferred, 'secondary': Secondary,
         'secondaryPreferred': SecondaryPreferred, 'nearest': Nearest}
# Database-level commands default to PRIMARY whatever the collection says; this is the only routing they get.
WRITE_PATH = ReadPreference.PRIMARY


def read_preference(mode: str | None = None, max_staleness: str | int | None = None):
    mode = (mode or DEFAULT_MODE).strip()
    if mode not in MODES:
        raise ValueError(f'READ_PREFERENCE must be one of {", ".join(MODES)}')
    staleness = int(DEFAULT_MAX_STALENESS if max_staleness in (None, '') else max_staleness)
    if staleness != -1 and staleness < 90:
        raise ValueError('READ_MAX_STALENESS_SECONDS must be -1 or at least 90')
    if mode == 'primary':
        return Primary()
    return MODES[mode](max_staleness=staleness)


def read_preference_from_env():
    return read_preference(os.environ.get('READ_PREFERENCE'), os.environ.get('READ_MAX_STALENESS_SECONDS'))


def describe(preference) -> dict:
    return {'mode': preference.mongos_mode, 'max_staleness_seconds': preference.max_staleness}
