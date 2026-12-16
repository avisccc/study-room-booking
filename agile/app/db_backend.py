"""Shared database selection for Flask and both initialization commands."""
import os
from pathlib import Path
import sqlite3

import psycopg
from psycopg.rows import dict_row


def target():
    url = os.getenv("DATABASE_URL")
    if url:
        if not is_pg(url):
            raise ValueError("DATABASE_URL must be a PostgreSQL URL")
        return url
    if os.getenv("VERCEL"):
        raise RuntimeError("Set DATABASE_URL before deploying")
    return Path(os.getenv("DB_PATH", Path(__file__).with_name("booking.db"))).resolve()


def is_pg(value):
    return str(value).startswith(("postgresql://", "postgres://"))


class BookingConnection(psycopg.Connection):
    # Application statements use qmark parameters only, no literal question marks.
    def execute(self, query, params=None, **kwargs):
        return super().execute(query.replace("?", "%s"), params, **kwargs)

    def executemany(self, query, rows):
        with self.cursor() as cursor:
            cursor.executemany(query.replace("?", "%s"), rows)


def connect(value, *, named=False):
    if is_pg(value):
        options = {"row_factory": dict_row} if named else {}
        return BookingConnection.connect(value, prepare_threshold=None, **options)
    db = sqlite3.connect(value)
    if named:
        db.row_factory = sqlite3.Row
    return db


def lock_write(db):
    if isinstance(db, sqlite3.Connection):
        db.execute("BEGIN IMMEDIATE")
    else:
        # Serialize checks and writes, including overlapping multi-hour bookings.
        db.execute("SELECT pg_advisory_xact_lock(77354002)")
