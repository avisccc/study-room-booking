"""Shared database selection for Flask and both initialization commands."""
import os
from pathlib import Path
import sqlite3

import ssl
from urllib.parse import urlsplit, parse_qsl, unquote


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


class Result:
    def __init__(self, cursor, named):
        self.cursor = cursor
        self.named = named

    def _row(self, row):
        if self.named:
            return dict(zip((field[0] for field in self.cursor.description), row))
        return tuple(row)

    def fetchone(self):
        row = self.cursor.fetchone()
        return None if row is None else self._row(row)

    def fetchall(self):
        return [self._row(row) for row in self.cursor.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class BookingConnection:
    def __init__(self, url, named):
        from pg8000 import dbapi
        parts = urlsplit(url)
        args = dict(parse_qsl(parts.query))
        host = parts.hostname
        if not host or not parts.username or not parts.path.strip("/"):
            raise ValueError("PostgreSQL URL requires user, hostname and database")
        local = host in ("localhost", "127.0.0.1", "::1")
        mode = args.pop("sslmode", "disable" if local else "verify-full")
        if mode in ("require", "verify-ca", "verify-full"):
            tls = ssl.create_default_context()
        elif local and mode == "disable":
            tls = False
        else:
            raise ValueError("Use sslmode=verify-full for remote PostgreSQL")
        startup = {k: args.pop(k) for k in ("options",) if k in args}
        binding = args.pop("channel_binding", None)
        if args:
            raise ValueError("Unsupported PostgreSQL URL options: " + ", ".join(args))
        self.named = named
        if binding is not None:
            if binding not in ("require", "prefer", "disable"):
                raise ValueError("Invalid channel_binding mode")
            import certifi
            import psycopg
            self.db = psycopg.connect(
                user=unquote(parts.username), password=unquote(parts.password or ""),
                dbname=unquote(parts.path[1:]), host=host, port=parts.port or 5432,
                sslmode="verify-full" if tls else "disable", sslrootcert=certifi.where(),
                channel_binding=binding, connect_timeout=15, prepare_threshold=None, **startup,
            )
            return
        self.db = dbapi.connect(
            user=unquote(parts.username), password=unquote(parts.password or ""),
            database=unquote(parts.path[1:]), host=host, port=parts.port or 5432,
            ssl_context=tls, startup_params=startup, timeout=15,
        )

    def execute(self, query, params=None):
        # Application queries use ? only for placeholders.
        cursor = self.db.cursor()
        cursor.execute(query.replace("?", "%s"), params or ())
        return Result(cursor, self.named)

    def executemany(self, query, rows):
        if rows:
            self.db.cursor().executemany(query.replace("?", "%s"), rows)

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def __enter__(self):
        return self

    def __exit__(self, error_type, error, traceback):
        try:
            if error_type is None:
                self.db.commit()
            else:
                self.db.rollback()
        finally:
            self.close()


def connect(value, *, named=False):
    if is_pg(value):
        return BookingConnection(value, named)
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
