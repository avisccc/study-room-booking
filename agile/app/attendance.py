"""All transitions run under the caller's booking write lock."""
from contextlib import closing
from datetime import datetime, timedelta
from penalties import init_points, refresh
from db_backend import connect, lock_write
from devices import deactivate_devices


def init_attendance(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reservation_outcomes (
        booking_id INTEGER PRIMARY KEY REFERENCES reservations(id),
        outcome TEXT NOT NULL CHECK(outcome IN ('未到場','已完成')),
        recorded_at TEXT NOT NULL, reason TEXT NOT NULL, actor TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS no_show_points (
        booking_id INTEGER PRIMARY KEY REFERENCES reservation_outcomes(booking_id),
        username TEXT NOT NULL, points INTEGER NOT NULL CHECK(points=1),
        recorded_at TEXT NOT NULL, notice_status TEXT NOT NULL
    )""")
    init_points(db)

def record(db, key, now, reason, actor="system", absent=None):
    stamp = now.isoformat()
    status = "未到場" if absent is not None else "已完成"
    db.execute("INSERT INTO reservation_outcomes VALUES (?, ?, ?, ?, ?)",
               (key, status, stamp, reason, actor))
    
    deactivate_devices(db, key, now, reason)

    if absent is not None:
        db.execute("INSERT INTO no_show_points VALUES (?, ?, 1, ?, 'pending')",
                   (key, absent, stamp))
        refresh(db, absent, now)


def settle(db, now, scope, params):
    # scope is a fixed SQL predicate supplied by the caller, never form text.
    rows = db.execute("""
        SELECT id, username, slot_date, start_time, end_time, checked_at
        FROM reservations LEFT JOIN check_ins ON reservation_id=id
        WHERE cancelled_at IS NULL AND id NOT IN (SELECT booking_id FROM reservation_outcomes)
        AND slot_date <= ? AND (""" + scope + ")", (now.date().isoformat(), *params)).fetchall()
    changed = False
    for row in rows:
        key, owner, day, start, end, checked = (
            row.values() if isinstance(row, dict) else row)
        if checked:
            if now >= datetime.fromisoformat(day + "T" + end):
                record(db, key, now, "使用時間屆滿")
                changed = True
        elif now > datetime.fromisoformat(day + "T" + start) + timedelta(minutes=10):
            record(db, key, now, "逾時未報到", absent=owner)
            changed = True
    return changed


def finish(path, key, staff, clock):
    with closing(connect(path)) as db, db:
        lock_write(db)
        now = clock()
        settle(db, now, "id=?", (key,))
        row = db.execute("""SELECT cancelled_at, checked_at, outcome FROM reservations
            LEFT JOIN check_ins ON reservation_id=id
            LEFT JOIN reservation_outcomes ON booking_id=id WHERE id=?""", (key,)).fetchone()
        if not row or row[0]:
            return "預約不存在或已取消。"
        if row[2]:
            return "這筆預約已結束。"
        if not row[1]:
            return "尚未報到，無法提前結束。"
        record(db, key, now, "館員提前結束", staff)


def refresh_visible(path, slots, clock):
    # Only the actual filtered slots are relevant. Merge adjacent hours per room.
    ranges = []
    for row in slots:
        if not row["reserved"]:
            continue
        room, day, start, end = (row[k] for k in ("room", "slot_date", "start_time", "end_time"))
        if ranges and ranges[-1][:2] == [room, day] and ranges[-1][3] == start:
            ranges[-1][3] = end
        else:
            ranges.append([room, day, start, end])
    if not ranges:
        return False
    with closing(connect(path)) as db, db:
        lock_write(db)
        now = clock()
        changed = False
        for room, day, start, end in ranges:
            if day <= now.date().isoformat():
                updated = settle(db, now, "room=? AND slot_date=? AND end_time>? AND start_time<?",
                                 (room, day, start, end))
                changed = updated or changed
        return changed
