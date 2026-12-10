"""Open the small SQLite store and apply local migrations atomically."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import threading

from runtime.errors import BusinessError

BASE = Path(__file__).resolve().parents[1]
DOMAIN = BASE / "domain"

_POOLS = {}
_POOLS_GUARD = threading.Lock()


def location():
    return Path(os.environ.get("SERVICE_DATABASE", "./data/service.sqlite3"))


def statements(path):
    buffer = []
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        buffer.append(line)
        value = "".join(buffer)
        if sqlite3.complete_statement(value):
            yield value.strip()
            buffer.clear()
    if any(line.strip() and not line.lstrip().startswith("--") for line in buffer):
        raise RuntimeError(f"Incomplete SQL in {path.name}")


def initialize(conn):
    schema = DOMAIN / "schema.sql"
    migrations = sorted((DOMAIN / "migrations").glob("*.sql"))
    known = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_metadata'"
    ).fetchone()
    if known and not migrations and conn.execute(
        "SELECT 1 FROM service_metadata WHERE name='schema:domain'"
    ).fetchone():
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        for sql in statements(BASE / "runtime" / "schema.sql"):
            conn.execute(sql)
        for key, path in [("schema:domain", schema), *((f"schema:{p.name}", p) for p in migrations)]:
            if not path.is_file() or conn.execute(
                "SELECT 1 FROM service_metadata WHERE name=?", (key,),
            ).fetchone():
                continue
            for sql in statements(path):
                conn.execute(sql)
            conn.execute("INSERT INTO service_metadata VALUES (?, 'applied')", (key,))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def connect(path=None):
    path = Path(path) if path is not None else location()
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    # Pooled connections migrate between worker threads; the pool hands each
    # connection to a single transaction at a time, never concurrently.
    conn = sqlite3.connect(path, timeout=8, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=8000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        # Commits stay crash-safe through the WAL; checkpoints and snapshots carry the fsync boundary.
        conn.execute("PRAGMA synchronous=NORMAL")
        initialize(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def pool_for(path):
    key = str(path)
    with _POOLS_GUARD:
        pool = _POOLS.get(key)
        if pool is None:
            pool = _POOLS[key] = []
    return pool


@contextmanager
def transaction(path=None, *, write=True):
    path = Path(path) if path is not None else location()
    pooled = str(path) != ":memory:"
    pool = pool_for(path) if pooled else None
    conn = None
    if pooled:
        try:
            conn = pool.pop()
        except IndexError:
            conn = None
    if conn is None:
        conn = connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
        conn.commit()
    except sqlite3.IntegrityError as error:
        conn.rollback()
        raise BusinessError("This record conflicts with persistent constraints", code="constraint") from error
    except BaseException:
        conn.rollback()
        raise
    finally:
        if pooled:
            pool.append(conn)
        else:
            conn.close()
