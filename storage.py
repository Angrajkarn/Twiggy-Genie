"""SQLite for development, pooled Postgres for durable multi-instance storage."""

from contextlib import closing, contextmanager
import os
import time
import logging
import sqlite3
import psycopg
from psycopg.rows import dict_row

URL = os.getenv("TWIGGY_DATABASE_URL") or os.getenv("DATABASE_URL")
HOSTED = bool(os.getenv("VERCEL"))
DB = os.getenv("TWIGGY_DB", "/tmp/twiggy.db" if HOSTED else "twiggy.db")
DEMO = HOSTED and not URL
INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)


class Postgres:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=()):
        # All statements are internal constants using SQLite-style parameters.
        return self.conn.execute(sql.replace("?", "%s"), params)


@contextmanager
def database():
    if URL:
        with psycopg.connect(
            URL, connect_timeout=8, prepare_threshold=None, row_factory=dict_row
        ) as conn:
            conn.execute("SET LOCAL search_path TO twiggy, pg_catalog")
            yield Postgres(conn)
        return
    with closing(sqlite3.connect(DB, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        yield db


def initialize():
    identity = "SERIAL" if URL else "INTEGER"
    binary = "BYTEA" if URL else "BLOB"
    with database() as db:
        if URL:
            db.execute("SELECT pg_advisory_xact_lock(90357426)")
            db.execute("CREATE SCHEMA IF NOT EXISTS twiggy")
        db.execute(f"""CREATE TABLE IF NOT EXISTS users(
          id {identity} PRIMARY KEY, email TEXT UNIQUE, password {binary}, profile TEXT NOT NULL,
          cart TEXT DEFAULT '{{}}', nonce TEXT, deadline DOUBLE PRECISION, second INTEGER DEFAULT 0,
          pending TEXT, limits TEXT DEFAULT '{{}}')""")
        db.execute(
            """CREATE TABLE IF NOT EXISTS sessions(
          digest TEXT PRIMARY KEY, owner INTEGER REFERENCES users(id), expires DOUBLE PRECISION)"""
        )
        db.execute("""CREATE TABLE IF NOT EXISTS orders(
          id TEXT PRIMARY KEY, owner INTEGER REFERENCES users(id), snapshot TEXT,
          created DOUBLE PRECISION, cancelled INTEGER DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS invites(
          owner INTEGER PRIMARY KEY REFERENCES users(id), digest TEXT UNIQUE,
          restaurant TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL)""")
        db.execute(
            """CREATE TABLE IF NOT EXISTS alternatives(
            owner INTEGER PRIMARY KEY REFERENCES users(id), dish TEXT NOT NULL,
            servings INTEGER NOT NULL, limits TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL)"""
        )
        db.execute("""CREATE TABLE IF NOT EXISTS rate_limits(
            bucket TEXT PRIMARY KEY, hits INTEGER NOT NULL, expires BIGINT NOT NULL)""")
        db.execute(
            """CREATE TABLE IF NOT EXISTS clarifications(
            binding TEXT PRIMARY KEY, limits TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL)"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS limit_expiry ON rate_limits(expires)")
        db.execute("CREATE INDEX IF NOT EXISTS history ON orders(owner,created)")


initialize()


class QuotaUnavailable(Exception):
    pass


def admit_batch(buckets, now):
    # The retry boundary contains only counters, never an account or order operation.
    for attempt in range(2):
        try:
            return count_requests(buckets, now)
        except (psycopg.OperationalError, sqlite3.OperationalError) as exc:
            logging.warning(
                "Quota store attempt %d failed (%s)", attempt + 1, type(exc).__name__
            )
            if attempt:
                raise QuotaUnavailable from exc
            time.sleep(0.1)


def count_requests(buckets, now):
    expires = (int(now) // 60 + 1) * 60
    with database() as db:
        for bucket, maximum in buckets:
            # Each minute has distinct keys so pruning cannot lock another live counter.
            row = db.execute(
                """INSERT INTO rate_limits VALUES (?,1,?)
                ON CONFLICT(bucket) DO UPDATE SET hits=rate_limits.hits+1 RETURNING hits""",
                (f"{bucket}:{expires}", expires),
            ).fetchone()
            if row["hits"] > maximum:
                return expires - int(now)
        if row["hits"] == 1:
            db.execute("DELETE FROM rate_limits WHERE expires<?", (expires - 60,))
    return 0
