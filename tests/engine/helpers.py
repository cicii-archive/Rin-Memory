"""Bounded lifetime for isolated test profiles, including failed assertions."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import tempfile
import time

from rin2.service import request, initialize, ENDPOINT
from rin2.wire import lease


def wait_closed(home, seconds=15):
    end = time.monotonic()+seconds
    while (home/ENDPOINT).exists():
        if time.monotonic() > end:
            raise TimeoutError("endpoint still open")
        time.sleep(.03)
    with lease(home/"engine.lock", max(.1, end - time.monotonic())):
        pass
    # On Windows the process still has to release its working directory.
    time.sleep(.14)


def stop(home):
    if (home/ENDPOINT).exists():
        request(home, "A", None, "stop")
    wait_closed(home)


@contextmanager
def lab(*, grants=None, **options):
    with tempfile.TemporaryDirectory(prefix="rin2-lab-") as tmp:
        base = Path(tmp)
        projects = {}
        for name in ("A", "B"):
            path = base/name
            path.mkdir()
            projects[name] = path, dict(record=True, recall=True) if grants is None else grants[name]
        home = initialize(base/"engine", projects, **options)
        try:
            yield base, home
        finally:
            stop(home)


@contextmanager
def inspect_db(home):
    db = sqlite3.connect((home/"codex-v2.sqlite3").as_uri()+"?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        yield db
    finally:
        db.close()
