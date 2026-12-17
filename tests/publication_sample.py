"""A fresh real ASGI publication channel for legacy component scenarios."""

from contextlib import contextmanager

import pytest
from catalog_memory import catalog
from publication_transport import desk, shared_thread
from test_publisher_lifespan import authenticated, channel, offline


@contextmanager
def published_library():
    with pytest.MonkeyPatch.context() as mp:
        shared_thread.__wrapped__(mp)
        with contextmanager(catalog.__wrapped__)(mp) as db:
            resources = desk.__wrapped__(None, db, mp)
            account = authenticated.__wrapped__(resources, mp)
            with contextmanager(offline.__wrapped__)(account, mp) as storage, channel(storage, mp) as pair:
                yield storage, pair, mp


def final_source(medium, name):
    root = medium.files.root / "final"
    data, = (body for path, body in medium.files.files.items() if path.parent.parent == root and path.name == name)
    return data
