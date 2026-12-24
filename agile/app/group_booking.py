"""US-14 / US-15: group invitations and room waitlists."""
from contextlib import closing
from uuid import uuid4

from db_backend import connect, lock_write
from notifications import notify
from contextlib import closing
from uuid import uuid4

from db_backend import connect, lock_write
from notifications import notify

def init_group_booking(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS invitation_requests (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            room TEXT NOT NULL,
            slot_date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            allow_waitlist INTEGER NOT NULL DEFAULT 0
                CHECK (allow_waitlist IN (0, 1)),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN (
                    'pending', 'confirmed', 'cancelled'
                )),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            reason TEXT,
            reservation_id INTEGER UNIQUE
                REFERENCES reservations(id)
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS invitation_members (
            request_id TEXT NOT NULL
                REFERENCES invitation_requests(id),
            username TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN (
                    'pending', 'accepted', 'rejected', 'closed'
                )),
            responded_at TEXT,
            PRIMARY KEY (request_id, username)
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS waitlist_entries (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            room TEXT NOT NULL,
            slot_date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting'
                CHECK (status IN (
                    'waiting', 'promoted',
                    'withdrawn', 'expired'
                )),
            joined_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            reason TEXT,
            request_id TEXT UNIQUE
                REFERENCES invitation_requests(id),
            reservation_id INTEGER UNIQUE
                REFERENCES reservations(id)
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS waitlist_members (
            waitlist_id TEXT NOT NULL
                REFERENCES waitlist_entries(id),
            username TEXT NOT NULL,
            PRIMARY KEY (waitlist_id, username)
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS reservation_members (
            reservation_id INTEGER NOT NULL
                REFERENCES reservations(id),
            username TEXT NOT NULL,
            PRIMARY KEY (reservation_id, username)
        )
    """)

    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS
            waitlist_unique_active
        ON waitlist_entries (
            username, room, slot_date,
            start_time, end_time
        )
        WHERE status = 'waiting'
    """)

    db.execute("""
        CREATE INDEX IF NOT EXISTS waitlist_room_order
        ON waitlist_entries (
            room, status, joined_at
        )
    """)

def expire_waitlist(db, now, *, room=None, username=None):
    """Expire waitlist entries in the relevant scope."""

    if room is None and username is None:
        raise ValueError("Waitlist expiration requires a scope")

    scope = []
    params = []

    if room is not None:
        scope.append("room = ?")
        params.append(room)

    if username is not None:
        scope.append("username = ?")
        params.append(username)

    condition = " AND ".join(scope)

    rows = db.execute(f"""
        SELECT id, username
        FROM waitlist_entries
        WHERE status = 'waiting'
          AND ({condition})
          AND (
              slot_date < ?
              OR (slot_date = ? AND start_time <= ?)
          )
    """, (
        *params,
        now.date().isoformat(),
        now.date().isoformat(),
        now.strftime("%H:%M")
    )).fetchall()

    for key, owner in rows:
        db.execute("""
            UPDATE waitlist_entries
            SET status = 'expired',
                updated_at = ?,
                reason = ?
            WHERE id = ?
        """, (
            now.isoformat(),
            "候補開始時間已到",
            key
        ))

        recipients = {owner}
        recipients.update(
            row[0] for row in db.execute("""
                SELECT username
                FROM waitlist_members
                WHERE waitlist_id = ?
            """, (key,)).fetchall()
        )

        for recipient in recipients:
            notify(
                db, f"waitlist:{key}", "候補失效",
                recipient, "候補開始時間已到，申請已失效。"
            )


def join_waitlist(
    db_path, username, room,
    slot_date, start_time, end_time, *, now=None
):
    from weekly_schedule import local_now, reservation_error

    now = now or local_now()
    key = uuid4().hex

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        expire_waitlist(db, now, room=room)

        error = reservation_error(
            db, username,
            (room, slot_date, start_time, end_time),
            now, waitlist=True
        )

        if error:
            return None, error

        inserted = db.execute("""
            INSERT INTO waitlist_entries (
                id, username, room, slot_date,
                start_time, end_time, status,
                joined_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'waiting', ?, ?)
            ON CONFLICT DO NOTHING
            RETURNING id
        """, (
            key, username, room, slot_date,
            start_time, end_time,
            now.isoformat(), now.isoformat()
        )).fetchone()

        if not inserted:
            return None, "你已經加入相同時段的候補。"

    return key, None


def withdraw_waitlist(db_path, username, key, *, now=None):
    from weekly_schedule import local_now

    now = now or local_now()

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        expire_waitlist(db, now, username=username)

        row = db.execute("""
            SELECT id
            FROM waitlist_entries
            WHERE id = ?
              AND username = ?
              AND status = 'waiting'
        """, (key, username)).fetchone()

        if not row:
            return "找不到可以退出的候補申請。"

        db.execute("""
            UPDATE waitlist_entries
            SET status = 'withdrawn',
                updated_at = ?,
                reason = ?
            WHERE id = ?
        """, (
            now.isoformat(),
            "預約者主動退出",
            key
        ))

    return None

def expire_waitlist(db, now, *, room=None, username=None):
    """Expire waitlist entries in the relevant scope."""

    if room is None and username is None:
        raise ValueError("Waitlist expiration requires a scope")

    scope = []
    params = []

    if room is not None:
        scope.append("room = ?")
        params.append(room)

    if username is not None:
        scope.append("username = ?")
        params.append(username)

    condition = " AND ".join(scope)

    rows = db.execute(f"""
        SELECT id, username
        FROM waitlist_entries
        WHERE status = 'waiting'
          AND ({condition})
          AND (
              slot_date < ?
              OR (slot_date = ? AND start_time <= ?)
          )
    """, (
        *params,
        now.date().isoformat(),
        now.date().isoformat(),
        now.strftime("%H:%M")
    )).fetchall()

    for key, owner in rows:
        db.execute("""
            UPDATE waitlist_entries
            SET status = 'expired',
                updated_at = ?,
                reason = ?
            WHERE id = ?
        """, (
            now.isoformat(),
            "候補開始時間已到",
            key
        ))

        recipients = {owner}
        recipients.update(
            row[0] for row in db.execute("""
                SELECT username
                FROM waitlist_members
                WHERE waitlist_id = ?
            """, (key,)).fetchall()
        )

        for recipient in recipients:
            notify(
                db, f"waitlist:{key}", "候補失效",
                recipient, "候補開始時間已到，申請已失效。"
            )


def join_waitlist(
    db_path, username, room,
    slot_date, start_time, end_time, *, now=None
):
    from weekly_schedule import local_now, reservation_error

    now = now or local_now()
    key = uuid4().hex

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        expire_waitlist(db, now, room=room)

        error = reservation_error(
            db, username,
            (room, slot_date, start_time, end_time),
            now, waitlist=True
        )

        if error:
            return None, error

        inserted = db.execute("""
            INSERT INTO waitlist_entries (
                id, username, room, slot_date,
                start_time, end_time, status,
                joined_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'waiting', ?, ?)
            ON CONFLICT DO NOTHING
            RETURNING id
        """, (
            key, username, room, slot_date,
            start_time, end_time,
            now.isoformat(), now.isoformat()
        )).fetchone()

        if not inserted:
            return None, "你已經加入相同時段的候補。"

    return key, None


def withdraw_waitlist(db_path, username, key, *, now=None):
    from weekly_schedule import local_now

    now = now or local_now()

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        expire_waitlist(db, now, username=username)

        row = db.execute("""
            SELECT id
            FROM waitlist_entries
            WHERE id = ?
              AND username = ?
              AND status = 'waiting'
        """, (key, username)).fetchone()

        if not row:
            return "找不到可以退出的候補申請。"

        db.execute("""
            UPDATE waitlist_entries
            SET status = 'withdrawn',
                updated_at = ?,
                reason = ?
            WHERE id = ?
        """, (
            now.isoformat(),
            "預約者主動退出",
            key
        ))

    return None

def promote_waitlist(db, room, now):
    """Promote eligible waitlist entries after cancellation."""

    from weekly_schedule import reservation_error

    expire_waitlist(db, now, room=room)

    rows = db.execute("""
        SELECT id, username, slot_date,
               start_time, end_time
        FROM waitlist_entries
        WHERE room = ?
          AND status = 'waiting'
        ORDER BY joined_at, id
    """, (room,)).fetchall()

    promoted = []

    for key, owner, day, start, end in rows:

        error = reservation_error(
            db, owner,
            (room, day, start, end),
            now
        )

        members = [
            row[0] for row in db.execute("""
                SELECT username FROM waitlist_members
                WHERE waitlist_id = ?
                ORDER BY username
            """, (key,)).fetchall()
        ]

        profile = db.execute("""
            SELECT capacity FROM room_profiles
            WHERE room = ?
        """, (room,)).fetchone()

        if not error:
            if profile and len(members) + 1 > profile[0]:
                error = "討論室容量不足。"
            elif members and not profile:
                error = "討論室尚未設定容量。"

        if error:
            db.execute("""
                UPDATE waitlist_entries
                SET reason = ?, updated_at = ?
                WHERE id = ?
            """, (error, now.isoformat(), key))

            continue

        reservation_id = db.execute("""
            INSERT INTO reservations (
                room, slot_date, start_time,
                end_time, username
            )
            VALUES (?, ?, ?, ?, ?)
            RETURNING id
        """, (
            room, day, start, end, owner
        )).fetchone()[0]

        for member in members:
            db.execute("""
                INSERT INTO reservation_members (
                    reservation_id, username
                )
                VALUES (?, ?)
            """, (reservation_id, member))

        db.execute("""
            UPDATE waitlist_entries
            SET status = 'promoted',
                reservation_id = ?,
                updated_at = ?,
                reason = NULL
            WHERE id = ?
        """, (
            reservation_id, now.isoformat(), key
        ))

        for recipient in {owner, *members}:
            notify(
                db,
                f"waitlist:{key}",
                "候補成功遞補",
                recipient,
                f"{room} · {day} {start}–{end} 候補成功"
            )

        promoted.append(reservation_id)

    return promoted